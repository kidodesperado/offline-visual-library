"""A copy of the library that was made by hand: in File Explorer, or by a backup program.

The app marks its own copies (``data/copy.json``, see ``copyinfo``). A folder that was copied
by hand has no mark: it takes itself for the main library, and ``machine.toml`` came along, so
it would take new downloads out of the same folders as the real one. It is noticed when it is
opened at another place than the last time (``data/.last_root``) and

* a library with the same id is still at the old place, or
* it is another PC, or the drive with the old place is not connected: then nobody can tell a
  copy from a move.

Then the app asks once what this folder is. Until the user has answered, the watched folders
are left alone (``waiting``) and no copies are made or brought back (``ANSWER_FIRST``);
everything else works. A folder that was moved on this PC, or a drive that only got another
letter, asks nothing.

A copy keeps a number of its own twice, in ``copy.json`` and in its database (``COPY_ID``).
When the two are no longer the same, somebody copied the main library over it by hand: it is
a new copy then, with nothing changed on it yet.

Call ``look`` before ``relocate.note_root``, which writes the new place down.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from . import copyinfo, db, drives, log, paths

LOG = log.get("vislib.handcopy")
BASE = "copy-base.json"  # in data/userdata: the user data as it came along (``bringback.BASE``)
COPY_ID = "copy.id"  # settings_kv: the ``copy_id`` of copy.json, in the database that belongs to it
ANSWER_FIRST = ('First say what this folder is: answer "Is this folder a copy?" at the top of the page. Until then no copies '
                "are made from it and no changes are brought back into it.")
CHOICES = [
    {"id": "copy", "title": "It's a copy",
     "note": "What you change here can be brought back into the other one. The folders the other one watches are not read from here."},
    {"id": "own", "title": "This is my library now",
     "note": "It works like the other one did, watched folders included. Use only one of the two from now on."},
]


# ------------------------------------------------------------------ data/library-id.txt

def id_file(root: Path | None = None) -> Path:
    """Which library this is, and on which PC and drive it was last opened, as a small file:
    another library can read it without opening this one's database."""
    return (root or paths.root()) / "data" / "library-id.txt"


def _pc() -> str:
    """A short code for this Windows, made from its own random id (no name, no serial number)."""
    try:
        import winreg  # noqa: PLC0415

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            raw = str(winreg.QueryValueEx(k, "MachineGuid")[0])
    except (ImportError, OSError):
        raw = os.environ.get("COMPUTERNAME", "")
    return hashlib.sha256(f"visual-library|{raw}".encode()).hexdigest()[:16]


def _drive(folder: Path | str) -> str:
    """A short code for the drive a folder is on, made from the number the drive got when it was
    formatted: the same under every letter and on every PC. Empty when it cannot be asked."""
    try:
        n = os.stat(paths.long_path(folder)).st_dev & 0xFFFFFFFF  # the rest differs between versions of Windows
    except (OSError, ValueError):
        return ""
    return hashlib.sha256(f"visual-library|drive {n:08x}".encode()).hexdigest()[:16] if n else ""


def _read_id(root: Path | None = None) -> tuple[str, str, str]:
    """(library id, PC, drive); empty where the file says nothing."""
    try:
        words = id_file(root).read_text(encoding="utf-8").split()
    except (OSError, UnicodeDecodeError):
        words = []
    return tuple((*words, "", "", "")[:3])  # type: ignore[return-value]


def _write(f: Path, text: str) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, f)


def note_id(conn: sqlite3.Connection) -> bool:
    """Keep the file right (server start, after ``look``). True: the library was on another PC
    before. A drive that cannot be written to is no error here."""
    now, was = (db.library_id(conn), _pc(), _drive(paths.root())), _read_id()
    if was != now:
        try:
            _write(id_file(), "\n".join(now) + "\n")
        except OSError as e:
            LOG.warning("library-id.txt cannot be written: %s", e)
    return bool(was[1]) and was[1] != now[1]


# ------------------------------------------------------------------ is there a question?

def _question_file() -> Path:
    return paths.cache_dir() / "copy-question.json"  # names a folder of a PC: never into the database


def question() -> dict[str, Any] | None:
    """What is known about the library this folder may be a copy of, while the user has not said
    what it is: ``from`` (its folder), ``there`` (it is still there), ``away`` (its drive is not
    connected; neither: another PC). None when there is nothing to ask."""
    if copyinfo.is_copy():
        return None
    try:
        d = json.loads(_question_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("from") else None


def _at(place: str) -> drives.Drive | None:
    """The drive of a place where the library was, when it can be looked at now. (A server that
    is switched off would hold up the start.)"""
    d = drives.drive_of(place)
    return d if d is not None and d.kind != "network" and not d.problem else None


def _new_question() -> dict[str, Any] | None:
    last, here = paths.read_last_root() or "", str(paths.root())
    last += "\\" if re.fullmatch("[A-Za-z]:", last) else ""  # it was at the top of a drive
    ours, pc, drive = _read_id()
    if not ours or not os.path.isabs(last) or copyinfo.is_copy():
        return None
    other_pc, other_drive = bool(pc) and pc != _pc(), bool(drive) and drive != _drive(here)
    asked = {"from": last, "there": False, "away": False, "pc": pc, "drive": drive}
    if paths.same_path(last, here):  # another PC can have the same folder
        return asked if other_pc and other_drive else None
    d = _at(last)
    if d is not None:
        if paths.same_real_path(last, here):
            return None  # the same folder, reached another way
        if _read_id(Path(last))[0] == ours:
            if copyinfo.read(Path(last)) is None:
                return {**asked, "there": True}
            return None  # a copy the app made, now on the letter this drive had
    if other_pc:  # the same drive with another letter?
        return None if paths.same_path(last[1:], here[1:]) and not other_drive else asked
    if other_drive and (d is None or _drive(d.root) != drive):
        return {**asked, "away": True}
    return None  # moved on this PC


def _still(asked: dict[str, Any]) -> dict[str, Any] | None:
    """An open question at a later start: are its words still true, and is it still one? Moved the
    usual way (copied, tried out, the old folder deleted) it is none any more."""
    last, pc, drive = str(asked["from"]), asked.get("pc"), asked.get("drive")
    if not pc or paths.same_path(last, paths.root()):
        return asked
    if pc != _pc():
        return {**asked, "there": False, "away": False}
    d = _at(last)
    if d is not None and _read_id(Path(last))[0] == _read_id()[0] and copyinfo.read(Path(last)) is None:
        return {**asked, "there": True, "away": False}
    if d is None or not drive or _drive(d.root) != drive:
        return {**asked, "there": False, "away": True}
    return None


def look(conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    """Is this a folder that was copied by hand? Returns what ``question`` returns. Costs some
    small files where the library was opened before. The first time it also keeps the user data
    as it came along, before anything can be changed here: with it, changes can be brought back."""
    if copyinfo.is_copy():
        _copied_over()
        return None
    was = question()
    asked = _new_question() if was is None else _still(was)
    if asked is None:
        if was is not None:
            LOG.info("the library in %s is gone: this folder is the library now", was["from"])
            _forget(str(was["from"]))
        return None
    if was is None:
        LOG.info("this folder may be a copy of the library in %s", asked["from"])
        _base().unlink(missing_ok=True)  # one that came along says nothing about this folder
        n = _newest(conn)
        asked |= {} if n is None else {"last_source_id": n}
    if asked != was:
        _write(_question_file(), json.dumps(asked, ensure_ascii=False))
    _keep_base(conn)
    return asked


def _forget(last: str) -> None:
    """The question is over, and this is the library itself: the desktop shortcut follows it."""
    from . import opening  # noqa: PLC0415  (it calls this module)

    for f in (_question_file(), _base()):
        f.unlink(missing_ok=True)
    opening.shortcut_follows(last)


def _newest(conn: sqlite3.Connection | None) -> int | None:
    """The number of the newest original: what is added from now on has a higher one."""
    try:
        c = db.connect(readonly=True) if conn is None else conn
        try:
            return int(c.execute("SELECT coalesce(max(id), 0) FROM source_files").fetchone()[0])
        finally:
            if conn is None:
                c.close()
    except (sqlite3.Error, db.DatabaseError, OSError) as e:
        LOG.warning("the newest original could not be asked for: %s", e)
        return None


def _base() -> Path:
    return paths.data_dir() / "userdata" / BASE


def _keep_base(conn: sqlite3.Connection | None) -> None:
    from . import backup  # noqa: PLC0415

    if _base().is_file() or not db.db_path().is_file():
        return
    try:
        c = db.connect(readonly=True) if conn is None else conn
        try:
            _write(_base(), json.dumps(backup.export(c), ensure_ascii=False, indent=1))
        finally:
            if conn is None:
                c.close()
    except (sqlite3.Error, db.DatabaseError, OSError) as e:  # an older database: the next start brings it up to date first
        LOG.warning("the state of this copy could not be kept yet: %s", e)


# ------------------------------------------------------------------ what the user sees

def public() -> dict[str, Any] | None:
    """The question as the page asks it, or None."""
    q = question()
    if q is None:
        return None
    text = (f"This library was opened in {q['from']} before, and that one is still there. Is this folder a copy of it?"
            if q.get("there") else
            f"This library was last opened in {q['from']}, on a drive that is not connected now. Is this folder a copy of it, or "
            "did you move it here?" if q.get("away") else
            f"This library was last opened on another PC, in {q['from']}. Is this folder a copy of it, or did you move it here?")
    return {"what": "is_it_a_copy", "text": text, "choices": CHOICES}


def waiting() -> str | None:
    """Why the watched folders are left alone at the moment, for the user, or None."""
    q = question()
    if q is not None:
        where = "" if q.get("there") else ", on a drive that is not connected now" if q.get("away") else " on another PC"
        return (f"This folder may be a copy of the library in {q['from']}{where}. "
                "Open it with Start Library.bat and say what it is. Until then no new files are taken from the watched folders.")
    moved = copyinfo.moved()
    if moved is not None:
        return (f"This library was moved to {moved['to']}. Open it there. To go on here instead, "
                "open it with Start Library.bat and choose that.")
    return None


def _stop_watching() -> None:
    """The folders the other library watches are its business: machine.toml came along, and this
    copy must not take their new files."""
    from . import config, watchedit  # noqa: PLC0415

    try:
        for f in watchedit.listing()["folders"]:
            watchedit.remove(f["id"])
        done = not config.watch_folders()
    except (watchedit.WatchError, config.ConfigError) as e:
        LOG.warning("machine.toml cannot be changed (%s): it is put aside", e)
        done = False
    if not done:
        f = paths.root() / watchedit.FILE
        os.replace(f, f.with_name(f"{watchedit.FILE}.from-the-other-library"))


def answer(conn: sqlite3.Connection, choice: str) -> str:
    """The user has said what this folder is. Returns the folder the library was in before.
    ValueError (a sentence) when nothing was asked."""
    if choice not in ("copy", "own"):
        raise ValueError("Choose one of the two answers.")
    asked = question()
    if asked is None:
        raise ValueError("This was answered already.")
    if choice == "own":
        _forget(str(asked["from"]))
        return str(asked["from"])
    _stop_watching()
    _keep_base(conn)
    # what was added before the answer was added here: not known for a question from before
    _write_info(conn, {"library_id": db.library_id(conn)}, asked.get("last_source_id"))
    _question_file().unlink(missing_ok=True)
    return str(asked["from"])


def _write_info(conn: sqlite3.Connection, d: dict[str, Any], newest: int | None) -> None:
    """The number of a copy made by hand, in its database, then ``copy.json``: cut off in between,
    it is done again."""
    now, copy_id = db.now(), secrets.token_hex(8)
    conn.execute("INSERT INTO settings_kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                 (COPY_ID, copy_id))
    d = {**d, "format": copyinfo.FORMAT, "kind": "copy", "state": copyinfo.READY, "by_hand": True, "copy_id": copy_id,
         "made_at": now, "updated_at": now, "left_out": [], "last_source_id": newest}
    _write(copyinfo.path(), json.dumps({k: v for k, v in d.items() if v is not None}, ensure_ascii=False, indent=1))


def replaced(info: dict[str, Any], conn: sqlite3.Connection) -> bool:
    """Is the database (``conn``) another one than ``copy.json`` (``info``) was written for?"""
    if not info.get("copy_id"):
        return False  # made before copies had a number
    r = conn.execute("SELECT value FROM settings_kv WHERE key = ?", (COPY_ID,)).fetchone()
    return r is None or r[0] != info["copy_id"]


def _copied_over() -> None:
    """The main library was copied over this copy in File Explorer ("Replace the files"): its
    database and machine.toml came along, copy.json and the base stayed. Begin anew with them."""
    d = copyinfo.read() or {}
    if d.get("state") != copyinfo.READY or not d.get("copy_id") or not db.db_path().is_file():
        return
    try:
        with closing(db.connect(readonly=True)) as c:
            if not replaced(d, c):
                return
        LOG.info("the main library was copied over this copy by hand")
        _stop_watching()
        with closing(db.open_db()) as c:
            _base().unlink(missing_ok=True)
            _keep_base(c)
            _write_info(c, d, _newest(c))
    except (sqlite3.Error, db.DatabaseError, OSError) as e:
        LOG.warning("this copy was copied over by hand, and that could not be noted yet: %s", e)


def become_main() -> None:
    """The main library is gone, and this copy takes its place: restored from it after a disk broke,
    or "It's a copy" was the wrong answer. Also for a copy whose last update was cut off. ValueError
    (a sentence) when that cannot be."""
    from . import copytarget  # noqa: PLC0415

    d = copyinfo.read()
    if d is None:
        raise ValueError("This is the main library already.")
    if not db.db_path().is_file():
        raise ValueError("This copy was never finished: it holds no data of the library yet.")
    with closing(db.open_db()) as c:
        c.execute("DELETE FROM settings_kv WHERE key = ?", (COPY_ID,))
    for f in (paths.root() / copytarget.LIST, _base(), copyinfo.path()):
        f.unlink(missing_ok=True)
    LOG.info("this copy is the main library now")
