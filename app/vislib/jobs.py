"""Persistent job queue and stage runner.

* A **stage** is one idempotent step per item (thumb, color, phash, extract, embed, ...)
  with a version. ``stage_versions`` records which version each item has; :func:`plan`
  queues only items whose version is missing or outdated, so a version bump re-queues
  that stage alone and the library stays usable meanwhile (old results stay until
  replaced). The runner plans again whenever its queue drains, so one run carries items
  through a whole chain of dependent stages (extract -> thumb -> ...).
* Work splits in two: ``compute(payload)`` runs in a worker (CPU stages in a pool of
  ``workers.cpu`` processes, GPU stages one at a time in a single GPU worker thread) and
  never touches the database; ``save(conn, payload, result)`` runs in the runner's main
  thread, the only writer, in one short transaction with the job status and the stage
  version.
* One runner at a time: it holds an OS lock on ``data/ingest.lock`` (released by Windows
  when the process dies, so a crash never leaves a stale lock). Whoever takes the lock
  first puts every ``running`` job back to ``queued`` (they belonged to a runner that is
  gone). Closing the app mid-run loses at most the jobs in flight.
* A failing job is retried up to ``stage.max_attempts`` times, then marked ``failed`` with
  its error (``vl errors``, ``vl errors --retry``). A worker process that crashes breaks
  the pool: the runner rebuilds it and runs the affected jobs one at a time, so only the
  job that really crashes is charged. Free disk is checked before each batch; below
  ``disk.min_free_gb`` the runner pauses with a clear message.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import shutil
import sqlite3
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config, db, log, paths
from .trouble import told

STOP_ENV = "VL_STOP_FILE"  # set by the app's server for its child processes (runtime only)


def stop_requested() -> bool:
    """True when the app asked its `vl import` / `vl ingest` child to stop: the file named
    by VL_STOP_FILE exists. Both stop between files or jobs, so nothing is left half done."""
    f = os.environ.get(STOP_ENV)
    return bool(f) and os.path.exists(f)


def stop_event() -> threading.Event:
    """An event that is set once stop_requested() becomes true (checked twice a second)."""
    ev = threading.Event()
    if os.environ.get(STOP_ENV):
        def watch() -> None:
            while not ev.is_set():
                if stop_requested():
                    ev.set()
                    return
                time.sleep(0.5)
        threading.Thread(target=watch, name="vl-stop-watch", daemon=True).start()
    return ev

LOCK_NAME = "ingest.lock"
LOCK_OFFSET = 1 << 20  # the locked byte lies past the JSON, so other processes can still read it
GB = 1024**3
MIN_ITEMS_FOR_RATE = 20  # smaller runs do not replace a throughput measurement
REPLAN_S = 60.0  # a busy runner plans again this often, so a long stage never holds back new work
REPLAN_SOON_S = 5.0  # ... and the stages waiting on another stage this soon after it finished jobs
# texts written by an opt-in stage, which does not run again by itself when its picture changes:
# they go with the stage's result (reset_items, forget) so nothing stale is shown or searched
OPT_IN_TEXTS = ("vlm_caption", "keywords")


class StagePause(RuntimeError):
    """Not the item's fault: the stage cannot work now. Its jobs go back to the queue
    uncharged and the stage sits out the rest of the run; the next run tries again."""


class ModelLoadError(StagePause):
    """A GPU stage's model could not be loaded (out of VRAM, missing files)."""


class GpuBusy(StagePause):
    """The GPU ran out of memory while working (another program, or a test, holds VRAM)."""


class Busy(RuntimeError):
    """Another runner (the app's server or another `vl ingest`) is processing the queue."""


@dataclass(frozen=True)
class Stage:
    """One processing step. ``where`` is an SQL condition on ``items i`` choosing the items
    the stage applies to; items whose original is missing or that are metadata-only are
    left out unless ``needs_original`` is False. ``compute`` must be a module-level
    function (it runs in another process); ``save`` writes its result in the main thread."""

    name: str
    version: str
    device: str  # "cpu" | "gpu"
    where: str
    compute: Callable[[dict[str, Any]], Any]
    save: Callable[[sqlite3.Connection, dict[str, Any], Any], None]
    payload: Callable[[sqlite3.Connection, sqlite3.Row], dict[str, Any]] | None = None
    after: tuple[str, ...] = ()
    max_attempts: int = 3
    open: Callable[[], None] | None = None  # GPU stages: load the model (in the GPU thread)
    close: Callable[[], None] | None = None  # GPU stages: free VRAM before another model loads
    priority: int = 0
    needs_original: bool = True
    # The version may depend on settings (thumb size and format): read again on every load
    version_of: Callable[[], str] | None = None
    # ... and so may the items it applies to (segmentation)
    where_of: Callable[[], str] | None = None
    # GPU stages that work in batches (embeddings). ``prepare(payload)`` is a
    # module-level function run in the CPU pool (decode and resize the original), so the
    # GPU never waits on file reading; ``compute`` then gets a list of (payload, prepared)
    # pairs, at most ``batch`` long, and returns one result per pair in the same order (an
    # exception instance in a slot fails that job alone).
    prepare: Callable[[dict[str, Any]], Any] | None = None
    batch: int = 1
    # A stage that runs only when asked for by name (`vl caption run`, `vl ingest --stage S`)
    # or while this returns True: long GPU work the user starts on purpose.
    # Runs of all stages (`vl ingest`, the app's Update) leave it alone otherwise.
    default_run: Callable[[], bool] | None = None
    # SQL expression on ``items i`` giving each job's priority (the order of work inside the
    # stage); the stage's ``priority`` when None. Keep it within the stage's own band.
    priority_sql: str | None = None

    def __post_init__(self) -> None:
        if self.device not in ("cpu", "gpu"):
            raise ValueError(f"stage {self.name}: device must be cpu or gpu")
        if self.batch < 1:
            raise ValueError(f"stage {self.name}: batch must be at least 1")
        if (self.prepare is not None or self.batch > 1) and self.device != "gpu":
            raise ValueError(f"stage {self.name}: prepare and batch are for GPU stages")

    @property
    def batched(self) -> bool:
        """compute() takes a list of (payload, prepared) pairs and returns a list."""
        return self.prepare is not None or self.batch > 1


STAGES: dict[str, Stage] = {}


def register(stage: Stage) -> Stage:
    STAGES[stage.name] = stage
    return stage


def unregister(name: str) -> None:
    STAGES.pop(name, None)


# DB-only bookkeeping that runs whenever a run has drained the queue (quality tiers)
SWEEPS: list[Callable[[sqlite3.Connection], Any]] = []


def register_sweep(fn: Callable[[sqlite3.Connection], Any]) -> None:
    if fn not in SWEEPS:
        SWEEPS.append(fn)


def sweep(conn: sqlite3.Connection) -> None:
    for fn in SWEEPS:
        fn(conn)


def load_stages() -> dict[str, Stage]:
    """Import the real stage modules (they register themselves) and return the registry."""
    from . import stages  # noqa: F401, PLC0415 - stage modules register on import
    for st in STAGES.values():
        if st.version_of is not None:
            object.__setattr__(st, "version", st.version_of())  # Stage is frozen; only these fields follow settings
        if st.where_of is not None:
            object.__setattr__(st, "where", st.where_of())
    return STAGES


# ------------------------------------------------------------------ planning

def _in_default_run(st: Stage) -> bool:
    if st.default_run is None:
        return True
    try:
        return bool(st.default_run())
    except Exception:  # noqa: BLE001 - a stage that cannot tell stays out of runs it was not asked into
        return False


def default_names() -> list[str]:
    """The stages a run of all stages (`vl ingest`, the app's Update) processes."""
    return [s.name for s in load_stages().values() if _in_default_run(s)]


def _select(names: Iterable[str] | None) -> list[Stage]:
    reg = load_stages()
    if names is None:
        return [s for s in reg.values() if _in_default_run(s)]
    names = list(names)
    unknown = [n for n in names if n not in reg]
    if unknown:
        raise KeyError(f"unknown stage(s): {', '.join(unknown)}; known: {', '.join(reg) or 'none yet'}")
    return [reg[n] for n in names]


def _q(s: str) -> str:
    return s.replace("'", "''")


def due_where(st: Stage) -> str:
    """The SQL condition (on ``items i``, ``stage_versions sv`` and ``jobs j`` of this stage,
    bound as ``:stage`` and ``:ver``) of the items the planner queues for a stage."""
    deps = "".join(
        f" AND EXISTS (SELECT 1 FROM stage_versions d WHERE d.item_id = i.id AND d.stage = '{_q(dep)}'"
        f" AND d.version = '{_q(STAGES[dep].version)}')"
        for dep in st.after if dep in STAGES)
    base = " AND i.source_missing = 0 AND i.metadata_only = 0" if st.needs_original else ""
    return f"""({st.where}){base}
              AND (sv.version IS NULL OR sv.version <> :ver)
              AND (j.id IS NULL OR (j.status <> 'running'
                                    AND (j.version <> :ver OR j.status IN ('done', 'cancelled'))))
              {deps}"""


def plan(conn: sqlite3.Connection, names: Iterable[str] | None = None) -> dict[str, int]:
    """Queue every item whose stage version is missing or outdated (and whose ``after``
    stages are current). Running jobs are left alone; failed jobs of the same version stay
    failed until ``vl errors --retry``. Returns the jobs queued per stage."""
    out: dict[str, int] = {}
    now = db.now()
    for st in _select(names):
        sql = f"""
            INSERT INTO jobs (item_id, stage, version, status, priority, created_at)
            SELECT i.id, :stage, :ver, 'queued', {st.priority_sql or ':prio'}, :now
            FROM items i
            LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = :stage
            LEFT JOIN jobs j ON j.item_id = i.id AND j.stage = :stage
            WHERE {due_where(st)}
            ON CONFLICT (item_id, stage) DO UPDATE SET
              version = excluded.version, status = 'queued', attempts = 0, error = NULL,
              priority = excluded.priority, created_at = excluded.created_at,
              started_at = NULL, finished_at = NULL
        """  # noqa: S608 - stage definitions are code, not user input
        with db.transaction(conn):
            if st.where == "0":  # it can do nothing now (its model is not here): nothing waits for it either
                conn.execute("DELETE FROM jobs WHERE stage = ? AND status = 'queued'", (st.name,))
            cur = conn.execute(sql, {"stage": st.name, "ver": st.version, "prio": st.priority, "now": now})
        out[st.name] = cur.rowcount
    return out


def reset_items(conn: sqlite3.Connection, item_ids: Iterable[int]) -> None:
    """Forget stage results and jobs of items whose original changed or came back, so the
    next plan() processes them again (call inside a transaction)."""
    ids = [(i,) for i in item_ids]
    conn.executemany("DELETE FROM stage_versions WHERE item_id = ?", ids)
    _drop_opt_in_texts(conn, [i for (i,) in ids])
    conn.executemany("DELETE FROM jobs WHERE item_id = ? AND status <> 'running'", ids)
    # A job running right now works on the old original: its result must not be saved
    # (Runner._finish checks the status); the next plan() queues it again.
    conn.executemany("UPDATE jobs SET status = 'cancelled' WHERE item_id = ? AND status = 'running'", ids)


def forget(conn: sqlite3.Connection, item_ids: Iterable[int], stage: str) -> None:
    """Make one stage run again for these items (their version goes; a running job's result
    is not saved). Call inside a transaction."""
    ids = [(int(i), stage) for i in item_ids]
    conn.executemany("DELETE FROM stage_versions WHERE item_id = ? AND stage = ?", ids)
    if stage == "describe":
        _drop_opt_in_texts(conn, [i for i, _ in ids])
    conn.executemany("DELETE FROM jobs WHERE item_id = ? AND stage = ? AND status <> 'running'", ids)
    conn.executemany("UPDATE jobs SET status = 'cancelled' WHERE item_id = ? AND stage = ? AND status = 'running'", ids)


def _drop_opt_in_texts(conn: sqlite3.Connection, item_ids: list[int]) -> None:
    marks = ",".join("?" * len(OPT_IN_TEXTS))
    conn.executemany(f"DELETE FROM texts WHERE item_id = ? AND origin = 'auto' AND kind IN ({marks})",  # noqa: S608
                     [(i, *OPT_IN_TEXTS) for i in item_ids])


# ------------------------------------------------------------------ lock (held by the OS)

def lock_path() -> Path:
    return paths.data_dir() / LOCK_NAME


def _try_lock(fd: int) -> bool:
    os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
    try:
        if os.name == "nt":
            import msvcrt  # noqa: PLC0415

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl  # noqa: PLC0415

            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, LOCK_OFFSET)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
    try:
        if os.name == "nt":
            import msvcrt  # noqa: PLC0415

            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl  # noqa: PLC0415

            fcntl.lockf(fd, fcntl.LOCK_UN, 1, LOCK_OFFSET)
    except OSError:
        pass


def lock_owner(path: Path | None = None) -> dict[str, Any] | None:
    """The live process holding the lock (pid, start time), or None."""
    p = path or lock_path()
    if not p.exists():
        return None
    try:
        fd = os.open(p, os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        if _try_lock(fd):
            _unlock(fd)
            return None
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, 4096).split(b"\0", 1)[0]
        try:
            return json.loads(raw.decode("utf-8") or "{}") or {"pid": None}
        except ValueError:
            return {"pid": None}
    finally:
        os.close(fd)


class _Lock:
    def __init__(self, path: Path | None = None, what: str = "the queue is already being processed") -> None:
        self.fd: int | None = None
        self.path = path or lock_path()
        self.what = what

    def acquire(self) -> None:
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
        for wait in (0.02, 0.05, 0.1, 0.2, 0.0):  # somebody may only ask who holds it: that takes it for a moment
            if _try_lock(fd):
                break
            if not wait:
                os.close(fd)
                owner = lock_owner(p) or {}
                raise Busy(f"{self.what} (pid {owner.get('pid')}, since {owner.get('started')})")
            time.sleep(wait)
        body = json.dumps({"pid": os.getpid(), "started": db.now()}).encode("utf-8")
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, body + b"\0" * 64)
        self.fd = fd

    def release(self) -> None:
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"\0" * 128)  # no owner shown any more
        except OSError:
            pass
        _unlock(fd)
        os.close(fd)


# ------------------------------------------------------------------ payloads

def default_payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    """Picklable input for compute(): the item's fields plus its original as an absolute
    path (resolved now, under the current root; never stored)."""
    d = {k: item[k] for k in item.keys()}
    src = None
    if item["source_file_id"] is not None:
        sf = conn.execute("SELECT root_key, relpath FROM source_files WHERE id = ?",
                          (item["source_file_id"],)).fetchone()
        if sf is not None:
            src = paths.long_path(paths.from_rel(sf["root_key"], sf["relpath"]))
    d["source_path"] = src
    return d


# ------------------------------------------------------------------ runner

@dataclass
class _Flight:
    job_id: int
    item_id: int
    stage: Stage
    payload: dict[str, Any]
    attempts: int
    started: float
    prep: bool = False  # a batched GPU job whose prepare() runs in the CPU pool now
    prepared: Any = None

    @property
    def on_cpu(self) -> bool:
        """Runs in the CPU pool: a CPU stage, or a GPU stage's prepare step."""
        return self.stage.device == "cpu" or self.prep


@dataclass
class RunSummary:
    done: int = 0
    failed: int = 0
    retried: int = 0
    recovered: int = 0
    pool_restarts: int = 0
    seconds: float = 0.0
    per_stage: dict[str, dict[str, float]] = field(default_factory=dict)
    stopped: str = ""  # "", "limit", "stop", "disk", "interrupt", "error"
    error: str = ""
    paused: dict[str, str] = field(default_factory=dict)  # stages that sat out the rest of the run, and why


def _text_of(e: BaseException) -> str:
    """A job's error as it is stored: a file error without its folders, and not in the PC's language."""
    return (told(e) if isinstance(e, OSError) else "".join(traceback.format_exception_only(type(e), e)).strip())[:2000]


def _gpu_call(state: dict[str, Stage | None], st: Stage, payload: dict[str, Any]) -> Any:
    """Runs in the single GPU thread: one model loaded at a time."""
    cur = state.get("loaded")
    if cur is not st:
        if cur is not None and cur.close:
            cur.close()
        state["loaded"] = None
        if st.open:
            try:
                st.open()
            except Exception as e:  # noqa: BLE001 - reported as a model problem, not the item's
                raise ModelLoadError(f"the model of stage {st.name} could not be loaded: {told(e)}") from e
        state["loaded"] = st
    return st.compute(payload)


def _gpu_batch(state: dict[str, Stage | None], st: Stage, pairs: list[tuple[dict[str, Any], Any]]) -> list[Any]:
    """A batched GPU stage's compute in the single GPU thread; one result per pair."""
    out = _gpu_call(state, st, pairs)  # type: ignore[arg-type]
    if not isinstance(out, list) or len(out) != len(pairs):
        raise RuntimeError(f"stage {st.name} returned {type(out).__name__} for a batch of {len(pairs)}")
    return out


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


@contextmanager
def keep_awake() -> Iterator[bool]:
    """Keep Windows from idle sleep while the calling thread runs the queue.

    SetThreadExecutionState is per thread and ends with the thread or process, so a crash or a
    forced stop leaves no setting behind; the display may still turn off, and a user-chosen sleep
    (power button, lid) still works. No-op elsewhere. Yields whether the request was accepted."""
    ok = False
    if os.name == "nt":
        try:
            import ctypes
            ok = bool(ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            ok = False
    try:
        yield ok
    finally:
        if ok:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)  # type: ignore[attr-defined]


def put_off_sleep() -> bool:
    """Windows' idle time starts again from now, once. For files that arrive from the page: that
    work has no thread of its own that could keep the PC awake for its whole length."""
    if os.name != "nt":
        return False
    import ctypes
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(ES_SYSTEM_REQUIRED))  # type: ignore[attr-defined]


class Runner:
    """Process queued jobs until nothing is left to plan, ``limit`` jobs are started,
    ``stop`` is set, or free disk falls below the floor."""

    def __init__(self, names: Iterable[str] | None = None, limit: int | None = None,
                 executor: str = "process", say: Callable[[str], None] | None = None,
                 stop: threading.Event | None = None, replan: bool = True) -> None:
        self.stages = {s.name: s for s in _select(names)}
        self.limit = limit
        self.executor = executor
        self.say = say or (lambda m: None)
        self.stop = stop or threading.Event()
        self.replan = replan
        self.settings = config.settings()
        self.log = log.get("vislib.jobs")
        self._solo = 0  # after a pool crash: run this many CPU jobs one at a time
        self._off: set[str] = set()  # GPU stages whose model could not load: not claimed again this run
        self._unlocked: set[str] = set()  # stages that finished jobs others wait on ('after') since the last plan
        self._paused: dict[str, str] = {}  # the StagePause of each stage in _off (RunSummary.paused)

    # -- helpers
    def _disk_ok(self) -> bool:
        free = shutil.disk_usage(paths.root()).free / GB
        return free >= self.settings.disk.min_free_gb

    def _new_cpu_pool(self) -> cf.Executor:
        n = self.settings.workers_cpu
        return (cf.ProcessPoolExecutor(max_workers=n) if self.executor == "process"
                else cf.ThreadPoolExecutor(max_workers=n, thread_name_prefix="vl-cpu"))

    def _claim(self, conn: sqlite3.Connection, device: str, n: int, summary: RunSummary,
               busy: frozenset[int] = frozenset(), caps: dict[str, int] | None = None) -> list[_Flight]:
        """Start up to n queued jobs (at most ``caps[stage]`` of a stage). A job still in flight
        here (its item was reset and planned again while it ran) is not started twice: its old
        run finishes first and is dropped, and only then is the job claimed again, so the newer
        result always lands last."""
        names = [s.name for s in self.stages.values() if s.device == device and s.name not in self._off
                 and (caps is None or caps.get(s.name, 0) > 0)]
        if not names or n <= 0:
            return []
        marks = ",".join("?" * len(names))
        rows = conn.execute(
            f"SELECT j.id, j.item_id, j.stage, j.attempts FROM jobs j WHERE j.status = 'queued' AND j.stage IN ({marks}) "
            "ORDER BY j.priority DESC, j.id LIMIT ?", (*names, n + len(busy))).fetchall()  # noqa: S608
        rows = [r for r in rows if r["id"] not in busy]
        if caps is not None:
            left = dict(caps)
            kept = []
            for r in rows:
                if left.get(r["stage"], 0) > 0:
                    left[r["stage"]] -= 1
                    kept.append(r)
            rows = kept
        rows = rows[:n]
        flights: list[_Flight] = []
        for r in rows:
            st = self.stages[r["stage"]]
            with db.transaction(conn):
                item = conn.execute("SELECT * FROM items WHERE id = ?", (r["item_id"],)).fetchone()
                if item is None:
                    conn.execute("UPDATE jobs SET status = 'cancelled', finished_at = ? WHERE id = ?", (db.now(), r["id"]))
                    continue
                try:
                    payload = (st.payload or default_payload)(conn, item)
                except Exception as e:  # noqa: BLE001 - one bad item must not wedge the queue
                    text = _text_of(e)
                    conn.execute("UPDATE jobs SET status = 'failed', attempts = attempts + 1, error = ?, "
                                 "finished_at = ? WHERE id = ?", (f"preparing the job: {text}", db.now(), r["id"]))
                    summary.failed += 1
                    continue
                conn.execute("UPDATE jobs SET status = 'running', started_at = ?, attempts = attempts + 1 "
                             "WHERE id = ?", (db.now(), r["id"]))
            flights.append(_Flight(r["id"], r["item_id"], st, payload, r["attempts"] + 1, time.monotonic()))
        return flights

    def _model_failed(self, conn: sqlite3.Connection, flights: list[_Flight], err: BaseException) -> None:
        """A StagePause: its jobs go back uncharged, the stage rests this run."""
        self._requeue(conn, flights)
        name = flights[0].stage.name
        if name not in self._off:
            self._off.add(name)
            self._paused[name] = str(err)
            self.log.error("%s; stage %s paused for this run", err, name)
            self.say(f"Stage {name} paused: {err}. Its pictures stay queued for the next run.")

    @staticmethod
    def _dispatch(gpu_pool: cf.ThreadPoolExecutor | None, gpu_state: dict[str, Stage | None],
                  inflight: dict[cf.Future[Any], _Flight], batches: dict[cf.Future[Any], list[_Flight]],
                  ready: dict[str, list[_Flight]], off: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        """Hand prepared jobs to the GPU thread in batches: a full batch at once, a short one
        when nothing more of that stage is being prepared. At most two batches wait in the
        GPU thread, so prepared pictures never pile up in memory."""
        if gpu_pool is None:
            return
        for name, waiting in ready.items():
            if name in off:
                continue  # its model would not load: requeued when the run ends
            while waiting and len(batches) < 2:
                st = waiting[0].stage
                preparing = any(f.prep and f.stage.name == name for f in inflight.values())
                if len(waiting) < st.batch and preparing:
                    break
                group, waiting[:] = waiting[:st.batch], waiting[st.batch:]
                pairs = [(f.payload, f.prepared) for f in group]
                batches[gpu_pool.submit(_gpu_batch, gpu_state, st, pairs)] = group

    def _requeue(self, conn: sqlite3.Connection, flights: Iterable[_Flight]) -> None:
        """Back to the queue without counting the attempt (the job itself did not fail)."""
        ids = [(f.job_id,) for f in flights]
        if ids:
            with db.transaction(conn):
                conn.executemany("UPDATE jobs SET status = 'queued', started_at = NULL, "
                                 "attempts = max(attempts - 1, 0) WHERE id = ? AND status = 'running'", ids)

    def _finish(self, conn: sqlite3.Connection, fl: _Flight, result: Any, error: BaseException | None,
                summary: RunSummary) -> None:
        now = db.now()
        st = fl.stage
        stat = summary.per_stage.setdefault(st.name, {"done": 0, "failed": 0, "first": fl.started, "last": fl.started})
        stat["last"] = time.monotonic()
        if error is None:
            try:
                with db.transaction(conn):
                    still = conn.execute("UPDATE jobs SET status = 'done', error = NULL, finished_at = ? "
                                         "WHERE id = ? AND status = 'running'", (now, fl.job_id)).rowcount
                    if not still:  # the item was reset while this job ran: drop the stale result
                        return
                    st.save(conn, fl.payload, result)
                    conn.execute(
                        "INSERT INTO stage_versions (item_id, stage, version, done_at) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (item_id, stage) DO UPDATE SET version = excluded.version, done_at = excluded.done_at",
                        (fl.item_id, st.name, st.version, now))
                summary.done += 1
                stat["done"] += 1
                self._unlocked.add(st.name)
                return
            except Exception as e:  # noqa: BLE001 - a save error fails the job like a compute error
                error = e
        text = _text_of(error)
        final = fl.attempts >= st.max_attempts
        with db.transaction(conn):
            if not conn.execute("UPDATE jobs SET status = ?, error = ?, finished_at = ? WHERE id = ? AND status = 'running'",
                                ("failed" if final else "queued", text, now, fl.job_id)).rowcount:
                return  # reset while running: the next plan() starts it afresh
        if final:
            summary.failed += 1
            stat["failed"] += 1
            self.log.warning("job %s (%s, item %s) failed: %s", fl.job_id, st.name, fl.item_id, text)
        else:
            summary.retried += 1

    def _record_throughput(self, conn: sqlite3.Connection, summary: RunSummary) -> None:
        with db.transaction(conn):
            for name, s in summary.per_stage.items():
                n = int(s["done"] + s["failed"])
                busy = max(s["last"] - s["first"], 1e-3)
                key = f"throughput:{name}"
                if n < MIN_ITEMS_FOR_RATE and conn.execute("SELECT 1 FROM settings_kv WHERE key = ?", (key,)).fetchone():
                    continue  # a tiny run would replace a good measurement with noise
                conn.execute("INSERT INTO settings_kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE "
                             "SET value = excluded.value",
                             (key, json.dumps({"items": n, "seconds": round(busy, 2),
                                               "per_min": round(n / busy * 60, 1), "at": db.now()})))
            conn.execute("INSERT INTO settings_kv (key, value) VALUES ('last_ingest', ?) ON CONFLICT (key) DO UPDATE "
                         "SET value = excluded.value",
                         (json.dumps({"at": db.now(), "done": summary.done, "failed": summary.failed,
                                      "stopped": summary.stopped, "seconds": summary.seconds}),))

    # -- main loop
    def run(self) -> RunSummary:
        with keep_awake():  # a multi-night run (descriptions, big imports) must not stop at idle sleep
            return self._run()

    def _run(self) -> RunSummary:
        summary = RunSummary()
        t0 = time.monotonic()
        lock = _Lock()
        lock.acquire()
        conn: sqlite3.Connection | None = None
        cpu_pool: cf.Executor | None = None
        gpu_pool: cf.ThreadPoolExecutor | None = None
        gpu_state: dict[str, Stage | None] = {"loaded": None}
        inflight: dict[cf.Future[Any], _Flight] = {}  # CPU jobs, single GPU jobs, prepare steps
        batches: dict[cf.Future[Any], list[_Flight]] = {}  # batched GPU computes
        ready: dict[str, list[_Flight]] = {}  # prepared, waiting for their GPU batch
        unsubmitted: list[_Flight] = []
        handling: list[_Flight] = []  # popped from the sets above, not finished yet
        try:
            conn = db.open_db()
            with db.transaction(conn):
                summary.recovered = conn.execute(
                    "UPDATE jobs SET status = 'queued', started_at = NULL, attempts = max(attempts - 1, 0) "
                    "WHERE status = 'running'").rowcount
            if summary.recovered:
                self.log.info("recovered %d interrupted jobs", summary.recovered)
            ncpu = self.settings.workers_cpu
            use_gpu = any(s.device == "gpu" for s in self.stages.values()) and bool(self.settings.workers_gpu)
            if any(s.device == "cpu" or (use_gpu and s.prepare is not None) for s in self.stages.values()):
                cpu_pool = self._new_cpu_pool()
            if use_gpu:
                gpu_pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="vl-gpu")
            # GPU jobs in the pipeline at once: two single jobs, or two batches of a batched stage
            gpu_room = max([2] + [2 * s.batch for s in self.stages.values() if s.device == "gpu"])
            started = 0
            reported = 0
            last_plan = last_soon = time.monotonic()
            while True:
                if self.stop.is_set():
                    summary.stopped = "stop"
                    break
                room = None if self.limit is None else self.limit - started
                if not self._disk_ok():
                    summary.stopped = "disk"
                    self.say(f"Paused: free disk below {self.settings.disk.min_free_gb:g} GB (library.toml).")
                    break
                new: list[_Flight] = []
                flying = frozenset([f.job_id for f in inflight.values()]
                                   + [f.job_id for b in batches.values() for f in b]
                                   + [f.job_id for r in ready.values() for f in r])
                if cpu_pool is not None and any(s.device == "cpu" for s in self.stages.values()):
                    busy = sum(1 for f in inflight.values() if f.on_cpu)
                    want = (1 - busy) if self._solo else ncpu * 2 - busy
                    new += self._claim(conn, "cpu", want if room is None else min(want, room), summary, flying)
                if gpu_pool is not None:
                    load = (sum(1 for f in inflight.values() if f.stage.device == "gpu")
                            + sum(len(b) for b in batches.values()) + sum(len(r) for r in ready.values()))
                    want = gpu_room - load
                    if any(s.prepare is not None for s in self.stages.values() if s.device == "gpu"):
                        # prepare steps share the CPU pool: they get what the CPU stages (higher
                        # priority, claimed first) leave of its budget; one at a time after a crash
                        cap = 1 if self._solo else ncpu * 2
                        want = min(want, cap - sum(1 for f in inflight.values() if f.on_cpu)
                                   - sum(1 for f in new if f.stage.device == "cpu"))
                    left = None if room is None else room - len(new)
                    # each GPU stage keeps at most two of its own batches in the pipeline, so a
                    # stage with small batches (descriptions) never claims for a big one's room
                    caps = {}
                    for s_ in self.stages.values():
                        if s_.device == "gpu":
                            mine = (sum(1 for f in inflight.values() if f.stage is s_)
                                    + sum(len(b) for b in batches.values() if b and b[0].stage is s_)
                                    + len(ready.get(s_.name, [])))
                            caps[s_.name] = 2 * s_.batch - mine
                    new += self._claim(conn, "gpu", want if left is None else min(want, left), summary,
                                       flying | {f.job_id for f in new}, caps)
                unsubmitted = list(new)
                for fl in new:
                    if fl.stage.device == "cpu" or fl.stage.prepare is not None:
                        assert cpu_pool is not None
                        fl.prep = fl.stage.device == "gpu"
                        try:
                            fut = cpu_pool.submit(fl.stage.prepare if fl.prep else fl.stage.compute, fl.payload)  # type: ignore[arg-type]
                        except BrokenProcessPool:
                            # a worker died and the pool noticed before its futures told us:
                            # put the rest back uncharged; the broken futures are handled below
                            self._requeue(conn, unsubmitted)
                            unsubmitted = []
                            if not any(v.on_cpu for v in inflight.values()):
                                cpu_pool.shutdown(wait=False, cancel_futures=True)
                                cpu_pool = self._new_cpu_pool()
                                summary.pool_restarts += 1
                            break
                    elif fl.stage.batched:
                        ready.setdefault(fl.stage.name, []).append(fl)
                        unsubmitted.remove(fl)
                        started += 1
                        continue
                    else:
                        assert gpu_pool is not None
                        fut = gpu_pool.submit(_gpu_call, gpu_state, fl.stage, fl.payload)
                    inflight[fut] = fl
                    unsubmitted.remove(fl)
                    started += 1
                self._dispatch(gpu_pool, gpu_state, inflight, batches, ready, self._off)
                if self.replan and time.monotonic() - last_plan > REPLAN_S:
                    # a long stage keeps the pipeline busy for hours: newly due work joins now
                    last_plan = last_soon = time.monotonic()
                    self._unlocked.clear()
                    plan(conn, list(self.stages))
                elif self.replan and self._unlocked and time.monotonic() - last_soon > REPLAN_SOON_S:
                    # an import's next layer (colours after its thumbnails, auto-tags after its
                    # embeddings) is planned within seconds, not at the next full plan
                    waiting = [s.name for s in self.stages.values() if set(s.after) & self._unlocked]
                    self._unlocked.clear()
                    last_soon = time.monotonic()
                    if waiting:
                        plan(conn, waiting)
                if not inflight and not batches:
                    if room is not None and room <= 0:
                        summary.stopped = "limit"
                        break
                    last_plan = time.monotonic()
                    if self.replan and any(plan(conn, list(self.stages)).values()):
                        continue  # the next layer of dependent stages became ready
                    sweep(conn)
                    break
                done, _ = cf.wait(list(inflight) + list(batches), timeout=0.5, return_when=cf.FIRST_COMPLETED)
                broken: list[_Flight] = []
                for fut in done:
                    if fut in batches:
                        group = batches.pop(fut)
                        handling[:] = group
                        err = fut.exception()
                        if isinstance(err, StagePause):
                            self._model_failed(conn, group, err)
                            handling.clear()
                            continue
                        results = [None] * len(group) if err else fut.result()
                        for fl, res in zip(group, results, strict=True):
                            bad = err or (res if isinstance(res, BaseException) else None)
                            self._finish(conn, fl, None if bad else res, bad, summary)
                        handling.clear()
                        continue
                    fl = inflight.pop(fut)
                    handling[:] = [fl]
                    err = fut.exception()
                    if isinstance(err, StagePause):
                        self._model_failed(conn, [fl], err)
                        handling.clear()
                        continue
                    if isinstance(err, BrokenProcessPool):
                        broken.append(fl)
                        handling.clear()
                        continue
                    if self._solo and fl.on_cpu:
                        self._solo -= 1
                    if fl.prep and err is None:
                        fl.prep, fl.prepared = False, fut.result()
                        ready.setdefault(fl.stage.name, []).append(fl)
                        handling.clear()
                        continue
                    self._finish(conn, fl, None if err else fut.result(), err, summary)
                    handling.clear()
                if broken:
                    # a worker process died: every job in the pool fails the same way. Requeue them
                    # uncharged and run them one at a time, so only the real culprit gets charged.
                    others = [f for f in list(inflight.values()) if f.on_cpu]
                    for fut in [k for k, v in inflight.items() if v.on_cpu]:
                        inflight.pop(fut)
                    culprits = broken + others
                    if self._solo and len(culprits) == 1:
                        self._finish(conn, culprits[0], None, RuntimeError("the worker process crashed on this item"),
                                     summary)
                        self._solo = max(self._solo - 1, 0)
                    else:
                        self._requeue(conn, culprits)
                        self._solo = max(self._solo, len(culprits))
                    assert cpu_pool is not None
                    cpu_pool.shutdown(wait=False, cancel_futures=True)
                    cpu_pool = self._new_cpu_pool()
                    summary.pool_restarts += 1
                    self.log.warning("a worker process crashed; pool restarted, %d job(s) rerun one at a time",
                                     len(culprits))
                n = summary.done + summary.failed
                if n // 50 > reported // 50:
                    self.say(f"  {summary.done} done, {summary.failed} failed")
                reported = n
        except KeyboardInterrupt:
            summary.stopped = "interrupt"
        except Exception as e:
            summary.stopped, summary.error = "error", told(e)
            self.log.exception("runner stopped by an error")
            raise
        finally:
            for fut in list(inflight) + list(batches):
                fut.cancel()
            leftovers = list({f.job_id: f for f in (
                list(inflight.values()) + unsubmitted + handling + [f for b in batches.values() for f in b]
                + [f for r in ready.values() for f in r])}.values())
            for step in (
                lambda: conn is not None and self._requeue(conn, leftovers),
                lambda: cpu_pool is not None and cpu_pool.shutdown(wait=True, cancel_futures=True),
                lambda: gpu_pool is not None and gpu_pool.shutdown(wait=True, cancel_futures=True),
                lambda: (gpu_state.get("loaded") is not None and gpu_state["loaded"].close  # type: ignore[union-attr]
                         and gpu_state["loaded"].close()),  # type: ignore[union-attr]
                lambda: setattr(summary, "seconds", round(time.monotonic() - t0, 2)),
                lambda: summary.paused.update(self._paused),
                lambda: conn is not None and self._record_throughput(conn, summary),
                lambda: conn is not None and conn.close(),
                lock.release,
            ):
                try:
                    step()
                except Exception:  # noqa: BLE001 - every cleanup step runs, whatever failed before
                    self.log.exception("cleanup step failed")
        return summary


# ------------------------------------------------------------------ reports

def counts(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for r in conn.execute("SELECT stage, status, count(*) AS n FROM jobs GROUP BY stage, status"):
        out.setdefault(r["stage"], {"queued": 0, "running": 0, "done": 0, "failed": 0, "cancelled": 0})[r["status"]] = r["n"]
    return out


def throughput(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    out = {}
    for r in conn.execute("SELECT key, value FROM settings_kv WHERE key LIKE 'throughput:%'"):
        try:
            out[r["key"].split(":", 1)[1]] = json.loads(r["value"])
        except ValueError:
            continue
    return out


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    """Queue per stage, measured throughput, ETA, the running runner, last import and
    ingest, item counts (`vl status`). Stages on one device interleave, so the
    device's time left is its slowest stage's; CPU and GPU run side by side."""
    c = counts(conn)
    tp = throughput(conn)
    stages = {}
    device_eta: dict[str, float] = {}
    unknown = False
    for name in sorted(set(c) | set(STAGES)):
        q = c.get(name, {}).get("queued", 0) + c.get(name, {}).get("running", 0)
        rate = tp.get(name, {}).get("per_min")
        eta = None if q and not rate else (round(q / rate, 1) if q else 0.0)
        dev = STAGES[name].device if name in STAGES else "cpu"
        optional = name in STAGES and STAGES[name].default_run is not None
        if q and eta is None and not optional:
            unknown = True
        if eta and not optional:  # an opt-in stage (descriptions) reports its own time, apart
            device_eta[dev] = max(device_eta.get(dev, 0.0), eta)
        stages[name] = {**c.get(name, {"queued": 0, "running": 0, "done": 0, "failed": 0, "cancelled": 0}),
                        "version": STAGES[name].version if name in STAGES else None,
                        "per_min": rate, "eta_min": eta, "optional": optional}
    items = {f"{r['source_kind']}/{r['kind']}": r["n"] for r in conn.execute(
        "SELECT source_kind, kind, count(*) AS n FROM items GROUP BY source_kind, kind ORDER BY source_kind, kind")}
    last_imp = conn.execute("SELECT started_at, finished_at, mode, dry_run, counts_json, error FROM import_runs "
                            "WHERE dry_run = 0 ORDER BY id DESC LIMIT 1").fetchone()
    li = conn.execute("SELECT value FROM settings_kv WHERE key = 'last_ingest'").fetchone()
    return {
        "stages": stages,
        "eta_min": None if unknown else round(max(device_eta.values(), default=0.0), 1),
        "runner": lock_owner(),
        "items": items,
        "items_total": sum(items.values()),
        "last_import": dict(last_imp) if last_imp else None,
        "last_ingest": json.loads(li["value"]) if li else None,
    }


def errors(conn: sqlite3.Connection, stage: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    sql = ("SELECT j.id, j.stage, j.version, j.attempts, j.error, j.finished_at, i.item_key, i.title "
           "FROM jobs j JOIN items i ON i.id = j.item_id WHERE j.status = 'failed'")
    args: list[Any] = []
    if stage:
        sql += " AND j.stage = ?"
        args.append(stage)
    sql += " ORDER BY j.finished_at DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in conn.execute(sql, args)]


def retry(conn: sqlite3.Connection, stage: str | None = None) -> int:
    with db.transaction(conn):
        if stage:
            cur = conn.execute("UPDATE jobs SET status = 'queued', attempts = 0, error = NULL, finished_at = NULL "
                               "WHERE status = 'failed' AND stage = ?", (stage,))
        else:
            cur = conn.execute("UPDATE jobs SET status = 'queued', attempts = 0, error = NULL, finished_at = NULL "
                               "WHERE status = 'failed'")
    return cur.rowcount


def has_due(conn: sqlite3.Connection, names: Iterable[str] | None = None) -> bool:
    """Is there work the planner would queue now (for example colours whose thumbnail just
    got done)? Stops at the first such item of each stage."""
    for st in _select(names):
        sql = (f"SELECT 1 FROM items i LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = :stage "  # noqa: S608
               f"LEFT JOIN jobs j ON j.item_id = i.id AND j.stage = :stage WHERE {due_where(st)} LIMIT 1")
        if conn.execute(sql, {"stage": st.name, "ver": st.version}).fetchone():
            return True
    return False


def pending(conn: sqlite3.Connection, names: Iterable[str] | None = None) -> int:
    """Queued plus running jobs of these stages."""
    c = counts(conn)
    keys = list(names) if names is not None else list(c)
    return sum(c.get(n, {}).get("queued", 0) + c.get(n, {}).get("running", 0) for n in keys)
