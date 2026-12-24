"""The drives of this PC, for "Copy to a drive".

Plain Windows calls through ctypes: no admin rights, no PowerShell, no "insert a disk"
windows. Nothing here may hold up the app: every drive is asked in its own thread, which
gets ``WAIT_S`` seconds (a thread that hangs is not started twice), and a network drive is
only named, never touched.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import copyinfo, paths

WAIT_S = 0.4  # the screen asks every few seconds; a drive that needs longer is there the next time
WAIT_LONG_S = 8.0  # before a copy starts: an external disk may have to spin up first
DEFAULT_BLOCK = 4096
KINDS = {2: "removable", 3: "fixed", 4: "network", 5: "cd", 6: "ram"}
BUS_USB, BUS_CARD = (7,), (12, 13)  # STORAGE_BUS_TYPE: USB; SD, MMC
READ_ONLY_VOLUME = 0x00080000
EMPTY, GONE = "There is no disk or card in this drive.", "This drive is gone."
PROBLEMS = {  # Windows error -> what the user reads
    21: EMPTY, 1112: EMPTY, 3: GONE, 55: GONE, 433: GONE, 1167: GONE,
    5: "Windows does not allow access to this drive.",
    1005: "Windows cannot read this drive: it is not formatted, or it was formatted on another system (for example a Mac).",
    1392: "The file system of this drive is damaged. Let Windows check it first (drive properties, Tools, Check).",
    0x80310000 - (1 << 32): "This drive is locked with BitLocker. Open it in File Explorer and enter its password first.",
}
SILENT = "This drive does not answer. Wait a moment, or unplug it and plug it in again."
NETWORK = "This is a network folder. Choose a drive that is connected to this PC (USB drive, external or second disk)."
FAT32 = ("This drive is formatted as FAT32, which cannot hold this many files. In File Explorer, right-click the "
         "drive, choose Format and pick exFAT or NTFS. Formatting erases everything on the drive: save its files "
         "somewhere else first.")
READ_ONLY = "This drive is write-protected. Switch the protection off first (some sticks and cards have a small switch)."


@dataclass(frozen=True)
class Drive:
    root: str  # "E:\\" (or the folder a drive is mounted in)
    kind: str = "unknown"  # fixed | removable | network | cd | ram | unknown
    label: str = ""
    fs: str = ""
    model: str = ""
    usb: bool = False
    card: bool = False
    spinning: bool | None = None  # a hard disk with platters
    disk: int | None = None  # Windows' number of the physical disk (two letters may share one)
    size: int = 0
    free: int = 0
    block: int = DEFAULT_BLOCK  # the drive hands out room in blocks of this many bytes
    read_only: bool = False
    system: bool = False  # Windows' own drive
    problem: str | None = None  # it cannot be read now, and why

    @property
    def what(self) -> str:
        return {"network": "Network", "cd": "CD"}.get(self.kind) or (
            "Memory card" if self.card else "USB drive" if self.usb or self.kind == "removable" else "Disk")

    @property
    def name(self) -> str:
        """As File Explorer says it: "KINGSTON (E:)"."""
        where = self.root[:2] if len(self.root) <= 3 else self.root
        return f"{self.label or self.model or self.what} ({where})"

    @property
    def flash(self) -> bool:
        """A stick or a card: slow with many small files."""
        return self.card or self.kind == "removable"

    def refusal(self) -> str | None:
        """Why no copy can go to this drive, in plain words, or None."""
        if self.kind == "network":
            return NETWORK
        if self.kind == "cd":
            return self.problem or "This is a CD or DVD: a library cannot run from it."
        if self.kind == "ram":
            return "This drive exists only in memory and is empty after a restart."
        if self.problem:
            return self.problem
        if self.fs.upper() in ("FAT", "FAT12", "FAT16", "FAT32"):
            return FAT32
        return READ_ONLY if self.read_only else None

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "name": self.name, "what": self.what, "flash": self.flash}


def allocated(size: int, block: int) -> int:
    """The room a file of ``size`` bytes takes on a drive that hands out whole blocks."""
    return -(-size // block) * block if block > 0 else size


# ------------------------------------------------------------------ Windows calls

@lru_cache(maxsize=1)
def _win() -> Any:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as w  # noqa: PLC0415

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    dw, big = ctypes.POINTER(w.DWORD), ctypes.POINTER(ctypes.c_ulonglong)
    for name, args, res in (
            ("GetLogicalDrives", [], w.DWORD),
            ("GetDriveTypeW", [w.LPCWSTR], w.UINT),
            ("GetVolumePathNameW", [w.LPCWSTR, w.LPWSTR, w.DWORD], w.BOOL),
            ("GetVolumeNameForVolumeMountPointW", [w.LPCWSTR, w.LPWSTR, w.DWORD], w.BOOL),
            ("GetVolumeInformationW", [w.LPCWSTR, w.LPWSTR, w.DWORD, dw, dw, dw, w.LPWSTR, w.DWORD], w.BOOL),
            ("GetDiskFreeSpaceW", [w.LPCWSTR, dw, dw, dw, dw], w.BOOL),
            ("GetDiskFreeSpaceExW", [w.LPCWSTR, big, big, big], w.BOOL),
            ("CreateFileW", [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE], w.HANDLE),
            ("DeviceIoControl", [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD, dw, w.LPVOID], w.BOOL),
            ("CloseHandle", [w.HANDLE], w.BOOL),
            ("SetThreadErrorMode", [w.DWORD, dw], w.BOOL)):
        f = getattr(k, name)
        f.argtypes, f.restype = args, res
    return k


def _quiet() -> None:
    """No "There is no disk in the drive" window for this thread."""
    import ctypes  # noqa: PLC0415

    _win().SetThreadErrorMode(0x0001 | 0x8000, ctypes.byref(ctypes.c_ulong(0)))


def _ioctl(handle: Any, code: int, query: bytes, size: int) -> bytes:
    import ctypes  # noqa: PLC0415

    out, n = ctypes.create_string_buffer(size), ctypes.c_ulong(0)
    inp = ctypes.create_string_buffer(query, len(query)) if query else None
    ok = _win().DeviceIoControl(handle, code, inp, len(query), out, size, ctypes.byref(n), None)
    return out.raw[:n.value] if ok else b""


def _hardware(root: str) -> dict[str, Any]:
    """USB or not, its name, platters or not, the number of the physical disk. {} when
    Windows does not say (a `subst` letter, some card readers)."""
    import ctypes  # noqa: PLC0415

    k = _win()
    vol = ctypes.create_unicode_buffer(64)
    if not k.GetVolumeNameForVolumeMountPointW(root, vol, 64):
        return {}
    h = k.CreateFileW(vol.value.rstrip("\\"), 0, 1 | 2, None, 3, 0, None)  # asks for no access: questions only
    if h in (None, ctypes.c_void_p(-1).value):
        return {}
    out: dict[str, Any] = {}
    try:
        d = _ioctl(h, 0x2D1400, bytes(12), 1024)  # IOCTL_STORAGE_QUERY_PROPERTY: StorageDeviceProperty
        if len(d) >= 32:
            def word(at: int) -> int:
                return int.from_bytes(d[at:at + 4], "little")

            def text(at: int) -> str:
                return d[at:].split(b"\0", 1)[0].decode("ascii", "replace").strip() if 0 < at < len(d) else ""
            out.update(usb=word(28) in BUS_USB, card=word(28) in BUS_CARD,
                       model=" ".join(f"{text(word(12))} {text(word(16))}".split()))
        s = _ioctl(h, 0x2D1400, (7).to_bytes(4, "little") + bytes(8), 16)  # ... StorageDeviceSeekPenaltyProperty
        if len(s) >= 9:
            out["spinning"] = bool(s[8])
        n = _ioctl(h, 0x2D1080, b"", 12)  # IOCTL_STORAGE_GET_DEVICE_NUMBER
        if len(n) >= 8:
            out["disk"] = int.from_bytes(n[4:8], "little")
    finally:
        k.CloseHandle(h)
    return out


def _ask(root: str) -> Drive:
    """Everything about one drive (in its own thread: this can take long on a bad one)."""
    import ctypes  # noqa: PLC0415

    k = _win()
    _quiet()
    kind = KINDS.get(k.GetDriveTypeW(root), "unknown")
    if kind == "network":
        return Drive(root=root, kind=kind)
    label, fs = ctypes.create_unicode_buffer(262), ctypes.create_unicode_buffer(262)
    flags = ctypes.c_ulong(0)
    if not k.GetVolumeInformationW(root, label, 262, None, None, ctypes.byref(flags), fs, 262):
        code = ctypes.get_last_error()
        return Drive(root=root, kind=kind, problem=PROBLEMS.get(code, f"Windows cannot read this drive (error {code})."))
    size, free, all_free = (ctypes.c_ulonglong(0) for _ in range(3))
    sectors, per_sector, a, b = (ctypes.c_ulong(0) for _ in range(4))
    k.GetDiskFreeSpaceExW(root, ctypes.byref(free), ctypes.byref(size), ctypes.byref(all_free))
    k.GetDiskFreeSpaceW(root, ctypes.byref(sectors), ctypes.byref(per_sector), ctypes.byref(a), ctypes.byref(b))
    return Drive(root=root, kind=kind, label=label.value, fs=fs.value, size=size.value, free=free.value,
                 block=sectors.value * per_sector.value or DEFAULT_BLOCK, system=is_system(root),
                 read_only=bool(flags.value & READ_ONLY_VOLUME), **_hardware(root))


_RUNNING: dict[str, tuple[threading.Thread, list[Any]]] = {}  # questions a drive has not answered yet
_LOCK = threading.Lock()


def _asked(key: str, fn: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    """Ask in a thread of its own; a question that still waits for its answer is not asked again."""
    def run() -> None:
        try:
            out.append(fn())
        except OSError:
            pass
        with _LOCK:
            if _RUNNING.get(key, (None,))[0] is threading.current_thread():
                del _RUNNING[key]

    with _LOCK:
        if key in _RUNNING:
            return _RUNNING[key]
        out: list[Any] = []
        t = threading.Thread(target=run, daemon=True, name="vl-drive")
        _RUNNING[key] = (t, out)
        t.start()
        return t, out


def _answer(q: tuple[threading.Thread, list[Any]], default: Any, wait: float) -> Any:
    q[0].join(wait)
    return q[1][0] if q[1] else default


def list_drives(wait: float = WAIT_S) -> list[Drive]:
    """Every drive with a letter, in the order of the letters."""
    if os.name != "nt":
        return []
    mask = _win().GetLogicalDrives()
    roots = [f"{chr(65 + i)}:\\" for i in range(26) if mask >> i & 1]
    asked = [(r, _asked(r, lambda r=r: _ask(r))) for r in roots]  # type: ignore[misc]
    return [_answer(q, Drive(root=r, problem=SILENT), wait) for r, q in asked]


def drive_of(path: Path | str, wait: float = WAIT_LONG_S) -> Drive | None:
    """The drive a file or folder is (or would be) on; None when there is no such drive."""
    p = paths.strip_long_prefix(os.path.abspath(str(path)))
    if os.name != "nt":
        return None
    if p.startswith("\\\\"):
        return Drive(root="\\\\" + "\\".join(p[2:].split("\\")[:2]) + "\\", kind="network")
    top = os.path.splitdrive(p)[0] + "\\"
    kind = _win().GetDriveTypeW(top)
    if kind == 1:  # no such letter
        return None
    if KINDS.get(kind) == "network":
        return Drive(root=top, kind="network")
    return _answer(_asked(f"of:{p}", lambda: _ask(_volume_root(p, top))), Drive(root=top, problem=SILENT), wait)


def _volume_root(p: str, top: str) -> str:
    import ctypes  # noqa: PLC0415

    _quiet()
    while not os.path.exists(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    buf = ctypes.create_unicode_buffer(1024)
    real = paths.real(p)  # through junctions and `subst` letters to the disk that really holds it
    return buf.value if _win().GetVolumePathNameW(real, buf, 1024) else top


@lru_cache(maxsize=32)
def is_system(path: str) -> bool:
    """Is this on Windows' own drive, the one that must never fill up? (True where nobody can say)"""
    if os.name != "nt":
        return True
    here = os.path.splitdrive(paths.strip_long_prefix(paths.real(path)))[0]
    return here.casefold() == os.environ.get("SystemDrive", "C:").casefold()


@lru_cache(maxsize=64)
def unpluggable(folder: str) -> bool:
    """Is this on a stick, a memory card or a USB disk, which may be pulled out while the library
    is open? Then the database writes every change through at once (``db.connect``)."""
    d = drive_of(folder)
    return d is not None and (d.usb or d.card or d.kind == "removable")


# ------------------------------------------------------------------ copies of this library

def find_copies(library_id: str, drives: list[Drive] | None = None, wait: float = WAIT_S) -> list[Path]:
    """Where copies of this library are now: a folder at the top of a drive that is plugged
    in, or a place this library was copied to before (the drive may have another letter now)."""
    drives = list_drives(wait) if drives is None else drives
    local = [d for d in drives if d.kind in ("fixed", "removable") and not d.problem]
    asked = [_asked(f"look:{d.root}", lambda r=d.root: _look(Path(r))) for d in local]  # type: ignore[misc]
    letters = dict.fromkeys(d.root[:2] for d in local)
    old = [Path(letter + str(p)[2:]) for p in copyinfo.places() for letter in letters]
    out: dict[str, Path] = {}
    for p in [p for q in asked for p in _answer(q, [], wait)] + old:
        if (copyinfo.read(p) or {}).get("library_id") == library_id and not paths.same_path(p, paths.root()):
            out.setdefault(paths.nfc(str(p)).casefold(), p)
    return list(out.values())


def _look(top: Path) -> list[Path]:
    _quiet()
    with os.scandir(top) as it:
        folders = [Path(e.path) for e in it if e.is_dir(follow_symlinks=False)]
    return [p for p in [top, *folders] if copyinfo.path(p).is_file()]
