"""Quality tiers and effective DPI.

Every visual gets ``items.quality`` (low / medium / high by the long side of its source pixels)
and the matching auto tag ``Quality: Low / Medium / High`` (filter panel, Look group).
The tiers follow the stored pixel size, so a sweep after each processing run keeps them
right whatever stage wrote the size. PDF pages, their pictures and spreads also get their
effective DPI (``meta.dpi``: source pixels per inch of the printed page), shown in the detail
view, and a page rendered larger than its scan keeps the scan's long side (``meta.native``).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .. import db, jobs, pages
from . import books

LOW_BELOW = 800  # px on the long side: below is Low
HIGH_FROM = 1600  # px on the long side: from here High; between them Medium
MODEL = "quality"
FACET = "Quality"
TIERS = {"low": "Low", "medium": "Medium", "high": "High"}
KINDS = "('image', 'book_page', 'page_region', 'spread', 'video', 'video_frame')"
# the long side in source pixels: a PDF page rendered larger than its scan counts at the scan's size
LONG_SQL = "coalesce(json_extract(meta_json, '$.native'), max(width, height))"
TIER_SQL = (f"(CASE WHEN width IS NULL OR height IS NULL OR width <= 0 OR height <= 0 THEN NULL "
            f"WHEN {LONG_SQL} < {LOW_BELOW} THEN 'low' WHEN {LONG_SQL} < {HIGH_FROM} THEN 'medium' "
            f"ELSE 'high' END)")


def tier(width: int | None, height: int | None) -> str | None:
    if not width or not height or width <= 0 or height <= 0:
        return None
    long_side = max(width, height)
    return "low" if long_side < LOW_BELOW else "medium" if long_side < HIGH_FROM else "high"


def sweep(conn: sqlite3.Connection) -> int:
    """Bring every item's tier and Quality tag in line with its size; returns items changed."""
    now = db.now()
    with db.transaction(conn):
        changed = conn.execute(f"UPDATE items SET quality = {TIER_SQL} WHERE kind IN {KINDS} "  # noqa: S608
                               f"AND quality IS NOT {TIER_SQL}").rowcount
        ids = {k: books._tag_id(conn, FACET, v) for k, v in TIERS.items()}  # noqa: SLF001
        case = "CASE i.quality " + " ".join(f"WHEN '{k}' THEN {int(v)}" for k, v in ids.items()) + " END"
        conn.execute(f"DELETE FROM item_tags WHERE origin = 'auto' AND model = ? AND NOT EXISTS ("  # noqa: S608
                     f"SELECT 1 FROM items i WHERE i.id = item_tags.item_id AND item_tags.tag_id = {case})", (MODEL,))
        conn.execute(f"INSERT INTO item_tags (item_id, tag_id, origin, model, created_at) "  # noqa: S608
                     f"SELECT i.id, {case}, 'auto', ?, ? FROM items i WHERE i.kind IN {KINDS} AND i.quality IN ('low', 'medium', 'high') "
                     f"AND NOT EXISTS (SELECT 1 FROM item_tags t WHERE t.item_id = i.id AND t.origin = 'auto' "
                     f"AND t.model = ?) ON CONFLICT (item_id, tag_id, origin) DO NOTHING", (MODEL, now, MODEL))
    return changed


jobs.register_sweep(sweep)


# ------------------------------------------------------------------ effective DPI of PDF pages


def dpi_compute(p: dict[str, Any]) -> dict[str, Any]:
    """Per PDF page index: its size in inches as shown, and the pixels per inch of its
    sharpest large picture (images covering 5 % of the page, the rule pages use to size the
    render, without its floor and cap), None for a page of text and vector art."""
    if not p["source_path"]:
        raise ValueError("the book has no original file")
    out: dict[str, dict[str, float | None]] = {}
    with pages._pdf(p["source_path"]) as doc:  # noqa: SLF001 - the shared opener (long paths, repair)
        for i in range(doc.page_count):
            page = doc.load_page(i)
            r = page.rect
            if r.width <= 0 or r.height <= 0:
                continue
            try:
                info = page.get_image_info()
            except Exception:  # noqa: BLE001 - unreadable placement: no DPI for this page
                info = []
            area = r.width * r.height
            scales = [im["width"] / max(im["bbox"][2] - im["bbox"][0], 1e-6) for im in info
                      if (im["bbox"][2] - im["bbox"][0]) * (im["bbox"][3] - im["bbox"][1]) >= 0.05 * area]
            out[str(i)] = {"w": round(r.width / 72.0, 3), "h": round(r.height / 72.0, 3),
                           "ppi": round(max(scales) * 72.0, 1) if scales else None}
    return {"pages": out}


def _put(conn: sqlite3.Connection, row: sqlite3.Row, values: dict[str, int | None], now: str) -> None:
    m = json.loads(row["meta_json"]) if row["meta_json"] else {}
    before = dict(m)
    for k, v in values.items():
        if v:
            m[k] = v
        else:
            m.pop(k, None)
    if m != before:
        conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(m, ensure_ascii=False), now, row["id"]))


def _region_dpi(region: sqlite3.Row, w_in: float, h_in: float) -> int | None:
    """A picture's own pixels per inch: its pixels over the printed size of its box."""
    if not (region["width"] and region["height"] and region["bbox_w"] and region["bbox_h"]):
        return None
    printed = max(float(region["bbox_w"]) * w_in, float(region["bbox_h"]) * h_in)
    return round(max(int(region["width"]), int(region["height"])) / printed) if printed > 0 else None


def dpi_save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    now = db.now()
    found = r["pages"]
    by_n: dict[int, tuple[float, float, float | None, int]] = {}  # page_no -> w_in, h_in, ppi, native long
    for row in conn.execute("SELECT id, page_no, width, height, meta_json FROM items WHERE parent_id = ? "
                            "AND kind = 'book_page'", (p["id"],)).fetchall():
        m = json.loads(row["meta_json"]) if row["meta_json"] else {}
        f = found.get(str((m.get("loc") or {}).get("index"))) if m.get("fmt") == "PDF" else None
        if not f:
            _put(conn, row, {"dpi": None, "native": None}, now)
            continue
        w_in, h_in, ppi = float(f["w"]), float(f["h"]), f.get("ppi")
        shown = max(int(row["width"] or 0), int(row["height"] or 0))
        native = min(shown, round(max(w_in, h_in) * ppi)) if ppi else None  # never above what is served
        _put(conn, row, {"dpi": round(ppi) if ppi else None, "native": native if native and native < 0.98 * shown else None},
             now)
        if row["page_no"] is not None:
            by_n[int(row["page_no"])] = (w_in, h_in, ppi, native or shown)
        drawn = shown / max(w_in, h_in) if shown else 0.0  # pixels per inch of the served page
        for reg in conn.execute("SELECT id, width, height, bbox_w, bbox_h, meta_json FROM items WHERE parent_id = ? "
                                "AND kind = 'page_region'", (row["id"],)).fetchall():
            own = _region_dpi(reg, w_in, h_in)
            if own and drawn and ppi and abs(own / drawn - 1) <= 0.05 and ppi < 0.98 * drawn:
                # a piece cut from a page drawn larger than its scan: the scan's density and size
                long_px = max(int(reg["width"]), int(reg["height"]))
                _put(conn, reg, {"dpi": round(ppi), "native": round(long_px * ppi / drawn)}, now)
            else:  # its own embedded image (or a cut at the page's true density)
                _put(conn, reg, {"dpi": own, "native": None}, now)
    for sp in conn.execute("SELECT id, width, height, meta_json FROM items WHERE parent_id = ? AND kind = 'spread'",
                           (p["id"],)).fetchall():
        m = json.loads(sp["meta_json"]) if sp["meta_json"] else {}
        halves = [by_n.get(int((m.get(side) or {}).get("n", -1))) for side in ("left", "right")]
        dpi = native = None
        if all(h and h[2] for h in halves):
            dpi = round(min(h[2] for h in halves if h and h[2]))  # the coarser half sets the spread's sharpness
            h_in = max(h[1] for h in halves if h)
            shown_h = int(sp["height"] or 0)
            native = round(dpi * h_in * max(int(sp["width"] or 0), shown_h) / shown_h) if shown_h else None
            if native and native >= 0.98 * max(int(sp["width"] or 0), shown_h):  # rounding, not a smaller scan
                native = None
        _put(conn, sp, {"dpi": dpi, "native": native}, now)
        for reg in conn.execute("SELECT id, meta_json FROM items WHERE parent_id = ? AND kind = 'page_region'",
                                (sp["id"],)).fetchall():
            _put(conn, reg, {"dpi": dpi}, now)  # cut from the stitched spread: its density


def dpi_of(conn: sqlite3.Connection, item: sqlite3.Row) -> int | None:
    """The effective DPI of a PDF page, spread or picture on them (None otherwise)."""
    if item["kind"] not in ("book_page", "page_region", "spread") or not item["meta_json"]:
        return None
    v = json.loads(item["meta_json"]).get("dpi")
    return int(v) if isinstance(v, (int, float)) else None


def _dpi_where() -> str:
    """PDF books whose pages, spreads and regions have no job waiting (their sizes are final)."""
    return books.BOOKS + """ AND json_extract(i.meta_json, '$.format') = 'PDF'
        AND NOT EXISTS (SELECT 1 FROM items p JOIN jobs j ON j.item_id = p.id
                        WHERE p.source_file_id = i.source_file_id AND j.stage IN ('pages', 'spreads', 'segment')
                          AND j.status IN ('queued', 'running'))"""


DPI = jobs.register(jobs.Stage(name="dpi", version="v4", device="cpu", where="0", where_of=_dpi_where,
                               compute=dpi_compute, save=dpi_save, after=("pages",), priority=11))
