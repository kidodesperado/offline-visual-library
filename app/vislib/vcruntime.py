"""Microsoft Visual C++ runtime without an install.

PyTorch, PyMuPDF, onnxruntime and llama-server need six DLLs that a fresh Windows may not have.
``runtime/vcruntime/`` keeps copies of this PC's own ones (:func:`refresh`, called by
`vl doctor --fix` and by the copy to a drive). They are used only where Windows lacks one of
them, so they never shadow a newer one: :func:`load` runs when ``vislib`` is imported, before
anything heavy, and costs a look at six files on a PC that has them all.

Where Windows has none to copy, ``app/scripts/repair-runtime.ps1`` downloads Microsoft's package of
them and calls :func:`main`, which takes the six out of it: the package's own installation would need
an administrator.

A Windows that has all six is new enough. ``vcruntime140_threads.dll`` came with version 14.38,
and that is also the first ``msvcp140.dll`` with which onnxruntime and llama-server work: with an
older one (tried: 14.29, 14.34) they end at once, without a word.
"""

from __future__ import annotations

import os
import struct
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import paths
from .trouble import told

# in the order of loading: every DLL after the ones it needs itself
DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll",
        "msvcp140_atomic_wait.dll", "vcruntime140_threads.dll")
X64 = 0x8664  # PE machine type


def system_dir() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def folder() -> Path:
    return paths.runtime_dir() / "vcruntime"


def missing_in(where: Path | str) -> list[str]:
    """The DLLs a folder does not have. One for 32-bit programs (put into System32 by hand after
    a web search, for example) or for an ARM PC is as good as none."""
    return [n for n in DLLS if not _is_x64(os.path.join(where, n))]


def lacking() -> list[str]:
    """What stands in the way of a start: the DLLs the library's own folder does not have, on a
    Windows that does not have them all itself."""
    return missing_in(folder()) if os.name == "nt" and missing_in(system_dir()) else []


def needed() -> bool:
    """Does Windows itself lack one of the DLLs (and the library has its own)?"""
    return os.name == "nt" and bool(missing_in(system_dir())) and folder().is_dir()


def load() -> None:
    """Load the library's own DLLs into this process, only when Windows lacks one of them:
    later loads by name (torch, onnxruntime) then find these. Never raises: without them the
    first heavy import says what is missing, as it always did."""
    try:
        if not needed():
            return
        import ctypes  # noqa: PLC0415 - only on the PCs that need it

        here = folder()
        os.add_dll_directory(str(here))
        # python.exe brings its own vcruntime140.dll and _1.dll: never a second one of a name
        beside = Path(sys.executable).parent
        for name in DLLS:
            dll = next((d / name for d in (beside, here) if (d / name).is_file()), None)
            if dll is not None:
                ctypes.WinDLL(str(dll))
    except Exception:  # noqa: BLE001, S110 - this runs on every import of vislib
        pass


@contextmanager
def for_child() -> Iterator[None]:
    """Around the start of a program that needs the DLLs (llama-server): where Windows lacks one,
    the program finds the library's own. PATH would not do: Windows looks into System32 first,
    and an old runtime there ends the program. A folder set like this comes before System32, and
    a program started meanwhile takes it over."""
    if not needed():
        yield
        return
    import ctypes  # noqa: PLC0415 - only on the PCs that need it

    choose = ctypes.WinDLL("kernel32").SetDllDirectoryW
    choose.argtypes = [ctypes.c_wchar_p]
    choose(str(folder()))
    try:
        yield
    finally:
        choose(None)  # back to what Windows does by itself


def version(dll: Path | str) -> tuple[int, ...] | None:
    """The file version Windows shows for a DLL (14, 42, 34438, 0); None when it has none."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    v = ctypes.WinDLL("version")
    v.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, wintypes.LPVOID]
    v.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    v.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    v.VerQueryValueW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID),
                                 ctypes.POINTER(wintypes.UINT)]
    size = v.GetFileVersionInfoSizeW(str(dll), None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    at, n = wintypes.LPVOID(), wintypes.UINT()
    if not v.GetFileVersionInfoW(str(dll), 0, size, buf) or \
            not v.VerQueryValueW(buf, "\\", ctypes.byref(at), ctypes.byref(n)) or n.value < 16:
        return None
    _, _, ms, ls = struct.unpack("<4I", ctypes.string_at(at.value, 16))  # VS_FIXEDFILEINFO
    return ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF


def _is_x64(dll: Path | str) -> bool:
    try:
        with open(dll, "rb") as fh:
            head = fh.read(4096)
        at = struct.unpack_from("<I", head, 0x3C)[0]
        return head[at:at + 4] == b"PE\0\0" and struct.unpack_from("<H", head, at + 4)[0] == X64
    except (OSError, struct.error):
        return False


def _outdated(src: Path, dst: Path) -> bool:
    if not dst.is_file():
        return True
    theirs, ours = version(src), version(dst)
    if ours is None or theirs is None:
        return ours is None
    return theirs > ours or (theirs == ours and src.stat().st_size != dst.stat().st_size)


def refresh(target: Path | None = None) -> list[str]:
    """Copy the DLLs this PC's Windows has into ``runtime/vcruntime/`` (or ``target``) where
    they are missing or older there; the names copied. Raises OSError when the folder cannot be
    written."""
    if os.name != "nt" or (target is None and paths.testing()):  # tests never write the runtime
        return []
    import shutil  # noqa: PLC0415 - not at every start

    target = target or folder()
    done = []
    for name in DLLS:
        src, dst = system_dir() / name, target / name
        if not _is_x64(src) or not _outdated(src, dst):
            continue
        target.mkdir(parents=True, exist_ok=True)
        part = dst.with_name(name + ".part")
        try:
            shutil.copyfile(src, part)
            os.replace(part, dst)  # refused while a running library uses the old one
        finally:
            part.unlink(missing_ok=True)
        done.append(name)
    return done


def unpack(package: Path, work: Path) -> list[str]:
    """The DLLs out of Microsoft's vc_redist.x64.exe into ``runtime/vcruntime/``; their names.
    ``work``: a folder for the pieces, made and deleted here. That program carries two cabinet files
    (*.cab). The second one holds further cabinets, and one of those holds the DLLs, under names like
    "msvcp140.dll_amd64"."""
    import shutil  # noqa: PLC0415 - not at every start
    import subprocess  # noqa: PLC0415

    expand, step = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "expand.exe"), 0

    def pieces(cab: Path, which: str) -> list[Path]:
        nonlocal step
        step += 1
        out = work / str(step)
        out.mkdir()
        subprocess.run([expand, f"-F:{which}", str(cab), str(out)], stdin=subprocess.DEVNULL, capture_output=True,  # noqa: S603
                       timeout=300, check=False)
        return sorted(p for p in out.iterdir() if p.is_file())

    data, at, found = package.read_bytes(), 0, {}
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        while (at := data.find(b"MSCF\0\0\0\0", at)) >= 0:
            size = int.from_bytes(data[at + 8:at + 12], "little")
            cab = work / f"{at}.cab"
            cab.write_bytes(data[at:at + size])
            at += 8
            for inner in pieces(cab, "*"):
                with open(inner, "rb") as fh:
                    if fh.read(4) != b"MSCF":
                        continue
                found.update({p.name.removesuffix("_amd64"): p for p in pieces(inner, "*_amd64")})
        if lost := [n for n in DLLS if n not in found or not _is_x64(found[n])]:
            raise OSError(f"{package.name} does not hold {', '.join(lost)}")
        folder().mkdir(parents=True, exist_ok=True)
        for n in DLLS:
            try:
                os.replace(found[n], folder() / n)
            except PermissionError:  # a running library uses the one that is there
                if n in missing_in(folder()):
                    raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return list(DLLS)


def status() -> dict[str, Any]:
    """For `vl doctor`: what Windows lacks, what the library's own folder lacks, whether the
    library's own ones are used, and the version of those that are."""
    lacks, own_lacks, ours = missing_in(system_dir()), missing_in(folder()), needed()
    used = (folder() if ours else system_dir()) / "msvcp140.dll"
    v = version(used) if used.is_file() else None
    return {"windows_lacks": lacks, "library_lacks": own_lacks, "library": ours, "version": ".".join(map(str, v[:3])) if v else ""}


def main(argv: list[str]) -> int:
    """For repair-runtime.ps1. Without an argument: which DLLs are lacking, one in each line. With one:
    take them out of that package first."""
    if argv:
        import subprocess  # noqa: PLC0415

        package = Path(argv[0])
        try:
            unpack(package, package.with_name("vc-redist"))
        except (OSError, subprocess.SubprocessError) as e:
            sys.stderr.write(f"{told(e)}\n")
            return 1
    sys.stdout.write("".join(f"{n}\n" for n in lacking()))
    return 0

