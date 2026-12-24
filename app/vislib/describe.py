"""`vl caption`: run, measure, pause and report the descriptions written by the
GPU stage ``describe`` (vislib.stages.describe).

* ``run``: one runner over every stage plus ``describe`` (new imports are processed meanwhile,
  before the descriptions), or only a stratified ``sample`` of pictures (the measurement).
  While an Update's processing holds the hold marker the run steps aside and waits, then goes
  on by itself; ``keep_going`` (the app's background run) also waits out a GPU
  that is busy with other programs.
* ``status``: pictures described, left, speed (live while a run goes, else the last run's), the
  time left in hours and 8-hour nights, and the run's state (``state_of``).
* ``request_stop`` / ``resume``: the user's pause; ``halt``: `vl stop` ends runs without one.
"""

from __future__ import annotations

import json
import random
import shutil
import sqlite3
import statistics
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from . import config, db, diskuse, jobs, llama, paths
from .stages import describe as stage

GB = 1024**3
NIGHT_H = 8.0
BYTES_PER_DESCRIPTION = 3_000  # database growth per description, measured on the 200-picture sample
# seen 2026-12-22: pagefile.sys grows to about 17 GB while the model runs, and shrinks again after it
PAGE_FILE = ("While descriptions are written Windows itself takes up to about 17 GB more (its page file) and gives it "
             "back afterwards.")
LIVE_WINDOW_MIN = 15  # the live speed: descriptions finished in the last 15 minutes
LIVE_MIN_DONE = 20  # fewer descriptions in the window: the last run's speed is shown instead
WAIT_POLL_S = 0.5  # a waiting run looks this often whether it may go on (or must stop)
GPU_RETRY_S = 120.0  # keep_going: the GPU was busy with other programs; try again after this
HALT_WAIT_S = 60.0  # `vl stop` waits this long for a description run to end

# The run's state, in plain English (the app's Update panel, `vl caption status`)
STATES = {
    "running": "running",
    "pausing": "pausing",
    "paused": "paused by you",
    "waiting_update": "waiting for the update to finish",
    "waiting_gpu": "waiting for the graphics card (another program is using it)",
    "waiting_disk": "paused: the disk is almost full",
    "starting": "starting",
    "waiting_app": "continues while the library app is open",
    "done": "all pictures are described",
    "off": "off",
    "model_problem": "stopped: the description model has a problem",
    "error": "stopped by an error; trying again later",
}


NO_CARD = "This PC has no graphics card that can write descriptions. They go on when the library is open on a PC that has one."
NOT_HERE = "The model that writes descriptions is not here yet. You can get it on the page Getting started, in the Tools menu."


def off_reason() -> str | None:
    """Why the app starts no description run (state "off"), in plain English, or None."""
    if not stage.model_name():
        return "No description model is set (library.toml models.captioner)."
    if not config.settings().workers_gpu:
        return "Processing on the graphics card is turned off (library.toml workers.gpu = 0)."
    if not stage.card_fits():
        return NO_CARD
    if not stage.here():
        return NOT_HERE
    if not stage.auto_on():
        return "The app does not describe pictures by itself (vl caption auto on turns this on)."
    return None


def problem() -> dict[str, Any] | None:
    """The last model problem of a description run with the current model, if no run has
    described a picture since."""
    try:
        d = json.loads(stage.problem_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("model") == stage.model_name() else None


def explain(state: str, todo: int) -> str | None:
    """A plain-English reason for the states that need one."""
    if state == "off":
        return off_reason()
    if state == "model_problem":
        return str((problem() or {}).get("reason") or "") or None
    if state == "waiting_gpu":
        return str((stage.run_info() or {}).get("reason") or "") or None
    if state == "waiting_disk":
        return disk_check(todo)[1]
    return None

# The measurement's mix of 200: every kind of picture of the library, low-res ones apart
STRATA: tuple[tuple[str, str, int], ...] = (
    ("film still", "i.source_kind = 'films' AND i.quality IS NOT 'low'", 40),
    ("game screen", "i.source_kind = 'games' AND i.kind = 'image' AND i.quality IS NOT 'low'", 30),
    ("game video", "i.source_kind = 'games' AND i.kind = 'video'", 5),
    ("folder picture", "i.source_kind = 'folders' AND i.quality IS NOT 'low'", 20),
    ("book page", "i.source_kind = 'books' AND i.kind = 'book_page' AND i.quality IS NOT 'low'", 30),
    ("book picture", "i.source_kind = 'books' AND i.kind = 'page_region' AND i.quality IS NOT 'low'", 35),
    ("book spread", "i.source_kind = 'books' AND i.kind = 'spread' AND i.quality IS NOT 'low'", 20),
    ("low-res", "i.quality = 'low'", 20),
)


def _visible_sql() -> str:
    return f"({stage.embed.WHERE}) AND i.source_missing = 0 AND i.metadata_only = 0"


def _kv(conn: sqlite3.Connection, key: str) -> Any:
    r = conn.execute("SELECT value FROM settings_kv WHERE key = ?", (key,)).fetchone()
    if r is None:
        return None
    try:
        return json.loads(r[0])
    except ValueError:
        return r[0]


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Visible pictures, how many are described with the current version, and how many of the
    others failed (they wait for `vl errors --retry`): ``todo`` is what a run would still do."""
    ver = stage.stage_version()
    vis = _visible_sql()
    total = conn.execute(f"SELECT count(*) FROM items i WHERE {vis}").fetchone()[0]  # noqa: S608
    done = conn.execute(
        f"SELECT count(*) FROM items i JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = ? "  # noqa: S608
        f"AND sv.version = ? WHERE {vis}", (stage.NAME, ver)).fetchone()[0]
    failed = conn.execute(
        f"SELECT count(*) FROM items i JOIN jobs j ON j.item_id = i.id AND j.stage = ? AND j.version = ? "  # noqa: S608
        f"AND j.status = 'failed' WHERE {vis}", (stage.NAME, ver)).fetchone()[0]
    return {"pictures": int(total), "described": int(done), "failed": int(failed),
            "todo": max(int(total) - int(done) - int(failed), 0)}


def speed(conn: sqlite3.Connection, running: bool) -> tuple[float | None, str | None]:
    """Pictures per minute: live (the last LIVE_WINDOW_MIN minutes) while a run goes, else the
    last run's measurement; (None, None) when never measured."""
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - LIVE_WINDOW_MIN * 60))
    recent = conn.execute("SELECT count(*), min(started_at), max(finished_at) FROM jobs WHERE stage = ? "
                          "AND status = 'done' AND finished_at >= ?", (stage.NAME, since)).fetchone()
    if running and recent[0] >= LIVE_MIN_DONE:
        # over the time the window covers: a run younger than the window divides by its age
        first = datetime.fromisoformat(str(recent[1]).replace("Z", "+00:00")).timestamp()
        minutes = min(float(LIVE_WINDOW_MIN), max(1.0, (time.time() - first) / 60))
        return round(recent[0] / minutes, 1), "live"
    tp = jobs.throughput(conn).get(stage.NAME) or {}
    if tp.get("per_min"):
        return float(tp["per_min"]), "last run"
    return None, None


def state_of(todo: int, waiting: str = "waiting_app") -> str:
    """The description run's state (a key of STATES). ``waiting`` is the state when nothing
    runs although descriptions are on and work is left: the app says "starting" (it starts
    one), "waiting_update" (its Update runs) or "waiting_disk"; the command line says that the
    app continues them."""
    info = stage.run_info()
    paused = stage.stop_requested()
    if info is not None:
        if paused:
            return "pausing"
        if stage.hold_active():
            return "waiting_update"
        st = str(info.get("state") or "running")
        return st if st in STATES else "running"
    if not todo:
        return "done"
    if paused:
        return "paused"
    if off_reason():
        return "off"
    if problem():
        return "model_problem"
    if stage.hold_active():
        return "waiting_update"
    return waiting


def status(conn: sqlite3.Connection, waiting: str = "waiting_app") -> dict[str, Any]:
    """What is described, what is left, how fast, when it will be done, and the run's state."""
    jobs.load_stages()
    ver = stage.stage_version()
    vis = _visible_sql()
    c = counts(conn)
    total, done = c["pictures"], c["described"]
    per_kind: dict[str, dict[str, int]] = {}
    for r in conn.execute(
            f"SELECT i.source_kind, i.kind, count(*) AS n, count(sv.item_id) AS d FROM items i "  # noqa: S608
            f"LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = ? AND sv.version = ? "
            f"WHERE {vis} GROUP BY 1, 2", (stage.NAME, ver)):
        per_kind[f"{r['source_kind']}/{r['kind']}"] = {"pictures": r["n"], "described": r["d"]}
    q = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, count(*) AS n FROM jobs WHERE stage = ? GROUP BY status", (stage.NAME,))}
    running = stage.run_active()
    rate, rate_from = speed(conn, running)
    left = total - done
    hours = round(c["todo"] / rate / 60, 1) if rate else None
    state = state_of(c["todo"], waiting)
    if hours is not None and not c["todo"]:
        hours = None
    size = conn.execute("SELECT count(*), coalesce(sum(length(text) + length(search)), 0) FROM texts "
                        "WHERE kind IN (?, ?) AND origin = 'auto'", (stage.KIND, stage.KEYWORDS_KIND)).fetchone()
    return {
        "model": stage.model_name(), "version": ver, "pictures": total, "described": done, "left": left,
        "queued": q.get("queued", 0), "running_jobs": q.get("running", 0), "failed": q.get("failed", 0),
        "todo": c["todo"], "running": running, "model_loaded": stage.gpu_busy(), "paused": stage.stop_requested(),
        "auto": stage.auto_on(), "state": state, "state_text": STATES[state], "reason": explain(state, c["todo"]),
        "failed_pictures": c["failed"],
        "per_min": rate, "speed_from": rate_from, "hours_left": hours,
        "nights_left": round(hours / NIGHT_H, 1) if hours is not None else None,
        "per_kind": per_kind, "text_bytes": int(size[1]), "est_disk_gb": round(left * BYTES_PER_DESCRIPTION / GB, 2),
        "runner": jobs.lock_owner(),
    }


def set_auto(conn: sqlite3.Connection, on: bool) -> None:
    with db.transaction(conn):
        conn.execute("INSERT INTO settings_kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE "
                     "SET value = excluded.value", (stage.AUTO_KEY, "1" if on else "0"))


def request_stop(wait_s: float = 0.0) -> bool:
    """The user's pause: the stage stops within seconds (between requests), its pictures stay
    queued, and no run starts again until the user resumes (Resume, `vl caption run`). True if
    a description run was going (in any phase, model loaded or not)."""
    busy = stage.run_active()
    f = stage.stop_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.touch()
    end = time.monotonic() + wait_s
    while busy and time.monotonic() < end and stage.gpu_busy():
        time.sleep(0.5)
    return busy


def resume() -> bool:
    """End the user's pause. True if there was one."""
    f = stage.stop_file()
    was = f.exists()
    f.unlink(missing_ok=True)
    return was


def halt(wait_s: float = HALT_WAIT_S) -> bool:
    """`vl stop`: end a running description run without a user pause (the next app start
    resumes it). Holds the halt marker until the run has ended, at most ``wait_s`` seconds.
    True if a run was going."""
    busy = stage.run_active()
    if not busy:
        return False
    f = stage.halt_file()
    stage.write_marker(f)
    try:
        end = time.monotonic() + wait_s
        while time.monotonic() < end and stage.run_active():
            time.sleep(0.25)
    finally:
        stage.release_marker(f)
    return True


def disk_check(left: int) -> tuple[bool, str]:
    """Is there room for ``left`` more descriptions? With a sentence for the user."""
    free, disk = shutil.disk_usage(paths.root()).free, config.settings().disk
    text = diskuse.room(free)["text"]
    if free - left * BYTES_PER_DESCRIPTION >= disk.min_free_gb * GB:
        return True, text
    return False, f"{text} {PAGE_FILE}" if disk.floor_key == "disk.min_free_gb" else text  # it lies on Windows' own drive


def pick_sample(conn: sqlite3.Connection, n: int, seed: int = 43) -> list[tuple[int, str]]:
    """A stratified sample of visible pictures not yet described with the current version:
    (item id, stratum), strata in STRATA order, sizes scaled to n."""
    ver = stage.stage_version()
    rng = random.Random(seed)
    scale = n / sum(k for _, _, k in STRATA)
    out: list[tuple[int, str]] = []
    seen: set[int] = set()
    for label, cond, k in STRATA:
        want = max(1, round(k * scale))
        ids = [r[0] for r in conn.execute(
            f"SELECT i.id FROM items i LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = ? "  # noqa: S608
            f"WHERE {_visible_sql()} AND ({cond}) AND (sv.version IS NULL OR sv.version <> ?) ORDER BY i.id",
            (stage.NAME, ver))]
        ids = [i for i in ids if i not in seen]
        got = rng.sample(ids, min(want, len(ids)))
        seen.update(got)
        out += [(i, label) for i in got]
    if len(out) < n:  # a small library or sample: fill up from the visible pictures left
        rest = [r[0] for r in conn.execute(
            f"SELECT i.id FROM items i LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = ? "  # noqa: S608
            f"WHERE {_visible_sql()} AND (sv.version IS NULL OR sv.version <> ?) ORDER BY i.id", (stage.NAME, ver))
            if r[0] not in seen]
        out += [(i, "other") for i in rng.sample(rest, min(n - len(out), len(rest)))]
    return out[:n]


def queue_sample(conn: sqlite3.Connection, picked: list[tuple[int, str]]) -> int:
    """Queue the sample's jobs ahead of every other description, stratum by stratum."""
    ver = stage.stage_version()
    order = {label: k for k, (label, _, _) in enumerate(STRATA)}
    with db.transaction(conn):
        for item_id, label in picked:
            conn.execute(
                "INSERT INTO jobs (item_id, stage, version, status, priority, created_at) VALUES (?, ?, ?, 'queued', ?, ?) "
                "ON CONFLICT (item_id, stage) DO UPDATE SET version = excluded.version, status = 'queued', attempts = 0, "
                "error = NULL, priority = excluded.priority, created_at = excluded.created_at, started_at = NULL, "
                "finished_at = NULL WHERE jobs.status <> 'running'",
                (item_id, stage.NAME, ver, 1000 - order.get(label, 99), db.now()))
    return len(picked)


def _stop_watch(ev: threading.Event, why: dict[str, str], own: threading.Event) -> None:
    """Set ``ev`` (the runner's stop) as soon as descriptions must stop, and say why."""
    def watch() -> None:
        while not ev.is_set():
            r = "stop" if own.is_set() else stage.halt_reason()
            if r:
                why.setdefault("reason", r)
                if r == "update":  # said before the queue is handed over, not after
                    _set_state("waiting_update")
                ev.set()
                return
            time.sleep(WAIT_POLL_S)
    threading.Thread(target=watch, name="vl-caption-stop", daemon=True).start()


def _set_state(state: str, **extra: Any) -> None:
    """Rewrite this run's marker with its state (the panel and `vl caption status` show it)."""
    stage.write_marker(stage.run_marker_file(), state=state, **extra)


def _wait(own: threading.Event, until: Any) -> str | None:
    """Wait until ``until()`` is true. A reason to stop ends the wait early and is returned:
    "paused" (the user) or "stop"; a hold only keeps ``until`` false."""
    while True:
        if own.is_set():
            return "stop"
        r = stage.halt_reason()
        if r in ("paused", "stop"):
            return r
        if until():
            return None
        time.sleep(WAIT_POLL_S)


def _merge(acc: jobs.RunSummary | None, s: jobs.RunSummary) -> jobs.RunSummary:
    if acc is None:
        return s
    acc.done += s.done
    acc.failed += s.failed
    acc.retried += s.retried
    acc.recovered += s.recovered
    acc.pool_restarts += s.pool_restarts
    for name, st in s.per_stage.items():
        a = acc.per_stage.setdefault(name, {"done": 0, "failed": 0, "first": st["first"], "last": st["last"]})
        a["done"] += st["done"]
        a["failed"] += st["failed"]
        a["last"] = st["last"]
    acc.stopped, acc.error, acc.paused = s.stopped, s.error, s.paused
    return acc


def report(summary: jobs.RunSummary, seconds: float) -> dict[str, Any]:
    """Speed of this process's run: overall, per kind of picture (busy time of each kind's
    requests over the run's parallel slots), model load, GPU memory, temperature, power."""
    st = list(stage.STATS)
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in st:
        by[s["label"]].append(s)
    span = (max(s["t1"] for s in st) - min(s["t0"] for s in st)) if st else 0.0
    busy_all = sum(s["t1"] - s["t0"] for s in st) or 1e-9
    per_kind = {}
    for label, rows in sorted(by.items()):
        busy = sum(r["t1"] - r["t0"] for r in rows)
        # a kind's share of the wall time = its share of the requests' busy time
        wall = span * busy / busy_all
        per_kind[label] = {"n": len(rows), "per_min": round(60 * len(rows) / wall, 1) if wall else None,
                           "mean_request_s": round(busy / len(rows), 2),
                           "mean_tokens_in": round(statistics.mean([r["prompt_n"] or 0 for r in rows])),
                           "mean_tokens_out": round(statistics.mean([r["predicted_n"] or 0 for r in rows])),
                           "retried": sum(1 for r in rows if r["tries"] > 1)}
    g = list(stage.GPU_SAMPLES)
    ds = summary.per_stage.get(stage.NAME) or {}
    return {
        "done": int(ds.get("done", 0)), "failed": int(ds.get("failed", 0)), "jobs_done": summary.done,
        "jobs_failed": summary.failed, "stopped": summary.stopped, "seconds": round(seconds, 1),
        "described": len(st), "per_min": round(60 * len(st) / span, 1) if span else None,
        "per_kind": per_kind, "load_s": stage._STATE.get("load_s"),  # noqa: SLF001
        "vram_model_mb": stage._STATE.get("vram_model_mb"),  # noqa: SLF001
        "gpu": {"vram_used_max_mb": max((x.get("used_mb", 0) for x in g), default=None),
                "vram_total_mb": max((x.get("total_mb", 0) for x in g), default=None),
                "temp_max_c": max((x.get("temp_c", 0) for x in g), default=None),
                "power_mean_w": round(statistics.mean([x.get("power_w", 0) for x in g]), 1) if g else None,
                "util_mean_pct": round(statistics.mean([x.get("util_pct", 0) for x in g]), 1) if g else None},
        "kinds": dict(Counter(s["label"] for s in st)),
    }


def run(sample: int | None = None, limit: int | None = None, seed: int = 43,
        say: Any = print, executor: str = "process", keep_going: bool = False,
        stop: threading.Event | None = None) -> dict[str, Any]:
    """Describe pictures now. Raises jobs.Busy when another run holds the queue.

    An Update's processing (hold marker) makes the run step aside and wait; it goes on by
    itself afterwards. ``keep_going`` (the app's background run, server.Describer) also waits
    out a GPU that other programs use, and never ends the user's pause (only the user does).
    ``stop`` ends the run (the app closing); so does its process's stop file (jobs.STOP_ENV)."""
    f = stage.run_marker_file()
    if not stage.claim_marker(f):  # first, before planning: a second run in that window stops here
        raise jobs.Busy("a description run is already going (vl caption status)")
    try:
        owner = jobs.lock_owner()
        if owner is not None:
            raise jobs.Busy(f"another run is processing the queue (pid {owner.get('pid')}, since {owner.get('started')})")
        return _run(sample, limit, seed, say, executor, keep_going, stop or threading.Event())
    finally:
        stage.release_marker(f)


def _run(sample: int | None, limit: int | None, seed: int, say: Any, executor: str, keep_going: bool,
         own: threading.Event) -> dict[str, Any]:
    if executor == "process":
        llama.tie_children_to_this_process()  # a closed console window leaves no worker behind
    if not keep_going:
        stage.stop_file().unlink(missing_ok=True)  # a run started by hand is the user's "go on"
        if not stage.card_fits():
            say("This PC has no graphics card that can write descriptions, so the processor may have to do it: "
                "that takes minutes for each picture.")
    stage.STATS.clear()
    stage.GPU_SAMPLES.clear()
    stage.STOPS.append(own)
    picked: list[tuple[int, str]] = []
    summary: jobs.RunSummary | None = None
    reason: str | None = None
    t0 = time.monotonic()
    try:
        first = True
        while True:
            _set_state("running")
            conn = db.open_db()
            try:
                if sample and first:
                    picked = pick_sample(conn, sample, seed)
                    queue_sample(conn, picked)
                    say(f"Describing a sample of {len(picked)} pictures: "
                        + ", ".join(f"{k} {v}" for k, v in Counter(lb for _, lb in picked).items()))
                    names = [stage.NAME]
                elif not sample:
                    names = list(dict.fromkeys(jobs.default_names() + [stage.NAME]))
                    queued = jobs.plan(conn, names)
                    if first:
                        say(f"Queued {sum(queued.values())} new job(s); descriptions waiting: "
                            f"{jobs.pending(conn, [stage.NAME])}")
            finally:
                conn.close()
            first = False
            ev = threading.Event()
            why: dict[str, str] = {}
            stage.LAST_HALT.clear()
            stage.PROBLEM.clear()
            _stop_watch(ev, why, own)
            try:
                s = jobs.Runner(names, limit=len(picked) if sample else limit, say=say, stop=ev,
                                replan=not sample, executor=executor).run()
            except jobs.Busy:
                # another runner took the queue between two rounds (an Update's processing):
                # wait until it is done, then go on
                ev.set()
                if sample or limit:
                    raise
                _set_state("waiting_update")
                reason = _wait(own, lambda: jobs.lock_owner() is None and not stage.hold_active())
                if reason:
                    break
                continue
            finally:
                ev.set()
            summary = _merge(summary, s)
            reason = why.get("reason") or (stage.LAST_HALT.get("reason") if stage.NAME in s.paused else None)
            if s.stopped == "interrupt":
                reason = "stop"
            if reason == "update" and not (sample or limit):
                say("Descriptions step aside for an update; they go on when it is done.")
                _set_state("waiting_update")
                reason = _wait(own, lambda: not stage.hold_active() and jobs.lock_owner() is None)
                if reason:
                    break
                continue
            if reason or s.stopped in ("disk", "error", "limit") or sample or limit:
                break
            if stage.NAME in s.paused and stage.PROBLEM.get("kind") == "gpu" and keep_going:
                # other programs hold the GPU's memory: wait, then try again (a broken model
                # ends the run instead: reloading it every few minutes would not help)
                say(f"Descriptions wait: {stage.PROBLEM['reason']}. Trying again in {GPU_RETRY_S:g} s.")
                _set_state("waiting_gpu", reason=stage.PROBLEM["reason"])
                end = time.monotonic() + GPU_RETRY_S
                reason = _wait(own, lambda: time.monotonic() >= end and not stage.hold_active())
                if reason:
                    break
                continue
            break
    finally:
        stage.STOPS.remove(own)
    summary = summary or jobs.RunSummary(stopped="stop")
    out = report(summary, time.monotonic() - t0)
    out["sample"] = [{"item_id": i, "stratum": lb} for i, lb in picked] if sample else None
    out["paused"] = stage.stop_requested()
    out["stopped_by"] = reason or ""
    if stage.NAME in summary.paused and not reason:
        kind = stage.PROBLEM.get("kind") or "model"
        text = stage.PROBLEM.get("reason") or f"The description model could not work ({summary.paused[stage.NAME]})."
        out["model_problem"] = text
        out["problem"] = {"kind": kind, "reason": text}
        if kind == "model":  # the app and `vl caption status` explain it until a run works again
            stage.write_marker(stage.problem_file(), kind=kind, reason=text, model=stage.model_name())
    elif out["done"]:
        stage.problem_file().unlink(missing_ok=True)
    return out
