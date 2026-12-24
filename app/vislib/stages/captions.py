"""Stages ``captions`` (per page) and ``credits`` (per book): captions and credits of book
pages, and the book's sections.

``captions`` reads a page's text lines with their places: the PDF text layer when the page
has one, else RapidOCR reading the caption boxes segmentation kept (flattened pages) or the
whole page (composed pages without text). It keeps the page's caption blocks (with the
credits parsed from them) and heading candidates in the page meta, and OCR text as the
page's searchable text.

``credits`` runs per book once its pages' captions are read, and whenever pictures change:
it gives every credit to the nearest picture (or the one a hint names: top, left,
opposite ...) as an Artist credit + tag, the caption's Medium / Type / Stage tags and its
text; captions that are not credits (titles, short notes) give their text to the nearest
picture too. It also names the book's sections (meta.section of pages and spreads).
Everything it writes is automatic and replaced on each run.
"""

from __future__ import annotations

import dataclasses
import json
import difflib
import math
import re
from collections import Counter
import sqlite3
from typing import Any

import numpy as np
from PIL import ImageOps

from .. import captions, config, db, jobs, layout, pages, segment, taxonomy
from . import books
from . import evolution as evolution_stage
from . import segment as segment_stage
from . import spreads as spread_stage

VERSION = "v3"  # v3: lettering inside the PDF's own pictures is no caption
CREDITS_VERSION = "v8"  # changes when captions are read differently
MODEL = "captions"  # owner of the tags this stage writes (every version)
SAME_NAME = 0.85  # spellings of one artist in a book (OCR): name similarity
OCR_LONG = 2000  # px of the page's long side when caption boxes are read
OCR_PAGE_LONG = 1600  # px when a whole page is read
MIN_SCORE = 0.6  # OCR lines read with less confidence are dropped
PDF_PICTURE_MAX = 0.85  # a PDF picture covering more of the page is a background: captions sit on it
CAPTION_MAX = 200  # characters: longer blocks are body text, not captions
_INITIAL = re.compile(r"(?:[^\W\d_]\.)+[^\W\d_]?\.?")
PICTURES = "('book_page', 'page_region', 'spread')"


# ------------------------------------------------------------------ captions (per page)


def _where() -> str:
    """Pages with pictures; flattened ones once segmentation is current
    (its caption boxes are what OCR reads)."""
    return ("i.kind = 'book_page' AND i.broken_original = 0 AND i.hidden_reason IS NOT 'gone' "
            "AND json_extract(i.meta_json, '$.class') IN ('flattened', 'composed') "
            "AND (json_extract(i.meta_json, '$.class') <> 'flattened' OR EXISTS (SELECT 1 FROM stage_versions sv "
            f"WHERE sv.item_id = i.id AND sv.stage = 'segment' AND sv.version = '{segment_stage.VERSION}'))")


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    d["pictures"] = [[float(r[0]), float(r[1]), float(r[2]), float(r[3])] for r in conn.execute(
        "SELECT bbox_x, bbox_y, bbox_w, bbox_h FROM items WHERE parent_id = ? AND kind = 'page_region' "
        "AND bbox_w IS NOT NULL AND hidden_reason IS NOT ?", (item["id"], books.GONE))]
    return d


def _pdf_lines(path: str, index: int) -> tuple[list[dict[str, Any]], list[list[float]]]:
    """Text lines of a PDF page (text, box as fractions of the page as shown, size) and
    the boxes of its pictures (full-bleed backgrounds left out)."""
    out = []
    pics: list[list[float]] = []
    with pages._pdf(path) as doc:  # noqa: SLF001 - the shared opener (long paths, repair)
        page = doc.load_page(index)
        r = page.rect
        if r.width <= 0 or r.height <= 0:
            return [], []
        for info in page.get_image_info():
            x0, y0, x1, y1 = layout._turn(page, info["bbox"])  # noqa: SLF001
            box = [max(0.0, (x0 - r.x0) / r.width), max(0.0, (y0 - r.y0) / r.height),
                   min(1.0, (x1 - r.x0) / r.width), min(1.0, (y1 - r.y0) / r.height)]
            box = [box[0], box[1], box[2] - box[0], box[3] - box[1]]
            if 0.01 <= box[2] * box[3] <= PDF_PICTURE_MAX:
                pics.append(box)
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                spans = [s for s in line.get("spans", []) if str(s.get("text", "")).strip()]
                if not spans:
                    continue
                text = " ".join(" ".join(str(s["text"]) for s in spans).split())
                x0, y0, x1, y1 = layout._turn(page, line["bbox"])  # noqa: SLF001
                x0, x1 = (x0 - r.x0) / r.width, (x1 - r.x0) / r.width
                y0, y1 = (y0 - r.y0) / r.height, (y1 - r.y0) / r.height
                if x1 <= 0 or y1 <= 0 or x0 >= 1 or y0 >= 1:
                    continue  # outside the page (bleed, slug)
                out.append({"text": text, "box": [max(0.0, x0), max(0.0, y0), min(1.0, x1) - max(0.0, x0),
                                                   min(1.0, y1) - max(0.0, y0)],
                            "size": max(float(s.get("size", 0)) for s in spans) / r.height})
    return out, pics


def _render(p: dict[str, Any], long_side: int) -> np.ndarray:
    w, h = int(p["width"] or 0), int(p["height"] or 0)
    if w <= 0 or h <= 0:
        raise ValueError("the page has no pixel size")
    ref = pages.ref_of(p, p["source_path"])
    if isinstance(ref, pages.PageRef) and ref.fmt == "PDF":
        ref = dataclasses.replace(ref, passthrough=False)  # the page's own frame (boxes are page fractions)
    with pages.page_image(ref, math.ceil(long_side * w / max(w, h))) as raw:
        return np.asarray(pages.to_rgb(ImageOps.exif_transpose(raw) or raw))


def _ocr_boxes(rgb: np.ndarray, boxes: list[list[float]]) -> list[dict[str, Any]]:
    """Read each caption box (page fractions) on its own."""
    eng = segment._engine()  # noqa: SLF001 - one RapidOCR per process
    hh, ww = rgb.shape[:2]
    out = []
    for x, y, w, h in boxes:
        pad = 0.25 * h
        x0, y0 = max(0, int((x - pad) * ww)), max(0, int((y - pad) * hh))
        x1, y1 = min(ww, int(math.ceil((x + w + pad) * ww))), min(hh, int(math.ceil((y + h + pad) * hh)))
        if x1 - x0 < 4 or y1 - y0 < 4:
            continue
        res = eng(rgb[y0:y1, x0:x1], use_det=False, use_cls=False, use_rec=True)
        txts, scores = getattr(res, "txts", None) or (), getattr(res, "scores", None) or ()
        if txts and scores and float(scores[0]) >= MIN_SCORE and str(txts[0]).strip():
            out.append({"text": " ".join(str(txts[0]).split()), "box": [x, y, w, h], "size": h})
    return out


def _ocr_page(rgb: np.ndarray, pictures: list[list[float]]) -> list[dict[str, Any]]:
    """Find and read the lines of a whole page; lines inside its pictures (signs, lettering) are left out."""
    res = segment._engine()(rgb, use_det=True, use_cls=False, use_rec=True)  # noqa: SLF001
    boxes, txts, scores = getattr(res, "boxes", None), getattr(res, "txts", None), getattr(res, "scores", None)
    if boxes is None or not txts:
        return []
    hh, ww = rgb.shape[:2]
    out = []
    for quad, t, s in zip(boxes, txts, scores or [1.0] * len(txts)):
        q = np.asarray(quad, dtype=np.float32).reshape(-1, 2)
        x0, y0 = float(q[:, 0].min()) / ww, float(q[:, 1].min()) / hh
        x1, y1 = float(q[:, 0].max()) / ww, float(q[:, 1].max()) / hh
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if float(s) < MIN_SCORE or not str(t).strip():
            continue
        if any(px <= cx <= px + pw and py <= cy <= py + ph for px, py, pw, ph in pictures):
            continue
        out.append({"text": " ".join(str(t).split()), "box": [x0, y0, x1 - x0, y1 - y0], "size": y1 - y0})
    return out


def _inside(box: list[float], pictures: list[list[float]]) -> bool:
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    return any(px <= cx <= px + pw and py <= cy <= py + ph for px, py, pw, ph in pictures)


def captions_compute(p: dict[str, Any]) -> dict[str, Any]:
    if not p["source_path"]:
        raise ValueError("the book has no original file")
    meta = json.loads(p["meta_json"]) if p["meta_json"] else {}
    lines: list[dict[str, Any]] = []
    pdf_pics: list[list[float]] = []
    source = "none"
    if meta.get("fmt") == "PDF" and "index" in (meta.get("loc") or {}):
        lines, pdf_pics = _pdf_lines(p["source_path"], int(meta["loc"]["index"]))
        source = "pdf" if lines else "none"
    heads = captions.heads(lines)  # running heads may sit on a picture (bleed): taken before the filter
    if not lines:
        boxes = (meta.get("seg") or {}).get("captions") or []
        if meta.get("class") == "flattened" and boxes:
            lines, source = _ocr_boxes(_render(p, OCR_LONG), boxes), "ocr"
        elif meta.get("class") == "composed":
            lines, source = _ocr_page(_render(p, OCR_PAGE_LONG), p.get("pictures") or []), "ocr"
    if source == "pdf":  # lettering and notes inside a picture are no captions (credits printed there are)
        pics = (p.get("pictures") or []) + pdf_pics  # the page's own pictures too (no regions on a collage)
        lines = [ln for ln in lines if not _inside(ln["box"], pics) or captions.parse(ln["text"])]
    found = captions.blocks(lines)
    keep = [{"text": b["text"], "box": [round(v, 4) for v in b["box"]], "credits": b["credits"]} for b in found
            if b["credits"] or (3 <= sum(ch.isalpha() for ch in b["text"]) and len(b["text"]) <= CAPTION_MAX)]
    text = "\n".join(ln["text"] for ln in sorted(lines, key=lambda ln: (ln["box"][1], ln["box"][0])))
    if source != "pdf":
        heads = captions.heads(lines)
    return {"source": source, "blocks": keep, "heads": heads, "text": text if source == "ocr" else ""}


def _put_text(conn: sqlite3.Connection, item_id: int, kind: str, text: str, model: str, now: str) -> None:
    if text.strip():
        conn.execute("INSERT INTO texts (item_id, kind, origin, model, text, search, updated_at) "
                     "VALUES (?, ?, 'auto', ?, ?, ?, ?) ON CONFLICT (item_id, kind, origin) DO UPDATE SET "
                     "text = excluded.text, search = excluded.search, model = excluded.model, "
                     "updated_at = excluded.updated_at WHERE texts.text <> excluded.text OR texts.model IS NOT excluded.model",
                     (item_id, kind, model, text, db.fold(text), now))
    else:
        conn.execute("DELETE FROM texts WHERE item_id = ? AND kind = ? AND origin = 'auto'", (item_id, kind))


def captions_save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    page = conn.execute("SELECT * FROM items WHERE id = ?", (p["id"],)).fetchone()
    if page is None or page["kind"] != "book_page" or page["hidden_reason"] == books.GONE:
        return
    now = db.now()
    meta = json.loads(page["meta_json"]) if page["meta_json"] else {}
    meta["captions"] = {"version": VERSION, "source": r["source"], "blocks": r["blocks"], "heads": r["heads"]}
    conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False), now, page["id"]))
    _put_text(conn, int(page["id"]), "ocr", r["text"], f"rapidocr {VERSION}", now)
    books.forget_stage(conn, int(page["parent_id"]), "credits")


# ------------------------------------------------------------------ credits (per book)


def _credits_where() -> str:
    """Books in scope whose pages' captions are all read (or failed) and whose pages,
    spreads, regions and captions have no job waiting."""
    pending = "'pages', 'spreads', 'segment', 'captions', 'evolution'"
    return books.BOOKS + f"""
        AND EXISTS (SELECT 1 FROM items p WHERE p.parent_id = i.id AND p.kind = 'book_page')
        AND NOT EXISTS (SELECT 1 FROM items p JOIN jobs j ON j.item_id = p.id
                        WHERE p.source_file_id = i.source_file_id AND j.stage IN ({pending})
                          AND j.status IN ('queued', 'running'))
        AND NOT EXISTS (SELECT 1 FROM items p
                        WHERE p.parent_id = i.id AND p.kind = 'book_page' AND p.broken_original = 0
                          AND p.hidden_reason IS NOT 'gone'
                          AND json_extract(p.meta_json, '$.class') IN ('flattened', 'composed')
                          AND NOT EXISTS (SELECT 1 FROM stage_versions sv WHERE sv.item_id = p.id
                                          AND sv.stage = 'captions' AND sv.version = '{VERSION}')
                          AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.item_id = p.id
                                          AND j.stage IN ('captions', 'segment') AND j.status = 'failed'))"""


def _credits_payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    return {"id": int(item["id"])}


def credits_compute(p: dict[str, Any]) -> dict[str, Any]:
    return {}  # all the work reads and writes the database: see credits_save


def _meta(row: sqlite3.Row | None) -> dict[str, Any]:
    return json.loads(row["meta_json"]) if row is not None and row["meta_json"] else {}


def _spread_split(sp_meta: dict[str, Any]) -> float:
    """Where the left page ends in a spread's frame (fraction of its width)."""
    lw, lh = float(sp_meta["left"]["w"]), float(sp_meta["left"]["h"])
    rw, rh = float(sp_meta["right"]["w"]), float(sp_meta["right"]["h"])
    h = min(lh, rh)
    a, b = lw * h / lh, rw * h / rh
    return a / (a + b) if a + b > 0 else 0.5


def _candidates(conn: sqlite3.Connection, page: sqlite3.Row) -> list[tuple[int, list[float]]]:
    """The visible pictures on a page, with their boxes in the page's frame."""
    out: list[tuple[int, list[float]]] = []
    for r in conn.execute("SELECT id, bbox_x, bbox_y, bbox_w, bbox_h FROM items WHERE parent_id = ? "
                          "AND kind = 'page_region' AND hidden = 0 AND bbox_w IS NOT NULL", (page["id"],)):
        out.append((int(r["id"]), [r["bbox_x"], r["bbox_y"], r["bbox_w"], r["bbox_h"]]))
    if not page["hidden"]:
        out.append((int(page["id"]), [0.0, 0.0, 1.0, 1.0]))
    key = _meta(page).get("spread")
    sp = conn.execute("SELECT * FROM items WHERE item_key = ? AND kind = 'spread'", (key,)).fetchone() if key else None
    if sp is not None and sp["hidden_reason"] != books.GONE:
        sm = _meta(sp)
        cut = _spread_split(sm)
        left = int(sm["left"]["n"]) == int(page["page_no"])
        if not sp["hidden"]:
            out.append((int(sp["id"]), [0.0, 0.0, 1.0, 1.0]))
        for r in conn.execute("SELECT id, bbox_x, bbox_y, bbox_w, bbox_h FROM items WHERE parent_id = ? "
                              "AND kind = 'page_region' AND hidden = 0 AND bbox_w IS NOT NULL", (sp["id"],)):
            x0, x1 = float(r["bbox_x"]), float(r["bbox_x"]) + float(r["bbox_w"])
            x0, x1 = (x0 / cut, x1 / cut) if left else ((x0 - cut) / (1 - cut), (x1 - cut) / (1 - cut))
            if x1 <= 0 or x0 >= 1:
                continue  # on the other page
            out.append((int(r["id"]), [max(0.0, x0), float(r["bbox_y"]), min(1.0, x1) - max(0.0, x0), float(r["bbox_h"])]))
    return out


def _gap(a: list[float], b: list[float]) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[0] + a[2], b[0] + b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[1] + a[3], b[1] + b[3]))
    return math.hypot(dx, dy)


def _pick(cands: list[tuple[int, list[float]]], box: list[float], hint: str | None) -> int | None:
    """The picture a caption belongs to: the one its hint names, else the nearest (a
    picture beats the whole page it lies on)."""
    if not cands:
        return None
    pics = [c for c in cands if c[1] != [0.0, 0.0, 1.0, 1.0]] or cands
    h = hint or ""
    centre = [(c, c[1][0] + c[1][2] / 2, c[1][1] + c[1][3] / 2) for c in pics]
    if any(w in h for w in ("top", "above")):
        return min(centre, key=lambda t: t[2])[0][0]
    if any(w in h for w in ("bottom", "below")):
        return max(centre, key=lambda t: t[2])[0][0]
    if "left" in h:
        return min(centre, key=lambda t: t[1])[0][0]
    if "right" in h:
        return max(centre, key=lambda t: t[1])[0][0]
    if any(w in h for w in ("center", "centre", "middle")):
        return min(centre, key=lambda t: math.hypot(t[1] - 0.5, t[2] - 0.5))[0][0]
    return min(pics, key=lambda c: (_gap(c[1], box), -c[1][2] * c[1][3]))[0]


def _facing(n: int, left_even: bool) -> int:
    return n + 1 if (n % 2 == 0) == left_even else n - 1


def _row_of(pics: list[tuple[int, list[float]]], top: bool) -> list[int]:
    """The pictures of the top (or bottom) row: those overlapping the topmost (bottom-most) one in height."""
    if not pics:
        return []
    edge = min(pics, key=lambda c: c[1][1]) if top else max(pics, key=lambda c: c[1][1] + c[1][3])
    y0, y1 = edge[1][1], edge[1][1] + edge[1][3]
    return [c[0] for c in pics if min(y1, c[1][1] + c[1][3]) - max(y0, c[1][1]) > 0.5 * min(y1 - y0, c[1][3])]


def _targets(cands: dict[int, list[tuple[int, list[float]]]], n: int, box: list[float], hint: str | None,
             left_even: bool) -> list[int]:
    """The pictures a caption on page ``n`` belongs to, by its hint:
    "this spread" every picture of the page and the one facing it, "this page" every
    picture of the page, "top row" / "bottom row" every picture of that row, "opposite" /
    "facing" the picture on the facing page, "previous" / "following" the page before or
    after, "top" / "left" ... the picture there; no hint: the nearest picture."""
    h = (hint or "").replace(" except", "")
    here = cands.get(n) or []
    pics = [c for c in here if c[1] != [0.0, 0.0, 1.0, 1.0]] or here
    out: list[int] = []
    parts = [x for x in re.split(r"\s+and\s+|\s*[,&/]\s*", h) if x]
    if len(parts) > 1 and not any(w in h for w in ("spread", "this page", "row")):  # "(center and right)"
        for x in parts:
            out += _targets(cands, n, box, x, left_even)
        return list(dict.fromkeys(out))
    if "spread" in h:
        for m in (n, _facing(n, left_even)):
            own = [c for c in cands.get(m) or [] if c[1] != [0.0, 0.0, 1.0, 1.0]] or (cands.get(m) or [])
            out += [c[0] for c in own]
        return list(dict.fromkeys(out))
    if "this page" in h:
        return [c[0] for c in pics]
    if "row" in h and any(w in h for w in ("top", "upper", "bottom", "lower")):
        out += _row_of(pics, top=any(w in h for w in ("top", "upper")))
        if any(w in h for w in ("bottom", "lower")) and any(w in h for w in ("top", "upper")):
            out += _row_of(pics, top=False)
    elif not h or any(w in h for w in ("top", "above", "bottom", "below", "left", "right", "center", "centre",
                                         "middle", "upper", "lower", "inset", "background", "foreground")):
        t = _pick(here, box, hint)
        if t is not None:
            out.append(t)
    other = None
    if any(w in h for w in ("opposite", "facing")):
        other = _facing(n, left_even)
    elif "previous" in h:
        other = n - 1
    elif "following" in h:
        other = n + 1
    if other is not None:
        t = _pick(cands.get(other) or [], [0.5, 0.5, 0, 0], None)
        if t is not None:
            out.append(t)
    return list(dict.fromkeys(out))


def _canon(names: Counter[str]) -> dict[str, str]:
    """One spelling per artist of a book: an OCR misspelling ("Rory Lindl", "Bory Lindal")
    becomes the most frequent close spelling ("Rory Lindal")."""
    out: dict[str, str] = {}
    kept: list[tuple[str, str]] = []  # (key, name), most frequent first
    def odd_caps(name: str) -> int:  # "SuZan Kell": OCR capitals inside a word lose a tie
        return sum(ch.isupper() for w in name.split() for ch in w[1:] if not _INITIAL.fullmatch(w))

    for name, _ in sorted(names.items(), key=lambda kv: (-kv[1], odd_caps(kv[0]), -len(kv[0]), kv[0])):
        k = re.sub(r"[^\w]", "", name.lower())
        for k2, n2 in kept:
            if abs(len(k) - len(k2)) <= 3 and difflib.SequenceMatcher(None, k, k2).ratio() >= SAME_NAME:
                out[name] = n2
                break
        else:
            kept.append((k, name))
            out[name] = name
    return out


def _same(a: str, b: str) -> bool:
    ka, kb = re.sub(r"[^\w]", "", a.lower()), re.sub(r"[^\w]", "", b.lower())
    return abs(len(ka) - len(kb)) <= 3 and difflib.SequenceMatcher(None, ka, kb).ratio() >= SAME_NAME


def _split_joined(names: Counter[str]) -> dict[str, list[str]]:
    """Two names OCR joined when it lost the comma ("Cathrin Milford Barnab Speers"): split
    where one half is a name the book credits elsewhere ("Barnaby Speers")."""
    known = [x for x in names if 2 <= len(x.split()) <= 3]
    out: dict[str, list[str]] = {}
    for name in names:
        w = name.split()
        for k in range(2, len(w) - 1):
            a, b = " ".join(w[:k]), " ".join(w[k:])
            if any(_same(a, x) or _same(b, x) for x in known if x != name):
                out[name] = [a, b]
                break
    return out


def _reading_order(cands: dict[int, list[tuple[int, list[float]]]], n: int, left_even: bool,
                   count: int) -> list[int] | None:
    """The pictures numbered 1..count by figure numbers: in reading order on the page, or
    on the spread (left page first); None when neither holds that many pictures."""
    def own(m: int) -> list[tuple[int, list[float]]]:
        return [c for c in cands.get(m) or [] if c[1] != [0.0, 0.0, 1.0, 1.0]]

    def order(pics: list[tuple[int, list[float]]]) -> list[int]:
        rows: list[list[tuple[int, list[float]]]] = []
        for c in sorted(pics, key=lambda c: c[1][1]):
            if rows and c[1][1] < sum(x[1][1] + x[1][3] / 2 for x in rows[-1]) / len(rows[-1]):
                rows[-1].append(c)
            else:
                rows.append([c])
        return [c[0] for row in rows for c in sorted(row, key=lambda c: c[1][0])]

    here = own(n)
    if len(here) == count:
        return order(here)
    m = _facing(n, left_even)
    left, right = (n, m) if m > n else (m, n)
    both = order(own(left)) + order(own(right))
    return both if len(both) == count else None


def _clear(conn: sqlite3.Connection, book: sqlite3.Row) -> None:
    """Drop what this stage wrote for the book's pictures (whatever version wrote it)."""
    ids = f"SELECT id FROM items WHERE source_file_id = {int(book['source_file_id'])} AND kind IN {PICTURES}"
    conn.execute(f"DELETE FROM credits WHERE origin = 'auto' AND item_id IN ({ids})")  # noqa: S608
    books.drop_auto_tags(conn, f"(model = ? OR model LIKE 'captions-%') AND item_id IN ({ids})", (MODEL,))
    conn.execute(f"DELETE FROM texts WHERE origin = 'auto' AND kind = 'source_caption' AND item_id IN ({ids})")  # noqa: S608


def _restore_stages(conn: sqlite3.Connection, book: sqlite3.Row, now: str) -> None:
    """Stage tags of design-evolution groups that this stage's clear took away
    (a tag row has one owner; both stages may want the same tag)."""
    for r in conn.execute("SELECT m.item_id, m.stage FROM evolution_members m JOIN evolution_groups g ON g.id = m.group_id "
                          "JOIN items i ON i.id = m.item_id WHERE g.origin = 'auto' AND i.source_file_id = ? "
                          "AND m.stage IS NOT NULL", (book["source_file_id"],)).fetchall():
        books.set_auto_tag(conn, int(r["item_id"]), ("Stage", str(r["stage"])), True, evolution_stage.MODEL, now)


def credits_save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    book = conn.execute("SELECT * FROM items WHERE id = ? AND kind = 'book'", (p["id"],)).fetchone()
    if book is None:
        return
    with books.auto_tags_settled(conn, "SELECT id FROM items WHERE source_file_id = ?", (book["source_file_id"],)):
        _credits_save(conn, book, r)


def _credits_save(conn: sqlite3.Connection, book: sqlite3.Row, r: dict[str, Any]) -> None:
    now = db.now()
    _clear(conn, book)
    _restore_stages(conn, book, now)
    rows = conn.execute("SELECT * FROM items WHERE parent_id = ? AND kind = 'book_page' AND hidden_reason IS NOT ? "
                        "ORDER BY page_no", (book["id"], books.GONE)).fetchall()
    by_n = {int(row["page_no"]): row for row in rows if row["page_no"] is not None}
    lefts = [int(_meta(s)["left"]["n"]) for s in conn.execute(
        "SELECT meta_json FROM items WHERE parent_id = ? AND kind = 'spread' AND hidden_reason IS NOT ?", (book["id"], books.GONE))]
    left_even = sum(1 for n in lefts if n % 2 == 0) * 2 >= len(lefts)  # the book's spreads start on even pages (some publishers do that)
    cands = {n: _candidates(conn, row) for n, row in by_n.items()}
    heads = [(n, [h if (_meta(row).get("captions") or {}).get("source") == "pdf" else {**h, "ratio": 0.0}
                  for h in (_meta(row).get("captions") or {}).get("heads") or []])
             for n, row in by_n.items()]  # sizes of OCR boxes say little: no large headings from them
    read_by = [(_meta(row).get("captions") or {}).get("source") for row in by_n.values()]
    big = read_by.count("pdf") * 2 > len(read_by)  # heading sizes are only trusted from a text layer
    named = captions.sections(heads, book["title"] or "", big)
    placed: list[tuple[int, bool, list[int], str, list[dict[str, Any]]]] = []
    elsewhere: Counter[int] = Counter()
    seen: Counter[str] = Counter()
    for n, row in by_n.items():
        for block in (_meta(row).get("captions") or {}).get("blocks") or []:
            found = captions.parse(block["text"])  # parsed again: a better parser needs no new OCR
            if not found and captions.is_head(block["text"], named.get(n), book["title"] or ""):
                continue  # the running head or foot (chapter, book title) is no caption
            hint = found[0].get("hint") if found else captions.hint_of(block["text"])[0]
            if hint == "elsewhere":
                elsewhere[n] += 1  # "Back Cover: ...": a picture not in the book's pages
                continue
            targets = _targets(cands, n, block["box"], hint, left_even) or [int(row["id"])]
            for c in found:  # each credit by its own hint: "(left) Soora Kwan, (center and right) Rhona Lin"
                c["at"] = (_targets(cands, n, block["box"], c.get("hint"), left_even) or [int(row["id"])]
                           if c.get("hint") != hint else targets)
                targets = list(dict.fromkeys(targets + c["at"]))
            for c in found:  # figure numbers: each name to its own pictures ("Marc Holte 1, 5")
                figs = c.get("figures") or {}
                if figs:
                    h = c.get("hint") or ""
                    at = (_facing(n, left_even) if any(w in h for w in ("opposite", "facing")) else
                          n - 1 if "previous" in h else n + 1 if "following" in h else n)
                    order = _reading_order(cands, at, left_even, max(max(v) for v in figs.values()))
                    c["to"] = ({x: [order[k - 1] for k in v if 1 <= k <= len(order)] for x, v in figs.items()}
                               if order else {})
                    if not order and not c.get("hint"):
                        c["at"] = _targets(cands, n, block["box"], "this page", left_even) or c["at"]
                        targets = list(dict.fromkeys(targets + c["at"]))
            placed.append((n, "except" in (hint or ""), targets, block["text"], found))
            for c in found:
                seen.update(c["names"])
    placed = [x for x in placed if elsewhere[x[0]] < 2]  # a credits page names pictures printed elsewhere
    split = _split_joined(seen)
    for name, parts in split.items():
        seen.update({x: seen[name] for x in parts})
        del seen[name]
    canon = _canon(seen)
    texts: dict[int, list[str]] = {}
    given: set[tuple[int, str]] = set()
    own: set[int] = set()  # pictures with a credit of their own: "except where noted" skips them
    for _, late, targets, text, found in sorted(placed, key=lambda x: x[1]):
        if late:
            targets = [t for t in targets if t not in own]
        for target in targets:
            texts.setdefault(target, []).append(text)
        for c in found:
            for raw in c["names"]:
                goes = [t for t in (c.get("to") or {}).get(raw, c["at"]) if not late or t not in own]
                for target in goes:
                    for name in dict.fromkeys(canon.get(x, x) for x in split.get(raw, [raw])):
                        conn.execute("INSERT INTO credits (item_id, role, name, origin) VALUES (?, 'artist', ?, 'auto') "
                                     "ON CONFLICT DO NOTHING", (target, name))
                        books.set_auto_tag(conn, target, ("Artist", name), True, MODEL, now)
                        given.add((target, name))
                    for facet, value in c["tags"]:
                        books.set_auto_tag(conn, target, (facet, value), True, MODEL, now)
                    if not late:
                        own.add(target)
                    texts.setdefault(target, [])
                    if text not in texts[target]:
                        texts[target].append(text)
    for target, parts in texts.items():
        _put_text(conn, target, "source_caption", "\n".join(dict.fromkeys(parts)), MODEL, now)
    for n, row in by_n.items():
        m = _meta(row)
        if m.get("section") != named.get(n):
            if named.get(n):
                m["section"] = named[n]
            else:
                m.pop("section", None)
            conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(m, ensure_ascii=False), now, row["id"]))
    for sp in conn.execute("SELECT * FROM items WHERE parent_id = ? AND kind = 'spread'", (book["id"],)).fetchall():
        m = _meta(sp)
        want = named.get(int(m["left"]["n"])) if "left" in m else None
        if m.get("section") != want:
            if want:
                m["section"] = want
            else:
                m.pop("section", None)
            conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(m, ensure_ascii=False), now, sp["id"]))
    bm = _meta(book)
    bm["credits"] = {"version": CREDITS_VERSION, "credits": len(given), "artists": len({name for _, name in given}),
                     "sections": len(set(named.values()))}
    conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(bm, ensure_ascii=False), now, book["id"]))


def section_of(conn: sqlite3.Connection, item: sqlite3.Row) -> str | None:
    """The book section a page, spread or picture of a book lies in (None for other items)."""
    if item["kind"] in ("book_page", "spread"):
        s = _meta(item).get("section")
        return str(s) if s else None
    if item["kind"] == "page_region" and item["parent_id"] is not None:
        parent = conn.execute("SELECT kind, meta_json FROM items WHERE id = ?", (item["parent_id"],)).fetchone()
        if parent is not None and parent["kind"] in ("book_page", "spread"):
            s = _meta(parent).get("section")
            return str(s) if s else None
    return None


CAPTIONS = jobs.register(jobs.Stage(name="captions", version=VERSION, device="cpu", where="0", where_of=_where,
                                    compute=captions_compute, save=captions_save, payload=_payload,
                                    priority=33))
CREDITS = jobs.register(jobs.Stage(name="credits", version=CREDITS_VERSION, device="cpu", where="0",
                                   where_of=_credits_where, compute=credits_compute, save=credits_save,
                                   payload=_credits_payload, needs_original=False, priority=12))
_ = taxonomy  # facets are named in taxonomy.yaml (Artist, Medium)
