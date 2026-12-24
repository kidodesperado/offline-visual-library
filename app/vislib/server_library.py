"""Routes about the library as a whole: which one is open and where,
what it takes of the disk, how the user likes the app to look, and closing it. The routes for
pictures, lists and updates are in ``server``, which adds this router and tells it what runs.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import config, copyinfo, db, dbcheck, disklimit, diskuse, drives, handcopy, paths, prefs

GB = 1024**3
FILES = ("update", "add", "copy", "bring_back")  # work that holds temporary files


@dataclass(frozen=True)
class Server:
    """What the routes need from the running server."""

    read: Callable[[], AbstractContextManager[sqlite3.Connection]]
    write: Callable[[], AbstractContextManager[sqlite3.Connection]]
    running: Callable[[], list[dict[str, str]]]  # {"what": update | add | copy | bring_back | descriptions | download, "text"}


class Prefs(BaseModel):
    prefs: dict[str, str] = Field(max_length=500)


class Answer(BaseModel):
    choice: str = Field(max_length=20)


class Limit(BaseModel):
    gb: int = Field(ge=1, le=1_000_000)


# ------------------------------------------------------------------ which library is open

@lru_cache(maxsize=4)
def _drive(root: str) -> dict[str, Any]:
    d = drives.drive_of(root)
    kind = "fixed" if d is None else "usb" if d.usb or d.card else d.kind if d.kind in ("removable", "network") else "fixed"
    return {"kind": kind, "name": Path(root).drive or root}


def eject() -> str | None:
    """The drive to remove safely after closing ("E:"), None when it is not one to unplug."""
    d = _drive(str(paths.root()))
    return d["name"] if d["kind"] in ("usb", "removable") else None


def notice() -> dict[str, Any] | None:
    """Something the user has to know before going on here."""
    bad = dbcheck.public()
    if bad is not None:
        return bad
    m = copyinfo.moved()
    if m is None:
        return None
    day = copyinfo.day(str(m.get("at") or ""))
    return {"id": "moved", "action": {"title": "Open it here anyway", "post": "/api/moved/forget"},
            "text": f"This library was moved to {m['to']}{f' on {day}' if day else ''}. Open it there: double-click "
                    "Start Library.bat in that folder. What you change here does not go there."}


def build_id(dist: Path) -> str:
    """Another value after every change of the app's page: a page of an older build loads itself again."""
    try:
        return hashlib.sha256((dist / "index.html").read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def health(c: sqlite3.Connection) -> dict[str, Any]:
    """The part of ``/api/health`` that says which library this is and how it is."""
    room = diskuse.room()
    return {"library_id": db.library_id(c), "drive": _drive(str(paths.root())), "question": handcopy.public(),
            "notice": notice(), "disk": {"state": room["state"], "text": room["text"]}}


# ------------------------------------------------------------------ before it closes

def what_runs(update: dict[str, Any], sending: bool, copying: dict[str, str] | None, describing: bool,
              update_waits: bool = False) -> list[dict[str, str]]:
    """What still goes on, and what becomes of it when the library is closed now. ``update``: the
    state of ``server.Update``; ``sending``: files are on their way from the page; ``update_waits``:
    the user pressed Update while something else ran."""
    out = []
    if sending:
        out.append({"what": "add", "text": "Files are still being copied into the library. Those that have arrived stay; "
                                           "you choose the others again next time."})
    if update.get("running"):
        out.append({"what": "add", "text": "The files you added are being brought in. The rest goes on by itself the next "
                                           "time you open the library."} if update.get("what") == "add" else
                   {"what": "update", "text": "An update is running. Press Update the next time, and it goes on with the rest."})
    if update_waits:
        out.append({"what": "update", "text": "The update you asked for has not begun yet. Press Update again the next time."})
    if copying is not None:
        out.append(copying)
    if describing:
        out.append({"what": "descriptions", "text": "Pictures are being described. That goes on by itself the next time you "
                                                    "open the library."})
    return out


# ------------------------------------------------------------------ routes

def router(s: Server, api: str = "/api") -> APIRouter:
    r = APIRouter(prefix=api)

    @r.post("/question")
    def answer(body: Answer) -> dict[str, Any]:
        """Is this folder a copy of the library it was opened in before?"""
        with s.write() as c:  # ValueError: a 400 with the sentence
            handcopy.answer(c, body.choice)
        return {"ok": True}

    @r.post("/library/main")
    def main() -> dict[str, Any]:
        """The main library is gone: this copy takes its place."""
        try:
            handcopy.become_main()
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    @r.post("/moved/forget")
    def go_on_here() -> dict[str, Any]:
        copyinfo.forget_move()
        return {"ok": True}

    @r.get("/prefs")
    def prefs_get() -> dict[str, Any]:
        return {"prefs": prefs.read()}

    @r.put("/prefs")
    def prefs_put(body: Prefs) -> dict[str, Any]:
        try:
            prefs.write(body.prefs)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True}

    @r.get("/disk")
    def disk() -> dict[str, Any]:
        """What takes the space; walks through the whole folder (some seconds)."""
        parts = diskuse.parts()
        total = sum(p["bytes"] for p in parts)
        return {"parts": parts, "total": total, "room": diskuse.room(), "can_clear": diskuse.clearable_bytes(),
                "limit": int(config.settings().disk.budget_gb * GB), "most_gb": disklimit.most_gb(total)}

    @r.post("/disk/limit")
    def disk_limit(body: Limit) -> dict[str, Any]:
        """The user lets the library grow further on this PC (machine.toml)."""
        try:
            return {"ok": True, "limit_gb": body.gb, "text": disklimit.allow(body.gb)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @r.post("/disk/clear")
    def disk_clear() -> dict[str, Any]:
        if any(x["what"] in FILES for x in s.running()):
            raise HTTPException(409, "Something is running that uses these files. Clear them when it is done.")
        done = diskuse.clear()
        return {**done, "text": f"{diskuse.words(done['freed'])} freed." if done["freed"] else "There was nothing to clear."}

    @r.get("/closing")
    def closing() -> dict[str, Any]:
        """What the user should know before the library is closed."""
        return {"running": s.running(), "eject": eject()}

    return r
