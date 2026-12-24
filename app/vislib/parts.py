"""The two downloads that the page Getting started offers, and getting them.

Both are AI models, and the library can be used without them: ``search`` finds pictures by what
they show, ``descriptions`` writes a text about every picture. For each one the page is told what it
is for, how much of it is here, and why it cannot be had on this PC, if that is so.

A download runs as ``vl models download`` in a child process, one after the other. So it goes on when
the page is closed, ends with the app, and begins the next time where it stopped (``vislib.models``).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import child, config, copyinfo, gpu, log, models, packages, paths
from .stages import describe as describe_stage

LOG = log.get("vislib.parts")
STOP_WAIT_S = 1.5  # it stops after the piece that is arriving; when nothing arrives it is ended by force
CLOSING = "The library is closing."


class Refused(Exception):
    """Why a download cannot begin, in sentences for the user."""

    def __init__(self, why: str, status: int = 409) -> None:
        super().__init__(why)
        self.status = status


@dataclass(frozen=True)
class Part:
    id: str
    title: str
    recommended: bool
    setting: str  # the line below [models] in library.toml that must name its model
    names: tuple[str, ...]  # entries of models.REGISTRY, the model first

    @property
    def specs(self) -> list[models.ModelSpec]:
        return [models.REGISTRY[n] for n in self.names]


PARTS = {p.id: p for p in (
    Part("search", "Search by meaning", True, "embedding", ("mistral-embed-1b",)),
    Part("descriptions", "Written descriptions", False, "captioner", ("qwen3-vl-4b-q8", "cuda")),
)}


def ready(part: Part) -> bool:
    return all(models.status(s)["present"] for s in part.specs)


# ------------------------------------------------------------------ this PC

def card() -> dict[str, Any] | None:
    """The NVIDIA card that the library can use."""
    c = gpu.card()
    return None if c is None or gpu.why_not(c) else {"name": c["name"], "memory_gb": _gb(c)}


def _gb(c: dict[str, Any]) -> float:
    return round(c["total_mb"] / 1024, 1)


def _text(part: Part) -> str:
    """What it is for."""
    if part.id == "search":
        return ('Finds pictures by what they show, such as "a castle in the fog", also where no word says so. Find similar and '
                "the automatic tags need it too." + _without_a_card())
    return ("Writes one or two sentences about every picture, so that a search by words finds what is in it. This needs an NVIDIA "
            "graphics card with 8 GB of memory, and goes on in the background while the library is open.")


def _without_a_card() -> str:
    """What the search model is like when the processor has to do its work; "" when a graphics card does it."""
    c = gpu.card()
    why = gpu.why_not(c)
    slow = "every new picture takes much longer, and about 5 GB of free memory is needed."  # 4.6 GB for the model itself
    if c is None or why == "none":
        return f" It works without an NVIDIA graphics card, but then {slow}"
    if why == "driver":
        return (f" The driver of the graphics card ({c['name']}) is too old for it: {slow} Install a newer driver (the NVIDIA app does "
                "that), then double-click Install Library.bat again.")
    if why:
        return f" The graphics card of this PC ({c['name']}) is too {why} for it. It works all the same, but {slow}"
    if packages.kind() == "cpu":
        return (f" The library was installed without support for the graphics card of this PC: {slow} Double-click Install Library.bat "
                "again to change that.")
    return ""


def _card_problem() -> str | None:
    """Why the graphics card of this PC cannot write descriptions (what it needs: ``stages.describe``)."""
    c = gpu.card()
    why = gpu.why_not(c)
    if c is None or why == "none":
        return "This needs an NVIDIA graphics card with 8 GB of memory, and this PC has none."
    if why == "old":
        return (f"The graphics card of this PC ({c['name']}) is too old for this. It needs an NVIDIA GeForce RTX 20 or newer with "
                "8 GB of memory.")
    if c["total_mb"] < describe_stage.CARD_MB:
        return f"The graphics card of this PC ({c['name']}) has {_gb(c):g} GB of memory, and this needs 8 GB."
    if why == "driver":
        return (f"The driver of the graphics card ({c['name']}) is too old for this. Get the newest one from nvidia.com, then open "
                "the library again.")
    return None


def _problem(part: Part, others: list[Part], library: int | None, known: dict[str, tuple[bool, int]]) -> str | None:
    """Why it cannot be downloaded here. ``others``: the parts that are downloaded before it."""
    if copyinfo.is_copy():
        return ("This library is a copy on a drive. Download this in the main library, and take that part along when you update "
                "the copy.")
    s = config.settings()
    if s.models.get(part.setting) != part.names[0]:
        return f"The library is set to work without it (library.toml, models.{part.setting})."
    if s.workers_gpu < 1:
        return "Processing with AI models is turned off (library.toml, workers.gpu = 0)."
    if part.id == "descriptions" and (why := _card_problem()) is not None:
        return why
    return models.no_room(models.room_for((x for p in (part, *others) for x in p.specs), known), library)


def _progress() -> dict[str, tuple[bool, int]]:
    """How much of every model and program is here (``models.progress``)."""
    return {n: models.progress(models.REGISTRY[n]) for p in PARTS.values() for n in p.names}


# ------------------------------------------------------------------ the downloads

class Downloads:
    """What is downloaded and what waits for it. ``on_ready`` is told the id of a part that has just
    arrived whole; ``library`` says how big the library is, if that is known."""

    def __init__(self, on_ready: Callable[[str], None] = lambda _part: None, library: Callable[[], int | None] = lambda: None,
                 launch: Callable[..., Any] | None = None) -> None:
        self.on_ready, self.library, self.launch = on_ready, library, launch or child.Child
        self.stop_file = paths.cache_dir() / f"download-stop-{os.getpid()}"
        self.lock = threading.Condition()
        self.queue: list[str] = []  # the first one is being downloaded
        self.child: Any = None
        self.at_work = False  # is there a thread that takes care of the queue?
        self.stopping = False  # the user stopped the first one
        self.closing = False
        self.errors: dict[str, str] = {}  # how the last try of a part ended
        self.most: dict[str, int] = {}  # how far a part was: a damaged file that is thrown away takes nothing back

    # ---- what the page shows

    def parts(self) -> list[dict[str, Any]]:
        with self.lock:
            known = _progress()
            return [self._part(p, known) for p in PARTS.values()]

    def _part(self, p: Part, known: dict[str, tuple[bool, int]]) -> dict[str, Any]:
        size, done = sum(s.size for s in p.specs), sum(known[n][1] for n in p.names)
        problem = error = None
        if all(known[n][0] for n in p.names):
            state = "ready"
        elif p.id in self.queue:
            state = "downloading" if self.queue[0] == p.id else "waiting"
            done = self.most[p.id] = max(done, self.most.get(p.id, 0))
        else:
            problem = _problem(p, [PARTS[x] for x in self.queue], self.library(), known)
            error = None if problem else self.errors.get(p.id)
            state = "failed" if error else "missing"
        return {"id": p.id, "title": p.title, "text": _text(p), "bytes": size, "recommended": p.recommended, "state": state,
                "done": min(done, size), "problem": problem, "error": error}

    # ---- begin and stop

    def start(self, part: str) -> None:
        """Download it, after the one that is on its way. ``Refused`` when it cannot be done."""
        p = PARTS[part]
        with self.lock:
            if self.closing:
                raise Refused(CLOSING, 503)
            if part in self.queue or ready(p):
                return  # pressed twice
            why = _problem(p, [PARTS[x] for x in self.queue], self.library(), _progress())
            if why:
                raise Refused(why)
            self.errors.pop(part, None)
            self.most.pop(part, None)
            self.queue.append(part)
            if not self.at_work:
                self.at_work = True
                threading.Thread(target=self._work, name="vl-downloads", daemon=True).start()

    def stop(self, part: str) -> None:
        """What has arrived stays for the next time. Returns when nothing is written any more."""
        with self.lock:
            self.errors.pop(part, None)
            if part not in self.queue:
                return
            if self.queue[0] != part or self.child is None:  # it has not begun
                self.queue.remove(part)
                return
            self.stopping, c = True, self.child
        c.close(STOP_WAIT_S)
        with self.lock:
            self.lock.wait_for(lambda: part not in self.queue, timeout=10)

    def _work(self) -> None:
        while (part := self._begin()) is not None:
            self.child.wait()
            if self._ended(part):
                try:
                    self.on_ready(part.id)
                except Exception:  # noqa: BLE001 - it is here all the same
                    LOG.exception("%s is here, but could not be put to use", part.id)

    def _begin(self) -> Part | None:
        """The next one, if there is one."""
        with self.lock:
            self.stopping = False
            while self.queue and not self.closing:
                part = PARTS[self.queue[0]]
                try:
                    self.child = self.launch(self.stop_file, "models", "download", *map(models.cli_name, part.specs), "--yes")
                    LOG.info("downloading %s", part.id)
                    return part
                except OSError as e:  # no memory left, or a virus scanner holds python.exe
                    LOG.warning("the download of %s could not be started: %s", part.id, e)
                    self.errors[self.queue.pop(0)] = "The download could not be started. Try again."
            self.queue.clear()
            self.at_work = False
            return None

    def _ended(self, part: Part) -> bool:
        """It is through, one way or the other. Is the part here now?"""
        whole = ready(part)
        with self.lock:
            r, self.child = self.child.result or {}, None
            if not whole and not self.stopping and not self.closing:
                failed = [str(x.get("error") or "") for x in r.get("failed") or []]
                why = next((x for x in (*failed, str(r.get("error") or "")) if " " in x), "")
                self.errors[part.id] = why or "The download ended before it was done. Try again: it goes on where it stopped."
            LOG.info("the download of %s ended: %s", part.id, "it is here" if whole else self.errors.get(part.id, "stopped"))
            self.queue.remove(part.id)
            self.lock.notify_all()
        self.stop_file.unlink(missing_ok=True)
        return whole

    # ---- the app closes

    def signal_stop(self) -> None:
        with self.lock:
            self.closing = True
            del self.queue[1:]
            if self.child is not None and not self.child.done():
                self.child.stop()

    def close(self) -> None:
        """Nothing goes on without the app."""
        self.signal_stop()
        if (c := self.child) is not None:
            c.close(STOP_WAIT_S)

    def closing_text(self) -> dict[str, str] | None:
        """For the question before the library is closed (``server_library``)."""
        with self.lock:
            if not self.queue:
                return None
            titles = " and ".join(f'"{PARTS[x].title}"' for x in self.queue)
        return {"what": "download", "text": f"The download of {titles} stops. What has arrived is kept: start it again next time, "
                                            "and it goes on from there."}
