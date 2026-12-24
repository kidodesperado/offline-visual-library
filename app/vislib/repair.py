"""Put the library's packages right, or install them for the first time. ``repair-runtime.ps1``
starts this once the library's own Python works.

Whatever happens here, a library that started before must start afterwards: cut off, no internet, no
room, a file held open, a check that is wrong. So the packages in use (``runtime/venv``) are never
changed (only Python's compiled files go: it makes them again). New ones are put together beside
them: those that are whole are linked over (copied on a drive that has no links), uv installs the
others, from its cache in ``runtime/uv-cache`` or, when the user agreed to the size, from the
internet. Only when every file is right and the app starts with them do the two change places, by
renaming. The one moment without packages lies between the two renames: a start that finds it calls
the repair, and that puts the old ones back first.

Another build of PyTorch (``packages.kind``) and other versions after an update of the app's files
are the same work: what differs is new, the rest is linked over.

Only the standard library here: this has to work when the packages are what is missing.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import winreg
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import unquote

from . import copyinfo, jobs, models, packages, paths
from .trouble import trouble

FAILED, DOWNLOAD, TOLD = 1, 2, 76  # exit codes; TOLD: the window shows the reason in plain words (server.NOT_HERE)
NEW, OLD = ".new", ".old"  # in runtime/, not longer than "venv": the paths in them are no longer than the real ones
WHOLE_MB = {"cuda": 5000, "cpu": 2700}  # all packages on a drive without links: 22,000 files, each in whole blocks
UNPACKED = {"cuda": 2, "cpu": 4}  # so many times the size of the download they take, at most
SPARE_MB = 300
UV_MB = 16  # the download of uv.exe itself (repair-runtime.ps1 gets it)
START_S = 900  # the first import from a slow stick takes a minute or two
TRIES = 3  # for a download that breaks off
CLEAR = f"\r{'':60}\r"  # empties the line of the window that shows how far a download is
SLOW = "it takes too long"
OPEN = "The library is open, or another program uses its files. Close it (and any window that shows its runtime folder), "
OFFLINE = "It was asked to work without the internet, and something it needs is not in this folder yet. Start it once without that."
_mode = {"installing": False}  # the installer calls: other words, and its own log


class Stop(Exception):
    """The repair ends here, and nothing was changed. The text is for the user."""

    def __init__(self, text: str, code: int = TOLD) -> None:
        super().__init__(text)
        self.code = code


class Download(Exception):
    """This many MB must come from the internet, and the user has not agreed to so much yet."""

    def __init__(self, mb: int) -> None:
        super().__init__(mb)
        self.mb = mb


def _log(text: str) -> None:
    try:
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
        with open(paths.logs_dir() / ("install.log" if _mode["installing"] else "launcher.log"), "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} repair-runtime: {text}\n")
    except OSError:
        pass


def _say(text: str) -> None:
    """For the user, in the window. There a line ends between two words."""
    _log(text)
    try:
        width = os.get_terminal_size(sys.stderr.fileno()).columns - 1
        text = textwrap.fill(text, width, break_long_words=False, break_on_hyphens=False)
    except (OSError, ValueError):  # no window
        pass
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def _say_moving(text: str) -> None:
    """How far a large download is (the lines with four spaces) stays in one line of the window."""
    sys.stderr.write(CLEAR)
    if text.startswith("    "):
        sys.stderr.write(text)
        sys.stderr.flush()
    else:
        _say(text)


def _marking(on: bool) -> bool:
    """Does a click into the window mark text there? That is how Windows 10 has it, and until a key is
    pressed every program that writes into the window stands still: a long download would break off.
    Turns it on or off, and returns what it was."""
    import ctypes  # noqa: PLC0415
    import msvcrt  # noqa: PLC0415

    kernel, mode = ctypes.WinDLL("kernel32"), ctypes.c_ulong()
    try:
        with open("CONIN$", "rb", buffering=0) as window:
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(window.fileno()))
            if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
                # ENABLE_QUICK_EDIT_MODE, which counts only together with ENABLE_EXTENDED_FLAGS
                kernel.SetConsoleMode(handle, (mode.value | 0x40 if on else mode.value & ~0x40) | 0x80)
    except OSError:  # no window
        pass
    return bool(mode.value & 0x40)


def _again() -> str:
    return f"then double-click {'Install' if _mode['installing'] else 'Repair'} Library.bat again. Nothing was changed."


# ------------------------------------------------------------------ folders

def _clear(folder: Path) -> None:
    """Delete one of the folders this module makes. What is in use just now stays for the next repair."""
    shutil.rmtree(paths.long_path(folder, always=True), ignore_errors=True)


def _rename(a: Path, b: Path) -> None:
    for left in reversed(range(12)):
        try:
            os.rename(a, b)
            return
        except PermissionError:  # a virus scanner looks at new files for a moment
            if not left:
                raise
            time.sleep(0.25)


def _links(folder: Path) -> bool:
    """Can a file have two names on this drive (NTFS can, exFAT cannot)?"""
    a, b = folder / ".link-test", folder / ".link-test-2"
    try:
        a.write_bytes(b"")
        os.link(a, b)
        return True
    except OSError:
        return False
    finally:
        for f in (a, b):
            f.unlink(missing_ok=True)


def _here_mb() -> int:
    """What an installation that was broken off has brought already (uv unpacks it as it comes)."""
    return sum(models.folder_size(d) for d in (paths.runtime_dir() / "uv-cache", paths.cache_dir() / "downloads")) // 2**20


def _room(links: bool, names: Iterable[str], build: str, here_mb: int = 0) -> None:
    """Is there room for a download of these packages? ``here_mb``: so much of it has come before."""
    names = list(names)
    come = UNPACKED[build] * packages.download_mb(names, build) if names else 0
    come += sum(w.size for w in packages.big(names, build).values()) // 2**20  # that file, until it is unpacked
    need = SPARE_MB + (0 if links else WHOLE_MB[build]) + max(0, come - here_mb)
    free = shutil.disk_usage(paths.runtime_dir()).free // 2**20
    if free < need:
        what = "install" if _mode["installing"] else "repair"
        raise Stop(f"There is not enough room on this drive to {what} the library: it needs about {need / 1024:.1f} GB, and "
                   f"{free / 1024:.1f} GB is free. Make some room, {_again()}")


def _swap(venv: Path, new: Path, old: Path) -> None:
    if venv.exists():
        try:
            _rename(venv, old)
        except PermissionError:
            raise Stop(OPEN + _again()) from None
    try:
        _rename(new, venv)
    except OSError:
        if old.is_dir():
            _rename(old, venv)
        raise


def _drop_compiled(*folders: Path) -> None:
    """Python's compiled files are in nobody's list, and one that a broken copy cut short keeps
    Python from importing its module. Python makes them again."""
    for top in folders:
        for d, dirs, _ in os.walk(paths.long_path(top, always=True)):
            if "__pycache__" in dirs:
                dirs.remove("__pycache__")
                shutil.rmtree(os.path.join(d, "__pycache__"), ignore_errors=True)


def _note(build: str) -> None:
    try:
        packages.note(build)
    except OSError as e:  # a drive that cannot be written to: every start looks at the versions then
        _log(f"runtime/{packages.LOCK_NOTE} could not be written: {e}")


# ------------------------------------------------------------------ Python and uv

def _uv(env: Path, *args: str, show: bool = False, log: bool = True, timeout: float | None = None, **more: str) -> str:
    """Run uv for the environment ``env``; "" when it went well, else what it said. ``show``: its
    progress goes to the window instead. ``more``: further environment variables."""
    try:
        p = subprocess.run([str(paths.runtime_dir() / "bin" / "uv.exe"), *args], stdin=subprocess.DEVNULL,  # noqa: S603
                           stdout=subprocess.DEVNULL, stderr=None if show else subprocess.PIPE, check=False, timeout=timeout,
                           text=True, encoding="utf-8", errors="replace",
                           env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(env), **more})
    except subprocess.TimeoutExpired:
        return SLOW
    if p.returncode == 0:
        return ""
    text = (p.stderr or "").strip()
    if log:
        _log(f"uv {' '.join(args[:2])} ended with {p.returncode}: {' '.join(text.split())[:600]}")
    if "os error 112" in text:
        raise OSError(28, "no room")
    return text or f"uv ended with {p.returncode}"


def start_error(site: Path) -> str:
    """What goes wrong when the library's Python imports the app with the packages in ``site``;
    "" for nothing."""
    code = "import importlib.util, vislib.cli\nif importlib.util.find_spec('fastapi'):\n    import vislib.server"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(paths.code_root() / "app"), str(site)))}
    try:
        p = subprocess.run([sys.executable, "-P", "-c", code], stdin=subprocess.DEVNULL, capture_output=True,  # noqa: S603
                           text=True, encoding="utf-8", errors="replace", env=env, timeout=START_S, check=False)
    except subprocess.TimeoutExpired:
        return f"no answer in {START_S // 60} minutes"
    if p.returncode == 0:
        return ""
    lines = p.stderr.strip().splitlines()
    return lines[-1][:300] if lines else f"it ended with {p.returncode & 0xFFFFFFFF:#x}"


def _blocked() -> str:
    """Why it may not start: "Smart App Control" in Windows lets only programs run that it knows."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\CI\Policy") as key:
            on = winreg.QueryValueEx(key, "VerifiedAndReputablePolicyState")[0] == 1
    except OSError:
        on = False
    return ("\"Smart App Control\" is on in Windows: it lets only programs run that it knows, and has probably blocked one of these. "
            "Whether to turn it off is up to the owner of this PC. ") if on else ""


# ------------------------------------------------------------------ the new packages

def _carry(names: Iterable[str], site: Path, links: bool, origin: Path | None = None) -> None:
    """The packages that are whole, from the ones in use (or from ``origin``)."""
    origin = origin or packages.site_dir()
    here, there = (paths.long_path(p, always=True) for p in (origin, site))
    made: set[str] = set()
    for rel in packages.files_of(names, origin):
        a, b = os.path.join(here, rel), os.path.join(there, rel)
        if (d := os.path.dirname(b)) not in made:
            os.makedirs(d, exist_ok=True)
            made.add(d)
        if links:
            try:
                os.link(a, b)
                continue
            except OSError:  # a file can have 1,023 names
                pass
        shutil.copy2(a, b)


def _on_the_disk(names: Iterable[str], site: Path) -> None:
    """New files that Windows still holds in memory would be lost when the power goes off just
    after the exchange. What is only linked was written long ago."""
    base = paths.long_path(site, always=True)
    for rel in packages.files_of(names, site):
        with open(os.path.join(base, rel), "r+b") as fh:
            os.fsync(fh.fileno())


def _each(option: str, names: Iterable[str]) -> list[str]:
    return [x for n in names for x in (option, n)]


def _unpacked(name: str, build: str) -> Path | None:
    """uv's cache keeps what came from a file of ours (:func:`_get`) under the address of that file, and
    does not find it again. But the package lies there unpacked: the folder, if it is whole."""
    for info in (paths.runtime_dir() / "uv-cache").glob(f"archive-v*/*/{name}-{packages.locked(build)[name]}.dist-info"):
        if packages.check(site=info.parent, names=[name], build=build).ok:
            return info.parent
    return None


def _from_cache(env: Path, whole: list[str], build: str, links: bool) -> list[str]:
    """Install the packages that are not ``whole`` from uv's cache; those it does not have there."""
    lacking: list[str] = []
    while said := _uv(env, "sync", "--frozen", "--extra", build, "--offline",
                      *_each("--no-install-package", [*whole, *lacking]), log=False):
        m = re.search(r"`([\w.-]+)==", said)  # Failed to download `torch==2.15.0+cu132`
        if m is None or packages.canon(m[1]) in lacking:
            _log(f"uv's cache does not help: {' '.join(said.split())[:600]}")
            break
        lacking.append(packages.canon(m[1]))
    for n in packages.big(lacking, build):
        if origin := _unpacked(n, build):
            _carry([n], env / "Lib" / "site-packages", links, origin)
            lacking.remove(n)
    if lacking:
        _log(f"not in uv's cache: {', '.join(lacking)}")
    return lacking


def _offline() -> bool:
    return os.environ.get("UV_OFFLINE", "0").casefold() not in ("", "0", "false")


def _get(name: str, w: packages.Wheel) -> Path:
    """The file of a very large package. uv begins a download that broke off at the start again, and
    with the 2 GB of PyTorch that might never end. This goes on where it stopped, also after the
    window was closed."""
    a = models.Asset(unquote(w.url.rpartition("/")[2]), w.size, w.sha256)
    spec = models.ModelSpec(f"{name}-{w.version}", "wheel", "package", "", "", w.version, (a,), address=w.url)
    d = models._Download(spec, _say, lambda: False, time.sleep)  # noqa: SLF001
    if window := sys.stderr.isatty():
        d.say, d.every = _say_moving, 1.0
    try:
        if not d.here(a):
            if _offline():
                raise models.DownloadError(OFFLINE)
            d.get(a)
    except models.DownloadError as e:
        raise Stop(f"The largest package ({name}) could not be downloaded. {e} Nothing was changed.", FAILED) from None
    finally:
        if window:
            sys.stderr.write(CLEAR)
    return d.staged(a)


def _from_the_internet(env: Path, names: list[str], whole: list[str], build: str, links: bool, again: bool = False) -> str:
    """Install these packages; "" or why that did not work. ``whole``: uv shall not mind that those
    are not there. ``again``: these may be in ``env`` already, but wrong."""
    if not _offline():
        _say(f"Downloading up to about {packages.download_mb(names, build)} MB...")
    big = packages.big(names, build)
    if big and not again:  # does uv have them from another time?
        lacking = _from_cache(env, [n for n in packages.locked(build) if n not in big], build, links)
        big = {n: w for n, w in big.items() if n in lacking}
    files = {n: _get(n, w) for n, w in big.items()}
    args = ["sync", "--frozen", "--extra", build, *_each("--no-install-package", [*whole, *big]),
            *_each("--reinstall-package", names if again else ())]
    if said := _sync(env, args):
        return said
    for n, f in files.items():
        _say(f"Unpacking {n}...")
        _uv(env, "cache", "clean", n)  # an older version of it there would be some GB for nothing
        if said := _uv(env, "pip", "install", "--python", str(env), "--reinstall", "--no-deps", "--no-index",
                       "--find-links", str(f.parent), f"{n}=={big[n].version}"):
            return said
    return ""


def _sync(env: Path, args: list[str]) -> str:
    """What has arrived is in uv's cache, so every try goes on with the packages that are missing."""
    if _offline():
        return _uv(env, *args)
    more: dict[str, str] = {}
    for n in range(TRIES):
        began = time.monotonic()
        if n:
            _say(f"The download broke off. Trying again ({n + 1} of {TRIES})...")
        if not _uv(env, *args, show=True, **more):
            return ""
        # Windows' own list of certificates: a company's network or a virus scanner that looks into
        # encrypted connections is known there
        more = {"UV_SYSTEM_CERTS": "1"}
        if time.monotonic() - began > 20:  # it worked for a while: the connection may come back
            time.sleep(5)
    # What it said is only in the window: ask once more, for the log and for the sentence at the end.
    return _uv(env, *args, timeout=60, **{**more, "UV_HTTP_RETRIES": "0"})


def why_not_downloaded(said: str) -> str:
    """What uv said about a download that did not work, in plain words and with what to do."""
    host = re.search(r"https?://([\w.-]+)", said)
    where, low = f"the server {host[1]}" if host else "the server", said.casefold()
    if said == SLOW:
        return "The download broke off several times. What has arrived is kept, and the next try goes on from there: wait a moment,"
    if "certificate" in low or "unknownissuer" in low:
        return (f"This PC does not trust the certificate of {where}. A virus scanner or a company's network that looks into "
                "encrypted connections can be the reason, or the clock of this PC is wrong. Check that,")
    if "407" in low or "proxy" in low:
        return f"The proxy of this network does not let the download from {where} through. Check it in Windows' settings,"
    if "hash mismatch" in low:
        return f"What came from {where} is not the file that was expected, so it was not used. Wait a moment,"
    if re.search(r"os error (5|32|225)\)", low):
        return "Windows did not let a new file be written: very often a virus scanner looks at it at that moment. Wait a moment,"
    return (f"{where[0].upper()}{where[1:]} cannot be reached. A firewall can be the reason, too. Check the internet connection of "
            "this PC,")


def _build(env: Path, whole: list[str], allow_mb: int, build: str) -> None:
    """A complete environment in ``env``, or Stop, Download, OSError. The packages that are whole
    come in last: uv makes an environment anew when it does not like something about it."""
    links = _links(env.parent)
    others = [n for n in packages.locked(build) if n not in whole]
    agreed = allow_mb >= packages.download_mb(others, build)  # to all there can be: no need to ask what the cache has
    _room(links, others if agreed else (), build, 0 if whole else _here_mb())
    if not links:
        os.environ["UV_LINK_MODE"] = "copy"  # else uv warns that it cannot link
    if _mode["installing"]:
        _say("Installing the packages. This can take some minutes..." if agreed else "Looking for what is missing...")
    else:
        _say("Putting the library's packages right. This can take a few minutes...")
    if said := _uv(env, "venv", "--quiet", "--python", sys.executable, str(env)):
        raise Stop(f"The library's packages could not be put together: {said.splitlines()[0]}. Nothing was changed.", FAILED)
    site = env / "Lib" / "site-packages"
    failed, lacking = "", []
    if agreed:
        failed = _from_the_internet(env, others, whole, build, links)
        if not failed:
            _say("Checking every file that came...")
    else:
        lacking = _from_cache(env, whole, build, links)
    fresh = [*others, *whole] if not links else others if agreed else []
    r = packages.check(contents=True, site=site, names=others, build=build)
    if not r.ok and not failed:
        mb = packages.download_mb(r.names(), build)
        _log(f"not whole: {r.text()}")
        if mb > allow_mb:
            raise Download(mb)
        _room(links, r.names(), build)
        if spoiled := [n for n in r.names() if n not in lacking]:  # uv would take the same files from its cache again
            _uv(env, "cache", "clean", *spoiled)
        fresh = fresh or r.names()
        failed = _from_the_internet(env, r.names(), whole, build, links, again=True)
        r = packages.check(contents=True, site=site, names=others, build=build)
    if not r.ok:
        _log(f"not whole: {r.text()}")
        if _offline():
            raise Stop(f"{OFFLINE} Nothing was changed.", FAILED)
        what = why_not_downloaded(failed) if failed else f"Something is wrong with what came ({r.text()}). Wait a moment,"
        raise Stop(f"The library's packages could not be made complete. {what} {_again()}", FAILED)
    _carry(whole, site, links)
    r = packages.check(contents=True, site=site, names=whole, build=build)
    if not r.ok:
        raise Stop(f"The library's packages could not be made complete ({r.text()}). Nothing was changed.", FAILED)
    _say("Trying the new packages...")
    if why := start_error(site):
        raise Stop(f"The library does not start with the new packages: {why}. {_blocked()}Nothing was changed.", FAILED)
    _on_the_disk(fresh, site)


def repair(force: bool = False, allow_mb: int = 0, build: str | None = None) -> None:
    """``force``: put new packages together even if the present ones look fine. ``build``: with this
    PyTorch (default: the one that is there)."""
    rt, site = paths.runtime_dir(), packages.site_dir()
    venv, new, old = rt / "venv", rt / NEW, rt / OLD
    if not site.is_dir() and (old / "Lib" / "site-packages").is_dir():
        _clear(venv)
        _rename(old, venv)
        _log("a repair was cut off: its old packages are back")
    build = build or packages.kind()
    _drop_compiled(site, paths.code_root() / "app" / "vislib")
    whole: list[str] = []
    if site.is_dir():
        _say("Checking every file of the library's programs. On a slow drive this can take a few minutes...")
        r = packages.check(contents=True, build=build)
        if r.ok and not force:
            why = start_error(site)
            if why:  # a compiled file of Python itself?
                _drop_compiled(rt / "python")
                why = start_error(site)
            if why:
                raise Stop(f"The library's packages are complete, but it does not start: {why}. {_blocked()}"
                           + (copyinfo.REPAIR if copyinfo.is_copy() else ""), TOLD if copyinfo.is_copy() else FAILED)
            _clear(new)
            _clear(old)
            _note(build)
            return
        _log(f"packages: {r.text() or 'complete, but built anew as asked'}")
        whole = [] if force else [n for n in packages.locked(build) if n not in r.names()]
    if not (rt / "bin" / "uv.exe").is_file():
        if copyinfo.is_copy():
            raise Stop(copyinfo.REPAIR)
        raise Download(UV_MB)
    if site.is_dir() and jobs.lock_owner(paths.data_dir() / "serve.lock"):  # said now, not after a long download
        raise Stop(OPEN + _again())
    _clear(new)
    _clear(old)
    try:
        with jobs.keep_awake():
            _uv(new, "cache", "prune", log=False)  # what a uv that was ended in the middle left there, up to 3 GB
            _build(new, whole, allow_mb, build)
        _swap(venv, new, old)
        _note(build)
        for n in packages.big(packages.locked(build), build):  # its file has done its work
            for d in (paths.cache_dir() / "downloads").glob(f"{n}-*"):
                _clear(d)
    except OSError as e:
        if e.errno == 28 or getattr(e, "winerror", None) == 112:
            what = "install" if _mode["installing"] else "repair"
            raise Stop(f"There was not enough room on this drive to {what} the library. Make some room (5 GB is enough), {_again()}") from e
        raise
    finally:
        _clear(new)
        if site.is_dir():
            _clear(old)


def main(argv: list[str]) -> int:
    def value(name: str) -> str | None:
        return argv[argv.index(name) + 1] if name in argv else None
    _mode["installing"] = "--installing" in argv
    marking = _marking(False)
    try:
        repair("--force" in argv, int(value("--allow-mb") or 0), value("--kind"))
    except Download as e:
        sys.stdout.write(f"ONLINE_NEEDED_MB={e.mb}\n")
        return DOWNLOAD
    except Stop as e:
        _say(str(e))
        return e.code
    except packages.PackagesError as e:
        _say(f"The app's own files are not complete ({e}). " + (copyinfo.REPAIR if copyinfo.is_copy() else
             "Download the library again and unpack it into this folder: your pictures, tags and lists stay as they are."))
        return FAILED
    except OSError as e:
        _say(f"The {'installation' if _mode['installing'] else 'repair'} did not work: {trouble(e)}. Nothing was changed.")
        return FAILED
    finally:
        _marking(marking)
    _log("packages complete")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
