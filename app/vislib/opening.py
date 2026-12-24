"""Before the library opens: may it be opened in this place, and on which
port? What stands in the way is told in plain words in the start window, before anything else
is tried: a drive that cannot be written to would only end in a list of strange errors.
"""

from __future__ import annotations

import errno
import os
import secrets
import shutil
import socket
import sqlite3
import threading
from collections.abc import Callable
from typing import Any

from . import copyinfo, db, diskuse, drives, handcopy, log, paths, relocate
from .trouble import trouble

ROOM = 200 * 1024**2  # bytes: the database, its journal and the log need some room to be opened at all
MORE_PORTS = 20
WRITE_PROTECTED = (19, 6009)  # ERROR_WRITE_PROTECT, ERROR_FILE_READ_ONLY
FULL = (39, 112)  # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL
CLOSE_WAIT_S = 4.5  # Windows waits five seconds for a program whose window is closed
LOOK_S = 1.0  # how often the server looks whether the library's folder is still there
GONE_AFTER = 5  # so many times it was not: the drive was pulled out (less is a hiccup)
GONE = "The library's drive is not there any more. Plug it in again, then double-click Start Library.bat."
_KEPT: list[Any] = []


def _cannot_write() -> OSError | None:
    """Try it: marks and rights say too little about a stick, a card or a protected folder."""
    d = paths.data_dir()
    f = paths.long_path(d / f".write-test-{secrets.token_hex(4)}")
    try:
        os.makedirs(paths.long_path(d), exist_ok=True)
        with open(f, "xb") as fh:
            fh.write(b"1")
        os.remove(f)
    except OSError as e:
        return e
    return None


def refusal() -> str | None:
    """Why the library cannot be opened here, with what to do about it; None when it can."""
    why = copyinfo.why_not_open()
    if why:
        return why
    root = paths.root()
    drive = drives.drive_of(root)
    if drive is not None and drive.kind == "network":  # also behind a letter that Windows gave to it
        return ("This folder is on a network drive. The library's database does not work safely there: two PCs could open it "
                "at the same time and damage your lists and tags. Copy the folder to a drive of this PC, or to a USB drive, "
                "and start it there.")
    e = _cannot_write()
    if e is not None and getattr(e, "winerror", None) not in FULL and e.errno != errno.ENOSPC:
        if getattr(e, "winerror", None) in WRITE_PROTECTED or e.errno == errno.EROFS:
            return ("This drive is write-protected, and the library has to write to its own folder. Switch the protection "
                    "off (some sticks and memory cards have a small switch), or copy the library to another drive.")
        if isinstance(e, PermissionError):
            return (f"Windows does not let the library write to its own folder ({root}). Move the folder to a place of "
                    "your own, for example into your Documents, and start it there.")
        return f"The library cannot write to its own folder ({root}): {trouble(e)}. Is the drive still plugged in?"
    try:
        free = shutil.disk_usage(paths.long_path(root)).free
    except OSError:
        free = None
    if e is not None or (free is not None and free < ROOM):
        have = f" ({diskuse.words(free)} free)" if free is not None else ""
        return (f"{root.drive or 'The drive'} is full{have}. The library needs at least {diskuse.words(ROOM)} to open. "
                "Free some space on this drive, then start it again.")
    return None


def take_port(host: str, wanted: int, only: bool = False) -> socket.socket | None:
    """``wanted``, or the next free one: another library (the main one while a copy is opened)
    may have it. ``only``: that one or none. The socket keeps it from now on: until the server is
    ready some seconds can go by, and another library may start meanwhile."""
    for port in range(wanted, (wanted if only else min(wanted + MORE_PORTS, 65535)) + 1):
        sock = socket.socket()
        try:
            sock.bind((host, port))
            return sock
        except OSError:
            sock.close()
    return None


def new_place() -> bool:
    """Was the library opened in another folder the last time? (Ask before ``arrived``.) The same
    drive with another letter is no other place."""
    last, here = paths.read_last_root(), str(paths.root())
    if last is None or paths.same_path(last, here):
        return False
    drive = handcopy._read_id()[2]  # noqa: SLF001 - which drive it was, whatever its letter is
    return not (drive and paths.same_path(last[1:], here[1:]) and drive == handcopy._drive(here))  # noqa: SLF001


def _volume() -> int | None:
    """The drive the library's folder is on now; None when the folder is not there."""
    try:
        return os.stat(paths.long_path(paths.root() / "library.toml")).st_dev
    except (OSError, paths.PathError):  # the root is looked for on every call
        return None


def folder_there() -> bool:
    return _volume() is not None


def watch_folder(gone: threading.Event, stop: Callable[[], None], ended: threading.Event) -> threading.Thread:
    """The stick is pulled out, and the program lives on in memory: ``gone`` is set (every request
    is answered with GONE), and after some seconds the program ends itself. Then the page says that
    the library is gone, and nothing is written to another stick that gets the same letter."""
    home = _volume()

    def look() -> None:
        missed = 0
        while missed < GONE_AFTER:
            if ended.wait(LOOK_S):
                return
            missed = 0 if _volume() == home else missed + 1
            (gone.set if missed else gone.clear)()
        log.get("vislib.opening").error("the library's drive is gone: the library ends itself")
        stop()

    t = threading.Thread(target=look, name="vl-folder", daemon=True)
    t.start()
    return t


def arrived() -> None:
    """The library is open here: ask whether this folder is a copy made by hand, note where it is
    now, and let the desktop shortcut follow when the library has moved. None of it may stop the
    start."""
    last = None
    try:
        last = relocate.note_root()
        conn = db.connect()
        try:
            if handcopy.note_id(conn):  # how long things take was measured on the other PC
                conn.execute("DELETE FROM settings_kv WHERE key LIKE 'throughput:%'")
        finally:
            conn.close()
    except (OSError, sqlite3.Error, db.DatabaseError) as e:
        log.get("vislib.opening").warning("the new place could not be noted: %s", e)
    if last is not None and handcopy.question() is None:
        shortcut_follows(last)


def shortcut_follows(last: str) -> threading.Thread | None:
    """The library was moved here from ``last``: the desktop shortcut follows, in the background
    (reading it takes Windows about a second). A copy leaves it to the main library, and a test
    leaves the user's desktop alone."""
    if copyinfo.is_copy() or paths.testing():
        return None
    t = threading.Thread(target=_follow, args=(last,), name="vl-shortcut", daemon=True)
    t.start()
    return t


def _follow(last: str) -> None:
    from . import launcher  # noqa: PLC0415

    try:
        if launcher.follow(last):
            log.get("vislib.opening").info("the desktop shortcut opens the library at its new place now")
    except (OSError, launcher.LauncherError) as e:
        log.get("vislib.opening").warning("the desktop shortcut could not follow: %s", e)


def _window_event(event: int, stop: Callable[[], None], ended: threading.Event) -> bool:
    """True: this event was dealt with. Windows ends the process when it returns, or by force about
    five seconds after the event."""
    if event not in (2, 5, 6):  # CTRL_CLOSE; CTRL_LOGOFF and CTRL_SHUTDOWN, where Windows sends them
        return False
    stop()
    ended.wait(CLOSE_WAIT_S)
    return True


def when_the_window_closes(stop: Callable[[], None], ended: threading.Event) -> None:
    """The start window is closed with its X: ``stop`` the server and give it the time Windows
    allows, so that the database is closed properly. Signing out and shutting down come here only in
    programs without anything of Windows' own windows in them, and ours loads some: after those two
    the next start looks at the database (``dbcheck``)."""
    if os.name != "nt":
        return
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    handler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(lambda e: _window_event(e, stop, ended))
    _KEPT.append(handler)  # Windows may call it until the very end of this process
    ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(handler, True)


def leave() -> None:
    """The library closes: put everything into the one database file, so that the folder can be
    copied or the drive unplugged with nothing left beside it."""
    try:
        conn = db.connect()
        try:
            db.checkpoint(conn)
        finally:
            conn.close()
    except (OSError, sqlite3.Error, db.DatabaseError) as e:
        log.get("vislib.opening").warning("the database could not be tidied up on closing: %s", e)
