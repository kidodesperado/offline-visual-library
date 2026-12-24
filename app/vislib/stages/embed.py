"""Image-text embeddings: the GPU stage ``embed``.

Each visible picture (image, video poster frame, book page, spread, page picture) gets one
L2-normalised vector from the model named by library.toml ``models.embedding``
(mistral-embed-1b), stored as float16 in ``embeddings``.

* The model sees what it was trained on: the **original** scaled so its longest side is
  448 px with cv2 ``INTER_AREA`` (its processor's own transform). The 400 px thumbnails are
  not used: WebP and a second resize moved their vectors away from the original's (cosine
  0.89 on 110 pictures).
* ``prepare`` decodes and scales in the CPU pool (book pages are rendered there), so the
  GPU thread only runs the model, ``batch`` pictures at a time.
* One picture the model cannot take fails alone: a failed batch is retried picture by
  picture inside the same call.
* No CUDA: the model runs on the CPU (slow, but everything still works).
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

import cv2
import numpy as np
from PIL import Image

from .. import config, copyinfo, db, embedders, jobs
from . import books, media

SIDE = 448  # the model's input: longest side (preprocessor_config.json "size")
DECODE_W = 2 * SIDE  # decode at least this wide, then scale down with INTER_AREA
BATCH = 32  # pictures per GPU call (about 3 GB of VRAM with the model)
VERSION = "v1"
BACKGROUND = (255, 255, 255)  # transparent areas: on white, as the thumbnails show them

# every visible picture; hidden ones (split pages, spread halves, text pages) are left out
WHERE = media.MEDIA_KINDS + " AND i.hidden = 0"

_MODEL: dict[str, Any] = {}


def model_name() -> str:
    return str(config.settings().models.get("embedding") or "")


def stage_version() -> str:
    """The model is part of the version: another model in library.toml re-embeds all."""
    return f"{model_name()}:{VERSION}"


def to_input(im: Image.Image) -> np.ndarray:
    """RGB uint8 array with the longest side at most SIDE (INTER_AREA, as in training)."""
    if im.mode == "RGBA":
        bg = Image.new("RGBA", im.size, (*BACKGROUND, 255))
        im = Image.alpha_composite(bg, im)
    a = np.asarray(im.convert("RGB"), dtype=np.uint8)
    h, w = a.shape[:2]
    scale = SIDE / max(h, w)
    if scale < 1:
        a = cv2.resize(a, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(a)


def prepare(p: dict[str, Any]) -> np.ndarray:
    """In the CPU pool: the original, decoded as the thumbnail is (EXIF orientation, colour
    profile to sRGB, very tall pictures cut to 3:1 from the top), scaled for the model."""
    src = p["source_path"]
    if not src:
        raise ValueError("the item has no original file")
    if p["kind"] == "video":
        im = media._video(src, DECODE_W)  # noqa: SLF001 - the thumbnail's own decoders
    elif p["kind"] in ("book_page", "spread", "page_region"):
        im = media._page(p, DECODE_W)  # noqa: SLF001
    else:
        im = media._image(src, DECODE_W)  # noqa: SLF001
    return to_input(im)


def available() -> bool:
    """Can this library embed at all: a GPU worker, a known model, its files in models/?
    Stages that wait for vectors (evolution) wait only then, so they never wait forever."""
    name = model_name()
    return config.settings().workers_gpu >= 1 and name in embedders.EMBEDDERS and embedders.here(name)


def _open() -> None:
    """In the GPU thread: load the model once per run (one model in VRAM at a time)."""
    name = model_name()
    if name not in embedders.EMBEDDERS:
        raise RuntimeError(f"no embedding model called {name!r} (library.toml models.embedding)")
    _MODEL["m"] = embedders.EMBEDDERS[name]()  # torch loads only now


def _close() -> None:
    m = _MODEL.pop("m", None)
    if m is not None:
        m.close()


def embedder() -> Any:
    if "m" not in _MODEL:
        _open()
    return _MODEL["m"]


OOM_WAIT_S = 5.0


def _oom(e: BaseException) -> bool:
    return "out of memory" in str(e).lower()


def _free_vram(m: Any) -> None:
    try:
        m.torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001, S110 - only an attempt
        pass


def compute(pairs: list[tuple[dict[str, Any], np.ndarray]]) -> list[Any]:
    """In the GPU thread: one float16 vector per picture, or the error of the one that failed.
    Out of GPU memory is never a picture's fault: after one wait and retry the stage pauses
    for this run (jobs.GpuBusy) and its pictures stay queued."""
    m = embedder()
    ims = [Image.fromarray(a) for _, a in pairs]
    for attempt in range(2):
        try:
            return [v.astype(np.float16) for v in m.images(ims)]
        except Exception as e:  # noqa: BLE001 - find the picture that broke the batch
            if not _oom(e):
                break
            _free_vram(m)
            if attempt:
                raise jobs.GpuBusy(f"the GPU is out of memory ({e.__class__.__name__})") from e
            time.sleep(OOM_WAIT_S)
    if len(ims) == 1:
        return [m.images(ims)[0].astype(np.float16)]
    out: list[Any] = []
    for im in ims:
        try:
            out.append(m.images([im])[0].astype(np.float16))
        except Exception as e:  # noqa: BLE001
            if _oom(e):
                _free_vram(m)
                raise jobs.GpuBusy(f"the GPU is out of memory ({e.__class__.__name__})") from e
            out.append(e)
    return out


def save(conn: sqlite3.Connection, p: dict[str, Any], vec: np.ndarray) -> None:
    v = np.asarray(vec, dtype="<f2").reshape(-1)
    if not np.isfinite(v).all():
        raise ValueError("the model returned a vector that is not finite")
    conn.execute(
        "INSERT INTO embeddings (item_id, model, dim, vec, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (item_id) DO UPDATE SET model = excluded.model, dim = excluded.dim, vec = excluded.vec, "
        "updated_at = excluded.updated_at",
        (p["id"], p["model"], int(v.size), v.tobytes(), db.now()))
    # search notices every change by this counter (vislib.vectors), even two in one second
    conn.execute("INSERT INTO settings_kv (key, value) VALUES ('embeddings:gen', '1') "
                 "ON CONFLICT (key) DO UPDATE SET value = CAST(value AS INTEGER) + 1")
    books.forget_stage(conn, int(p["id"]), "autotag")  # a new vector, new auto-tags
    # a book picture's new vector changes its book's design-evolution groups
    book = conn.execute("SELECT b.id FROM items i JOIN items b ON b.source_file_id = i.source_file_id AND b.kind = 'book' "
                        "WHERE i.id = ? AND i.kind IN ('book_page', 'page_region', 'spread')", (p["id"],)).fetchone()
    if book is not None:
        books.forget_stage(conn, int(book[0]), "evolution")


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    d["model"] = model_name()
    return d


def _where() -> str:
    """Nothing waits for a model that is not here. It may not have been downloaded yet (then every
    picture is due as soon as it is), or a copy was made without it: new pictures get their vectors
    in the main library."""
    return WHERE if "search" not in copyinfo.left_out() and embedders.here(model_name()) else "0"


EMBED = jobs.register(jobs.Stage(
    name="embed", version="", version_of=stage_version, device="gpu", where=WHERE, where_of=_where,
    compute=compute, save=save, payload=_payload, prepare=prepare, batch=BATCH,
    open=_open, close=_close, priority=5))

__all__ = ["EMBED", "SIDE", "compute", "prepare", "save", "stage_version", "to_input"]
