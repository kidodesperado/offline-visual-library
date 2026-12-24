"""Thumbnails, colours and pHash.

- ``thumb``: decode the original once (images: Pillow, EXIF orientation applied, first
  frame of animations; videos: one frame at 10 % of the length via OpenCV) and write a
  WebP (or JPEG, library.toml ``thumbs``) ``thumbs.size`` px wide, at most 3x as tall, never
  upscaled, under ``data/thumbs/<id // 1000>/<id>.webp``. Nothing about the thumbnail is
  stored in the database: its path follows from the item id, so the folder stays portable.
- ``color``: k-means in Lab on the thumbnail -> up to 5 colours with weights (``colors``).
- ``phash``: 64-bit DCT perceptual hash of the thumbnail (``items.phash``), the classic
  pHash (32x32 grey, 8x8 low frequencies against their median), computed with OpenCV so
  no extra package is needed.

``color`` and ``phash`` run after ``thumb`` and read only the small thumbnail.
Book pages are pictures too: their thumbnail comes from vislib.pages (PDF pages
rendered straight at thumbnail size), and colours and pHash follow as for any image.
"""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageCms, ImageOps

from .. import config, db, heic, jobs, log, pages, paths, thumbpack

Image.MAX_IMAGE_PIXELS = None  # local originals are trusted (big art scans)
MAX_ASPECT = 3  # a thumbnail is at most 3x as tall as wide (very long pages are cropped from the top)
COLORS = 5
SAMPLE_PX = 128  # colours are computed on at most 128 x 128 pixels of the thumbnail
VIDEO_AT = 0.10  # video poster frame: 10 % into the video (skips black lead-ins)
FLAT_STD = 1.5  # a thumbnail flatter than this (grey std, 0..255) has no meaningful pHash
JPEG_BACKGROUND = (255, 255, 255)  # transparent areas in JPEG thumbnails (WebP keeps alpha)
SRGB = ImageCms.createProfile("sRGB")

# a book page no longer in its book (hidden as 'gone') has no picture to process
MEDIA_KINDS = "i.kind IN ('image', 'video', 'book_page', 'spread', 'page_region') AND i.broken_original = 0 AND i.hidden_reason IS NOT 'gone'"


def thumbs_dir() -> Path:
    return paths.data_dir() / "thumbs"


def thumb_path(item_id: int, fmt: str | None = None) -> Path:
    """Where an item's thumbnail lives (sharded: at most 1,000 files per folder)."""
    fmt = fmt or config.settings().thumb_format
    ext = "jpg" if fmt == "jpg" else "webp"
    return thumbs_dir() / f"{item_id // 1000:04d}" / f"{item_id}.{ext}"


def forget_lost(conn: sqlite3.Connection) -> int:
    """Thumbnails that count as made but whose file is gone or empty (a stick pulled out too early,
    the folder deleted to win room) are made again by the run that follows. One look through the
    folders: half a second for 100,000."""
    there: set[int] = set()
    try:
        with os.scandir(paths.long_path(thumbs_dir())) as it:
            folders = [e.path for e in it if e.is_dir()]
        for d in folders:
            with os.scandir(d) as it:
                there.update(int(n) for e in it if (n := e.name.partition(".")[0]).isdigit() and e.stat().st_size)
    except FileNotFoundError:
        pass
    done = conn.execute(f"SELECT sv.item_id FROM stage_versions sv JOIN items i ON i.id = sv.item_id WHERE sv.stage = 'thumb' AND {MEDIA_KINDS}")
    lost = [int(r[0]) for r in done.fetchall() if r[0] not in there]
    packs = {n: os.path.isfile(paths.long_path(thumbpack.file_of(n * thumbpack.PER_FILE))) for n in {i // thumbpack.PER_FILE for i in lost}}
    lost = [i for i in lost if not packs[i // thumbpack.PER_FILE]]  # on a copy they lie in there
    if lost:
        log.get("vislib.media").warning("%d small picture(s) are gone or empty: made again", len(lost))
        with db.transaction(conn):
            jobs.forget(conn, lost, "thumb")
    return len(lost)


# Whoever reads a thumbnail goes through these: on a copy most of them are not
# files of their own but lie in data/pack. The file comes first, so the main library pays nothing.

def thumb_bytes(item_id: int, path: str | None = None) -> tuple[bytes, str] | None:
    """The item's thumbnail and its type ("webp" or "jpg"); None when it has none."""
    p = path or paths.long_path(thumb_path(item_id))
    try:
        with open(p, "rb") as f:
            if data := f.read():
                return data, p.rpartition(".")[2]
    except FileNotFoundError:
        pass
    return thumbpack.read(item_id)


def open_thumb(item_id: int, path: str | None = None) -> Image.Image:
    """The item's thumbnail as a picture; FileNotFoundError when it has none."""
    try:
        return Image.open(path or paths.long_path(thumb_path(item_id)))
    except FileNotFoundError:
        packed = thumbpack.read(item_id)
        if packed is None:
            raise
        return Image.open(io.BytesIO(packed[0]))


def has_thumb(item_id: int) -> bool:
    return os.path.isfile(paths.long_path(thumb_path(item_id))) or thumbpack.read(item_id) is not None


# ------------------------------------------------------------------ decoding

def _rgb(im: Image.Image) -> Image.Image:
    """Any Pillow mode as RGB or RGBA (alpha kept for the WebP, ignored for colours)."""
    if im.mode in ("RGB", "RGBA"):
        return im
    if (im.mode == "P" and "transparency" in im.info) or im.mode in ("LA", "PA", "RGBa"):
        return im.convert("RGBA")
    if im.mode in pages.DEEP_GREY:
        return pages.deep_grey(im)
    if im.mode == "LAB":
        lab = ImageCms.createProfile("LAB")
        return ImageCms.applyTransform(im, ImageCms.buildTransform(lab, SRGB, "LAB", "RGB")) or im.convert("RGB")
    return im.convert("RGB")


def _srgb(im: Image.Image, icc: bytes | None) -> Image.Image:
    """The picture in sRGB: an embedded colour profile (Display P3, Adobe RGB, CMYK...) is
    applied, so the thumbnail and its colours look like the original does in a browser.
    A damaged profile falls back to the plain conversion."""
    if icc and im.mode in ("RGB", "RGBA", "CMYK", "L"):
        try:
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            out_mode = "RGBA" if im.mode == "RGBA" else "RGB"
            res = ImageCms.profileToProfile(im, src, SRGB, outputMode=out_mode)
            if res is not None:
                return res
        except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
            pass
    return _rgb(im)


def _fit(w: int, h: int, size: int) -> tuple[int, int, int]:
    """Thumbnail width and height for an original of w x h, and the height of the original
    to keep (very tall images are cropped from the top to MAX_ASPECT)."""
    keep_h = min(h, w * MAX_ASPECT)
    tw = min(size, w)
    th = max(1, round(keep_h * tw / w))
    return tw, th, keep_h


OWN_START = (heic.FORMAT, "PSD")  # they open at their main picture, which need not be the first (or have no first one)


def _image(src: str, size: int) -> Image.Image:
    with Image.open(src) as im:
        if im.format not in OWN_START:
            im.seek(0)
        if im.format == "JPEG":
            im.draft("RGB", (size, size))  # decode at 1/2..1/8 scale: much faster for big JPEGs
        icc = im.info.get("icc_profile")
        im = ImageOps.exif_transpose(im) or im  # orientation from EXIF
        if not (icc and im.mode in ("RGB", "RGBA", "CMYK", "L")):
            im = _rgb(im)  # modes that cannot be resized as they are (P, 1, I;16, ...)
        w, h = im.size
        tw, th, keep_h = _fit(w, h, size)
        if keep_h < h:
            im = im.crop((0, 0, w, keep_h))
        im.load()
        if (tw, th) != (w, keep_h):
            im = im.resize((tw, th), Image.Resampling.LANCZOS, reducing_gap=3.0)
        return _srgb(im, icc)  # colour-managed on the small picture: same result, far cheaper


def _page(p: dict[str, Any], size: int) -> Image.Image:
    """A book page: PDF pages are rendered straight at about the thumbnail width."""
    with pages.page_image(pages.ref_of(p, p["source_path"]), size) as raw:
        im = ImageOps.exif_transpose(raw) or raw  # archive pages may carry an EXIF rotation, as the viewer shows them
        icc = im.info.get("icc_profile")
        if not (icc and im.mode in ("RGB", "RGBA", "CMYK", "L")):
            im = _rgb(im)
        w, h = im.size
        tw, th, keep_h = _fit(w, h, size)
        if keep_h < h:
            im = im.crop((0, 0, w, keep_h))
        im.load()
        if (tw, th) != (w, keep_h):
            im = im.resize((tw, th), Image.Resampling.LANCZOS, reducing_gap=3.0)
        return _srgb(im, icc)


def _video(src: str, size: int) -> Image.Image:
    """One frame of a video. OpenCV cannot open non-ASCII paths on Windows:
    such a file is copied to a temporary ASCII name under data/cache first."""
    tmp = None
    path = src
    try:
        if not paths.strip_long_prefix(src).isascii():
            d = paths.cache_dir() / "tmp"
            d.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(suffix=Path(src).suffix.lower(), dir=d)
            os.close(fd)
            shutil.copyfile(src, tmp)  # inside the try: a failed copy is removed too
            path = tmp
        cap = cv2.VideoCapture(paths.strip_long_prefix(path))
        try:
            if not cap.isOpened():
                raise ValueError("the video cannot be opened")
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if n > 1:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * VIDEO_AT))
            ok, frame = cap.read()
            if not ok:  # seeking failed (some files): take the first frame
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = cap.read()
            if not ok or frame is None:
                raise ValueError("no frame could be read from the video")
        finally:
            cap.release()
    finally:
        if tmp:
            Path(tmp).unlink(missing_ok=True)  # our own temporary copy in data/cache
    im = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    w, h = im.size
    tw, th, keep_h = _fit(w, h, size)
    return im.crop((0, 0, w, keep_h)).resize((tw, th), Image.Resampling.LANCZOS)


# ------------------------------------------------------------------ thumb

_SNAP: dict[str, Any] = {}  # thumb settings read once per run (load_stages), not per job


def _thumb_settings() -> tuple[int, str]:
    if "size" not in _SNAP:
        s = config.settings()
        _SNAP.update(size=s.thumb_size, fmt=s.thumb_format)
    return int(_SNAP["size"]), str(_SNAP["fmt"])


def thumb_version() -> str:
    """The thumb stage version includes the settings: changing thumbs.size or thumbs.format
    in library.toml redoes every thumbnail (and the colours and pHash read from it). Called
    by jobs.load_stages() at the start of each run, which also takes the settings snapshot
    the job payloads use, so a run never mixes two settings."""
    _SNAP.clear()
    size, fmt = _thumb_settings()
    return f"v2-{size}-{fmt}"


def _after_thumb_version() -> str:
    size, fmt = _thumb_settings()
    return f"v1+v2-{size}-{fmt}"


def _replace(tmp: Path, out: Path) -> None:
    """os.replace, retried while a reader (the web server) holds the old file open."""
    for i in range(20):
        try:
            os.replace(tmp, out)
            return
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.1)


def _thumb_payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    d["thumb_size"], d["thumb_format"] = _thumb_settings()
    d["thumb_path"] = str(thumb_path(int(item["id"]), d["thumb_format"]))
    return d


def thumb_compute(p: dict[str, Any]) -> dict[str, Any]:
    src = p["source_path"]
    if not src:
        raise ValueError("the item has no original file")
    size = int(p["thumb_size"])
    if p["kind"] == "video":
        im = _video(src, size)
    elif p["kind"] in ("book_page", "spread", "page_region"):
        im = _page(p, size)
    else:
        im = _image(src, size)
    out = Path(p["thumb_path"])
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    try:
        if p["thumb_format"] == "jpg":
            if im.mode == "RGBA":
                bg = Image.new("RGBA", im.size, (*JPEG_BACKGROUND, 255))
                im = Image.alpha_composite(bg, im)
            im.convert("RGB").save(tmp, "JPEG", quality=85, optimize=True)
        else:
            im.save(tmp, "WEBP", quality=80, method=4)
        _replace(tmp, out)  # never a half-written thumbnail under the final name
    finally:
        tmp.unlink(missing_ok=True)
    other = out.with_suffix(".webp" if out.suffix == ".jpg" else ".jpg")
    try:
        other.unlink(missing_ok=True)  # the thumbnail in the format used before a settings change
    except OSError:
        pass  # open elsewhere: a harmless leftover, the new thumbnail is in place
    return {"w": im.width, "h": im.height, "bytes": out.stat().st_size}


def thumb_save(conn: sqlite3.Connection, p: dict[str, Any], r: Any) -> None:
    """The file is already in place; its size lets the grid lay out tiles before loading."""
    conn.execute("UPDATE items SET thumb_w = ?, thumb_h = ? WHERE id = ?", (int(r["w"]), int(r["h"]), p["id"]))
    if p.get("kind") in ("book_page", "page_region", "spread"):  # a book's pictures are compared by their thumbnails (2.5)
        conn.execute("DELETE FROM stage_versions WHERE stage = 'evolution' AND item_id IN "
                     "(SELECT b.id FROM items b JOIN items i ON i.source_file_id = b.source_file_id "
                     "WHERE i.id = ? AND b.kind = 'book')", (p["id"],))


# ------------------------------------------------------------------ color

def _after_thumb_payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    return {"id": int(item["id"]), "thumb_path": str(thumb_path(int(item["id"]), _thumb_settings()[1]))}


def _pixels(p: dict[str, Any]) -> np.ndarray:
    """Opaque RGB pixels of the thumbnail, at most SAMPLE_PX x SAMPLE_PX, as N x 3 uint8."""
    with open_thumb(p["id"], p["thumb_path"]) as im:
        im.draft("RGB", (SAMPLE_PX, SAMPLE_PX))
        im = im.convert("RGBA")
        im.thumbnail((SAMPLE_PX, SAMPLE_PX), Image.Resampling.BILINEAR)
        a = np.asarray(im).reshape(-1, 4)
    keep = a[a[:, 3] >= 128, :3]
    return keep if len(keep) else a[:, :3]


def lab_of(rgb: np.ndarray) -> np.ndarray:
    """RGB uint8 (N x 3) to CIE Lab (L 0..100, a/b about -128..127), float32."""
    f = (rgb.reshape(-1, 1, 3).astype(np.float32)) / 255.0
    return cv2.cvtColor(f, cv2.COLOR_RGB2Lab).reshape(-1, 3)


def hex_of(lab: np.ndarray) -> str:
    rgb = cv2.cvtColor(lab.reshape(1, 1, 3).astype(np.float32), cv2.COLOR_Lab2RGB).reshape(3)
    r, g, b = (int(round(min(max(v, 0.0), 1.0) * 255)) for v in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def palette(rgb: np.ndarray, k: int = COLORS) -> list[dict[str, Any]]:
    """k-means in Lab: up to k colours, heaviest first, weights summing to 1. Deterministic
    (fixed seed); near-identical clusters are merged so a flat image gives fewer colours."""
    lab = lab_of(rgb)
    uniq = np.unique(np.round(lab, 1), axis=0)
    k = max(1, min(k, len(uniq)))
    cv2.setRNGSeed(1234)
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5)
    _, labels, centers = cv2.kmeans(lab, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.reshape(-1), minlength=k).astype(np.float64)
    groups: list[tuple[np.ndarray, float]] = []
    for i in np.argsort(-counts):
        if counts[i] == 0:
            continue
        c = centers[i]
        for j, (g, n) in enumerate(groups):  # merge colours closer than 3 Lab units
            if float(np.linalg.norm(g - c)) < 3.0:
                groups[j] = ((g * n + c * counts[i]) / (n + counts[i]), n + counts[i])
                break
        else:
            groups.append((c, float(counts[i])))
    total = sum(n for _, n in groups)
    groups.sort(key=lambda g: -g[1])
    return [{"l": float(c[0]), "a": float(c[1]), "b": float(c[2]), "weight": n / total, "hex": hex_of(c)}
            for c, n in groups]


def color_compute(p: dict[str, Any]) -> list[dict[str, Any]]:
    return palette(_pixels(p))


def color_save(conn: sqlite3.Connection, p: dict[str, Any], r: list[dict[str, Any]]) -> None:
    conn.execute("DELETE FROM colors WHERE item_id = ?", (p["id"],))
    conn.executemany("INSERT INTO colors (item_id, rank, l, a, b, weight, hex) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     [(p["id"], i, c["l"], c["a"], c["b"], min(max(c["weight"], 0.0), 1.0), c["hex"])
                      for i, c in enumerate(r)])


# ------------------------------------------------------------------ phash

def phash_of(im: Image.Image) -> int | None:
    """Classic pHash as a signed 64-bit int (SQLite INTEGER): bit i set when the i-th of
    the 8 x 8 lowest DCT frequencies of the 32 x 32 grey image is above their median.
    None for a (nearly) flat picture: a black frame or a blank screen has no shape, and its
    hash would match every other blank picture."""
    g = np.asarray(im.convert("L").resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float32)
    if float(g.std()) < FLAT_STD:
        return None
    low = cv2.dct(g)[:8, :8].reshape(-1)
    bits = low > np.median(low)
    v = 0
    for bit in bits:
        v = (v << 1) | int(bit)
    return v - (1 << 64) if v >= 1 << 63 else v


def hamming(a: int, b: int) -> int:
    return ((a ^ b) & ((1 << 64) - 1)).bit_count()


def phash_compute(p: dict[str, Any]) -> int | None:
    with open_thumb(p["id"], p["thumb_path"]) as im:
        im.seek(0)
        return phash_of(im.convert("RGB"))


def phash_save(conn: sqlite3.Connection, p: dict[str, Any], r: int | None) -> None:
    conn.execute("UPDATE items SET phash = ? WHERE id = ?", (None if r is None else int(r), p["id"]))


# ------------------------------------------------------------------ registry

THUMB = jobs.register(jobs.Stage(name="thumb", version="", version_of=thumb_version, device="cpu",
                                 where=MEDIA_KINDS, compute=thumb_compute, save=thumb_save,
                                 payload=_thumb_payload, priority=30))
COLOR = jobs.register(jobs.Stage(name="color", version="", version_of=_after_thumb_version, device="cpu",
                                 where=MEDIA_KINDS, compute=color_compute, save=color_save,
                                 payload=_after_thumb_payload, after=("thumb",), priority=20))
PHASH = jobs.register(jobs.Stage(name="phash", version="", version_of=_after_thumb_version, device="cpu",
                                 where=MEDIA_KINDS, compute=phash_compute, save=phash_save,
                                 payload=_after_thumb_payload, after=("thumb",), priority=20))

__all__ = ["COLOR", "PHASH", "THUMB", "hamming", "has_thumb", "open_thumb", "palette", "phash_of", "thumb_bytes", "thumb_path"]
