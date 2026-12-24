"""The page "Copy to a drive": its routes, and the one job behind it.

The work is done by child processes, ``vl copy-to`` and ``vl bring-back``. They take their own
lock (also against a run from the command line) and write how far they are to a small file
(``drivecopy.status``), so a closed window, a reload or a restart of the app loses nothing.
Every sentence comes finished from here or from the engine.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from . import bringback, child, copyinfo, db, drivecopy, drives, handcopy, log, paths

LOG = log.get("vislib.server_copy")
BRING = "bring_back"
STOP_WAIT_S = 30.0  # a big file on a slow stick is cut between two blocks, so this is plenty
DOING = {"copy": "A copy of the library is being made.", "update": "The copy is being brought up to date.",
         "move": "The library is being moved.", BRING: "Changes are being brought back.", "check": "A copy is being checked."}
CLOSING = {
    "copy": "The copy on {} stops where it is. You can go on with it next time.",
    "update": "The update of the copy on {} stops where it is. Go on with it next time: until then that copy cannot be opened.",
    "move": "The move to {} stops where it is. You can go on with it next time.",
    BRING: "Changes from {} are being brought back. What is not here by then is offered again next time.",
    "check": "The check of the copy on {} stops.",
}


class CopyJob:
    """The copy, update, move or bring-back that runs; one at a time."""

    def __init__(self, launch: Callable[..., Any] = child.Child) -> None:
        self.launch = launch
        self.lock = threading.Lock()
        self.stop_file = paths.cache_dir() / f"copy-stop-{os.getpid()}"
        self.child: Any = None
        self.own: dict[str, Any] | None = None  # shown while the child has written nothing itself
        self.stopping = False
        self.closing = False
        bringback.tidy()

    def state(self) -> dict[str, Any] | None:
        """What the page shows: the job that runs, or how the last one ended until it is dismissed."""
        with self.lock:
            return self._state()

    def _state(self) -> dict[str, Any] | None:
        h, d = self.child, drivecopy.status()
        if h is not None and not h.done():
            d = d or dict(self.own or {})
            if self.stopping and d.get("state") == "running":
                d["state"] = "stopping"
            return d
        if h is not None:  # it has just ended
            self.child, own, self.own = None, self.own or {}, None
            if d is None:  # before it could say anything
                why = str((h.result or {}).get("error") or "")
                LOG.warning("the %s ended without a report: %s", own.get("kind"), why or h.result)
                self.own = {**own, "state": "stopped" if self.stopping else "failed", "finished_at": db.now(),
                            "error": None if self.stopping else (why if " " in why else "It could not be started. Try again.")}
        return d or (dict(self.own) if self.own else None)

    def running(self) -> dict[str, Any] | None:
        d = self.state()
        return d if d and d.get("state") in ("running", "stopping") else None

    def start(self, kind: str, folder: Path, *command: str) -> dict[str, Any]:
        with self.lock:
            if self.closing:
                raise HTTPException(503, "The library is closing.")
            d = self._state()
            if d and d.get("state") in ("running", "stopping"):
                raise HTTPException(409, f"{DOING.get(d['kind'], DOING['copy'])} Wait until that is done, or stop it first.")
            drivecopy.dismiss()
            self.stopping = False
            self.own = {"kind": kind, "folder": str(folder), "state": "running", "phase": "Getting ready", "files_done": 0,
                        "files": 0, "bytes_done": 0, "bytes": 0, "name": "", "mb_s": None, "seconds_left": None, "error": None,
                        "text": "", "report": None, "started_at": db.now(), "finished_at": None}
            try:
                self.child = self.launch(self.stop_file, *command)
            except OSError as e:  # no memory left, or a virus scanner holds python.exe
                LOG.warning("the %s could not be started: %s", kind, e)
                self.own |= {"state": "failed", "finished_at": db.now(), "error": "It could not be started. Try again."}
            return dict(self.own)

    def stop(self) -> dict[str, Any] | None:
        """Pause: it stops between two files and can go on later."""
        with self.lock:
            if self.child is not None and not self.child.done():
                self.stopping = True
                self.child.stop()
            return self._state()

    def dismiss(self) -> None:
        """The user has read how it ended."""
        with self.lock:
            if self.child is None or self.child.done():
                drivecopy.dismiss()
                self.child = self.own = None

    def signal_stop(self) -> None:
        """The app closes: stop at the next good place, and start nothing any more."""
        with self.lock:
            self.closing = self.stopping = True
            if self.child is not None and not self.child.done():
                self.child.stop()

    def close(self, wait_s: float = STOP_WAIT_S) -> None:
        """Wait for it: nothing goes on without the app."""
        self.signal_stop()
        if self.child is not None:
            self.child.close(wait_s)

    def closing_text(self) -> dict[str, str] | None:
        """For the question before the library is closed (``server_library``). A run from the
        command line does not end with the app."""
        d = self.running()
        if d is None or self.child is None:
            return None
        text = CLOSING.get(d["kind"], CLOSING["copy"]).format(drivecopy.on(Path(d["folder"])))
        return {"what": BRING if d["kind"] == BRING else "copy", "text": text}


class Waiting:
    """How many changes each plugged-in copy has that are not here yet. Reading a copy's database
    can take seconds on a stick: a thread does it, once for each state of the copy, and until it
    is known the page says nothing about it."""

    def __init__(self, read: Callable[[], AbstractContextManager[sqlite3.Connection]]) -> None:
        self.read = read
        self.known: dict[str, tuple[Any, int | None]] = {}
        self.asking: set[str] = set()
        self.lock = threading.Lock()

    @staticmethod
    def _stamp(folder: Path) -> tuple[Any, ...]:
        out = []
        for name in (drivecopy.DATABASE, drivecopy.DATABASE + "-wal", drivecopy.BASE, "data/copy.json"):
            try:
                st = os.stat(paths.long_path(folder / name))
                out.append((st.st_mtime_ns, st.st_size) if st.st_size else None)  # reading leaves an empty -wal behind
            except OSError:
                out.append(None)
        return tuple(out)

    def of(self, folder: str) -> int | None:
        stamp = self._stamp(Path(folder))
        with self.lock:
            hit = self.known.get(folder)
            if hit is not None and hit[0] == stamp:
                return hit[1]
            if folder not in self.asking:
                self.asking.add(folder)
                threading.Thread(target=self._ask, args=(folder, stamp), daemon=True, name="vl-copy-changes").start()
        return None

    def asks(self, folders: list[str]) -> bool:
        """Is one of them being read at the moment?"""
        with self.lock:
            return any(f in self.asking for f in folders)

    def forget(self) -> None:
        """After a bring-back or an update: also when the clock of a drive says nothing changed."""
        with self.lock:
            self.known.clear()

    def _ask(self, folder: str, stamp: Any) -> None:
        n: int | None = None
        try:
            with self.read() as c:
                n = bringback.pending(c, Path(folder))
        except (bringback.BringBackError, OSError, sqlite3.Error) as e:
            LOG.info("the changes on %s are not known: %s", folder, e)
        except Exception:  # noqa: BLE001 - the page then says nothing about changes
            LOG.exception("the changes on %s are not known", folder)
        finally:
            with self.lock:
                self.known[folder] = (stamp, n)
                self.asking.discard(folder)


class Start(BaseModel):
    folder: str = Field(min_length=1, max_length=1000)
    with_: list[str] = Field(default_factory=list, alias="with", max_length=200)
    without: list[str] = Field(default_factory=list, max_length=200)
    move: bool = False
    discard_changes: bool = False


class Place(BaseModel):
    folder: str = Field(min_length=1, max_length=1000)


def _remember(folder: Path) -> None:
    """The main page asks for the changes of copies it knows about."""
    if not any(paths.same_path(p, folder) for p in copyinfo.places()):
        try:
            copyinfo.remember(folder)
        except OSError as e:
            LOG.warning("the place of a copy cannot be noted: %s", e)


def _local(folder: str) -> Path:
    """The folder of a request, on a drive of this PC that can be used now."""
    p = drivecopy.place(folder)
    drive = drives.drive_of(p)
    if drive is None or drive.kind == "network" or drive.problem:  # nothing on it is asked for then
        raise HTTPException(400, (drive.refusal() if drive else None) or f"There is no drive {p.drive} on this PC now.")
    return p


def _names(text: str) -> list[str]:
    return [text] if text.strip() else []  # the engine takes the commas apart: a folder's name may hold one


def router(read: Callable[[], AbstractContextManager[sqlite3.Connection]], job: CopyJob, api: str = "/api") -> APIRouter:
    r = APIRouter(prefix=api)
    waiting = Waiting(read)
    looked = threading.Event()  # once for each start of the app, also when no copy is known

    @r.get("/drives")
    def list_drives() -> dict[str, Any]:
        """The drives of this PC with the copies on them; the page asks every few seconds."""
        out, now = drivecopy.overview(), job.state()
        busy = bool(now and now["state"] in ("running", "stopping"))
        if busy:
            waiting.forget()
        for d in out["drives"]:
            for c in d["copies"]:
                _remember(Path(c["folder"]))
                ask = not busy and not c["open"] and c.get("state") == copyinfo.READY
                c["changes"] = waiting.of(c["folder"]) if ask else None
        return {**out, "job": now, "is_copy": copyinfo.is_copy()}

    @r.get("/copies")
    def with_changes() -> dict[str, Any]:
        """The copies that are plugged in now and have changes that are not here yet, for the line
        the page shows when its window is opened or comes to the front. ``looking``: some are not
        read yet, ask again in some seconds. Costs nothing while no copy is known, but for one look
        after each start of the app: one made by hand may be plugged in."""
        if copyinfo.is_copy() or handcopy.question() is not None or (looked.is_set() and not copyinfo.places()):
            return {"copies": [], "looking": False}
        looked.set()
        d = list_drives()
        if d["job"] and d["job"]["state"] in ("running", "stopping"):
            return {"copies": [], "looking": False}
        ready = [c for x in d["drives"] for c in x["copies"] if c.get("state") == copyinfo.READY and not c["open"]]
        return {"copies": [{**c, "name": drivecopy.on(Path(c["folder"]))} for c in ready if c["changes"]],
                "looking": waiting.asks([c["folder"] for c in ready])}

    @r.get("/copy/plan")
    def plan(request: Request, folder: str = Query(min_length=1, max_length=1000), without: str = Query("", max_length=4000),
             with_: str = Query("", alias="with", max_length=4000), move: bool = False) -> dict[str, Any]:
        """What a copy there would hold, how big it is and how long it takes. Writes nothing."""
        if request.headers.get("sec-fetch-site") == "none":  # as for GET /api/folders: a link in a mail
            raise HTTPException(403, "This can only be asked from the library's own window.")
        try:
            return drivecopy.plan(folder, _names(with_), _names(without), move)
        except drivecopy.CopyError as e:
            raise HTTPException(400, str(e)) from e

    @r.post("/copy/start", status_code=202)
    def start(body: Start) -> dict[str, Any]:
        with read() as c:
            x = drivecopy.look_at(body.folder, db.library_id(c), body.move)
        if x.problem:
            raise HTTPException(400, x.problem)
        kind = "move" if body.move else "update" if x.mode == "update" else "copy"
        return job.start(kind, x.folder, "copy-to", str(x.folder), *(f"--with={n}" for n in body.with_),
                         *(f"--without={n}" for n in body.without), *(["--move"] if body.move else []),
                         *(["--discard-changes"] if body.discard_changes else []))

    @r.post("/copy/bring-back", status_code=202)
    def bring_back(body: Place) -> dict[str, Any]:
        if copyinfo.is_copy():
            raise HTTPException(400, "This library is a copy on a drive itself. Open the main library and bring the changes "
                                     "back there.")
        try:
            folder = _local(body.folder)
            if drivecopy.is_open(folder):
                raise HTTPException(400, f"The library on {drivecopy.on(folder)} is open. Close it first, then bring its changes back.")
            with read() as c:
                bringback.check(c, folder)
        except (drivecopy.CopyError, bringback.BringBackError) as e:
            raise HTTPException(400, str(e)) from e
        return job.start(BRING, folder, "bring-back", str(folder))

    @r.post("/copy/open")
    def show(body: Place) -> dict[str, Any]:
        """A copy (or the place the library was moved to) in File Explorer; no other folder."""
        try:
            folder = _local(body.folder)
        except drivecopy.CopyError as e:
            raise HTTPException(400, str(e)) from e
        with read() as c:
            ours = (copyinfo.read(folder) or {}).get("library_id") == db.library_id(c)
        moved = copyinfo.moved()
        if not (ours or (moved is not None and paths.same_path(moved["to"], folder))) or not folder.is_dir():
            raise HTTPException(400, "There is no copy of this library in that folder any more.")
        os.startfile(folder)  # type: ignore[attr-defined]  # noqa: S606
        return {"ok": True}

    @r.post("/copy/stop")
    def stop() -> dict[str, Any]:
        return {"job": job.stop()}

    @r.post("/copy/dismiss")
    def dismiss() -> dict[str, Any]:
        job.dismiss()
        waiting.forget()
        return {"job": job.state()}

    return r
