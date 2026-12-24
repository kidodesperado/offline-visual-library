"""Vector search over the embeddings.

The vectors live in ``embeddings`` (float16, one per item, written by the ``embed`` stage).
Search loads the current model's vectors into memory once, as one float32 matrix (about
0.3 GB for 75,000 pictures), and scans it exactly: a matrix product is about 20 ms, every
filter of the grid is a set of item ids turned into a mask over the same rows, and nothing
native has to load into SQLite.

* Only pictures that are visible now are returned: the index may hold vectors of items
  hidden since (a page split into its pictures), and each search masks them out.
* The index is reloaded when the table changed: its row count and the ``embeddings:gen``
  counter that every save bumps. While an ingest is embedding, it is reloaded at most every
  ``RELOAD_S`` seconds, in one thread, and searches meanwhile use the previous index.
* Text queries need the model's text encoder: :func:`text_vector` loads it on first use and
  keeps it, on the GPU only when enough VRAM is free (an ingest may be using it), else on
  the CPU. It has its own lock, so loading it never holds up picture searches. The server
  uses :func:`text_vector_now`, which loads it in the background and answers "loading"
  meanwhile; after ``IDLE_S`` without a text query it leaves memory again.
* The model is a download of its own. While it is not here nothing tries to load it, searches go by
  words, and :func:`missing` says so in a sentence.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import numpy as np

from . import config, copyinfo, embedders
from .trouble import told

RELOAD_S = 30.0  # at most one reload in this many seconds while the table keeps changing
GPU_FREE_GB = 4.0  # the text encoder goes on the GPU only with this much VRAM free
IDLE_S = 900.0  # the text encoder leaves memory after this long without a text query
QUERY_CACHE = 256  # query vectors remembered
BAND = 0.06  # text search: hits this close to the best one (cosine) ...
RATIO = 0.65  # ... and this far from the query's median score to its best ...
MIN_GAP = 0.05  # ... when the best stands this far above the median at all ...
BAND_MAX = 600  # ... at most this many
RETRY_S = 120.0  # a text encoder that failed to load is tried again after this long
VISIBLE_TTL = 30.0  # the visible pictures' mask is remembered this long
LIKE_N = 300  # find similar: this many nearest pictures, best first (there is no cliff in the scores)
LOAD_WAIT_S = 180.0  # a picture search waits this long for the encoder to load
NOT_ALONG = ('This copy was made without "Search by meaning", so it cannot look for pictures like this one. Take that part along '
             "when you update the copy.")
NOT_HERE = ('This needs the download "Search by meaning", which is not here yet. You can get it on the page Getting started, in the '
            "Tools menu.")

_LOCK = threading.Lock()  # the cached index
_LOAD = threading.Lock()  # one reload at a time
_TEXT = threading.Lock()  # the text model
_CACHE: dict[str, Any] = {}


@dataclass(frozen=True)
class Index:
    model: str
    ids: np.ndarray  # int64, ascending
    mat: np.ndarray  # float32, len(ids) x dim, rows L2-normalised
    stamp: tuple[int, int]
    loaded: float = 0.0

    def __len__(self) -> int:
        return int(self.ids.size)

    @property
    def dim(self) -> int:
        return int(self.mat.shape[1]) if self.mat.ndim == 2 else 0

    def row(self, item_id: int) -> int | None:
        i = int(np.searchsorted(self.ids, item_id))
        return i if i < self.ids.size and int(self.ids[i]) == item_id else None

    def vector(self, item_id: int) -> np.ndarray | None:
        r = self.row(item_id)
        return None if r is None else self.mat[r]

    def scores(self, vec: np.ndarray) -> np.ndarray:
        """Cosine similarity of every row to ``vec``."""
        v = np.asarray(vec, dtype=np.float32).reshape(-1)
        if v.size != self.dim:
            raise ValueError(f"the query has {v.size} dimensions, the index {self.dim}")
        n = float(np.linalg.norm(v))
        return self.mat @ (v / n if n > 0 else v)

    def mask(self, item_ids: Iterable[int]) -> np.ndarray:
        """Boolean mask of the rows whose item is in ``item_ids``."""
        want = np.fromiter((int(i) for i in item_ids), dtype=np.int64)
        return np.isin(self.ids, want)

    def search(self, vec: np.ndarray, k: int = 50, within: Iterable[int] | None = None,
               exclude: int | None = None) -> list[tuple[int, float]]:
        """The k nearest items as (item_id, cosine), best first, among ``within`` (item ids)
        if given."""
        if not len(self) or k <= 0:
            return []
        s = self.scores(vec)
        if within is not None:
            s = np.where(self.mask(within), s, -np.inf)
        if exclude is not None and (r := self.row(exclude)) is not None:
            s[r] = -np.inf
        s = np.where(np.isfinite(s), s, -np.inf)  # a NaN never ranks
        k = min(k, s.size)
        top = np.argpartition(-s, k - 1)[:k]
        top = top[np.argsort(-s[top], kind="stable")]
        return [(int(self.ids[i]), float(s[i])) for i in top if np.isfinite(s[i])]


def model_name() -> str:
    return str(config.settings().models.get("embedding") or "")


def _stamp(conn: sqlite3.Connection, model: str) -> tuple[int, int]:
    n = conn.execute("SELECT count(*) FROM embeddings WHERE model = ?", (model,)).fetchone()[0]
    g = conn.execute("SELECT value FROM settings_kv WHERE key = 'embeddings:gen'").fetchone()
    return int(n), int(g[0]) if g else 0


def load(conn: sqlite3.Connection, model: str | None = None) -> Index:
    model = model or model_name()
    stamp = _stamp(conn, model)
    ids: list[int] = []
    blobs: list[bytes] = []
    dim = 0
    for item_id, d, vec in conn.execute("SELECT item_id, dim, vec FROM embeddings WHERE model = ? ORDER BY item_id", (model,)):
        if dim and d != dim:
            raise ValueError(f"embeddings of {model} have two sizes ({dim} and {d})")
        dim = int(d)
        ids.append(int(item_id))
        blobs.append(vec)
    if not ids:
        return Index(model, np.zeros(0, np.int64), np.zeros((0, 0), np.float32), stamp, time.monotonic())
    mat = np.frombuffer(b"".join(blobs), dtype="<f2").reshape(len(ids), dim).astype(np.float32)
    mat /= np.maximum(np.linalg.norm(mat, axis=1, keepdims=True), 1e-12)
    return Index(model, np.asarray(ids, np.int64), mat, stamp, time.monotonic())


def current(conn: sqlite3.Connection) -> Index:
    """The cached index; reloaded when the table changed (see the module docstring)."""
    model = model_name()
    with _LOCK:
        idx: Index | None = _CACHE.get("index")
    if idx is not None and idx.model == model:
        if idx.stamp == _stamp(conn, model) or (len(idx) and time.monotonic() - idx.loaded < RELOAD_S):
            return idx
        if not _LOAD.acquire(blocking=False):
            return idx  # another thread is reloading: answer from the previous index
    else:
        _LOAD.acquire()
    try:
        with _LOCK:
            cached = _CACHE.get("index")
        if cached is not None and cached is not idx and cached.model == model:
            return cached  # reloaded by another thread while this one waited
        fresh = load(conn, model)
        with _LOCK:
            _CACHE["index"] = fresh
        return fresh
    finally:
        _LOAD.release()


def visible(conn: sqlite3.Connection) -> list[int]:
    """Ids of the pictures search may return (the embed stage's own condition)."""
    from .stages import embed  # noqa: PLC0415

    return [int(r[0]) for r in conn.execute(f"SELECT i.id FROM items i WHERE {embed.WHERE}")]  # noqa: S608


def _within(conn: sqlite3.Connection, within: Iterable[int] | None) -> set[int]:
    shown = set(visible(conn))
    return shown if within is None else shown & {int(i) for i in within}


def similar(conn: sqlite3.Connection, item_id: int, k: int = 50,
            within: Iterable[int] | None = None) -> list[tuple[int, float]]:
    """Visible pictures that look like this one (the item itself left out). Empty if it has
    no vector."""
    idx = current(conn)
    v = idx.vector(item_id)
    return [] if v is None else idx.search(v, k, _within(conn, within), exclude=item_id)


def _text_device() -> str:
    from . import gpu  # noqa: PLC0415
    from .stages import describe  # noqa: PLC0415 - the captioner's llama-server

    if describe.gpu_busy():
        return "cpu"  # one model in VRAM at a time: the descriptions hold the GPU
    try:
        import torch  # noqa: PLC0415

        if (torch.cuda.is_available() and torch.cuda.mem_get_info()[0] >= GPU_FREE_GB * 1024**3
                and gpu.usable()):
            return "cuda"
    except Exception:  # noqa: BLE001 - no CUDA, or the driver is busy: the CPU always works
        pass
    return "cpu"


def _new_text_model() -> Any:
    """Build the text encoder (about 20 s cold). Takes no lock: the caller swaps it in."""
    name = model_name()
    if name not in embedders.EMBEDDERS:
        raise RuntimeError(f"no embedding model called {name!r} (library.toml models.embedding)")
    return embedders.EMBEDDERS[name](device=_text_device())  # torch loads only now


def _install(m: Any) -> None:
    """Under _TEXT: make ``m`` the text encoder (closing an older one)."""
    old = _CACHE.pop("text_model", None)
    if old is not None and old is not m and hasattr(old, "close"):
        old.close()
    _CACHE["text_model"] = m
    _CACHE.pop("text_error", None)


def _encode(m: Any, text: str) -> np.ndarray:
    """Under _TEXT. The vector of one query, remembered (search as you type asks again)."""
    seen: dict[tuple[str, str], np.ndarray] = _CACHE.setdefault("text_queries", {})
    key = (getattr(m, "name", ""), text)  # kept when the model rests: paging a result needs no reload
    v = seen.get(key)
    if v is None:
        v = np.asarray(m.texts([text])[0], dtype=np.float32)
        if len(seen) >= QUERY_CACHE:
            seen.pop(next(iter(seen)))
        seen[key] = v
    _touch()
    return v


def _ready(m: Any) -> bool:
    return m is not None and getattr(m, "name", "") == model_name()


def text_vector(text: str) -> np.ndarray:
    """The query's vector from the embedding model's text encoder (loaded once, kept). Blocks
    while the model loads (about 20 s cold): the CLI's way. The server uses text_vector_now."""
    if (why := missing()) is not None:
        raise RuntimeError(why)
    with _TEXT:
        m = _CACHE.get("text_model")
        if not _ready(m):
            m = _new_text_model()
            _install(m)
        return _encode(m, text)


def image_vector(im: Any) -> np.ndarray:
    """An outside picture's vector (a dropped or pasted picture), from the same
    model as the library's (its image side). Blocks while the model loads (about 20 s cold):
    the server calls it in a worker thread, never in the event loop. The load is the same
    background load a text search starts (text searches answer by words meanwhile), and a
    failure rests the model as a failed text query does."""
    if not model_name():
        raise RuntimeError("no embedding model is set (library.toml models.embedding)")
    if (why := missing()) is not None:
        raise RuntimeError(why)
    with _LOCK:
        ready = _ready(_CACHE.get("text_model"))
    if not ready:
        if _failed_recently():
            raise RuntimeError(f"the model did not load: {_CACHE['text_error'][2]}")
        _start_loading()
    with _LOCK:
        th = _CACHE.get("text_loader")
    if th is not None:
        th.join(LOAD_WAIT_S)
    broken = None
    with _TEXT:  # an encode only, never a load
        m = _CACHE.get("text_model")
        if not _ready(m):
            err = _CACHE.get("text_error")
            raise RuntimeError(f"the model did not load{': ' + err[2] if err else ' in time'}")
        try:
            v = np.asarray(m.images([im])[0], dtype=np.float32)
        except Exception as e:
            broken = _CACHE.pop("text_model", None)
            _CACHE["text_error"] = (model_name(), time.monotonic(), told(e))
            err_out = e
    if broken is not None:
        if hasattr(broken, "close"):
            broken.close()  # frees its VRAM (out of GPU memory: an ingest took it); tried again later
        raise err_out
    _touch()
    return v


def nearest(conn: sqlite3.Connection, vec: np.ndarray, k: int = LIKE_N,
            exclude: int | None = None) -> list[int]:
    """Find similar: the k visible pictures nearest to ``vec``, best first, over
    the whole library (the grid's filters then pick from them, as with search by meaning)."""
    idx = current(conn)
    if not len(idx) or vec.shape[-1] != idx.dim:
        return []
    s = np.where(_visible_mask(conn, idx), idx.scores(vec), -np.inf)
    if exclude is not None and (r := idx.row(exclude)) is not None:
        s[r] = -np.inf
    s = np.where(np.isfinite(s), s, -np.inf)
    k = min(k, s.size)
    top = np.argpartition(-s, k - 1)[:k]
    top = top[np.argsort(-s[top], kind="stable")]
    return [int(idx.ids[i]) for i in top if np.isfinite(s[i])]


def _failed_recently() -> bool:
    err = _CACHE.get("text_error")
    return err is not None and err[0] == model_name() and time.monotonic() - err[1] < RETRY_S


def stayed_home() -> bool:
    """Is this a copy that was made without the search model?"""
    return "search" in copyinfo.left_out()


def missing() -> str | None:
    """Why the search model is not in this library, for the user; None: it is. Nothing tries to load it
    while it is missing, and nothing waits for it."""
    return NOT_ALONG if stayed_home() else None if embedders.here(model_name()) else NOT_HERE


def try_again() -> None:
    """The model has just arrived: a load that failed before says nothing about it."""
    _CACHE.pop("text_error", None)


def text_vector_now(text: str) -> tuple[np.ndarray | None, str]:
    """For the server: (vector, "on") when the text encoder is ready; else (None, "loading")
    and it starts loading in the background, (None, "missing") when the model was not downloaded, or
    (None, "off") when it cannot load (tried again after RETRY_S). Never waits for a load: a
    search answers by its words meanwhile."""
    if not model_name() or stayed_home():
        return None, "off"
    if missing():
        return None, "missing"
    with _LOCK:
        loading = _CACHE.get("text_loader") is not None
        known = (_CACHE.get("text_queries") or {}).get((model_name(), text))
    if known is not None:
        return known, "on"  # asked before (the next page of a result): no model needed
    if not loading:
        broken = None
        with _TEXT:  # held only by encodes (milliseconds on the GPU) and swaps, never by a load
            m = _CACHE.get("text_model")
            if _ready(m):
                try:
                    return _encode(m, text), "on"
                except Exception as e:  # noqa: BLE001 - out of GPU memory (an ingest took it): rest, retry later
                    broken = _CACHE.pop("text_model", None)
                    _CACHE["text_error"] = (model_name(), time.monotonic(), told(e))
        if broken is not None:
            if hasattr(broken, "close"):
                broken.close()  # frees its VRAM; the next load picks the device again
            return None, "off"
        if _failed_recently():
            return None, "off"
        _start_loading()
    return None, "loading"


def _start_loading() -> None:
    with _LOCK:
        if _CACHE.get("text_loader") is not None:
            return
        name = model_name()  # read here: the thread may outlive the caller's library root (tests)

        def run() -> None:
            try:
                m = _new_text_model()
                if _gpu_taken(m):  # the descriptions took the GPU while this loaded
                    m.close()
                    m = _new_text_model()  # on the CPU now
                with _TEXT:
                    if _gpu_taken(m):
                        m.close()
                        raise RuntimeError("the GPU was taken by the descriptions while the text encoder loaded")
                    _install(m)
                    _touch()
            except Exception as e:  # noqa: BLE001 - the server goes on by words; the log says why
                _CACHE["text_error"] = (name, time.monotonic(), told(e))
                import logging  # noqa: PLC0415

                logging.getLogger(__name__).error("text encoder did not load: %r", e)
            finally:
                with _LOCK:
                    _CACHE["text_loader"] = None

        th = threading.Thread(target=run, name="text-encoder-load", daemon=True)
        _CACHE["text_loader"] = th
        th.start()


def _touch() -> None:
    """A text query just ran: the model stays IDLE_S more, then goes (frees VRAM for an ingest)."""
    with _LOCK:
        _CACHE["text_used"] = time.monotonic()
        old = _CACHE.get("text_timer")
        if old is not None:
            old.cancel()
        tm = threading.Timer(IDLE_S, _idle_close)
        tm.daemon = True
        _CACHE["text_timer"] = tm
        tm.start()


def _idle_close() -> None:
    with _TEXT:
        if time.monotonic() - _CACHE.get("text_used", 0.0) < IDLE_S * 0.5:  # coarse clocks: half, not all
            return  # used again while this timer fired: a newer timer closes it later
        m = _CACHE.pop("text_model", None)
    if m is not None and hasattr(m, "close"):
        m.close()


def _gpu_taken(m: Any) -> bool:
    """Is ``m`` on the GPU while the captioner holds it? One model in VRAM at a time."""
    from .stages import describe  # noqa: PLC0415

    return getattr(m, "device", "cpu") == "cuda" and describe.gpu_busy()


def release_gpu(wait_s: float = 60.0) -> bool:
    """Close the text encoder if it sits on the GPU (the descriptions need the memory);
    the next search loads it again, on the CPU while the GPU is busy. A load under way is
    waited for (up to ``wait_s``): it re-checks the GPU when it ends and moves to the CPU.
    True if one was closed."""
    th = _CACHE.get("text_loader")
    if th is not None and th is not threading.current_thread():
        th.join(wait_s)
    with _TEXT:
        m = _CACHE.get("text_model")
        if m is None or getattr(m, "device", "cpu") != "cuda":
            return False
        _CACHE.pop("text_model", None)
    if hasattr(m, "close"):
        m.close()
    return True


def text_state() -> str:
    """on / loading / idle (loads on the next search) / missing (not downloaded yet) / off,
    without loading anything."""
    if not model_name() or stayed_home():
        return "off"
    if missing():
        return "missing"
    if _CACHE.get("text_loader") is not None:
        return "loading"
    if _ready(_CACHE.get("text_model")):
        return "on"
    return "off" if _failed_recently() else "idle"


def text_search(conn: sqlite3.Connection, text: str, k: int = 50,
                within: Iterable[int] | None = None) -> list[tuple[int, float]]:
    vec = text_vector(text)
    return current(conn).search(vec, k, _within(conn, within))


def band(hits: list[tuple[int, float]], median: float) -> list[tuple[int, float]]:
    """The hits of a text search worth showing (best first in, best first out). Text-to-
    picture scores have no clear cliff and their spread differs per query, so the cut is
    relative to this query's own scores (``median`` over every visible picture): a hit must
    be within BAND of the best and in the top (1 - RATIO) of the way from the median to the
    best; a query whose best is less than MIN_GAP over the median ("qwxz", one letter) fits
    nothing."""
    if not hits or hits[0][1] - median < MIN_GAP:
        return []
    best = hits[0][1]
    floor = max(best - BAND, median + RATIO * (best - median))
    return [h for h in hits if h[1] >= floor][:BAND_MAX]


def _visible_mask(conn: sqlite3.Connection, idx: Index) -> np.ndarray:
    """Rows of pictures that are visible now, remembered a short while per index."""
    key = (idx.model, idx.stamp, len(idx))
    now = time.monotonic()
    with _LOCK:
        hit = _CACHE.get("visible")
    if hit is not None and hit[0] == key and now - hit[1] < VISIBLE_TTL:
        return hit[2]
    mask = idx.mask(visible(conn))
    with _LOCK:
        _CACHE["visible"] = (key, now, mask)
    return mask


def text_matches(conn: sqlite3.Connection, vec: np.ndarray) -> list[int]:
    """Visible pictures that fit the query's vector, best first (see band)."""
    idx = current(conn)
    if not len(idx):
        return []
    s = idx.scores(vec)
    mask = _visible_mask(conn, idx)
    if not mask.any():
        return []
    median = float(np.median(s[mask]))
    keep = np.where(mask, s, -np.inf)
    k = min(BAND_MAX, int(mask.sum()))
    top = np.argpartition(-keep, k - 1)[:k]
    top = top[np.argsort(-keep[top], kind="stable")]
    return [i for i, _ in band([(int(idx.ids[r]), float(keep[r])) for r in top], median)]


def forget() -> None:
    """Drop the cached index and text model (frees memory; tests)."""
    with _TEXT, _LOCK:
        m = _CACHE.pop("text_model", None)
        tm = _CACHE.pop("text_timer", None)
        if tm is not None:
            tm.cancel()
        _CACHE.clear()
    if m is not None and hasattr(m, "close"):
        m.close()


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    from .stages import embed  # noqa: PLC0415

    model = model_name()
    rows = {r[0]: r[1] for r in conn.execute("SELECT model, count(*) FROM embeddings GROUP BY model")}
    due_sql = f"{embed.WHERE} AND i.source_missing = 0 AND i.metadata_only = 0"
    due = conn.execute(f"SELECT count(*) FROM items i WHERE {due_sql}").fetchone()[0]  # noqa: S608
    have = conn.execute(f"SELECT count(*) FROM items i JOIN embeddings e ON e.item_id = i.id AND e.model = ? "  # noqa: S608
                        f"WHERE {due_sql}", (model,)).fetchone()[0]
    return {"model": model, "vectors": rows, "pictures": int(due), "embedded": int(have),
            "missing": int(due) - int(have)}
