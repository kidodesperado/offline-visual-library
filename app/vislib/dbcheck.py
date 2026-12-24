"""Is the database still whole?

A drive that is pulled out while the library is open can lose what was just written, and a
folder that is copied by hand while the library is open can get a database from two different
moments. SQLite repairs the usual case by itself; for the rest the server looks once, in the
background, at the starts where it could have happened: the last run did not end properly, or
the library is at a new place. A look that the end of the app cuts off is done at the next start.
What it finds is kept until a later look finds nothing wrong.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from typing import Any

from . import copyinfo, db, handcopy, log, paths

LOG = log.get("vislib.dbcheck")
DELAY_S = 20.0  # the first pictures on the screen come first: a check reads the whole file
AGAIN_S = 5.0  # a drive that lost contact for a moment (the laptop slept) is asked again after this


def _note_file() -> Any:
    return paths.cache_dir() / "db-damaged.json"


def _due_file() -> Any:
    return paths.cache_dir() / "db-check-due.json"  # why a look is wanted that is not done yet


def _read(f: Any) -> dict[str, Any] | None:
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _write(f: Any, d: dict[str, Any]) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d), encoding="utf-8")


def damage() -> str | None:
    """What the last look found wrong, or None."""
    d = _read(_note_file())
    return None if d is None else str(d.get("found") or "damaged")


def reason(new_place: bool = False) -> str | None:
    """Why this start needs a look, or None. Ask before the database is opened: opening and
    closing it clears up the file that tells that the last run was cut off, so the reason is
    kept until the look is done."""
    if not db.db_path().is_file():
        return None
    if damage():
        return "the last look found damage"
    why = "the library is at a new place" if new_place else None
    try:
        if not why and os.path.getsize(paths.long_path(db.db_path()) + "-wal") > 0:
            why = "the last run did not end properly"
    except OSError:
        pass
    if why is None:
        return (_read(_due_file()) or {}).get("why")
    try:
        _write(_due_file(), {"why": why, "at": db.now()})
    except OSError as e:
        LOG.warning("the database check could not be noted: %s", e)
    return why


def is_damage(e: BaseException) -> bool:
    """Is this SQLite's word for a damaged file? A lock, a drive that is gone and our own mistakes
    have classes of their own."""
    return type(e) is sqlite3.DatabaseError or (isinstance(e, sqlite3.Error) and "malformed" in str(e))


def kind_of(e: BaseException) -> str:
    """Damage of the user's data, or only of the index for searching words, which is made from it?"""
    return "search" if getattr(e, "sqlite_errorcode", 0) == sqlite3.SQLITE_CORRUPT_VTAB else "data"


def _read_through(stopped: threading.Event) -> tuple[str, str]:
    """("ok", "") or what is wrong, and its kind: "data", "search" (kind_of), or "drive": it does
    not give a part of the file. A database that cannot be read at the moment (locked, the drive
    is gone, the app closes) raises OSError: that says nothing about damage."""
    try:
        conn = db.connect(readonly=True)
        try:
            conn.set_progress_handler(stopped.is_set, 1000)
            rows = [str(r[0]) for r in conn.execute("PRAGMA quick_check")]
        finally:
            conn.close()
    except sqlite3.Error as e:
        if is_damage(e):
            return str(e), kind_of(e)  # "file is not a database", "database disk image is malformed"
        if getattr(e, "sqlite_errorcode", 0) & 255 == sqlite3.SQLITE_IOERR:
            return str(e), "drive"
        raise OSError(str(e)) from e
    if rows == ["ok"]:
        return "ok", ""
    if any(int(n) & 255 == sqlite3.SQLITE_IOERR for n in re.findall(r"error code=(\d+)", " ".join(rows))):
        return "; ".join(rows[:5]), "drive"
    return "; ".join(rows[:5]), "search" if all("texts_fts" in r for r in rows) else "data"


def examine() -> tuple[str, str]:
    """Read all of it now: ("ok", "") or what is wrong and its kind. OSError: not possible at the moment."""
    return _read_through(threading.Event())


def known() -> tuple[str, str]:
    """The same from the last look, without reading the database."""
    d = _read(_note_file())
    return ("ok", "") if d is None else (str(d.get("found") or "damaged"), str(d.get("kind") or "data"))


def mend_search() -> str:
    """Make the index for searching words new. It is made from the texts in the database, so nothing
    is lost. Returns what a look finds afterwards ("ok")."""
    conn = db.open_db()
    try:
        conn.execute("INSERT INTO texts_fts (texts_fts) VALUES ('rebuild')")
    finally:
        conn.close()
    return look()


def look(stopped: threading.Event | None = None) -> str:
    """"ok", or what is wrong with the database (kept for ``public``). Only reads it.
    ``stopped``: the app closes, and the look ends at once."""
    stopped = stopped or threading.Event()
    found, kind = _read_through(stopped)
    if kind == "drive":  # for good, or only while the laptop slept?
        stopped.wait(AGAIN_S)
        found, kind = _read_through(stopped)
    _note_file().unlink(missing_ok=True)  # what this look says counts, not an older one
    if kind:
        remember(found, kind)
    _due_file().unlink(missing_ok=True)
    return found


def remember(found: str, kind: str = "data") -> None:
    """Keep what was found, also when it shows while the library is used."""
    LOG.error("the database is damaged (%s): %s", kind, found)
    if kind == "data" or damage() is None:  # never hides something worse that is known
        _write(_note_file(), {"found": found[:500], "kind": kind, "at": db.now()})


def start(why: str | None, stopped: threading.Event, delay: float = DELAY_S) -> threading.Thread | None:
    """The look in the background, when there is a reason for it."""
    if not why:
        return None

    def run() -> None:
        if stopped.wait(delay):
            return
        try:
            LOG.info("database check (%s): %s", why, look(stopped))
        except (OSError, db.DatabaseError) as e:
            LOG.warning("database check (%s) was not possible, the next start does it: %s", why, e)

    t = threading.Thread(target=run, name="vl-db-check", daemon=True)
    t.start()
    return t


def text() -> str:
    """What the user reads when the database is damaged."""
    kind = (_read(_note_file()) or {}).get("kind")
    if kind == "search":
        return ("The index for searching words is damaged, so a search can fail or miss pictures. Your pictures, lists, tags and notes are fine. "
                + ("The index is made new when this copy is updated from the main library." if copyinfo.is_copy() else
                   "Close the library and double-click Repair Library.bat: it makes the index new."))
    if kind == "drive":
        return ("A part of the library's data cannot be read from this drive. The drive may be failing. "
                + ("Your main library is not affected. Make a new copy there, on another drive." if copyinfo.is_copy() else
                   "Make a copy of the library on another drive soon (Tools, Copy to a drive)."))
    asked = handcopy.question() or handcopy._new_question()  # noqa: SLF001 - at a start the question comes later
    if asked is not None:
        return ("The data in this folder is damaged. That happens when a folder is copied while the library is open. Close the library "
                f"it was copied from ({asked['from']}), then copy the folder again, best with \u201cCopy to a drive\u201d in its Tools menu."
                + ("" if asked.get("there") else " If this folder was moved here and is no copy, please don't change anything here: "
                                                 "docs\\troubleshooting.md tells what helps."))
    cause = "This usually happens when a drive is unplugged while the library is open."
    if copyinfo.is_copy():
        return (f"The data of this copy is damaged. {cause} Your main library is not affected. Plug the drive into the "
                "PC with the main library and make the copy again there.")
    return (f"The library's data is damaged. {cause} Your original files are not affected, and your lists, tags and "
            "notes are saved in the backups. Please don't change anything here now: docs\\troubleshooting.md tells how to get it all back.")


def public() -> dict[str, Any] | None:
    """The message for the page, or None while nothing is wrong."""
    d = _read(_note_file())
    return None if d is None else {"id": "search" if d.get("kind") == "search" else "damaged", "text": text(), "action": None}
