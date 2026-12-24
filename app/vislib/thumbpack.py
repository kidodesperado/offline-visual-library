"""All thumbnails of a copy in a few files.

A flash drive writes 20 to 100 small files a second and gives each at least one whole block
(128 KB on a big stick), so 100,000 thumbnails would take an hour and eight times their
size. On a copy they lie in ``data/pack/thumbs-<n>.db`` instead: one small SQLite file per
``PER_FILE`` item ids, only ever read. A picture's own file in ``data/thumbs`` comes first
(``stages.media`` asks here only when there is none), so what the copy makes itself wins.
The main library has no such folder.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import log, paths

PER_FILE = 4000  # item ids per file, about 60 MB: an update sends only the files that changed
PAGE = 2048  # bytes; bigger pages waste more room between the pictures (measured: 3 %, 11 % with 8192)
READERS = 8  # threads that read the loose files: the virus scanner looks at each one first


def folder(root: Path | None = None) -> Path:
    return (root or paths.root()) / "data" / "pack"


def file_name(n: int) -> str:
    return f"thumbs-{n:04d}.db"


def file_of(item_id: int, root: Path | None = None) -> Path:
    return folder(root) / file_name(item_id // PER_FILE)


def _open(p: Path) -> sqlite3.Connection:
    lp = paths.long_path(p)
    if lp.startswith("\\\\?\\"):  # SQLite URIs cannot carry the long-path prefix
        conn = sqlite3.connect(lp)
        conn.execute("PRAGMA query_only = ON")
        return conn
    return sqlite3.connect(f"{Path(lp).as_uri()}?mode=ro&immutable=1", uri=True)


def read(item_id: int) -> tuple[bytes, str] | None:
    """The thumbnail and its type ("webp" or "jpg"), or None. Opened for each question (0.1 ms):
    no file stays open, so the drive can be taken out at any time."""
    p = file_of(item_id)
    if not os.path.isfile(paths.long_path(p)):
        return None
    try:
        conn = _open(p)
        try:
            r = conn.execute("SELECT data, ext FROM thumbs WHERE id = ?", (item_id,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error as e:
        log.get("vislib.thumbpack").warning("%s cannot be read: %s", p.name, e)
        return None
    return (bytes(r[0]), str(r[1])) if r else None


def _file(p: str) -> bytes | None:
    try:
        with open(paths.long_path(p), "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None  # made again right now: the next update brings it


def build(out: Path, loose: Mapping[int, str], old: Path | None = None) -> None:
    """Write one pack file: the thumbnails ``loose`` (id -> file), over those of ``old`` (the
    library's own pack file, when this library was moved and has one)."""
    out.unlink(missing_ok=True)
    conn = sqlite3.connect(out)
    try:
        conn.execute(f"PRAGMA page_size = {PAGE}")
        conn.execute("PRAGMA journal_mode = OFF")  # a new file: a broken one is simply built again
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("CREATE TABLE thumbs (id INTEGER PRIMARY KEY, ext TEXT NOT NULL, data BLOB NOT NULL)")
        have: dict[int, tuple[str, bytes] | None] = dict.fromkeys(loose)
        if old is not None:
            src = _open(old)
            try:
                have.update({r[0]: (r[1], r[2]) for r in src.execute("SELECT id, ext, data FROM thumbs")
                             if r[0] not in loose})
            finally:
                src.close()
        with ThreadPoolExecutor(READERS) as pool:
            for i, raw in zip(loose, pool.map(_file, loose.values()), strict=True):
                have[i] = (loose[i].rpartition(".")[2], raw) if raw is not None else None
        conn.executemany("INSERT INTO thumbs (id, ext, data) VALUES (?, ?, ?)",
                         ((i, *row) for i, row in sorted(have.items()) if row is not None))
        conn.commit()
    finally:
        conn.close()
