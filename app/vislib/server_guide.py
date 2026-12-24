"""Routes of the page Getting started.

- ``GET    /api/guide``              is the library empty, the sample pictures, the two downloads, the graphics card
- ``POST   /api/guide/samples``      add the sample pictures; the id of the add (``GET /api/add`` says how far it is)
- ``POST   /api/guide/parts/{id}``   download ``search`` or ``descriptions`` (or let it wait for the other one)
- ``DELETE /api/guide/parts/{id}``   stop that; what has arrived is used the next time

The work is done in ``samples`` and ``parts``. The page asks for the first one every second while
something is on its way, so it only looks at a few small things.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException

from . import copyinfo, db, describe, inbox, log, parts, samples, vectors
from .stages import describe as describe_stage


@dataclass(frozen=True)
class Guide:
    """What the routes need from the running server."""

    read: Callable[[], AbstractContextManager[sqlite3.Connection]]
    box: inbox.Inbox
    start_add: Callable[[str], bool]  # queue a started add; False: the library is closing
    library_bytes: Callable[[], int | None]  # the library's size, if it is known at the moment
    downloads: parts.Downloads


def router(g: Guide, api: str = "/api") -> APIRouter:
    r = APIRouter(prefix=api)

    def known(part: str) -> str:
        if part not in parts.PARTS:
            raise HTTPException(404, "There is no such download.")
        return part

    @r.get("/guide")
    def guide() -> dict[str, Any]:
        with g.read() as c:
            empty = c.execute("SELECT 1 FROM items WHERE hidden = 0 LIMIT 1").fetchone() is None
            shown = samples.state(c)
        return {"empty": empty, "samples": shown, "parts": g.downloads.parts(), "card": parts.card(), "is_copy": copyinfo.is_copy()}

    @r.post("/guide/samples", status_code=202)
    def add_samples() -> dict[str, Any]:
        with g.read() as c:
            batch = samples.add(c, g.library_bytes(), g.box)  # AddError: answered by the app, as for any other add
        g.start_add(batch)
        return {"batch": batch}

    @r.post("/guide/parts/{part}", status_code=202)
    def download(part: str) -> dict[str, Any]:
        try:
            g.downloads.start(known(part))
        except parts.Refused as e:
            raise HTTPException(e.status, str(e)) from e
        return guide()

    @r.delete("/guide/parts/{part}")
    def stop(part: str) -> dict[str, Any]:
        g.downloads.stop(known(part))
        return guide()

    return r


def put_to_use(part: str, update: Any, describer: Any) -> None:
    """A download is here: the library uses it at once. ``update``: ``server.Update``; ``describer``:
    ``server.Describer``, None on a server that describes nothing by itself."""
    if part == "search":
        vectors.try_again()

        def go_on() -> None:  # the pictures that are here already get what waited for the model
            while not update.start(do_import=False) and not update.stopping.wait(1):
                pass  # an update runs: it may have planned its steps before the model was here

        threading.Thread(target=go_on, name="vl-search-ready", daemon=True).start()
    elif part == "descriptions":
        describe_stage.problem_file().unlink(missing_ok=True)
        conn = db.open_db()
        try:
            describe.set_auto(conn, True)
        finally:
            conn.close()
        if describer is not None:
            describer.wake(now=True)
    log.get("vislib.server_guide").info("%s is used from now on", part)
