"""Routes for files added by hand and for the watched folders.

- ``GET    /api/add``                      the adds that still need something, the last reports, the folder names in use
- ``POST   /api/add``                      announce files (path, size, date): a new add, and per file yes or why not
- ``PUT    /api/add/{id}/files/{n}``       one file's bytes, written to the inbox as they come in
- ``POST   /api/add/{id}/start``           all files are here: import and process them (waits for its turn)
- ``DELETE /api/add/{id}``                 drop an add that has not begun, or dismiss a report
- ``GET    /api/watch``                    the watched folders and how many new files each has
- ``POST   /api/watch``                    watch one more, or put one back (Undo); ``DELETE /api/watch/{id}`` watches it no longer
- ``GET    /api/folders``                  a folder of this PC for the app's own folder chooser

The work is done in ``inbox`` (what arrives), ``importer`` and ``watchedit`` (machine.toml); the
queue is ``server.Update``. Both raise their refusals as finished sentences with a status.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from . import config, inbox, watchedit

CHUNK = 1024 * 1024  # this much of a file is in memory, never all of it
MAX_LIST = 64 * 1024 * 1024  # an announcement: 20,000 files with long names are about 6 MB
BAD_LIST = "files must be a list of {path, size, mtime}"


class Start(BaseModel):
    folders: dict[str, str] = Field(default_factory=dict, max_length=inbox.MAX_FILES)  # group -> its folder, or its title
    kinds: dict[str, str] = Field(default_factory=dict, max_length=inbox.MAX_FILES)  # group -> folders, films or games


class WatchNew(BaseModel):
    path: str = Field(max_length=32_767)
    folder: str | None = Field(None, max_length=1000)
    kind: str | None = Field(None, max_length=20)
    mode: str | None = Field(None, max_length=10)


@dataclass(frozen=True)
class Adds:
    """What the routes need from the running server."""

    box: inbox.Inbox
    counter: watchedit.Counter
    start: Callable[[str], bool]  # queue a started add; False: the library is closing
    cancel: Callable[[str], bool]  # take one that still waits out of the queue
    library_bytes: Callable[[], int | None]  # the library's size, if it is known at the moment
    wake: Callable[[], str | None]  # take up adds that nobody works on any more; the add that is being worked on


async def refused(_: Request, e: Exception) -> JSONResponse:
    """AddError and WatchError as the app's error answer."""
    skipped = getattr(e, "skipped", None)
    more: dict[str, Any] = {"skipped": skipped[:inbox.MAX_SKIPPED], "skipped_total": len(skipped)} if skipped else {}
    if getattr(e, "limit", None):
        more["limit"] = e.limit  # type: ignore[attr-defined]  # {now_gb, suggest_gb}: "Allow up to 70 GB"
    return JSONResponse({"ok": False, "error": str(e), **more}, status_code=getattr(e, "status", 400))


def announced(raw: bytes) -> list[dict[str, Any]]:
    """The files of a ``POST /api/add``, or a 400. (Thousands of them: read in the caller's thread,
    never on the event loop.)"""
    try:
        files = json.loads(raw)["files"]
        if not isinstance(files, list):
            raise TypeError
        out = [{"path": f["path"], "size": int(f["size"]), "mtime": int(f.get("mtime") or 0)} for f in files]
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise HTTPException(400, BAD_LIST) from None
    if any(not isinstance(f["path"], str) or f["size"] < 0 for f in out):
        raise HTTPException(400, BAD_LIST)
    return out


async def _rest(chunks: AsyncIterator[bytes]) -> None:
    """Read what is still being sent: a browser shows a broken connection instead of the answer
    when the answer comes first."""
    async for _ in chunks:
        pass


def router(a: Adds, api: str = "/api") -> APIRouter:
    r = APIRouter(prefix=api)

    # ---------------------------------------------------------------- adding

    @r.get("/add")
    def adds() -> dict[str, Any]:
        names = inbox.folder_names()
        return {"batches": a.box.listing(a.wake()), "folders": names, "default_folder": inbox.default_folder(names),
                "titles": {k: inbox.title_names(k) for k in inbox.TITLES},
                "max_files": inbox.MAX_FILES, "free_bytes": inbox.free_bytes(),
                "floor_bytes": int(config.settings().disk.min_free_gb * inbox.GB)}

    @r.post("/add", status_code=201)
    async def announce(request: Request) -> dict[str, Any]:
        raw, chunks = bytearray(), request.stream()
        async for chunk in chunks:
            raw += chunk
            if len(raw) > MAX_LIST:
                raw.clear()
                await _rest(chunks)
                raise HTTPException(413, "That is too many files at once. Watch the folder instead: the library then "
                                         "reads it directly.")

        def make() -> dict[str, Any]:
            b, said = a.box.create(announced(bytes(raw)), a.library_bytes())
            return {"batch": b, "files": said}
        return await asyncio.to_thread(make)

    @r.put("/add/{batch}/files/{n}")
    async def receive(request: Request, batch: str, n: int) -> Response:
        chunks, up = request.stream(), None
        try:
            up = await asyncio.to_thread(a.box.upload, batch, n)
            buf = bytearray()
            async for chunk in chunks:
                buf += chunk
                if len(buf) >= CHUNK:
                    await asyncio.to_thread(up.write, bytes(buf))
                    buf.clear()
            if buf:
                await asyncio.to_thread(up.write, bytes(buf))
            return JSONResponse({"ok": True, "received": await asyncio.to_thread(up.done)})
        except inbox.AddError as e:
            if up is not None:
                await asyncio.to_thread(up.abort)
            if e.status != 503:  # closing: nobody waits for the rest
                await _rest(chunks)
            raise
        except ClientDisconnect:
            return Response(status_code=400)  # the page is gone; nobody reads this
        finally:
            if up is not None:
                up.abort()  # after done() there is nothing left to do

    @r.post("/add/{batch}/start", status_code=202)
    def start(batch: str, body: Start | None = None) -> dict[str, Any]:
        if a.box.closing:
            raise inbox.AddError(503, inbox.CLOSING)
        b = a.box.start(batch, body.folders if body else None, body.kinds if body else None)
        if b["state"] == "queued":
            a.start(batch)
        return b

    @r.delete("/add/{batch}")
    def drop(batch: str) -> dict[str, Any]:
        if a.box.closing:
            raise inbox.AddError(503, inbox.CLOSING)
        waited = a.cancel(batch)
        try:
            a.box.drop(batch)
        except inbox.AddError:
            if waited:
                a.start(batch)
            raise
        return {"ok": True}

    # ---------------------------------------------------------------- watched folders

    @r.get("/watch")
    def watched() -> dict[str, Any]:
        return watchedit.listing(a.counter)

    @r.post("/watch", status_code=201)
    def watch(body: WatchNew) -> dict[str, Any]:
        return watchedit.add(body.path, body.folder, body.kind, body.mode)

    @r.delete("/watch/{folder_id}")
    def unwatch(folder_id: str) -> dict[str, Any]:
        return watchedit.remove(folder_id)

    @r.get("/folders")
    def folders(request: Request, path: str = "", count: bool = True) -> dict[str, Any]:
        if request.headers.get("sec-fetch-site") == "none":  # a link in a mail could make Windows sign in to a stranger's PC
            raise HTTPException(403, "Folders can only be opened from the library's own window.")
        return watchedit.folder_view(path, count)

    return r
