"""Path model.

* ``code_root()``: the folder holding ``library.toml`` found by walking up from this
  file. Never the current directory, never a stored value.
* ``root()``: the library root used for data. It is ``code_root()``, except under
  ``VL_TESTING=1`` where it is ``VL_ROOT`` (the temp root of the test fixture).
* Every stored path is ``(root_key, relpath)``: ``root_key`` in sources/data/models,
  ``relpath`` with forward slashes, Unicode NFC.
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path, PurePosixPath  # noqa: F401

ROOT_KEYS = ("sources", "data", "models")
LONG_PATH_LIMIT = 240


class PathError(ValueError):
    """A path is outside the library or cannot be stored."""


class TestingSafetyError(PathError):
    """A test tried to reach the real library or a real watch folder."""

    __test__ = False  # not a pytest test class


# conftest.py sets this for its process: from then on the real library is never the answer, whatever
# a test does to ``testing`` or the environment, also in a thread that outlives its test.
IN_TESTS = False


def testing() -> bool:
    return os.environ.get("VL_TESTING") == "1"


def code_root() -> Path:
    # abspath, not resolve(): keep the form the wrappers see (%~dp0), so a root reached
    # through a junction, symlink or subst drive compares equal to data/.last_root.
    here = Path(os.path.abspath(__file__)).parent
    for p in (here, *here.parents):
        if (p / "library.toml").is_file():
            return p
    raise PathError(f"library.toml not found above {here}")


def root() -> Path:
    if testing() or IN_TESTS:
        env = os.environ.get("VL_ROOT")
        if not env:
            raise TestingSafetyError("VL_TESTING=1 but VL_ROOT is not set (tests must use a temp root)")
        r = Path(os.path.abspath(env))
        if overlaps_real(r, code_root()):
            raise TestingSafetyError(f"VL_TESTING=1: refusing the real library root {r}")
        return r
    return code_root()


def runtime_dir() -> Path:
    """The runtime always belongs to the code, also under tests."""
    return code_root() / "runtime"


def sources_dir() -> Path:
    return root() / "sources"


def data_dir() -> Path:
    return root() / "data"


def models_dir() -> Path:
    return root() / "models"


def logs_dir() -> Path:
    return data_dir() / "logs"


def cache_dir() -> Path:
    return data_dir() / "cache"


def base_dir(root_key: str) -> Path:
    if root_key not in ROOT_KEYS:
        raise PathError(f"unknown root key {root_key!r}")
    return root() / root_key


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def rel_key(relpath: str) -> str:
    """Case-insensitive key of a stored relpath (Windows names ignore case): NFC, then casefold."""
    return nfc(nfc(relpath).casefold())


def strip_long_prefix(s: str) -> str:
    r"""``\\?\UNC\srv\x`` -> ``\\srv\x``; ``\\?\C:\x`` -> ``C:\x``."""
    if s.startswith(("\\\\?\\UNC\\", "//?/UNC/")):
        return "\\\\" + s[8:]
    if s.startswith(("\\\\?\\", "//?/")):
        return s[4:]
    return s


def _norm(p: Path | str) -> str:
    """Comparable form: no \\\\?\\ prefix, normalised, lower case, NO trailing separator
    (a drive root "Q:\\" and "Q:" both become "q:", the form .last_root stores)."""
    s = os.path.normpath(strip_long_prefix(str(p)))
    s = os.path.normcase(s).rstrip("\\/")
    return nfc(s)


def same_path(a: Path | str, b: Path | str) -> bool:
    """Case-insensitive comparison of two absolute paths (Windows rules), lexical."""
    return _norm(a) == _norm(b)


def real(p: Path | str) -> str:
    """Where a path leads: junctions, symlinks and subst drives resolved. ``os.path.realpath``
    raises for a drive that is damaged or locked (BitLocker), and such a drive may only be the
    place where the library was last: then the path as it is written is the answer."""
    s = strip_long_prefix(str(p))
    try:
        return os.path.realpath(s)
    except (OSError, ValueError):
        return os.path.abspath(s)


def same_real_path(a: Path | str, b: Path | str) -> bool:
    """Like same_path, after resolving junctions, symlinks and subst drives."""
    return _norm(real(a)) == _norm(real(b))


def is_within(child: Path | str, parent: Path | str) -> bool:
    c = _norm(child)
    p = _norm(parent)
    return c == p or c.startswith(p + os.sep)


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def overlaps_real(a: Path | str, b: Path | str) -> bool:
    """True when a and b are the same folder or one contains the other, however they
    are spelled: junctions, symlinks, subst drives, 8.3 short names, \\\\.\\ and UNC
    admin-share forms (realpath plus a samefile walk over the ancestors)."""
    sa, sb = strip_long_prefix(str(a)), strip_long_prefix(str(b))
    ra, rb = real(sa), real(sb)
    for x in (sa, ra):
        for y in (sb, rb):
            if is_within(x, y) or is_within(y, x):
                return True
    for start, other in ((ra, rb), (rb, ra)):
        cur = Path(start)
        for anc in (cur, *cur.parents):
            if _same_file(str(anc), other):
                return True
    return False


def to_rel(path: Path | str) -> tuple[str, str]:
    """Absolute path under the library -> (root_key, NFC POSIX relpath)."""
    p = Path(os.path.abspath(strip_long_prefix(str(path))))
    for key in ROOT_KEYS:
        base = base_dir(key)
        if is_within(p, base):
            rel = os.path.relpath(p, base)
            if rel == ".":
                raise PathError(f"{p} is the {key} folder itself, not a file in it")
            return key, nfc(PurePosixPath(*Path(rel).parts).as_posix())
    raise PathError(f"{p} is not inside sources/, data/ or models/ of {root()}")


def from_rel(root_key: str, relpath: str) -> Path:
    """(root_key, relpath) -> absolute path under the current root.

    Stored paths use forward slashes only: a backslash, a colon (drive or stream),
    an empty, "." or ".." part, or a leading slash is refused.
    """
    rel = nfc(relpath)
    if not rel or "\\" in rel or ":" in rel or rel.startswith("/"):
        raise PathError(f"bad stored path {relpath!r}")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise PathError(f"bad stored path {relpath!r}")
    base = base_dir(root_key)
    out = base.joinpath(*parts)
    if not is_within(out, base) or same_path(out, base):
        raise PathError(f"stored path {relpath!r} escapes {root_key}/")
    return out


def units(s: str) -> int:
    """The length of a name or path as Windows counts it: an emoji is two."""
    return len(s) if s.isascii() else len(s.encode("utf-16-le", "surrogatepass")) // 2


def can_be_kept(name: str) -> bool:
    """Can a name be written down (in the database, in a file)? One with half a character cannot:
    some download programs cut a long title in the middle of an emoji, and Windows allows it."""
    return name.isascii() or not any("\ud800" <= c <= "\udfff" for c in name)


def printable(text: str) -> str:
    """The same text with "?" for half characters."""
    return text.encode("utf-8", "replace").decode("utf-8")


def long_path(p: Path | str, always: bool = False) -> str:
    r"""String for OS calls that works past MAX_PATH on Windows (``\\?\`` prefix). ``always``:
    also for a short path, for walking a folder that may hold longer ones."""
    s = os.path.abspath(str(p))
    if os.name != "nt" or (not always and units(s) < LONG_PATH_LIMIT) or s.startswith("\\\\?\\"):
        return s
    if s.startswith("\\\\"):
        return "\\\\?\\UNC\\" + s[2:]
    return "\\\\?\\" + s


def last_root_file() -> Path:
    return data_dir() / ".last_root"


def read_last_root() -> str | None:
    """The folder the library was last opened in; None when that is unknown (no file, or one a
    power cut left empty or full of zeros)."""
    try:
        text = last_root_file().read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if text and "\0" not in text else None


def write_last_root() -> None:
    """One line, UTF-8 without BOM, no trailing backslash, no \\?\\ prefix; written
    whole or not at all."""
    f = last_root_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    part = f.with_name(f"{f.name}.{os.getpid()}.part")
    try:
        part.write_text(str(root()).rstrip("\\/"), encoding="utf-8", newline="")
        os.replace(part, f)
    finally:
        part.unlink(missing_ok=True)
