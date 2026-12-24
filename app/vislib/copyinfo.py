"""Is this library the main one or a copy on a drive?

``data/copy.json`` exists only on a copy: which library it was made from, when, what was
left out, and whether it is complete. ``drivecopy`` writes it; everything else only asks
here (cheap: one ``stat`` per question). No path is stored in it.

Two small files of the main library live in ``data/cache`` (this PC only, safe to lose):
where copies were put, and where the library was moved to.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from . import paths

FORMAT = 1
READY, UNFINISHED = "ready", "unfinished"
DAMAGED = {"state": UNFINISHED, "damaged": True}  # `read` of a file that cannot be read
NOT_HERE = "The full-size file is not on this copy."
REPAIR = ("This copy cannot repair itself. Plug the drive into the PC with the main library, choose \"Copy to a drive\" "
          "there and update the copy: whatever is damaged or missing is copied again.")
_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any] | None]] = {}


def path(root: Path | None = None) -> Path:
    return (root or paths.root()) / "data" / "copy.json"


def read(root: Path | None = None) -> dict[str, Any] | None:
    """``copy.json`` of a library folder (default: this one); None when it is not a copy. A
    file that cannot be read counts as an unfinished copy; one that names no library is not
    ours and says nothing."""
    p = paths.long_path(path(root))
    try:
        st = os.stat(p)
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _CACHE.get(p)
        if hit is None or hit[0] != stamp:
            with open(p, encoding="utf-8") as f:
                try:
                    d = json.load(f)
                except ValueError:
                    d = None
            hit = (stamp, dict(DAMAGED) if not isinstance(d, dict) else d if d.get("library_id") else None)
            _CACHE[p] = hit
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:  # the drive did not answer this time: that says nothing about the next
        return dict(DAMAGED)
    return hit[1]


def is_copy() -> bool:
    return read() is not None


def left_out(root: Path | None = None) -> dict[str, str]:
    """The parts that are not on this copy: id -> title ({} on the main library)."""
    rows = (read(root) or {}).get("left_out") or []
    return {str(r["id"]): str(r["title"]) for r in rows if isinstance(r, dict) and r.get("id") and r.get("title")}


def part_of(relpath: str) -> str:
    """The part an original belongs to, from its place under ``sources/``: ``books``,
    ``films``, ``folders/My pictures``..."""
    first, _, rest = relpath.partition("/")
    return f"folders/{rest.partition('/')[0]}" if first == "folders" else first


def why_not_open() -> str | None:
    """Why this library must not be opened yet, for the user, or None."""
    d = read()
    if d is None or d.get("state") == READY:
        return None
    if d.get("damaged"):
        return ("A small file of this copy (data\\copy.json) cannot be read, so the copy cannot be opened. Try once more. If that "
                'does not help, plug the drive into the PC with the main library and choose "Copy to a drive" there: it finds what '
                "you changed on this copy, and repairs it.")
    if d.get("kind") == "move":
        return ("The library is still being moved to this folder. Open the library in its old place, choose "
                '"Copy to a drive", and let the move go on from where it stopped.')
    text = ("This copy of the library is not finished, so it cannot be opened yet. Plug the drive into the PC with "
            'the main library, choose "Copy to a drive" there, and the copy goes on from where it stopped.')
    if d.get("last_source_id") is not None:  # only an update was cut off: its data is whole
        text += " If that library is gone for good, this copy can take its place: docs\\troubleshooting.md tells how."
    return text


def day(stamp: str) -> str:
    """"22 Dec 2026" from a stored time (UTC), as the calendar here says it; "" when it is none."""
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%d %b %Y").lstrip("0")
    except (ValueError, OSError, OverflowError):
        return ""


def public(root: Path | None = None) -> dict[str, Any] | None:
    """What the app shows about a copy (``/api/health``, the list of drives); None: no copy."""
    d = read(root)
    if d is None:
        return None
    where = root or paths.root()
    at = f"{str(where)[0].upper()}:" if str(where)[1:2] == ":" else where.name
    return {"made_at": d.get("made_at"), "updated_at": d.get("updated_at"), "state": d.get("state") or UNFINISHED,
            "left_out": list(left_out(root).values()), "name": where.name or at,
            "label": " · ".join(x for x in (f"Copy on {at}", day(str(d.get("updated_at") or d.get("made_at") or ""))) if x)}


# ------------------------------------------------------------------ this PC's notes (data/cache)

def _note(name: str) -> Path:
    return paths.cache_dir() / f"copy-{name}.json"


def _read_note(name: str) -> dict[str, Any]:
    try:
        d = json.loads(_note(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _write_note(name: str, d: dict[str, Any]) -> None:
    f = _note(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, f)


def places() -> list[Path]:
    """Folders this library was copied to before (a hint: they may be gone by now)."""
    return [Path(p) for p in _read_note("places").get("folders", []) if isinstance(p, str)]


def remember(folder: Path) -> None:
    old = [str(p) for p in places() if not paths.same_path(p, folder)]
    _write_note("places", {"folders": [str(folder), *old][:20]})


def moved() -> dict[str, Any] | None:
    """Where this library was moved to ({"to", "at"}), or None. Opening it here anyway:
    ``forget_move``."""
    d = _read_note("moved")
    return d if d.get("to") else None


def set_moved(folder: Path, at: str) -> None:
    _write_note("moved", {"to": str(folder), "at": at})


def forget_move() -> None:
    _note("moved").unlink(missing_ok=True)
