"""Are the library's packages complete, and which build of PyTorch is among them?

The app runs the packages in ``runtime/venv/Lib/site-packages`` where they are, also after the
folder moved, so a move no longer rebuilds them: this check finds a copy or an install that is
not whole. Every package of ``app/uv.lock`` must be there in its locked version, with all the
files its own list (``RECORD``) names, in the right size. What the app runs without
(:func:`optional`) may be missing.

PyTorch comes in two builds, and ``app/uv.lock`` holds both: ``cuda`` for a PC with an NVIDIA card
the library can use, ``cpu`` for every other one (a much smaller download). A library has one of
them (:func:`kind`). Two small files in ``runtime/`` say what was put together there
(:func:`note`): ``pytorch.txt`` which build, ``installed.txt`` for which ``app/uv.lock``, so that a
start sees at once when the app's files were updated (:func:`behind`).

`vl doctor` and the repair (``vislib.repair``) ask it. Only the standard library here: this has to
work when the packages are what is missing.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import os
import re
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import copyinfo, gpu, paths
from .trouble import said

# C++ headers, link libraries, debug symbols, type stubs and the packages' own tests. The copy
# on a drive leaves them out, so a missing one is no damage.
OPTIONAL_DIRS = frozenset({"include", "share", "test", "tests"})
OPTIONAL_SUFFIXES = (".h", ".hpp", ".cuh", ".lib", ".pdb", ".pyi")
KINDS = ("cuda", "cpu")  # the builds of PyTorch: the extras of app/pyproject.toml
KIND_NOTE, LOCK_NOTE = "pytorch.txt", "installed.txt"  # in runtime/
# bytes: what PyTorch's own index does not say in app/uv.lock. Another version is another line here.
NO_SIZE = {"torch 2.15.0+cu132": 2_108_273_925, "torchvision 0.29.2+cu132": 6_603_299,
           "torch 2.15.0+cpu": 126_627_285, "torchvision 0.29.2+cpu": 1_379_232}
UNKNOWN, BIG = 50 * 2**20, 100 * 2**20  # bytes of a download: a guess, and what is very large
NOT_INSTALLED = 77  # exit code of vl.cmd and vl serve: Start Library.bat starts the installer then
BEHIND = "The app's files were updated, and now its packages must follow: Start Library.bat does that."


class PackagesError(RuntimeError):
    """app/uv.lock is missing or cannot be read."""


@dataclass(frozen=True)
class Wheel:
    """The one file a package is installed from."""

    version: str
    url: str
    sha256: str
    size: int


@dataclass
class Report:
    total: int = 0
    missing: list[str] = field(default_factory=list)
    wrong: dict[str, str] = field(default_factory=dict)  # name -> the versions found and wanted
    damaged: dict[str, list[str]] = field(default_factory=dict)  # name -> files missing or cut short

    @property
    def ok(self) -> bool:
        return not (self.missing or self.wrong or self.damaged)

    def names(self) -> list[str]:
        return sorted({*self.missing, *self.wrong, *self.damaged})

    def text(self) -> str:
        parts = []
        if self.missing:
            parts.append("missing: " + ", ".join(self.missing[:10]))
        if self.wrong:
            parts.append("other version: " + ", ".join(f"{n} {v}" for n, v in list(self.wrong.items())[:10]))
        if self.damaged:
            parts.append("incomplete: " + ", ".join(
                f"{n} ({len(f)} file{'s' if len(f) > 1 else ''}, {f[0]})" for n, f in list(self.damaged.items())[:10]))
        return "; ".join(parts)


def site_dir() -> Path:
    return paths.runtime_dir() / "venv" / "Lib" / "site-packages"


def optional(rel: str) -> bool:
    """Does the app run without this file of a package (path under site-packages)?"""
    parts = rel.replace("\\", "/").lower().split("/")
    return not OPTIONAL_DIRS.isdisjoint(parts[:-1]) or parts[-1].endswith(OPTIONAL_SUFFIXES)


def canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _lock_file() -> Path:
    return paths.code_root() / "app" / "uv.lock"


def _lock(build: str | None = None) -> dict[str, dict[str, Any]]:
    """name -> its entry, for every package app/uv.lock pins for Windows with this build of PyTorch
    (default: the one this library has)."""
    try:
        with _lock_file().open("rb") as fh:
            entries = tomllib.load(fh).get("package", [])
    except FileNotFoundError:
        raise PackagesError("app/uv.lock missing") from None
    except (OSError, ValueError) as e:
        raise PackagesError(f"app/uv.lock unreadable: {said(e)}") from e
    ours = [p for p in entries if {"virtual", "editable"} & set(p.get("source", {}))]  # the project itself
    extras = ours[0].get("optional-dependencies", {}) if ours else {}
    # the lock names a version only where it has several of one package
    chosen = {canon(str(d["name"])): d.get("version") for d in extras.get(build or kind(), [])} if extras else {}
    out = {}
    for pkg in entries:
        name = canon(str(pkg["name"]))
        if pkg in ours or "sys_platform != 'win32'" in str(pkg.get("resolution-markers", "")):
            continue
        if chosen.get(name) in (None, pkg.get("version")):
            out[name] = pkg
    return out


def locked(build: str | None = None) -> dict[str, str]:
    """name -> version"""
    return {n: str(pkg.get("version", "")) for n, pkg in _lock(build).items()}


def _wheels(name: str, pkg: dict[str, Any]) -> list[Wheel]:
    """Those of a package that a 64-bit Windows can use; size 0: not known."""
    version = str(pkg.get("version", ""))
    return [Wheel(version, str(w.get("url", "")), str(w.get("hash", "")).removeprefix("sha256:"),
                  int(w.get("size") or NO_SIZE.get(f"{name} {version}", 0)))
            for w in pkg.get("wheels", []) if re.search(r"win_amd64\.whl|none-any\.whl", str(w.get("url") or w))]


def download_mb(names: Iterable[str], build: str | None = None) -> int:
    """How much is downloaded at most to install these packages."""
    lock = _lock(build)
    return sum(max((w.size or UNKNOWN for w in _wheels(n, lock.get(n, {}))), default=UNKNOWN) for n in names) // 2**20 + 1


def big(names: Iterable[str], build: str | None = None) -> dict[str, Wheel]:
    """name -> its file, for those of these packages that are very large downloads."""
    lock = _lock(build)
    found = {n: _wheels(n, lock.get(n, {})) for n in names}
    return {n: w[0] for n, w in found.items() if len(w) == 1 and w[0].size >= BIG and w[0].sha256 and w[0].url}


def _installed(site: Path) -> dict[str, dict[str, Path]]:
    """name -> {version: its .dist-info folder}"""
    out: dict[str, dict[str, Path]] = {}
    for info in site.glob("*.dist-info"):
        name, _, version = info.name.removesuffix(".dist-info").partition("-")
        out.setdefault(canon(name), {})[version] = info
    return out


def _same(a: str, b: str) -> bool:
    """2.15.0+cpu is another one than 2.15.0+cu132, but where only one of the two names its build it
    is the same version."""
    return a == b if ("+" in a) == ("+" in b) else a.split("+")[0] == b.split("+")[0]


def _sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return base64.urlsafe_b64encode(hashlib.file_digest(fh, "sha256").digest()).rstrip(b"=").decode()


def _record(site: Path, info: str) -> list[list[str]]:
    """[file, digest, size] of a package's files, as Windows writes the path; [] when the list
    itself is damaged. Its starters (../../Scripts) are left out: nobody uses them."""
    try:
        with open(os.path.join(_deep(site), info, "RECORD"), encoding="utf-8", newline="") as fh:
            rows = [r for r in csv.reader(fh) if r]
    except (OSError, ValueError, csv.Error):
        return []
    return [[r[0].replace("/", os.sep), r[1], r[2]] for r in rows if len(r) == 3 and not r[0].startswith("..")]


def _deep(site: Path) -> str:
    """In a deep folder the longest names pass what Windows' normal calls can open."""
    return paths.long_path(site, always=True)


def _damaged(site: Path, info: str, contents: bool) -> list[str]:
    """The files of one package that are missing or have another size (with ``contents`` also
    those with other bytes: a power cut can leave a file of the right size full of zeros)."""
    base, bad = _deep(site), []
    rows = _record(site, info)
    for rel, digest, size in rows:
        if optional(rel):
            continue
        f = os.path.join(base, rel)
        try:
            if size and os.stat(f).st_size != int(size):
                bad.append(rel)
            elif contents and digest.startswith("sha256=") and _sha256(f) != digest[7:]:
                bad.append(rel)
        except (OSError, ValueError):
            bad.append(rel)
    return [b.replace(os.sep, "/") for b in bad] if rows else [f"{info}/RECORD"]


def check(files: bool = True, contents: bool = False, site: Path | None = None, names: Iterable[str] | None = None,
          build: str | None = None) -> Report:
    """Compare what is installed with app/uv.lock; ``files``: also every file of every package
    (about 0.2 s for 22,000 files on an SSD); ``contents``: read them all as well (about 5 s).
    ``site``: another folder of packages than the one in use; ``names``: only these packages;
    ``build``: the PyTorch that has to be there (default: the one that is)."""
    site = site or site_dir()
    here, only = _installed(site), None if names is None else set(names)
    r = Report()
    for name, version in locked(build).items():
        if only is not None and name not in only:
            continue
        r.total += 1
        found = here.get(name)
        if not found:
            r.missing.append(name)
        elif len(found) > 1 or not _same(next(iter(found)), version):
            r.wrong[name] = f"{' and '.join(sorted(found))} (lock {version})"
        elif files and (bad := _damaged(site, next(iter(found.values())).name, contents)):
            r.damaged[name] = bad
    return r


def files_of(names: Iterable[str], site: Path | None = None) -> Iterator[str]:
    """The files of these packages that are there, their lists included."""
    site = site or site_dir()
    here, base = _installed(site), _deep(site)
    for n in names:
        for info in here.get(n, {}).values():
            rows = {rel for rel, _, _ in _record(site, info.name)} | {os.path.join(info.name, "RECORD")}
            yield from (rel for rel in rows if os.path.isfile(os.path.join(base, rel)))


# ------------------------------------------------------------------ which PyTorch, and is it up to date?

def kind() -> str:
    """Which build of PyTorch this library has: "cuda" or "cpu". Without a PyTorch: which one the
    installer chose, and before the installation the one that fits this PC."""
    versions = _installed(site_dir()).get("torch", {})
    if versions:
        return "cuda" if any("+cu" in v for v in versions) else "cpu"
    try:
        word = (paths.runtime_dir() / KIND_NOTE).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        word = ""
    return word if word in KINDS else "cpu" if gpu.why_not(gpu.card()) else "cuda"


def _lock_sum() -> str:
    with _lock_file().open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def note(build: str) -> None:
    """The packages are complete: write down for which app/uv.lock, and with which PyTorch."""
    for name, text in ((KIND_NOTE, build), (LOCK_NOTE, _lock_sum())):
        f = paths.runtime_dir() / name
        part = f.with_name(f"{name}.{os.getpid()}.part")
        try:
            part.write_text(text + "\n", encoding="utf-8", newline="\n")
            os.replace(part, f)
        finally:
            part.unlink(missing_ok=True)


def behind() -> bool:
    """Was the app updated, and does it need other packages than the ones that are here? Every start
    asks this, before it imports anything of them: normally that is one look at two small files. A
    copy on a drive brings its packages along and has no installer, so it is never told to install."""
    if paths.testing() or copyinfo.is_copy():  # tests never write the runtime
        return False
    try:
        if (paths.runtime_dir() / LOCK_NOTE).read_text(encoding="utf-8").strip() == _lock_sum():
            return False
    except (OSError, UnicodeDecodeError):
        pass  # no note yet: somebody ran `vl uv sync` by hand
    try:
        if not check(files=False).ok:
            return True
        note(kind())
    except (OSError, PackagesError):
        pass  # the doctor says what is wrong with them
    return False
