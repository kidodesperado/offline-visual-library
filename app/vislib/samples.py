"""The sample pictures of the app (``app/samples``): something to try the library with.

They come in like files that the user adds (``vislib.inbox``): films and games get their titles from
the data file in their folder, books go to the books, and the other folders to Folders, with the name
they have. A sample is known by its contents (SHA-256), so one that the user removed is not in the
library, wherever it lay, and can be added again.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import inbox, log, models, paths
from .trouble import told
from .importers.base import media_of, walk_files

LABEL, BY = "Sample pictures", "samples"  # of an add
KINDS = {"image": "pictures", "video": "videos", "book": "books"}
_LOCK = threading.Lock()  # one add at a time, however often the button is pressed
_KNOWN: dict[Path, tuple[Sample, ...]] = {}


@dataclass(frozen=True)
class Sample:
    path: str  # below app/samples, "/" between
    media: str  # image | video | book, or sidecar: a data file
    size: int
    mtime_ns: int
    sha256: str


def folder() -> Path:
    return paths.code_root() / "app" / "samples"


def _all() -> tuple[Sample, ...]:
    """Every sample with its data files; read once per process. Empty where the samples are not:
    a copy on a drive is made without them."""
    top = folder()
    if not _KNOWN.get(top):
        found = []
        try:
            for p in walk_files(top) if top.is_dir() else ():
                media, st = media_of(p), os.stat(paths.long_path(p))
                if media in KINDS or media == "sidecar":
                    found.append(Sample(p.relative_to(top).as_posix(), media, st.st_size, st.st_mtime_ns,
                                        models.sha256_file(p) if media in KINDS else ""))
        except OSError as e:  # looked at again the next time
            log.get("vislib.samples").warning("the sample pictures cannot be read: %s", told(e))
            return ()
        _KNOWN[top] = tuple(found)
    return _KNOWN[top]


def _here(conn: sqlite3.Connection) -> dict[str, int]:
    """The samples that are in the library: SHA-256 -> item."""
    sums = [s.sha256 for s in _all() if s.sha256]
    return {str(r[0]): int(r[1]) for r in conn.execute(
        "SELECT s.sha256, i.id FROM source_files s JOIN items i ON i.source_file_id = s.id "  # noqa: S608 - only question marks
        f"WHERE s.sha256 IN ({','.join('?' * len(sums))}) AND s.status <> 'missing' AND i.kind IN ('image', 'video', 'book')", sums)}


def _adds() -> dict[str, str]:
    """The adds of samples: id -> state. One that says "importing" although no program imports was
    cut off."""
    found = {x: str(b["state"]) for x in inbox.ids() if (b := inbox.read(x)) and b.get("by") == BY}
    return found if "importing" not in found.values() or inbox.at_work() else {
        x: "stopped" if s == "importing" else s for x, s in found.items()}


def state(conn: sqlite3.Connection) -> dict[str, Any]:
    """What there is (``pictures``, ``videos``, ``books``, ``bytes``), how much of it is in the library
    (``state``: none | adding | some | all), and as which items (``ids``)."""
    files, here = [s for s in _all() if s.sha256], _here(conn)
    counts = {name: sum(s.media == media for s in files) for media, name in KINDS.items()}
    word = ("adding" if {"queued", "importing"} & set(_adds().values()) else "none" if not here
            else "all" if all(s.sha256 in here for s in files) else "some")
    return {**counts, "bytes": sum(s.size for s in files), "state": word, "ids": sorted(set(here.values()))}


def add(conn: sqlite3.Connection, library: int | None = None, box: inbox.Inbox | None = None) -> str:
    """Put those that are not in the library into the inbox, ready to be imported; returns the id of
    the add. ``library``: its size now, if that is known. ``inbox.AddError`` when there is nothing to do."""
    box = box or inbox.Inbox()
    with _LOCK:
        now = state(conn)
        if now["state"] == "adding":
            raise inbox.AddError(409, "The sample pictures are being added right now.")
        if not any(now[k] for k in KINDS.values()):
            raise inbox.AddError(409, "The sample pictures are not in this folder. A copy on a drive is made without them.")
        if now["state"] == "all":
            raise inbox.AddError(409, "The sample pictures are in the library already.")
        here = _here(conn)
        for old, what in _adds().items():
            if what == "stopped":  # this one takes its place
                box.drop(old)
        new = [s for s in _all() if s.sha256 and s.sha256 not in here]
        around = {d for s in new for d in _folders(s.path)}
        send = [*new, *(s for s in _all() if not s.sha256 and s.path.rpartition("/")[0] in around)]
        b, said = box.create([{"path": s.path, "size": s.size, "mtime_ns": s.mtime_ns} for s in send], library, BY, LABEL)
        try:
            box.fill(b["id"], {r["n"]: folder() / send[r["n"]].path for r in said if r["ok"]})
            box.start(b["id"])
        except BaseException:
            box.drop(b["id"])
            raise
        return str(b["id"])


def _folders(path: str) -> list[str]:
    """The folder a file lies in, and those around it: a data file there can be about it."""
    out = [path.rpartition("/")[0]]
    while out[-1]:
        out.append(out[-1].rpartition("/")[0])
    return out
