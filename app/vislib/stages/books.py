"""The ``pages`` stage: every book gets one ``book_page``
item per page, and every picture embedded in a composed page a ``page_region`` item.

compute (worker process) opens the book and lists its pages: where each one is in the
book, its pixel size, whether its embedded JPEG can be served as it is, its text layer,
its class (composed / flattened / text / graphic / empty, vislib.layout) and its regions.
save (main thread) upserts the items: same work, same original file as the book, the
book's source tags plus ``Type: Book page`` / ``Type: Book picture``, the book title and the
page text as texts. Items keep their row (and every manual tag, note or collection) across
re-runs; one whose picture changed has its processing results reset; one no longer found
is hidden (``hidden_reason = 'gone'``), never deleted. Pages hide themselves automatically
(only while no one has decided otherwise): text pages (``text_page``, shown by the "Text
pages" filter), empty pages (``empty_page``) and pages split into pictures (``split``: the
pictures stand for them). A book without pages (AZW3, no images) gets a note in its meta.

The thumb, color and phash stages then pick pages and regions up like any picture.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from .. import db, jobs, pages, spreads, taxonomy

BOOKS = "i.kind = 'book' AND i.broken_original = 0"
PAGE_TYPE = ("Type", "Book page")
PICTURE_TYPE = ("Type", "Book picture")
SKETCH_TYPE = ("Type", "Sketch sheet")
GONE = "gone"
SPREAD_TYPE = ("Type", "Book spread")
SPREAD = "spread"  # a page shown in its two-page spread, a picture piece shown merged across the seam
AUTO_HIDDEN = ("text_page", "empty_page", "split", SPREAD)  # reasons these stages set and may lift again
HIDE_CLASS = {"text": "text_page", "empty": "empty_page"}
MATCH_IOU = 0.5   # a re-found region keeps the key of the old one it overlaps this much
# the user's review decisions: reasons only apply_review sets and lifts
REVIEW_HIDDEN = ("skipped", "page_only", "dropped", "replaced")
REVIEW = "page"  # review_overrides scope of a page's or spread's decision; target "<book sha>:<n>" or "<sha>:<l>-<r>"
REVIEW_BOOK = "book"  # scope of a book's decision; target the book's sha256


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    meta = json.loads(item["meta_json"]) if item["meta_json"] else {}
    d["fmt"] = str(meta.get("format") or Path(str(d["source_path"] or "")).suffix.lstrip(".")).upper()
    return d


def pages_compute(p: dict[str, Any]) -> dict[str, Any]:
    src = p["source_path"]
    if not src:
        raise ValueError("the book has no original file")
    fmt = pages.book_format(Path(src), p["fmt"])
    found, note = pages.list_pages(src, fmt)
    return {"fmt": fmt, "pages": found, "note": note}


def _tag_id(conn: sqlite3.Connection, facet: str, value: str) -> int:
    key = db.fold(value)
    row = conn.execute("SELECT id FROM tags WHERE facet = ? AND value_key = ?", (facet, key)).fetchone()
    if row:
        return int(row[0])
    return int(conn.execute("INSERT INTO tags (facet, value, value_key) VALUES (?, ?, ?)",
                            (facet, value, key)).lastrowid)


def page_key(book_key: str, n: int) -> str:
    return f"{book_key}#p{n:04d}"


def region_key(page_key_: str, k: int, mark: str = "r") -> str:
    return f"{page_key_}#{mark}{k:02d}"


def _iou(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> float:
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def match_keys(old: dict[str, sqlite3.Row], boxes: list[list[float]], key_of: Callable[[int], str],
               same: set[str] | None = None) -> list[str]:
    """A key for each new region box. The old region it overlaps most (IoU >= MATCH_IOU) lends
    its key, so the item keeps its row and everything the user gave it when thresholds move
    the boxes a little; a new box takes a number no region of this page ever had (an old
    region that is not found again keeps its key and its user data, hidden as gone). Only
    old regions in ``same`` (cut from the same picture) may lend their key."""
    olds = [(k, (r["bbox_x"], r["bbox_y"], r["bbox_w"], r["bbox_h"])) for k, r in old.items()
            if r["bbox_w"] is not None and r["bbox_h"] is not None and (same is None or k in same)]
    pairs = sorted(((_iou(b, ob), i, k) for i, b in enumerate(boxes) for k, ob in olds), key=lambda t: -t[0])
    out: list[str | None] = [None] * len(boxes)
    used: set[str] = set()
    for v, i, k in pairs:
        if v < MATCH_IOU:
            break
        if out[i] is None and k not in used:
            out[i] = k
            used.add(k)
    n = 1
    for i in range(len(boxes)):
        if out[i] is None:
            while key_of(n) in old or key_of(n) in used:
                n += 1
            out[i] = key_of(n)
            used.add(out[i])
    return [str(k) for k in out]


def _upsert(conn: sqlite3.Connection, key: str, kind: str, parent: int, book: sqlite3.Row, page_no: int,
            w: int, h: int, meta: dict[str, Any], box: list[float] | None, now: str) -> int:
    bx = box or [None, None, None, None]
    conn.execute(
        "INSERT INTO items (item_key, kind, parent_id, source_file_id, work_id, source_kind, title, page_no, "
        "bbox_x, bbox_y, bbox_w, bbox_h, width, height, meta_json, created_at, updated_at, source_missing) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (item_key) DO UPDATE SET parent_id = excluded.parent_id, "
        "source_file_id = excluded.source_file_id, work_id = excluded.work_id, title = excluded.title, "
        "page_no = excluded.page_no, bbox_x = excluded.bbox_x, bbox_y = excluded.bbox_y, bbox_w = excluded.bbox_w, "
        "bbox_h = excluded.bbox_h, width = excluded.width, height = excluded.height, "
        "meta_json = excluded.meta_json, source_missing = excluded.source_missing, broken_original = 0, "
        "hidden = CASE WHEN items.hidden_reason = 'gone' THEN 0 ELSE items.hidden END, "
        "hidden_reason = CASE WHEN items.hidden_reason = 'gone' THEN NULL ELSE items.hidden_reason END, "
        "updated_at = excluded.updated_at",
        (key, kind, parent, book["source_file_id"], book["work_id"], book["source_kind"], book["title"], page_no,
         *bx, w, h, json.dumps(meta, ensure_ascii=False), book["created_at"], now, book["source_missing"]))
    return int(conn.execute("SELECT id FROM items WHERE item_key = ?", (key,)).fetchone()[0])


def _changed(was: sqlite3.Row | None, meta: dict[str, Any], w: int, h: int) -> bool:
    """Does the item now show another picture (so its thumbnail, colours ... are stale)?"""
    if was is None:
        return False
    before = json.loads(was["meta_json"]) if was["meta_json"] else {}
    keys = ("book_sha", "loc", "render", "pass", "clip", "left", "right")
    return tuple(before.get(k) for k in keys) + (was["width"], was["height"]) != \
        tuple(meta.get(k) for k in keys) + (w, h)


def _sync(conn: sqlite3.Connection, item_id: int, tags: set[int], title: str | None, text: str, now: str) -> None:
    """Source tags and texts of a page or region (manual and automatic ones are not touched)."""
    have = {int(t[0]) for t in conn.execute(
        "SELECT tag_id FROM item_tags WHERE item_id = ? AND origin = 'source'", (item_id,))}
    for t in have - tags:
        conn.execute("DELETE FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin = 'source'", (item_id, t))
    for t in tags - have:
        conn.execute("INSERT INTO item_tags (item_id, tag_id, origin, created_at) VALUES (?, ?, 'source', ?)",
                     (item_id, t, now))
    for kind, value in (("title", title or ""), ("page_text", text)):  # the book's name finds its pages
        if value.strip():
            conn.execute(
                "INSERT INTO texts (item_id, kind, origin, text, search, updated_at) VALUES (?, ?, 'source', ?, ?, ?) "
                "ON CONFLICT (item_id, kind, origin) DO UPDATE SET text = excluded.text, search = excluded.search, "
                "updated_at = excluded.updated_at WHERE texts.text <> excluded.text",
                (item_id, kind, value, db.fold(value), now))
        else:
            conn.execute("DELETE FROM texts WHERE item_id = ? AND kind = ? AND origin = 'source'", (item_id, kind))


def _hide_gone(conn: sqlite3.Connection, rows: list[sqlite3.Row], now: str) -> None:
    """Hide items no longer found; a hide for another reason (the user's) keeps its reason."""
    for row in rows:
        if row["hidden_reason"] is None or row["hidden_reason"] in AUTO_HIDDEN + REVIEW_HIDDEN:
            conn.execute("UPDATE items SET hidden = 1, hidden_reason = ?, updated_at = ? WHERE id = ?",
                         (GONE, now, row["id"]))
        conn.execute("DELETE FROM jobs WHERE item_id = ? AND status <> 'running'", (row["id"],))


def _auto_hide(conn: sqlite3.Connection, item_id: int, reason: str | None, now: str) -> None:
    """Hide or show a page for this stage's own reasons; a page hidden for any other reason
    (gone, or by the user) is left as it is."""
    conn.execute(
        "UPDATE items SET hidden = ?, hidden_reason = ?, updated_at = ? WHERE id = ? "
        f"AND ((hidden = 0 AND hidden_reason IS NULL) OR hidden_reason IN ({','.join('?' * len(AUTO_HIDDEN))})) "
        "AND (hidden <> ? OR coalesce(hidden_reason, '') <> ?)",
        (int(reason is not None), reason, now, item_id, *AUTO_HIDDEN, int(reason is not None), reason or ""))


def old_regions(conn: sqlite3.Connection, page_id: int, pkey: str, mark: str) -> dict[str, sqlite3.Row]:
    """The page's regions of one kind: ``#r`` embedded pictures (this stage), ``#s`` found
    by segmentation (vislib.stages.segment)."""
    like = pkey.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + f"#{mark}%"
    return {row["item_key"]: row for row in conn.execute(
        "SELECT id, item_key, width, height, meta_json, hidden_reason, bbox_x, bbox_y, bbox_w, bbox_h FROM items "
        "WHERE parent_id = ? AND kind = 'page_region' AND item_key LIKE ? ESCAPE '\\'", (page_id, like))}


def _picture_of(row: sqlite3.Row | dict[str, Any]) -> tuple[Any, Any]:
    m = row if isinstance(row, dict) else (json.loads(row["meta_json"]) if row["meta_json"] else {})
    where = m.get("loc") if "left" not in m else [m["left"].get("loc"), m["right"].get("loc")]
    return m.get("book_sha"), where


def forget_stage(conn: sqlite3.Connection, item_id: int, stage: str) -> None:
    """Make ``stage`` run again for one item: its version goes, a running job's result is not
    saved (Runner checks the status), the next plan() queues it."""
    conn.execute("DELETE FROM stage_versions WHERE item_id = ? AND stage = ?", (item_id, stage))
    conn.execute("DELETE FROM jobs WHERE item_id = ? AND stage = ? AND status <> 'running'", (item_id, stage))
    conn.execute("UPDATE jobs SET status = 'cancelled' WHERE item_id = ? AND stage = ? AND status = 'running'",
                 (item_id, stage))


def forget_captions(conn: sqlite3.Connection, page_id: int) -> None:
    """Read a page's captions again; its OCR text goes until then, so a page that
    is no longer read (now a text page, out of scope) keeps no stale text."""
    forget_stage(conn, page_id, "captions")
    conn.execute("DELETE FROM texts WHERE item_id = ? AND kind = 'ocr' AND origin = 'auto'", (page_id,))


def put_regions(conn: sqlite3.Connection, page_id: int, pkey: str, mark: str, book: sqlite3.Row, n: int,
                regions: list[dict[str, Any]], meta: dict[str, Any], tags: set[int], now: str) -> None:
    """Upsert a page's regions of one kind (``mark``) as clips of the page; the ones not
    found again are hidden as gone."""
    old = old_regions(conn, page_id, pkey, mark)
    picture = _picture_of(meta)
    same = {k for k, row in old.items() if _picture_of(row) == picture}  # a region of another picture keeps its data
    keys = match_keys(old, [list(reg["box"]) for reg in regions], lambda k: f"{pkey}#{mark}{k:02d}", same)
    for key, reg in zip(keys, regions):
        w, h = int(reg["w"]), int(reg["h"])
        if "left" in meta:  # a picture of a two-page spread
            rmeta = {"fmt": meta["fmt"], "book_sha": meta["book_sha"], "left": meta["left"], "right": meta["right"],
                     "clip": list(reg["box"]), "render": int(min(pages.SPREAD_MAX, max(w, h)))}
        else:
            rmeta = {"fmt": meta["fmt"], "loc": meta["loc"], "pass": False, "book_sha": meta["book_sha"],
                     "clip": list(reg["box"]), "render": int(min(pages.PAGE_MAX, max(w, h)))}
        rid = _upsert(conn, key, "page_region", page_id, book, n, w, h, rmeta, list(reg["box"]), now)
        if _changed(old.get(key), rmeta, w, h):
            jobs.reset_items(conn, [rid])
        _sync(conn, rid, tags, book["title"], "", now)
    _hide_gone(conn, [row for key, row in old.items() if key not in set(keys)], now)


def page_hide(meta: dict[str, Any], embedded: bool) -> str | None:
    """Why a page hides itself: its two-page spread stands for it (``spread``), its pictures
    stand for it (``split``) unless something on it is no region (``keep_page``), or its
    class (text, empty)."""
    rv = meta.get("review") or {}
    if meta.get("spread"):  # a page of text in a spread adds nothing to it: it hides as text
        cls = None if rv.get("mode") == "page_only" or rv.get("boxes") else _class_hide(meta, rv)
        return cls or SPREAD
    if rv.get("mode") == "page_only":  # the user: this page is one picture
        return None
    if rv.get("boxes"):  # the user drew its pictures
        return "split"
    seg = meta.get("seg") or {}
    if embedded and not meta.get("keep_page"):
        return "split"
    if seg.get("regions") and not seg.get("keep_page"):
        return "split"
    return _class_hide(meta, rv)


def _class_hide(meta: dict[str, Any], rv: dict[str, Any]) -> str | None:
    """A page that shows no pictures of its own hides as text or empty: by its class, or as
    a scanned page of text the segment stage found, unless the user said this book's
    text pages are pictures with words."""
    text = (meta.get("seg") or {}).get("text_page")
    if rv.get("text_pages") == "show" and (text or meta.get("class") == "text"):
        return None
    return "text_page" if text else HIDE_CLASS.get(str(meta.get("class")))


ZEROSHOT = "zeroshot:%"  # item_tags.model of the zero-shot auto-tags
_HOLD: set[int] = set()  # connections inside auto_tags_settled: re-queues wait for the net change


def _auto_sets(conn: sqlite3.Connection, items_sql: str, args: tuple[Any, ...]) -> dict[int, frozenset[int]]:
    out: dict[int, set[int]] = {}
    for i, t in conn.execute(f"SELECT item_id, tag_id FROM item_tags WHERE origin = 'auto' AND coalesce(model, '') "  # noqa: S608
                             f"NOT LIKE '{ZEROSHOT}' AND item_id IN ({items_sql})", args):
        out.setdefault(int(i), set()).add(int(t))
    return {k: frozenset(v) for k, v in out.items()}


@contextmanager
def auto_tags_settled(conn: sqlite3.Connection, items_sql: str, args: tuple[Any, ...]) -> Iterator[None]:
    """A stage rewrites its auto tags of these items (clear, then add): only the pictures
    whose other-stage auto tags really changed go back to zero-shot tagging."""
    before = _auto_sets(conn, items_sql, args)
    _HOLD.add(id(conn))
    try:
        yield
    finally:
        _HOLD.discard(id(conn))
    after = _auto_sets(conn, items_sql, args)
    for i in sorted(before.keys() | after.keys()):
        if before.get(i) != after.get(i):
            forget_stage(conn, i, "autotag")


def set_auto_tag(conn: sqlite3.Connection, item_id: int, tag: tuple[str, str], on: bool, model: str, now: str) -> None:
    """Add or drop one automatic tag (a manual tombstone still hides it). A stage's own
    finding takes the row over from a zero-shot guess; the zero-shot stage's rows are never
    dropped here. Either change sends the picture back to zero-shot tagging, which then sees
    the new value (a single facet is not given a second one) or gives its own again."""
    if not on:
        n = conn.execute("DELETE FROM item_tags WHERE item_id = ? AND origin = 'auto' AND coalesce(model, '') NOT LIKE ? "
                         "AND tag_id IN (SELECT id FROM tags WHERE facet = ? AND value_key = ?)",
                         (item_id, ZEROSHOT, tag[0], db.fold(taxonomy.value(*tag)))).rowcount
    else:
        tid = _tag_id(conn, tag[0], taxonomy.value(*tag))
        n = conn.execute("INSERT INTO item_tags (item_id, tag_id, origin, model, created_at) VALUES (?, ?, 'auto', ?, ?) "
                         "ON CONFLICT (item_id, tag_id, origin) DO UPDATE SET model = excluded.model, confidence = NULL "
                         "WHERE item_tags.model LIKE ?", (item_id, tid, model, now, ZEROSHOT)).rowcount
    if n and id(conn) not in _HOLD:
        forget_stage(conn, item_id, "autotag")


def drop_auto_tags(conn: sqlite3.Connection, where: str, args: tuple[Any, ...]) -> None:
    """Delete a stage's own auto rows (``where`` on item_tags, never zero-shot rows) and send
    the pictures that lost one back to zero-shot tagging."""
    cond = f"origin = 'auto' AND coalesce(model, '') NOT LIKE '{ZEROSHOT}' AND ({where})"
    ids = [int(r[0]) for r in conn.execute(f"SELECT DISTINCT item_id FROM item_tags WHERE {cond}", args)]  # noqa: S608
    if ids:
        conn.execute(f"DELETE FROM item_tags WHERE {cond}", args)  # noqa: S608
        if id(conn) not in _HOLD:
            for i in ids:
                forget_stage(conn, i, "autotag")


def pages_save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    book = conn.execute("SELECT * FROM items WHERE id = ?", (p["id"],)).fetchone()
    if book is None:
        return
    sf = conn.execute("SELECT sha256 FROM source_files WHERE id = ?", (book["source_file_id"],)).fetchone()
    sha = (sf["sha256"] if sf else None) or ""
    now = db.now()
    base = {int(t[0]) for t in conn.execute(
        "SELECT tag_id FROM item_tags WHERE item_id = ? AND origin = 'source'", (book["id"],))}
    page_tags = base | {_tag_id(conn, PAGE_TYPE[0], taxonomy.value(*PAGE_TYPE))}
    picture_tags = base | {_tag_id(conn, PICTURE_TYPE[0], taxonomy.value(*PICTURE_TYPE))}
    old = {row["item_key"]: row for row in conn.execute(
        "SELECT id, item_key, width, height, meta_json, hidden_reason FROM items WHERE parent_id = ? AND kind = 'book_page'",
        (book["id"],))}
    keep = set()
    moved = False  # a page came, went or shows another picture: the spreads are found again
    counts = {"pages": len(r["pages"]), "regions": 0, "text_pages": 0}
    for n, pg in enumerate(r["pages"], start=1):
        key = page_key(book["item_key"], n)
        keep.add(key)
        w, h = int(pg["w"]), int(pg["h"])
        meta = {"fmt": r["fmt"], "loc": pg["loc"], "render": pg["render"], "pass": bool(pg["pass"]), "book_sha": sha,
                "class": pg.get("class"), "keep_page": bool(pg.get("keep_page"))}
        was = old.get(key)
        changed = _changed(was, meta, w, h)
        before = json.loads(was["meta_json"]) if was is not None and was["meta_json"] else {}
        back = was is not None and was["hidden_reason"] == GONE  # left the book and came back: look again
        seg = before.get("seg") if not changed and not back and pg.get("class") == "flattened" else None
        if seg is not None:  # the segment stage's findings stay while the picture does
            meta["seg"] = seg
        if before.get("spread") and not changed and not back:  # and so does its spread (until the spreads stage looks again)
            meta["spread"] = before["spread"]
        left_spread = bool(before.get("spread")) and not meta.get("spread")
        read = not changed and not back and before.get("class") == pg.get("class") and \
            (pg.get("class") != "flattened" or seg is not None)
        if read and before.get("captions"):  # its captions stay while the page and its caption boxes do
            meta["captions"] = before["captions"]
            if before.get("section"):
                meta["section"] = before["section"]
        moved = moved or changed or back or was is None
        item_id = _upsert(conn, key, "book_page", book["id"], book, n, w, h, meta, None, now)
        if changed:
            jobs.reset_items(conn, [item_id])  # another picture now: thumbnail, colours, regions ... again
        _sync(conn, item_id, page_tags, book["title"], pg.get("text") or "", now)
        regions = pg.get("regions") or []
        _auto_hide(conn, item_id, page_hide(meta, bool(regions)), now)
        put_regions(conn, item_id, key, "r", book, n, regions, meta, picture_tags, now)
        if left_spread:  # it left its spread: its pieces of a picture over the seam show again
            _show_pieces(conn, item_id, now)
        if seg is None:  # found again by the segment stage when it applies (IoU keys keep them)
            _hide_gone(conn, list(old_regions(conn, item_id, key, "s").values()), now)
            set_auto_tag(conn, item_id, SKETCH_TYPE, False, "", now)
            forget_stage(conn, item_id, "segment")  # its findings are gone: segment again if it applies
        if not read:
            forget_captions(conn, item_id)
        apply_review(conn, item_id, now)  # the user's decision on this page wins
        counts["regions"] += len(regions)
        counts["text_pages"] += pg.get("class") == "text"
    gone = [row for key, row in old.items() if key not in keep]
    _hide_gone(conn, gone, now)
    for row in gone:  # a page that left the book takes its pictures with it
        _hide_gone(conn, conn.execute("SELECT id, hidden_reason FROM items WHERE parent_id = ? AND kind = 'page_region'",
                                      (row["id"],)).fetchall(), now)
    if moved or gone:
        forget_stage(conn, book["id"], "spreads")
    forget_stage(conn, book["id"], "evolution")  # its pictures were written again
    forget_stage(conn, book["id"], "credits")  # and its captions find their pictures again
    forget_stage(conn, book["id"], "dpi")  # page sizes may have changed
    for row in conn.execute("SELECT id FROM items WHERE parent_id = ? AND kind = 'spread' AND hidden_reason IS NOT ?",
                            (book["id"], GONE)).fetchall():
        refresh_spread(conn, int(row["id"]), now)  # the halves' pictures were written again
    meta = json.loads(book["meta_json"]) if book["meta_json"] else {}
    meta.pop("pages_note", None)
    meta["page_items"] = counts["pages"]
    meta["layout"] = counts
    if r.get("note"):
        meta["pages_note"] = r["note"]
    conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False), now, book["id"]))


# ------------------------------------------------------------------ two-page spreads


def spread_key(book_key: str, left: int, right: int) -> str:
    return f"{book_key}#d{left:04d}-{right:04d}"


def _meta(row: sqlite3.Row) -> dict[str, Any]:
    return json.loads(row["meta_json"]) if row["meta_json"] else {}


def rehide_page(conn: sqlite3.Connection, page: sqlite3.Row, meta: dict[str, Any], now: str) -> None:
    """Hide or show a page again from its meta (after it joined or left a spread)."""
    embedded = any(row["hidden_reason"] != GONE for row in old_regions(conn, page["id"], page["item_key"], "r").values())
    _auto_hide(conn, page["id"], page_hide(meta, embedded), now)


def _show_pieces(conn: sqlite3.Connection, page_id: int, now: str) -> None:
    conn.execute("UPDATE items SET hidden = 0, hidden_reason = NULL, updated_at = ? "
                 "WHERE parent_id = ? AND kind = 'page_region' AND hidden_reason = ?", (now, page_id, SPREAD))


def _hide_piece(conn: sqlite3.Connection, region_id: int, now: str) -> None:
    conn.execute("UPDATE items SET hidden = 1, hidden_reason = ?, updated_at = ? "
                 "WHERE id = ? AND hidden = 0 AND hidden_reason IS NULL", (SPREAD, now, region_id))


def release_page(conn: sqlite3.Connection, page_id: int, now: str) -> None:
    """A page leaves its spread: it shows itself (or its pictures) again."""
    page = conn.execute("SELECT * FROM items WHERE id = ?", (page_id,)).fetchone()
    if page is None:
        return
    meta = _meta(page)
    if meta.pop("spread", None) is not None:
        conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(meta, ensure_ascii=False), now, page_id))
    _show_pieces(conn, page_id, now)
    if page["hidden_reason"] != GONE:
        rehide_page(conn, page, meta, now)
        apply_review(conn, page_id, now)  # the user's decision on the page holds outside the spread too


def retire_spread(conn: sqlite3.Connection, spread_id: int, now: str) -> None:
    """A spread no longer found (or kept apart by the user): it rests as gone with its
    pictures (their user data stays), its pages show themselves again."""
    sp = conn.execute("SELECT * FROM items WHERE id = ?", (spread_id,)).fetchone()
    if sp is None:
        return
    _hide_gone(conn, [sp], now)
    _hide_gone(conn, conn.execute("SELECT id, hidden_reason FROM items WHERE parent_id = ? AND kind = 'page_region'",
                                  (spread_id,)).fetchall(), now)
    meta = _meta(sp)
    book = conn.execute("SELECT item_key FROM items WHERE id = ?", (sp["parent_id"],)).fetchone()
    if book is None:
        return
    for side in ("left", "right"):
        n = (meta.get(side) or {}).get("n")
        if n is None:
            continue
        page = conn.execute("SELECT id, meta_json FROM items WHERE item_key = ?", (page_key(book["item_key"], int(n)),)).fetchone()
        if page is None:
            continue
        joined = _meta(page).get("spread")
        if joined == sp["item_key"]:
            release_page(conn, int(page["id"]), now)
        elif not joined:  # it left the spread already (another picture now): its pieces show again
            _show_pieces(conn, int(page["id"]), now)
            apply_review(conn, int(page["id"]), now)


def _pieces(conn: sqlite3.Connection, page: sqlite3.Row, meta: dict[str, Any]) -> tuple[list[list[float]], list[int | None]]:
    """A spread half's pictures: its regions shown or shown in the spread (boxes as
    fractions of the page, with their ids), or the whole page when it has none and is no
    text or empty page (a full-page painting)."""
    mode = (meta.get("review") or {}).get("mode")
    if mode == "skip":
        return [], []  # the user left this page out
    rows = conn.execute(
        "SELECT id, bbox_x, bbox_y, bbox_w, bbox_h FROM items WHERE parent_id = ? AND kind = 'page_region' "
        "AND (hidden_reason IS NULL OR hidden_reason = ?) AND bbox_w IS NOT NULL ORDER BY item_key",
        (page["id"], SPREAD)).fetchall()
    if rows:
        return [[r["bbox_x"], r["bbox_y"], r["bbox_w"], r["bbox_h"]] for r in rows], [int(r["id"]) for r in rows]
    if mode != "page_only" and _class_hide(meta, meta.get("review") or {}):
        return [], []  # a page of text or nothing is no picture of the spread (unless the user says so)
    return [[0.0, 0.0, 1.0, 1.0]], [None]


def refresh_spread(conn: sqlite3.Connection, spread_id: int, now: str) -> None:
    """Put a spread's pictures together from its pages' pictures: the pieces of a
    picture cut by the seam become one region of the spread (and hide as pieces); a picture
    covering most of the spread makes the spread itself the picture; pictures away from the
    seam stay their page's regions. The spread hides behind its regions when nothing else on
    it is shown only by the spread."""
    sp = conn.execute("SELECT * FROM items WHERE id = ?", (spread_id,)).fetchone()
    if sp is None or sp["kind"] != "spread" or sp["hidden_reason"] == GONE:
        return
    book = conn.execute("SELECT * FROM items WHERE id = ?", (sp["parent_id"],)).fetchone()
    smeta = _meta(sp)
    halves = []
    for side in ("left", "right"):
        n = (smeta.get(side) or {}).get("n")
        page = None if book is None or n is None else conn.execute(
            "SELECT * FROM items WHERE item_key = ?", (page_key(book["item_key"], int(n)),)).fetchone()
        if page is None or page["hidden_reason"] == GONE or _meta(page).get("spread") != sp["item_key"]:
            retire_spread(conn, spread_id, now)
            return
        halves.append(page)
    if book is None:
        return
    if any((_meta(p).get("review") or {}).get("mode") == "skip" for p in halves):
        retire_spread(conn, spread_id, now)  # the user left one of its pages out: no spread
        return
    for page in halves:
        _show_pieces(conn, int(page["id"]), now)
    metas = [_meta(p) for p in halves]
    (lb, lids), (rb, rids) = (_pieces(conn, p, m) for p, m in zip(halves, metas))
    ref = pages.ref_of(dict(sp, meta=smeta), "-")
    wl, wr = ref.widths if isinstance(ref, pages.SpreadRef) else (1, 1)
    m = spreads.merge_halves(lb, rb, wl, wr)
    merged_ids = set()
    whole_merged = [False, False]
    for g in m["merged"]:
        for i in g["left"]:
            merged_ids.add(lids[i])
            whole_merged[0] |= lids[i] is None
        for j in g["right"]:
            merged_ids.add(rids[j])
            whole_merged[1] |= rids[j] is None
    for rid in merged_ids - {None}:
        _hide_piece(conn, int(rid), now)
    base = {int(t[0]) for t in conn.execute(
        "SELECT tag_id FROM item_tags WHERE item_id = ? AND origin = 'source'", (book["id"],))}
    tags = base | {_tag_id(conn, PICTURE_TYPE[0], taxonomy.value(*PICTURE_TYPE))}
    regions = [] if m["single"] else [
        {"box": g["box"], "w": max(1, round(g["box"][2] * sp["width"])), "h": max(1, round(g["box"][3] * sp["height"]))}
        for g in m["merged"]]
    put_regions(conn, spread_id, sp["item_key"], "r", book, int(sp["page_no"] or 0), regions, smeta, tags, now)
    alone = [ids == [None] and not whole_merged[k] for k, ids in enumerate((lids, rids))]  # a page only the spread shows
    keep = any(mt.get("keep_page") or (mt.get("seg") or {}).get("keep_page") for mt in metas)
    # a page of text (or nothing) adds no picture: the spread shows only what its other page has
    blank = [not ids and (mt.get("review") or {}).get("mode") != "skip" and bool(_class_hide(mt, mt.get("review") or {}))
             for ids, mt in zip((lids, rids), metas)]
    show = m["single"] or (not regions and not any(blank)) or keep or any(alone)
    reason = None if show else ("split" if not all(blank) else
                                ("text_page" if "text_page" in [_class_hide(mt, mt.get("review") or {}) for mt in metas]
                                 else "empty_page"))
    _auto_hide(conn, spread_id, reason, now)
    _apply_spread(conn, spread_id, reason, now)  # the user's decision wins


# ------------------------------------------------------------------ review decisions


def review_target(sha: str, item: sqlite3.Row | dict[str, Any]) -> str | None:
    """The stable key of a page's or spread's decision: the book's SHA-256 and page numbers,
    so it survives re-imports, moves and new item ids."""
    if item["kind"] == "book_page" and item["page_no"] is not None:
        return f"{sha}:{int(item['page_no'])}"
    if item["kind"] == "spread":
        m = _meta(item) if isinstance(item, sqlite3.Row) else (item.get("meta") or {})
        if "left" in m and "right" in m:
            return f"{sha}:{int(m['left']['n'])}-{int(m['right']['n'])}"
    return None


def decision(conn: sqlite3.Connection, scope: str, target: str | None) -> dict[str, Any]:
    if not target:
        return {}
    row = conn.execute("SELECT decision_json FROM review_overrides WHERE scope = ? AND target = ?",
                       (scope, target)).fetchone()
    try:
        d = json.loads(row["decision_json"]) if row else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) else {}


def _boxes(v: Any) -> list[list[float]]:
    """Valid boxes (x, y, w, h as fractions, clamped to the frame) from a stored decision."""
    out = []
    for b in v if isinstance(v, list) else []:
        try:
            x, y, w, h = (float(t) for t in b)
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(t) for t in (x, y, w, h)):
            continue  # NaN or infinity
        x, y = min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)
        w, h = min(max(w, 0.0), 1.0 - x), min(max(h, 0.0), 1.0 - y)
        if w >= 0.01 and h >= 0.01:
            out.append([round(x, 5), round(y, 5), round(w, 5), round(h, 5)])
    return out


def _hide_regions(conn: sqlite3.Connection, parent_id: int, reason: str, now: str, keys: set[str] | None = None,
                  pieces: bool = True) -> None:
    """Hide the parent's shown regions (only ``keys`` when given) for a review reason; with
    ``pieces`` also those shown inside its spread (they leave the spread's pictures)."""
    for row in conn.execute("SELECT id, item_key FROM items WHERE parent_id = ? AND kind = 'page_region' "
                            "AND (hidden = 0 AND hidden_reason IS NULL OR ? AND hidden_reason = ?)",
                            (parent_id, int(pieces), SPREAD)).fetchall():
        if keys is None or row["item_key"] in keys:
            conn.execute("UPDATE items SET hidden = 1, hidden_reason = ?, updated_at = ? WHERE id = ?",
                         (reason, now, row["id"]))


def _shows_any(conn: sqlite3.Connection, parent_id: int) -> bool:
    """Something of the item is still shown as a picture (a region, or a piece in its spread)."""
    return bool(conn.execute("SELECT 1 FROM items WHERE parent_id = ? AND kind = 'page_region' "
                             "AND (hidden = 0 OR hidden_reason = ?) LIMIT 1", (parent_id, SPREAD)).fetchone())


def _review_of(conn: sqlite3.Connection, item: sqlite3.Row, meta: dict[str, Any]) -> dict[str, Any]:
    sha = str(meta.get("book_sha") or "")
    d = decision(conn, REVIEW, review_target(sha, item))
    bd = decision(conn, REVIEW_BOOK, sha)
    return {k: v for k, v in (("mode", d.get("mode") if d.get("mode") in ("page_only", "skip") else None),
                              ("boxes", _boxes(d.get("boxes"))), ("drop", _boxes(d.get("drop"))),
                              ("text_pages", "show" if bd.get("text_pages") == "show" else None)) if v}


def _mode_reason(rv: dict[str, Any]) -> str | None:
    """The hide reason a page's or spread's decision gives the pictures it does not keep."""
    return {"skip": "skipped", "page_only": "page_only"}.get(rv.get("mode") or "") or ("replaced" if rv.get("boxes") else None)


def _apply_own(conn: sqlite3.Connection, item: sqlite3.Row, book: sqlite3.Row, now: str) -> dict[str, Any]:
    """The decision on the item's own pictures: earlier review hides are lifted, its drawn
    boxes are written as ``#mNN`` regions, its found pictures hidden as it says."""
    item_id = int(item["id"])
    meta = _meta(item)
    rv = _review_of(conn, item, meta)
    if meta.get("review") != (rv or None):
        if rv:
            meta["review"] = rv
        else:
            meta.pop("review", None)
        conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(meta, ensure_ascii=False), now, item_id))
    marks = f"({','.join('?' * len(REVIEW_HIDDEN))})"
    conn.execute(f"UPDATE items SET hidden = 0, hidden_reason = NULL, updated_at = ? WHERE parent_id = ? "  # noqa: S608
                 f"AND kind = 'page_region' AND hidden_reason IN {marks}", (now, item_id, *REVIEW_HIDDEN))
    base = {int(t[0]) for t in conn.execute(
        "SELECT tag_id FROM item_tags WHERE item_id = ? AND origin = 'source'", (book["id"],))}
    tags = base | {_tag_id(conn, PICTURE_TYPE[0], taxonomy.value(*PICTURE_TYPE))}
    w, h = int(item["width"] or 0), int(item["height"] or 0)
    drawn = [{"box": b, "w": max(1, round(b[2] * w)), "h": max(1, round(b[3] * h))} for b in rv.get("boxes", [])]
    put_regions(conn, item_id, item["item_key"], "m", book, int(item["page_no"] or 0), drawn, meta, tags, now)
    mine = set(old_regions(conn, item_id, item["item_key"], "m"))
    found = {row["item_key"] for row in conn.execute(
        "SELECT item_key FROM items WHERE parent_id = ? AND kind = 'page_region'", (item_id,))} - mine
    reason = _mode_reason(rv)
    if reason:
        _hide_regions(conn, item_id, reason, now, None if rv.get("mode") else found)
    if rv.get("drop") and not rv.get("mode"):
        hit = {row["item_key"] for row in conn.execute(
            "SELECT item_key, bbox_x, bbox_y, bbox_w, bbox_h FROM items WHERE parent_id = ? AND kind = 'page_region' "
            "AND bbox_w IS NOT NULL", (item_id,))
            if any(_iou([row["bbox_x"], row["bbox_y"], row["bbox_w"], row["bbox_h"]], b) >= MATCH_IOU
                   for b in rv["drop"])}
        _hide_regions(conn, item_id, "dropped", now, hit - mine)
    return rv


def _skip(conn: sqlite3.Connection, item_id: int, now: str) -> None:
    conn.execute("UPDATE items SET hidden = 1, hidden_reason = 'skipped', updated_at = ? WHERE id = ? "
                 f"AND (hidden_reason IS NULL OR hidden_reason IN ({','.join('?' * len(AUTO_HIDDEN))}))",  # noqa: S608
                 (now, item_id, *AUTO_HIDDEN))


def apply_review(conn: sqlite3.Connection, item_id: int, now: str) -> None:
    """Make a page or spread follow the user's decision (``review_overrides``), from scratch:
    earlier review hides are lifted, then: ``skip`` hides it and its pictures, ``page_only``
    shows it and hides its pictures, ``boxes`` become its own regions (``#mNN``) in place of
    the found ones, ``drop`` boxes hide the regions they cover; the book's ``text_pages:
    show`` shows its text pages. A spread's decision also reaches the pictures of its pages
    away from the seam. Every stage that writes pages, regions or spreads calls this last,
    so a decision survives every re-run. A spread is put together again (``refresh_spread``,
    which ends here)."""
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None or item["kind"] not in ("book_page", "spread") or item["hidden_reason"] == GONE:
        return
    if item["kind"] == "spread":
        refresh_spread(conn, item_id, now)
        return
    book = conn.execute("SELECT * FROM items WHERE id = ?", (item["parent_id"],)).fetchone()
    if book is None:
        return
    if item["hidden_reason"] in REVIEW_HIDDEN:
        conn.execute("UPDATE items SET hidden = 0, hidden_reason = NULL, updated_at = ? WHERE id = ?", (now, item_id))
    rv = _apply_own(conn, item, book, now)
    meta = _meta(conn.execute("SELECT meta_json FROM items WHERE id = ?", (item_id,)).fetchone())
    sp = conn.execute("SELECT * FROM items WHERE item_key = ? AND kind = 'spread' AND hidden_reason IS NOT ?",
                      (meta.get("spread") or "", GONE)).fetchone()
    if sp is not None:  # the spread's decision covers the pictures of this page away from the seam
        reason = _mode_reason(_review_of(conn, sp, _meta(sp)))
        if reason:
            _hide_regions(conn, item_id, reason, now, pieces=False)
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    rehide_page(conn, item, meta, now)
    now_reason = conn.execute("SELECT hidden_reason FROM items WHERE id = ?", (item_id,)).fetchone()[0]
    if now_reason == "split" and not _shows_any(conn, item_id):  # every picture dropped: the page shows itself
        _auto_hide(conn, item_id, _class_hide(meta, rv), now)
    if rv.get("mode") == "skip":
        _skip(conn, item_id, now)


def _apply_spread(conn: sqlite3.Connection, spread_id: int, auto: str | None, now: str) -> None:
    """The end of ``refresh_spread``: the spread's decision on itself and its pages."""
    sp = conn.execute("SELECT * FROM items WHERE id = ?", (spread_id,)).fetchone()
    book = None if sp is None else conn.execute("SELECT * FROM items WHERE id = ?", (sp["parent_id"],)).fetchone()
    if sp is None or book is None:
        return
    if sp["hidden_reason"] in REVIEW_HIDDEN:  # the automatic state underneath the user's
        conn.execute("UPDATE items SET hidden = ?, hidden_reason = ?, updated_at = ? WHERE id = ?",
                     (int(auto is not None), auto, now, spread_id))
    rv = _apply_own(conn, sp, book, now)
    if rv.get("mode") == "page_only":
        _auto_hide(conn, spread_id, None, now)
    elif rv.get("boxes"):
        _auto_hide(conn, spread_id, "split", now)
    elif auto == "split" and not _shows_any(conn, spread_id) and conn.execute(
            "SELECT 1 FROM items WHERE parent_id = ? AND kind = 'page_region' AND hidden_reason IS NOT ? LIMIT 1",
            (spread_id, GONE)).fetchone() is not None:
        _auto_hide(conn, spread_id, None, now)  # every picture of its own dropped: the spread shows itself
    for side in ("left", "right"):
        n = (_meta(sp).get(side) or {}).get("n")
        page = None if n is None else conn.execute("SELECT id, meta_json FROM items WHERE item_key = ?",
                                                    (page_key(book["item_key"], int(n)),)).fetchone()
        if page is not None and _meta(page).get("spread") == sp["item_key"]:
            apply_review(conn, int(page["id"]), now)
    if rv.get("mode") == "skip":
        _skip(conn, spread_id, now)

PAGES = jobs.register(jobs.Stage(name="pages", version="v7", device="cpu", where=BOOKS,
                                 compute=pages_compute, save=pages_save, payload=_payload, priority=40))

__all__ = ["PAGES", "SPREAD", "SPREAD_TYPE", "page_hide", "page_key", "put_regions", "refresh_spread", "region_key",
           "release_page", "retire_spread", "set_auto_tag", "spread_key"]
