"""`vl cleanup-downloads`: watch-folder files that are safely in the library.

In copy mode every imported original stays in Downloads as well. This lists the watch-folder
files whose identical copy (same SHA-256) is in ``sources/`` and, only with ``--apply --yes``
(the user said yes), sends them to the Recycle Bin. Never automatic; never a file without
a verified copy; never permanent deletion.

* The user's own folders (``Watch.own``: kinds ``folders`` and ``auto``, and every folder that was
  added in the app) are skipped: the folder layout there is the user's own work (its folders are
  the tags), not a download pile.
* A file goes only together with its companions: when any file with the same name stem in
  the same folder stays (e.g. the metadata ``.json`` of a duplicate image, which was never
  imported), the whole group stays, so no lone sidecar is left to be imported as an item
  without its image. A folder-level file an importer shares among a folder's files (the
  ``_info.json`` of a title) stays while anything else in its folder, or in one below it, stays.
* Before a group goes, every file of it and its library copy are hashed again; the group
  goes only if all still match. The Recycle Bin must be able to take each file
  (``vislib.recycle``): a file Windows would delete for good stays.
* Folders that end up empty because of the cleanup go to the Recycle Bin too (never the
  watch folder itself, never a folder that had anything else in it).
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import config, db, handcopy, importers, log, paths, recycle
from .importer import cached_hash, sha256_file
from .importers.base import is_partial, is_placeholder, walk_files
from .trouble import said, trouble


class CleanupError(RuntimeError):
    pass


@dataclass
class Entry:
    watch: str          # watch folder key (config.Watch.key): kind + short hash of its path
    kind: str           # watch kind
    rel: str            # path inside the watch folder
    size: int
    library: str        # its copy, relative to the library root


def _group(rel: str) -> str:
    """Files that belong together: same folder, same name without extension (case-insensitive)."""
    p = Path(rel)
    return f"{p.parent.as_posix()}/{p.stem}".casefold()


def _folder(rel: str) -> str:
    return Path(rel).parent.as_posix().casefold()


def _folders(rel: str) -> set[str]:
    """The folder of a file and every folder around it."""
    return {p.as_posix().casefold() for p in Path(rel).parents}


def _shared_names(kind: str) -> set[str]:
    """Folder-level files of this importer (``_info.json`` for films and games), case-folded."""
    return {n.casefold() for n in getattr(importers.get(kind), "shared_names", ())}


def _trash(p: str) -> None:  # tests replace this: nothing may reach the real Recycle Bin
    recycle.send(p)


def _library_copy(conn: sqlite3.Connection, sha: str, size: int) -> sqlite3.Row | None:
    return conn.execute("SELECT root_key, relpath, size FROM source_files WHERE sha256 = ? AND status = 'ok' "
                        "AND size = ? ORDER BY id LIMIT 1", (sha, size)).fetchone()


def _watches(kinds: list[str] | None = None) -> list[config.Watch]:
    return [w for w in config.watch_folders() if not w.own and (not kinds or w.kind in kinds)]


def check_kinds(kinds: list[str] | None) -> None:
    unknown = sorted(set(kinds or ()) - set(config.SOURCE_KINDS))
    if unknown:
        raise CleanupError(f"unknown source kind(s): {', '.join(unknown)}; known: {', '.join(config.SOURCE_KINDS)}")


def scan(conn: sqlite3.Connection, say: Callable[[str], None] | None = None,
         kinds: list[str] | None = None) -> dict[str, Any]:
    """What could go to the Recycle Bin, per watch folder (read-only, apart from the hash cache).
    ``kinds`` limits it to these source kinds (e.g. to stay within the Recycle Bin's size)."""
    say = say or (lambda m: None)
    check_kinds(kinds)
    handcopy.look()
    why = handcopy.waiting()  # these files may still be new for the other library
    if why:
        raise CleanupError(why)
    entries: list[Entry] = []
    per: list[dict[str, Any]] = []
    errors: list[str] = []
    for entry in config.watch_entries():
        w = entry[-1]  # an "auto" folder is one folder, whatever it holds
        if kinds and w.kind not in kinds:
            continue
        if w.own:
            per.append({"watch": w.kind, "folder": str(w.path), "skipped": "your own folder collection, never cleaned"})
            continue
        if not w.path.is_dir():
            per.append({"watch": w.kind, "folder": str(w.path), "skipped": "folder not found"})
            continue
        say(f"Checking {w.path} ...")
        shared = _shared_names(w.kind)
        walk_err: list[tuple[str, str]] = []
        mine: list[Entry] = []
        staying: set[str] = set()         # groups ("folder/stem") with a file that stays
        staying_dirs: set[str] = set()    # folders with a file that stays, in them or below them
        seen = 0
        for p in walk_files(w.path, walk_err):
            seen += 1
            rel = p.relative_to(w.path).as_posix()
            try:
                st = os.stat(paths.long_path(p))
                if is_partial(p) or is_placeholder(p, st.st_size):
                    raise LookupError
                sha = cached_hash(conn, w, rel, st)
                row = _library_copy(conn, sha, st.st_size)
                lib = paths.from_rel(row["root_key"], row["relpath"]) if row is not None else None
                if lib is None or not lib.is_file():
                    raise LookupError
            except LookupError:
                staying.add(_group(rel))
                staying_dirs |= _folders(rel)
                continue
            except (OSError, paths.PathError) as e:
                errors.append(f"{w.kind}: {rel}: {said(e)}")
                staying.add(_group(rel))
                staying_dirs |= _folders(rel)
                continue
            mine.append(Entry(w.key, w.kind, rel, st.st_size, lib.relative_to(paths.root()).as_posix()))
        n = b = 0
        for e in mine:
            if _group(e.rel) in staying:
                continue
            if Path(e.rel).name.casefold() in shared and _folder(e.rel) in staying_dirs:
                continue  # the folder's other files still need it
            entries.append(e)
            n += 1
            b += e.size
        errors.extend(f"{w.kind}: {r}: {why}" for r, why in walk_err)
        per.append({"watch": w.kind, "folder": str(w.path), "files": n, "bytes": b, "kept": seen - n})
    bins = {w.key: recycle.limits(w.path).max_bytes for w in _watches(kinds) if w.path.is_dir()}
    known = [b for b in bins.values() if b]
    return {
        "files": len(entries),
        "bytes": sum(e.size for e in entries),
        # the bin's size on the download folders' drive: past it, Windows empties its oldest items for good
        "recycle_bin_bytes": min(known) if known else None,
        "folders": per,
        "errors": errors,
        "entries": [asdict(e) for e in entries],
    }


def _recheck(conn: sqlite3.Connection, w: config.Watch, e: dict[str, Any], root: Path,
             lim: recycle.Limits) -> str | None:
    """Why this watch file must stay after all (None: it may go). Hashes both copies again."""
    src = w.path / e["rel"]
    lib = root / e["library"]
    try:
        real = Path(paths.real(src))
        if not paths.is_within(real, Path(paths.real(w.path))) or any(
                paths.is_within(real, d) for d in (paths.sources_dir(), paths.data_dir())):
            return "outside its watch folder"
        why = recycle.check(src, e["size"], lim)
        if why:
            return why
        a = sha256_file(src)
        row = _library_copy(conn, a, e["size"])
        if row is None or not paths.same_path(paths.from_rel(row["root_key"], row["relpath"]), lib) \
                or sha256_file(lib) != a:
            return "the library copy is not identical any more"
    except (OSError, paths.PathError) as err:
        return said(err)
    return None


def apply(conn: sqlite3.Connection, say: Callable[[str], None] | None = None,
          kinds: list[str] | None = None) -> dict[str, Any]:
    """Send the listed files to the Recycle Bin, a group at a time after a fresh check of all of it."""
    say = say or (lambda m: None)
    found = scan(conn, say, kinds)
    watches = {w.key: w for w in _watches(kinds)}
    root = paths.root()
    trashed = bytes_ = 0
    kept: list[str] = []
    emptied: dict[str, set[Path]] = {}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in found["entries"]:
        groups.setdefault((e["watch"], _group(e["rel"])), []).append(e)
    lims: dict[str, recycle.Limits] = {}
    checked = 0
    held: set[tuple[str, str]] = set()  # (watch, folder) where something stayed, in it or below it
    shared = {k: _shared_names(w.kind) for k, w in watches.items()}

    def is_shared(key: str, members: list[dict[str, Any]]) -> bool:
        return all(Path(e["rel"]).name.casefold() in shared.get(key, set()) for e in members)

    # folder-level files (_info.json) last: they go only if all of their folder went
    order = sorted(groups.items(), key=lambda kv: is_shared(kv[0][0], kv[1]))
    for (key, _g), members in order:
        w = watches.get(key)
        if w is None:
            continue
        if is_shared(key, members) and any((key, _folder(e["rel"])) in held for e in members):
            kept.extend(f"{e['rel']}: other files of its folder stay" for e in members)
            continue
        lim = lims.get(key) or lims.setdefault(key, recycle.limits(w.path))
        why = None
        for e in members:  # every file of the group is checked before any of them goes
            why = _recheck(conn, w, e, root, lim)
            checked += 1
            if why:
                break
        if why:
            kept.extend(f"{e['rel']}: {why}" for e in members)
            held.update((key, f) for e in members for f in _folders(e["rel"]))
            continue
        # sidecars (.json) first, the picture last, stopping at the first failure: what stays
        # behind is then a picture (a known duplicate to the importer), never a lone sidecar
        for n, e in enumerate(sorted(members, key=lambda x: not x["rel"].lower().endswith(".json"))):
            src = w.path / e["rel"]
            try:
                _trash(str(src))
            except OSError as err:
                rest = sorted(members, key=lambda x: not x["rel"].lower().endswith(".json"))[n:]
                kept.extend(f"{x['rel']}: {trouble(err)}" for x in rest)
                held.update((key, f) for x in rest for f in _folders(x["rel"]))
                break
            trashed += 1
            bytes_ += e["size"]
            emptied.setdefault(key, set()).add(src.parent)
        if checked % 500 < len(members):
            say(f"  {checked:,} of {found['files']:,} files")
    folders = 0
    for key, dirs in emptied.items():  # folders this cleanup emptied, deepest first; never the watch folder
        w = watches[key]
        base = Path(paths.real(w.path))
        cand: set[Path] = set()
        for d in dirs:
            while paths.is_within(d, w.path) and not paths.same_path(d, w.path):
                cand.add(d)
                d = d.parent
        for d in sorted(cand, key=lambda x: len(x.parts), reverse=True):
            try:
                if paths.is_within(Path(paths.real(d)), base) and not any(os.scandir(paths.long_path(d))):
                    _trash(str(d))
                    folders += 1
            except OSError:
                pass
    log.get("vislib.cleanup").info("cleanup: %d files (%d bytes) and %d empty folders to the Recycle Bin, %d kept",
                                   trashed, bytes_, folders, len(kept))
    return {"trashed": trashed, "bytes": bytes_, "empty_folders": folders, "kept": len(kept),
            "kept_examples": kept[:50], "errors": found["errors"]}


def open_conn() -> sqlite3.Connection:
    try:
        return db.open_db()
    except db.DatabaseError as e:
        raise CleanupError(str(e)) from e
