"""`vl import`: bring complete new files from the watch folders
into ``sources/<kind>/`` and record them.

Safety, in code:

* A watch-folder file is removed (move mode) only after its verified copy is in
  ``sources/`` *and* the database row for it is committed, after hashing it once more;
  only inside the active watch folder, never anything under the library (one exact
  exception: our own staged copies of an add, ``inbox.is_staged``). A failure at any
  earlier step undoes this file's attempt: the files it placed in ``sources/`` are
  removed (they are our own fresh copies; the original is still in the watch folder) and
  anything it put in quarantine goes back.
* A file in ``sources/`` is never overwritten: copies are written to a hidden temp name
  beside the target and renamed (Windows refuses to rename onto an existing name); a
  name clash with other content gets a `` (2)`` suffix. The only replacements are a
  broken original superseded by a good one and an outdated sidecar: the old
  file goes to ``data/quarantine/`` first, never deleted.
* Imported originals get the read-only attribute.
* Interrupted runs are safe to repeat: an identical unrecorded file already at the target
  is adopted instead of copied twice.

Files added by hand (``vislib.inbox``) go through the same engine: each part of such an
"add" is a watch folder made in code (``Watch.batch``). An add only brings files in: what is
in the library already stays exactly as it is.

Plan statuses (one per candidate): new, supersede (good file for a broken or lost one
with the same source id), restore (a file lost from ``sources/`` comes back with the same
content), upgrade (the image of a metadata-only item arrives), update (new or changed
sidecars for an original already imported), metadata_only, duplicate, removed_by_you (the
user took this content out of the library: an update leaves the file where it is, only an
add brings it in again), conflict, waiting, error.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import sqlite3
import stat
import time
from collections.abc import Callable, Iterable
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config, copyinfo, db, disklimit, handcopy, importers, inbox, jobs, log, paths
from .importers.base import ODD_NAME, Candidate, ItemDraft, RawMeta, is_partial, media_of, stored_name, walk_files
from .importers.folders import path_tags
from .trouble import plain, said, told, trouble

STABLE_SECONDS = 5.0  # size and mtime unchanged across two checks this far apart
SIDECAR_WAIT_SECONDS = 600.0  # an image waits this long for its .json, a .json for its image
CHUNK = 4 * 1024 * 1024
GB = 1024**3
WORK = ("unlink", "supersede", "restore", "upgrade", "new", "update", "metadata_only")  # statuses with work to do
PROCESSED = ("supersede", "upgrade", "new")  # statuses whose items need the processing stages
OTHER_VERSION = "Another version of it is in the library already."
CLOSELY = 5 * GB  # up to this size an add also looks whether the originals it finds here are still whole
WHOLE_HERE = "This file is damaged, and the library has a whole book with the same name."


class ImportRefused(RuntimeError):
    """Import cannot start (disk floor or budget, nothing configured)."""


class ImportConflict(RuntimeError):
    """One file cannot be imported without taking over another file's item."""


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(paths.long_path(p), "rb") as fh:
        while chunk := fh.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _stat(p: Path) -> os.stat_result:
    return os.stat(paths.long_path(p))


def _exists(p: Path) -> bool:
    return os.path.lexists(paths.long_path(p))


def _isfile(p: Path) -> bool:
    return os.path.isfile(paths.long_path(p))


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(paths.long_path(a), paths.long_path(b))
    except OSError:
        return False


def _writable(p: Path) -> None:
    os.chmod(paths.long_path(p), stat.S_IREAD | stat.S_IWRITE)


def _set_readonly(p: Path) -> None:
    os.chmod(paths.long_path(p), stat.S_IREAD)


# ------------------------------------------------------------------ hash cache

def cached_hash(conn: sqlite3.Connection, watch: config.Watch, rel: str, st: os.stat_result) -> str:
    """SHA-256 of a watch-folder file, cached by (watch, path, size, mtime): unchanged files
    are never hashed twice."""
    key = paths.rel_key(rel)
    row = conn.execute("SELECT size, mtime_ns, sha256 FROM hash_cache WHERE watch_key = ? AND relpath_key = ?",
                       (watch.key, key)).fetchone()
    if row and row["size"] == st.st_size and row["mtime_ns"] == st.st_mtime_ns:
        return str(row["sha256"])
    digest = sha256_file(watch.path / rel)
    with db.transaction(conn):
        conn.execute("INSERT INTO hash_cache (watch_key, relpath_key, size, mtime_ns, sha256, checked_at) "
                     "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (watch_key, relpath_key) DO UPDATE SET "
                     "size = excluded.size, mtime_ns = excluded.mtime_ns, sha256 = excluded.sha256, "
                     "checked_at = excluded.checked_at",
                     (watch.key, key, st.st_size, st.st_mtime_ns, digest, db.now()))
    return digest


def _kind_dir(w: config.Watch) -> str:
    """The folder inside the library's originals for this watch: the kind, or what the
    importer's optional ``dest_dir(watch)`` says (folders: ``folders/<collection>``)."""
    fn = getattr(importers.get(w.kind), "dest_dir", None)
    return str(fn(w)) if fn is not None else w.kind


def _rel_in_watch(w: config.Watch, p: Path) -> str:
    return p.relative_to(w.path).as_posix()


# ------------------------------------------------------------------ planning

@dataclass
class Action:
    """What the import will do with one candidate."""

    cand: Candidate
    status: str
    size: int = 0
    sha256: str | None = None
    dest_rel: str | None = None  # relpath under sources/ of the original ("books/x.pdf")
    row_id: int | None = None  # existing source_files row: replaced (supersede/restore) or owner (upgrade/update)
    note: str = ""
    damaged: str | None = None  # a duplicate that is a damaged copy: what is wrong with it
    bad: bool = False  # restore: the library's own file went bad on the disk; it is set aside
    error: str | None = None  # it could not be read or imported: a sentence for the report of an add


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    partials: list[dict[str, Any]] = field(default_factory=list)
    missing_watch_folders: list[dict[str, str]] = field(default_factory=list)
    unreadable: list[dict[str, str]] = field(default_factory=list)
    skipped_kinds: list[str] = field(default_factory=list)

    def by(self, status: str) -> list[Action]:
        return [a for a in self.actions if a.status == status]


def free_name(conn: sqlite3.Connection, rel: str, reserved: set[str], same_sha: str | None = None) -> tuple[str, bool]:
    """A relpath under sources/ that no file uses: ``rel`` itself or ``stem (2).ext`` ...

    Returns (relpath, adopt): adopt is True when a file with exactly this content is
    already at the name but not recorded (an interrupted earlier run): it is reused.
    Names in ``reserved`` (relpath keys) are skipped and never adopted.
    """
    rel = paths.nfc(rel)
    parent, _, name = rel.rpartition("/")
    stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    n = 1
    while True:
        cand = rel if n == 1 else f"{parent + '/' if parent else ''}{stem} ({n}){dot}{ext}"
        key = paths.rel_key(cand)
        if key not in reserved:
            in_db = conn.execute("SELECT 1 FROM source_files WHERE root_key = 'sources' AND relpath_key = ?",
                                 (key,)).fetchone()
            p = paths.from_rel("sources", cand)
            if not in_db and not _exists(p):
                return cand, False
            if not in_db and same_sha and _isfile(p) and sha256_file(p) == same_sha:
                return cand, True
        n += 1


def _went_bad(p: Path, st: os.stat_result, known: sqlite3.Row, sha: str, closely: bool) -> bool:
    """Is an original not what was imported any more (empty, cut off, full of zeros after a power cut)?"""
    if st.st_size != known["size"]:
        return True
    try:
        return closely and sha256_file(p) != sha
    except OSError:
        return False  # in use, say: nothing is known then


def _live_by_sha(conn: sqlite3.Connection, sha: str) -> sqlite3.Row | None:
    return conn.execute("SELECT id, relpath, status, media, sidecar_of, source_key, kind, size FROM source_files WHERE sha256 = ? "
                        "AND status <> 'missing' ORDER BY sidecar_of IS NOT NULL, id LIMIT 1", (sha,)).fetchone()


def _lost_by_sha(conn: sqlite3.Connection, sha: str, media_sidecar: bool) -> sqlite3.Row | None:
    """A recorded original (or metadata-only json) with this content that went missing."""
    return conn.execute("SELECT id, relpath, source_key FROM source_files WHERE sha256 = ? AND status = 'missing' "
                        "AND sidecar_of IS NULL AND (media = 'sidecar') = ? ORDER BY id DESC LIMIT 1",
                        (sha, int(media_sidecar))).fetchone()


def _taken_out(conn: sqlite3.Connection, sha: str) -> bool:
    """Did the user take a file with this content out of the library?"""
    return conn.execute("SELECT 1 FROM removed_files WHERE sha256 = ?", (sha,)).fetchone() is not None


def _primary_by_key(conn: sqlite3.Connection, kind: str, key: str | None) -> sqlite3.Row | None:
    """The original recorded for this source id (live ones first)."""
    if not key:
        return None
    return conn.execute("SELECT id, relpath, status, media, imported_from FROM source_files WHERE kind = ? "
                        "AND source_key = ? AND sidecar_of IS NULL "
                        "ORDER BY status = 'missing', id DESC LIMIT 1", (kind, key)).fetchone()


def _has_data(conn: sqlite3.Connection, owner_id: int, sha: str) -> bool:
    """Is a data file with this content recorded for this original? (Written by hand, the files of two
    pictures can say exactly the same.)"""
    return conn.execute("SELECT 1 FROM source_files WHERE sha256 = ? AND status <> 'missing' AND (sidecar_of = ? OR id = ?)",
                        (sha, owner_id, owner_id)).fetchone() is not None


def _older(st: os.stat_result, recorded_ns: int | None) -> bool:
    """Is a data file older than the one the library has? Two watched folders can hold the same
    download, saved on different days: the newer details stay. (Some drives keep a date to two
    seconds only.)"""
    return recorded_ns is not None and st.st_mtime_ns < recorded_ns - 2_000_000_000


def _data_date(conn: sqlite3.Connection, row_id: int) -> int | None:
    """The date of the data file recorded for an original (or for metadata without its picture)."""
    return conn.execute("SELECT max(mtime_ns) FROM source_files WHERE status = 'ok' AND (sidecar_of = ? OR (id = ? AND media = 'sidecar'))",
                        (row_id, row_id)).fetchone()[0]


def _cut_off_here(conn: sqlite3.Connection, rel: str, main: Path, size: int) -> sqlite3.Row | None:
    """The damaged original at the very place of a new file, when it is the beginning of that file:
    the user saved a picture again that had come in cut off. Another picture that only has the
    same name does not begin the same (a few bytes prove nothing: many files share their header)."""
    row = conn.execute("SELECT id, relpath, size FROM source_files WHERE root_key = 'sources' AND relpath_key = ? AND status = 'broken' "
                       "AND sidecar_of IS NULL AND source_key IS NULL", (paths.rel_key(rel),)).fetchone()
    if row is None or row["size"] > size:
        return None
    try:
        with open(paths.long_path(paths.from_rel("sources", row["relpath"])), "rb") as old, open(paths.long_path(main), "rb") as new:
            begins = old.read(65536)
            return row if len(begins) >= 4096 and new.read(len(begins)) == begins else None
    except OSError:
        return None


def _stayed_at_home(row: sqlite3.Row) -> bool:
    """Is this an original that a copy on a drive was made without? It is recorded as
    missing there, but it lies in the main library."""
    return row["status"] == "missing" and copyinfo.part_of(row["relpath"]) in copyinfo.left_out()


def reconcile(conn: sqlite3.Connection, dry: bool = False, sha: str | None = None,
              key: tuple[str, str | None] | None = None) -> dict[str, int]:
    """Mark originals that disappeared from sources/ as missing (items greyed, kept), and
    bring back the ones that reappeared. Recorded originals that lost their
    read-only attribute (an import stopped between its commit and its last step) get it
    back, and a damaged one that can be read after all is whole (its check had failed for want
    of memory, say). ``dry`` only counts. With ``sha`` and ``key`` (kind, source id) only the
    originals with this content or this id are looked at: an add asks about its own files, not
    about all of sources/."""
    gone, back, healed, relocked = [], [], [], 0
    sql = "SELECT id, root_key, relpath, status, kind, sha256 FROM source_files"
    rows = conn.execute(sql) if sha is None else conn.execute(
        sql + " WHERE sha256 = ? OR (kind = ? AND source_key = ? AND sidecar_of IS NULL)", (sha, *(key or ("", None))))
    for r in rows.fetchall():
        try:
            p = paths.from_rel(r["root_key"], r["relpath"])
            st = os.stat(paths.long_path(p))
            present = True
        except (paths.PathError, OSError):
            present = False
        if present and st.st_mode & stat.S_IWRITE and r["root_key"] == "sources":
            relocked += 1
            if not dry:
                _set_readonly(p)
        if r["status"] != "missing" and not present:
            gone.append(r["id"])
        elif r["status"] == "missing" and present:
            back.append(r["id"])
        elif r["status"] == "broken" and r["sha256"] and not dry and _opens(r["kind"], p) and sha256_file(p) == r["sha256"]:
            healed.append(r["id"])
    if (gone or back or healed) and not dry:
        with db.transaction(conn):
            for i in healed:
                conn.execute("UPDATE source_files SET status = 'ok', error = NULL WHERE id = ?", (i,))
                conn.execute("UPDATE items SET broken_original = 0, updated_at = ? WHERE source_file_id = ?", (db.now(), i))
                jobs.reset_items(conn, [r[0] for r in conn.execute("SELECT id FROM items WHERE source_file_id = ?", (i,))])
            for i in gone:
                conn.execute("UPDATE source_files SET status = 'missing' WHERE id = ?", (i,))
                conn.execute("UPDATE items SET source_missing = 1, updated_at = ? WHERE source_file_id = ?", (db.now(), i))
            for i in back:
                conn.execute("UPDATE source_files SET status = CASE WHEN error IS NULL OR error LIKE 'metadata:%' "
                             "THEN 'ok' ELSE 'broken' END WHERE id = ?", (i,))
                conn.execute("UPDATE items SET source_missing = 0, updated_at = ? WHERE source_file_id = ?", (db.now(), i))
                jobs.reset_items(conn, [r[0] for r in conn.execute(
                    "SELECT id FROM items WHERE source_file_id = ?", (i,))])
    return {"missing": len(gone), "back": len(back), "relocked": relocked}


def make_plan(conn: sqlite3.Connection, watches: list[config.Watch] | None = None, *, closely: bool = False,
              say: Callable[[str], None] | None = None, wait: bool = True,
              now: float | None = None) -> Plan:
    """Look at the watch folders (read-only) and decide what each file needs. ``closely``: an
    original that is here already is read again, to see whether it is still what was imported;
    without it only its size tells."""
    say = say or (lambda m: None)
    watches = list(config.watch_folders() if watches is None else watches)
    plan = Plan()
    reserved: set[str] = set()
    pending_stable: list[tuple[Action, Path, os.stat_result]] = []
    t_now = time.time() if now is None else now
    walked: set[Path] = set()  # an "auto" folder is looked at once per kind: what is odd in it is said once
    for w in watches:
        imp = importers.get(w.kind)
        if imp is None:
            plan.skipped_kinds.append(w.kind)
            continue
        if not os.path.isdir(paths.long_path(w.path)):
            if w.path not in walked:
                plan.missing_watch_folders.append({"kind": w.kind, "path": str(w.path)})
            walked.add(w.path)
            continue
        errs: list[tuple[str, str]] = []
        try:
            for f in walk_files(w.path, errs) if w.path not in walked else ():
                if not is_partial(f):
                    continue
                try:
                    st = _stat(f)
                except OSError:
                    continue  # finished (renamed) or deleted meanwhile
                plan.partials.append({"kind": w.kind, "rel": _rel_in_watch(w, f), "size": st.st_size,
                                      "minutes_since_change": round((t_now - st.st_mtime) / 60, 1)})
            n = 0
            health: dict[int, str | None] = {}
            cands: Iterable[Candidate] = imp.scan(w)
            if getattr(imp, "merge_copies", False):
                cands = _merge_copies(conn, w, list(cands))
            if getattr(imp, "editions", False):
                cands = _healthy_first(conn, w, list(cands), health)
            for cand in cands:
                n += 1
                if n % 2000 == 0:
                    say(f"  {w.kind}: {n} files looked at")
                try:  # an add is complete when it is sealed: its files never wait
                    act = _plan_one(conn, cand, reserved, math.inf if w.batch else t_now, health, closely)
                except OSError as e:  # vanished or locked meanwhile: report, go on
                    act = Action(cand, "error", note=trouble(e), error=f"It could not be read: {trouble(e)}.")
                plan.actions.append(act)
                if act.status in WORK:
                    for p in ([cand.main] if cand.main is not None else []) + cand.sidecars:
                        try:
                            st = _stat(p)
                        except OSError:
                            continue
                        if not w.batch and t_now - st.st_mtime < STABLE_SECONDS * 2:
                            pending_stable.append((act, p, st))
        except OSError as e:
            if w.path not in walked:
                plan.unreadable.append({"kind": w.kind, "path": str(w.path), "error": trouble(e)})
        plan.unreadable += [{"kind": w.kind, "path": p, "error": m} for p, m in errs]
        walked.add(w.path)
    if pending_stable and wait:  # recently changed files: check again after the stability window
        time.sleep(STABLE_SECONDS)
        for act, p, st in pending_stable:
            try:
                st2 = _stat(p)
                changed = (st2.st_size, st2.st_mtime_ns) != (st.st_size, st.st_mtime_ns)
            except OSError:
                changed = True
            if changed and act.status != "waiting":
                act.status, act.note = "waiting", "still being written"
    return plan


def _same_shared(kind: str, recorded: Path, new: Path) -> bool:
    """The importer's own idea of "nothing really changed" (e.g. only a save date), else bytes."""
    imp = importers.get(kind)
    same = getattr(imp, "same_shared", None)
    if same is None or not _isfile(recorded):
        return False
    try:
        return bool(same(recorded, new))
    except (OSError, ValueError):
        return False


def _valid(check: Callable[[Path], bool], p: Path) -> bool:
    try:
        return bool(check(p))
    except (OSError, ValueError):
        return False


def _shared_changed(conn: sqlite3.Connection, cand: Candidate, memo: set[str]) -> bool:
    """A folder-level file of this candidate (the ``_info.json`` of its title) that is not imported
    yet or changed for real: the folder's imported files must take its metadata in again."""
    w = cand.watch
    for s in cand.shared:
        try:
            st = _stat(s)
        except OSError:
            continue  # gone meanwhile: nothing new to take in
        rin = _rel_in_watch(w, s)
        sha = cached_hash(conn, w, rin, st)
        rel = paths.nfc(f"{_kind_dir(w)}/{rin}")
        mark = f"shared:{paths.rel_key(rel)}:{sha}"
        if f"{mark}:same" in memo:
            continue
        if f"{mark}:changed" in memo:
            return True
        valid = getattr(importers.get(w.kind), "valid_shared", None)
        if time.time() - st.st_mtime < STABLE_SECONDS * 2 or (valid is not None and not _valid(valid, s)):
            # being written, or cut off: never let it replace good metadata; the next run looks again
            memo.add(f"{mark}:same")
            continue
        row = conn.execute("SELECT sha256, mtime_ns FROM source_files WHERE root_key = 'sources' AND relpath_key = ? "
                           "AND status <> 'missing'", (paths.rel_key(rel),)).fetchone()
        same = row is not None and (row["sha256"] == sha or _older(st, row["mtime_ns"])
                                    or _same_shared(w.kind, paths.from_rel("sources", rel), s))
        memo.add(f"{mark}:{'same' if same else 'changed'}")
        if not same:
            return True
    return False


def _as_edition(cand: Candidate, sha: str) -> str:
    """Give a file whose source id is taken by different content its own id (importers with
    ``editions = True``, books: another edition or a second book with the same name)."""
    cand.source_key = f"{cand.source_key}#{sha[:16]}"
    return f"key:{cand.watch.kind}:{cand.source_key}"


def _health(kind: str, p: Path | None) -> str | None:
    """The importer's check of a watch-folder file, for planning: the error when the file
    is a damaged copy (cut off, corrupt), else None. A file that is whole but unusable
    (locked, DRM) is not a damaged copy (``damaged_copy(error)``): it stays an edition."""
    imp = importers.get(kind)
    if p is None or imp is None:
        return None
    try:
        err = imp.check(p)
    except Exception as e:  # noqa: BLE001 - one odd file must not stop the plan
        return f"it cannot be checked ({type(e).__name__})"
    return err if err and getattr(imp, "damaged_copy", lambda e: True)(err) else None


def _opens(kind: str, p: Path) -> bool:
    """Does an original pass its importer's check, with nothing against it at all? (A locked book
    is whole, but nobody can look at it.)"""
    imp = importers.get(kind)
    try:
        return imp is not None and imp.check(p) is None
    except Exception:  # noqa: BLE001 - one odd file must not stop an import
        return False


def _merge_copies(conn: sqlite3.Connection, w: config.Watch, cands: list[Candidate]) -> list[Candidate]:
    """For importers with ``merge_copies``: one candidate per content; one with a data file of its own,
    else the shallowest path (then the first by name) is the main, the others are its ``copies``."""
    groups: dict[str, list[Candidate]] = {}
    out: list[Candidate] = []
    for c in cands:
        if c.main is None:
            out.append(c)
            continue
        try:
            sha = cached_hash(conn, w, c.rel, _stat(c.main))
        except OSError:
            out.append(c)  # _plan_one reports it
            continue
        groups.setdefault(sha, []).append(c)
    for sha, group in groups.items():
        group.sort(key=lambda c: (not c.sidecars, c.rel.count("/"), c.rel))
        main = group[0]
        main.sha256, main.copies = sha, [c.rel for c in group[1:]]
        out.append(main)
    return sorted(out, key=lambda c: c.rel)


def _stale(conn: sqlite3.Connection, kind: str, row_id: int, cand: Candidate) -> bool:
    """The importer's ``stale(item_meta, cand)``: does the recorded item still match?"""
    fn = getattr(importers.get(kind), "stale", None)
    if fn is None:
        return False
    row = conn.execute("SELECT meta_json FROM items WHERE source_file_id = ? AND parent_id IS NULL "
                       "ORDER BY id LIMIT 1", (row_id,)).fetchone()
    if row is None:
        return False
    try:
        return bool(fn(json.loads(row[0] or "{}"), cand))
    except (ValueError, TypeError):
        return True


def _healthy_first(conn: sqlite3.Connection, w: config.Watch, cands: list[Candidate],
                   health: dict[int, str | None]) -> list[Candidate]:
    """For importers with editions: check the files not imported yet and plan the healthy
    ones first, so a good copy, not a damaged one, takes the source id."""
    for c in cands:
        if c.main is None:
            continue
        try:
            sha = cached_hash(conn, w, c.rel, _stat(c.main))
        except OSError:
            continue  # _plan_one reports it
        if _live_by_sha(conn, sha) is None and (w.batch or not _taken_out(conn, sha)):
            health[id(c)] = _health(w.kind, c.main)
    return sorted(cands, key=lambda c: bool(health.get(id(c))))  # stable: scan order otherwise


def _plan_one(conn: sqlite3.Connection, cand: Candidate, reserved: set[str], t_now: float,
              health: dict[int, str | None] | None = None, closely: bool = False) -> Action:
    w = cand.watch
    ktag = f"key:{w.kind}:{cand.source_key}" if cand.source_key else None
    if cand.main is None:  # sidecar(s) without their original
        sts = [_stat(s) for s in cand.sidecars]
        size = sum(st.st_size for st in sts)
        if any(t_now - st.st_mtime < SIDECAR_WAIT_SECONDS for st in sts):
            return Action(cand, "waiting", size=size, note="metadata file waiting for its image")
        shas = [cached_hash(conn, w, _rel_in_watch(w, s), st) for s, st in zip(cand.sidecars, sts)]
        if w.batch:
            reconcile(conn, sha=shas[0], key=(w.kind, cand.source_key))
        if all(_live_by_sha(conn, sha) for sha in shas):
            if not w.batch and cand.shared and ktag and ktag not in reserved and _shared_changed(conn, cand, reserved):
                prim = _primary_by_key(conn, w.kind, cand.source_key)
                if prim is not None and prim["status"] != "missing" and prim["media"] == "sidecar":
                    reserved.add(ktag)
                    return Action(cand, "update", size=0, row_id=prim["id"], dest_rel=prim["relpath"],
                                  note="the folder's shared metadata file is new or changed")
            return Action(cand, "duplicate", size=size, note="metadata already imported")
        if not w.batch and all(_live_by_sha(conn, sha) or _taken_out(conn, sha) for sha in shas):
            return Action(cand, "removed_by_you", size=size, note="you removed it from the library")
        if ktag and ktag in reserved:
            return Action(cand, "conflict", size=size, note="the same source id twice in this import")
        if ktag:
            reserved.add(ktag)
        prim = _primary_by_key(conn, w.kind, cand.source_key)
        if prim is not None and (prim["status"] != "missing" or _stayed_at_home(prim)):
            if w.batch or prim["status"] == "missing" or _older(sts[0], _data_date(conn, prim["id"])):
                return Action(cand, "duplicate", size=size, note="its item is in the library already")
            return Action(cand, "update", size=size, row_id=prim["id"], dest_rel=prim["relpath"],
                          note="newer metadata for an item already imported")
        lost = _lost_by_sha(conn, shas[0], media_sidecar=True)
        if lost is None and prim is not None and prim["media"] == "sidecar":
            lost = prim  # a lost metadata-only json saved again (maybe changed)
        if lost is not None and paths.rel_key(lost["relpath"]) not in reserved \
                and not _exists(paths.from_rel("sources", lost["relpath"])):
            reserved.add(paths.rel_key(lost["relpath"]))
            return Action(cand, "restore", size=size, dest_rel=lost["relpath"], row_id=lost["id"],
                          note="brings back the metadata of a metadata-only item")
        return Action(cand, "metadata_only", size=size)
    st = _stat(cand.main)
    if cand.expects_sidecar and not cand.sidecars and t_now - st.st_mtime < SIDECAR_WAIT_SECONDS:
        return Action(cand, "waiting", size=st.st_size, note="image waiting for its metadata file")
    sha = cached_hash(conn, w, cand.rel, st)
    if cand.sha256 is not None and cand.sha256 != sha:  # changed since _merge_copies looked
        return Action(cand, "waiting", size=st.st_size, note="changed while it was looked at")
    cand.sha256 = sha
    side_sts = [_stat(s) for s in cand.sidecars]
    size = st.st_size + sum(x.st_size for x in side_sts)
    if w.batch:
        reconcile(conn, sha=sha, key=(w.kind, cand.source_key))
    known = _live_by_sha(conn, sha)
    if known is not None:
        recorded = paths.from_rel("sources", known["relpath"])
        try:
            there = _stat(recorded)
        except OSError:
            there = None
        if there is not None and os.path.samestat(st, there):  # a move stopped after its commit left a hard link
            if w.batch or config.effective_mode(w) == "move":  # a folder that is only copied keeps its file
                return Action(cand, "unlink", sha256=sha, dest_rel=known["relpath"], row_id=known["id"],
                              note="finishes an interrupted move")
        elif there is not None and known["sidecar_of"] is None and f"sha:{sha}" not in reserved \
                and _went_bad(recorded, there, known, sha, closely):
            return _restore(cand, known, reserved, size, sha, bad=True, note="the library's own file went bad on the disk")
        if w.batch:  # here already: nothing about its item changes, whatever lies beside this copy
            return Action(cand, "duplicate", size=size, sha256=sha, note=f"same as sources/{known['relpath']}")
        side_new = [s for s, x in zip(cand.sidecars, side_sts)
                    if not _has_data(conn, known["id"], cached_hash(conn, w, _rel_in_watch(w, s), x))
                    and not _older(x, _data_date(conn, known["id"]))]
        same_source = not cand.source_key or not known["source_key"] or cand.source_key == known["source_key"]
        if side_new and same_source and known["sidecar_of"] is None and known["media"] != "sidecar":
            if ktag and ktag in reserved:
                return Action(cand, "conflict", size=size, sha256=sha, note="the same source id twice in this import")
            if ktag:
                reserved.add(ktag)
            return Action(cand, "update", size=sum(_stat(s).st_size for s in side_new), sha256=sha,
                          row_id=known["id"], dest_rel=known["relpath"], note="new metadata for an imported file")
        if cand.shared and same_source and known["sidecar_of"] is None and known["media"] != "sidecar" \
                and _shared_changed(conn, cand, reserved) and not (ktag and ktag in reserved):
            if ktag:
                reserved.add(ktag)
            return Action(cand, "update", size=0, sha256=sha, row_id=known["id"], dest_rel=known["relpath"],
                          note="the folder's shared metadata file is new or changed")
        if known["kind"] == w.kind and known["sidecar_of"] is None and known["media"] != "sidecar" \
                and f"stale:{known['id']}" not in reserved and _stale(conn, w.kind, known["id"], cand):
            reserved.add(f"stale:{known['id']}")
            return Action(cand, "update", size=0, sha256=sha, row_id=known["id"], dest_rel=known["relpath"],
                          note="the same file was added to or removed from a folder")
        return Action(cand, "duplicate", size=size, sha256=sha, note=f"same as sources/{known['relpath']}")
    if not w.batch and _taken_out(conn, sha) and _lost_by_sha(conn, sha, media_sidecar=False) is None:
        return Action(cand, "removed_by_you", size=size, sha256=sha, note="you removed it from the library")
    if f"sha:{sha}" in reserved:
        return Action(cand, "duplicate", size=size, sha256=sha, note="same as another new file in this import")
    editions = bool(cand.source_key) and bool(getattr(importers.get(w.kind), "editions", False))
    damaged: str | None = None
    if editions:  # health decides who gets a source id; make_plan checked new files already
        damaged = health[id(cand)] if health is not None and id(cand) in health else _health(w.kind, cand.main)
        if damaged and t_now - st.st_mtime < STABLE_SECONDS * 2:  # maybe still being copied in
            return Action(cand, "waiting", size=size, sha256=sha, note="still being written")
        if damaged and not w.batch and conn.execute("SELECT 1 FROM removed_files WHERE source_key = ?", (cand.source_key,)).fetchone():
            return Action(cand, "removed_by_you", size=size, sha256=sha, note="a damaged copy of a book you removed from the library")
    if ktag and ktag in reserved:
        if not editions:
            return Action(cand, "conflict", size=size, sha256=sha, note="the same source id twice in this import")
        if damaged:  # healthy files are planned first, so the id holder here is the better copy
            return Action(cand, "duplicate", size=size, sha256=sha, damaged=damaged, error=WHOLE_HERE,
                          note=f"a damaged copy ({damaged}) of another file in this import")
        ktag = _as_edition(cand, sha)
    reserved.add(f"sha:{sha}")
    if ktag:
        reserved.add(ktag)
    lost = _lost_by_sha(conn, sha, media_sidecar=False)
    if lost is not None and paths.rel_key(lost["relpath"]) not in reserved \
            and not _exists(paths.from_rel("sources", lost["relpath"])):
        return _restore(cand, lost, reserved, size, sha, note="brings back an original that went missing from sources/")
    prim = _primary_by_key(conn, w.kind, cand.source_key)
    if prim is not None:
        home = _stayed_at_home(prim)  # not lost: nothing may take its place, and nobody can say here if it is whole
        if prim["media"] == "sidecar":  # present or lost, a json row never takes an image's place
            dest, _ = free_name(conn, f"{_kind_dir(w)}/{stored_name(cand.rel)}", reserved, sha)
            reserved.add(paths.rel_key(dest))
            return Action(cand, "upgrade", size=size, sha256=sha, dest_rel=dest, row_id=prim["id"],
                          note="the image of a metadata-only item")
        if prim["status"] in ("broken", "missing") and not home:
            if damaged and prim["status"] == "broken":
                return Action(cand, "duplicate", size=size, sha256=sha, damaged=damaged,
                              note=f"another damaged copy ({damaged}) of the damaged sources/{prim['relpath']}")
            dest = prim["relpath"]
            if paths.rel_key(dest) in reserved or (prim["status"] == "missing"
                                                    and _exists(paths.from_rel("sources", dest))):
                dest, _ = free_name(conn, dest, reserved, sha)
            reserved.add(paths.rel_key(dest))
            return Action(cand, "supersede", size=size, sha256=sha, dest_rel=dest, row_id=prim["id"],
                          note=f"replaces a {prim['status']} original")
        if not editions:
            return Action(cand, "conflict", size=size, sha256=sha,
                          note=f"a different file with the same source id is already imported (sources/{prim['relpath']})")
        if damaged and not home:  # e.g. the damaged first download, still in the watch folder after a good copy replaced it
            return Action(cand, "duplicate", size=size, sha256=sha, damaged=damaged, error=WHOLE_HERE,
                          note=f"a damaged copy ({damaged}) of sources/{prim['relpath']}, which is kept")
        reserved.add(_as_edition(cand, sha))
    cut = None if cand.source_key else _cut_off_here(conn, f"{_kind_dir(w)}/{stored_name(cand.rel)}", cand.main, st.st_size)
    if cut is not None and paths.rel_key(cut["relpath"]) not in reserved:
        reserved.add(paths.rel_key(cut["relpath"]))
        return Action(cand, "supersede", size=size, sha256=sha, dest_rel=cut["relpath"], row_id=cut["id"],
                      note="the whole file of a damaged original")
    dest, _ = free_name(conn, f"{_kind_dir(w)}/{stored_name(cand.rel)}", reserved, sha)
    reserved.add(paths.rel_key(dest))
    return Action(cand, "new", size=size, sha256=sha, dest_rel=dest)


def _restore(cand: Candidate, row: sqlite3.Row, reserved: set[str], size: int, sha: str, note: str, bad: bool = False) -> Action:
    """A good copy of a recorded original goes back to its place."""
    kind = cand.watch.kind
    reserved |= {f"sha:{sha}", paths.rel_key(row["relpath"])}
    if row["source_key"] and getattr(importers.get(kind), "editions", False):  # it may be an edition: keep its recorded id
        cand.source_key = row["source_key"]
        reserved.add(f"key:{kind}:{cand.source_key}")
    return Action(cand, "restore", size=size, sha256=sha, dest_rel=row["relpath"], row_id=row["id"], note=note, bad=bad)


# ------------------------------------------------------------------ file transfer

def _same_volume(a: Path, b_dir: Path) -> bool:
    return os.stat(paths.long_path(a)).st_dev == os.stat(paths.long_path(b_dir)).st_dev


def _under_library(p: Path) -> bool:
    if paths.overlaps_real(p, paths.sources_dir()) or paths.overlaps_real(p, paths.data_dir()):
        return True
    return not paths.testing() and paths.overlaps_real(p, paths.root())


def _assert_in_watch(src: Path, watch: config.Watch) -> None:
    ours = inbox.is_staged(src, watch) if watch.batch else paths.is_within(src, watch.path) and not _under_library(src)
    if not ours:
        raise ImportRefused(f"refusing to remove a file outside the active watch folder: {src}")


def _assert_in_sources(dest: Path) -> None:
    if not paths.is_within(dest, paths.sources_dir()):
        raise ImportRefused(f"refusing to write outside sources/: {dest}")


def copy_verified(src: Path, dest: Path, expect_sha: str, link: bool = False, by_way_of: Path | None = None) -> None:
    """Put ``src`` at ``dest`` (a new name in sources/) with verification, never overwriting.

    ``link`` (move mode, one volume): a hard link, so no space is used twice and the
    original stays until the database row is committed; the source is hashed first.
    Otherwise: stream to a hidden temp file beside the target (or in ``by_way_of``, a folder
    on the same drive) while hashing, fsync, re-read the copy, rename into place.
    """
    _assert_in_sources(dest)
    os.makedirs(paths.long_path(dest.parent), exist_ok=True)
    if _exists(dest):
        raise FileExistsError(f"{dest} already exists")
    if link:
        if sha256_file(src) != expect_sha:
            raise OSError(f"the original changed since it was checked: {src}")
        try:
            os.link(paths.long_path(src), paths.long_path(dest))
            return
        except OSError:
            pass  # no hard links on this file system: copy instead
    tmp = (by_way_of or dest.parent) / f".{dest.name}.vl-part"
    if _exists(tmp):  # our own temp file, left by a copy that was killed or lost power
        os.remove(paths.long_path(tmp))
    h = hashlib.sha256()
    try:
        with open(paths.long_path(src), "rb") as fin, open(paths.long_path(tmp), "xb") as fout:
            while chunk := fin.read(CHUNK):
                h.update(chunk)
                fout.write(chunk)
            fout.flush()
            os.fsync(fout.fileno())
        if h.hexdigest() != expect_sha:
            raise OSError(f"the original changed since it was checked: {src}")
        if sha256_file(tmp) != expect_sha:
            raise OSError(f"the copy does not match the original: {dest}")
        st = _stat(src)
        os.utime(paths.long_path(tmp), ns=(st.st_atime_ns, st.st_mtime_ns))
        os.rename(paths.long_path(tmp), paths.long_path(dest))  # Windows: fails if dest exists
    finally:
        if _exists(tmp):
            os.remove(paths.long_path(tmp))  # our own unfinished temp file


def quarantine(rel: str) -> Path:
    """Move a file out of sources/ into data/quarantine/ (kept, never deleted)."""
    src = paths.from_rel("sources", rel)
    target = paths.data_dir() / "quarantine" / paths.nfc(rel)
    os.makedirs(paths.long_path(target.parent), exist_ok=True)
    n = 2
    while _exists(target):
        target = target.with_name(f"{Path(rel).stem} ({n}){Path(rel).suffix}")
        n += 1
    _writable(src)
    try:
        os.rename(paths.long_path(src), paths.long_path(target))
    except BaseException:
        _set_readonly(src)
        raise
    _set_readonly(target)
    return target


class _Attempt:
    """The file changes of one candidate, undone together if anything fails before the
    database commit; watch-folder originals are removed only after it (move mode)."""

    def __init__(self, w: config.Watch, mode: str) -> None:
        self.w, self.mode = w, mode
        self.placed: list[Path] = []  # our own new files in sources/
        self.adopted: list[Path] = []  # identical unrecorded files found in place
        self.parked: list[tuple[Path, Path]] = []  # (quarantine path, its old place in sources/)
        self.remove: list[tuple[Path, str, Path]] = []  # (watch original, sha, its file in sources/)
        self.linked: list[tuple[Path, str]] = []  # hard links placed: (sources path, sha)
        self.damaged: list[Path] = []  # library files found changed after the commit
        self.link_ok: bool | None = None

    def _link(self, src: Path) -> bool:
        if self.mode != "move":
            return False
        if self.link_ok is None:
            self.link_ok = _same_volume(src, paths.root())
        return self.link_ok

    def place(self, src: Path, rel: str, sha: str, *, keep_original: bool = False) -> None:
        dest = paths.from_rel("sources", rel)
        # an add's half copy lies in its own folder: it goes with it when the user drops the add
        copy_verified(src, dest, sha, link=not keep_original and self._link(src), by_way_of=inbox.batch_dir(self.w.batch) if self.w.batch else None)
        self.placed.append(dest)
        _set_readonly(dest)  # at once: nothing can write to it from here on (a link shares this)
        if _same_file(src, dest):
            self.linked.append((dest, sha))
        if self.mode == "move" and not keep_original:
            self.remove.append((src, sha, dest))

    def adopt(self, src: Path, rel: str, sha: str, *, keep_original: bool = False) -> None:
        dest = paths.from_rel("sources", rel)
        self.adopted.append(dest)
        _set_readonly(dest)
        if self.mode == "move" and not keep_original:
            self.remove.append((src, sha, dest))

    def verify_links(self) -> None:
        """Right before the commit: a hard-linked original must still be what was hashed
        (it is one file with the Downloads copy until the link is removed)."""
        for dest, sha in self.linked:
            if sha256_file(dest) != sha:
                raise OSError(f"the original changed while it was imported: {dest.name}")

    def park(self, rel: str) -> None:
        old = paths.from_rel("sources", rel)
        self.parked.append((quarantine(rel), old))

    def rollback(self) -> None:
        lg = log.get("vislib.importer")
        for p in reversed(self.placed):
            try:
                _writable(p)
                os.remove(paths.long_path(p))  # our own copy; the original is still in the watch folder
            except OSError:
                lg.exception("rollback: could not remove %s", p)
        for q, old in reversed(self.parked):
            try:
                if not _exists(old):
                    _writable(q)
                    os.rename(paths.long_path(q), paths.long_path(old))
                    _set_readonly(old)
            except OSError:
                lg.exception("rollback: could not put %s back", q)
                try:
                    _set_readonly(q)
                except OSError:
                    pass

    def finish(self) -> list[str]:
        """After the commit: remove watch originals (move mode) and make sure the new
        files are read-only. Problems here are reported, never undone (the rows are
        committed); a stop in the middle is repaired by the next run (``unlink`` status,
        reconcile restores read-only)."""
        problems = []
        for src, sha, dest in self.remove:
            try:
                _assert_in_watch(src, self.w)
                if not _isfile(src):
                    continue
                linked = _same_file(src, dest)
                if sha256_file(src) != sha:
                    if not linked:
                        problems.append(f"kept {src.name}: it changed after it was imported")
                        continue
                    self.damaged.append(dest)  # one file: the library copy changed too
                    problems.append(f"{dest.name} changed while it was imported; marked broken")
                _writable(src)  # with a link this also unlocks the library copy, locked again below
                os.remove(paths.long_path(src))
            except (OSError, ImportRefused) as e:
                problems.append(f"could not remove {src.name} from the watch folder: {said(e)}")
        for p in self.placed + self.adopted:
            try:
                _set_readonly(p)
            except OSError as e:
                problems.append(f"could not make {p.name} read-only: {trouble(e)}")
        return problems


# ------------------------------------------------------------------ database writes

def _insert_source(conn: sqlite3.Connection, rel: str, kind: str, sha: str, source_key: str | None,
                   origin_: str, mode: str, sidecar_of: int | None, error: str | None, media: str | None = None) -> int:
    p = paths.from_rel("sources", rel)
    st = _stat(p)
    conn.execute("DELETE FROM removed_files WHERE sha256 = ?", (sha,))  # added again by hand: it does not stay away any more
    return int(conn.execute(
        "INSERT INTO source_files (root_key, relpath, relpath_key, kind, media, size, mtime_ns, sha256, status, "
        "error, source_key, sidecar_of, imported_from, imported_at, import_mode) "
        "VALUES ('sources', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (rel, paths.rel_key(rel), kind, media or media_of(p), st.st_size, st.st_mtime_ns, sha,
         "broken" if error else "ok", error, source_key, sidecar_of, origin_, db.now(), mode)).lastrowid)


def _update_source(conn: sqlite3.Connection, row_id: int, rel: str, sha: str, origin_: str, mode: str,
                   error: str | None) -> None:
    st = _stat(paths.from_rel("sources", rel))
    conn.execute("DELETE FROM removed_files WHERE sha256 = ?", (sha,))
    conn.execute("UPDATE source_files SET relpath = ?, relpath_key = ?, size = ?, mtime_ns = ?, sha256 = ?, "
                 "status = ?, error = ?, imported_from = ?, imported_at = ?, import_mode = ? WHERE id = ?",
                 (rel, paths.rel_key(rel), st.st_size, st.st_mtime_ns, sha, "broken" if error else "ok", error,
                  origin_, db.now(), mode, row_id))


def _tag_id(conn: sqlite3.Connection, facet: str, value: str) -> int:
    key = db.fold(value)
    row = conn.execute("SELECT id FROM tags WHERE facet = ? AND value_key = ?", (facet, key)).fetchone()
    if row:
        return int(row[0])
    return int(conn.execute("INSERT INTO tags (facet, value, value_key) VALUES (?, ?, ?)",
                            (facet, value, key)).lastrowid)


def write_items(conn: sqlite3.Connection, drafts: list[ItemDraft], source_file_id: int | None, source_kind: str,
                broken: bool, takes_over: tuple[int, ...] = ()) -> list[int]:
    """Upsert items with their works, source tags, texts and credits. Manual data and
    user fields (hidden, notes, manual tags) are never touched. Source tags, texts and
    item credits are replaced by what the source says now.

    An item_key that already belongs to another live original is a conflict (raised),
    unless that original is one this import replaces (``takes_over``). An item whose
    original changes has its processing results reset. A metadata-only draft never
    takes an item away from a present original.
    """
    now = db.now()
    ids = []
    for d in drafts:
        old = conn.execute("SELECT i.id, i.source_file_id, s.status, s.media, s.relpath FROM items i "
                           "LEFT JOIN source_files s ON s.id = i.source_file_id WHERE i.item_key = ?",
                           (d.item_key,)).fetchone()
        keep_source = False
        if old is not None and old["source_file_id"] not in (None, source_file_id):
            live = old["status"] is not None and old["status"] != "missing"
            if d.metadata_only and live and old["media"] != "sidecar":
                keep_source = True  # metadata for an item whose image is present: never downgrade it
            elif live and old["source_file_id"] not in takes_over:
                raise ImportConflict(f"item {d.item_key} already belongs to sources/{old['relpath']}")
        work_id = None
        if d.work is not None:
            w = d.work
            had = conn.execute("SELECT title FROM works WHERE work_key = ?", (w.work_key,)).fetchone()
            if had is not None and db.fold(had[0]) == db.fold(w.title) and had[0] != w.title \
                    and not (had[0].isupper() and not w.title.isupper()):
                # two sources spell one work differently ("TIDEWATER", "Tidewater"): keep the stored
                # spelling unless it is all capitals and the new one is not, so re-imports never
                # flip the title back and forth but "TIDEWATER" still becomes "Tidewater"
                w = dataclasses.replace(w, title=had[0])
            conn.execute(
                "INSERT INTO works (kind, work_key, title, year, series, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (work_key) DO UPDATE SET title = excluded.title, year = coalesce(excluded.year, works.year), "
                "series = coalesce(excluded.series, works.series), meta_json = coalesce(excluded.meta_json, works.meta_json)",
                (w.kind, w.work_key, w.title, w.year, w.series,
                 json.dumps(w.meta, ensure_ascii=False) if w.meta else None, now))
            work_id = conn.execute("SELECT id FROM works WHERE work_key = ?", (w.work_key,)).fetchone()[0]
            for role, name in w.credits:  # work credits add up across items (items may tell different parts)
                conn.execute("INSERT OR IGNORE INTO credits (work_id, role, name) VALUES (?, ?, ?)", (work_id, role, name))
        sf = None if keep_source else source_file_id
        conn.execute(
            "INSERT INTO items (item_key, kind, source_file_id, work_id, source_kind, title, page_no, timestamp_s, "
            "width, height, metadata_only, broken_original, meta_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (item_key) DO UPDATE SET source_file_id = coalesce(excluded.source_file_id, items.source_file_id), "
            "work_id = coalesce(excluded.work_id, items.work_id), title = coalesce(excluded.title, items.title), "
            "page_no = excluded.page_no, timestamp_s = excluded.timestamp_s, "
            "width = coalesce(excluded.width, items.width), height = coalesce(excluded.height, items.height), "
            + ("" if keep_source else
               "metadata_only = excluded.metadata_only, broken_original = excluded.broken_original, source_missing = 0, ")
            + "meta_json = coalesce(excluded.meta_json, items.meta_json), updated_at = excluded.updated_at",
            (d.item_key, d.kind, sf, work_id, source_kind, d.title, d.page_no, d.timestamp_s, d.width,
             d.height, int(d.metadata_only), int(broken), json.dumps(d.meta, ensure_ascii=False) if d.meta else None,
             now, now))
        item_id = int(conn.execute("SELECT id FROM items WHERE item_key = ?", (d.item_key,)).fetchone()[0])
        ids.append(item_id)
        if old is not None and not keep_source and old["source_file_id"] not in (None, source_file_id):
            jobs.reset_items(conn, [item_id])  # another file now: every stage runs again
        want = {_tag_id(conn, f, v) for f, v in d.tags if f and v}
        have = {r[0] for r in conn.execute("SELECT tag_id FROM item_tags WHERE item_id = ? AND origin = 'source'",
                                           (item_id,))}
        for t in have - want:
            conn.execute("DELETE FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin = 'source'", (item_id, t))
        for t in want - have:
            conn.execute("INSERT INTO item_tags (item_id, tag_id, origin, created_at) VALUES (?, ?, 'source', ?)",
                         (item_id, t, now))
        if want != have:  # zero-shot tags leave the facets the source fills
            jobs.forget(conn, [item_id], "autotag")
        texts = {k: t for k, t in d.texts if t and t.strip()}
        for (k,) in conn.execute("SELECT kind FROM texts WHERE item_id = ? AND origin = 'source'", (item_id,)).fetchall():
            if k not in texts:
                conn.execute("DELETE FROM texts WHERE item_id = ? AND kind = ? AND origin = 'source'", (item_id, k))
        for k, text in texts.items():
            conn.execute(
                "INSERT INTO texts (item_id, kind, origin, text, search, updated_at) VALUES (?, ?, 'source', ?, ?, ?) "
                "ON CONFLICT (item_id, kind, origin) DO UPDATE SET text = excluded.text, search = excluded.search, "
                "updated_at = excluded.updated_at", (item_id, k, text, db.fold(text), now))
        want_c = {(r, n) for r, n in d.credits if r and n}
        for c in conn.execute("SELECT id, role, name FROM credits WHERE item_id = ? AND origin = 'source'",
                              (item_id,)).fetchall():
            if (c["role"], c["name"]) not in want_c:
                conn.execute("DELETE FROM credits WHERE id = ?", (c["id"],))
        for role, name in want_c:
            conn.execute("INSERT OR IGNORE INTO credits (item_id, role, name) VALUES (?, ?, ?)", (item_id, role, name))
    if source_file_id is not None:  # a book's pages share its original: damaged with it, whole again with it
        conn.execute("UPDATE items SET broken_original = ? WHERE source_file_id = ? AND kind IN ('book_page', 'spread', 'page_region') "
                     "AND broken_original <> ?", (int(broken), source_file_id, int(broken)))
    return ids


# ------------------------------------------------------------------ running

@dataclass
class Result:
    imported: int = 0
    adopted: int = 0
    superseded: int = 0
    restored: int = 0
    upgraded: int = 0
    updated: int = 0
    unlinked: int = 0
    metadata_only: int = 0
    duplicates: int = 0
    broken: int = 0
    failed: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    bytes: int = 0
    items: int = 0
    stopped: str = ""


def _folder_bytes(p: Path) -> int:
    """What a folder takes on the disk. A file with several names counts once (the packages in
    runtime/ have two), and what lies behind a link to another folder does not belong to it."""
    total, seen, todo = 0, set(), [paths.long_path(p, always=True)]
    while todo:
        try:
            with os.scandir(todo.pop()) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_junction() or e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    todo.append(e.path)
                    continue
                st = os.lstat(e.path)  # the folder's own list does not say how many names a file has
            except OSError:
                continue
            if st.st_nlink > 1:
                if (st.st_dev, st.st_ino) in seen:
                    continue
                seen.add((st.st_dev, st.st_ino))
            total += st.st_size
    return total


def disk_after(plan: Plan, mode: str, library_bytes: int | None = None) -> dict[str, Any]:
    """Free space and library size after the import. Hard-linked moves on one volume take
    no free space, but they still grow the library folder (its budget)."""
    grow = 0
    need = 0
    for a in plan.actions:
        if a.status not in WORK:
            continue
        grow += a.size
        m = a.cand.watch.mode or mode
        src = a.cand.main or (a.cand.sidecars[0] if a.cand.sidecars else None)
        if m == "move" and src is not None and _isfile(src) and _same_volume(src, paths.root()):
            continue
        need += a.size
    free = shutil.disk_usage(paths.long_path(paths.root())).free
    out: dict[str, Any] = {"need_gb": round(need / GB, 2), "free_gb": round(free / GB, 1),
                           "free_after_gb": round((free - need) / GB, 1), "need_bytes": need, "grow_bytes": grow}
    if library_bytes is not None:
        out["library_gb"] = round(library_bytes / GB, 1)
        out["library_after_gb"] = round((library_bytes + grow) / GB, 1)
        out["library_after_bytes"] = library_bytes + grow
    return out


def est_ingest_minutes(conn: sqlite3.Connection, new_items: int) -> float | None:
    """Processing time for the new items from measured throughput (None until measured).
    Stages on one device take turns; the CPU pool and the GPU worker run side by side."""
    if not new_items:
        return 0.0
    stages = jobs.load_stages()
    if not stages:
        return 0.0
    tp = jobs.throughput(conn)
    per_device: dict[str, float] = {}
    for name, st in stages.items():
        rate = tp.get(name, {}).get("per_min")
        if not rate:
            return None
        per_device[st.device] = per_device.get(st.device, 0.0) + new_items / rate
    return round(max(per_device.values()), 1)


def run(conn: sqlite3.Connection, plan: Plan, say: Callable[[str], None] | None = None, linked: bool = False) -> Result:
    """Carry out a plan, one original at a time; stops before the disk floor. ``linked``: the
    files are staged copies that go in as hard links, so they need no more room."""
    say = say or (lambda m: None)
    lg = log.get("vislib.importer")
    floor = config.settings().disk.min_free_gb * GB
    res = Result(duplicates=len(plan.by("duplicate")))
    todo = [a for s in WORK for a in plan.by(s)]
    for i, act in enumerate(todo, start=1):
        if jobs.stop_requested():  # the app is closing: stop between two files
            res.stopped = "stop"
            say("Stopped: the app asked to stop; the rest is imported next time.")
            break
        if shutil.disk_usage(paths.long_path(paths.root())).free - (0 if linked else act.size) < floor:
            res.stopped = "disk"
            say(f"Stopped: the next file would take free space below the floor (library.toml {config.settings().disk.floor_key}).")
            break
        try:
            _import_one(conn, act, res)
        except Exception as e:  # noqa: BLE001 - this file's attempt was undone; go on with the next
            lg.exception("import failed for %s/%s", act.cand.watch.kind, act.cand.rel)
            res.failed.append({"file": f"{act.cand.watch.kind}/{act.cand.rel}", "error": told(e)})
            act.error = OTHER_VERSION if isinstance(e, ImportConflict) else f"It could not be added: {trouble(e)}."
        if i % 200 == 0:
            say(f"  {i}/{len(todo)} files")
    return res


def origin(w: config.Watch, rel: str) -> str:
    """Provenance without an absolute path: the watch folder's kind and the file's path in it;
    for an add its id and the path in what the user dropped (``inbox.provenance``)."""
    rel = paths.nfc(rel)
    return inbox.provenance(w.batch)[0] + w.came_from.get(paths.rel_key(rel), rel) if w.batch else f"{w.kind}:{rel}"


def sidecar_rel(main_dest_rel: str, main_name: str, side_name: str) -> str:
    """Where a sidecar goes: beside its original, renamed with it when the original got a
    clash suffix (``abc (2).webp`` -> ``abc (2).json``)."""
    folder, _, new_main = main_dest_rel.rpartition("/")
    old_stem, new_stem = Path(main_name).stem, Path(new_main).stem
    name = new_stem + side_name[len(old_stem):] if side_name.startswith(old_stem) else side_name
    return paths.nfc(f"{folder}/{name}" if folder else name)


@dataclass
class _Side:
    rel: str
    sha: str
    origin: str
    row_id: int | None  # an existing row of the same owner at this place, updated in place


def _place_sidecar(conn: sqlite3.Connection, at: _Attempt, rel: str, s: Path, owner_id: int | None,
                   taken: set[str], used_rows: set[int], lost_only: bool = False) -> _Side | None:
    """Put one sidecar beside its original. When the owner already has a sidecar row at
    this place it is reused: an identical file stays, a different one goes to quarantine
    first. Returns None when the identical file is already recorded elsewhere. ``lost_only``:
    only a sidecar the owner had and that is gone comes back, nothing else changes."""
    w = at.w
    s_sha = sha256_file(s)
    s_from = _rel_in_watch(w, s)
    if owner_id is not None:
        row = conn.execute("SELECT id, sha256 FROM source_files WHERE root_key = 'sources' AND relpath_key = ? "
                           "AND (sidecar_of = ? OR id = ?)", (paths.rel_key(rel), owner_id, owner_id)).fetchone()
        if lost_only and (row is None or _exists(paths.from_rel("sources", rel))):
            return None
        if row is not None and row["id"] not in used_rows:
            used_rows.add(row["id"])
            taken.add(paths.rel_key(rel))
            dest = paths.from_rel("sources", rel)
            if _exists(dest) and row["sha256"] == s_sha:
                at.adopt(s, rel, s_sha)
                return _Side(rel, s_sha, s_from, row["id"])
            if _exists(dest):
                at.park(rel)
            at.place(s, rel, s_sha)
            return _Side(rel, s_sha, s_from, row["id"])
        dup = _live_by_sha(conn, s_sha)
        if dup is not None and owner_id in (dup["sidecar_of"], dup["id"]):
            at.adopt(s, dup["relpath"], s_sha)  # already recorded for this owner under another name
            return None
    new_rel, adopt = free_name(conn, rel, taken, s_sha)
    taken.add(paths.rel_key(new_rel))
    if adopt:
        at.adopt(s, new_rel, s_sha)
    else:
        at.place(s, new_rel, s_sha)
    return _Side(new_rel, s_sha, s_from, None)


def _place_shared(conn: sqlite3.Connection, at: _Attempt, s: Path, taken: set[str]) -> _Side | None:
    """A folder-level file (the ``_info.json`` of a title): imported once, always copied."""
    w = at.w
    rel = paths.nfc(f"{_kind_dir(w)}/{_rel_in_watch(w, s)}")
    s_sha = sha256_file(s)
    row = conn.execute("SELECT id, sha256, status, mtime_ns FROM source_files WHERE root_key = 'sources' AND relpath_key = ?",
                       (paths.rel_key(rel),)).fetchone()
    taken.add(paths.rel_key(rel))
    dest = paths.from_rel("sources", rel)
    if row is not None:
        if _exists(dest) and (row["sha256"] == s_sha or _older(_stat(s), row["mtime_ns"]) or _same_shared(w.kind, dest, s)):
            return None  # already there (or only, say, its save date changed: keep the recorded copy)
        if _exists(dest):
            at.park(rel)
        at.place(s, rel, s_sha, keep_original=True)
        return _Side(rel, s_sha, _rel_in_watch(w, s), row["id"])
    if _exists(dest):
        if _isfile(dest) and sha256_file(dest) == s_sha:
            at.adopt(s, rel, s_sha, keep_original=True)
            return _Side(rel, s_sha, _rel_in_watch(w, s), None)
        raise ImportConflict(f"sources/{rel} holds another, unrecorded file")
    at.place(s, rel, s_sha, keep_original=True)
    return _Side(rel, s_sha, _rel_in_watch(w, s), None)


def _library_shared(conn: sqlite3.Connection, w: config.Watch, s: Path) -> Path | None:
    """The library's own copy of a folder-level file, when it has a good one."""
    rel = paths.nfc(f"{_kind_dir(w)}/{_rel_in_watch(w, s)}")
    p = paths.from_rel("sources", rel)
    row = conn.execute("SELECT 1 FROM source_files WHERE root_key = 'sources' AND relpath_key = ? "
                       "AND status <> 'missing'", (paths.rel_key(rel),)).fetchone()
    good = getattr(importers.get(w.kind), "valid_shared", lambda p: True)
    return p if row is not None and _isfile(p) and _valid(good, p) else None


def _owner_name(row: sqlite3.Row) -> str:
    """The original file name of a recorded original (from its provenance, see ``origin``)."""
    src = str(row["imported_from"] or "")
    if ":" not in src:
        return Path(row["relpath"]).name
    return src.split(":", 2 if src.startswith("add:") else 1)[-1].rsplit("/", 1)[-1]


def _keeps_item(conn: sqlite3.Connection, act: Action) -> bool:
    """A lost original comes back through an add, one the user had added by hand turns up in a
    watched folder, or a download in a folder of another kind: its item is still there with its
    tags and texts, so only the file comes back."""
    if act.status != "restore":
        return False
    row = conn.execute("SELECT s.imported_from, s.kind, EXISTS (SELECT 1 FROM items i WHERE i.source_file_id = s.id) AS has "
                       "FROM source_files s WHERE s.id = ?", (act.row_id,)).fetchone()
    w = act.cand.watch
    return bool(row["has"]) and (w.batch is not None or str(row["imported_from"]).startswith("add:") or row["kind"] != w.kind)


def _by_hand(conn: sqlite3.Connection, row_id: int, kind: str) -> dict[str, Any] | None:
    """Where the user has this picture among their folders: put there by hand, or in a watched
    folder when it turns up as a film's or a game's too ({collection, paths}). Another folder that
    has the same picture adds its own tags to it and never takes these away."""
    row = conn.execute("SELECT meta_json FROM items WHERE source_file_id = ? AND parent_id IS NULL "
                       "ORDER BY id LIMIT 1", (row_id,)).fetchone()
    try:
        m = json.loads(row[0] or "{}") if row is not None else {}
    except ValueError:
        return None
    if m.get("collection") and (str(m.get("watch")).startswith("add:") or kind != "folders"):
        return {"collection": m.get("collection"), "paths": m.get("folder_paths")}
    return m.get("added")


def _finish_unlink(act: Action, res: Result) -> None:
    """A move stopped after its commit left the Downloads name hard-linked to the library
    file: remove that name (it is the same file, already verified and recorded)."""
    cand = act.cand
    assert cand.main is not None and act.dest_rel
    dest = paths.from_rel("sources", act.dest_rel)
    _assert_in_watch(cand.main, cand.watch)
    if not _same_file(cand.main, dest):
        return
    _writable(cand.main)
    os.remove(paths.long_path(cand.main))
    _set_readonly(dest)
    res.unlinked += 1


def _import_one(conn: sqlite3.Connection, act: Action, res: Result) -> None:
    if act.status == "unlink":
        _finish_unlink(act, res)
        return
    cand, w = act.cand, act.cand.watch
    imp = importers.get(w.kind)
    assert imp is not None
    mode = config.effective_mode(w)
    recorded_as = "copy" if w.batch else mode  # an add moves our staged copy; the user's own file stays
    if not cand.sidecars and act.row_id is not None and act.status in ("supersede", "restore", "upgrade", "update"):
        # the new file came alone: its metadata is the json already imported for the row it replaces
        cand.recorded = [paths.from_rel("sources", r[0]) for r in conn.execute(
            "SELECT relpath FROM source_files WHERE (sidecar_of = ? OR (id = ? AND media = 'sidecar')) "
            "AND status = 'ok' AND root_key = 'sources' ORDER BY id", (act.row_id, act.row_id))]
    shared_files = list(cand.shared)
    if w.batch:  # a title that is in the library keeps its own data file; new pictures are read with that one
        own = [_library_shared(conn, w, s) for s in cand.shared]
        shared_files = [s for s, o in zip(cand.shared, own) if o is None]
        cand.shared = [o or s for s, o in zip(cand.shared, own)]
    keep = _keeps_item(conn, act)
    if keep:
        old = conn.execute("SELECT error FROM source_files WHERE id = ?", (act.row_id,)).fetchone()[0]
        meta, drafts = RawMeta(error=str(old or "").partition("metadata: ")[2] or None), []
    else:
        meta = imp.read_metadata(cand)  # reads the watch-folder files (read-only)
        drafts = imp.to_items(cand, meta)
    hand = _by_hand(conn, act.row_id, w.kind) if act.row_id is not None and not w.batch else None
    if hand and len(drafts) == 1:
        drafts[0].tags += [t for t in path_tags(hand["collection"], hand["paths"]) if t not in drafts[0].tags]
        drafts[0].meta = {**(drafts[0].meta or {}), "added": hand}
        name = conn.execute("SELECT title FROM items WHERE source_file_id = ? AND parent_id IS NULL ORDER BY id LIMIT 1", (act.row_id,)).fetchone()
        if w.kind == "folders" and name and name[0]:  # only a file name either way: the one the user gave it stays
            drafts[0].title = name[0]
            drafts[0].texts = [(k, name[0] if k == "title" else t) for k, t in drafts[0].texts]
    at = _Attempt(w, mode)
    taken: set[str] = set()
    used_rows: set[int] = set()
    committed = False
    try:
        error = None
        main_rel = None
        main_adopted = False
        if act.status in ("new", "supersede", "restore", "upgrade") and cand.main is not None:
            assert act.sha256 and act.dest_rel
            main_rel, adopt = act.dest_rel, False
            if act.status in ("new", "upgrade"):
                main_rel, adopt = free_name(conn, main_rel, set(), act.sha256)
            elif _exists(paths.from_rel("sources", main_rel)):
                if act.status == "supersede" or act.bad:
                    at.park(main_rel)  # the broken original goes to quarantine (put back on failure)
                else:
                    raise ImportConflict(f"sources/{main_rel} is taken again")
            taken.add(paths.rel_key(main_rel))
            if adopt:
                at.adopt(cand.main, main_rel, act.sha256)
                main_adopted = True
            else:
                at.place(cand.main, main_rel, act.sha256)
            error = imp.check(paths.from_rel("sources", main_rel))
            if error:  # the exact text is for the log and the database; what the user reads is trouble.plain
                log.get("vislib.importer").warning("%s is damaged: %s", main_rel, error)
        owner_id = act.row_id if act.status in ("supersede", "restore", "update", "upgrade") else None
        if act.status == "update":
            owner = conn.execute("SELECT id, relpath, imported_from FROM source_files WHERE id = ?",
                                 (act.row_id,)).fetchone()
            base_rel, base_name = owner["relpath"], _owner_name(owner)
        elif main_rel is not None:
            assert cand.main is not None
            base_rel, base_name = main_rel, cand.main.name
        elif act.status == "restore":  # a lost metadata-only json goes back to its place
            assert act.dest_rel
            base_rel, base_name = act.dest_rel, cand.sidecars[0].name
        else:  # metadata-only: the first sidecar is the primary row
            base_rel = paths.nfc(f"{_kind_dir(w)}/{_rel_in_watch(w, cand.sidecars[0])}")
            base_name = cand.sidecars[0].name
        sides = []
        for s in cand.sidecars:
            sd = _place_sidecar(conn, at, sidecar_rel(base_rel, base_name, s.name), s, owner_id, taken, used_rows,
                                lost_only=keep and cand.main is not None)
            if sd is not None:
                sides.append(sd)
        shared = [x for x in (_place_shared(conn, at, s, taken) for s in shared_files) if x is not None]
        at.verify_links()
        with db.transaction(conn):
            if act.status in ("new", "upgrade"):
                assert main_rel and act.sha256 and cand.main is not None
                sf_id = _insert_source(conn, main_rel, w.kind, act.sha256, cand.source_key, origin(w, cand.rel), recorded_as,
                                       None, error)
            elif act.status in ("supersede", "restore"):
                assert act.row_id is not None
                sf_id = act.row_id
                if main_rel is not None:
                    assert act.sha256
                    _update_source(conn, sf_id, main_rel, act.sha256, origin(w, cand.rel), recorded_as, error)
                item_ids = [r[0] for r in conn.execute("SELECT id FROM items WHERE source_file_id = ?", (sf_id,))]
                conn.executemany("UPDATE items SET source_missing = 0 WHERE id = ?", [(i,) for i in item_ids])
                if keep and main_rel is not None:
                    conn.execute("UPDATE items SET broken_original = ? WHERE source_file_id = ?", (int(bool(error)), sf_id))
                if act.status == "supersede" or act.bad:  # new content, or one that could not be read: every stage runs again
                    jobs.reset_items(conn, item_ids)
            elif act.status == "update":
                assert act.row_id is not None
                sf_id = act.row_id
            else:  # metadata_only
                sf_id = None
            for sd in sides:
                if sd.row_id is not None:
                    _update_source(conn, sd.row_id, sd.rel, sd.sha, origin(w, sd.origin), recorded_as, None)
                    if sf_id is not None and sd.row_id != sf_id and act.status != "update":
                        conn.execute("UPDATE source_files SET sidecar_of = ? WHERE id = ?", (sf_id, sd.row_id))
                elif sf_id is None:
                    sf_id = _insert_source(conn, sd.rel, w.kind, sd.sha, cand.source_key, origin(w, sd.origin), recorded_as,
                                           None, None, media="sidecar")
                else:
                    _insert_source(conn, sd.rel, w.kind, sd.sha, None, origin(w, sd.origin), recorded_as, sf_id, None)
            for sh in shared:
                if sh.row_id is not None:
                    _update_source(conn, sh.row_id, sh.rel, sh.sha, origin(w, sh.origin), "copy", None)
                else:
                    _insert_source(conn, sh.rel, w.kind, sh.sha, None, origin(w, sh.origin), "copy", None, None,
                                   media="sidecar")
            if act.status == "upgrade":  # the metadata-only json becomes the new image's sidecar
                assert act.row_id is not None
                conn.execute("UPDATE source_files SET sidecar_of = ? WHERE id = ? OR sidecar_of = ?",
                             (sf_id, act.row_id, act.row_id))
                conn.execute("UPDATE items SET source_file_id = ?, metadata_only = 0 WHERE source_file_id = ?",
                             (sf_id, act.row_id))
            assert sf_id is not None
            row = conn.execute("SELECT media, status, source_key FROM source_files WHERE id = ?", (sf_id,)).fetchone()
            if act.status == "update" and cand.source_key and not row["source_key"] and not conn.execute(
                    "SELECT 1 FROM source_files WHERE kind = ? AND source_key = ? AND sidecar_of IS NULL "
                    "AND status <> 'missing'", (w.kind, cand.source_key)).fetchone():
                conn.execute("UPDATE source_files SET source_key = ? WHERE id = ?", (cand.source_key, sf_id))
            if act.status in ("update", "upgrade", "restore", "supersede") and len(drafts) == 1:
                # the item of this original keeps its id (and manual data) if its key follows the new metadata
                mine = conn.execute("SELECT id, item_key FROM items WHERE source_file_id = ?", (sf_id,)).fetchall()
                if len(mine) == 1 and mine[0]["item_key"] != drafts[0].item_key and not conn.execute(
                        "SELECT 1 FROM items WHERE item_key = ?", (drafts[0].item_key,)).fetchone():
                    conn.execute("UPDATE items SET item_key = ?, source_kind = ? WHERE id = ?", (drafts[0].item_key, w.kind, mine[0]["id"]))
            conn.execute("UPDATE source_files SET error = NULL WHERE id = ? AND error LIKE 'metadata:%'", (sf_id,))
            if meta.error:
                conn.execute("UPDATE source_files SET error = coalesce(error, ?) WHERE id = ?",
                             (f"metadata: {meta.error}", sf_id))
            metadata_only = act.status == "metadata_only" or row["media"] == "sidecar"
            for d in drafts:
                d.metadata_only = metadata_only
            broken = bool(error) if main_rel is not None else row["status"] == "broken"
            takes_over = tuple(x for x in (act.row_id, sf_id) if x is not None)
            ids = write_items(conn, drafts, sf_id, w.kind, broken=broken, takes_over=takes_over)
        committed = True
    except BaseException:
        if not committed:
            at.rollback()
        raise
    res.warnings += at.finish()
    if at.damaged:
        with db.transaction(conn):
            for p in at.damaged:
                _, rel = paths.to_rel(p)
                conn.execute("UPDATE source_files SET status = 'broken', error = 'changed while it was imported', "
                             "sha256 = NULL WHERE root_key = 'sources' AND relpath_key = ?", (paths.rel_key(rel),))
                conn.execute("UPDATE items SET broken_original = 1 WHERE source_file_id IN (SELECT id FROM source_files "
                             "WHERE root_key = 'sources' AND relpath_key = ?)", (paths.rel_key(rel),))
    res.items += len(ids)
    res.bytes += act.size
    counter = {"supersede": "superseded", "restore": "restored", "upgrade": "upgraded", "update": "updated",
               "metadata_only": "metadata_only"}.get(act.status)
    if counter:
        setattr(res, counter, getattr(res, counter) + 1)
    elif main_adopted:
        res.adopted += 1
    else:
        res.imported += 1
    if error:
        res.broken += 1


def record_run(conn: sqlite3.Connection, started: str, mode: str, dry: bool, counts: dict[str, Any],
               error: str | None = None) -> None:
    with db.transaction(conn):
        conn.execute("INSERT INTO import_runs (started_at, finished_at, mode, dry_run, counts_json, error) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (started, db.now(), mode, int(dry), json.dumps(counts), error))


def last_update(conn: sqlite3.Connection) -> str:
    """When an Update last went through all it had to do ("" when none ever did). Whatever it left
    in the watched folders it has looked at."""
    row = conn.execute("SELECT max(finished_at) FROM import_runs WHERE dry_run = 0 AND error IS NULL "
                       "AND json_extract(counts_json, '$.add') IS NULL").fetchone()
    return str(row[0] or "")


def _not_taken(conn: sqlite3.Connection, plan: Plan, last: str) -> list[dict[str, str]]:
    """The files this Update leaves where they are for a reason the user can do something about,
    in words for them. One that was looked at by the Update before (``last``) was named then."""
    out = []
    for a in plan.actions:
        if a.cand.main is None or not (a.status in ("conflict", "error") or a.damaged):
            continue
        row = conn.execute("SELECT checked_at FROM hash_cache WHERE watch_key = ? AND relpath_key = ?",
                           (a.cand.watch.key, paths.rel_key(a.cand.rel))).fetchone()
        if a.status == "error" or row is None or row[0] > last:
            out.append({"name": a.cand.rel, "reason": a.error or (plain(a.damaged, media_of(a.cand.main)) if a.damaged else OTHER_VERSION)})
    return out + [{"name": Path(u["path"]).name, "reason": u["error"] if u["error"] == ODD_NAME else f"It could not be read: {u['error']}."}
                  for u in plan.unreadable]


def import_lock() -> jobs._Lock:
    return jobs._Lock(paths.data_dir() / "import.lock", "an import is already running")


@jobs.keep_awake()  # thousands of files take their time
def import_all(kinds: list[str] | None = None, dry: bool = False, say: Callable[[str], None] | None = None,
               batches: list[str] | None = None, wait: bool = False) -> dict[str, Any]:
    """`vl import`: finish the adds that were started (``vislib.inbox``), then reconcile, plan,
    check disk and budget, import, queue processing. ``batches``: only these adds; no watch
    folder is looked at. ``wait``, and always with ``batches``: an import that is running, or
    changes that are brought back from a copy, are waited for."""
    say = say or (lambda m: None)
    if kinds:
        unknown = sorted(set(kinds) - set(config.SOURCE_KINDS))
        if unknown:
            raise ImportRefused(f"unknown source kind(s): {', '.join(unknown)}; known: {', '.join(config.SOURCE_KINDS)}")
    adds = list(batches) if batches is not None else [] if dry or kinds else inbox.sealed()
    watches: list[config.Watch] = []
    base_mode, refused = "copy", ""
    why = None
    if batches is None:
        handcopy.look()  # a folder copied by hand must not take the new files of the other library
        why = handcopy.waiting()
        watches = [] if why else [w for w in config.watch_folders() if not kinds or w.kind in kinds]
        if why:
            refused = why
        elif not watches:
            refused = "The library watches no folder for this. Drop your files on its window, or add a folder there (Add, Watched folders)."
        else:
            base_mode = config.import_mode()
        if refused and not adds:
            raise ImportRefused(refused)
    lock = import_lock()
    while True:
        try:
            lock.acquire()
            break
        except jobs.Busy:
            if batches is None and not wait:
                raise
            if jobs.stop_requested():
                return {"ok": False, "dry_run": False, "mode": base_mode, "adds": [], "stopped": "stop"}
            time.sleep(0.5)
    started = db.now()
    try:
        conn = db.open_db()
        # the staged copy or the download goes right after the commit: a power cut must not take the commit back
        conn.execute("PRAGMA synchronous = FULL")
        try:
            done = _import_adds(conn, adds, say)
            stopped = "stop" if any(d.get("stopped") for d in done) else ""
            if batches is not None or refused or stopped:
                bad = next((d["error"] for d in done if d.get("error")), None) or why
                return {"ok": not bad and not stopped, "dry_run": False, "mode": base_mode, "adds": done, "stopped": stopped,
                        "queued": jobs.plan(conn) if jobs.load_stages() else {}} | ({"error": bad} if bad else {})
            try:
                return {**_import_all(conn, watches, base_mode, dry, say, started), "adds": done}
            except Exception as e:
                record_run(conn, started, base_mode, dry, {}, told(e))
                raise
        finally:
            conn.close()
    finally:
        lock.release()


# ------------------------------------------------------------------ files added by hand (vislib.inbox)

def _import_adds(conn: sqlite3.Connection, ids: list[str], say: Callable[[str], None]) -> list[dict[str, Any]]:
    """Import these adds one after the other. One that breaks off is stopped with a sentence the
    user reads (and may try again); the next ones still go on."""
    inbox.sweep()
    out: list[dict[str, Any]] = []
    for bid in ids:
        if jobs.stop_requested():
            out.append({"id": bid, "ok": False, "stopped": "stop"})
            break
        started = db.now()
        try:
            r = _import_add(conn, bid, say)
        except Exception as e:  # noqa: BLE001 - what is in the library is whole (one transaction per file)
            if not isinstance(e, inbox.AddError):
                log.get("vislib.importer").exception("the add %s broke off", bid)
            why = str(e) if isinstance(e, inbox.AddError) else f"Adding these files broke off ({type(e).__name__})."
            b = inbox.read(bid) if inbox.ID.fullmatch(bid) else None
            if b is not None and b["state"] in ("queued", "importing"):
                inbox.stop(b, why)
            r = {"ok": False, "error": why}
        out.append({"id": bid, **r})
        res = r.get("result") or {}
        record_run(conn, started, "copy", False, {"add": bid, "imported": sum((res.get("added") or {}).values()),
                                                  "duplicates": res.get("already", 0), "failed": res.get("failed_total", 0)},
                   r.get("error") or r.get("stopped"))
    theirs = "FROM hash_cache WHERE watch_key >= 'add:' AND watch_key < 'add;'"
    if conn.execute(f"SELECT 1 {theirs} LIMIT 1").fetchone():  # also of one that was cut off after its report
        with db.transaction(conn):  # not needed again; an add that was stopped is hashed anew
            conn.execute(f"DELETE {theirs}")
    return out


def _import_add(conn: sqlite3.Connection, bid: str, say: Callable[[str], None]) -> dict[str, Any]:
    b = inbox.take(bid)
    if b is None:  # it is through already; only its folder may be left
        inbox.clear(bid)
        return {"ok": True, "result": (inbox.read(bid) or {}).get("result")}
    say(f"Adding {b['received']} file(s) ...")
    plan = make_plan(conn, inbox.watches(b), say=say, wait=False, closely=b["bytes"] < CLOSELY)
    sizes = [a.size for a in plan.actions if a.status in WORK]
    linked, have = inbox.links_work(), _library_bytes(b) if sizes else 0
    why = inbox.no_room(0 if linked else max(sizes), have, sum(sizes)) if sizes else None
    if why is None:
        res = run(conn, plan, say=say, linked=linked)
        if res.stopped == "stop":
            inbox.requeue(b)
            return {"ok": False, "stopped": "stop"}
        if res.stopped:
            why = inbox.no_room(0 if linked else max(sizes)) or "There is not enough room on this disk."
    if why is not None:
        result = _add_result(conn, b, plan, whole=False) | disklimit.refusal(have + sum(sizes), 0)  # they are on this disk already
        inbox.stop(b, why, result)
        return {"ok": False, "result": result, "error": why}
    result = _add_result(conn, b, plan)
    inbox.finish(b, result)
    inbox.clear(bid)
    return {"ok": True, "result": result}


def _library_bytes(b: dict[str, Any]) -> int:
    """The library's size without what is still in the inbox: the number known when the add was
    made, measured again when there is none or when it comes near the limit."""
    known = b.get("library_bytes")
    if known is not None and known + b["bytes"] < 0.9 * config.settings().disk.budget_gb * GB:
        return int(known)
    return _folder_bytes(paths.root()) - _folder_bytes(inbox.inbox_dir())


def _add_result(conn: sqlite3.Connection, b: dict[str, Any], plan: Plan, whole: bool = True) -> dict[str, Any]:
    """What became of every picture, video and book of an add. What came in is read from the
    database (its provenance), so an add that was cut off and went on later is told whole.
    ``whole`` False: it stopped on the way, the files it has not come to are not mentioned."""
    from .pages import NOTE_AZW3  # noqa: PLC0415

    first, last = inbox.provenance(b["id"])
    came = {r["imported_from"][len(first):]: r for r in conn.execute(
        "SELECT imported_from, status, error, media FROM source_files WHERE imported_from >= ? AND imported_from < ? "
        "AND media IN ('image', 'video', 'book')", (first, last))}
    planned = {a.cand.watch.came_from.get(paths.rel_key(rel), rel): a
               for a in plan.actions for rel in (a.cand.rel, *a.cand.copies)}
    out = inbox.no_result()
    failed: list[dict[str, Any]] = []
    here: list[str] = []
    for r in inbox.rows(b["id"]):
        if r["what"] not in inbox.MEDIA:
            continue
        row, act = came.get(r["path"]), planned.get(r["path"])
        why = None
        if row is not None:
            wrong = row["error"] if row["status"] == "broken" else NOTE_AZW3 if r["path"].lower().endswith(".azw3") else None
            if wrong is None:
                out["added"][inbox.MEDIA[r["what"]]] += 1
            else:  # it is in the library, but there is something the user has to know
                failed.append({"name": r["name"], "reason": plain(wrong, row["media"]), "kept": True})
        elif not r.get("got"):
            why = r.get("why") or inbox.AWAY
        elif act is None:
            why = "It could not be found any more when it was added."
        elif act.damaged:
            log.get("vislib.importer").warning("%s was not added, a damaged copy: %s", r["name"], act.damaged)
            why = act.error or plain(act.damaged, media_of(Path(r["path"])))
        elif act.sha256 and _live_by_sha(conn, act.sha256) is not None:
            here.append(r["name"])
        elif act.status == "conflict":
            why = OTHER_VERSION
        elif act.error or whole:
            why = act.error or "It could not be added."
        if why:
            failed.append({"name": r["name"], "reason": why})
    out.update(already=len(here), already_names=here[:inbox.MAX_NAMES], failed=failed[:inbox.MAX_FAILED],
               failed_total=len(failed), kept_total=sum("kept" in f for f in failed))
    return out


def _import_all(conn: sqlite3.Connection, watches: list[config.Watch], base_mode: str, dry: bool,
                say: Callable[[str], None], started: str) -> dict[str, Any]:
    rec, last = reconcile(conn, dry=dry), last_update(conn)
    say("Looking at the watch folders ...")
    plan = make_plan(conn, watches, say=say)
    s = config.settings()
    disk = disk_after(plan, base_mode, _folder_bytes(paths.root()))
    processed = sum(len(plan.by(x)) for x in PROCESSED)
    left = _not_taken(conn, plan, last)
    report: dict[str, Any] = {
        "ok": True, "dry_run": dry, "mode": base_mode, "per_source": summarize(plan), "disk": disk,
        "budget_gb": s.disk.budget_gb, "partials": plan.partials, "not_built_yet": plan.skipped_kinds,
        "missing_watch_folders": plan.missing_watch_folders, "unreadable": plan.unreadable, "reconciled": rec,
        "conflicts": [{"file": f"{a.cand.watch.kind}/{a.cand.rel}", "note": a.note} for a in plan.by("conflict")],
        "errors": [{"file": f"{a.cand.watch.kind}/{a.cand.rel}", "note": a.note} for a in plan.by("error")],
        "not_taken": left[:20], "not_taken_total": len(left), "est_ingest_minutes": est_ingest_minutes(conn, processed),
    }
    before = disk["library_after_bytes"] - disk["grow_bytes"]
    full = inbox.no_room(disk["need_bytes"], before, disk["grow_bytes"])
    if full:
        here = disk["grow_bytes"] - disk["need_bytes"]  # what is moved lies on this disk already
        report |= {"ok": False, "error": full, **disklimit.refusal(before + here, disk["need_bytes"])}
        if not dry:
            record_run(conn, started, base_mode, False, {"refused": "disk"}, report["error"])
            return report
    if dry:
        record_run(conn, started, base_mode, True, {"per_source": report["per_source"]})
        return report
    res = run(conn, plan, say=say)
    queued = jobs.plan(conn) if jobs.load_stages() else {}
    report.update({
        "ok": not res.failed and not res.stopped, "imported": res.imported, "adopted": res.adopted,
        "superseded": res.superseded, "restored": res.restored, "upgraded": res.upgraded, "updated": res.updated, "unlinked": res.unlinked,
        "metadata_only": res.metadata_only, "duplicates": res.duplicates, "broken": res.broken,
        "failed": res.failed, "warnings": res.warnings, "items": res.items, "gb": round(res.bytes / GB, 2),
        "stopped": res.stopped, "queued": queued})
    counts = {k: report[k] for k in ("imported", "adopted", "superseded", "restored", "upgraded", "updated", "unlinked",
                                     "metadata_only", "duplicates", "broken", "items", "gb", "stopped")}
    record_run(conn, started, base_mode, False, counts | {"failed": len(res.failed)},
               None if report["ok"] else (res.stopped or f"{len(res.failed)} file(s) failed"))
    return report


def summarize(plan: Plan) -> dict[str, Any]:
    kinds: dict[str, dict[str, Any]] = {}
    for a in plan.actions:
        k = kinds.setdefault(a.cand.watch.kind, {})
        s = k.setdefault(a.status, {"count": 0, "bytes": 0})
        s["count"] += 1
        s["bytes"] += a.size
    return kinds


def group_by_source(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order the Stats rows in one block per Source (largest first), its types largest first."""
    per_src: dict[tuple[str, str], int] = {}
    for r in rows:
        k = (str(r["source_kind"]), str(r["source"] or ""))
        per_src[k] = per_src.get(k, 0) + r["shown"] + r["hidden"]
    rows.sort(key=lambda r: (str(r["source_kind"]), -per_src[(str(r["source_kind"]), str(r["source"] or ""))],
                             str(r["source"] or ""), -r["shown"], str(r["type"] or "")))
    return rows


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """`vl stats`: counts per source, kind and work; disk per folder."""
    per_source = {r["kind"]: {"files": r["n"], "gb": round((r["b"] or 0) / GB, 2)} for r in conn.execute(
        "SELECT kind, count(*) AS n, sum(size) AS b FROM source_files WHERE sidecar_of IS NULL AND media <> 'sidecar' "
        "GROUP BY kind")}
    items = {f"{r['source_kind']}/{r['kind']}": r["n"] for r in conn.execute(
        "SELECT source_kind, kind, count(*) AS n FROM items GROUP BY source_kind, kind")}
    # what the grid shows: by the Source and Type tags the sidebar filters by, the
    # pictures shown (hidden = 0) and the ones hidden (split, spread or text pages...); book files
    # themselves are never pictures
    tag = "(SELECT t.value FROM tag_index x JOIN tags t ON t.id = x.tag_id WHERE x.item_id = i.id AND t.facet = '{}' LIMIT 1)"
    shown = [{"source": r["src"], "type": r["typ"], "source_kind": r["source_kind"], "kind": r["kind"],
              "shown": int(r["shown"] or 0), "hidden": int(r["hidden"] or 0)} for r in conn.execute(
        f"SELECT i.source_kind, min(i.kind) AS kind, {tag.format('Source')} AS src, {tag.format('Type')} AS typ, "
        "sum(i.hidden = 0) AS shown, sum(i.hidden <> 0 AND i.hidden_reason IS NOT 'gone') AS hidden FROM items i "
        "WHERE i.kind <> 'book' GROUP BY 1, 3, 4")]
    group_by_source(shown)
    hidden_reasons = {str(r[0]): int(r[1]) for r in conn.execute(
        "SELECT hidden_reason, count(*) FROM items WHERE hidden <> 0 AND hidden_reason IS NOT 'gone' GROUP BY 1")}
    works = {r["kind"]: r["n"] for r in conn.execute("SELECT kind, count(*) AS n FROM works GROUP BY kind")}
    # book pages share their book's original: count the book once, not every page
    flags = tuple(conn.execute(
        "SELECT sum(metadata_only), sum(broken_original), sum(source_missing) FROM items WHERE kind NOT IN ('book_page', 'spread', 'page_region')"
    ).fetchone()) + tuple(conn.execute("SELECT sum(hidden) FROM items").fetchone())
    notes = [{"id": r["id"], "work_id": r["work_id"], "title": r["title"], "note": plain(r["note"])} for r in conn.execute(
        "SELECT id, work_id, title, json_extract(meta_json, '$.pages_note') AS note FROM items WHERE kind = 'book' "
        "AND json_extract(meta_json, '$.pages_note') IS NOT NULL ORDER BY title COLLATE NOCASE")]
    disk = {}
    for name in ("sources", "data/thumbs", "data/cache", "data/userdata", "data/quarantine", "models", "runtime"):
        p = paths.root() / name
        disk[name] = round(_folder_bytes(p) / GB, 2) if os.path.isdir(paths.long_path(p)) else 0.0
    dbp = db.db_path()
    disk["data/library.db"] = round(sum(os.path.getsize(paths.long_path(dbp.with_name(dbp.name + s)))
                                        for s in ("", "-wal") if _isfile(dbp.with_name(dbp.name + s))) / GB, 3)
    disk["total"] = round(_folder_bytes(paths.root()) / GB, 1)
    return {"sources": per_source, "items": items, "shown": shown, "hidden_reasons": hidden_reasons, "works": works,
            "flags": {"metadata_only": flags[0] or 0, "broken_original": flags[1] or 0,
                      "source_missing": flags[2] or 0, "hidden": flags[3] or 0},
            "book_notes": notes, "disk_gb": disk}
