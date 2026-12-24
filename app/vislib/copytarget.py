"""The drive's side of a copy: what is written there is written here.

* Every path is worked out below one folder. One that would lead out of it, also through a
  link, is refused.
* ``data/copy-files.db`` on the drive lists every file the copier wrote or is about to write:
  size, SHA-256 and how far it is. A file that is not in the list is never overwritten or
  deleted; when it is in the way it moves to the folder "kept files".
* A big file, and one that replaces another, is written as ``<name>.vlpart`` and gets its name
  when it is complete. A small new one is written in place: the list says it is on its way.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sqlite3
import stat
import time
from collections.abc import Callable, Collection
from dataclasses import astuple, dataclass
from pathlib import Path

from . import copyparts, drives, log, paths, winfile
from .copyparts import File
from .dbcheck import is_damage
from .inbox import trouble

LIST = "data/copy-files.db"
KEPT = "kept files"
PART_END = ".vlpart"
WHOLE = 8 * 1024**2  # from this size on a file gets its name only when it is complete
SAVE_S = 2.0  # the list is saved this often (less often where that is slow): not for each file
RECHECK_S = 60.0  # what was checked in the last minute before a cut is checked again
PLANNED, WRITTEN, CHECKED, DAMAGED = "planned", "written", "checked", "damaged"  # damaged: `verify` found it so
OWN = ("data/cache", "data/logs", "data/thumbs", KEPT)  # made by a library that runs there, or put aside
# Windows errors of a drive that was taken out or has a loose contact, of one that is failing, of a
# spot on it that cannot be read (written again, the file lies elsewhere), of a file in use
GONE = (3, 15, 21, 22, 31, 55, 121, 433, 1006, 1110, 1112, 1117, 1164, 1167, 1460, 1617)
FAILING = (23, 25, 27, 29, 30, 483, 1127, 1392, 1393)
UNREADABLE = (23, 27, 30, 1117, 1392)
IN_USE = (32, 33)
IN_A_ROW = 20  # so many unreadable files one after the other: the drive is dying, not one spot of it
SCHEMA = """
CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, path TEXT NOT NULL, part TEXT NOT NULL, size INTEGER NOT NULL,
    stamp TEXT NOT NULL, sha256 TEXT, state TEXT NOT NULL, at REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS notes (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
"""
COLUMNS = "SELECT key, path, part, size, stamp, sha256, state, at FROM files"


class CopyError(RuntimeError):
    """Why the copy cannot be made or go on; the app shows the text as it is."""


@dataclass
class Row:
    path: str
    part: str
    size: int
    stamp: str
    sha: str | None = None
    state: str = PLANNED
    at: float = 0.0

    @property
    def good(self) -> bool:
        """The whole file is there, as far as anybody knows."""
        return self.state in (WRITTEN, CHECKED)


def on(folder: Path) -> str:
    """How the user knows the place: "E:"."""
    return folder.drive if len(folder.drive) == 2 else str(folder)


def explain(e: BaseException, folder: Path, name: str = "", doing: str = "written") -> str:
    """What Windows reported while a file was written on the drive (or "read"), in one sentence
    with what to do."""
    code, what = getattr(e, "winerror", None) or 0, f'"{name}"' if name else "a file"
    said = str(e) if isinstance(e, sqlite3.Error) else ""
    if not os.path.isdir(folder.anchor or folder):
        return f"{on(folder)} is no longer there. Plug the drive in again and go on: everything copied so far is kept."
    if code in (39, 112) or getattr(e, "errno", None) == errno.ENOSPC or "is full" in str(e):
        return f"{on(folder)} is full. Make room on it, or leave something out, and go on."
    if code == 19:
        return drives.READ_ONLY
    if code in GONE or "disk I/O error" in said or "unable to open" in said:
        return (f"{on(folder)} did not answer while {what} was {doing}. Plug the drive in again, if possible at another "
                "socket, and go on: everything copied so far is kept.")
    if code in FAILING:
        return (f"The drive reports an error at {what}; it may be failing. Let Windows check it (right-click the drive, "
                "Properties, Tools, Check), or use another one.")
    if code in (5, *IN_USE) or (isinstance(e, PermissionError) and not code) or "is locked" in said:
        return (f"Windows does not let {what} be {doing} on {on(folder)}. Another program may hold it, often a virus "
                "scanner: wait a moment and go on.")
    if code in (123, 206):
        return f"{on(folder)} does not take the name {what}."
    return f"{what[0].upper()}{what[1:]} could not be {doing} on {on(folder)} ({trouble(e)}). Go on to try again."


def _patient(do: Callable[[], None]) -> None:
    """A virus scanner may hold a new file for a moment: try again for some seconds."""
    for wait in (0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 0.0):
        try:
            do()
            return
        except PermissionError:
            if not wait:
                raise
            time.sleep(wait)


def _writable(p: str) -> None:
    """Originals carry the read-only mark; Windows does not delete or replace such a file."""
    st = os.lstat(p)
    if not st.st_mode & stat.S_IWRITE:
        os.chmod(p, stat.S_IWRITE)


def _unlink(p: str) -> None:
    def do() -> None:
        _writable(p)
        os.unlink(p)
    try:
        _patient(do)
    except FileNotFoundError:
        pass


def _over(new: str, dst: str) -> None:
    """Give a complete file its name, in place of the one that has it now."""
    def do() -> None:
        if os.path.lexists(dst):
            _writable(dst)
        os.replace(new, dst)
    _patient(do)


def peek(folder: Path) -> tuple[dict[str, Row], dict[str, str]] | None:
    """The list of a copy, only read; None when there is none, or none that can be read."""
    p = paths.long_path(folder / LIST)
    if not os.path.isfile(p):
        return None
    try:
        conn = sqlite3.connect(p, isolation_level=None)
        try:
            conn.execute("PRAGMA query_only = ON")
            return ({r[0]: Row(*r[1:]) for r in conn.execute(COLUMNS)}, dict(conn.execute("SELECT key, value FROM notes")))
        finally:
            conn.close()
    except sqlite3.Error:
        return None


class Target:
    """The folder a copy is made in."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.base = paths.long_path(folder, always=True)
        self.rows: dict[str, Row] = {}
        self.notes: dict[str, str] = {}
        self.made: list[str] = []  # the folders `prepare` had to make, the deepest first
        self._conn: sqlite3.Connection | None = None
        self._changed: set[str] = set()
        self._bad = 0  # unreadable files, one after the other
        self._save_at = time.monotonic() + SAVE_S
        self._folders = {self.base}  # there, and no links

    # -------------------------------------------------------------- places

    def at(self, rel: str) -> str:
        """The full path of a file of the copy."""
        bits = rel.split("/")
        if any(b in ("", ".", "..") or "\\" in b or ":" in b for b in bits):
            raise CopyError(f'The copy cannot hold a file called "{rel}".')
        return os.path.join(self.base, *bits)

    def _folder(self, d: str, make: bool = True) -> None:
        """Make the folder ``d`` of the copy. A link in its way is refused: it leads out of the copy."""
        if d in self._folders:
            return
        self._folder(os.path.dirname(d), make)
        try:
            st = os.lstat(d)
        except FileNotFoundError:
            if not make:
                raise
            os.mkdir(d)
        else:
            if stat.S_ISLNK(st.st_mode) or os.path.isjunction(d):
                raise CopyError(f'"{paths.strip_long_prefix(d)}" is a link to another folder. Remove the link, or choose '
                                "another folder for the copy.")
            if not stat.S_ISDIR(st.st_mode):
                raise CopyError(f'"{paths.strip_long_prefix(d)}" is a file, but the copy needs a folder there. Rename it, then go on.')
        self._folders.add(d)

    def folder_for(self, rel: str) -> None:
        """An empty folder every library has."""
        self._folder(self.at(rel))

    def scan(self, tops: Collection[str]) -> dict[str, File]:
        """Every file that is there, by its key. Only in the folders and files a library has at its
        top (``tops``): at the top of a drive lie other things too, and some nobody may open."""
        def skip(r: str) -> bool:
            return r in OWN or ("/" not in r and paths.nfc(r) not in tops)
        try:
            return {f.key: f for f in copyparts.below("", skip, root=self.folder)}
        except OSError as e:
            at = paths.strip_long_prefix(str(e.filename or ""))
            name = at[len(str(self.folder)):].strip("\\").replace("\\", "/") if at.startswith(str(self.folder)) else ""
            raise CopyError(explain(e, self.folder, name, "read")) from e

    def holds(self, rel: str) -> bool:
        """Does something lie in the place of this file? A folder with its name stops the copy."""
        p = self.at(rel)
        if not os.path.lexists(p):  # nearly always: one look, for exFAT searches the whole folder for a name
            return False
        if os.path.isdir(p):
            raise CopyError(f'"{rel}" is a folder on {on(self.folder)}, but the copy needs a file there. Rename it, then go on.')
        return True

    # -------------------------------------------------------------- the list

    def prepare(self) -> None:
        """Make the folder and try whether the drive takes a file and gives it back."""
        d = self.base
        while not os.path.isdir(d) and os.path.dirname(d) != d:  # the drive itself may be gone by now
            self.made.append(d)
            d = os.path.dirname(d)
        os.makedirs(self.base, exist_ok=True)
        probe, data = os.path.join(self.base, "write-test" + PART_END), os.urandom(65536)
        try:
            with open(probe, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if winfile.read_at(probe, 0, len(data)) != data:
                raise CopyError(lying(self.folder))
        finally:
            _unlink(probe)

    def undo_prepare(self) -> None:
        """Nothing was copied: the folders made for it go again."""
        for d in self.made:
            try:
                os.rmdir(d)
            except OSError:
                return

    def open(self, going_on: bool) -> None:
        """Read the list; a damaged one is put aside and a new one begins (the files that are
        there are compared then). ``going_on``: the last run was cut off."""
        p = self.at(LIST)
        self._folder(os.path.dirname(p))
        try:
            self._read(p)
        except sqlite3.DatabaseError as e:
            self.close()
            if not is_damage(e):  # the drive is gone, or another program holds the file
                raise
            log.get("vislib.copytarget").warning("the list of files on the copy is damaged (%s): a new one begins", e)
            for end in ("", "-journal"):
                if os.path.lexists(p + end):
                    _over(p + end, p + end + ".damaged")
            self._read(p)
        if going_on:
            last = max((r.at for r in self.rows.values()), default=0.0)
            for r in self.rows.values():
                if r.state == CHECKED and r.at >= last - RECHECK_S:
                    r.state = WRITTEN

    def read_again(self, parts: Collection[str]) -> None:
        """The files of these parts are read back in this run, although they were right once."""
        for r in self.rows.values():
            if r.part in parts and r.state == CHECKED:
                r.state = WRITTEN

    def _read(self, p: str) -> None:
        self.rows, self.notes = {}, {}
        self._conn = sqlite3.connect(p, isolation_level=None)
        self._conn.executescript(SCHEMA)
        self.rows = {r[0]: Row(*r[1:]) for r in self._conn.execute(COLUMNS)}
        self.notes = dict(self._conn.execute("SELECT key, value FROM notes"))
        if self._conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("quick_check failed")

    def note(self, key: str, row: Row | None) -> None:
        """Remember (or forget) a file; saved every few seconds."""
        if row is None:
            self.rows.pop(key, None)
        else:
            row.at = time.time()
            self.rows[key] = row
        self._changed.add(key)
        if time.monotonic() > self._save_at:
            self.save()

    def save(self) -> None:
        if self._conn is None:
            return
        start = time.monotonic()
        self._conn.execute("BEGIN IMMEDIATE")
        for key in self._changed:
            row = self.rows.get(key)
            if row is None:
                self._conn.execute("DELETE FROM files WHERE key = ?", (key,))
            else:
                self._conn.execute("INSERT OR REPLACE INTO files (key, path, part, size, stamp, sha256, state, at) "
                                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (key, *astuple(row)))
        self._conn.executemany("INSERT OR REPLACE INTO notes (key, value) VALUES (?, ?)", self.notes.items())
        self._conn.execute("COMMIT")
        self._changed.clear()
        now = time.monotonic()
        self._save_at = now + max(SAVE_S, 20 * (now - start))  # a slow stick: a twentieth of the time at most

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:  # the drive is gone
                pass

    # -------------------------------------------------------------- files

    def put(self, f: File, part: str, src: str, size: int, sha: str | None, progress: Callable[[int], bool], over: bool = False) -> None:
        """Copy one file. Its place must be free, or what lies there known: a file the copier wrote,
        or one that was looked at (``over``)."""
        dst = self.at(f.rel)
        self._folder(os.path.dirname(dst))
        old, there = self.rows.get(f.key), self.holds(f.rel)
        ours = old is not None and old.state != PLANNED
        strange = CopyError(f'"{f.rel}" came onto {on(self.folder)} while the copy was made and is not from this library. Go on: it is '
                            "put aside then.")
        if there and not ours and not over:
            raise strange
        if size >= WHOLE or (there and ours):
            self.bring(f.rel, src, size, progress)
            if not there and self.holds(f.rel):
                raise strange
            self.give_name(f.rel)
        else:
            if there:
                _unlink(dst)  # our own, cut off
            winfile.copy(src, dst, size, progress)
        if f.rel.endswith(".py"):
            self._same_second(src, dst)
        self.note(f.key, Row(f.rel, part, size, f.stamp, sha, WRITTEN))

    @staticmethod
    def _same_second(src: str, dst: str) -> None:
        """Python compiles a file again when its date is another second, slow on a stick. exFAT
        keeps hundredths of a second only, so a date may get rounded up into the next one."""
        ns = os.stat(src).st_mtime_ns
        if os.stat(dst).st_mtime_ns // 10**9 != ns // 10**9:
            os.utime(dst, ns=(ns - ns % 10**9,) * 2)

    def bring(self, rel: str, src: str, size: int, progress: Callable[[int], bool]) -> None:
        """Copy a file next to its place, under the name it has until it is complete."""
        new = self.at(rel + PART_END)
        self._folder(os.path.dirname(new))
        _unlink(new)
        winfile.copy(src, new, size, progress)

    def give_name(self, rel: str) -> None:
        _over(self.at(rel + PART_END), self.at(rel))

    def write(self, rel: str, raw: bytes) -> None:
        """A small file of the copier's own: the whole of it or nothing."""
        dst = self.at(rel)
        self._folder(os.path.dirname(dst))
        with open(dst + PART_END, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if winfile.sha256(dst + PART_END) != hashlib.sha256(raw).hexdigest():
            raise CopyError(lying(self.folder, rel))
        _over(dst + PART_END, dst)

    def sha(self, rel: str, progress: Callable[[int], bool] | None = None) -> str | None:
        """The file's SHA-256 as the drive gives it back; None when it is not there, "" when a spot
        of it cannot be read."""
        try:
            got = winfile.sha256(self.at(rel), progress)
        except FileNotFoundError:
            return None
        except OSError as e:
            self._bad += 1
            if getattr(e, "winerror", None) not in UNREADABLE or self._bad > IN_A_ROW or not os.path.isdir(self.base):
                raise
            return ""
        self._bad = 0
        return got

    def rename(self, old: str, new: str) -> None:
        """A file of the copy gets the name the library knows it by."""
        self._folder(os.path.dirname(self.at(new)))
        _patient(lambda: os.rename(self.at(old), self.at(new)))

    def aside(self, rel: str) -> str:
        """A file in the way that is not from this library moves to "kept files"."""
        stem, ext = os.path.splitext(rel)
        n, to = 1, f"{KEPT}/{rel}"
        while os.path.lexists(self.at(to)):
            n += 1
            to = f"{KEPT}/{stem} ({n}){ext}"
        self._folder(os.path.dirname(self.at(to)))
        _patient(lambda: os.rename(self.at(rel), self.at(to)))
        return to

    def remove(self, key: str) -> None:
        """Delete a file of the list, with the folders that are empty then."""
        row = self.rows[key]
        p = self.at(row.path)
        try:
            self._folder(os.path.dirname(p), make=False)
        except FileNotFoundError:  # its folder is gone, and the file with it
            self.note(key, None)
            return
        _unlink(p)
        _unlink(p + PART_END)
        self.note(key, None)
        self._empty(os.path.dirname(p))

    def drop(self, rel: str) -> None:
        """Delete something a library makes again by itself: a loose thumbnail, a file SQLite
        left beside the database."""
        p = self.at(rel)
        try:
            self._folder(os.path.dirname(p), make=False)
        except FileNotFoundError:
            return
        _unlink(p)

    def clear(self, rel: str) -> None:
        """Delete a folder of the copier's own with all that is in it."""
        p = self.at(rel)
        try:
            self._folder(os.path.dirname(p), make=False)
        except FileNotFoundError:
            return
        for wait in (0.0, 0.2, 0.5, 1.0):  # a virus scanner may still look at a big new file
            time.sleep(wait)
            shutil.rmtree(p, ignore_errors=True)
            if not os.path.lexists(p):
                break
        self._folders.discard(p)

    def _empty(self, d: str) -> None:
        while len(d) > len(self.base):
            try:
                os.rmdir(d)
            except OSError:
                return
            self._folders.discard(d)
            d = os.path.dirname(d)


def lying(folder: Path, name: str = "") -> str:
    return (f"{on(folder)} does not keep what is written to it{f' ({name})' if name else ''}: what comes back is not what "
            "was copied. The drive is damaged, or a fake that is smaller than it says. Use another one.")
