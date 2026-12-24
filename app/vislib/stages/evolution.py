"""Stage ``evolution``: design-evolution groups of a book.

Per book, on the thumbnails and embeddings of its visible pictures (pages, page pictures,
spreads), once the book's pages, spreads, regions, thumbnails and embeddings are all done. Groups made by this
stage are ``evolution_groups`` with origin 'auto'; each run replaces them (manual groups, from
the review screen in 2.8, are kept and their members left out). Every member gets an auto
tag in the Stage facet (Sketch, Value study, Final); pairs that came close are listed in the
book's meta for the review screen.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import numpy as np

from .. import db, evolution, jobs, vectors
from . import books, media
from . import embed as embed_stage
from . import spreads as spread_stage

VERSION = "v3"  # v3: embeddings join the layout
MODEL = f"layout-embed-{VERSION}"  # "layout-" prefix: _clear finds the Stage tags of every version
FACET = "Stage"
PICTURES = "('book_page', 'page_region', 'spread')"
WAIT = ("pages", "spreads", "segment", "thumb")  # stages that change a book's pictures or their thumbnails


def _where() -> str:
    # vectors too, when this library can make them; else layout only, and embed.save sends
    # the book again when a vector arrives later
    pending = ", ".join(f"'{s}'" for s in (*WAIT, *(("embed",) if embed_stage.available() else ())))
    return books.BOOKS + f"""
        AND NOT EXISTS (SELECT 1 FROM items p JOIN jobs j ON j.item_id = p.id
                        WHERE p.source_file_id = i.source_file_id AND j.stage IN ({pending})
                          AND j.status IN ('queued', 'running'))
        AND NOT EXISTS (SELECT 1 FROM items p
                        WHERE p.source_file_id = i.source_file_id AND p.kind IN {PICTURES} AND p.hidden = 0
                          AND p.broken_original = 0 AND p.source_missing = 0 AND p.metadata_only = 0
                          AND NOT EXISTS (SELECT 1 FROM stage_versions sv WHERE sv.item_id = p.id AND sv.stage = 'thumb')
                          AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.item_id = p.id AND j.stage = 'thumb'
                                          AND j.status = 'failed'))"""


def _box(row: sqlite3.Row) -> list[float] | None:
    if row["bbox_w"] is None:
        return None
    return [float(row["bbox_x"]), float(row["bbox_y"]), float(row["bbox_w"]), float(row["bbox_h"])]


def _pages(row: sqlite3.Row, parent: sqlite3.Row | None) -> list[int] | None:
    """The book pages a picture lies on."""
    meta = json.loads(row["meta_json"]) if row["meta_json"] else {}
    if "left" in meta and "right" in meta:  # a spread, or a picture of one
        return [int(meta["left"]["n"]), int(meta["right"]["n"])]
    n = row["page_no"] if row["page_no"] is not None else (parent["page_no"] if parent is not None else None)
    return None if n is None else [int(n)]


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    manual = {int(r[0]) for r in conn.execute(
        "SELECT m.item_id FROM evolution_members m JOIN evolution_groups g ON g.id = m.group_id "
        "JOIN items i ON i.id = m.item_id WHERE g.origin = 'manual' AND i.source_file_id = ?", (item["source_file_id"],))}
    pics = []
    for row in conn.execute(f"SELECT i.*, p.page_no AS parent_page FROM items i LEFT JOIN items p ON p.id = i.parent_id "  # noqa: S608
                            f"WHERE i.source_file_id = ? AND i.kind IN {PICTURES} AND i.hidden = 0 ORDER BY i.id",
                            (item["source_file_id"],)):
        meta = json.loads(row["meta_json"]) if row["meta_json"] else {}
        seg = meta.get("seg") or {}
        if row["id"] in manual or meta.get("class") in ("text", "empty") or (
                seg.get("verdict") == "none" and len(seg.get("captions") or []) >= 3):
            continue  # a page of text segmentation found no picture on (contents, an index)
        parent = {"page_no": row["parent_page"]} if row["parent_page"] is not None else None
        pages = _pages(row, parent)  # type: ignore[arg-type]
        if pages is None:
            continue
        pics.append({"id": int(row["id"]), "pages": pages, "box": _box(row) if row["kind"] == "page_region" else None,
                     "region": row["kind"] == "page_region",
                     "thumb": str(media.thumb_path(int(row["id"])))})
    model = vectors.model_name()
    vec = {}
    ids = [x["id"] for x in pics]
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        vec.update({int(r[0]): bytes(r[1]) for r in conn.execute(
            f"SELECT item_id, vec FROM embeddings WHERE model = ? AND item_id IN ({','.join('?' * len(part))})",  # noqa: S608
            (model, *part))})
    for x in pics:
        x["vec"] = vec.get(x["id"])  # float16 bytes, or None (not embedded: layout only)
    d["pictures"] = pics
    return d


def evolution_compute(p: dict[str, Any]) -> dict[str, Any]:
    pics = []
    for x in p["pictures"]:
        try:
            with media.open_thumb(x["id"], x["thumb"]) as im:
                rgb = np.asarray(im.convert("RGB"))
        except OSError:
            continue  # no thumbnail (yet): left out this time
        d = evolution.describe(rgb)
        if d is not None:
            v = x.get("vec")
            pics.append({**x, **d, "vec": None if v is None else np.frombuffer(v, dtype="<f2").astype(np.float32)})
    scored = evolution.pairs(pics)
    groups = [[{"id": pics[k]["id"], "stage": evolution.STAGES[pics[k]["stage"]]} for k in g]
              for g in evolution.groups(pics, scored)]
    grouped = {m["id"] for g in groups for m in g}
    possible = [[pics[x["a"]]["id"], pics[x["b"]]["id"], x["score"]] for x in scored
                if not x["auto"] and not (pics[x["a"]]["id"] in grouped and pics[x["b"]]["id"] in grouped)]
    return {"groups": groups, "possible": possible, "compared": len(pics)}


def _clear(conn: sqlite3.Connection, book: sqlite3.Row, now: str) -> None:
    """Drop the book's automatic groups and the Stage tags they gave."""
    old = conn.execute("SELECT DISTINCT g.id FROM evolution_groups g JOIN evolution_members m ON m.group_id = g.id "
                       "JOIN items i ON i.id = m.item_id WHERE g.origin = 'auto' AND i.source_file_id = ?",
                       (book["source_file_id"],)).fetchall()
    # only the tags this stage wrote (any version): captions give Stage tags too
    books.drop_auto_tags(conn, "model LIKE 'layout-%' AND tag_id IN (SELECT id FROM tags WHERE facet = ?) "
                         "AND item_id IN (SELECT id FROM items WHERE source_file_id = ?)", (FACET, book["source_file_id"]))
    for (gid,) in old:
        conn.execute("DELETE FROM evolution_members WHERE group_id = ?", (gid,))
        conn.execute("DELETE FROM evolution_groups WHERE id = ?", (gid,))


def evolution_save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    book = conn.execute("SELECT * FROM items WHERE id = ?", (p["id"],)).fetchone()
    if book is None:
        return
    with books.auto_tags_settled(conn, "SELECT id FROM items WHERE source_file_id = ?", (book["source_file_id"],)):
        _evolution_save(conn, book, r)


def _evolution_save(conn: sqlite3.Connection, book: sqlite3.Row, r: dict[str, Any]) -> None:
    now = db.now()
    _clear(conn, book, now)
    live = {int(x[0]) for x in conn.execute(
        f"SELECT id FROM items WHERE source_file_id = ? AND kind IN {PICTURES} AND hidden_reason IS NOT ?",  # noqa: S608
        (book["source_file_id"], books.GONE))}
    made = 0
    for members in r["groups"]:
        members = [m for m in members if m["id"] in live]
        if len({m["stage"] for m in members}) < 2:
            continue
        gid = conn.execute("INSERT INTO evolution_groups (name, work_id, origin, created_at) VALUES (NULL, ?, 'auto', ?)",
                           (book["work_id"], now)).lastrowid
        for k, m in enumerate(members):
            conn.execute("INSERT INTO evolution_members (group_id, item_id, ord, stage) VALUES (?, ?, ?, ?)",
                         (gid, m["id"], k, m["stage"]))
            books.set_auto_tag(conn, m["id"], (FACET, m["stage"]), True, MODEL, now)
        made += 1
    meta = json.loads(book["meta_json"]) if book["meta_json"] else {}
    books.forget_stage(conn, int(book["id"]), "credits")  # Stage tags its captions give come back
    meta["evolution"] = {"groups": made, "compared": r["compared"], "version": VERSION,
                         "possible": [x for x in r["possible"] if x[0] in live and x[1] in live]}
    conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False), now, book["id"]))


def members(conn: sqlite3.Connection, item_id: int) -> list[dict[str, Any]]:
    """The stages of the item's group (the first group it is in), in order, gone items left out."""
    row = conn.execute("SELECT group_id FROM evolution_members WHERE item_id = ? ORDER BY group_id LIMIT 1",
                       (item_id,)).fetchone()
    if row is None:
        return []
    return [dict(r) for r in conn.execute(
        "SELECT m.item_id, m.ord, m.stage, g.origin FROM evolution_members m JOIN evolution_groups g ON g.id = m.group_id "
        "JOIN items i ON i.id = m.item_id WHERE m.group_id = ? AND i.hidden_reason IS NOT ? ORDER BY m.ord",
        (row["group_id"], books.GONE))]


EVOLUTION = jobs.register(jobs.Stage(name="evolution", version=VERSION, device="cpu", where="0", where_of=_where,
                                     compute=evolution_compute, save=evolution_save, payload=_payload,
                                     needs_original=False, priority=10))
