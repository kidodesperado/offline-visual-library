"""Send files to the Windows Recycle Bin, never deleting them for good.

Windows deletes a file for good, silently, when the shell is told "no confirmation" and the
file cannot be recycled: bigger than the bin, the bin is switched off for that drive
("Don't move files to the Recycle Bin"), or the drive has none (USB sticks, memory cards,
network drives). send2trash works that way without pywin32. So:

* ``limits(path)`` asks what kind of drive it is and reads its bin settings (``NukeOnDelete``,
  ``MaxCapacity`` in MB) from the user's registry; ``check(path, size)`` refuses a file the bin
  cannot take.
* ``send(path)`` uses ``SHFileOperationW`` with ``FOF_ALLOWUNDO`` and ``FOF_WANTNUKEWARNING``:
  if Windows would still delete for good, it asks the user in a dialog instead of doing it.
  A refused or aborted operation raises ``RecycleError`` and the file stays.
* ``send_many(paths)`` hands Windows many files in one call, which is much faster, and says which
  ones are still there.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from .paths import units

FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000
MAX_PATH = 260
PER_CALL = 100  # files Windows gets at a time
NO_BIN = (2, 4, 5)  # GetDriveTypeW: removable, network, CD
SAYS = {5: "Windows does not allow it", 0x78: "Windows does not allow it",  # what SHFileOperationW answers
        32: "another program is using it", 33: "another program is using it"}
_BITBUCKET = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket"


class RecycleError(OSError):
    pass


@dataclass(frozen=True)
class Limits:
    nuke: bool                # the bin is off for this drive: deleting is for good
    max_bytes: int | None     # the bin's size on this drive (None: unknown)
    none: bool = False        # a drive without a bin: a stick, a card, a network drive


def _mount(path: str) -> str | None:
    """Where the volume that holds ``path`` begins: "C:\\"."""
    mount = ctypes.create_unicode_buffer(1024)
    return mount.value if ctypes.windll.kernel32.GetVolumePathNameW(path, mount, 1024) else None  # type: ignore[attr-defined]


def _volume_guid(mount: str) -> str | None:
    name = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(mount, name, 1024):  # type: ignore[attr-defined]
        return None
    v = name.value  # \\?\Volume{GUID}\
    i = v.find("{")
    return v[i:v.find("}", i) + 1] if i >= 0 else None


def limits(path: str | Path) -> Limits:
    """The Recycle Bin settings of the drive that holds ``path``."""
    if os.name != "nt":
        return Limits(False, None)
    import winreg  # noqa: PLC0415

    nuke, cap = False, None
    keys = [_BITBUCKET]
    mount = _mount(os.path.abspath(str(path)))
    if mount and ctypes.windll.kernel32.GetDriveTypeW(mount) in NO_BIN:  # type: ignore[attr-defined]
        return Limits(False, None, none=True)
    guid = _volume_guid(mount) if mount else None
    if guid:
        keys.insert(0, rf"{_BITBUCKET}\Volume\{guid}")
    for sub in reversed(keys):  # the drive's own values win over the old global ones
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as h:
                for name in ("NukeOnDelete", "MaxCapacity"):
                    try:
                        val, _ = winreg.QueryValueEx(h, name)
                    except OSError:
                        continue
                    if name == "NukeOnDelete":
                        nuke = bool(val)
                    elif isinstance(val, int) and val > 0:
                        cap = val * 1024 * 1024
        except OSError:
            continue
    return Limits(nuke, cap)


def check(path: str | Path, size: int, lim: Limits | None = None) -> str | None:
    """Why the bin cannot take this file (None: it can)."""
    lim = lim or limits(path)
    if lim.none:
        return "this drive has no Recycle Bin (files would be deleted for good)"
    if lim.nuke:
        return "the Recycle Bin is switched off for this drive (files would be deleted for good)"
    if lim.max_bytes is not None and size > lim.max_bytes:
        return "too big for the Recycle Bin"
    if units(_plain_path(path)) >= MAX_PATH:
        return "the path is too long for the Recycle Bin"
    return None


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def _shell(files: list[str], undo: int = FOF_ALLOWUNDO | FOF_WANTNUKEWARNING) -> tuple[int, bool]:
    """Windows' own deletion of these files: its error code (0: none) and whether it left something out."""
    names = ctypes.create_unicode_buffer("\0".join(files) + "\0")  # the list ends with two NULs: the buffer adds one
    op = _SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(names, wintypes.LPCWSTR)
    op.pTo = None
    op.fFlags = undo | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))  # type: ignore[attr-defined]
    return int(rc), bool(op.fAnyOperationsAborted)


def _plain_path(path: str | Path) -> str:
    p = os.path.abspath(str(path))
    return p[4:] if p.startswith("\\\\?\\") else p


def send(path: str | Path) -> None:
    """Move one file or empty folder to the Recycle Bin; RecycleError if it did not happen."""
    p = _plain_path(path)
    if units(p) >= MAX_PATH:
        raise RecycleError("the path is too long for the Recycle Bin")
    if not os.path.lexists(p):
        raise RecycleError("the file is gone")
    rc, aborted = _shell([p])
    if rc != 0:
        raise RecycleError(SAYS.get(rc) or f"Windows could not move it to the Recycle Bin (code {rc:#x})")
    if aborted:
        raise RecycleError("not moved: it would have been deleted for good")
    if os.path.lexists(p):
        raise RecycleError("Windows did not move it to the Recycle Bin")


def send_many(files: list[str]) -> dict[str, str]:
    """Move files or empty folders to the Recycle Bin, ``PER_CALL`` in one call of Windows. Returns
    those that are still there, each with the reason."""
    left: dict[str, str] = {}
    for k in range(0, len(files), PER_CALL):
        part = {f: _plain_path(f) for f in files[k:k + PER_CALL]}
        short = [p for p in part.values() if units(p) < MAX_PATH]
        if len(short) > 1:
            _shell(short)  # it stops at the first file it cannot take: what counts is what is still there
        for f, p in part.items():
            if units(p) >= MAX_PATH or os.path.lexists(p):  # by itself: then Windows says why
                try:
                    send(p)
                except RecycleError as e:
                    left[f] = str(e)
    return left
