"""Copy the library to a drive, or move it there.

``run`` makes a complete, checked, runnable copy in a folder on any local drive. The same call
goes on with a copy that was cut off, and brings an existing one up to date: it works out what
should be there, leaves what is there already and writes the rest.

1. Look: every reason why it cannot work is found before the first byte, as one sentence. What
   was changed on an existing copy has to be back, or given up on purpose; what nobody can tell
   counts as something. Not known is never taken for "nothing there".
2. Copy and check: what is new or changed, then all of it read back from the drive itself and
   compared by SHA-256. This takes long; the library can be used meanwhile.
3. Finish: a snapshot of the database as it is now, the files that came in since, then the
   database and its user data export together. ``data/copy.json`` says "ready" last of all.

This library is only read. The copier's own files here are ``data/cache/copy-*``.

For the screen: ``overview`` (drives and the copies on them), ``plan`` (parts, sizes, time) and
``status`` (the running or the last copy). They return plain data and finished sentences.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
import zlib
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from . import (__version__, config, copyinfo, copyparts, copytarget, db, dbcheck, diskuse, drives, handcopy, importer, inbox, jobs,
               log, paths, prefs, vcruntime, watchedit, winfile)
from .copyparts import BASE, DATABASE, SIDECARS, USERDATA, File, Part
from .copytarget import CHECKED, DAMAGED, IN_USE, PART_END, PLANNED, WRITTEN, CopyError, Row, Target, explain, lying, on
from .drives import Drive
from .trouble import trouble

NAME = "Visual Library"  # the copy's folder when the user only names a drive
KEEPS_FREE = 500_000_000  # stays free on the drive
NTFS_HINT = 2_000_000_000  # from here on it is worth saying what NTFS would save
SMALL = 1_000_000  # below this the drive's time per file counts, above it the time per byte
LOOK_AGAIN = 1024**3  # after so many bytes a sample is read back: a fake drive shows early
IGNORED = {"desktop.ini", "thumbs.db", "$recycle.bin", "system volume information", ".ds_store"}
SYNCED = ("onedrive", "dropbox", "google drive", "my drive", "icloud", "nextcloud", "yandexdisk")
SAME_DISK = "This is the same disk as the library: a copy here does not protect it if the disk fails."
MAX_PATH = 259  # programs are started by paths that must not be longer
LOADED = ("app/vislib/", "app/web/dist/", "runtime/python/", "runtime/venv/", "runtime/vcruntime/", "runtime/bin/")  # by such paths
ROUNDS = 5  # a move takes its last snapshot again while the library here still changes
WORK = "data/cache/copy-work"  # for the snapshot and the packs: in the library, or on the drive when this disk is nearly full
MORE = 200 * 1024**2  # room beside the snapshot: a pack is made next to it, and the database may have grown since
STEP = 1024  # pages (4 MB) of the snapshot between two looks at the pause button
PROGRAM = ("start", "app", "python", "packages", "vcruntime")  # every update reads these back: after it the copy starts
MAY_CHANGE = ("library.toml", prefs.FILE, f"{copyparts.VENV}/pyvenv.cfg")  # settings changed there, a repair made there
ZIPS = "data/userdata/backups/before-update"  # on the copy, like the app's own "before-restore": only the copier writes there
PAUSED = "Paused. Everything copied so far is kept: go on at any time."
CUT = "The copy was interrupted. Everything copied so far is kept: go on at any time."
CUT_OF = {"check": "The check was interrupted. The copy itself is as it was.",
          "bring_back": "Bringing the changes back was interrupted. Bring them back once more: what is here already does not come twice."}
CLOSED = " Until the update is finished, this copy cannot be opened."
ADDING = "Files are being added to this library right now. Let that finish, then move it."
LOG = log.get("vislib.drivecopy")

# How fast drives of a kind usually are, slowest and fastest: small files a second, MB a second
# written, MB a second read. Only for the time shown before there is a measurement.
RATES = {
    "flash": ((20, 100), (10, 100), (30, 200)),
    "usb disk": ((80, 300), (60, 130), (80, 140)),
    "usb ssd": ((300, 1500), (200, 900), (300, 900)),
    "disk": ((150, 500), (80, 200), (90, 200)),
    "ssd": ((500, 2600), (100, 1400), (300, 1400)),
}


def _own(name: str) -> Path:
    return paths.cache_dir() / f"copy-{name}"


# ------------------------------------------------------------------ the place


@dataclass
class Look:
    """What is at the place the user chose."""

    folder: Path
    mode: str = "new"  # "new", "go_on" (it was cut off), "update"
    drive: Drive | None = None
    info: dict[str, Any] = field(default_factory=dict)  # its copy.json
    problem: str | None = None
    warning: str | None = None

    @property
    def whole(self) -> bool:
        """Was this copy complete once (also when an update of it was cut off since)?"""
        return self.mode == "update" or self.info.get("last_source_id") is not None


def look_at(folder: Path | str, library: str, move: bool = False) -> Look:
    """What is there, and why it cannot be used, if so. Writes nothing."""
    x = Look(Path(str(folder)))
    try:
        x.folder = place(folder)
        _look(x, library, move)
        x.warning = _warning(x)
    except CopyError as e:
        x.problem = str(e)
    return x


def place(folder: Path | str) -> Path:
    """The folder a copy goes to. A drive alone ("E:") means its folder "Visual Library"."""
    s = str(folder).strip().strip('"').strip()
    if re.fullmatch(r"[A-Za-z]:[\\/]*", s):
        top = Path(f"{s[0].upper()}:\\")
        return top if copyinfo.path(top).is_file() else top / NAME
    if not os.path.isabs(s):
        raise CopyError(f"Give the whole path of the folder, for example E:\\{NAME}.")
    return Path(paths.strip_long_prefix(os.path.abspath(s)))


def _look(x: Look, library: str, move: bool) -> None:
    p, was = x.folder, copyinfo.moved()
    x.drive = drives.drive_of(p)
    if handcopy.question() is not None:  # nobody knows yet whether this is the main library
        raise CopyError(handcopy.ANSWER_FIRST)
    if copyinfo.is_copy():
        raise CopyError("This library is a copy on a drive itself. Open the main library to make copies or update them.")
    if x.drive is None:
        raise CopyError(f"There is no drive {p.drive} on this PC now.")
    if x.drive.refusal():
        raise CopyError(str(x.drive.refusal()))
    if ";" in str(p):
        raise CopyError("The path of this folder has a semicolon (;) in it, and the library cannot start there. Choose another folder.")
    leads = Path(paths.real(p))  # a link, or a letter made with `subst`
    if not paths.is_within(leads, paths.real(tempfile.gettempdir())):  # trials and tests run there
        why = watchedit.not_yours(p) or watchedit.not_yours(leads)
        if why:
            raise CopyError(why)
    if any(paths.overlaps_real(p, here) for here in (paths.root(), paths.code_root())):
        raise CopyError("This folder is part of the library, or the library lies in it. Choose a place outside of it.")
    for w in _watched():
        if paths.overlaps_real(p, w):
            raise CopyError(f"The library takes new files from {w}, so a copy cannot lie there. Choose another place.")
    here = Path(p.anchor)
    for part in p.parts[1:]:
        here /= part
        why = config.collection_problem(part)
        if why and not os.path.lexists(paths.long_path(here)):
            raise CopyError(why)
    x.info = _whose(p)
    if x.info:
        kind = x.info.get("kind") or "copy"
        if x.info.get("library_id") != library:
            raise CopyError("This folder holds a copy of another library. Choose another folder.")
        if int(x.info.get("format") or 1) > copyinfo.FORMAT:
            raise CopyError("This copy was made by a newer version of the app. Update this library's app first.")
        if kind == "move" and not move:
            raise CopyError("The library is being moved to this folder. Go on with that, or choose another folder for a copy.")
        if kind != "move" and move:
            raise CopyError("There is a copy of the library in this folder. Choose another folder to move the library to.")
        x.mode = "update" if x.info.get("state") == copyinfo.READY else "go_on"
        x.drive = replace(x.drive, free=x.drive.free + _left_there(p))
    else:
        _empty(p)
    if was and not (x.info and paths.same_path(was["to"], p)):
        raise CopyError(f"This library was moved to {was['to']}. Make copies from there.")
    if move and _adding():
        raise CopyError(ADDING)


def _watched() -> list[Path]:
    try:
        return [w.path for w in config.machine_settings().watches]
    except config.ConfigError:  # said elsewhere
        return []


def _adding() -> bool:
    """Do files arrive in an add just now? A move takes along the adds that wait, but not one that grows."""
    for i in inbox.ids():
        if (inbox.read(i) or {}).get("state") == "open":
            files = [os.path.join(d, n) for d, _, names in os.walk(paths.long_path(inbox.batch_dir(i))) for n in names]
            if max((os.path.getmtime(f) for f in files if os.path.isfile(f)), default=0.0) > time.time() - inbox.QUIET_SECONDS:
                return True
    return False


def _lies_there(folder: Path, rel: str) -> bool:
    """Is this file there? Only a clear no is a no: a drive that does not answer is told."""
    try:
        os.stat(paths.long_path(folder / rel))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as e:
        raise CopyError(explain(e, folder, rel, "read")) from e
    return True


def _whose(p: Path) -> dict[str, Any]:
    """``copy.json`` of the folder. When that one is lost or cannot be read, the copier's list says
    whose copy it is. One with a database counts as complete then: what was changed in it has to
    be looked for."""
    info = copyinfo.read(p)
    if info is not None and not info.get("damaged"):
        return info
    known, there = copytarget.peek(p), _lies_there(p, DATABASE)
    if known and known[1].get("library_id"):
        return {**known[1], "state": copyinfo.READY if there else copyinfo.UNFINISHED}
    if info is not None:
        if there or _lies_there(p, USERDATA):
            raise CopyError("There is a copy in this folder, but the files that say of which library cannot be read (data\\copy.json "
                            "and data\\copy-files.db). What was changed on it may still be there, so nothing is written. Plug the "
                            "drive in again and try once more, or choose another folder.")
        raise CopyError("There is a copy in this folder that was cut off and cannot be read any more. Delete the folder, "
                        "or choose another one.")
    return {}


def _empty(p: Path) -> None:
    """Only an empty folder is used: nothing of the user's gets mixed up with the copy."""
    lp = paths.long_path(p, always=True)
    if os.path.lexists(lp) and not os.path.isdir(lp):
        raise CopyError(f'"{p.name}" is a file. Choose a folder.')
    if _lies_there(p, "library.toml") or _lies_there(p, DATABASE):
        raise CopyError("This folder already holds a library of its own. Choose another folder.")

    def unknown(e: OSError) -> None:
        if not isinstance(e, FileNotFoundError):
            raise CopyError(explain(e, p, "", "read")) from e
    for _, folders, files in os.walk(lp, onerror=unknown):
        folders[:] = [d for d in folders if d.casefold() not in IGNORED]
        for f in files:
            if f.casefold() not in IGNORED and not f.endswith(PART_END):
                raise CopyError(f'There are other files in this folder (for example "{f}"). Choose an empty or a new folder.')


def _warning(x: Look) -> str | None:
    cloud = next((s for s in x.folder.parts if s.casefold().startswith(SYNCED)), None)
    if cloud:
        return (f'"{cloud}" is a folder that is sent to the internet: the whole copy would be sent too, and that can '
                "disturb the library while it runs. Better choose a folder outside of it.")
    home = drives.drive_of(paths.root())
    return SAME_DISK if x.drive and home and _same_disk(x.drive, home) else None


def _same_disk(a: Drive, b: Drive) -> bool:
    return a.root.casefold() == b.root.casefold() or (a.disk is not None and a.disk == b.disk)


def is_open(folder: Path) -> bool:
    """Does the library in this folder run now (on this PC)?"""
    try:
        pid = int(json.loads((folder / "data" / "server.json").read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    program = winfile.program_of(pid)
    return bool(program) and paths.is_within(program, folder)


def _gets_free(folder: Path, seconds: float = 10.0) -> bool:
    """Wait until no program has the copy's database open. This app opens it too, for a moment,
    to see what was changed there."""
    end = time.monotonic() + seconds
    while winfile.in_use(paths.long_path(folder / DATABASE)):
        if time.monotonic() > end:
            return False
        time.sleep(0.2)
    return True


# ------------------------------------------------------------------ what was changed on a copy


def _db_stamp(folder: Path) -> list[int] | None:
    """The copy's database as it lies there (sizes, and times in thousandths of a second, also of what
    SQLite keeps beside it): another one after anything was changed in it. None: there is none yet."""
    out: list[int] = []
    for rel in (DATABASE, DATABASE + "-wal"):
        try:
            st = os.stat(paths.long_path(folder / rel))
        except (FileNotFoundError, NotADirectoryError):
            if rel == DATABASE:
                return None
            st = None
        except OSError as e:
            raise CopyError(explain(e, folder, rel, "read")) from e
        out += [st.st_size, st.st_mtime_ns // 10**6] if st is not None and st.st_size else [0, 0]
    return out


def _same_db(a: Any, b: Any) -> bool:
    """Was nothing written between these two looks? (exFAT keeps hundredths of a second.)"""
    if a is None or b is None:
        return a is b
    return isinstance(b, list) and len(b) == len(a) and a[0] == b[0] and a[2] == b[2] and all(abs(a[i] - b[i]) <= 10 for i in (1, 3))


def _not_looked_at(x: Look, now: list[int] | None) -> bool:
    """May the copy hold something nobody has looked at? Always (also when its database is gone),
    unless its update was cut off and the database still is as it was when it was looked at."""
    return x.mode == "update" or not _same_db(now, x.info.get("looked"))


def _changes(conn: sqlite3.Connection, folder: Path, info: dict[str, Any]) -> dict[str, Any]:
    """What is on a copy and not here. Not ``readable``: nobody can tell, or it cannot be brought
    back, and only giving it up is left."""
    from . import bringback  # noqa: PLC0415  (it asks this module for its lock)

    try:
        newer = _newer(conn, folder, info)
        c = {**bringback.look(conn, folder).as_dict(), "readable": True}
    except (bringback.BringBackError, db.DatabaseError, sqlite3.Error, OSError) as e:
        if not os.path.isdir(paths.long_path(folder)):
            raise CopyError(f"The copy in {folder} is no longer there. Plug the drive in again, then try once more.") from e
        LOG.warning("the changes on %s cannot be read: %s", folder, e)
        return {"changes": 1, "files": 0, "file_bytes": 0, "lines": [_untold(e, folder)], "both_sides": [], "both_sides_total": 0,
                "waiting": [], "waiting_total": 0, "has_base": False, "unfinished": 0, "readable": False}
    if newer:
        c.update(newer=True, readable=c["changes"] > 0, changes=max(1, c["changes"]), lines=[newer, *c["lines"]])
    return c


def _untold(e: BaseException, folder: Path) -> str:
    """Why nobody can say what was changed on a copy."""
    from . import bringback  # noqa: PLC0415

    if dbcheck.is_damage(e.__cause__ or e):
        return "What was changed on this copy cannot be told: its data is damaged."
    if isinstance(e, bringback.BringBackError) and e.__cause__ is None:  # its own words, not those of SQLite
        return f"What was changed on this copy cannot be told. {e}"
    return (f"The changes on {on(folder)} cannot be read now. Plug the drive in again and try once more. If that does not help, "
            "you can give them up.")


def _newer(conn: sqlite3.Connection, folder: Path, info: dict[str, Any]) -> str | None:
    """Does the copy know more than this library? So it is when an older backup took this library's place."""
    from . import backup, bringback  # noqa: PLC0415

    def most(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])
    last = info.get("last_source_id")
    lists = [c.get("main_id", c.get("id")) for c in (bringback.read_base(folder, conn) or {}).get("collections") or []]
    here = max(backup._setting_int(conn, backup.LAST_LIST_KEY), most("SELECT coalesce(max(id), 0) FROM collections"))  # noqa: SLF001
    if (isinstance(last, int) and last > most("SELECT coalesce(max(id), 0) FROM source_files")) or any(
            isinstance(i, int) and i > here for i in lists):
        return ("This copy is newer than this library: it has files or lists this library does not know. Perhaps an older backup is "
                "open here. To go on with what the copy has, open the copy itself and make it your main library there. An update "
                "would give up what only the copy has.")
    return None


def _asks(c: dict[str, Any] | None) -> bool:
    """Is there something the user has to decide about before the copy's database is replaced?"""
    return c is not None and (c["changes"] > 0 or c["waiting_total"] > 0 or not c["readable"])


def _question(c: dict[str, Any]) -> str:
    n, w = c["changes"], c["waiting_total"]
    if not c["readable"]:
        return c["lines"][0] + ("" if "give" in c["lines"][0] else " You can give it up and update the copy.")
    if n:
        return (f"{c['lines'][0] + ' ' if c.get('newer') else ''}{f'{n} changes were' if n > 1 else 'One change was'} made on this "
                "copy that this library does not have yet. Bring them back first, or give them up.")
    return (f"Marks on {f'{w} pictures' if w > 1 else 'one picture'} of this copy still wait, because this library does not have "
            f"{'these pictures' if w > 1 else 'this picture'} yet. Press Update here and bring the changes back once more, or give "
            "them up.")


# ------------------------------------------------------------------ what to take, room, time


def choose(parts: list[Part], info: dict[str, Any], there: dict[str, File], with_: Iterable[str] = (),
           without: Iterable[str] = ()) -> dict[str, str]:
    """"always", "on" or "off" for each part: what the user says now, else what this copy has
    already, else the usual."""
    yes, no = _ids(parts, with_), _ids(parts, without)
    have = set(info.get("parts") or [])
    left = {r.get("id") for r in info.get("left_out") or [] if isinstance(r, dict)}
    if info.get("state") == copyinfo.READY and "parts" not in info:  # copied by hand: what lies there counts
        have = {p.id for p in parts if sum(f.key in there for f in p.files) * 2 > len(p.files)}
        left = {p.id for p in parts} - have
    out = {}
    for p in parts:
        c = p.choice
        if c != "always":
            c = "off" if p.id in no else "on" if p.id in yes or p.id in have else "off" if p.id in left else c
        elif p.id in no:
            raise CopyError(f'"{p.title}" always goes along.')
        out[p.id] = c
    return out


def _ids(parts: list[Part], names: Iterable[str]) -> set[str]:
    """Part ids from ``books,films``; ``folders`` means all folder collections. A
    collection's name may hold commas itself: the longest name that is known counts."""
    known = {p.id.casefold(): p.id for p in parts}
    out: set[str] = set()
    for text in names:
        pieces = text.split(",")
        while pieces:
            for n in range(len(pieces), 0, -1):
                name = paths.nfc(",".join(pieces[:n])).strip().casefold()
                hit = {i for k, i in known.items() if name and (k == name or k.startswith(name + "/"))}
                if hit:
                    break
            if name and not hit:
                raise CopyError(f'There is no part called "{name}". These are the parts: {", ".join(known.values())}.')
            out |= hit
            pieces = pieces[n:]
    return out


def _own_parts(conn: sqlite3.Connection, move: bool) -> list[Part]:
    try:
        return copyparts.parts(conn, move)
    except OSError as e:
        raise CopyError(f"This library's own folder cannot be read ({trouble(e)}: {paths.strip_long_prefix(str(e.filename or ''))}). "
                        "Nothing was written on the drive.") from e


def _tops(parts: Iterable[Part], rows: Iterable[str]) -> set[str]:
    """What a library has at the top of its folder: only there the copy is looked at."""
    return {k.partition("/")[0] for k in (*rows, *(f.key for p in parts for f in p.files))}


def _halves(parts: Iterable[Part], rows: dict[str, Row], there: dict[str, File]) -> list[File]:
    """Unfinished files of a run that was cut off. The next start deletes them, so their room is free."""
    names = rows.keys() | {f.key for p in parts for f in p.files}
    return [f for k, f in there.items() if k.endswith(PART_END) and k[:-len(PART_END)] in names]


def up_to_date(f: File, row: Row | None, here: File | None) -> bool:
    """The dates on the drive are never asked: exFAT rounds them, and a clock can be wrong."""
    return row is not None and here is not None and row.good and here.size == row.size and row.stamp == f.stamp


def _needs(todo: Iterable[tuple[File, File | None]], block: int) -> int:
    """The room these files take on the drive at the worst moment: a file that replaces another
    lies beside it until it is complete."""
    grow = most = 0
    for f, here in todo:
        new = drives.allocated(f.size, block) + copyparts.ENTRY
        if here is None:
            grow += new
        else:
            grow += max(0, new - drives.allocated(here.size, block))
            most = max(most, new)
    return grow + most


def _folders(keys: Iterable[str]) -> set[str]:
    return {k[:i] for k in keys for i, c in enumerate(k) if c == "/"}


@dataclass
class Work:
    """What a run has to do for these choices."""

    todo: dict[str, list[File]]  # per part: the files that are missing or old on the drive
    need: int  # bytes they take there at the worst moment, `extra` included
    leaves: int  # bytes that files give back which are no part of the copy any more
    going: int  # how many these are
    free: int  # bytes that can be used now
    extra: int  # bytes of the snapshot, when it has to be made on the drive

    @property
    def lack(self) -> int:
        return self.need - self.leaves - self.free  # above zero: it does not fit


def work_out(parts: list[Part], chosen: dict[str, str], rows: dict[str, Row], there: dict[str, File], drive: Drive,
             move: bool = False) -> Work:
    extra, block = snapshot_there(), drive.block

    def left(p: Part) -> list[File]:
        if p.id == "database":  # written new every time
            return p.files
        # a file the list does not know but that has the right size is only compared
        return [f for f in p.files if not (up_to_date(f, rows.get(f.key), there.get(f.key)) or (
            f.key not in rows and f.key in there and there[f.key].size == f.size))]
    todo = {p.id: left(p) for p in parts}
    taken = [p for p in parts if chosen[p.id] != "off"]
    stay = {f.key for p in taken for f in p.files}
    new = [f for p in taken for f in todo[p.id]]
    need = _needs(((f, there.get(f.key)) for f in new), block) + extra
    need += block * len(_folders(f.key for f in new) - _folders(there))  # exFAT gives each folder a block
    if move:  # its last step comes again when something changed here meanwhile: one more database for a moment
        need += drives.allocated(_snapshot_size() - MORE, block)
    if not extra and _here_too(drive):
        need += _snapshot_size()
    mine = {f.sha for p in parts for f in p.files if f.source_id is not None}  # an original only the drive has stays there
    going = [r for k, r in rows.items() if k not in stay and k in there
             and (not k.startswith("sources/") or r.state == PLANNED or r.sha in mine)]
    free = drive.free - keeps_free(drive) + sum(drives.allocated(f.size, block) for f in _halves(parts, rows, there))
    return Work(todo, need, sum(drives.allocated(r.size, block) for r in going), len(going), free, extra)


def _here_too(drive: Drive) -> bool:
    """Is this the drive the library itself lies on?"""
    return drive.root[:2].casefold() == on(paths.root()).casefold()


def _snapshot_size() -> int:
    return db._db_size(db.db_path()) + MORE  # noqa: SLF001


def _can_give() -> int:
    """What the library's own disk can give for a moment and still keep its floor."""
    return max(0, shutil.disk_usage(paths.root()).free - int(config.settings().disk.min_free_gb * diskuse.GB))


def snapshot_there() -> int:
    """The bytes the snapshot of the database takes on the drive: none while the library's own
    disk has the room. A full disk is often just why somebody copies or moves the library."""
    need = _snapshot_size()
    return 0 if _can_give() >= need else need


def _left_there(folder: Path) -> int:
    """What a run that was cut off left in its work folder on the drive. It goes at the next start."""
    try:
        with os.scandir(paths.long_path(folder / WORK)) as it:
            return sum(e.stat().st_size for e in it)
    except OSError:
        return 0


def keeps_free(drive: Drive) -> int:
    if drive.system:  # Windows' own drive must never fill up, whoever writes there
        return max(KEEPS_FREE, int(float(config.load_library()["disk"]["min_free_gb"]) * diskuse.GB))
    return KEEPS_FREE


def no_room(drive: Drive, w: Work, hint: str | None) -> str:
    text = (f"{drive.root[:2]} has too little room: {diskuse.words(w.need - w.leaves)} are needed, {diskuse.words(max(0, w.free))} "
            f"can be used ({diskuse.words(keeps_free(drive))} always stay free).")
    return f"{text} {hint}" if hint else text


def _only_snapshot(w: Work, drive: Drive) -> bool:
    """Would it fit but for the snapshot, which the library's own disk has no room for either?"""
    return 0 < w.lack <= w.extra and not _here_too(drive)


def _neither(drive: Drive, need: int, left: int) -> str:
    """No room for the snapshot, here or there."""
    floor = int(config.settings().disk.min_free_gb * diskuse.GB)
    return (f"The library's data has to be written a second time for a moment, and neither drive has the {diskuse.words(need)} for it: "
            f"{on(paths.root())} can give {diskuse.words(_can_give())} ({diskuse.words(floor)} always stay free), {drive.root[:2]} "
            f"{diskuse.words(max(0, left))} ({diskuse.words(keeps_free(drive))} always stay free). Make room on one of them, then go on.")


def way_out(w: Work, parts: list[Part], chosen: dict[str, str], drive: Drive) -> str | None:
    """What helps when it does not fit."""
    hint = _smaller(parts, chosen, w.lack, drive.block)
    if _only_snapshot(w, drive):
        return " ".join(t for t in (_neither(drive, w.extra, w.extra - w.lack), hint) if t)
    return hint or ("This drive is too small for the library." if "on" in chosen.values() else None)


def _smaller(parts: list[Part], chosen: dict[str, str], lack: int, block: int) -> str | None:
    """What to leave out so that it fits: the smallest part that is enough, else several."""
    can = sorted(((copyparts.room(p.files, block), p.title) for p in parts if chosen[p.id] == "on"), reverse=True)
    names = [t for n, t in can if n >= lack][-1:]
    if not names:
        total = 0
        for n, t in can:
            total += n
            names.append(t)
            if total >= lack:
                break
        else:
            return None  # not even without all of them
    listed = " and ".join(f'"{n}"' for n in names)
    return f"Without {listed} it fits."


def _kind(drive: Drive) -> tuple[str, str]:
    if drive.flash:
        return "flash", "on a memory card" if drive.card else "on a USB flash drive"
    if drive.usb:
        return ("usb ssd", "on a USB SSD") if drive.spinning is False else ("usb disk", "on a USB disk")
    return ("disk", "on this hard disk") if drive.spinning else ("ssd", "on this disk")


def minutes(files: list[File], drive: Drive, also_read: Iterable[File] = ()) -> tuple[int, int]:
    """An honest range for copying these files and reading them back, from what drives of this
    kind usually do. ``also_read``: files that are there already and are only read back."""
    small, size = sum(1 for f in files if f.size < SMALL), sum(f.size for f in files)
    again = [f.size for f in also_read]
    small_read, size_read = small + sum(1 for s in again if s < SMALL), size + sum(again)

    def at(i: int) -> float:
        per_s, write, read = (r[i] for r in RATES[_kind(drive)[0]])
        return (small / per_s + small_read / (per_s * 3) + size / (write * 1e6) + size_read / (read * 1e6)) / 60
    lo, hi = max(1, int(at(1))), int(at(0)) + 2  # the snapshot of the database takes up to a minute
    return (lo, hi) if hi < 20 else (max(1, lo // 5 * 5), -(-hi // 5) * 5)


def _loaded(f: File) -> bool:
    """Not the license texts of the packages, which have the longest names, and not Python's compiled
    files: where it cannot open one of those, it takes the source."""
    return f.key.startswith(LOADED) and ".dist-info/" not in f.key and "/__pycache__/" not in f.key


def _too_long(folder: Path, parts: list[Part]) -> str | None:
    """Windows starts programs, and Python loads its files, by paths of at most 259 letters. The packages
    of today leave 126 of them for the folder: the number that vl.cmd and the installer have, too."""
    over = len(str(folder)) + 1 + max((len(f.rel) for p in parts for f in p.files if _loaded(f)), default=0) - MAX_PATH
    return (f"The path of this folder is {'one letter' if over == 1 else f'{over} letters'} too long: Windows could not start the "
            "library there. Choose a folder with a shorter path, best at the top of the drive.") if over > 0 else None


# ------------------------------------------------------------------ answers for the screen


def overview() -> dict[str, Any]:
    """The drives of this PC, the copies of this library on them, and the running copy. Quick:
    the page asks every few seconds."""
    with closing(db.connect(readonly=True)) as conn:
        library = db.library_id(conn)
    all_, home = drives.list_drives(), os.path.splitdrive(paths.real(paths.root()))[0].casefold()
    mine = next((d for d in all_ if d.root[:2].casefold() == home), None)
    copies = drives.find_copies(library, all_)
    out = []
    for d in all_:
        problem = d.refusal()
        here = [c for c in copies if str(c)[:2].casefold() == d.root[:2].casefold()]
        rows = [{"folder": str(c), "open": is_open(c), **{k: v for k, v in (copyinfo.public(c) or {}).items()
                                                         if k in ("made_at", "updated_at", "state", "left_out")}} for c in here]
        out.append({"root": d.root, "name": d.name, "what": d.what, "format": d.fs, "size": d.size, "free": d.free,
                    "ok": problem is None, "problem": problem, "copies": rows,
                    "warning": SAME_DISK if problem is None and mine and _same_disk(d, mine) else None,
                    "suggest": str(here[0]) if here else os.path.join(d.root, NAME)})
    out.sort(key=lambda r: (not r["ok"], r["what"] == "Disk", r["root"]))  # what can be taken along comes first
    return {"drives": out, "job": status()}


_SEEN: dict[str, Any] = {}  # "last": the last plan's lists. A click on a part must not walk through the whole library again
SEEN_S = 60.0


def _seen(x: Look, conn: sqlite3.Connection, move: bool) -> tuple[list[Part], dict[str, File], dict[str, Row], dict[str, Any] | None]:
    """The parts, what is on the drive, the list of it, and what was changed there."""
    def stamp(p: Path) -> tuple[int, int]:
        try:
            st = os.stat(paths.long_path(p))
        except OSError:
            return 0, 0
        return (st.st_mtime_ns, st.st_size) if st.st_size else (0, 0)  # reading a database leaves an empty -wal beside it
    key = (str(x.folder), move, x.mode, bool(x.problem), stamp(db.db_path()),
           *(stamp(x.folder / f) for f in ("data/copy.json", DATABASE, DATABASE + "-wal", BASE)))
    last = _SEEN.get("last")  # one object: two requests at a time never mix their lists
    if last is None or last[0] != key or time.monotonic() - last[1] > SEEN_S:
        old = x.mode != "new" and not x.problem
        parts, changes = _own_parts(conn, move), None
        rows = (copytarget.peek(x.folder) or ({}, {}))[0] if old else {}
        there = Target(x.folder).scan(_tops(parts, rows)) if old else {}
        if old and not is_open(x.folder) and _not_looked_at(x, _db_stamp(x.folder)):
            changes = _changes(conn, x.folder, x.info)
        last = (key, time.monotonic(), (parts, there, rows, changes))
        if changes is None or changes["readable"]:  # what nobody could tell just now is asked for again
            _SEEN["last"] = last
    return last[2]


def plan(folder: Path | str, with_: Iterable[str] = (), without: Iterable[str] = (), move: bool = False) -> dict[str, Any]:
    """What a run would do: parts with their sizes on that drive, whether they fit, how long it
    takes, and the changes on an existing copy. Writes nothing. CopyError: a part's name is
    unknown, or something cannot be read; every other reason is in ``problem``."""
    with closing(db.connect(readonly=True)) as conn:
        x = look_at(folder, db.library_id(conn), move)
        parts, there, rows, changes = _seen(x, conn, move)
        chosen = choose(parts, x.info, there, with_, without)
        drive = x.drive or Drive(root=x.folder.anchor or str(x.folder))
        w = work_out(parts, chosen, rows, there, drive, move)
        taken = [p for p in parts if chosen[p.id] != "off"]
        work = [f for p in taken for f in w.todo[p.id]]
        problem = x.problem or _too_long(x.folder, taken) or (_open_now(x.folder) if x.mode != "new" and is_open(x.folder) else None)
        saves = _needs(((f, None) for f in work), drive.block) - _needs(((f, None) for f in work), 4096)
        asks = _asks(changes)
        coming = changes["lines"][-1] + "." if changes and changes.get("unfinished") and not asks and changes["lines"] else None
        return {
            "folder": str(x.folder), "mode": "update" if asks else x.mode, "problem": problem,
            "warning": " ".join(t for t in (x.warning, coming) if t) or None,
            "parts": [{"id": p.id, "title": p.title, "why": p.why, "choice": chosen[p.id], "files": len(p.files), "bytes": p.size,
                       "bytes_there": copyparts.room(p.files, drive.block), "left_files": len(w.todo[p.id]),
                       "left_bytes": sum(f.size for f in w.todo[p.id])} for p in parts],
            "needed": w.need, "free": w.free + keeps_free(drive), "fits": w.lack <= 0, "keeps_free": keeps_free(drive),
            "hint": way_out(w, parts, chosen, drive) if w.lack > 0 and not problem else None,
            "minutes": list(minutes([*work, *([File(WORK, w.extra, "")] if w.extra else []), *[File("", 0, "")] * w.going], drive,
                                    _read_again(x, taken, work, rows, there))),
            "about": _kind(drive)[1],
            "ntfs_saves": saves if drive.fs.upper() != "NTFS" and saves > NTFS_HINT else 0, "changes": changes}


def _read_again(x: Look, taken: list[Part], work: list[File], rows: dict[str, Row], there: dict[str, File]) -> list[File]:
    """What lies there already and is read back in this run: the program of a copy that was complete,
    what a cut left unchecked, and everything when the list is lost."""
    new = {f.key for f in work}
    return [f for p in taken for f in p.files if f.key not in new and f.key in there and (
        (x.whole and p.id in PROGRAM) or not rows or f.key not in rows or rows[f.key].state == WRITTEN)]


def _open_now(folder: Path) -> str:
    return f"The library on {on(folder)} is open. Close it first, then update the copy."


def status() -> dict[str, Any] | None:
    """The running copy, or how the last one ended; None: there was none, or ``dismiss`` was called."""
    try:
        d = json.loads(_own("status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("state") == "running" and jobs.lock_owner(_own("run.lock")) is None:  # the PC slept, was switched off...
        d.update(state="stopped", text=CUT_OF.get(str(d.get("kind")), CUT) + (CLOSED if d.get("closed") else ""), seconds_left=None,
                 mb_s=None)
    return d


def dismiss() -> None:
    """The user has seen how the last copy ended. What a run that was cut off left on this disk
    (a snapshot of the database, 1 GB) goes too."""
    if (status() or {}).get("state") != "running":
        _own("status.json").unlink(missing_ok=True)
        shutil.rmtree(_own("work"), ignore_errors=True)


# ------------------------------------------------------------------ progress


class _Pace:
    """Seconds for a small file and for each byte of a big one, learned while it runs. The last
    minutes count most: a stick gets slower when its fast memory is full."""

    def __init__(self, files_a_second: float, mb_a_second: float) -> None:
        self.small = [20 / files_a_second, 20.0]  # seconds, files: as if 20 had gone at the usual speed
        self.big = [20 / mb_a_second, 20e6]  # seconds, bytes

    def add(self, size: int, seconds: float) -> None:
        of, n = (self.small, 1.0) if size < SMALL else (self.big, float(size))
        seconds = min(seconds, max(10.0, 10 * n * of[0] / of[1]))  # the clock goes on while the PC sleeps
        fade = 0.5 ** (seconds / 60)
        of[0], of[1] = of[0] * fade + seconds, of[1] * fade + n

    def seconds(self, work: tuple[int, int]) -> float:
        return work[0] * self.small[0] / self.small[1] + work[1] * self.big[0] / self.big[1]


def _work(sizes: Iterable[int]) -> tuple[int, int]:
    """How much there is to do: small files, bytes of big ones."""
    small = big = 0
    for s in sizes:
        if s < SMALL:
            small += 1
        else:
            big += s
    return small, big


class Job:
    """What the screen shows, kept in ``data/cache/copy-status.json`` (twice a second)."""

    def __init__(self, kind: str, x: Look, say: Callable[[str], None] | None = None) -> None:
        rate = RATES[_kind(x.drive or Drive(root=""))[0]]
        mid = [(r[0] * r[1]) ** 0.5 for r in rate]
        self.writing, self.reading, self.here = _Pace(mid[0], mid[1]), _Pace(mid[0] * 3, mid[2]), _Pace(500, 100)
        self.pace = self.writing
        self.say = say or (lambda m: None)
        self.left = self.later = (0, 0)
        self.rest = (0, 0)  # bytes still written to the drive, and read from it, once the files are there: the database
        self.moved = self.partly = 0  # bytes: of all files so far, of the one in work
        self.seen: deque[tuple[float, int]] = deque()
        self.shown = self.said = 0.0
        self.d: dict[str, Any] = {
            "kind": kind, "folder": str(x.folder), "state": "running", "phase": "Getting ready", "files_done": 0, "files": 0,
            "bytes_done": 0, "bytes": 0, "name": "", "mb_s": None, "seconds_left": None, "error": None, "text": "",
            "closed": x.whole and x.mode == "go_on", "report": None, "started_at": db.now(), "finished_at": None}
        self.show(True)

    def phase(self, name: str, sizes: list[int], pace: _Pace | None = None, later: Iterable[int] = ()) -> None:
        """``pace``: of writing to the drive, of reading from it, or of this disk. ``later``: what
        still has to be read back after this phase."""
        self.pace = pace or self.writing
        self.left, self.later = _work(sizes), _work(later)
        self.d.update(phase=name, files_done=0, files=len(sizes), bytes_done=0, bytes=sum(sizes))
        self.partly = 0
        self.show(True)

    def at(self, name: str) -> None:
        self.d["name"] = name

    def closed(self, yes: bool) -> None:
        """Can the copy not be opened from now on (its update has begun)? Written down at once: a
        cut may come right after."""
        self.d["closed"] = yes
        self.show(True)

    def inside(self, done: int) -> bool:
        """Called while a big file is copied or read: False stops it."""
        self.partly = done
        self.show()
        return not jobs.stop_requested()

    def done(self, planned: int, size: int, seconds: float) -> None:
        """One file is through. ``planned``: the size it was counted with."""
        self.pace.add(size, seconds)
        self.moved += size
        self.partly = 0
        self.d["bytes"] += size - planned
        self.d["files_done"] += 1
        self.d["bytes_done"] += size
        small, big = self.left
        self.left = (max(0, small - 1), big) if planned < SMALL else (small, max(0, big - planned))
        self.show()

    def show(self, now: bool = False) -> None:
        t = time.monotonic()
        if not now and t - self.shown < 0.5:
            return
        self.shown = t
        self.seen.append((t, self.moved + self.partly))
        while t - self.seen[0][0] > 10:
            self.seen.popleft()
        gone = t - self.seen[0][0]
        d = {**self.d, "bytes_done": self.d["bytes_done"] + self.partly}
        if d["state"] == "running" and d["phase"] != "Getting ready":
            small, big = self.left
            d["mb_s"] = round((self.seen[-1][1] - self.seen[0][1]) / gone / 1e6, 1) if gone > 1 else self.d["mb_s"]
            d["seconds_left"] = round(self.pace.seconds((small, max(0, big - self.partly))) + self.reading.seconds(self.later)
                                      + self.writing.seconds((0, self.rest[0])) + self.reading.seconds((0, self.rest[1])))
            self.d.update(mb_s=d["mb_s"], seconds_left=d["seconds_left"])
        f = _own("status.json")
        tmp = f.with_name(f.name + ".tmp")
        for wait in (0.02, 0.05, 0.1, 0.0) if now else (0.0,):
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, f)
                break
            except OSError:  # the page reads it right now: the next one is there in half a second
                time.sleep(wait)
        if d["files"] and t - self.said > 10:
            self.said = t
            self.say(f"  {d['phase']}: {d['files_done']:,} of {d['files']:,} files, {diskuse.words(d['bytes_done'])} of "
                     f"{diskuse.words(d['bytes'])}" + (f", {d['mb_s']:g} MB/s" if d["mb_s"] else "")
                     + (f", about {max(1, round(d['seconds_left'] / 60))} min left" if d["seconds_left"] else ""))

    def end(self, state: str, text: str = "", error: str | None = None, report: dict[str, Any] | None = None) -> dict[str, Any]:
        closed = self.d["closed"] and state != "done"
        more = CLOSED if closed else ""
        self.partly = 0
        self.d.update(state=state, text=text and text + more, error=error and error + more, closed=closed, report=report, name="",
                      mb_s=None, seconds_left=None, finished_at=db.now())
        self.show(True)
        return dict(self.d)


# ------------------------------------------------------------------ the run


class _OneAtATime(jobs._Lock):  # noqa: SLF001
    def acquire(self) -> None:
        try:
            super().acquire()
        except jobs.Busy:
            raise jobs.Busy("A copy is being made, updated or checked, or changes are being brought back. Wait until that is "
                            "done.") from None


def _lock() -> jobs._Lock:
    """One copy at a time; the screen's file says "running" only while somebody holds it."""
    return _OneAtATime(_own("run.lock"))


def run(folder: Path | str, with_: Iterable[str] = (), without: Iterable[str] = (), move: bool = False,
        discard_changes: bool = False, say: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Make the copy, go on with it, bring it up to date, or move the library. Returns how it
    ended (``state`` is "done", "stopped" or "failed" with ``error``, a sentence). Stops where
    it is when the file named by VL_STOP_FILE appears. jobs.Busy: a copy is being made already."""
    lock = _lock()
    lock.acquire()
    r: _Run | None = None
    try:
        with closing(db.connect(readonly=True)) as live:
            library = db.library_id(live)
            x = look_at(folder, library, move)
            job = Job("move" if move else "update" if x.whole else "copy", x, say)
            try:
                if x.problem:
                    raise CopyError(x.problem)
                r = _Run(x, library, move, job, live)
                with jobs.keep_awake():
                    text, report = r.go(with_, without, discard_changes)
                return job.end("done", text, report=report)
            except (winfile.Stopped, KeyboardInterrupt):
                return job.end("stopped", PAUSED)
            except CopyError as e:
                return job.end("failed", error=str(e))
            except (OSError, sqlite3.Error) as e:
                LOG.exception("the copy stopped at %s", job.d["name"])
                return job.end("failed", error=explain(e, x.folder, job.d["name"]))
            except Exception as e:  # noqa: BLE001 - the page must not show a copy that runs for ever
                LOG.exception("the copy failed")
                return job.end("failed", error=f"Something went wrong in the app ({type(e).__name__}: {e}). Go on to try again.")
    finally:
        if r is not None:
            r.close()
        lock.release()


@dataclass
class _Todo:
    part: str
    file: File
    here: File | None  # what lies in its place now
    old: Row | None  # what the list says about that


class _Run:
    def __init__(self, x: Look, library: str, move: bool, job: Job, live: sqlite3.Connection) -> None:
        self.x, self.library, self.move, self.job, self.live = x, library, move, job, live
        self.drive = x.drive or Drive(root=x.folder.anchor)
        self.target = Target(x.folder)
        self.work, self.there = _own("work"), False  # there: on the drive
        self.chosen: dict[str, str] = {}
        self.parts: list[Part] = []
        self.taken: list[Part] = []
        self.last = False  # the last round: the library's data was taken, what comes now ends the run
        self.looked: list[int] | None = None  # the copy's database when it was looked at
        self.placed = False  # the new database lies on the drive
        self.given_up = bool(x.info.get("given_up"))  # changes on the copy (also in the run that was cut off)
        self.kept: str | None = x.info.get("kept")  # the zip they are in, "" when they could not be read
        self.copy_id = x.info.get("copy_id") or secrets.token_hex(8)
        self.not_here: dict[int | str, str] = {}  # what this library cannot read itself: row of the original (or key) -> name
        self.saved: list[str] = []  # originals this library cannot read, but the drive has them whole
        self.odd: list[str] = []  # originals that are not what they were when they were added
        self.aside: list[str] = []  # files in the way that were others than here
        self.fresh: set[str] = set()  # what this run has written
        self.repaired: list[str] = []  # files that were damaged on the drive since the last run
        self.only_there: list[tuple[str, str]] = []  # originals that only the drive has: name, SHA-256
        self.packed: dict[str, tuple[zipfile.ZipInfo, bytes]] = {}  # what the drive's packed data files hold and this library lost
        self.data_files: list[str] = []  # the names of these
        self.own: dict[str, list[str]] = {}  # SHA-256 -> the originals here that should have this content
        self.sizes: set[int] = set()  # of all originals this library ever had: a file of another size is none of them
        self.whole_here: dict[str, bool] = {}  # which of these were read and are right
        self.count = dict.fromkeys(("new", "replaced", "removed", "repaired", "checked"), 0)
        self.bytes = {"written": 0, "checked": 0}
        self.seconds = {"writing": 0.0, "checking": 0.0}
        self.sample: tuple[str, str, int, str] | None = None  # an early file: place, source, size, stamp
        self.since = 0  # bytes since the last look at the samples

    # -------------------------------------------------------------- the whole way

    def go(self, with_: Iterable[str], without: Iterable[str], discard: bool) -> tuple[str, dict[str, Any]]:
        x = self.x
        if x.mode != "new":
            self._look_for_changes(discard)
        self._clear()
        try:
            vcruntime.refresh()  # the DLLs a fresh Windows lacks, from this one
        except OSError as e:
            LOG.warning("runtime/vcruntime could not be completed: %s", e)
        parts = _own_parts(self.live, self.move)
        there = self.target.scan(_tops(parts, (copytarget.peek(x.folder) or ({}, {}))[0]))
        self.chosen = choose(parts, x.info, there, with_, without)
        self._take(parts)
        problem = _too_long(x.folder, self.taken)
        if problem:
            raise CopyError(problem)
        try:
            self.target.prepare()
            if x.mode != "new":  # copy.json lost: nobody knows whether the last run was cut off
                self.target.open(going_on=x.mode == "go_on" or "parts" not in x.info)
            w = work_out(parts, self.chosen, self.target.rows, there, self.drive, self.move)
            if w.lack > 0:
                hint = way_out(w, parts, self.chosen, self.drive)
                raise CopyError(str(hint) if _only_snapshot(w, self.drive) else no_room(self.drive, w, hint))
            self._stop()  # nothing was changed yet: a copy that was fine stays so
        except (CopyError, OSError, winfile.Stopped):
            self.target.undo_prepare()
            raise
        if x.whole:
            self.target.read_again(PROGRAM)
        self._begin()
        for f in _halves(parts, self.target.rows, there):
            self.target.drop(f.rel)
            del there[f.key]
        self._work_in(bool(w.extra))
        if w.need > w.free:  # only after what is no part of the copy any more is gone
            self._remove(self._leaving(self.live, there), "Copying")
        size = db._db_size(db.db_path())  # noqa: SLF001
        self.job.rest = (2 * size, 2 * size) if w.extra else (size, size)  # the time that is left counts the end in
        self._carry("Copying", "Checking")
        self.last = True
        for n in range(ROUNDS):
            if self.move and _adding():
                raise CopyError(ADDING)
            state = self._changes_here()
            with closing(self._snapshot()) as snap:
                self._take(_own_parts(snap, self.move))
                self._carry("Finishing", "Finishing")
                going = self._leaving(snap, self._scan())
                raw, last = self._settle(snap)
            try:
                self._database(raw)
            except (winfile.Stopped, KeyboardInterrupt):
                self.target.drop(DATABASE + PART_END)  # a pause leaves no half: the next run takes a new snapshot
                raise
            if not self.move or self._changes_here() == state:
                break
            if n == ROUNDS - 1:
                raise CopyError("The library here keeps changing (something is being added, processed or described). Let that "
                                "finish or pause it, then go on: everything copied so far is kept.")
        self._remove(going, "Finishing")
        return self._ready(last), self._report()

    def close(self) -> None:
        try:
            self.target.save()
        except sqlite3.Error:
            pass  # the drive is gone: what is not in the list is compared or copied again
        self.target.close()
        self._clear()

    def _scan(self) -> dict[str, File]:
        return self.target.scan(_tops(self.parts, self.target.rows))

    def _work_in(self, there: bool) -> None:
        """The folder for the snapshot and the packs: in this library, or on the drive."""
        self.there = there
        if there:
            self.target.folder_for(WORK)
            self.work = Path(self.target.at(WORK))
        else:
            self.work = _own("work")
            self.work.mkdir(parents=True, exist_ok=True)

    def _clear(self) -> None:
        """Nothing stays in the work folders. What a cut left there goes at the next start."""
        shutil.rmtree(_own("work"), ignore_errors=True)
        try:
            self.target.clear(WORK)
        except (CopyError, OSError):
            pass  # the drive is gone

    def _look_for_changes(self, discard: bool) -> None:
        """This run replaces the copy's database. What is on the copy and not here has to be back, or
        given up on purpose, before that. What nobody can tell counts as something."""
        folder = self.x.folder
        if is_open(folder) or not _gets_free(folder):
            raise CopyError(_open_now(folder))
        self.looked = _db_stamp(folder)
        if _not_looked_at(self.x, self.looked):
            c = _changes(self.live, folder, self.x.info)
            if _asks(c) and not discard:
                raise CopyError(_question(c))
            self.given_up = self.given_up or _asks(c)

    def _take(self, parts: list[Part]) -> None:
        self.parts = parts
        self.taken = [p for p in parts if self.chosen.get(p.id, p.choice) != "off"]
        self.left_out = [p for p in parts if self.chosen.get(p.id, p.choice) == "off"]

    def _files(self) -> Iterator[tuple[str, File]]:
        for p in self.taken:
            if p.id != "database":
                for f in p.files:
                    yield p.id, f

    def _begin(self) -> None:
        """From here on the copy is "unfinished": it does not start until everything is there."""
        info, now = self.x.info, db.now()
        last = info.get("last_source_id")
        self.info = {
            "format": copyinfo.FORMAT, "kind": "move" if self.move else "copy", "state": copyinfo.UNFINISHED,
            "library_id": self.library, "made_at": info.get("made_at") or now, "updated_at": info.get("updated_at") or now,
            "app": __version__, "schema": info.get("schema"), "parts": [p.id for p in self.taken],
            "left_out": [{"id": p.id, "title": p.short or p.title} for p in self.left_out],
            "last_source_id": 0 if last is None and self.x.whole else last,  # None: it was never complete
            "looked": self.looked, "given_up": self.given_up, "kept": self.kept}
        if info.get("copy_id") and not self.move:
            self.info["copy_id"] = info["copy_id"]
        self._write_info()
        if self.x.whole:
            self.job.closed(True)
        if self.x.mode == "new":
            self.target.open(going_on=False)
        self.target.notes.update(library_id=self.library, kind=self.info["kind"])
        self.target.save()
        try:
            copyinfo.remember(self.x.folder)
        except OSError as e:  # this disk is full to the last byte: only a hint is lost
            LOG.warning("the place of the copy cannot be noted: %s", e)

    def _write_info(self) -> None:
        self.target.write("data/copy.json", json.dumps(self.info, ensure_ascii=False, indent=1).encode("utf-8"))

    # -------------------------------------------------------------- files

    def _carry(self, copying: str, checking: str) -> None:
        """Bring every file that is new or changed, then read back whatever was not yet."""
        rows, there, todo = self.target.rows, self._scan(), []
        self.not_here.clear()  # another program may have held it only in the first round
        for part, f in self._files():
            here, old = there.get(f.key), rows.get(f.key)
            if up_to_date(f, old, here):
                continue
            todo.append(_Todo(part, f, here, old))
            if here is None:
                self.target.note(f.key, Row(f.rel, part, f.size, f.stamp))
        self.target.save()  # before the first byte: the list knows what is on its way
        to_check = [r.size for r in rows.values() if r.state == WRITTEN]
        self.job.phase(copying, [t.file.size for t in todo], later=[*to_check, *(t.file.size for t in todo)])
        for t in todo:
            self._copy(t)
        self.target.save()
        check = [(part, f) for part, f in self._files() if f.key in rows and rows[f.key].state == WRITTEN]
        self.job.phase(checking, [rows[f.key].size for _, f in check], self.job.reading)
        for part, f in check:
            self._check(part, f)
        self.target.save()

    def _strange(self, t: _Todo) -> bool:
        """Something lies in the place of this file that has to be looked at first: it is not in the
        list, it was on its way when the last run was cut off, it came while this run went on, or
        it is an original of another size (the library there took a better one)."""
        if t.here is None:
            return self.target.holds(t.file.rel)
        return t.old is None or t.old.state == PLANNED or (t.file.source_id is not None and t.here.size != t.old.size)

    def _copy(self, t: _Todo) -> None:
        f, old = t.file, t.old
        self._stop()
        self.job.at(f.rel)
        start = time.perf_counter()
        got = self._source(t.part, f)
        if got is None:
            return
        src, size, sha = got
        ours = False
        if self._strange(t):
            lies = t.here.rel if t.here else f.rel  # its name may be written another way there
            how, sha = self._compare(f, lies, src, size, sha)
            if how == "same":
                if paths.nfc(lies) != lies:
                    self.target.rename(lies, f.rel)
                self.target.note(f.key, Row(f.rel, t.part, size, f.stamp, sha, CHECKED))
                self.job.done(f.size, size, time.perf_counter() - start)
                return
            ours = how == "half"
            if not ours:
                self.aside.append(self.target.aside(lies))
            elif paths.nfc(lies) != lies:
                self.target.drop(lies)
            self.target.note(f.key, Row(f.rel, t.part, f.size, f.stamp))
        elif old and old.sha and old.good and t.here and t.here.size == old.size:
            if size == old.size and old.sha == (sha or self._sha(src)):  # only its date is new
                self.target.note(f.key, Row(f.rel, t.part, size, f.stamp, old.sha, old.state))
                self.job.done(f.size, size, 0.0)
                return
            if f.source_id is not None and not self._have(old.sha) and not self._quarantined(f.rel, old):
                self.aside.append(self.target.aside(t.here.rel))  # this library has another file now: the drive's may be the last
                self.target.note(f.key, Row(f.rel, t.part, f.size, f.stamp))
        if not self._put(t.part, f, src, size, sha, ours):
            return
        self.fresh.add(f.key)
        if old and old.state != PLANNED and (t.here is None or old.state == DAMAGED):
            self._repaired(f)
        else:
            self.count["replaced" if t.here is not None and old and old.state != PLANNED else "new"] += 1
        took = time.perf_counter() - start
        self.bytes["written"] += size
        self.seconds["writing"] += took
        self.job.done(f.size, size, took)
        self._sample(f, src, size)

    def _source(self, part: str, f: File) -> tuple[str, int, str | None] | None:
        """Where to read a file, its size and, when it is known, its SHA-256. The files that only
        a copy has are made now. None: it cannot be had."""
        if f.make is not None:
            out = self.work / "made"
            try:
                f.make(out)
                if f.rel == SIDECARS:
                    self._with_old_data_files(out)
                return str(out), out.stat().st_size, importer.sha256_file(out)
            except (OSError, sqlite3.Error) as e:
                raise self._making(f, e) from e
        try:
            return f.src, os.stat(f.src).st_size, f.sha
        except OSError as e:
            self._cannot(part, f, e)
            return None

    def _making(self, f: File, e: Exception) -> CopyError:
        """What went wrong with a file that is made for the copy, on the disk where it is made."""
        if self.there:
            return CopyError(explain(e, self.x.folder, f.rel))
        return CopyError(f"This PC could not prepare a file for the copy ({trouble(e)}). Is there room on the library's own disk? Go on "
                         "to try again.")

    def _with_old_data_files(self, out: Path) -> None:
        """Data files that this library has lost since go along again: the drive's packed file may be
        the last place that has them. One that cannot be read is put aside, not replaced, unless it never
        was whole: the first run was cut off while it was written."""
        key = paths.rel_key(SIDECARS)
        row = self.target.rows.get(key)
        with zipfile.ZipFile(out, "a", zipfile.ZIP_DEFLATED) as b:
            have, bad = set(b.namelist()), False
            try:
                there = self.target.sha(SIDECARS)
                bad = there == ""
                if there:
                    with zipfile.ZipFile(self.target.at(SIDECARS)) as a:
                        self.packed.update({i.filename: (i, a.read(i)) for i in a.infolist() if i.filename not in have})
            except (zipfile.BadZipFile, zlib.error, EOFError, ValueError, NotImplementedError):
                bad = True
            except OSError as e:
                raise CopyError(explain(e, self.x.folder, SIDECARS, "read")) from e
            ours = key in self.fresh or (row is not None and row.state == PLANNED)  # written in this run, or cut off in the last one
            if bad and not ours and not self._begun(SIDECARS, str(out)):
                self.aside.append(self.target.aside(SIDECARS))
            self.data_files = [n for n in self.packed if n not in have]
            for n in self.data_files:
                b.writestr(*self.packed[n])

    def _put(self, part: str, f: File, src: str, size: int, sha: str | None, ours: bool = False) -> bool:
        try:
            self.target.put(f, part, src, size, sha, self.job.inside, ours)
            return True
        except OSError as e:
            try:
                self._sha(src)  # is it this side that cannot be read?
            except OSError as mine:
                if f.make is not None:
                    raise self._making(f, mine) from e
                self._cannot(part, f, mine, e)
                return False
            raise CopyError(explain(e, self.x.folder, f.rel)) from e

    def _cannot(self, part: str, f: File, e: OSError, first: OSError | None = None) -> None:
        """A file of this library that cannot be read. An original is left out and named, in a move
        also a file of the user's own; a file that is gone by now is not needed; anything else must
        be there for the copy to run. ``first``: what Windows said to the copier (it has the number)."""
        code = getattr(first, "winerror", None) or getattr(e, "winerror", None)
        users = f.source_id is not None or part == "rest"
        if code in IN_USE and (not users or (self.move and self.last)):
            raise CopyError(f'"{f.rel}" in this library is open in another program. Close that program, then go on.')
        if not users and not isinstance(e, FileNotFoundError):
            why, denied = trouble(first or e), code == 5 or (code is None and isinstance(e, PermissionError))
            raise CopyError(f'"{f.rel}" in this library cannot be read ({why}). ' + (
                "Another program may hold it, often a virus scanner: close it, then go on." if denied
                else "The copy would not work without it. Close the library, double-click Repair Library.bat, then go on."))
        self.job.done(f.size, 0, 0.0)
        there, row = self.target.holds(f.rel), self.target.rows.get(f.key)
        if f.source_id is None and isinstance(e, FileNotFoundError):  # gone here by now
            if there and row is not None and row.state != PLANNED:
                self.target.remove(f.key)
            self.target.note(f.key, None)
            return
        if there and f.sha and self.target.sha(f.rel, self.job.inside) == f.sha:  # the drive has it whole
            self.target.note(f.key, Row(f.rel, part, os.path.getsize(self.target.at(f.rel)), f.stamp, f.sha, CHECKED))
            self.saved.append(f.rel)
            return
        self.not_here[f.source_id or f.key] = f.rel
        if there:
            self.aside.append(self.target.aside(f.rel))  # an older one with this name, or a half: it may be the last
        self.target.note(f.key, None)

    def _sha(self, src: str) -> str:
        """The SHA-256 of a file of this library. ``src`` as Windows takes it: a name may end with a dot."""
        d = hashlib.sha256()
        with open(src, "rb") as f:
            while part := f.read(4 * 1024**2):
                d.update(part)
                self._stop()
        return d.hexdigest()

    def _compare(self, f: File, lies: str, src: str, size: int, sha: str | None) -> tuple[str, str]:
        """A file in the way: the "same" one, a "half" of ours that was cut off (its start, then nothing
        or zeros), or an "other"."""
        sha = sha or self._sha(src)
        self.target.holds(lies)  # a folder cannot be compared
        dst = self.target.at(lies)
        got = self.target.sha(lies, self.job.inside)
        if got == sha and os.path.getsize(dst) == size:
            return "same", sha
        if f.make is not None and f.rel.startswith("data/pack/"):  # nobody else makes such files
            return "half", sha
        # got "": a spot of it cannot be read, so nobody can tell what it is
        return ("half" if got and self._begins(dst, src) else "other"), sha

    def _begins(self, dst: str, src: str) -> bool:
        """Is ``dst`` the beginning of ``src``, then nothing or zeros?"""
        with open(dst, "rb") as a, open(src, "rb") as b:
            cut = False
            while x := a.read(1024**2):
                self._stop()
                y = b.read(len(x))
                if not cut and x != y:
                    n = next((i for i, (p, q) in enumerate(zip(x, y, strict=False)) if p != q), len(y))
                    x, cut = x[n:], True
                if cut and x.strip(b"\0"):
                    return False
        return True

    def _begun(self, rel: str, src: str) -> bool:
        """The same for a file of the copy; no when one of the two cannot be read."""
        try:
            return self._begins(self.target.at(rel), src)
        except OSError:
            return False

    def _check(self, part: str, f: File) -> None:
        """Read a file back from the drive itself. A wrong one is copied once more; if it is wrong
        again the drive cannot be trusted."""
        rows = self.target.rows
        self._stop()
        self.job.at(f.rel)
        start = time.perf_counter()
        for again in (False, True):
            if again:
                LOG.warning("%s came back different from the drive: copied once more", f.rel)
                got = self._source(part, f)
                if got is None or not self._put(part, f, *got):
                    return
            row = rows[f.key]
            there = self.target.sha(row.path, self.job.inside)
            try:
                want = row.sha or self._sha(f.src)
                if there and there != want and f.sha and self._sha(f.src) == there:
                    self.odd.append(f.rel)  # this library's own file is not what it was: the copy is as good as it
                    want = there
            except OSError as e:
                self._cannot(part, f, e)
                return
            if there == want:
                self.target.note(f.key, Row(row.path, part, row.size, row.stamp, want, CHECKED))
                if again and f.key not in self.fresh:
                    self._repaired(f)
                self.count["checked"] += 1
                took = time.perf_counter() - start
                self.bytes["checked"] += row.size
                self.seconds["checking"] += took
                self.job.done(row.size, row.size, took)
                return
        raise CopyError(lying(self.x.folder, f.rel))

    def _repaired(self, f: File) -> None:
        """The drive lost or damaged this file since it was copied."""
        if self.x.whole and f.rel not in MAY_CHANGE:
            self.count["repaired"] += 1
            self.repaired.append(f.rel)

    def _sample(self, f: File, src: str, size: int) -> None:
        """A fake drive takes everything and keeps only what fits its real size. After each GB one
        early file and the last one are read back, so that it shows after minutes, not hours."""
        stamp = copyparts._stamp(os.stat(src))  # noqa: SLF001
        if self.sample is None and f.make is None and size >= 65536:
            self.sample = (f.rel, src, size, stamp)
        self.since += size
        if self.since < LOOK_AGAIN or self.sample is None:
            return
        self.since = 0
        for rel, own, n, was in (self.sample, (f.rel, src, size, stamp)):
            for at in sorted({0, n // 2 // 65536 * 65536, max(0, n - 65536) // 65536 * 65536}):
                with open(own, "rb") as fh:
                    fh.seek(at)
                    data = fh.read(65536)
                if copyparts._stamp(os.stat(own)) != was:  # noqa: SLF001 - changed here meanwhile
                    break
                if winfile.read_at(self.target.at(rel), at, len(data)) != data:
                    raise CopyError(lying(self.x.folder, rel))

    @staticmethod
    def _stop() -> None:
        if jobs.stop_requested():
            raise winfile.Stopped

    # -------------------------------------------------------------- what leaves the copy

    def _know_own(self, conn: sqlite3.Connection) -> None:
        self.own, self.sizes = {}, set()
        for r in conn.execute("SELECT sha256, relpath, size, status FROM source_files WHERE sha256 IS NOT NULL"):
            self.sizes.add(int(r["size"]))
            if r["status"] != "missing":
                self.own.setdefault(str(r["sha256"]), []).append(str(r["relpath"]))

    def _have(self, sha: str | None) -> bool:
        """Has this library a whole file with this content? It is read, not believed: the drive's file
        may be the last good one."""
        if not self.own:
            self._know_own(self.live)
        if sha and sha not in self.whole_here and sha in self.own:
            self.whole_here[sha] = any(self._is(paths.long_path(paths.from_rel("sources", r), always=True), sha) for r in self.own[sha])
        return bool(sha) and self.whole_here.get(sha, False)

    def _is(self, src: str, sha: str) -> bool:
        try:
            return self._sha(src) == sha
        except OSError:
            return False

    def _quarantined(self, rel: str, old: Row) -> bool:
        """Did the import set the file the drive has aside here (a damaged one that was replaced)?"""
        at = paths.data_dir() / "quarantine" / rel.removeprefix("sources/")
        try:
            with os.scandir(paths.long_path(at.parent, always=True)) as it:
                found = [e.path for e in it if e.name.startswith(at.stem) and e.is_file() and e.stat().st_size == old.size]
        except OSError:
            return False
        return any(self._is(p, str(old.sha)) for p in found)

    def _leaving(self, conn: sqlite3.Connection, there: dict[str, File]) -> list[str]:
        """Files on the drive that are no part of the copy any more. An original goes only when
        this library has the same content now; else it may be the last one, and stays."""
        rows, self.only_there = self.target.rows, []
        planned = {f.key for p in self.taken for f in p.files}
        self._know_own(conn)
        going = []
        for key, row in list(rows.items()):
            if key in planned or row.part == "pause" or (row.path == SIDECARS and not self.move):
                continue
            here, original = there.get(key), key.startswith("sources/")
            self._stop()
            self.job.at(row.path)
            self.job.show()
            if row.state == PLANNED and (here is None or not self._half(row, here)):
                self.target.note(key, None)  # nothing, or nobody knows whose: an original is looked at below, anything else stays
            elif not original or row.state == PLANNED or (here is not None and here.size == row.size and self._have(row.sha)):
                going.append(key)
            elif here is not None and here.size == row.size and row.sha:
                self.only_there.append((row.path, row.sha))
            else:
                self.target.note(key, None)  # gone, or another file by now: looked at below
        for key, here in there.items():
            if key.startswith("sources/") and key not in rows and key not in planned:
                self._stop()
                sha = self.target.sha(here.rel, self.job.inside) if here.size in self.sizes else None
                if self._have(sha):
                    self.target.note(key, Row(here.rel, copyinfo.part_of(here.rel[8:]), here.size, "", sha, CHECKED))
                    going.append(key)
                else:
                    self.only_there.append((here.rel, sha or ""))
        return going

    def _half(self, row: Row, here: File) -> bool:
        """Is what lies there surely the beginning (or the whole) of a file this library has? The list
        only says that it was on its way."""
        if row.path.startswith("data/pack/"):
            return True
        own = [paths.from_rel("sources", r) for r in self.own.get(row.stamp, [])] or [paths.root() / row.path]
        return any(self._begun(here.rel, paths.long_path(p, always=True)) for p in own)

    def _remove(self, keys: list[str], phase: str) -> None:
        if keys:
            self.job.phase(phase, [0] * len(keys))
        for key in keys:
            self._stop()
            if key in self.target.rows:
                start = time.perf_counter()
                self.job.at(self.target.rows[key].path)
                self.target.remove(key)
                self.count["removed"] += 1
                self.job.done(0, 0, time.perf_counter() - start)
        self.target.save()

    # -------------------------------------------------------------- the database

    def _changes_here(self) -> int:
        """A number that is another one after any change in this library's database."""
        return int(self.live.execute("PRAGMA data_version").fetchone()[0])

    def _snapshot(self) -> sqlite3.Connection:
        """This library's database as it is now, in a file of the copier's own: here, or on the
        drive when this disk has no room for it (asked again: it may have filled up since)."""
        self._clear()
        size, need = db._db_size(db.db_path()), _snapshot_size()  # noqa: SLF001
        there = snapshot_there() > 0
        if there:  # and the database itself lies beside it before it takes the old one's place
            left = shutil.disk_usage(self.target.base).free - keeps_free(self.drive) - drives.allocated(size, self.drive.block)
            if left < need:
                raise CopyError(_neither(self.drive, need, left))
        self._work_in(there)
        self.job.rest = (size, 2 * size) if there else (size, size)
        self.job.phase("Finishing", [size], self.job.writing if there else self.job.here)
        self.job.at(DATABASE)
        start, live = time.perf_counter(), self.live
        page = int(live.execute("PRAGMA page_size").fetchone()[0])

        def step(_: int, remaining: int, total: int) -> None:
            if not self.job.inside((total - remaining) * page):
                raise winfile.Stopped
        snap = sqlite3.connect(self.work / db.DB_NAME, isolation_level=None)
        try:
            snap.row_factory = sqlite3.Row
            snap.execute("PRAGMA synchronous = OFF")
            snap.execute("PRAGMA cache_size = -200000")  # 200 MB: what `_settle` changes is written once, not page by page
            live.execute("BEGIN")  # holds one moment of the library while the snapshot is written in steps
            try:
                live.execute("SELECT count(*) FROM sqlite_master").fetchone()
                live.backup(snap, pages=STEP, progress=step)
            finally:
                live.execute("COMMIT")
            snap.execute("PRAGMA journal_mode = DELETE")  # one file, nothing beside it
            snap.execute("PRAGMA journal_mode = OFF")  # a snapshot that fails is thrown away
        except BaseException as e:
            snap.close()
            if isinstance(e, sqlite3.Error) and not there:
                raise CopyError(f"The library's database could not be read ({e}). Nothing is lost; go on to try again.") from e
            raise
        self.job.done(size, size, time.perf_counter() - start)
        return snap

    def _settle(self, snap: sqlite3.Connection) -> tuple[bytes, int]:
        """Change the snapshot into the copy's database: what stays at home counts as missing there,
        as an import on the copy would find it. Returns the user data export and the last source row."""
        from . import backup, bringback  # noqa: PLC0415
        from .stages import describe as stage  # noqa: PLC0415

        with db.transaction(snap):
            snap.execute("INSERT OR IGNORE INTO settings_kv (key, value) VALUES (?, ?)", (db.LIBRARY_ID, self.library))
            snap.execute("DELETE FROM settings_kv WHERE key = ?", (handcopy.COPY_ID,))
            snap.execute("CREATE TEMP TABLE gone (id INTEGER PRIMARY KEY)")
            snap.executemany("INSERT INTO gone (id) VALUES (?)", ((i,) for i in self.not_here if isinstance(i, int)))
            if not self.move:
                snap.execute("INSERT INTO settings_kv (key, value) VALUES (?, ?)", (handcopy.COPY_ID, self.copy_id))
                out = {p.id for p in self.left_out}
                snap.executemany("INSERT OR IGNORE INTO gone (id) VALUES (?)", (
                    (r["id"],) for r in snap.execute("SELECT id, relpath, media FROM source_files WHERE root_key = 'sources'").fetchall()
                    if r["media"] == "sidecar" or copyinfo.part_of(r["relpath"]) in out))
                snap.execute("DELETE FROM jobs WHERE status IN ('queued', 'running')")  # planned again there when it can work
                snap.execute("DELETE FROM hash_cache")  # files in the watched folders of this PC
                snap.execute("DELETE FROM settings_kv WHERE key LIKE 'throughput:%' OR key LIKE ?",  # how fast this PC is, and
                             (bringback.KEPT + "%",))  # what this library keeps for its copies
                if not any(p.id == "descriptions" for p in self.taken):
                    snap.execute("INSERT INTO settings_kv (key, value) VALUES (?, '0') ON CONFLICT (key) DO UPDATE SET value = '0'",
                                 (stage.AUTO_KEY,))
            snap.execute("UPDATE source_files SET status = 'missing' WHERE id IN (SELECT id FROM gone)")
            snap.execute("UPDATE items SET source_missing = 1 WHERE source_missing = 0 AND source_file_id IN (SELECT id FROM gone)")
            for rel, sha in self.only_there:  # lost here, but the copy still has it
                key = (paths.rel_key(rel.removeprefix("sources/")), sha)
                snap.execute("UPDATE items SET source_missing = 0 WHERE source_file_id IN (SELECT id FROM source_files WHERE "
                             "relpath_key = ? AND sha256 = ? AND status = 'missing')", key)
                snap.execute("UPDATE source_files SET status = CASE WHEN error IS NULL OR error LIKE 'metadata:%' THEN 'ok' "
                             "ELSE 'broken' END WHERE relpath_key = ? AND sha256 = ? AND status = 'missing'", key)
            snap.execute("DROP TABLE gone")
        bad = db.quick_check(snap)
        if bad != "ok":
            if self.there and db.quick_check(self.live) == "ok":
                raise CopyError(lying(self.x.folder, DATABASE))
            raise CopyError(f"The library's database is damaged ({bad}), so it is not copied. docs\\troubleshooting.md tells what helps.")
        last = int(snap.execute("SELECT coalesce(max(id), 0) FROM source_files").fetchone()[0])
        self.schema = db.user_version(snap)
        return json.dumps(backup.export(snap), ensure_ascii=False, indent=1).encode("utf-8"), last

    def _database(self, raw: bytes) -> None:
        """Put the database, the user data it holds and the state the copy begins with in place,
        all from the same moment. Nothing of the old one goes before it is known to be here or
        kept beside."""
        local, target = self.work / db.DB_NAME, self.target
        size, sha = local.stat().st_size, importer.sha256_file(local)
        self.job.rest = (0, 0)
        for again in (False, True):
            self.job.phase("Finishing", [size], later=[size])
            self.job.at(DATABASE)
            start = time.perf_counter()
            target.bring(DATABASE, str(local), size, self.job.inside)
            self.job.done(size, size, time.perf_counter() - start)
            self.job.phase("Finishing", [size], self.job.reading)
            start = time.perf_counter()
            same = target.sha(DATABASE + PART_END, self.job.inside) == sha
            self.job.done(size, size, time.perf_counter() - start)
            if same:
                break
            if again:
                raise CopyError(lying(self.x.folder, DATABASE))
        self._untouched()
        if (self.x.whole or self.given_up) and not self.placed:
            self._keep_user_data(raw)
        self._loose_thumbs()
        self._stop()
        self._untouched()
        for end in ("-wal", "-shm", "-journal"):  # they belong to the old database
            target.drop(DATABASE + end)
        target.give_name(DATABASE)
        target.drop(dbcheck._note_file().relative_to(paths.root()).as_posix())  # noqa: SLF001 - it speaks of the old one
        target.note(paths.rel_key(DATABASE), Row(DATABASE, "database", size, "", sha, CHECKED))
        for rel in (USERDATA,) if self.move else (BASE, USERDATA):
            target.write(rel, raw)
            target.note(paths.rel_key(rel), Row(rel, "database", len(raw), "", None, CHECKED))
        self.looked, self.placed = _db_stamp(self.x.folder), True
        self.info.update(looked=self.looked, kept=self.kept, **({} if self.move else {"copy_id": self.copy_id}))
        self._write_info()
        self._pause()
        target.save()

    def _untouched(self) -> None:
        """Nobody may have worked on the copy since its changes were looked at."""
        folder = self.x.folder
        if is_open(folder) or not _same_db(_db_stamp(folder), self.looked):
            raise CopyError(f"The library on {on(folder)} was used while it was updated, so its data was not replaced. Close it, then go "
                            "on: what was changed in it is looked at first.")

    def _keep_user_data(self, raw: bytes) -> None:
        """The lists, tags and notes that are on the copy now stay there as a backup zip, unless the
        new database has the same. When its database cannot be read, the export beside it is taken."""
        from . import backup, bringback  # noqa: PLC0415

        folder, old = self.x.folder, None
        try:
            with bringback.reading(folder) as other:
                old = backup.export(other)
        except (bringback.BringBackError, db.DatabaseError, sqlite3.Error, OSError) as e:
            LOG.warning("the copy's old database cannot be read: %s", e)
            try:
                old = json.loads((folder / USERDATA).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        if not isinstance(old, dict):
            self.kept = ""
        elif backup._content(old) != backup._content(json.loads(raw)):  # noqa: SLF001
            out, name, n = io.BytesIO(), f"userdata-{datetime.now():%Y-%m-%d-%H%M%S}", 1
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(backup.MEMBER, json.dumps(old, ensure_ascii=False, indent=1))
            while self.target.holds(f"{ZIPS}/{name}{f'-{n}' if n > 1 else ''}.zip"):
                n += 1
            self.kept = f"{name}{f'-{n}' if n > 1 else ''}.zip"
            self.target.write(f"{ZIPS}/{self.kept}", out.getvalue())
            try:
                backup.rotate(folder / ZIPS, protect=(folder / ZIPS / self.kept,))
            except OSError as e:
                LOG.warning("an older backup on the copy stays: %s", e)

    def _loose_thumbs(self) -> None:
        """Thumbnails the copy made itself: under the new database their numbers mean other pictures."""
        top = self.target.at("data/thumbs")
        for d in os.scandir(top) if os.path.isdir(top) else ():
            if d.name.isdigit() and d.is_dir(follow_symlinks=False):
                self._stop()
                for e in list(os.scandir(d.path)):
                    if re.fullmatch(r"\d+\.(webp|jpg)", e.name):
                        self.target.drop(f"data/thumbs/{d.name}/{e.name}")

    def _pause(self) -> None:
        """Descriptions the user paused here stay paused there."""
        from .stages import describe as stage  # noqa: PLC0415

        f = stage.stop_file()
        rel = f.relative_to(paths.root()).as_posix()
        key = paths.rel_key(rel)
        if f.exists():
            self.target.write(rel, b"")
            self.target.note(key, Row(rel, "pause", 0, "", None, CHECKED))
        elif key in self.target.rows:
            self.target.remove(key)

    # -------------------------------------------------------------- the end

    def _ready(self, last: int) -> str:
        from .doctor import REQUIRED_DIRS  # noqa: PLC0415

        target, folder = self.target, self.x.folder
        self._clear()  # before the copy counts as complete: a cut from here on leaves nothing behind
        for d in REQUIRED_DIRS:
            target.folder_for(d)
        for end in (".damaged", "-journal.damaged"):  # a list that could not be read any more
            target.drop(copytarget.LIST + end)
        if self.move:
            return self._moved()
        self.info.update(state=copyinfo.READY, updated_at=db.now(), schema=self.schema, last_source_id=last)
        for k in ("looked", "given_up", "kept"):  # only for a run that goes on
            del self.info[k]
        self._write_info()
        self.job.closed(False)
        if self.x.whole:
            return f"The copy on {on(folder)} is up to date."
        inside = str(folder)[3:]
        where = (f"open the folder {folder}" if not (self.drive.flash or self.drive.usb)
                 else f'open the folder "{inside}" on it' if inside else "open the drive")
        return f"The copy on {on(folder)} is ready. On any Windows PC, {where} and double-click Start Library.bat."

    def _moved(self) -> str:
        target, folder = self.target, self.x.folder
        copies = [str(p) for p in copyinfo.places() if not paths.same_path(p, folder)]
        if copies:  # so that the library in its new place knows its copies
            target.write(copyinfo._note("places").relative_to(paths.root()).as_posix(),  # noqa: SLF001
                         json.dumps({"folders": copies}, ensure_ascii=False).encode("utf-8"))
        try:
            copyinfo.set_moved(folder, db.now())
        except OSError as e:  # this disk is full to the last byte
            LOG.warning("this library cannot note that it was moved: %s", e)
        target.close()
        # it is the library itself now, not a copy. Its mark goes last: until then it does not open
        for rel in (copytarget.LIST, "data/copy.json"):
            target.drop(rel)
        shortcut_follows(folder)
        names = list(self.not_here.values())
        text = f"The library is in {folder} now. Close this one and open the new one with Start Library.bat there."
        if not names:
            return f"{text} When everything is there, you can delete the old folder yourself."
        return (f"{text} But {_these(names, 'one file', '{} files')} could not be read here and {'is' if len(names) == 1 else 'are'} not "
                f"in the new place: {_listed(names)}. Keep the old folder.")

    def _report(self) -> dict[str, Any]:
        c = self.count
        lines = []
        if self.x.whole:
            did = [f"{n:,} {word}" for word, n in ((w, c[w]) for w in ("new", "replaced", "removed")) if n]
            lines.append(f"Files on the copy: {', '.join(did)}." if did else "The files on the copy were up to date.")
        if self.given_up and self.kept is not None:
            lines.append(f"The lists, tags and notes that were on the copy before are kept there: {ZIPS}/{self.kept}" if self.kept
                         else "The lists, tags and notes that were on the copy before could not be read: there is no backup of them.")
        for names, one, many in (
                ([] if self.move else list(self.not_here.values()),  # a move says it in its main sentence
                 "One original cannot be read in this library and is not on the copy",
                 "{} originals cannot be read in this library and are not on the copy"),
                (self.saved, "One original cannot be read in this library any more; the one on the drive is whole and stays",
                 "{} originals cannot be read in this library any more; the ones on the drive are whole and stay"),
                (self.odd, "One original in this library is not what it was when it was added; it was copied as it is",
                 "{} originals in this library are not what they were when they were added; they were copied as they are"),
                (self.repaired, "One file on the drive was damaged or gone and was copied again",
                 "{} files on the drive were damaged or gone and were copied again"),
                (self.aside, "One file on the drive was another one than here and is kept there as",
                 f'{{}} files on the drive were others than here; they are kept there in the folder "{copytarget.KEPT}"'),
                ([r for r, _ in self.only_there], "One original is only on the drive, not in this library; it stays there",
                 "{} originals are only on the drive, not in this library; they stay there"),
                (self.data_files, "One data file of an original is only on the drive, not in this library; it stays there",
                 "{} data files of originals are only on the drive, not in this library; they stay there")):
            if names:
                lines.append(f"{_these(names, one, many)}: {_listed(names)}")
        return {"lines": lines, "files": c, "bytes": self.bytes, "seconds": {k: round(v, 1) for k, v in self.seconds.items()}}


def _these(names: list[str], one: str, many: str) -> str:
    return one if len(names) == 1 else many.format(f"{len(names):,}")


def _listed(names: list[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3:,} more" if len(names) > 3 else "")


def shortcut_follows(folder: Path) -> None:
    """After a move the desktop shortcut that opened this library opens the new place. A test never
    touches the user's desktop."""
    from . import launcher  # noqa: PLC0415

    if paths.testing():
        return
    try:
        launcher.follow(paths.root(), folder)
    except (OSError, launcher.LauncherError) as e:  # the user can still start it from its folder
        LOG.warning("the desktop shortcut could not follow: %s", e)


# ------------------------------------------------------------------ checking a copy


def verify(folder: Path | str, say: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Read every file of a copy back from the drive and compare it with the list. What is
    damaged or gone is marked, so that the next update copies it again."""
    p = place(folder)
    info = copyinfo.read(p)
    if info is None:
        raise CopyError(f"There is no copy of the library in {p}.")
    if info.get("state") != copyinfo.READY:
        raise CopyError("This copy is not finished. Go on with it: every file is checked at the end.")
    if not (copytarget.peek(p) or ({}, {}))[0]:
        raise CopyError("This copy has no list of its files. Update it: then every file is compared with this library.")
    x, target = Look(p, "update", drives.drive_of(p), info), Target(p)
    lock = _lock()
    lock.acquire()
    job = Job("check", x, say)
    start, damaged, gone = time.monotonic(), [], []

    def so_far() -> str:
        """What was found before the check ended early stays marked, and is told."""
        try:
            target.save()
        except sqlite3.Error:  # the drive is gone
            return ""
        n = len(damaged) + len(gone)
        return f" {f'{n:,} damaged files were' if n > 1 else 'One damaged file was'} found so far: update the copy." if n else ""
    try:
        target.open(going_on=False)
        rows = [(k, r) for k, r in target.rows.items() if r.part not in ("database", "pause") and r.path not in MAY_CHANGE]
        job.phase("Checking", [r.size for _, r in rows], job.reading)
        for key, r in rows:
            if jobs.stop_requested():
                raise winfile.Stopped
            job.at(r.path)
            t = time.perf_counter()
            sha = target.sha(r.path, job.inside)
            job.done(r.size, r.size, time.perf_counter() - t)
            if sha is None or sha != r.sha:
                (gone if sha is None else damaged).append(r.path)
                target.note(key, Row(r.path, r.part, r.size, r.stamp, r.sha, DAMAGED))
        target.save()
        job.at(DATABASE)
        database = _checked_db(p)
    except (winfile.Stopped, KeyboardInterrupt) as e:
        why = "The check was stopped." + so_far()
        job.end("stopped", why)
        raise CopyError(why) from e
    except (CopyError, OSError, sqlite3.Error, db.DatabaseError) as e:
        why = (str(e) if isinstance(e, CopyError) else explain(e, p, job.d["name"], "read")) + so_far()
        job.end("failed", error=why)
        raise CopyError(why) from e
    finally:
        target.close()
        lock.release()
    seconds = time.monotonic() - start
    size, n = sum(r.size for _, r in rows), len(damaged) + len(gone)
    ok = not n and database == "ok"
    bad = [t for k, t in ((len(damaged), "damaged"), (len(gone), "gone")) if k]
    text = (f"All {len(rows):,} files of the copy are as they were copied." if ok
            else "The copy's database is damaged. Update the copy: it gets a new one." if database != "ok"
            else f"One file of the copy is {bad[0]}. Update the copy: it is copied again." if n == 1
            else f"{n:,} files of the copy are {' or '.join(bad)}. Update the copy: they are copied again.")
    job.end("done", text)
    return {"ok": ok, "folder": str(p), "files": len(rows), "bytes": size, "damaged": damaged, "missing": gone, "database": database,
            "seconds": round(seconds, 1), "mb_s": round(size / 1e6 / seconds, 1) if seconds else None, "text": text}


def _checked_db(folder: Path) -> str:
    """"ok", or what is wrong with the copy's database. A read that fails is told as that."""
    if not _lies_there(folder, DATABASE):
        return "it is gone"
    try:
        with closing(db.connect(folder / DATABASE, readonly=True)) as conn:
            return db.quick_check(conn)
    except (sqlite3.Error, db.DatabaseError) as e:
        if dbcheck.is_damage(e.__cause__ or e):
            return str(e)
        raise
