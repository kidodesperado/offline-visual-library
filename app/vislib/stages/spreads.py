"""The ``spreads`` stage: facing pages that show one picture become
a ``spread`` item.

Per book (after the ``pages`` stage) every single page is read small, its edge strips are
compared with its neighbours' (vislib.spreads) and pages pair strongest seam first. A
strong seam makes a ``spread`` item (key ``<book>#dLLLL-RRRR``, both pages side by side,
tag ``Type: Book spread``); its pages hide behind it (``spread``) and the pieces of a
picture cut by the seam become one region of the spread (``books.refresh_spread``). A
weaker seam is listed as a possible spread in the book's meta for the review screen
. The user's decision on a pair (``review_overrides``, scope ``pair``, target
``<book sha256>:<left page>-<right page>``) wins over the seam: join or keep apart.
"""

from __future__ import annotations

import dataclasses
import json
import math
import sqlite3
from typing import Any

import numpy as np
from PIL import ImageOps

from .. import db, jobs, pages, spreads, taxonomy
from . import books

VERSION = "v2"
PAIR = "pair"  # review_overrides scope


def _where() -> str:
    return books.BOOKS


def pair_target(sha: str, left: int, right: int) -> str:
    return f"{sha}:{left}-{right}"


def _sha(conn: sqlite3.Connection, book: sqlite3.Row | dict[str, Any]) -> str:
    sf = conn.execute("SELECT sha256 FROM source_files WHERE id = ?", (book["source_file_id"],)).fetchone()
    return str((sf["sha256"] if sf else None) or "")


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    d = jobs.default_payload(conn, item)
    d["pages"] = [{"id": r["id"], "n": r["page_no"], "w": r["width"], "h": r["height"], "meta_json": r["meta_json"],
                   "parent_id": r["parent_id"], "page_no": r["page_no"]}
                  for r in conn.execute("SELECT id, page_no, width, height, meta_json, parent_id FROM items "
                                        "WHERE parent_id = ? AND kind = 'book_page' AND hidden_reason IS NOT ? "
                                        "ORDER BY page_no", (item["id"], books.GONE))]
    sha = _sha(conn, item)
    d["decided"] = {}
    for row in conn.execute("SELECT target, decision_json FROM review_overrides WHERE scope = ? AND target LIKE ?",
                            (PAIR, sha.replace("%", "") + ":%")):
        try:
            left, right = (int(v) for v in row["target"].split(":", 1)[1].split("-"))
            d["decided"][f"{left}-{right}"] = bool(json.loads(row["decision_json"]).get("join"))
        except (ValueError, TypeError, AttributeError):
            continue
    return d


def _edges(p: dict[str, Any], book_path: str) -> dict[str, Any] | None:
    w, h = int(p["w"] or 0), int(p["h"] or 0)
    meta = json.loads(p["meta_json"]) if p["meta_json"] else {}
    if w <= 0 or h <= 0 or w / h > spreads.WIDE or meta.get("class") == "empty" or "loc" not in meta:
        return None
    if (meta.get("review") or {}).get("mode") == "skip":
        return None  # the user left it out: it pairs with nothing and takes no neighbour's seam
    ref = pages.ref_of(p, book_path)
    if isinstance(ref, pages.PageRef) and ref.fmt == "PDF":  # the page's own frame (an embedded JPEG may bleed past it)
        ref = dataclasses.replace(ref, passthrough=False)
    with pages.page_image(ref, math.ceil(spreads.SEAM_H * w / h)) as raw:
        im = pages.to_rgb(ImageOps.exif_transpose(raw) or raw)
        e = spreads.strips(np.asarray(im))
    if e is not None:
        e["aspect"] = w / h  # the stored shape decides facing pages, not the rendered one's rounding
    return e


def spreads_compute(p: dict[str, Any]) -> dict[str, Any]:
    src = p["source_path"]
    if not src:
        raise ValueError("the book has no original file")
    pgs = p["pages"]
    edges = []
    for pg in pgs:
        try:
            edges.append(_edges(pg, src))
        except pages.PageError:
            edges.append(None)  # a page that cannot be read pairs with nothing
    index = {int(pg["n"]): k for k, pg in enumerate(pgs)}
    decided = {}
    for pr, join in p["decided"].items():
        a, b = (int(v) for v in pr.split("-"))
        if a in index and b in index:
            decided[(index[a], index[b])] = join
    found, maybe = spreads.pair(edges, decided)

    def out(x: dict[str, Any]) -> dict[str, Any]:
        return {"l": int(pgs[x["l"]]["n"]), "r": int(pgs[x["r"]]["n"]), "score": x["score"], "how": x["how"]}

    return {"spreads": [out(x) for x in found], "possible": [out(x) for x in maybe]}


def _half(page: sqlite3.Row) -> dict[str, Any]:
    m = json.loads(page["meta_json"]) if page["meta_json"] else {}
    return {"loc": m.get("loc"), "render": m.get("render"), "pass": bool(m.get("pass")),
            "w": int(page["width"]), "h": int(page["height"]), "n": int(page["page_no"])}


def put_spread(conn: sqlite3.Connection, book: sqlite3.Row, sha: str, left: sqlite3.Row, right: sqlite3.Row,
               found: dict[str, Any], tags: set[int], now: str) -> int:
    """Create or update one spread item and hide its pages behind it."""
    key = books.spread_key(book["item_key"], int(left["page_no"]), int(right["page_no"]))
    lm = json.loads(left["meta_json"]) if left["meta_json"] else {}
    rm = json.loads(right["meta_json"]) if right["meta_json"] else {}
    meta = {"fmt": lm.get("fmt"), "book_sha": sha, "left": _half(left), "right": _half(right),
            "class": lm.get("class") if lm.get("class") == rm.get("class") else "mixed",
            "seam": found.get("score"), "how": found.get("how")}
    h = max(1, min(int(left["height"]), int(right["height"])))
    w = round(int(left["width"]) * h / int(left["height"])) + round(int(right["width"]) * h / int(right["height"]))
    was = conn.execute("SELECT id, width, height, meta_json, hidden_reason FROM items WHERE item_key = ?", (key,)).fetchone()
    sid = books._upsert(conn, key, "spread", book["id"], book, int(left["page_no"]), w, h, meta, None, now)
    if books._changed(was, meta, w, h):
        jobs.reset_items(conn, [sid])  # other pictures now: thumbnail, colours ... again
    text = "\n".join(t["text"] for t in conn.execute(
        "SELECT text FROM texts WHERE item_id IN (?, ?) AND kind = 'page_text' AND origin = 'source' "
        "ORDER BY item_id = ?", (left["id"], right["id"], right["id"])))
    books._sync(conn, sid, tags, book["title"], text, now)
    for page, m in ((left, lm), (right, rm)):
        if m.get("spread") != key:
            m["spread"] = key
            conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(m, ensure_ascii=False), now, page["id"]))
        books.rehide_page(conn, page, m, now)
    books.refresh_spread(conn, sid, now)
    return sid


def spreads_save(conn: sqlite3.Connection, p: dict[str, Any], r: dict[str, Any]) -> None:
    book = conn.execute("SELECT * FROM items WHERE id = ?", (p["id"],)).fetchone()
    if book is None:
        return
    now = db.now()
    sha = _sha(conn, book)
    by_n = {int(row["page_no"]): row for row in conn.execute(
        "SELECT * FROM items WHERE parent_id = ? AND kind = 'book_page' AND hidden_reason IS NOT ?", (book["id"], books.GONE))}
    base = {int(t[0]) for t in conn.execute(
        "SELECT tag_id FROM item_tags WHERE item_id = ? AND origin = 'source'", (book["id"],))}
    tags = base | {books._tag_id(conn, books.SPREAD_TYPE[0], taxonomy.value(*books.SPREAD_TYPE))}
    wanted = [(x, by_n.get(int(x["l"])), by_n.get(int(x["r"]))) for x in r["spreads"]]
    wanted = [(x, a, b) for x, a, b in wanted if a is not None and b is not None]  # else the book changed meanwhile
    wanted = [(x, a, b) for x, a, b in wanted  # a page the user skipped pairs with nothing
              if not any((json.loads(q["meta_json"] or "{}").get("review") or {}).get("mode") == "skip" for q in (a, b))]
    keep = {books.spread_key(book["item_key"], int(x["l"]), int(x["r"])) for x, _, _ in wanted}
    for row in conn.execute("SELECT id, item_key FROM items WHERE parent_id = ? AND kind = 'spread' AND hidden_reason IS NOT ?",
                            (book["id"], books.GONE)).fetchall():
        if row["item_key"] not in keep:  # first let go of the spreads no longer found ...
            books.retire_spread(conn, int(row["id"]), now)
    for page in conn.execute("SELECT id, meta_json FROM items WHERE parent_id = ? AND kind = 'book_page'",
                             (book["id"],)).fetchall():
        m = json.loads(page["meta_json"]) if page["meta_json"] else {}
        if m.get("spread") and m["spread"] not in keep:  # (a page of a spread that was never made)
            books.release_page(conn, int(page["id"]), now)
    for x, left, right in wanted:  # ... then join the pages found (rows read again: releasing changed them)
        left = conn.execute("SELECT * FROM items WHERE id = ?", (left["id"],)).fetchone()
        right = conn.execute("SELECT * FROM items WHERE id = ?", (right["id"],)).fetchone()
        put_spread(conn, book, sha, left, right, x, tags, now)
    made = len(wanted)
    meta = json.loads(book["meta_json"]) if book["meta_json"] else {}
    books.forget_stage(conn, book["id"], "evolution")  # the book's pictures changed
    books.forget_stage(conn, book["id"], "credits")  # captions find their pictures again
    books.forget_stage(conn, book["id"], "dpi")  # spreads and their pictures get their DPI
    meta["spreads"] = {"found": made, "possible": [[x["l"], x["r"], (x["score"] or {}).get("cc")] for x in r["possible"]],
                       "version": VERSION}
    conn.execute("UPDATE items SET meta_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False), now, book["id"]))


def decide(conn: sqlite3.Connection, book_id: int, left: int, right: int, join: bool | None) -> None:
    """The user's decision on two facing pages (the Check book cuts screen, ``vl spreads``):
    join them, keep them apart, or (None) let the seam decide again. The book's spreads are
    found again on the next ingest."""
    book = conn.execute("SELECT * FROM items WHERE id = ? AND kind = 'book'", (book_id,)).fetchone()
    if book is None:
        raise ValueError("no such book")
    if right != left + 1:
        raise ValueError("a spread is two facing pages: the right page follows the left one")
    target = pair_target(_sha(conn, book), left, right)
    if join is None:
        conn.execute("DELETE FROM review_overrides WHERE scope = ? AND target = ?", (PAIR, target))
    else:
        conn.execute("INSERT INTO review_overrides (scope, target, decision_json, updated_at) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT (scope, target) DO UPDATE SET decision_json = excluded.decision_json, "
                     "updated_at = excluded.updated_at", (PAIR, target, json.dumps({"join": join}), db.now()))
    books.forget_stage(conn, book_id, "spreads")


SPREADS = jobs.register(jobs.Stage(name="spreads", version=VERSION, device="cpu", where="0", where_of=_where,
                                   compute=spreads_compute, save=spreads_save, payload=_payload,
                                   after=("pages",), priority=38))

__all__ = ["SPREADS", "decide", "pair_target", "put_spread"]
