"""`vl relocate-check`: do all stored paths resolve under the
current root? Read-only: it never writes the database or data/.last_root.

``note_root()`` is the one that writes data/.last_root: the server's start and
`vl doctor --fix` call it. The file is only information; no start depends on it.

Checks every path stored in the database (``source_files.relpath`` today; later tables
add theirs to ``STORED_PATHS``): it must be a valid root-relative POSIX path, must not
look absolute, and the file must exist under the current root. Rows already marked
``missing`` are counted apart (the user knows about them).
"""

from __future__ import annotations

import os
import re
import sqlite3
from typing import Any

from . import db, log, paths

# (table, root_key column or fixed key, relpath column, status column or None)
STORED_PATHS: tuple[tuple[str, str, str, str | None], ...] = (
    ("source_files", "root_key", "relpath", "status"),
)
_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:|[\\/]{2}|/)")
MAX_LISTED = 20


def note_root() -> str | None:
    """Remember where the library is now. Returns the folder it was opened in before when that
    is another one; None when it is the same folder (also through another drive letter or a
    link) or the first start. A drive that cannot be written to is no error."""
    from . import handcopy  # noqa: PLC0415

    handcopy.look()  # is this folder a copy made by hand? Only the place noted down so far can tell
    cur, last = str(paths.root()), paths.read_last_root()
    if last is not None and paths.same_path(last, cur):
        return None
    moved = last is not None and not paths.same_real_path(last, cur)
    logger = log.get("vislib.relocate")
    try:
        paths.write_last_root()
    except (OSError, ValueError) as e:
        logger.warning("data/.last_root cannot be written: %s", e)
    if moved:
        logger.info("the library is at a new place: %s (it was in %s)", cur, last)
    return last if moved else None


def check() -> dict[str, Any]:
    root = paths.root()
    last = paths.read_last_root()
    out: dict[str, Any] = {
        "root": str(root),
        "last_root": last,
        "moved": bool(last) and not paths.same_path(last, root),
        "db": db.db_path().exists(),
        "checked": 0,
        "missing": [], "missing_count": 0,
        "known_missing_count": 0,
        "bad": [], "bad_count": 0,
    }
    if out["db"]:
        conn = db.connect(readonly=True)
        try:
            for table, key_col, rel_col, status_col in STORED_PATHS:
                _check_table(conn, table, key_col, rel_col, status_col, out)
        finally:
            conn.close()
    out["ok"] = out["bad_count"] == 0 and out["missing_count"] == 0
    return out


def _check_table(conn: sqlite3.Connection, table: str, key_col: str, rel_col: str,
                 status_col: str | None, out: dict[str, Any]) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
        return
    cols = f"id, {key_col}, {rel_col}" + (f", {status_col}" if status_col else "")
    for row in conn.execute(f"SELECT {cols} FROM {table}"):  # noqa: S608 - names from STORED_PATHS
        out["checked"] += 1
        rid, key, rel = row[0], row[1], row[2]
        status = row[3] if status_col else None
        where = f"{table}#{rid}"
        if not isinstance(rel, str) or _ABSOLUTE.match(rel):
            _note(out, "bad", f"{where}: absolute or invalid stored path {rel!r}")
            continue
        try:
            p = paths.from_rel(key, rel)
        except paths.PathError as e:
            _note(out, "bad", f"{where}: {e}")
            continue
        if not os.path.exists(paths.long_path(p)):
            if status == "missing":
                out["known_missing_count"] += 1
            else:
                _note(out, "missing", f"{key}/{rel}")


def _note(out: dict[str, Any], kind: str, text: str) -> None:
    out[f"{kind}_count"] += 1
    if len(out[kind]) < MAX_LISTED:
        out[kind].append(text)
