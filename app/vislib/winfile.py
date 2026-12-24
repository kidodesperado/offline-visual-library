"""File work for the copy on a drive that Python's own calls cannot do.

* ``copy``: Windows' own copy (CopyFileExW). It keeps the dates and the read-only mark, is
  fast with big and small files, and can be stopped inside a long one (the half goes). The
  hidden streams some downloads carry ("this file came from the internet") stay behind: exFAT
  has none. A drive that refuses this way of copying gets a plain one.
* ``sha256`` and ``read_at``: read from the drive itself, past Windows' cache. What was just
  written comes back from the cache even when the drive has lost it, so a normal read proves
  nothing about a bad or fake drive.
* ``in_use``: does another program have this file open?
"""

from __future__ import annotations

import hashlib
import mmap
import os
import shutil
import stat
import threading
from collections.abc import Callable
from functools import lru_cache
from typing import Any

CHUNK = 4 * 1024**2
BIG = 64 * 1024**2  # from this size on the copy does not go through the cache either
WATCHED = 4 * 1024**2  # from this size on `progress` is asked while a file is copied
ABORTED = 1235  # ERROR_REQUEST_ABORTED
SKIP_STREAMS = 0x8000  # COPY_FILE_SKIP_ALTERNATE_STREAMS; Windows 10 before 2004 answers ...
UNKNOWN_FLAG = 87  # ... with ERROR_INVALID_PARAMETER
NOT_THIS_WAY = (1, 50, UNKNOWN_FLAG)  # ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED
_BUF = threading.local()


class Stopped(Exception):
    """``progress`` said no: the copy of this file ended, nothing of it is left."""


@lru_cache(maxsize=1)
def _win() -> tuple[Any, Any]:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    big = ctypes.c_longlong
    routine = ctypes.WINFUNCTYPE(w.DWORD, big, big, big, big, w.DWORD, w.DWORD, w.HANDLE, w.HANDLE, w.LPVOID)
    k.CopyFileExW.argtypes = [w.LPCWSTR, w.LPCWSTR, routine, w.LPVOID, w.LPVOID, w.DWORD]
    k.CopyFileExW.restype = w.BOOL
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    k.CreateFileW.restype = w.HANDLE
    k.ReadFile.argtypes = [w.HANDLE, w.LPVOID, w.DWORD, ctypes.POINTER(w.DWORD), w.LPVOID]
    k.ReadFile.restype = w.BOOL
    k.SetFilePointerEx.argtypes = [w.HANDLE, big, w.LPVOID, w.DWORD]
    k.SetFilePointerEx.restype = w.BOOL
    k.CloseHandle.argtypes, k.CloseHandle.restype = [w.HANDLE], w.BOOL
    return k, routine


def _error(path: str) -> OSError:
    import ctypes  # noqa: PLC0415

    e = ctypes.WinError(ctypes.get_last_error())
    e.filename = path
    return e


def copy(src: str, dst: str, size: int, progress: Callable[[int], bool] | None = None, replace: bool = False) -> None:
    """Copy one file with its dates and marks. ``progress(bytes so far)`` returning False stops
    it (``Stopped``). Without ``replace`` an existing file is an error, never overwritten."""
    if os.name != "nt":
        if not replace and os.path.exists(dst):
            raise FileExistsError(dst)
        shutil.copy2(src, dst)
        return
    k, routine = _win()
    asked = size >= WATCHED and progress is not None

    def step(_total: int, done: int, *_: Any) -> int:
        try:
            return 0 if progress is None or progress(done) else 1  # PROGRESS_CONTINUE, PROGRESS_CANCEL
        except BaseException:  # noqa: BLE001 - an exception cannot cross Windows' code: stop the copy
            return 1

    flags = 0x8 | (0 if replace else 0x1) | (0x1000 if size >= BIG else 0)  # ALLOW_DECRYPTED, FAIL_IF_EXISTS, NO_BUFFERING
    watch = routine(step) if asked else routine(0)
    for more in (SKIP_STREAMS, 0):
        if k.CopyFileExW(src, dst, watch, None, None, flags | more):
            return
        e = _error(dst)
        code = getattr(e, "winerror", 0)
        if code == ABORTED:
            raise Stopped(dst)
        if code != UNKNOWN_FLAG:
            break
    if code not in NOT_THIS_WAY:
        raise e
    _plain(src, dst, progress, replace)


def _plain(src: str, dst: str, progress: Callable[[int], bool] | None, replace: bool) -> None:
    """Read and write, then the date and the read-only mark: works on any file system."""
    if not replace and os.path.lexists(dst) and os.path.getsize(dst):
        raise FileExistsError(dst)
    done, st = 0, os.stat(src)
    with open(src, "rb") as a, open(dst, "wb") as b:
        while part := a.read(CHUNK):
            b.write(part)
            done += len(part)
            if progress is not None and not progress(done):
                break
    if done < st.st_size:
        os.unlink(dst)  # our own half
        raise Stopped(dst)
    os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
    if not st.st_mode & stat.S_IWRITE:
        os.chmod(dst, stat.S_IREAD)


def _open(path: str) -> Any:
    import ctypes  # noqa: PLC0415

    # GENERIC_READ, everything shared, OPEN_EXISTING, NO_BUFFERING | SEQUENTIAL_SCAN
    h = _win()[0].CreateFileW(path, 0x80000000, 7, None, 3, 0x20000000 | 0x08000000, None)
    if h in (None, ctypes.c_void_p(-1).value):
        raise _error(path)
    return h


def _buffer() -> tuple[mmap.mmap, int]:
    """Memory that starts at a page border, as reads past the cache need it."""
    import ctypes  # noqa: PLC0415

    if not hasattr(_BUF, "mm"):
        _BUF.mm = mmap.mmap(-1, CHUNK)
        _BUF.at = ctypes.addressof(ctypes.c_char.from_buffer(_BUF.mm))
    return _BUF.mm, _BUF.at


def _read(h: Any, path: str, n: int) -> memoryview:
    import ctypes  # noqa: PLC0415

    mm, at = _buffer()
    got = ctypes.c_ulong(0)
    if not _win()[0].ReadFile(h, at, n, ctypes.byref(got), None):
        raise _error(path)
    return memoryview(mm)[:got.value]


def sha256(path: str, progress: Callable[[int], bool] | None = None) -> str:
    """The file's SHA-256 as the drive itself gives it back."""
    d = hashlib.sha256()
    done = 0
    if os.name != "nt":
        with open(path, "rb") as f:
            while part := f.read(CHUNK):
                d.update(part)
        return d.hexdigest()
    h = _open(path)
    try:
        while True:
            part = _read(h, path, CHUNK)
            d.update(part)
            done += len(part)
            if len(part) < CHUNK:
                return d.hexdigest()
            if progress is not None and not progress(done):
                raise Stopped(path)
    finally:
        _win()[0].CloseHandle(h)


def read_at(path: str, offset: int, size: int) -> bytes:
    """``size`` bytes (at most CHUNK) from ``offset`` on, from the drive itself. The offset must
    be a multiple of 64 KB."""
    if os.name != "nt":
        with open(path, "rb") as f:
            f.seek(offset)
            return f.read(size)
    h = _open(path)
    try:
        if not _win()[0].SetFilePointerEx(h, offset, None, 0):
            raise _error(path)
        return bytes(_read(h, path, min(CHUNK, -(-size // 65536) * 65536))[:size])
    finally:
        _win()[0].CloseHandle(h)


def in_use(path: str) -> bool:
    """Does a program have this file open? (Python and SQLite open files so that nobody else
    may delete them; asking for that right tells.)"""
    import ctypes  # noqa: PLC0415

    if os.name != "nt":
        return False
    k = _win()[0]
    h = k.CreateFileW(path, 0x00010000, 7, None, 3, 0, None)  # DELETE
    if h in (None, ctypes.c_void_p(-1).value):
        return ctypes.get_last_error() == 32  # ERROR_SHARING_VIOLATION
    k.CloseHandle(h)
    return False


def program_of(pid: int) -> str:
    """The program file of a running process ("" when there is no such process)."""
    if os.name != "nt" or pid <= 0:
        return ""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    k = _win()[0]
    k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
        return buf.value if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        k.CloseHandle(h)
