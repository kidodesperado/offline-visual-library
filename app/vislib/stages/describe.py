"""Descriptions by the captioning VLM: the GPU stage ``describe``.

Each visible picture (image, video poster frame, book page, spread, page picture) gets a
short English description (1-2 sentences) and 3-12 search keywords from the model named by
library.toml ``models.captioner`` (qwen3-vl-4b-q8 on the portable llama.cpp).
Not to be confused with the CPU stage ``captions``, which reads the printed
captions of book pages.

* **Opt-in and apart from Update**: hours of GPU work, so a run of all
  stages (`vl ingest`, the app's Update, Update Library.bat) never includes it and never
  waits for it. `vl caption run` starts it on purpose; with ``vl caption auto on`` the app
  keeps one going in the background while it is open (server.Describer), new pictures first.
* **Version** = ``<captioner>:<prompt version>``: another model or prompt re-queues it.
* **Input**: the original, decoded as the thumbnail is (EXIF, colour profile), scaled to
  896 px on its long side and sent as a JPEG, prepared in the CPU pool. No context (book or
  film title) is given, and names, titles and text are mentioned only when readable in the
  picture.
* **Speed**: llama-server with ``SLOTS`` parallel slots decodes several pictures together
  (one batch of the runner = ``BATCH`` requests, ``SLOTS`` at a time).
* **Output**: grammar-constrained JSON, validated (English, 1-2 sentences, keywords cleaned);
  a bad answer is asked again once, then the picture fails alone (a job error).
* **Storage**: ``texts`` rows of kind ``vlm_caption`` (the sentences; its ``search`` also
  holds the keywords, so words of both match together) and ``keywords`` (for display only,
  empty ``search``), origin ``auto``, with the model's name. Word search weights them like
  automatic tags (server.VLM_WEIGHT).
* **One model in VRAM**: while the llama-server runs, a marker file tells the app's server to
  keep its text encoder (meaning search) on the CPU, and the stage asks a running app to
  free a text encoder that sits on the GPU before it loads.
* **Stop**: three ways, all within seconds, pictures stay queued uncharged.
  The user's pause (``vl caption stop``, the app's Pause button) is the stop file; it holds
  until the user resumes (Resume, `vl caption run`). An Update's processing (`vl ingest`)
  holds the hold marker while it runs: descriptions step aside (GPU freed) and come back by
  themselves when it is gone. `vl stop` and a closing app end the run without a pause (halt
  marker, the run's own stop file): the next app start resumes it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from PIL import Image

from .. import config, db, gpu, jobs, llama, log, models, paths
from ..trouble import said, told
from . import embed, media

NAME = "describe"
KIND = "vlm_caption"
KEYWORDS_KIND = "keywords"
PROMPT_VERSION = "p1"  # bump when PROMPT, SCHEMA or the input changes: every picture is described again
SIDE = 896  # the picture's long side
SLOTS = 4  # parallel requests in llama-server (measured: about 2.5x one at a time)
CTX = 2048 * SLOTS  # tokens per slot: a picture takes at most ~800, the prompt ~150, the answer <= 300
KV = ("-ctk", "q8_0", "-ctv", "q8_0")  # 8-bit KV cache: less VRAM, same speed (measured)
BATCH = 16  # pictures per runner batch (the GPU thread keeps SLOTS requests going)
VRAM_WAIT_S = 10  # seconds a load waits for the GPU's memory to come free before it gives up
NEED_VRAM_MB = 5600  # free VRAM the model needs (measured 5.2-5.9 GB with SLOTS and KV above)
CARD_MB = 6500  # ... and what a card must have in all: Windows itself keeps 0.5-1 GB of the one with the screen
CARD_CAPABILITY = (7, 5)  # the oldest cards llama.cpp's CUDA build has code for (GTX 16, RTX 20)
MAX_KEYWORDS = 12
TRIES = 2  # a bad answer is asked again once
AUTO_KEY = "describe:auto"
LOG = log.get("vislib.describe")

# Chosen by blind comparison: a change of a word can change the answers (then raise PROMPT_VERSION).
PROMPT = (
    "You are cataloguing images for an art reference library. Look at the image and return JSON with "
    '"caption": one or two plain English sentences saying what is shown (subject, setting, action), the medium '
    "or style (for example pencil sketch, digital painting, 3D render, film still, game UI screenshot) and "
    "anything notable about composition, lighting or colour; and "
    '"keywords": 6 to 12 lower-case English search keywords (objects, places, style, mood, colours). '
    "Only mention text, names or titles that are clearly readable in the image. "
    "Do not guess artists, studios or titles."
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "caption": {"type": "string", "minLength": 10, "maxLength": 600},
        "keywords": {"type": "array", "items": {"type": "string", "maxLength": 40}, "minItems": 3, "maxItems": 14},
    },
    "required": ["caption", "keywords"],
}

# Order of work (job priority, below every other GPU stage): pictures added in the last
# NEW_DAYS days first (an Update's new pictures are described before the backlog), then
# pictures without words of their own (film stills, game screens, folder pictures), then book
# pictures, which already have their page text; low-resolution pictures last (new ones too
# come before the backlog, low-resolution or not). The priority is
# set when a job is queued, so a backlog queued earlier keeps its place behind new pictures.
NEW_DAYS = 2
PRIORITY_SQL = (f"(CASE WHEN i.created_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-{NEW_DAYS} days') "
                "THEN (CASE WHEN i.quality = 'low' THEN -6 ELSE -5 END) "
                "WHEN i.quality = 'low' THEN -30 "
                "WHEN i.source_kind = 'films' THEN -10 "
                "WHEN i.source_kind = 'games' THEN -11 WHEN i.source_kind = 'folders' THEN -12 "
                "WHEN i.source_kind <> 'books' THEN -13 WHEN i.kind = 'page_region' THEN -20 "
                "WHEN i.kind = 'spread' THEN -21 ELSE -22 END)")

_STATE: dict[str, Any] = {}
# per-picture timings of this process's runs, for `vl caption run`'s report
STATS: list[dict[str, Any]] = []
GPU_SAMPLES: list[dict[str, float]] = []
_STATS_LOCK = threading.Lock()


class BadAnswer(ValueError):
    """The model's answer is not a usable description."""


# ------------------------------------------------------------------ settings and files

def model_name() -> str:
    return str(config.settings().models.get("captioner") or "")


def stage_version() -> str:
    return f"{model_name()}:{PROMPT_VERSION}"


def here() -> bool:
    """Are the model and the program that runs it in the library? They are a download of their own."""
    name = model_name()
    return bool(name) and (name not in models.REGISTRY or all(
        models.status(models.REGISTRY[n])["present"] for n in (name, "cuda")))


def _where() -> str:
    return embed.WHERE if model_name() else "0"


def stop_file() -> Path:
    return paths.cache_dir() / "describe-stop"


def marker_file() -> Path:
    """Exists while this process's llama-server holds the GPU: {pid, llama_pid, t}."""
    return paths.cache_dir() / "describe-gpu.json"


def run_marker_file() -> Path:
    """Exists for the whole life of a `vl caption run`: {pid, t}, so a stop reaches the run in
    every phase, not only while its model is loaded."""
    return paths.cache_dir() / "describe-run.json"


def hold_file() -> Path:
    """Exists while an Update's processing (`vl ingest` of the other stages) runs: {pid, t}.
    Description runs step aside (GPU freed, queue lock released) and wait until it is gone."""
    return paths.cache_dir() / "describe-hold.json"


def halt_file() -> Path:
    """Written by `vl stop` until the description runs have ended: they end without a user
    pause, so the next app start resumes them."""
    return paths.cache_dir() / "describe-halt.json"


def stop_requested() -> bool:
    """The user's pause (Pause button, `vl caption stop`): holds until the user resumes."""
    return stop_file().exists()


def hold_active() -> bool:
    return hold_file().exists() and _owner_alive(hold_file())


def halt_active() -> bool:
    return halt_file().exists() and _owner_alive(halt_file())


# stop events of this process's description run (its own stop: the app closing, Ctrl+C, or
# any reason its watcher saw), so a batch on the GPU stops at its next request too
STOPS: list[threading.Event] = []
# the reason this process's describe stage last stopped for: "paused", "update" or "stop"
LAST_HALT: dict[str, str] = {}


def halt_reason() -> str | None:
    """Why descriptions must stop now, or None: "paused" (the user), "update" (an Update's
    processing needs the queue and the GPU), "stop" (`vl stop`, the app closing)."""
    if stop_requested():
        return "paused"
    if hold_active():
        return "update"
    if halt_active() or jobs.stop_requested() or any(e.is_set() for e in STOPS):
        return "stop"
    return None


# this process's last reason the model could not work: {"kind": "gpu" (not enough free VRAM:
# wait and try again) or "model" (it would not start or it died: a problem to repair), "reason"}
PROBLEM: dict[str, str] = {}


class NotEnoughVram(RuntimeError):
    """Other programs hold the GPU's memory: wait, then try again (not a model problem)."""


def problem_file() -> Path:
    """The last model problem of a description run ({kind, reason, model}): the app and
    `vl caption status` explain it until a run describes a picture again."""
    return paths.cache_dir() / "describe-problem.json"


def _died() -> jobs.StagePause:
    PROBLEM.update(kind="model", reason=f"The description model stopped working (details in data/logs/llama-{model_name()}.log).")
    return jobs.StagePause("the caption model stopped working")


def _halted(why: str) -> jobs.StagePause:
    LAST_HALT["reason"] = why
    return jobs.StagePause({"paused": "descriptions paused by the user (Resume or vl caption run continues them)",
                            "update": "descriptions step aside for an update; they continue after it",
                            "stop": "descriptions stopped (they continue when the app is open)"}[why])


def _pid_alive(pid: int) -> bool:
    from ..server import _pid_alive as alive  # noqa: PLC0415 - one implementation (Windows-safe)

    return alive(pid)


def _here() -> str:
    """This library's folder, in a marker. A folder that is copied while the library is open brings
    the markers along, and the process they name still runs: for the other library."""
    return hashlib.sha256(paths._norm(paths.real(paths.root())).encode()).hexdigest()[:12]  # noqa: SLF001


def _marker_text(**extra: Any) -> str:
    return json.dumps({"pid": os.getpid(), "lib": _here(), "t": time.time(), "started": db.now(), **extra})


def _retry(fn: Any, tries: int = 50) -> Any:
    """Windows refuses to replace or delete a file another thread or process has open for a
    moment (WinError 5 / 32): try again a few times."""
    for k in range(tries):
        try:
            return fn()
        except PermissionError:
            if k == tries - 1:
                raise
            time.sleep(0.01)
    return None


def write_marker(f: Path, **extra: Any) -> None:
    """Write (or rewrite) a marker whole: a reader never sees it half-written."""
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(_marker_text(**extra), encoding="utf-8")
    try:
        _retry(lambda: os.replace(tmp, f))
    finally:
        tmp.unlink(missing_ok=True)


def claim_marker(f: Path) -> bool:
    """Create marker ``f`` only if no live process holds it (atomic: giving a whole file a name
    that exists fails; exFAT, the usual format of a stick, has no hard links, but there Windows'
    rename does it). A stale marker (its process is gone) is replaced. False if another live
    process holds it."""
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(_marker_text(), encoding="utf-8")
    try:
        for _ in range(2):
            try:
                (os.rename if os.name == "nt" else os.link)(tmp, f)
                return True
            except FileExistsError:
                if _owner_alive(f):
                    return False
                _remove(f)  # stale: left by a run that crashed
        return False
    finally:
        tmp.unlink(missing_ok=True)


def release_marker(f: Path) -> None:
    """Remove marker ``f`` if this process wrote it (never another run's)."""
    try:
        if int(json.loads(f.read_text(encoding="utf-8")).get("pid") or 0) == os.getpid():
            _remove(f)
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _remove(f: Path) -> None:
    try:
        _retry(lambda: f.unlink(missing_ok=True))
    except OSError as e:
        LOG.info("could not remove %s: %s", f.name, e)


def _owner_alive(f: Path) -> bool:
    """Does the process that wrote marker ``f`` still run? A pid that Windows reused for
    another program after a crash started after the marker was written: such a marker, or one
    whose process is gone, is stale (ignored here; the next run replaces it). A marker that
    cannot be read just now (being replaced) counts as alive."""
    from ..launcher import _created_at  # noqa: PLC0415

    try:
        d = _retry(lambda: json.loads(f.read_text(encoding="utf-8")), tries=20)
        pid, t = int(d.get("pid") or 0), float(d.get("t") or 0)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # unreadable now, not proven stale
    except (ValueError, TypeError, AttributeError):
        return False  # written whole or not at all, so this is not a half-written marker: junk
    if pid and d.get("lib") in (None, _here()) and _pid_alive(pid):
        born = _created_at(pid)
        if born is None or born <= t + 5:
            return True
    return False


def gpu_busy() -> bool:
    """Does a live process hold the captioner on the GPU now?"""
    return _owner_alive(marker_file())


def run_active() -> bool:
    """Is a description run going: a `vl caption run` (the app's background run is one) in
    any phase, waiting phases included, or any run whose captioner is loaded?"""
    return _owner_alive(run_marker_file()) or gpu_busy()


def run_info() -> dict[str, Any] | None:
    """The live description run's marker ({pid, t, started, state}; state "running",
    "waiting_update" or "waiting_gpu"), or None when no run goes."""
    f = run_marker_file()
    if _owner_alive(f):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except (OSError, ValueError):
            pass
        return {"state": "running"}
    return {"state": "running"} if gpu_busy() else None


def auto_on() -> bool:
    """Does the app keep a description run going in the background while it is open? Runs of all stages (`vl ingest`, Update) never describe, whatever this says."""
    if not db.db_path().exists():
        return False
    conn = db.connect(readonly=True)
    try:
        r = conn.execute("SELECT value FROM settings_kv WHERE key = ?", (AUTO_KEY,)).fetchone()
    finally:
        conn.close()
    return bool(r) and r[0] == "1"


# ------------------------------------------------------------------ the answer

# a sentence ends at . ! ? (and a closing quote or bracket) before a capital, a digit or a quote
_SENTENCE_END = re.compile(r"[.!?][\"')\]\u201d\u2019]*\s+(?=[A-Z0-9\"'(\u201c\u2018])")
_ABBREVIATIONS = frozenset(
    "e.g i.e etc vs cf ca c approx mr mrs ms dr st jr sr no nos vol vols fig figs pp ed eds ltd inc co "
    "dept est mt ft gen col lt sgt capt prof rev jan feb mar apr jun jul aug sep sept oct nov dec".split())


def _sentences(s: str) -> list[str]:
    """Split on sentence ends, not on abbreviations ("e.g. Figure", "St. Mark") or initials
    ("J. R. R. Tolkien")."""
    parts, start = [], 0
    for m in _SENTENCE_END.finditer(s):
        word = re.search(r"([\w.]+)$", s[start:m.start()])
        w = word.group(1).lower().rstrip(".") if word else ""
        if w in _ABBREVIATIONS or (len(w) == 1 and w.isalpha()) or re.fullmatch(r"(?:[a-z]\.)+[a-z]", w):
            continue  # "e.g.", "St.", an initial "J.", a dotted acronym "U.S." / "U.K."
        parts.append(s[start:m.end()].strip())
        start = m.end()
    parts.append(s[start:].strip())
    return [x for x in parts if x]


def _latin(c: str) -> bool:
    return c.isascii() or unicodedata.name(c, "").startswith("LATIN")


def _english(s: str) -> bool:
    """Mostly Latin letters (accents count: "Café Müller"). Readable text quoted from the
    picture may be in another script (a Japanese title on a cover), so a few other letters
    are fine."""
    letters = [c for c in s if c.isalpha()]
    return bool(letters) and sum(_latin(c) for c in letters) >= 0.8 * len(letters)


def clean(data: Any) -> dict[str, Any]:
    """The model's JSON -> {caption, keywords}, or BadAnswer. 1-2 sentences, capitalised,
    ending in a full stop; keywords lower-case, single-spaced, unique, at most MAX_KEYWORDS."""
    if not isinstance(data, dict):
        raise BadAnswer("the answer is not a JSON object")
    cap = data.get("caption")
    if not isinstance(cap, str):
        raise BadAnswer("no caption in the answer")
    cap = " ".join(_sentences(" ".join(cap.split()))[:2])  # 1-2 sentences
    if not _english(cap):
        raise BadAnswer(f"caption not in English: {cap[:80]!r}")
    if len(cap) < 10:
        raise BadAnswer(f"caption too short: {cap!r}")
    cap = cap[0].upper() + cap[1:]
    if cap[-1] not in ".!?":
        cap += "."
    kws = data.get("keywords")
    if not isinstance(kws, list):
        raise BadAnswer("no keyword list in the answer")
    out: list[str] = []
    for k in kws:
        if not isinstance(k, str):
            continue
        k = " ".join(k.split()).strip(" .,;:-#").lower()
        # a year ("1920s"), accents ("café") and a title as written on the picture are kept;
        # the caption's language check above catches an answer in the wrong language
        if k and len(k) <= 40 and any(c.isalnum() for c in k) and k not in out:
            out.append(k)
    if len(out) < 3:
        raise BadAnswer(f"fewer than 3 usable keywords: {kws!r}"[:200])
    return {"caption": cap, "keywords": out[:MAX_KEYWORDS]}


def parse(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError as e:
        raise BadAnswer(f"not JSON: {text[:120]!r}") from e
    return clean(data)


# ------------------------------------------------------------------ prepare (CPU pool)

def prepare(p: dict[str, Any]) -> str:
    """The original as the model sees it: decoded as the thumbnail is, transparency on white,
    at most SIDE px on its long side, as a JPEG data URL (small to pass between processes)."""
    src = p["source_path"]
    if not src:
        raise ValueError("the item has no original file")
    if p["kind"] == "video":
        im = media._video(src, SIDE)  # noqa: SLF001 - the thumbnail's own decoders
    elif p["kind"] in ("book_page", "spread", "page_region"):
        im = media._page(p, SIDE)  # noqa: SLF001
    else:
        im = media._image(src, SIDE)  # noqa: SLF001
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im)
    return llama.image_data_url(im, SIDE)


# ------------------------------------------------------------------ the model (GPU thread)

def _release_app_gpu() -> None:
    """Ask a running app to close a text encoder that sits on the GPU (best effort)."""
    from ..server import running_server  # noqa: PLC0415

    d = running_server()
    if not d:
        return
    req = urllib.request.Request(f"http://127.0.0.1:{int(d['port'])}/api/search/release-gpu", data=b"{}",
                                 method="POST", headers={"Content-Type": "application/json", "x-visual-library": "1"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=90) as r:
            r.read()
    except OSError as e:
        LOG.info("could not ask the app to free the GPU: %s", e)


def _able(c: dict[str, Any]) -> bool:
    return c["capability"] >= CARD_CAPABILITY and c["driver"] >= gpu.DRIVER_MIN


def card_fits() -> bool:
    """Has this PC a graphics card that can run the model? Without one (none, too old, too small)
    the app does not describe by itself (describe.off_reason): the processor would need minutes
    for a picture, and a card that is too small never has the room it waits for."""
    c = gpu.card()
    return c is not None and _able(c) and c["total_mb"] >= CARD_MB


def _on_card(free_mb: float) -> bool:
    """A run that was started by hand on such a PC: the processor does it, or a small card that
    is empty now (a laptop whose screen runs on the other one). True when nothing is known about
    the card: llama-server then finds out by itself."""
    c = gpu.card()
    return c is None or _able(c) and (c["total_mb"] >= CARD_MB or free_mb >= NEED_VRAM_MB)


def start_model(on_card: bool = True) -> Any:
    """Start the captioner's llama-server; returns its client (tests replace this)."""
    s = llama.Server(model_name(), ctx=CTX, parallel=SLOTS, extra=KV, on_card=on_card)
    return s.start()


def _open() -> None:
    name = model_name()
    if not name:
        raise RuntimeError("no captioner in library.toml (models.captioner)")
    why = halt_reason()
    if why:
        raise _halted(why)
    f = marker_file()
    write_marker(f)
    try:
        _release_app_gpu()
        g = gpu.smi()
        on_card = _on_card(g.get("free_mb", NEED_VRAM_MB) if g else NEED_VRAM_MB)
        for _ in range(VRAM_WAIT_S):  # a closed encoder takes a moment to give its memory back
            if not on_card or g is None or g.get("free_mb", NEED_VRAM_MB) >= NEED_VRAM_MB:
                break
            time.sleep(1)
            g = gpu.smi()
        if on_card and g is not None and g.get("free_mb", NEED_VRAM_MB) < NEED_VRAM_MB:
            raise NotEnoughVram(
                f"only {g['free_mb'] / 1024:.1f} GB of the GPU's memory is free; descriptions need about "
                f"{NEED_VRAM_MB / 1024:.1f} GB. Close programs that use the GPU (games, 3D apps, LM Studio) and run again")
        t0 = time.perf_counter()
        client = start_model() if on_card else start_model(on_card=False)
        _STATE["client"] = client
        _STATE["load_s"] = round(getattr(client, "load_s", time.perf_counter() - t0), 1)
        srv = getattr(client, "server", None)
        write_marker(f, llama_pid=getattr(srv, "pid", None))
        g2 = gpu.smi()
        if g is not None and g2 is not None:
            _STATE["vram_model_mb"] = round(g2["used_mb"] - g["used_mb"])
    except BaseException as e:
        _close()
        if isinstance(e, NotEnoughVram):
            PROBLEM.update(kind="gpu", reason=str(e))
        elif isinstance(e, Exception) and not isinstance(e, jobs.StagePause):
            PROBLEM.update(kind="model", reason=f"The description model could not start ({told(e)})."[:400])
        raise


def _close() -> None:
    c = _STATE.pop("client", None)
    srv = getattr(c, "server", None)
    try:
        if srv is not None:
            srv.stop()
    finally:
        release_marker(marker_file())


def _client() -> Any:
    if "client" not in _STATE:
        _open()
    return _STATE["client"]


class _Paused(Exception):
    pass


def _label(p: dict[str, Any]) -> str:
    """The kind of picture, for the speed report."""
    if p.get("quality") == "low":
        return "low-res"
    if p.get("source_kind") == "films":
        return "film still"
    if p.get("source_kind") == "games":
        return "game video" if p.get("kind") == "video" else "game screen"
    if p.get("source_kind") == "folders":
        return "folder picture"
    return {"book_page": "book page", "spread": "book spread", "page_region": "book picture"}.get(
        str(p.get("kind")), str(p.get("kind")))


def describe_one(client: Any, p: dict[str, Any], url: str) -> dict[str, Any]:
    err: Exception | None = None
    t0 = time.perf_counter()
    for attempt in range(TRIES):
        why = halt_reason()
        if why:
            raise _Paused(why)
        try:
            text, timings = client.chat_raw(PROMPT, url, SCHEMA, temperature=0.2 if attempt == 0 else 0.5)
            r = parse(text)
        except (BadAnswer, llama.LlamaError) as e:
            err = e
            srv = getattr(client, "server", None)
            if srv is not None and not srv.alive():
                raise _died() from e
            continue
        except OSError as e:  # connection refused or reset: the server may have died
            srv = getattr(client, "server", None)
            if srv is not None and not srv.alive():
                raise _died() from e
            err = e
            continue
        t1 = time.perf_counter()
        with _STATS_LOCK:
            if len(STATS) < 200_000:
                STATS.append({"item_id": p["id"], "label": _label(p), "t0": t0, "t1": t1, "tries": attempt + 1,
                              "prompt_n": timings.get("prompt_n"), "predicted_n": timings.get("predicted_n")})
        return {**r, "tries": attempt + 1}
    assert err is not None  # it was tried at least once
    raise BadAnswer(f"no usable description after {TRIES} tries: {said(err)}")


def compute(pairs: list[tuple[dict[str, Any], str]]) -> list[Any]:
    """In the GPU thread: one description per picture (or that picture's error). Paused (stop
    file) or a dead model pauses the stage for the run: the batch goes back uncharged."""
    client = _client()
    srv = getattr(client, "server", None)
    if srv is not None and not srv.alive():
        _close()
        raise _died()
    with ThreadPoolExecutor(SLOTS, thread_name_prefix="vl-describe") as ex:
        futs = [ex.submit(describe_one, client, p, url) for p, url in pairs]
        out: list[Any] = []
        paused: str | None = None
        for f in futs:
            try:
                out.append(f.result())
            except _Paused as e:
                paused = paused or str(e.args[0])
                out.append(None)
            except jobs.StagePause:
                _close()  # the model is gone or going: free the GPU now, not at the run's end
                raise
            except Exception as e:  # noqa: BLE001 - this picture fails alone
                out.append(e)
    g = gpu.smi()
    if g is not None:
        with _STATS_LOCK:
            if len(GPU_SAMPLES) < 100_000:
                GPU_SAMPLES.append(g)
    why = paused or halt_reason()
    if why:
        _close()  # paused: give the GPU's memory back now, the run may go on with other stages
        raise _halted(why)
    if srv is not None and not srv.alive():
        _close()
        raise _died()
    return out


def save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    now = db.now()
    cap, kws = r["caption"], list(r["keywords"])
    rows = ((KIND, cap, db.fold(cap + " \u00b7 " + " ".join(kws))),
            (KEYWORDS_KIND, ", ".join(kws), ""))  # the keywords are searched in the description's row
    for kind, text, search in rows:
        conn.execute(
            "INSERT INTO texts (item_id, kind, origin, model, lang, text, search, updated_at) "
            "VALUES (?, ?, 'auto', ?, 'en', ?, ?, ?) ON CONFLICT (item_id, kind, origin) DO UPDATE SET "
            "model = excluded.model, lang = excluded.lang, text = excluded.text, search = excluded.search, "
            "updated_at = excluded.updated_at",
            (p["id"], kind, p["model"], text, search, now))


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    d["model"] = model_name()
    return d


def _only_on_request() -> bool:
    """Never part of a run of all stages: Update ends without waiting for it."""
    return False


DESCRIBE = jobs.register(jobs.Stage(
    name=NAME, version="", version_of=stage_version, device="gpu", where="0", where_of=_where,
    compute=compute, save=save, payload=_payload, prepare=prepare, batch=BATCH, open=_open, close=_close,
    priority=-10, priority_sql=PRIORITY_SQL, default_run=_only_on_request, max_attempts=2))

__all__ = ["DESCRIBE", "KIND", "KEYWORDS_KIND", "PROMPT", "SCHEMA", "clean", "compute", "parse", "prepare", "save",
           "stage_version"]
