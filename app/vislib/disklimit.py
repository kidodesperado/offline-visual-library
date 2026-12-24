"""How big the library may grow on this PC.

``disk.budget_gb`` in library.toml was chosen at the beginning, for Windows' own drive. When the
library comes near it the user allows more in the app; that is written to machine.toml
(``[disk] budget_gb``), which belongs to this PC and does not travel with a copy. On any other
drive there is no limit but the drive itself (``config._limit_here``).
"""

from __future__ import annotations

import re
import shutil
import tomllib
from typing import Any

from . import config, diskuse, inbox, paths, watchedit

GB = 1024**3
STEP = 10  # a limit is a round number
_TABLE = re.compile(r"^[ \t]*\[[ \t]*disk[ \t]*\][ \t]*(?:#[^\n]*)?(?:\r?\n|\Z)", re.M)
_NEXT = re.compile(r"^[ \t]*\[", re.M)
_LINE = re.compile(r"^([ \t]*budget_gb[ \t]*=[ \t]*)[^\s#]+", re.M)


def used() -> int:
    """The bytes of the whole library folder (a walk of some seconds)."""
    from . import importer  # noqa: PLC0415

    return importer._folder_bytes(paths.root())  # noqa: SLF001


def most_gb(have: int) -> int:
    """The largest limit that makes sense: what is there (``have``) and what this drive can still give."""
    return max(0, int((have + inbox.free_bytes() - config.settings().disk.min_free_gb * GB) // GB))


def suggest_gb(have: int, more: int) -> int | None:
    """The next round limit under which ``more`` bytes still come in, with some room for the time
    after; None when the limit is not what is in the way, or this drive has no room for it."""
    now, need = config.settings().disk.budget_gb, (have + more) / GB
    if need <= now:
        return None
    gb = (int(need // STEP) + 1) * STEP
    gb = gb + STEP if gb - need < STEP / 2 else gb
    most = most_gb(have)
    return gb if gb <= most else most if most > need else None


def allow(gb: int, have: int | None = None) -> str:
    """Set the limit for this PC. Returns the sentence for the user; ValueError says why not. Only
    a limit this drive could never give is refused: what is free changes from minute to minute,
    and every file that comes in is held against that anyway."""
    have = used() if have is None else have
    most = int((shutil.disk_usage(paths.long_path(paths.root())).total - config.settings().disk.min_free_gb * GB) // GB)
    if gb < -(-have // GB):
        raise ValueError(f"The library takes {diskuse.words(have)} already.")
    if gb > most:
        raise ValueError(f"{paths.root().drive or 'This drive'} can give the library {most} GB at most.")
    with watchedit._LOCK:  # noqa: SLF001 - one change of machine.toml at a time
        try:
            text, machine, _ = watchedit._load()  # noqa: SLF001
            disk = machine.get("disk", {})
            if not isinstance(disk, dict):
                raise ValueError("The limit could not be saved: [disk] in machine.toml is not a table. Put that right in a text editor: docs\\troubleshooting.md tells how.")
            watchedit._store(text, _with_limit(text or "", gb), {**machine, "disk": {**disk, "budget_gb": gb}})  # noqa: SLF001
        except watchedit.WatchError as e:
            raise ValueError(f"The limit could not be saved. {e}") from e
    return f"The library may now grow to {gb} GB."


def _with_limit(text: str, gb: int) -> str:
    """machine.toml with the new limit; every other byte stays."""
    nl = "\r\n" if "\r\n" in text else "\n"
    line = f"budget_gb = {gb}"
    head = _TABLE.search(text)
    if head is None:
        gap = "" if not text else nl if text.endswith("\n") else nl * 2
        return f"{text}{gap}[disk]{nl}{line}   # GB: how big the library may grow on this PC (set in the app){nl}"
    after = _NEXT.search(text, head.end())
    end = after.start() if after else len(text)
    body, n = _LINE.subn(rf"\g<1>{gb}", text[head.end():end], count=1)
    if not n:
        body = f"{line}{nl}{body}"
        if not text[:head.end()].endswith("\n"):
            body = nl + body
    return text[:head.end()] + body + text[end:]


def refusal(have: int, more: int) -> dict[str, Any]:
    """For an answer that says "over its limit": what the button "Allow up to N GB" needs, or {}."""
    gb = suggest_gb(have, more)
    return {"limit": {"now_gb": round(config.settings().disk.budget_gb), "suggest_gb": gb}} if gb else {}


def read_back() -> float | None:
    """The limit this PC has of its own, or None (for tests and the doctor)."""
    try:
        return float(tomllib.loads((paths.root() / "machine.toml").read_text(encoding="utf-8"))["disk"]["budget_gb"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
