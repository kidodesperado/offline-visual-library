"""The ``segment`` stage: pictures in flattened book pages.

A flattened page (one picture of the whole page, vislib.layout) is analysed from its pixels
(vislib.segment): every picture found becomes a ``page_region`` item (key ``<page>#sNN``),
a clip of the page like the embedded pictures, never a copy. Caption boxes (text on the
plain page) are kept in the page's meta for the ``captions`` stage, which reads their words.
A page split into pictures hides itself (``split``) unless art is left outside them; a
sheet of many small sketches stays whole and gets ``Type: Sketch sheet``.

Re-runs keep each region's key when its box overlaps the old one (IoU), so tags, notes and
collections stay with the picture; a picture not found again is hidden as gone.
"""

from __future__ import annotations

import dataclasses
import json
import math
import sqlite3
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from .. import config, db, jobs, pages, segment, taxonomy
from . import books

VERSION = "v11"  # v6-v10: two-page scans cut at a fold found, scan edges, text pages, pictures cut from their text; v11: art the OCR took for words, frames, small type, lost pieces


def _where() -> str:
    """The flattened pages of every book."""
    return ("i.kind = 'book_page' AND i.broken_original = 0 AND i.hidden_reason IS NOT 'gone' "
            "AND json_extract(i.meta_json, '$.class') = 'flattened'")


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    b = config.settings().books
    d["min_area"] = float(b.get("min_region_area_frac", 0.04))
    d["min_side"] = int(b.get("min_region_short_side_px", 200))
    return d


def _picture(p: dict[str, Any]) -> np.ndarray:
    """The page as RGB at about segment.ANALYSE_LONG px on its long side, upright."""
    w, h = int(p["width"] or 0), int(p["height"] or 0)
    if w <= 0 or h <= 0:
        raise ValueError("the page has no pixel size")
    want = math.ceil(segment.ANALYSE_LONG * w / max(w, h))
    ref = pages.ref_of(p, p["source_path"])
    if ref.fmt == "PDF":  # rendered in the page's own frame, the frame region clips are cut in
        ref = dataclasses.replace(ref, passthrough=False)  # (an embedded JPEG may bleed past the page)
    with pages.page_image(ref, want) as raw:
        im = ImageOps.exif_transpose(raw) or raw
        im = pages.to_rgb(im)
        im.thumbnail((segment.ANALYSE_LONG, segment.ANALYSE_LONG), Image.Resampling.BILINEAR)
        return np.asarray(im).copy()


def segment_compute(p: dict[str, Any]) -> dict[str, Any]:
    if not p["source_path"]:
        raise ValueError("the book has no original file")
    rgb = _picture(p)
    return segment.analyse(rgb, (int(p["width"]), int(p["height"])), p["min_area"], p["min_side"])


def segment_save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    page = conn.execute("SELECT * FROM items WHERE id = ?", (p["id"],)).fetchone()
    if page is None or page["kind"] != "book_page" or page["hidden_reason"] == books.GONE:
        return
    meta = json.loads(page["meta_json"]) if page["meta_json"] else {}
    if meta.get("class") != "flattened":
        return  # the pages stage re-read the book meanwhile; its plan decides again
    book = conn.execute("SELECT * FROM items WHERE id = ?", (page["parent_id"],)).fetchone()
    if book is None:
        return
    now = db.now()
    regions = list(r.get("regions") or [])
    meta["seg"] = {"verdict": r["verdict"], "regions": len(regions), "keep_page": bool(r.get("keep_page")),
                   "sketch_sheet": bool(r.get("sketch_sheet")), "captions": [list(c) for c in r.get("captions") or []],
                   "text_page": bool(r.get("text_page")), **({"fold": r["fold"]} if r.get("fold") else {}),
                   "version": VERSION}
    conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False), now, page["id"]))
    base = {int(t[0]) for t in conn.execute(
        "SELECT tag_id FROM item_tags WHERE item_id = ? AND origin = 'source'", (book["id"],))}
    tags = base | {books._tag_id(conn, books.PICTURE_TYPE[0], taxonomy.value(*books.PICTURE_TYPE))}
    books.put_regions(conn, page["id"], page["item_key"], "s", book, int(page["page_no"] or 0), regions, meta, tags, now)
    books._auto_hide(conn, page["id"], books.page_hide(meta, False), now)
    books.set_auto_tag(conn, page["id"], books.SKETCH_TYPE, bool(r.get("sketch_sheet")), f"segment {VERSION}", now)
    books.apply_review(conn, int(page["id"]), now)  # the user's decision on this page wins
    if meta.get("spread"):  # its pictures are pieces of its two-page spread's
        sp = conn.execute("SELECT id FROM items WHERE item_key = ?", (meta["spread"],)).fetchone()
        if sp is not None:
            books.refresh_spread(conn, int(sp["id"]), now)
    books.forget_stage(conn, book["id"], "evolution")  # the book's pictures changed
    books.forget_captions(conn, page["id"])  # its caption boxes changed
    books.forget_stage(conn, book["id"], "credits")
    books.forget_stage(conn, book["id"], "dpi")  # new pictures get their DPI


SEGMENT = jobs.register(jobs.Stage(name="segment", version=VERSION, device="cpu", where="0", where_of=_where,
                                   compute=segment_compute, save=segment_save, payload=_payload, priority=35))

__all__ = ["SEGMENT"]
