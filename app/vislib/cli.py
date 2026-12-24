"""`vl` command line. Run through vl.cmd / vl.sh, never directly."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__, doctor, log, models, paths
from .trouble import said, told, trouble

COMMANDS = ("add", "autotag", "backup", "bring-back", "caption", "cleanup-downloads", "copy-to", "copy-verify", "db", "doctor", "drives", "errors", "import", "ingest", "make-main", "models", "relocate-check",
            "restore", "samples", "screenshot", "serve", "shortcut", "smoke", "spreads", "stats", "status", "stop", "test", "vectors", "dups", "verify-copy", "version", "watch", "web")


def _emit(obj: Any, as_json: bool, text: str) -> None:
    if as_json:
        sys.stdout.write(json.dumps(obj, ensure_ascii=True, indent=1) + "\n")
    else:
        sys.stdout.write(text + "\n")


def cmd_doctor(a: argparse.Namespace) -> int:
    res = doctor.run(quick=a.quick, fix=a.fix)
    log.get("vislib.doctor").info("doctor quick=%s fix=%s ok=%s", a.quick, a.fix, res["ok"])
    mark = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
    lines = [f"Visual Library doctor: {res['root']}"]
    for c in res["checks"]:
        fixed = f" (fixed: {', '.join(c['fixed'])})" if c["fixed"] else ""
        lines.append(f"  {mark[c['status']]} {c['name']}: {c['detail']}{fixed}")
    lines.append("Result: " + ("healthy" if res["ok"] else "problems found"))
    _emit(res, a.json, "\n".join(lines))
    return 0 if res["ok"] else 1


_SUMMARY = re.compile(r"(\d+) (passed|failed|skipped|errors?|deselected|xfailed|xpassed)")


def _test_env() -> dict[str, str]:
    """VL_TESTING=1 and NO VL_ROOT: outside the autouse temp-root fixture paths.root()
    refuses instead of falling back to the real library."""
    env = dict(os.environ, VL_TESTING="1")
    env.pop("VL_ROOT", None)
    return env


def _pytest_summary(stdout: str) -> tuple[str, dict[str, int]]:
    for line in reversed(stdout.splitlines()):
        found = _SUMMARY.findall(line)
        if found and (" in " in line or "passed" in line or "failed" in line or "error" in line):
            counts: dict[str, int] = {}
            for n, kind in found:
                counts["errors" if kind.startswith("error") else kind] = int(n)
            return line.strip(" =\t"), counts
    return "", {}


# pytest options that could point it at the real library (it empties --basetemp first)
# or swap the safe-test conftest out.
_REFUSED_PYTEST = ("--basetemp", "--rootdir", "-c", "--config-file", "--confcutdir", "--noconftest", "-p")


def cmd_test(a: argparse.Namespace) -> int:
    for x in a.extra:
        if any(x == r or x.startswith(r + "=") or (r == "-p" and x.startswith("-p")) for r in _REFUSED_PYTEST):
            sys.stderr.write(f"vl test refuses {x}: tests always use their own temp folders.\n")
            return 2
    app_dir = paths.code_root() / "app"
    cache = paths.code_root() / "data" / "cache" / "pytest"
    args = [sys.executable, "-m", "pytest", "-q", "-o", f"cache_dir={cache}"]
    if a.k:
        args += ["-k", a.k]
    args += a.extra
    env = _test_env()
    if not a.json:
        return subprocess.call(args, cwd=app_dir, env=env)
    p = subprocess.run(args, cwd=app_dir, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    summary, counts = _pytest_summary(p.stdout or "")
    failed_lines = [ln for ln in (p.stdout or "").splitlines() if ln.startswith(("FAILED", "ERROR"))][:30]
    _emit({"ok": p.returncode == 0, "exit_code": p.returncode, "counts": counts,
           "summary": summary, "failures": failed_lines}, True, "")
    return p.returncode


def _passthrough(exe: Path, args: list[str]) -> int:
    """Run a runtime binary with the exact arguments (no shell re-parsing)."""
    if not exe.is_file():
        sys.stderr.write(f"{exe} is missing; double-click Repair Library.bat\n")
        return 3
    return subprocess.call([str(exe), *args])


def cmd_uv(args: list[str]) -> int:
    return _passthrough(paths.runtime_dir() / "bin" / "uv.exe", args)


def cmd_python(args: list[str]) -> int:
    return _passthrough(Path(sys.executable), args)


def cmd_models_list(a: argparse.Namespace) -> int:
    rows = [models.status(s, verify=a.verify) for s in models.REGISTRY.values()]
    lines = ["Models and runtimes (models/, runtime/bin/llama/):"]
    for r in rows:
        mark = "present" if r["present"] else r["problem"]
        lines.append(f"  {r['name']:<20} {r['role']:<10} {r['size_gb']:>6.2f} GB  {mark}")
    _emit({"ok": True, "models": rows}, a.json, "\n".join(lines))
    return 0


def cmd_models_download(a: argparse.Namespace) -> int:
    from . import jobs  # noqa: PLC0415

    try:
        specs = models.resolve(a.names)
    except KeyError as e:
        sys.stderr.write(f"{e.args[0]}\n")
        return 2
    todo = [s for s in specs if not models.status(s)["present"]]
    if not todo:
        _emit({"ok": True, "downloaded": [], "skipped": [models.cli_name(s) for s in specs]}, a.json,
              "Everything asked for is already present.")
        return 0
    have = {s.name: models.arrived(s) for s in todo}
    missing_gb = sum(s.size - have[s.name] for s in todo) / models.GB
    plan = models.disk_plan(models.room_for(todo))
    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    say(f"To download ({missing_gb:.2f} GB, from the official Hugging Face / GitHub pages):")
    for s in todo:
        say(f"  {models.cli_name(s):<20} {s.size / models.GB:6.2f} GB  {s.license}"
            + (f"  ({have[s.name] / models.GB:.2f} GB of it is here already)" if have[s.name] else ""))
    say(f"Disk: {plan['free_gb']} GB free now, {plan['free_after_gb']} GB after (floor {plan['floor_gb']:g}); "
        f"library {plan['library_gb']} -> {plan['library_after_gb']} GB (budget {plan['budget_gb']:g}).")
    if not plan["ok"]:
        _emit({"ok": False, "error": plan["reason"], "plan": plan}, a.json, f"Not downloading. {plan['reason']}")
        return 3
    if not a.yes:
        if not sys.stdin.isatty():
            _emit({"ok": False, "error": "needs --yes", "plan": plan}, a.json,
                  "Not downloading: confirm with --yes (no console to ask).")
            return 3
        try:
            answer = input(f"Download {missing_gb:.2f} GB now? [y/N] ")
        except EOFError:  # NUL counts as a console on Windows, but cannot answer
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            _emit({"ok": False, "error": "cancelled"}, a.json, "Cancelled.")
            return 1
    lock = jobs._Lock(models.lock_file())  # noqa: SLF001
    try:
        lock.acquire()
    except jobs.Busy:
        why = "Something is being downloaded for this library already. Wait until that is done, then try again."
        _emit({"ok": False, "error": why}, a.json, why)
        return 1
    done, failed, stopped = [], [], False
    try:
        with jobs.keep_awake():
            for s in todo:
                t0 = time.monotonic()
                try:
                    models.download(s, say, stop=jobs.stop_requested)
                    st = models.status(s)
                    if not st["present"]:
                        raise RuntimeError(st["problem"])
                    done.append({"name": models.cli_name(s), "seconds": round(time.monotonic() - t0)})
                    say(f"  ok {models.cli_name(s)} in {time.monotonic() - t0:.0f} s")
                except (models.Stopped, KeyboardInterrupt):
                    stopped = True
                    break
                except Exception as e:  # noqa: BLE001 - report each entry, keep going
                    if isinstance(e, models.DownloadError):
                        log.get("vislib.models").warning("download %s: %s", s.name, e)
                    else:
                        log.get("vislib.models").exception("download %s failed", s.name)
                    failed.append({"name": models.cli_name(s), "error": models.why(e)})
                    say(f"  FAILED {models.cli_name(s)}: {models.why(e)}")
    finally:
        lock.release()
    ok = not failed and not stopped
    _emit({"ok": ok, "downloaded": done, "failed": failed, "stopped": stopped}, a.json,
          f"Downloaded {len(done)}, failed {len(failed)}."
          + (" Stopped: what has arrived is kept, the same command goes on with it." if stopped else ""))
    return 0 if ok else 1


def cmd_models_remove(a: argparse.Namespace) -> int:
    try:
        specs = models.resolve(a.names)
    except KeyError as e:
        sys.stderr.write(f"{e.args[0]}\n")
        return 2
    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    present = [s for s in specs if s.dest().exists() or models.staging(s).exists()]
    if not present:
        _emit({"ok": True, "removed": []}, a.json, "Nothing to remove.")
        return 0
    if not a.yes:
        if not sys.stdin.isatty():
            _emit({"ok": False, "error": "needs --yes"}, a.json, "Not removing: confirm with --yes (no console to ask).")
            return 3
        try:
            answer = input(f"Remove {', '.join(models.cli_name(s) for s in present)}? It can be downloaded again. [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            _emit({"ok": False, "error": "cancelled"}, a.json, "Cancelled.")
            return 1
    removed, refused, freed = [], [], 0
    for s in present:
        try:
            n = models.remove(s)
            freed += n
            removed.append({"name": models.cli_name(s), "gb": round(n / models.GB, 2)})
            say(f"  removed {models.cli_name(s)} ({n / models.GB:.2f} GB)")
        except OSError as e:
            why = f"{trouble(e)}. Close the library first, then try again."
            refused.append({"name": models.cli_name(s), "error": why})
            say(f"  not removed {models.cli_name(s)}: {why}")
    log.get("vislib.models").info("removed %s, refused %s", removed, refused)
    _emit({"ok": not refused, "removed": removed, "refused": refused, "freed_gb": round(freed / models.GB, 2)},
          a.json, f"Removed {len(removed)}, freed {freed / models.GB:.2f} GB.")
    return 0 if not refused else 1


def cmd_status(a: argparse.Namespace) -> int:
    from . import db, jobs  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": True, "exists": False}, a.json, "No database yet: nothing imported.")
        return 0
    conn = db.open_db()
    try:
        jobs.load_stages()
        r = jobs.status(conn)
    finally:
        conn.close()
    lines = [f"Items: {r['items_total']}"] + [f"  {k:<28} {v}" for k, v in r["items"].items()]
    if r["stages"]:
        lines.append("Processing (queued / running / done / failed, speed, time left):")
        for name, s in r["stages"].items():
            speed = f"{s['per_min']:g}/min" if s["per_min"] else "speed not measured yet"
            eta = "" if not (s["queued"] or s["running"]) else (
                f", about {s['eta_min']:g} min left" if s["eta_min"] is not None else "")
            lines.append(f"  {name:<10} {s['queued']} / {s['running']} / {s['done']} / {s['failed']}, {speed}{eta}")
    else:
        lines.append("Processing: no stages yet.")
    lines.append(f"Runner: pid {r['runner']['pid']} since {r['runner']['started']}" if r["runner"] else "Runner: idle")
    if r["last_import"]:
        lines.append(f"Last import: {r['last_import']['started_at']} ({r['last_import']['mode']})")
    if r["last_ingest"]:
        li = r["last_ingest"]
        lines.append(f"Last processing run: {li['at']}: {li['done']} done, {li['failed']} failed")
    _emit({"ok": True, "exists": True, **r}, a.json, "\n".join(lines))
    return 0


def _left_to_do(stage: list[str] | None) -> int:
    """Jobs queued or running, or 1 if the planner would queue more now (an import's colours
    once its thumbnails are done): `vl ingest --wait` is done only when neither is left.
    Descriptions are never waited for: they are not part of a run of all stages."""
    from . import db, jobs  # noqa: PLC0415

    names = stage or jobs.default_names()
    conn = db.connect(readonly=True)
    try:
        return jobs.pending(conn, names) or int(jobs.has_due(conn, names))
    finally:
        conn.close()


HOLD_WAIT_S = 120.0  # how long `vl ingest` waits for a description run to step aside


def _description_run_holds(owner: dict[str, Any] | None) -> bool:
    """Is the queue's runner a description run (`vl caption run`, the app's background run)?"""
    from .stages import describe as describe_stage  # noqa: PLC0415

    info = describe_stage.run_info()
    return bool(owner and info and info.get("pid") and int(info["pid"]) == int(owner.get("pid") or -1))


def cmd_ingest(a: argparse.Namespace) -> int:
    from . import db, jobs  # noqa: PLC0415
    from .stages import describe as describe_stage  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    conn = db.open_db()
    try:
        try:
            if not a.stage or "thumb" in a.stage:
                from .stages import media  # noqa: PLC0415
                media.forget_lost(conn)
            queued = jobs.plan(conn, a.stage or None)
        except KeyError as e:
            _emit({"ok": False, "error": e.args[0]}, a.json, e.args[0])
            return 2
    finally:
        conn.close()
    total = sum(queued.values())
    say(f"Queued {total} new job(s): " + (", ".join(f"{k} {v}" for k, v in queued.items()) or "no stages yet"))
    # Descriptions are apart from Update: a run of the other stages makes a
    # description run step aside (the hold marker frees the queue and the GPU) and ends without
    # waiting for descriptions; they go on by themselves once this run is over.
    takes_over = describe_stage.NAME not in (a.stage or [])
    owner = jobs.lock_owner()
    if takes_over and _description_run_holds(owner) and not _left_to_do(a.stage):
        _adds_are_done(a)
        _emit({"ok": True, "queued": queued, "ran": False, "done": 0, "failed": 0, "seconds": 0, "stopped": ""},
              a.json, "Nothing new to process.")
        return 0
    hold = describe_stage.hold_file() if takes_over else None
    if hold is not None:
        describe_stage.write_marker(hold)
    try:
        return _ingest(a, queued, owner, say)
    finally:
        if hold is not None:
            describe_stage.release_marker(hold)


def _adds_are_done(a: argparse.Namespace) -> None:
    """A run of all stages went through: the added files that waited for it are ready."""
    if not a.stage and a.limit is None:
        from . import inbox  # noqa: PLC0415

        inbox.processed()


def _ingest(a: argparse.Namespace, queued: dict[str, int], owner: dict[str, Any] | None, say: Any) -> int:
    from . import config, jobs  # noqa: PLC0415

    if _description_run_holds(owner):
        say("Descriptions step aside for this update; they go on by themselves afterwards.")
        end = time.monotonic() + HOLD_WAIT_S
        while _description_run_holds(jobs.lock_owner()) and time.monotonic() < end:
            if jobs.stop_requested():
                _emit({"ok": False, "error": "stopped", "stopped": "stop", "queued": queued}, a.json, "Stopped.")
                return 1
            time.sleep(0.25)
        owner = jobs.lock_owner()
    if owner is not None:
        if not a.wait:
            _emit({"ok": True, "queued": queued, "runner": owner, "ran": False}, a.json,
                  f"The app is already processing (pid {owner.get('pid')}); it will pick these up.")
            return 0
        say("The app is processing; waiting until it is done ...")
        while jobs.lock_owner() is not None:
            if jobs.stop_requested():
                _emit({"ok": False, "error": "stopped", "stopped": "stop", "queued": queued}, a.json, "Stopped.")
                return 1
            left = _left_to_do(a.stage)
            if not left:
                break
            time.sleep(2)
        left = _left_to_do(a.stage)
        if not left:
            _adds_are_done(a)
            _emit({"ok": True, "queued": queued, "runner": owner, "ran": False, "waited": True}, a.json,
                  "The app finished these jobs.")
            return 0
        say(f"The app stopped with {left} job(s) left; processing them here.")
    for attempt in range(3):
        try:
            summary = jobs.Runner(a.stage or None, limit=a.limit, say=say, stop=jobs.stop_event()).run()
            break
        except jobs.Busy as e:
            # a description run took the queue just before this one: it steps aside (hold)
            if attempt < 2 and _description_run_holds(jobs.lock_owner()):
                end = time.monotonic() + HOLD_WAIT_S
                while _description_run_holds(jobs.lock_owner()) and time.monotonic() < end:
                    time.sleep(0.25)
                continue
            _emit({"ok": False, "error": str(e)}, a.json, str(e))
            return 1
    if not summary.stopped:
        _adds_are_done(a)
    r = {"ok": summary.failed == 0 and summary.stopped in ("", "limit"), "queued": queued, "ran": True,
         "done": summary.done, "failed": summary.failed, "recovered": summary.recovered,
         "seconds": summary.seconds, "stopped": summary.stopped, "per_stage": summary.per_stage}
    text = f"Processed {summary.done} job(s) in {summary.seconds:.0f} s, {summary.failed} failed."
    if summary.recovered:
        text += f" Resumed {summary.recovered} job(s) left by an interrupted run."
    if summary.stopped == "disk":
        floor = config.settings().disk.min_free_gb
        r["error"] = (f"Processing paused: less than {floor:g} GB of disk space is free. "
                      "Free some space, then update again.")
        text += " Paused: free disk space is below the floor (library.toml); free space and run again."
    if summary.failed:
        text += " See: vl errors"
    _emit(r, a.json, text)
    return 0 if r["ok"] else 1


def _add_lines(adds: list[dict[str, Any]]) -> list[str]:
    """What became of the files added by hand."""
    lines = []
    for x in adds:
        r = x.get("result")
        if r:
            what = ", ".join(f"{n} {k if n != 1 else k[:-1]}" for k, n in r["added"].items() if n) or "nothing new"
            lines.append(f"Added files ({x['id']}): {what}; {r['already']} already here, {r['failed_total']} with a problem.")
            lines += [f"  {f['name']}: {f['reason']}" + (" It is in the library, marked as damaged." if f.get("kept") else "")
                      for f in r["failed"][:20]]
        if x.get("error"):
            lines.append(f"Added files ({x['id']}): {x['error']}")
        elif x.get("stopped"):
            lines.append(f"Added files ({x['id']}): stopped, they go on next time.")
    return lines


def cmd_add(a: argparse.Namespace) -> int:
    from . import inbox, jobs  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    box, bid = inbox.Inbox(), ""
    try:
        files, src = inbox.gather([Path(os.path.abspath(p)) for p in a.paths])
        b, said = box.create(files, by="vl add")
        bid = b["id"]
        for s in b["skipped"][:20]:
            say(f"  left out: {s['name']}: {s['reason']}")
        say(f"Copying {b['files']} file(s) ...")
        box.fill(bid, {v["n"]: src[v["n"]] for v in said if v["ok"]}, jobs.stop_requested)
        b = box.start(bid, *({g["name"]: v for g in b["groups"]} if v else None for v in (a.collection, a.kind)))
    except inbox.AddError as e:
        if bid:
            box.drop(bid)
        _emit({"ok": False, "error": str(e), "skipped": e.skipped}, a.json,
              "\n".join([f"Not added: {e}", *(f"  {s['name']}: {s['reason']}" for s in e.skipped[:20])]))
        return 1
    except BaseException:  # Ctrl+C: nothing is left lying around
        if bid:
            box.drop(bid)
        raise
    return _bring_in(b, a, say)


def _bring_in(b: dict[str, Any], a: argparse.Namespace, say: Callable[[str], None]) -> int:
    """Import and process an add that has just been started."""
    from . import importer, inbox  # noqa: PLC0415

    bid = b["id"]
    r = importer.import_all(batches=[bid], say=say)
    lines = _add_lines(r["adds"])
    if r["ok"] and (inbox.read(bid) or {}).get("state") == "processing":
        say("Making thumbnails and search data ...")
        _process_what_came_in()
        if (inbox.read(bid) or {}).get("state") == "processing":
            lines.append("Their thumbnails and search data are not finished: run vl ingest.")
    out = next((x for x in r["adds"]), {})
    _emit({"ok": r["ok"], "batch": bid, "result": out.get("result"), "error": r.get("error"), "skipped": b["skipped"],
           "skipped_total": b["skipped_total"]}, a.json, "\n".join(lines))
    return 0 if r["ok"] else 1


def cmd_samples(a: argparse.Namespace) -> int:
    from . import db, inbox, samples  # noqa: PLC0415

    conn = db.open_db()
    try:
        if samples.state(conn)["state"] == "all":
            _emit({"ok": True, "batch": None, "result": None}, a.json, "The sample pictures are in the library already.")
            return 0
        b = inbox.read(samples.add(conn)) or {}
    except inbox.AddError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Not added: {e}")
        return 1
    finally:
        conn.close()
    return _bring_in(b, a, (lambda m: sys.stderr.write(m + "\n")) if a.json else print)


def cmd_watch(a: argparse.Namespace) -> int:
    from . import watchedit  # noqa: PLC0415

    try:
        if a.watch_cmd == "add":
            f = watchedit.add(os.path.abspath(os.path.expanduser(a.dir)), a.collection, a.kind)
            where = f", its pictures go to Folders > {f['folder']}" if f["folder"] else ""
            _emit({"ok": True, "folder": f}, a.json,
                  f"Watching {f['path']} ({f['what']}{where}). Its files are copied with the next vl import.")
        elif a.watch_cmd == "remove":
            r = watchedit.remove(a.dir)
            _emit(r, a.json, f"No longer watching {r['undo']['path']}. Its files stay where they are.")
        else:
            r = watchedit.listing()
            lines = [f"  {f['id']}  {f['what']}{' > ' + f['folder'] if f['folder'] else ''} ({f['mode']}): {f['path']}"
                     + ("" if f["exists"] else " (not found)") for f in r["folders"]]
            _emit({"ok": not r["error"], **r}, a.json,
                  r["error"] or "\n".join(["Watched folders:", *lines] if lines else ["No folder is watched."]))
            return 1 if r["error"] else 0
    except watchedit.WatchError as e:
        _emit({"ok": False, "error": str(e)}, a.json, str(e))
        return 1
    return 0


def cmd_import(a: argparse.Namespace) -> int:
    from . import packages  # noqa: PLC0415

    if not a.json and packages.behind():  # Update Library.bat; the app (--json) asked when it was opened
        sys.stderr.write(packages.BEHIND + "\n")
        return packages.NOT_INSTALLED
    from . import importer, jobs, opening  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    why = opening.refusal()  # a place the library cannot work in: Update Library.bat says it like the start does
    if why:
        _emit({"ok": False, "error": why}, a.json, why)
        return 2
    try:
        r = importer.import_all(a.source or None, dry=a.dry_run, say=say, batches=a.batch, wait=a.wait)
    except (importer.ImportRefused, jobs.Busy) as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Not imported: {str(e).rstrip('.')}.")
        return 2
    lines = _add_lines(r["adds"])
    if "per_source" not in r:  # only added files: the watch folders were not looked at
        _emit(r, a.json, "\n".join(lines) or ("Stopped." if r["stopped"] else "Nothing to add."))
        return 0 if r["ok"] else 1
    lines.append(("Dry run, nothing copied. " if r["dry_run"] else "") + f"Import mode: {r['mode']}.")
    for kind, st in r["per_source"].items():
        parts = [f"{v['count']} {k.replace('_', ' ')} ({v['bytes'] / 1024**3:.2f} GB)" for k, v in st.items()]
        lines.append(f"  {kind:<12} " + ", ".join(parts))
    for kind in r["not_built_yet"]:
        lines.append(f"  {kind:<12} importer not built yet, skipped")
    if r["partials"]:
        lines.append(f"  {len(r['partials'])} unfinished download(s) left alone, e.g. {r['partials'][0]['rel']}")
    for m in r["missing_watch_folders"]:
        lines.append(f"  {m['kind']:<12} watch folder not found: {m['path']}")
    for u in r["unreadable"][:5]:
        lines.append(f"  cannot read {u['path']}: {u['error']}")
    for c in r["conflicts"][:5]:
        lines.append(f"  conflict: {c['file']}: {c['note']}")
    for c in r["errors"][:5]:
        lines.append(f"  error: {c['file']}: {c['note']}")
    rec = r["reconciled"]
    if rec["missing"] or rec["back"]:
        lines.append(f"  originals gone from sources/: {rec['missing']}, back again: {rec['back']}")
    d = r["disk"]
    lines.append(f"Disk: needs {d['need_gb']} GB, {d['free_gb']} GB free now, {d['free_after_gb']} GB after. "
                 f"Library folder: {d['library_gb']} GB now, {d['library_after_gb']} GB after "
                 f"(budget {r['budget_gb']:g} GB).")
    eta = r["est_ingest_minutes"]
    lines.append("Processing afterwards: " + ("not measured yet" if eta is None else f"about {eta:g} min"))
    if not r["dry_run"] and "imported" in r:
        lines.append(f"Imported {r['imported']} file(s) ({r['gb']} GB), {r['metadata_only']} metadata-only, "
                     f"{r['duplicates']} duplicate(s) skipped, {r['superseded']} broken original(s) replaced, "
                     f"{r['restored']} restored, {r['upgraded']} metadata-only item(s) got their image, "
                     f"{r['updated']} metadata update(s), {r['unlinked']} interrupted move(s) finished, {r['broken']} broken; {r['items']} item(s) written.")
        for f in r["failed"][:10]:
            lines.append(f"  failed (undone, the original is untouched): {f['file']}: {f['error']}")
        for wmsg in r["warnings"][:10]:
            lines.append(f"  note: {wmsg}")
        if r["stopped"] == "disk":
            lines.append("Stopped early: free disk space reached the floor.")
    if r.get("error"):
        lines.append(f"Not imported: {r['error']}.")
    _emit(r, a.json, "\n".join(lines))
    return 0 if r["ok"] else 1


def cmd_stats(a: argparse.Namespace) -> int:
    from . import db, importer  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": True, "exists": False}, a.json, "No database yet: nothing imported.")
        return 0
    conn = db.connect(readonly=True)
    try:
        r = importer.stats(conn)
    finally:
        conn.close()
    lines = ["Originals per source:"] + [f"  {k:<12} {v['files']} files, {v['gb']} GB" for k, v in r["sources"].items()]
    lines += ["Items:"] + [f"  {k:<28} {v}" for k, v in r["items"].items()]
    lines += ["Works:"] + [f"  {k:<12} {v}" for k, v in r["works"].items()]
    lines.append("Flags: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in r["flags"].items()))
    lines += ["Disk (GB):"] + [f"  {k:<18} {v}" for k, v in r["disk_gb"].items()]
    _emit({"ok": True, "exists": True, **r}, a.json, "\n".join(lines))
    return 0


def cmd_dups(a: argparse.Namespace) -> int:
    """Near-duplicate groups: refresh them now (``--refresh``) and report counts."""
    from . import db, dups, jobs  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": True, "exists": False}, a.json, "No database yet.")
        return 0
    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    conn = db.open_db()
    try:
        r: dict[str, Any] = {}
        if a.refresh:
            lock = jobs._Lock(what="the app is processing")  # noqa: SLF001 - one writer of the groups at a time
            try:
                lock.acquire()
            except jobs.Busy:
                _emit({"ok": False, "error": "busy"}, a.json, "The app is processing; it refreshes the duplicates when it is done.")
                return 1
            try:
                r = dups.refresh(conn, say, force=a.force)
            finally:
                lock.release()
        s = dups.stats(conn)
        text = (f"Duplicates: {s['groups']:,} groups, {s['pictures']:,} pictures "
                f"({s['groups_across_sources']:,} groups across sources); {s['pairs_checked']:,} similar pairs checked.")
        if r.get("skipped"):
            text = "Nothing changed since the last refresh. " + text
        _emit({"ok": not r.get("stopped"), **r, **s}, a.json, text)
        return 0
    finally:
        conn.close()


def cmd_vectors(a: argparse.Namespace) -> int:
    """Embeddings: how many pictures have one; nearest items to an item or a text."""
    from . import db, vectors  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": True, "exists": False}, a.json, "No database yet.")
        return 0
    conn = db.open_db()
    try:
        if a.vectors_cmd == "status":
            r = vectors.status(conn)
            _emit({"ok": True, **r}, a.json,
                  f"Embeddings ({r['model']}): {r['embedded']:,} of {r['pictures']:,} visible pictures, {r['missing']:,} missing.")
            return 0
        if (why := vectors.missing()) is not None and (a.vectors_cmd == "text" or not vectors.status(conn)["embedded"]):
            _emit({"ok": False, "error": why}, a.json, why)
            return 1
        if a.vectors_cmd == "similar":
            hits = vectors.similar(conn, a.item, a.n)
            query: dict[str, Any] = {"item": a.item}
        else:
            hits = vectors.text_search(conn, a.text, a.n)
            query = {"text": a.text}
        rows = []
        for item_id, score in hits:
            r = conn.execute("SELECT item_key, kind, title FROM items WHERE id = ?", (item_id,)).fetchone()
            rows.append({"id": item_id, "score": round(score, 4), "kind": r["kind"], "title": r["title"], "key": r["item_key"]})
        lines = [f"  {x['score']:.3f}  {x['id']:>7}  {x['kind']:<12} {x['title'] or x['key']}" for x in rows]
        _emit({"ok": True, **query, "hits": rows}, a.json, "\n".join(lines) if lines else "No hits (no embeddings yet?).")
        return 0
    finally:
        conn.close()


def cmd_autotag(a: argparse.Namespace) -> int:
    """Zero-shot auto-tags: what is tagged, what the rule would give, calibration."""
    from . import autotag, db, jobs, vectors  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": True, "exists": False}, a.json, "No database yet.")
        return 0
    conn = db.open_db()
    try:
        if a.autotag_cmd == "status":
            r = autotag.status(conn)
            lines = [f"Auto-tags {r['version']}: {r['tags']:,} tags on {r['pictures_tagged']:,} pictures; "
                     f"{r['labels_on']} of {r['labels']} labels on in {', '.join(r['facets_on']) or 'no facet'}."]
            for facet, vals in r["per_facet"].items():
                top = ", ".join(f"{v} {n:,}" for v, n in list(vals.items())[:8])
                lines.append(f"  {facet}: {sum(vals.values()):,} ({top}{', ...' if len(vals) > 8 else ''})")
            _emit({"ok": True, **r}, a.json, "\n".join(lines))
            return 0
        if (why := vectors.missing()) is not None:
            _emit({"ok": False, "error": why}, a.json, why)
            return 1
        if a.autotag_cmd == "preview" and jobs.lock_owner() is not None:  # it may load the text model on the GPU
            _emit({"ok": False, "error": "processing"}, a.json, "The library is being processed; preview when it is done.")
            return 1
        if a.autotag_cmd == "preview":
            per = autotag.preview(conn)
            lines = [f"  {f}: {sum(v.values()):,}" for f, v in per.items()]
            _emit({"ok": True, "per_facet": per}, a.json, "What the rule would give now:\n" + "\n".join(lines))
            return 0
        owner = jobs.lock_owner()
        if owner is not None:
            _emit({"ok": False, "error": "processing"}, a.json,
                  "The library is being processed (it uses the GPU); calibrate when it is done.")
            return 1
        r = autotag.calibrate(conn)
        lines = [f"Calibrated {r['labels']} labels on {r['pictures']:,} pictures; {r['active_labels']} on in "
                 f"{', '.join(r['facets_on'])}.", "Against source tags (half A | half B: precision, given):"]
        for f, m in r["measured"].items():
            lines.append(f"  {f}: {m['A']['precision']} ({m['A']['given']}) | {m['B']['precision']} ({m['B']['given']})")
        _emit({"ok": True, **r}, a.json, "\n".join(lines))
        return 0
    finally:
        conn.close()


def _caption_status_text(r: dict[str, Any]) -> str:
    speed = f"{r['per_min']:g} pictures/min ({r['speed_from']})" if r["per_min"] else "speed not measured yet"
    todo = r.get("todo", r["left"])
    if not todo:
        left = "nothing left to describe"
    elif r["hours_left"] is None:
        left = "time left unknown"
    elif r["hours_left"] < 1:
        left = f"about {max(1, round(r['hours_left'] * 60))} min left"
    else:
        left = f"about {r['hours_left']:g} h left (~{r['nights_left']:g} nights of 8 h)"
    state = r["state_text"] + (" (vl caption run or the app's Resume continues them)" if r["state"] == "paused" else "")
    failed = int(r.get("failed_pictures") or 0)
    lines = [f"Descriptions ({r['model'] or 'no captioner'}, {r['version']}): {r['described']:,} of {r['pictures']:,} "
             f"visible pictures, {todo:,} left; {state}."]
    if r.get("reason"):
        lines.append(f"  {r['reason']}")
    if r["state"] == "model_problem":
        lines.append("  Repair Library.bat can help; vl caption run tries again now.")
    if failed:
        lines.append(f"  {failed:,} could not be described: vl errors --stage describe (vl errors --retry tries again).")
    lines += [f"  Speed: {speed}; {left}.",
              f"  Jobs: {r['queued']:,} queued, {r['running_jobs']} running, {r['failed']} failed.",
              f"  Described in the background while the app is open: {'yes' if r['auto'] else 'no'} (vl caption auto on|off)."]
    for k, v in r["per_kind"].items():
        lines.append(f"    {k:<24} {v['described']:>7,} / {v['pictures']:,}")
    return "\n".join(lines)


def cmd_caption(a: argparse.Namespace) -> int:
    """Descriptions by the captioning VLM: run [--sample N | --limit N], status, stop, auto."""
    from . import db, describe, jobs  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": False, "error": "no database"}, a.json, "No database yet.")
        return 1
    jobs.load_stages()
    if a.caption_cmd == "stop":
        was = describe.request_stop(wait_s=60)
        _emit({"ok": True, "was_running": was}, a.json,
              "Descriptions paused; the pictures left stay queued (vl caption run or the app's Resume continues them)."
              if was else "No description run was going; descriptions stay paused until you resume them.")
        return 0
    conn = db.open_db()
    try:
        if a.caption_cmd == "auto":
            describe.set_auto(conn, a.state == "on")
            _emit({"ok": True, "auto": a.state == "on"}, a.json,
                  "Descriptions now go on in the background while the library app is open (new pictures first)."
                  if a.state == "on" else "The app no longer describes pictures by itself (vl caption run still does).")
            return 0
        r = describe.status(conn)
    finally:
        conn.close()
    if a.caption_cmd == "status":
        _emit({"ok": True, **r}, a.json, _caption_status_text(r))
        return 0
    # run
    if not r["model"]:
        _emit({"ok": False, "error": "no captioner"}, a.json, "No captioner in library.toml (models.captioner).")
        return 1
    if not describe.stage.here():
        _emit({"ok": False, "error": "not here", "message": describe.NOT_HERE}, a.json, describe.NOT_HERE)
        return 1
    ok, why = describe.disk_check(min(r["left"], a.sample or a.limit or r["left"]))
    if not ok:
        _emit({"ok": False, "error": "disk", "message": why}, a.json, why)
        return 1
    owner = jobs.lock_owner()
    if owner is not None:
        _emit({"ok": False, "error": "busy", "runner": owner}, a.json,
              f"The library is being processed (pid {owner.get('pid')}); run this when it is done.")
        return 1
    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    try:
        out = describe.run(sample=a.sample, limit=a.limit, seed=a.seed, say=say, keep_going=a.keep_going)
    except jobs.Busy as e:
        _emit({"ok": False, "error": str(e)}, a.json, str(e))
        return 1
    conn = db.connect(readonly=True)
    try:
        after = describe.status(conn)
    finally:
        conn.close()
    lines = [f"Described {out['described']} picture(s) in {out['seconds']:.0f} s"
             + (f" ({out['per_min']:g}/min)" if out["per_min"] else "") + f", {out['failed']} failed."]
    if out["load_s"] is not None:
        lines.append(f"  Model load {out['load_s']} s; GPU memory used at most {out['gpu']['vram_used_max_mb']} of "
                     f"{out['gpu']['vram_total_mb']} MB; {out['gpu']['temp_max_c']} C at most, {out['gpu']['power_mean_w']} W on average.")
    for k, v in out["per_kind"].items():
        lines.append(f"    {k:<16} {v['n']:>4}  {v['per_min']}/min")
    if out["paused"] or out["stopped"] in ("stop", "interrupt"):
        lines.append("Stopped; vl caption run continues where it stopped.")
    if out["stopped"] == "disk":
        lines.append("Paused: free disk space is below the floor (library.toml).")
    if out.get("model_problem"):
        lines.append(f"Descriptions stopped: {out['model_problem']}")
    lines.append(_caption_status_text(after))
    ok = out["stopped"] in ("", "limit") or out["paused"] or out.get("stopped_by") in ("paused", "stop")
    _emit({"ok": ok, **out, "status": after}, a.json, "\n".join(lines))
    return 0 if ok else 1


def cmd_errors(a: argparse.Namespace) -> int:
    from . import db, jobs  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": True, "errors": []}, a.json, "No database yet.")
        return 0
    conn = db.open_db()
    try:
        if a.retry:
            n = jobs.retry(conn, a.stage)
            _emit({"ok": True, "requeued": n}, a.json, f"Queued {n} failed job(s) again; run: vl ingest")
            return 0
        rows = jobs.errors(conn, a.stage)
    finally:
        conn.close()
    lines = [f"{len(rows)} failed job(s)" + (f" in stage {a.stage}" if a.stage else "") + ":"]
    for r in rows:
        first = (r["error"] or "").splitlines()[-1:] or [""]
        lines.append(f"  {r['stage']:<10} {r['item_key']}: {first[0][:160]} (tries {r['attempts']})")
    if rows:
        lines.append("Retry them with: vl errors --retry")
    _emit({"ok": True, "errors": rows}, a.json, "\n".join(lines))
    return 0


def cmd_spreads(a: argparse.Namespace) -> int:
    """Two-page spreads per book: found, possible; --join/--keep/--auto L-R decide."""
    from . import db  # noqa: PLC0415
    from .stages import spreads as sp  # noqa: PLC0415

    if not db.db_path().exists():
        _emit({"ok": True, "books": []}, a.json, "No database yet.")
        return 0
    decision = [(v, j) for v, j in ((a.join, True), (a.keep, False), (a.auto, None)) if v]
    conn = db.open_db() if decision else db.connect(readonly=True)
    try:
        like = f"%{a.book}%" if a.book else "%"
        rows = conn.execute("SELECT id, title, meta_json FROM items WHERE kind = 'book' AND title LIKE ? "
                            "ORDER BY title COLLATE NOCASE", (like,)).fetchall()
        if decision:
            if len(rows) != 1:
                _emit({"ok": False, "error": "name exactly one book with --book", "matches": len(rows)}, a.json,
                      f"Name exactly one book with --book ({len(rows)} match).")
                return 1
            pr, join = decision[0]
            try:
                left, right = (int(v) for v in pr.split("-"))
                with db.transaction(conn):
                    sp.decide(conn, int(rows[0]["id"]), left, right, join)
            except ValueError as e:
                _emit({"ok": False, "error": str(e)}, a.json, f"Not done: {e}")
                return 1
            what = {True: "joined", False: "kept apart", None: "left to the seam"}[join]
            _emit({"ok": True, "book": rows[0]["title"], "pair": [left, right], "decision": join}, a.json,
                  f"Pages {left}-{right} of {rows[0]['title']}: {what}. Run: vl ingest")
            return 0
        out = []
        for r in rows:
            m = json.loads(r["meta_json"]) if r["meta_json"] else {}
            info = m.get("spreads")
            if info is None:
                continue
            found = [x["page_no"] for x in conn.execute(
                "SELECT page_no FROM items WHERE parent_id = ? AND kind = 'spread' AND hidden_reason IS NOT 'gone' "
                "ORDER BY page_no", (r["id"],))]
            out.append({"title": r["title"], "spreads": found, "possible": info.get("possible", [])})
    finally:
        conn.close()
    lines = [f"{len(out)} book(s) looked at for spreads:"]
    for b in out:
        lines.append(f"  {b['title']}: {len(b['spreads'])} spread(s), {len(b['possible'])} possible")
        if a.book:
            lines.append("    spreads at pages " + (", ".join(f"{n}-{n + 1}" for n in b["spreads"]) or "-"))
            lines.append("    possible: " + (", ".join(f"{x[0]}-{x[1]}" for x in b["possible"]) or "-"))
    _emit({"ok": True, "books": out}, a.json, "\n".join(lines))
    return 0


def cmd_relocate_check(a: argparse.Namespace) -> int:
    from . import db, relocate  # noqa: PLC0415

    try:
        r = relocate.check()
    except db.DatabaseError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Database error: {e}")
        return 1
    lines = [f"Library root: {r['root']}"]
    if r["moved"]:
        lines.append(f"Opened at a new place (it was in {r['last_root']}): nothing to repair.")
    if not r["db"]:
        lines.append("No database yet: nothing stored to check.")
    else:
        lines.append(f"Stored paths checked: {r['checked']}; missing {r['missing_count']}, invalid {r['bad_count']}"
                     + (f", already marked missing {r['known_missing_count']}" if r["known_missing_count"] else ""))
        lines += [f"  missing: {m}" for m in r["missing"]] + [f"  invalid: {b}" for b in r["bad"]]
    lines.append("OK: every stored path resolves under this root." if r["ok"] else "PROBLEM: see the lines above.")
    _emit(r, a.json, "\n".join(lines))
    return 0 if r["ok"] else 1


def cmd_db(a: argparse.Namespace) -> int:
    from . import db  # noqa: PLC0415

    try:
        if a.db_cmd == "info" and not db.db_path().exists():
            _emit({"ok": True, "exists": False, "latest": db.latest_version()}, a.json,
                  "No database yet (it is created by the first import).")
            return 0
        conn = db.connect()
        try:
            if a.db_cmd == "migrate":
                r = db.migrate(conn)
                text = (f"Schema v{r['from']} -> v{r['to']}: {', '.join(r['applied'])}; backup {r['backup']}"  # type: ignore[arg-type]
                        if r["applied"] else f"Schema is current (v{r['to']}).")
                _emit({"ok": True, **r}, a.json, text)
            elif a.db_cmd == "checkpoint":
                db.migrate(conn)
                r = db.checkpoint(conn)
                ok = r["busy"] == 0
                _emit({"ok": ok, **r}, a.json,
                      "WAL checkpoint done; library.db is complete on its own." if ok
                      else "Checkpoint incomplete: another program is using the database (close the app and retry).")
                return 0 if ok else 1
            else:
                r = db.info(conn)
                r["quick_check"] = db.quick_check(conn)
                lines = [f"Database {r['path']}: schema v{r['version']} (newest v{r['latest']}), {r['size_mb']} MB, "
                         f"check {r['quick_check']}"]
                lines += [f"  {k:<13} {v}" for k, v in r["counts"].items()]  # type: ignore[union-attr]
                _emit({"ok": r["quick_check"] == "ok", "exists": True, **r}, a.json, "\n".join(lines))
                return 0 if r["quick_check"] == "ok" else 1
        finally:
            conn.close()
    except db.DatabaseError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Database error: {e}")
        return 1
    return 0


def cmd_screenshot(a: argparse.Namespace) -> int:
    from . import screenshot  # noqa: PLC0415

    try:
        out = screenshot.take(a.target, Path(a.out) if a.out else None, a.width, a.height)
    except screenshot.ScreenshotError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    _emit({"ok": True, "out": str(out)}, a.json, f"Screenshot: {out}")
    return 0


def cmd_serve(a: argparse.Namespace) -> int:
    from . import packages  # noqa: PLC0415

    if not (a.no_state or a.anyway) and packages.behind():  # before anything of them is imported
        sys.stderr.write(packages.BEHIND + "\n")
        return packages.NOT_INSTALLED
    from . import config, server  # noqa: PLC0415

    try:
        return server.serve(a.port, open_browser=a.open, write_state=not a.no_state)
    except config.ConfigError as e:
        _emit({"ok": False, "error": str(e)}, False, f"Error: {e}")
        return 1


def cmd_smoke(a: argparse.Namespace) -> int:
    from . import smoke  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    r = smoke.run(say=say)
    if a.json:
        _emit(r, True, "")
    return 0 if r["ok"] else 1


def _gb(n: int) -> str:
    return f"{n / 1024**3:.2f} GB" if n >= 1024**3 else f"{n / 1024**2:.1f} MB"


def cmd_stop(a: argparse.Namespace) -> int:
    from . import launcher  # noqa: PLC0415

    try:
        r = launcher.stop()
    except launcher.LauncherError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    from . import db, describe  # noqa: PLC0415

    stopped = False
    if db.db_path().exists():
        # a `vl caption run` of its own, in any phase: stop it too, but not as the user's pause
        #: the next app start goes on with the descriptions
        stopped = describe.halt()
    if stopped:
        r["descriptions_stopped"] = True
    _emit(r, a.json, ("The library was stopped." if r["was_running"] else "The library is not running.")
          + (" The description run was stopped; it goes on when the library app is open again." if stopped else ""))
    return 0


def cmd_backup(a: argparse.Namespace) -> int:
    from . import backup, db  # noqa: PLC0415

    try:
        conn = db.open_db()
    except db.DatabaseError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    try:
        if a.daily:
            r = {"ok": True, **backup.daily(conn)}
            text = f"Daily backup: {r['made']}" if r["made"] else f"No new backup: {r['reason']} ({r['latest']})."
        else:
            data = backup.export(conn)
            backup.write_export(conn, data)
            z = backup.make_zip(conn, Path(a.to) if a.to else None, data=data)
            c = backup.counts(data)
            r = {"ok": True, "zip": str(z), "counts": c}
            text = (f"Backup written: {z}\n  " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in c.items()))
    except (backup.BackupError, OSError) as e:
        _emit({"ok": False, "error": said(e)}, a.json, f"Error: {said(e)}")
        return 1
    finally:
        conn.close()
    _emit(r, a.json, text)
    return 0


def cmd_restore(a: argparse.Namespace) -> int:
    from . import backup, db, jobs  # noqa: PLC0415

    try:
        conn = db.open_db()
    except db.DatabaseError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    try:
        r = backup.restore(conn, Path(a.zip), apply=a.yes)
    except (backup.BackupError, jobs.Busy, OSError) as e:
        _emit({"ok": False, "error": said(e)}, a.json, f"Error: {said(e)}")
        return 1
    finally:
        conn.close()
    line = lambda c: ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in c.items())  # noqa: E731
    if r["applied"]:
        text = (f"Restored. Your previous user data was saved first as {r['safety_backup']}.\n"
                f"  now: {line(r['after'])}\n  records skipped (item not in this library): {r['skipped_records']}")
    else:
        text = (f"Backup from {r['created_at']}: {line(r['backup'])}\n"
                f"Current user data: {line(r['current'])}\n"
                f"Items it names that this library lacks: {r['items_missing']} of {r['items_named']}\n"
                "Nothing changed. Restoring REPLACES the current user data (it is zipped first): "
                "run again with --yes to restore.")
    _emit({"ok": True, **r}, a.json, text)
    return 0


def cmd_verify_copy(a: argparse.Namespace) -> int:
    from . import copycheck  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    try:
        r = copycheck.verify(Path(a.src), Path(a.dst), say)
    except copycheck.CopyCheckError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    lines = [f"{r['files']:,} files ({_gb(r['bytes'])}) compared, contents of {r['hashed_files']:,} "
             f"({_gb(r['hashed_bytes'])}) checked in {r['seconds']} s."]
    for k, label in (("missing_in_copy", "missing in the copy"), ("extra_in_copy", "only in the copy"),
                     ("size_differs", "different size"), ("content_differs", "different content"),
                     ("errors", "could not be read")):
        if r[k]:
            lines.append(f"  {r[k]:,} {label}: " + ", ".join(r["examples"][k][:10]))
    lines.extend(f"  Note: {w}" for w in r.get("warnings", []))
    lines.append("COPY OK: identical." if r["ok"] else "COPY NOT OK: see above.")
    _emit(r, a.json, "\n".join(lines))
    return 0 if r["ok"] else 1


def cmd_drives(a: argparse.Namespace) -> int:
    from . import db, drivecopy, drives  # noqa: PLC0415

    try:
        r = drivecopy.overview()
    except db.DatabaseError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    if a.json:
        _emit({"ok": True, **r, "details": [d.as_dict() for d in drives.list_drives()]}, True, "")
        return 0
    lines = []
    for d in r["drives"]:
        lines.append(f"{d['name']}: {d['what']}, {d['format'] or 'no format'}, {_gb(d['free'])} free of {_gb(d['size'])}")
        lines += [f"  {t}" for t in (d["problem"], d["warning"]) if t]
        lines += [f"  Copy of this library: {c['folder']} ({c['state']}, {c['updated_at']})" for c in d["copies"]]
    _emit(r, False, "\n".join(lines) or "No drives found.")
    return 0


def cmd_copy_to(a: argparse.Namespace) -> int:
    from . import db, drivecopy, jobs  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    try:
        if a.dry_run:
            p = drivecopy.plan(a.dir, a.with_, a.without, a.move)
            lines = [f"{p['folder']}: " + {"new": "a new copy", "go_on": "goes on with the copy that was cut off",
                                           "update": "brings the copy up to date"}[p["mode"]]]
            lines += [f"  {'x' if x['choice'] != 'off' else ' '} {x['id']:24} {_gb(x['bytes_there']):>10}  {x['title']}" for x in p["parts"]]
            lines.append(f"Needed: {_gb(p['needed'])}. Can be used: {_gb(max(0, p['free'] - p['keeps_free']))} "
                         f"({_gb(p['keeps_free'])} always stay free)." + ("" if p["fits"] else f" It does not fit. {p['hint'] or ''}"))
            lines.append("About {} to {} minutes {} (an estimate).".format(*p["minutes"], p["about"]))
            if p["ntfs_saves"]:
                lines.append(f"Formatted as NTFS the drive would need {_gb(p['ntfs_saves'])} less.")
            if p["changes"] and (p["changes"]["changes"] or p["changes"]["waiting_total"]):
                lines.append(f"Changes on the copy that are not here yet: {p['changes']['changes']}")
                lines += [f"  {t}" for t in p["changes"]["lines"]]
                lines += [f"  Waits for its picture: {t}" for t in p["changes"]["waiting"]]
            lines += [t for t in (p["warning"], p["problem"] and f"Not possible: {p['problem']}") if t]
            _emit({"ok": not p["problem"] and p["fits"], **p}, a.json, "\n".join(lines))
            return 0 if not p["problem"] and p["fits"] else 1
        r = drivecopy.run(a.dir, a.with_, a.without, a.move, a.discard_changes, say)
    except (drivecopy.CopyError, db.DatabaseError, jobs.Busy) as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    text = r["text"] or f"Error: {r['error']}"
    if r["report"]:
        text = "\n".join([text, *(f"  {t}" for t in r["report"]["lines"])])
    _emit({"ok": r["state"] == "done", **r}, a.json, text)
    return 0 if r["state"] == "done" else 1


def cmd_copy_verify(a: argparse.Namespace) -> int:
    from . import drivecopy, jobs  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    try:
        r = drivecopy.verify(a.dir, say)
    except (drivecopy.CopyError, jobs.Busy) as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    lines = [r["text"], f"  {_gb(r['bytes'])} read in {r['seconds']} s."]
    lines += [f"  {t}: {n}" for t in ("damaged", "missing") for n in r[t][:20]]
    _emit(r, a.json, "\n".join(lines))
    return 0 if r["ok"] else 1


def _process_what_came_in() -> None:
    """The quick stages, as an update runs them: a process of its own, with its own locks. It
    stops together with this one (the stop file is in the environment)."""
    subprocess.run([sys.executable, "-P", "-m", "vislib.cli", "ingest", "--wait", "--json"], check=False,  # noqa: S603
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def cmd_bring_back(a: argparse.Namespace) -> int:
    from . import bringback, db, drivecopy, jobs  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    try:
        if a.dry_run:
            folder, conn = drivecopy.place(a.dir), db.open_db()
            try:
                bringback.check(conn, folder)
                x = bringback.look(conn, folder).as_dict()
            finally:
                conn.close()
            text = [f"{x['changes']} change(s) on the copy that are not here yet."]
            for title, rows in (("", x["lines"]), ("Changed on both sides:", x["both_sides"]), ("Has to wait:", x["waiting"])):
                text += ([title] if title and rows else []) + [f"  {t}" for t in rows]
            _emit({"ok": True, **x}, a.json, "\n".join(text))
            return 0
        r = bringback.job(a.dir, say, process=_process_what_came_in)
    except (bringback.BringBackError, drivecopy.CopyError, db.DatabaseError, jobs.Busy) as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    rep = r["report"] or {}
    text = [r["text"] or f"Error: {r['error']}", *(f"  {t}" for k in ("lines", "both_sides", "waiting") for t in rep.get(k) or [])]
    if rep.get("backup"):
        text.append(f"  Backup of how it was before: data/{rep['backup']}")
    _emit({"ok": r["state"] == "done", **r}, a.json, "\n".join(text))
    return 0 if r["state"] == "done" else 1


def cmd_make_main(a: argparse.Namespace) -> int:
    from . import handcopy  # noqa: PLC0415

    try:
        if not a.yes:
            raise ValueError("This copy would become the main library. Do this only when the other one is gone for good: with two "
                             "main libraries, changes can no longer be brought back. Add --yes to do it.")
        handcopy.become_main()
    except ValueError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1 if a.yes else 2
    _emit({"ok": True}, a.json, "This is the main library now. Watched folders can be added again in the app (Add, Watched folders).")
    return 0


def cmd_cleanup_downloads(a: argparse.Namespace) -> int:
    from . import cleanup, db  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    if a.apply and not a.yes:
        _emit({"ok": False, "error": "--apply needs --yes (only after you agreed to it)"}, a.json,
              "Error: --apply needs --yes. First look at the list: vl cleanup-downloads --list")
        return 2
    try:
        conn = cleanup.open_conn()
    except cleanup.CleanupError as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    try:
        if a.apply:
            r = cleanup.apply(conn, say, a.source)
            text = (f"Sent to the Recycle Bin: {r['trashed']:,} files ({_gb(r['bytes'])}) and {r['empty_folders']} "
                    f"empty folders. Kept: {r['kept']}.")
            if r["kept_examples"]:
                text += "\n  " + "\n  ".join(r["kept_examples"][:10])
        else:
            r = cleanup.scan(conn, say, a.source)
            out = []
            for f in r["folders"]:
                if "skipped" in f:
                    out.append(f"  {f['watch']}: skipped ({f['skipped']})")
                else:
                    out.append(f"  {f['watch']}: {f['files']:,} files, {_gb(f['bytes'])} safely in the library; "
                               f"{f['kept']:,} others stay")
            if r.get("recycle_bin_bytes") and r["bytes"] > r["recycle_bin_bytes"]:
                out.append(f"  Note: this is more than your Recycle Bin holds ({_gb(r['recycle_bin_bytes'])}); "
                           "as it fills, Windows empties its oldest items for good.")
            text = (f"{r['files']:,} files ({_gb(r['bytes'])}) in the download folders have an identical copy "
                    "in the library:\n" + "\n".join(out) +
                    "\nNothing was changed. To send them to the Recycle Bin: vl cleanup-downloads --apply --yes")
            if not a.json:
                r = {k: v for k, v in r.items() if k != "entries"}
            if a.json and not a.entries:
                r = {**r, "entries": r["entries"][:100], "entries_shown": min(100, r["files"])}
    except (db.DatabaseError, cleanup.CleanupError) as e:
        _emit({"ok": False, "error": str(e)}, a.json, f"Error: {e}")
        return 1
    finally:
        conn.close()
    _emit({"ok": True, **r}, a.json, text)
    return 0


def cmd_shortcut(a: argparse.Namespace) -> int:
    from . import launcher  # noqa: PLC0415

    try:
        if a.remove:
            gone = launcher.remove_shortcut()
            r = {"ok": True, "removed": gone}
            text = "The desktop shortcut was removed." if gone else "There is no desktop shortcut."
        else:
            lnk = launcher.make_shortcut()
            r = {"ok": True, "shortcut": str(lnk)}
            text = f"Desktop shortcut: {lnk}"
    except (launcher.LauncherError, OSError) as e:
        _emit({"ok": False, "error": said(e)}, a.json, f"Error: {said(e)}")
        return 1
    _emit(r, a.json, text)
    return 0


def cmd_web(a: argparse.Namespace) -> int:
    from . import web  # noqa: PLC0415

    say = (lambda m: sys.stderr.write(m + "\n")) if a.json else print
    try:
        if a.action == "build":
            r = web.build(say, offline=a.offline)
        elif a.action == "dev":
            return web.dev(say, a.port)
        elif a.action == "install":
            r = web.install_node(say, force=a.force)
            r["packages_installed"] = web.ensure_packages(say, offline=a.offline)
        else:
            r = {"ok": True, **web.status()}
    except (web.WebError, OSError) as e:
        _emit({"ok": False, "error": said(e)}, a.json, f"Error: {said(e)}")
        return 1
    _emit(r, a.json, "" if a.action != "status" else
          f"Node {r['node'] or 'not installed'} (pinned {r['pinned']}), packages: {'yes' if r['packages'] else 'no'}, "
          f"built interface: {'yes' if r['dist'] else 'no'}")
    return 0


def cmd_version(a: argparse.Namespace) -> int:
    _emit({"version": __version__, "python": sys.version.split()[0]}, a.json, f"vislib {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vl", description="Visual Library command line")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="health checks; --fix applies safe repairs")
    d.add_argument("--quick", action="store_true", help="skip slow checks (folder size)")
    d.add_argument("--fix", action="store_true", help="make missing folders and files again, note the new place")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_doctor)

    t = sub.add_parser("test", help="run the test suite (VL_TESTING=1)")
    t.add_argument("-k", help="pytest -k expression")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=cmd_test, extra=[])  # other arguments go to pytest unchanged

    m = sub.add_parser("models", help="list or download models and the llama.cpp runtime")
    msub = m.add_subparsers(dest="models_cmd", required=True)
    ml = msub.add_parser("list", help="what is present (--verify recomputes sha256)")
    ml.add_argument("--verify", action="store_true")
    ml.add_argument("--json", action="store_true")
    ml.set_defaults(func=cmd_models_list)
    md = msub.add_parser("download", help="download pinned models (online; shows size and asks first)")
    md.add_argument("names", nargs="*", help="model names, or all (default)")
    md.add_argument("--yes", action="store_true", help="do not ask (the user already approved the size)")
    md.add_argument("--json", action="store_true")
    md.set_defaults(func=cmd_models_download)
    mr = msub.add_parser("remove", help="delete downloaded models or an unfinished download (asks first)")
    mr.add_argument("names", nargs="+", help="model names")
    mr.add_argument("--yes", action="store_true", help="do not ask (the user already approved)")
    mr.add_argument("--json", action="store_true")
    mr.set_defaults(func=cmd_models_remove)

    st = sub.add_parser("status", help="queue per stage, speed, time left, item counts")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)
    ing = sub.add_parser("ingest", help="queue and run pending processing stages")
    ing.add_argument("--stage", action="append", help="only this stage (repeatable)")
    ing.add_argument("--limit", type=int, default=None, help="stop after N jobs")
    ing.add_argument("--wait", action="store_true", help="if the app is processing, wait until it is done")
    ing.add_argument("--json", action="store_true")
    ing.set_defaults(func=cmd_ingest)
    im = sub.add_parser("import", help="bring new files from the watch folders into sources/ (verified)")
    im.add_argument("--dry-run", action="store_true", help="only show what would be imported")
    im.add_argument("--source", action="append", help="only this source kind (repeatable)")
    im.add_argument("--batch", metavar="ID", action="append", help="only these files added in the app (repeatable)")
    im.add_argument("--wait", action="store_true", help="if another import is running, wait until it is done")
    im.add_argument("--json", action="store_true")
    im.set_defaults(func=cmd_import)
    ad = sub.add_parser("add", help="add files and folders from anywhere: they are copied, imported and processed")
    ad.add_argument("paths", metavar="PATH", nargs="+")
    ad.add_argument("--collection", metavar="NAME", help="the folder in the library for all of them (default: each folder's own name)")
    ad.add_argument("--kind", choices=("folders", "films", "games"),
                    help="what the pictures are: films or games have a folder for each title (default: found out)")
    ad.add_argument("--json", action="store_true")
    ad.set_defaults(func=cmd_add)
    sa = sub.add_parser("samples", help="add the sample pictures of the app, to try the library with")
    sa.add_argument("--json", action="store_true")
    sa.set_defaults(func=cmd_samples)
    wa = sub.add_parser("watch", help="the folders vl import looks in: list, add, remove (machine.toml)")
    wsub = wa.add_subparsers(dest="watch_cmd", required=True)
    wl = wsub.add_parser("list", help="the watched folders")
    wd = wsub.add_parser("add", help="watch one more folder: its files are copied, it stays as it is")
    wd.add_argument("dir")
    wd.add_argument("--collection", metavar="NAME", help="its name in the library (default: the folder's own name)")
    wd.add_argument("--kind", choices=("auto", "books", "folders", "films", "games"), help="what it holds (default: found out)")
    wr = wsub.add_parser("remove", help="stop watching a folder; no file is touched")
    wr.add_argument("dir", help="its path, or its id from vl watch list")
    for x in (wl, wd, wr):
        x.add_argument("--json", action="store_true")
        x.set_defaults(func=cmd_watch)
    vc = sub.add_parser("vectors", help="embeddings: status, nearest items to an item (similar ID) or a text (text QUERY)")
    vsub = vc.add_subparsers(dest="vectors_cmd", required=True)
    vs = vsub.add_parser("status", help="pictures with and without an embedding")
    vs.add_argument("--json", action="store_true")
    vs.set_defaults(func=cmd_vectors)
    vi = vsub.add_parser("similar", help="items that look like this item")
    vi.add_argument("item", type=int)
    vi.add_argument("-n", type=int, default=12)
    vi.add_argument("--json", action="store_true")
    vi.set_defaults(func=cmd_vectors)
    vt = vsub.add_parser("text", help="items that match an English text (loads the model's text encoder)")
    vt.add_argument("text")
    vt.add_argument("-n", type=int, default=12)
    vt.add_argument("--json", action="store_true")
    vt.set_defaults(func=cmd_vectors)
    at = sub.add_parser("autotag", help="zero-shot auto-tags: status, preview of the rule, calibrate")
    asub = at.add_subparsers(dest="autotag_cmd", required=True)
    for name, hlp in (("status", "auto-tags in the library per facet and label"),
                      ("preview", "what the current rule would give (no writes)"),
                      ("calibrate", "label statistics for the current vocabulary and model; precision against source tags")):
        x = asub.add_parser(name, help=hlp)
        x.add_argument("--json", action="store_true")
        x.set_defaults(func=cmd_autotag)
    cp = sub.add_parser("caption", help="descriptions by the captioning model: run, status, stop, auto")
    csub = cp.add_subparsers(dest="caption_cmd", required=True)
    cr = csub.add_parser("run", help="describe the pictures without a description now (hours: see status first)")
    cr.add_argument("--limit", type=int, default=None, help="stop after N jobs")
    cr.add_argument("--sample", type=int, default=None, help="only a stratified sample of N pictures (a measurement)")
    cr.add_argument("--seed", type=int, default=43, help="the sample's random seed")
    # the app's background run: also waits out a GPU that other programs use
    cr.add_argument("--keep-going", action="store_true", help=argparse.SUPPRESS)
    cr.add_argument("--json", action="store_true")
    cr.set_defaults(func=cmd_caption)
    for name, hlp in (("status", "described, left, speed and time left"),
                      ("stop", "pause a running description run (the rest stays queued)")):
        x = csub.add_parser(name, help=hlp)
        x.add_argument("--json", action="store_true")
        x.set_defaults(func=cmd_caption)
    ca = csub.add_parser("auto", help="on: the app describes pictures in the background while open; off: only vl caption run")
    ca.add_argument("state", choices=("on", "off"))
    ca.add_argument("--json", action="store_true")
    ca.set_defaults(func=cmd_caption)
    du = sub.add_parser("dups", help="near-duplicate groups: counts; --refresh checks new similar pairs now")
    du.add_argument("--refresh", action="store_true", help="check new or changed pairs now (also runs after each processing run)")
    du.add_argument("--force", action="store_true", help="with --refresh: even when nothing changed")
    du.add_argument("--json", action="store_true")
    du.set_defaults(func=cmd_dups)
    sta = sub.add_parser("stats", help="counts per source, kind and work; disk per folder")
    sta.add_argument("--json", action="store_true")
    sta.set_defaults(func=cmd_stats)
    er = sub.add_parser("errors", help="failed jobs with reasons; --retry queues them again")
    er.add_argument("--stage", default=None)
    er.add_argument("--retry", action="store_true")
    er.add_argument("--json", action="store_true")
    er.set_defaults(func=cmd_errors)
    sp = sub.add_parser("spreads", help="two-page spreads per book; --join/--keep/--auto L-R --book NAME decides a pair")
    sp.add_argument("--book", default=None, help="part of a book's title")
    spg = sp.add_mutually_exclusive_group()
    spg.add_argument("--join", metavar="L-R", help="show these facing pages as one spread")
    spg.add_argument("--keep", metavar="L-R", help="keep these facing pages apart")
    spg.add_argument("--auto", metavar="L-R", help="forget the decision: the seam decides again")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_spreads)
    rc = sub.add_parser("relocate-check", help="do all stored paths resolve under this root? (read-only)")
    rc.add_argument("--json", action="store_true")
    rc.set_defaults(func=cmd_relocate_check)
    dbp = sub.add_parser("db", help="database: info, migrate, checkpoint (before copying the folder)")
    dsub = dbp.add_subparsers(dest="db_cmd", required=True)
    for name, hlp in (("info", "schema version, size, row counts, integrity"),
                      ("migrate", "apply pending migrations (backs up first)"),
                      ("checkpoint", "write the WAL into library.db (before copying the folder)")):
        x = dsub.add_parser(name, help=hlp)
        x.add_argument("--json", action="store_true")
        x.set_defaults(func=cmd_db)
    sc = sub.add_parser("screenshot", help="headless Edge screenshot of a library HTML file, local URL or app route")
    sc.add_argument("target")
    sc.add_argument("--out")
    sc.add_argument("--width", type=int, default=1400)
    sc.add_argument("--height", type=int, default=1800)
    sc.add_argument("--json", action="store_true")
    sc.set_defaults(func=cmd_screenshot)

    sv = sub.add_parser("serve", help="start the app on 127.0.0.1 (writes data/server.json)")
    sv.add_argument("--port", type=int, help="port (default: server.port in library.toml)")
    sv.add_argument("--open", action="store_true", help="open the app in the browser")
    sv.add_argument("--no-state", action="store_true", help=argparse.SUPPRESS)  # vl smoke: leave server.json alone
    sv.add_argument("--anyway", action="store_true", help="open it although its packages are older than the app's files")
    sv.set_defaults(func=cmd_serve)
    sm = sub.add_parser("smoke", help="start a test server, check health, grid, search, thumbnail, detail; stop")
    sm.add_argument("--json", action="store_true")
    sm.set_defaults(func=cmd_smoke)
    wb = sub.add_parser("web", help="build the web interface with the portable Node (build, dev, install, status)")
    wb.add_argument("action", choices=["build", "dev", "install", "status"], nargs="?", default="status")
    wb.add_argument("--offline", action="store_true", help="install packages only from runtime/node-data/cache")
    wb.add_argument("--force", action="store_true", help="install: unpack Node again")
    wb.add_argument("--port", type=int, default=5173, help="dev: port of the dev server")
    wb.add_argument("--json", action="store_true")
    wb.set_defaults(func=cmd_web)
    stp = sub.add_parser("stop", help="stop the running app (from data/server.json)")
    stp.add_argument("--json", action="store_true")
    stp.set_defaults(func=cmd_stop)
    bk = sub.add_parser("backup", help="zip your user data (manual tags, notes, collections, ...)")
    bk.add_argument("--to", help="write the zip into this folder (default data/userdata/backups, last 10 kept)")
    bk.add_argument("--daily", action="store_true", help="only if there is no backup from today and something changed")
    bk.add_argument("--json", action="store_true")
    bk.set_defaults(func=cmd_backup)
    rs = sub.add_parser("restore", help="put the user data of a backup zip back (needs --yes)")
    rs.add_argument("zip")
    rs.add_argument("--yes", action="store_true", help="really replace the current user data (it is zipped first)")
    rs.add_argument("--json", action="store_true")
    rs.set_defaults(func=cmd_restore)
    dr = sub.add_parser("drives", help="the drives of this PC and the copies of this library on them")
    dr.add_argument("--json", action="store_true")
    dr.set_defaults(func=cmd_drives)
    ct = sub.add_parser("copy-to", help="make a checked, runnable copy of the library on a drive, go on with it, or bring it up to date")
    ct.add_argument("dir", help='the folder, for example "E:\\Visual Library"; a drive alone (E:) means that folder on it')
    ct.add_argument("--with", dest="with_", metavar="PARTS", action="append", default=[], help="parts to take too, by comma: descriptions")
    ct.add_argument("--without", metavar="PARTS", action="append", default=[], help="parts to leave out: books,films,games,folders,search")
    ct.add_argument("--dry-run", action="store_true", help="only say what would be copied, how big it is and how long it takes")
    ct.add_argument("--move", action="store_true", help="move the library: everything goes, and the copy is the library from then on")
    ct.add_argument("--discard-changes", action="store_true", help="update although changes on the copy were not brought back: they are given up")
    ct.add_argument("--json", action="store_true")
    ct.set_defaults(func=cmd_copy_to)
    bb = sub.add_parser("bring-back", help="bring what was changed or added on a copy back into this library")
    bb.add_argument("dir", help='the folder of the copy, for example "E:\\Visual Library", or its drive (E:)')
    bb.add_argument("--dry-run", action="store_true", help="only say what would come back")
    bb.add_argument("--json", action="store_true")
    bb.set_defaults(func=cmd_bring_back)
    mm = sub.add_parser("make-main", help="the main library is gone: this copy takes its place")
    mm.add_argument("--yes", action="store_true", help="you are sure that the other one is gone for good")
    mm.add_argument("--json", action="store_true")
    mm.set_defaults(func=cmd_make_main)
    cv = sub.add_parser("copy-verify", help="read every file of a copy back from its drive and compare it")
    cv.add_argument("dir")
    cv.add_argument("--json", action="store_true")
    cv.set_defaults(func=cmd_copy_verify)
    vc = sub.add_parser("verify-copy", help="is DST a complete copy of the library at SRC? (read-only)")
    vc.add_argument("src")
    vc.add_argument("dst")
    vc.add_argument("--json", action="store_true")
    vc.set_defaults(func=cmd_verify_copy)
    cd = sub.add_parser("cleanup-downloads", help="download-folder files already safe in the library (Recycle Bin)")
    g = cd.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", action="store_true", help="only list them (default)")
    g.add_argument("--apply", action="store_true", help="send them to the Recycle Bin (needs --yes)")
    cd.add_argument("--yes", action="store_true")
    cd.add_argument("--entries", action="store_true", help="--json: list every file, not the first 100")
    cd.add_argument("--source", action="append", help="only this source kind (repeatable)")
    cd.add_argument("--json", action="store_true")
    cd.set_defaults(func=cmd_cleanup_downloads)
    sh = sub.add_parser("shortcut", help="make (or --remove) the Visual Library shortcut on the desktop")
    sh.add_argument("--remove", action="store_true")
    sh.add_argument("--json", action="store_true")
    sh.set_defaults(func=cmd_shortcut)
    v = sub.add_parser("version", help="show version")
    v.add_argument("--json", action="store_true")
    v.set_defaults(func=cmd_version)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # vl uv / vl python: everything after the first word goes through unchanged.
    if argv and argv[0] == "uv":
        return cmd_uv(argv[1:])
    if argv and argv[0] == "python":
        return cmd_python(argv[1:])
    if argv and not argv[0].startswith("-") and argv[0] not in COMMANDS:
        sys.stderr.write(f"Unknown command: {argv[0]}. Known: {', '.join(COMMANDS)}, uv, python.\n")
        return 2
    parser = build_parser()
    if argv and argv[0] == "test":
        a, rest = parser.parse_known_args(argv)
        a.extra = [x for x in rest if x != "--"]
    else:
        a = parser.parse_args(argv)
    func: Callable[[argparse.Namespace], int] = a.func
    try:
        return func(a)
    except Exception as e:  # last-resort: log and report, never a bare traceback for the user
        log.get("vislib.cli").exception("command %s failed", a.cmd)
        _emit({"ok": False, "error": told(e)}, getattr(a, "json", False), f"Error: {told(e)}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
