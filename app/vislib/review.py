"""The book review screen's data and decisions.

Every decision is a row of ``review_overrides`` keyed by the book's SHA-256 (never a row
id), so it survives re-runs, re-imports and moves, and it is part of the userdata backup:

- book (scope ``book``, target the sha): ``accepted`` (date), ``reference`` (true: Book
  (reference), false: Artbook), ``text_pages`` ("show": its text pages are pictures);
- page or spread (scope ``page``, target ``<sha>:<n>`` or ``<sha>:<l>-<r>``): ``mode``
  ("page_only" or "skip"), ``boxes`` (pictures the user drew, replacing the found ones),
  ``drop`` (boxes of found pictures to hide);
- two facing pages (scope ``pair``): join or keep apart;
- two pictures the design-stages stage found possibly related: "Same design"
  makes a manual group (``evolution_groups`` origin manual, which that stage keeps and
  leaves out), "Not related" is stored (scope ``item``, target ``evo:<key>|<key>``) and the
  pair is no longer listed.

Page and spread decisions apply at once (``books.apply_review``) and again whenever a
stage writes the page; a pair decision runs the spreads stage again on the next update.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import numpy as np

from . import config, db, evolution, jobs, taxonomy
from .stages import books, media, spreads
from .trouble import plain

MODES = ("page_only", "skip")


def _meta(row: sqlite3.Row | None) -> dict[str, Any]:
    return json.loads(row["meta_json"]) if row is not None and row["meta_json"] else {}


def _book(conn: sqlite3.Connection, book_id: int) -> sqlite3.Row:
    book = conn.execute("SELECT * FROM items WHERE id = ? AND kind = 'book'", (book_id,)).fetchone()
    if book is None:
        raise LookupError("No such book.")
    return book


def _source_value(conn: sqlite3.Connection, item_id: int) -> str | None:
    row = conn.execute("SELECT t.value FROM item_tags it JOIN tags t ON t.id = it.tag_id WHERE it.item_id = ? "
                       "AND it.origin = 'source' AND t.facet = 'Source'", (item_id,)).fetchone()
    return str(row["value"]) if row else None


def counts(conn: sqlite3.Connection, book_id: int) -> dict[str, int]:
    """'312 pages → 280 kept, 455 regions, 32 text pages hidden'."""
    q = conn.execute(
        "SELECT sum(kind = 'book_page') AS pages, "
        "sum(kind = 'book_page' AND (hidden = 0 OR hidden_reason IN ('split', 'spread'))) AS kept, "
        "sum(kind = 'book_page' AND hidden_reason = 'text_page') AS text_pages, "
        "sum(kind = 'book_page' AND hidden_reason = 'empty_page') AS empty_pages, "
        "sum(kind = 'book_page' AND hidden_reason = 'skipped') AS skipped, "
        "sum(kind = 'spread' AND hidden = 0 OR kind = 'spread' AND hidden_reason = 'split') AS spreads, "
        "sum(kind = 'page_region' AND hidden = 0) AS regions, "
        "sum(hidden = 0 AND kind IN ('book_page', 'spread', 'page_region')) AS shown "
        "FROM items WHERE source_file_id = (SELECT source_file_id FROM items WHERE id = ?) "
        "AND kind IN ('book_page', 'spread', 'page_region') AND hidden_reason IS NOT 'gone'", (book_id,)).fetchone()
    return {k: int(q[k] or 0) for k in q.keys()}


def _problem(conn: sqlite3.Connection, book: sqlite3.Row) -> str | None:
    """Why the book's file cannot be used, in plain words (None: it can)."""
    if not book["broken_original"]:
        return None
    r = conn.execute("SELECT error FROM source_files WHERE id = ?", (book["source_file_id"],)).fetchone()
    return plain(r["error"] if r is not None else None)


def list_books(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    sha_of = {int(r["id"]): str(r["sha256"] or "") for r in conn.execute("SELECT id, sha256 FROM source_files")}
    decided = {r["target"]: json.loads(r["decision_json"]) for r in conn.execute(
        "SELECT target, decision_json FROM review_overrides WHERE scope = ?", (books.REVIEW_BOOK,))}
    changes: dict[str, int] = {}
    for r in conn.execute("SELECT target FROM review_overrides WHERE scope IN (?, ?)", (books.REVIEW, spreads.PAIR)):
        sha = str(r["target"]).split(":", 1)[0]
        changes[sha] = changes.get(sha, 0) + 1
    for b in conn.execute("SELECT * FROM items WHERE kind = 'book' ORDER BY title COLLATE NOCASE").fetchall():
        sha = sha_of.get(int(b["source_file_id"] or 0), "")
        m = _meta(b)
        d = decided.get(sha) or {}
        out.append({"id": int(b["id"]), "title": b["title"], "format": m.get("format"),
                    "source": _source_value(conn, int(b["id"])), "broken": bool(b["broken_original"]), "problem": _problem(conn, b),
                    "accepted": d.get("accepted"), "changes": changes.get(sha, 0), **counts(conn, int(b["id"]))})
    return out


def _regions(conn: sqlite3.Connection, parent_id: int) -> list[dict[str, Any]]:
    return [{"id": int(r["id"]), "key": r["item_key"].rsplit("#", 1)[-1], "box": [r["bbox_x"], r["bbox_y"], r["bbox_w"], r["bbox_h"]],
             "hidden": bool(r["hidden"]), "reason": r["hidden_reason"]}
            for r in conn.execute("SELECT id, item_key, bbox_x, bbox_y, bbox_w, bbox_h, hidden, hidden_reason FROM items "
                                  "WHERE parent_id = ? AND kind = 'page_region' AND hidden_reason IS NOT 'gone' "
                                  "AND bbox_w IS NOT NULL ORDER BY item_key", (parent_id,))]


def _decision_of(conn: sqlite3.Connection, sha: str, row: sqlite3.Row) -> dict[str, Any]:
    d = books.decision(conn, books.REVIEW, books.review_target(sha, row))
    return {k: v for k, v in d.items() if k in ("mode", "boxes", "drop")}


def book_review(conn: sqlite3.Connection, book_id: int) -> dict[str, Any]:
    book = _book(conn, book_id)
    sha = spreads._sha(conn, book)  # noqa: SLF001
    bm = _meta(book)
    pages = []
    for p in conn.execute("SELECT * FROM items WHERE parent_id = ? AND kind = 'book_page' AND hidden_reason IS NOT 'gone' "
                          "ORDER BY page_no", (book_id,)).fetchall():
        m = _meta(p)
        pages.append({"id": int(p["id"]), "n": p["page_no"], "w": p["width"], "h": p["height"], "class": m.get("class"),
                      "hidden": bool(p["hidden"]), "reason": p["hidden_reason"], "spread": m.get("spread"),
                      "sketch_sheet": bool((m.get("seg") or {}).get("sketch_sheet")),
                      "decision": _decision_of(conn, sha, p), "regions": _regions(conn, int(p["id"]))})
    sp_rows = []
    for s in conn.execute("SELECT * FROM items WHERE parent_id = ? AND kind = 'spread' ORDER BY page_no", (book_id,)).fetchall():
        m = _meta(s)
        if "left" not in m or "right" not in m:
            continue
        sp_rows.append({"id": int(s["id"]), "key": s["item_key"], "left": int(m["left"]["n"]), "right": int(m["right"]["n"]),
                        "w": s["width"], "h": s["height"], "hidden": bool(s["hidden"]), "reason": s["hidden_reason"],
                        "decision": _decision_of(conn, sha, s) if s["hidden_reason"] != books.GONE else {},
                        "regions": _regions(conn, int(s["id"])) if s["hidden_reason"] != books.GONE else []})
    pairs = {}
    for r in conn.execute("SELECT target, decision_json FROM review_overrides WHERE scope = ? AND target LIKE ?",
                          (spreads.PAIR, sha + ":%")):
        lr = str(r["target"]).split(":", 1)[1]
        pairs[lr] = json.loads(r["decision_json"]).get("join")
    possible = [{"left": int(x[0]), "right": int(x[1]), "score": float(x[2])}
                for x in (bm.get("spreads") or {}).get("possible") or [] if len(x) >= 3]
    evo = _possible_stages(conn, bm)
    pending = int(conn.execute(
        "SELECT count(*) FROM jobs j JOIN items i ON i.id = j.item_id WHERE i.source_file_id = ? "
        "AND j.status IN ('queued', 'running')", (book["source_file_id"],)).fetchone()[0])
    due = _due(conn, book)
    return {"id": book_id, "title": book["title"], "format": bm.get("format"),
            "source": _source_value(conn, book_id), "problem": _problem(conn, book),
            "decision": books.decision(conn, books.REVIEW_BOOK, sha),
            "counts": counts(conn, book_id), "pages": pages, "spreads": sp_rows, "pairs": pairs,
            "possible": possible, "evolution": evo, "groups": _manual_groups(conn, book), "pending": pending, "due": due, "needs_update": bool(pending or due)}


def _due(conn: sqlite3.Connection, book: sqlite3.Row) -> int:
    """Work an update would do for this book (stages missing or outdated on its items, a
    decision just made or new pictures drawn): the review screen offers "Process now"."""
    n = 0
    for st in jobs.load_stages().values():  # exactly what the planner would queue (no failed job again)
        n += int(conn.execute(
            f"SELECT count(*) FROM items i LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = :stage "  # noqa: S608
            f"LEFT JOIN jobs j ON j.item_id = i.id AND j.stage = :stage "
            f"WHERE i.source_file_id = :sf AND {jobs.due_where(st)}",
            {"stage": st.name, "ver": st.version, "sf": book["source_file_id"]}).fetchone()[0])
    return n


# ------------------------------------------------------------------ decisions


def _store(conn: sqlite3.Connection, scope: str, target: str, d: dict[str, Any]) -> None:
    if not d:
        conn.execute("DELETE FROM review_overrides WHERE scope = ? AND target = ?", (scope, target))
        return
    conn.execute("INSERT INTO review_overrides (scope, target, decision_json, updated_at) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT (scope, target) DO UPDATE SET decision_json = excluded.decision_json, "
                 "updated_at = excluded.updated_at", (scope, target, json.dumps(d, ensure_ascii=False), db.now()))


def _after(conn: sqlite3.Connection, book: sqlite3.Row) -> None:
    """The book's pictures changed: credits, design stages and DPI look again."""
    for stage in ("evolution", "credits", "dpi"):
        books.forget_stage(conn, int(book["id"]), stage)


def decide_item(conn: sqlite3.Connection, item_id: int, mode: str | None = None, boxes: list[Any] | None = None,
                drop: list[Any] | None = None) -> None:
    """The user's decision on one page or spread; empty values reset it to automatic."""
    item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if item is None or item["kind"] not in ("book_page", "spread"):
        raise LookupError("No such page or spread.")
    if item["hidden_reason"] == books.GONE:
        raise ValueError("This page is no longer in its book.")
    if mode is not None and mode not in MODES:
        raise ValueError("Unknown choice for the page.")
    book = _book(conn, int(item["parent_id"]))
    target = books.review_target(spreads._sha(conn, book), item)  # noqa: SLF001
    if target is None:
        raise ValueError("This page has no page number.")
    d: dict[str, Any] = {}
    if mode:
        d["mode"] = mode
    if boxes:
        d["boxes"] = books._boxes(boxes)  # noqa: SLF001
        if not d["boxes"]:
            raise ValueError("Every box must be at least 1 % of the page on each side.")
    if drop:
        d["drop"] = books._boxes(drop)  # noqa: SLF001
    was = books.decision(conn, books.REVIEW, target).get("mode")
    _store(conn, books.REVIEW, target, d)
    now = db.now()
    if item["kind"] == "book_page" and "skip" in (was, mode) and was != mode:
        books.forget_stage(conn, int(book["id"]), "spreads")  # a skipped page pairs with nothing
    books.apply_review(conn, item_id, now)
    key = _meta(item).get("spread")
    if item["kind"] == "book_page" and key:  # its pictures are pieces of its spread's
        sp = conn.execute("SELECT id FROM items WHERE item_key = ?", (key,)).fetchone()
        if sp is not None:
            books.refresh_spread(conn, int(sp["id"]), now)
    _after(conn, book)


def apply_source(conn: sqlite3.Connection, book: sqlite3.Row, reference: bool | None) -> int:
    """Give the book and all its items the Source tag the user chose (None: leave them)."""
    if reference is None:
        return 0
    tx = taxonomy.source("books")
    want = taxonomy.value("Source", tx["reference"] if reference else tx["artbook"])
    other = taxonomy.value("Source", tx["artbook"] if reference else tx["reference"])
    tid = books._tag_id(conn, "Source", want)  # noqa: SLF001
    old = conn.execute("SELECT id FROM tags WHERE facet = 'Source' AND value_key = ?", (db.fold(other),)).fetchone()
    if old is None:
        return 0
    ids = "SELECT id FROM items WHERE source_file_id = ?"
    n = conn.execute(f"UPDATE OR IGNORE item_tags SET tag_id = ? WHERE origin = 'source' AND tag_id = ? "  # noqa: S608
                     f"AND item_id IN ({ids})", (tid, old["id"], book["source_file_id"])).rowcount
    conn.execute(f"DELETE FROM item_tags WHERE origin = 'source' AND tag_id = ? AND item_id IN ({ids})",  # noqa: S608
                 (old["id"], book["source_file_id"]))
    # artbook or reference book decides some zero-shot facets' scope
    jobs.forget(conn, [int(r[0]) for r in conn.execute(ids, (book["source_file_id"],))], "autotag")
    return n


def _auto_reference(conn: sqlite3.Connection, book: sqlite3.Row) -> bool | None:
    """The importer's guess from the title (the book's work meta)."""
    row = conn.execute("SELECT meta_json FROM works WHERE id = ?", (book["work_id"],)).fetchone() if book["work_id"] else None
    ref = json.loads(row[0] or "{}").get("reference") if row is not None else None
    return ref if isinstance(ref, bool) else None


def decide_book(conn: sqlite3.Connection, book_id: int, **change: Any) -> dict[str, Any]:
    """Change the book's decision: accepted (bool), reference (bool, None = automatic),
    text_pages (True: show them, False/None: automatic)."""
    book = _book(conn, book_id)
    sha = spreads._sha(conn, book)  # noqa: SLF001
    d = books.decision(conn, books.REVIEW_BOOK, sha)
    if "accepted" in change:
        if change["accepted"]:
            d["accepted"] = db.now()[:10]
        else:
            d.pop("accepted", None)
    if "reference" in change:
        if change["reference"] is None:
            d.pop("reference", None)
        else:
            d["reference"] = bool(change["reference"])
    text_changed = "text_pages" in change
    if text_changed:
        if change["text_pages"]:
            d["text_pages"] = "show"
        else:
            d.pop("text_pages", None)
    _store(conn, books.REVIEW_BOOK, sha, d)
    if "reference" in change:
        apply_source(conn, book, d.get("reference", _auto_reference(conn, book)))
    if text_changed:
        now = db.now()
        for row in conn.execute("SELECT id FROM items WHERE parent_id = ? AND kind = 'book_page' AND hidden_reason IS NOT 'gone'",
                                (book_id,)).fetchall():
            books.apply_review(conn, int(row["id"]), now)
        for row in conn.execute("SELECT id FROM items WHERE parent_id = ? AND kind = 'spread' AND hidden_reason IS NOT 'gone'",
                                (book_id,)).fetchall():  # a text page is no picture of its spread, unless shown
            books.apply_review(conn, int(row["id"]), now)
        _after(conn, book)
    return d


def decide_pair(conn: sqlite3.Connection, book_id: int, left: int, right: int, join: bool | None) -> None:
    _book(conn, book_id)  # an unknown book is a 404, not a bad request
    have = {int(r[0]) for r in conn.execute("SELECT page_no FROM items WHERE parent_id = ? AND kind = 'book_page' "
                                            "AND hidden_reason IS NOT ? AND page_no IN (?, ?)", (book_id, books.GONE, left, right))}
    if join and have != {left, right}:
        raise ValueError("The book has no such pages.")
    if join:  # a page joins one spread: the user's other join with it gives way
        sha = spreads._sha(conn, _book(conn, book_id))  # noqa: SLF001
        for n in (left, right):
            for r in conn.execute("SELECT target, decision_json FROM review_overrides WHERE scope = ? AND target LIKE ?",
                                  (spreads.PAIR, sha + ":%")).fetchall():
                lr = str(r["target"]).split(":", 1)[1]
                if lr != f"{left}-{right}" and str(n) in lr.split("-") and json.loads(r["decision_json"]).get("join"):
                    _store(conn, spreads.PAIR, str(r["target"]), {})
    spreads.decide(conn, book_id, left, right, join)


# ------------------------------------------------------------------ design stages

EVO = "item"  # review_overrides scope of "not related" decisions


def _evo_target(ka: str, kb: str) -> str:
    a, b = sorted((ka, kb))
    return f"evo:{a}|{b}"


def _picture(conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT i.id, i.item_key, i.kind, i.page_no, i.bbox_x, i.bbox_y, i.hidden_reason, p.page_no AS parent_page "
                       "FROM items i LEFT JOIN items p ON p.id = i.parent_id WHERE i.id = ?", (item_id,)).fetchone()
    if row is None or row["hidden_reason"] == books.GONE:
        return None
    n = row["page_no"] if row["page_no"] is not None else row["parent_page"]
    return {"id": int(row["id"]), "key": row["item_key"], "page": n, "kind": row["kind"],
            "pos": (row["bbox_y"] or 0.0, row["bbox_x"] or 0.0)}


def _possible_stages(conn: sqlite3.Connection, bm: dict[str, Any]) -> list[dict[str, Any]]:
    """The design-stage pairs to check, without the ones decided or already grouped by hand."""
    grouped = {int(r[0]) for r in conn.execute(
        "SELECT m.item_id FROM evolution_members m JOIN evolution_groups g ON g.id = m.group_id WHERE g.origin = 'manual'")}
    out, seen = [], set()
    for x in (bm.get("evolution") or {}).get("possible") or []:
        if len(x) < 3 or frozenset((int(x[0]), int(x[1]))) in seen:
            continue
        seen.add(frozenset((int(x[0]), int(x[1]))))
        a, b = _picture(conn, int(x[0])), _picture(conn, int(x[1]))
        if a is None or b is None or (a["id"] in grouped and b["id"] in grouped):
            continue
        if books.decision(conn, EVO, _evo_target(a["key"], b["key"])).get("related") is False:
            continue
        out.append({"a": a["id"], "b": b["id"], "a_page": a["page"], "b_page": b["page"], "score": round(float(x[2]), 2)})
    return out


def _manual_groups(conn: sqlite3.Connection, book: sqlite3.Row) -> list[list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    for r in conn.execute("SELECT m.group_id, m.item_id, m.stage FROM evolution_members m "
                          "JOIN evolution_groups g ON g.id = m.group_id JOIN items i ON i.id = m.item_id "
                          "WHERE g.origin = 'manual' AND i.source_file_id = ? ORDER BY m.group_id, m.ord",
                          (book["source_file_id"],)):
        out.setdefault(int(r["group_id"]), []).append({"id": int(r["item_id"]), "stage": r["stage"]})
    return list(out.values())


def _stage(item_id: int) -> str:
    """The picture's stage from its thumbnail (what the design-stages stage reads)."""
    try:
        with media.open_thumb(item_id) as im:
            rgb = np.asarray(im.convert("RGB"))
        return evolution.STAGES[evolution.stage_of(evolution.trim(rgb))[0]]
    except (OSError, ValueError):
        return evolution.STAGES[-1]


def decide_evolution(conn: sqlite3.Connection, book_id: int, a: int, b: int, related: bool) -> None:
    """Two pictures of the book are (not) the same design at different stages."""
    book = _book(conn, book_id)
    pics = [_picture(conn, a), _picture(conn, b)]
    if a == b or any(p is None for p in pics) or any(
            conn.execute("SELECT source_file_id FROM items WHERE id = ?", (p["id"],)).fetchone()[0] != book["source_file_id"]
            for p in pics if p):
        raise ValueError("Pick two pictures of this book.")
    pa, pb = pics[0], pics[1]
    assert pa is not None and pb is not None
    target = _evo_target(pa["key"], pb["key"])
    _store(conn, EVO, target, {"related": bool(related)})  # by item keys: in the backup, kept through re-runs
    if related:
        _group(conn, book, pa, pb)


def _group(conn: sqlite3.Connection, book: sqlite3.Row, pa: dict[str, Any], pb: dict[str, Any]) -> None:
    """Put two pictures into one manual design-stages group (joining groups they are in)."""
    a, b = pa["id"], pb["id"]
    now = db.now()
    rows = conn.execute("SELECT m.group_id FROM evolution_members m JOIN evolution_groups g ON g.id = m.group_id "
                        "WHERE g.origin = 'manual' AND m.item_id IN (?, ?) ORDER BY m.group_id", (a, b)).fetchall()
    gids = sorted({int(r[0]) for r in rows})
    if gids:
        gid = gids[0]
        for other in gids[1:]:  # the two were in different groups: one group now
            conn.execute("UPDATE OR IGNORE evolution_members SET group_id = ? WHERE group_id = ?", (gid, other))
            conn.execute("DELETE FROM evolution_groups WHERE id = ?", (other,))
    else:
        gid = int(conn.execute("INSERT INTO evolution_groups (name, work_id, origin, created_at) VALUES (NULL, ?, 'manual', ?)",
                               (book["work_id"], now)).lastrowid or 0)
    have = {int(r[0]): r[1] for r in conn.execute("SELECT item_id, stage FROM evolution_members WHERE group_id = ?", (gid,))}
    for p in (pa, pb):
        if p["id"] not in have:
            have[p["id"]] = _stage(p["id"])
    info = {p["id"]: p for p in (pa, pb)}
    for iid in have:
        if iid not in info:
            q = _picture(conn, iid)
            info[iid] = q or {"page": None, "pos": (0.0, 0.0)}
    order = sorted(have, key=lambda i: (evolution.STAGES.index(have[i]) if have[i] in evolution.STAGES else 9,
                                        info[i]["page"] or 0, info[i]["pos"]))
    conn.execute("DELETE FROM evolution_members WHERE group_id = ?", (gid,))
    for k, iid in enumerate(order):
        conn.execute("INSERT INTO evolution_members (group_id, item_id, ord, stage) VALUES (?, ?, ?, ?)",
                     (gid, iid, k, have[iid]))
        books.set_auto_tag(conn, iid, ("Stage", have[iid]), True, "review", now)
        conn.execute("UPDATE item_tags SET model = 'review' WHERE item_id = ? AND origin = 'auto' AND tag_id = ?",
                     (iid, books._tag_id(conn, "Stage", taxonomy.value("Stage", have[iid]))))  # noqa: SLF001  ours now: re-runs keep it
    books.forget_stage(conn, int(book["id"]), "evolution")  # its automatic groups leave these out now


def _groups_back(conn: sqlite3.Connection) -> None:
    """"Same design" decisions whose group is missing (a restored backup, items imported
    again) get their manual group back."""
    keys = {r[0]: int(r[1]) for r in conn.execute(
        "SELECT item_key, id FROM items WHERE kind IN ('book_page', 'page_region', 'spread') AND hidden_reason IS NOT 'gone'")}
    for r in conn.execute("SELECT target, decision_json FROM review_overrides WHERE scope = ? AND target LIKE 'evo:%'",
                          (EVO,)).fetchall():
        if not json.loads(r["decision_json"]).get("related"):
            continue
        ka, _, kb = str(r["target"])[4:].partition("|")
        if ka not in keys or kb not in keys:
            continue
        a, b = keys[ka], keys[kb]
        together = conn.execute(
            "SELECT 1 FROM evolution_members x JOIN evolution_members y ON y.group_id = x.group_id "
            "JOIN evolution_groups g ON g.id = x.group_id WHERE g.origin = 'manual' AND x.item_id = ? AND y.item_id = ?",
            (a, b)).fetchone()
        pa, pb = _picture(conn, a), _picture(conn, b)
        book = conn.execute("SELECT b.* FROM items i JOIN items b ON b.source_file_id = i.source_file_id AND b.kind = 'book' "
                            "WHERE i.id = ?", (a,)).fetchone()
        if not together and pa and pb and book is not None:
            _group(conn, book, pa, pb)


def sweep(conn: sqlite3.Connection) -> None:
    """Keep the user's Artbook / Book (reference) choice after a book is imported again,
    and the design-stages groups they made."""
    rows = conn.execute("SELECT target, decision_json FROM review_overrides WHERE scope = ?", (books.REVIEW_BOOK,)).fetchall()
    chosen = {str(r["target"]): json.loads(r["decision_json"]).get("reference") for r in rows}
    chosen = {k: v for k, v in chosen.items() if isinstance(v, bool)}
    with db.transaction(conn):
        if chosen:
            for b in conn.execute("SELECT i.*, sf.sha256 FROM items i JOIN source_files sf ON sf.id = i.source_file_id "
                                  "WHERE i.kind = 'book'").fetchall():
                if b["sha256"] in chosen:
                    apply_source(conn, b, chosen[b["sha256"]])
        _groups_back(conn)


def reapply(conn: sqlite3.Connection, shas: set[str]) -> None:
    """Make the books with these SHA-256s follow their decisions again (after a restore
    replaced ``review_overrides``)."""
    now = db.now()
    for b in conn.execute("SELECT i.*, sf.sha256 FROM items i JOIN source_files sf ON sf.id = i.source_file_id "
                          "WHERE i.kind = 'book'").fetchall():
        if b["sha256"] not in shas:
            continue
        ref = books.decision(conn, books.REVIEW_BOOK, b["sha256"]).get("reference")
        apply_source(conn, b, ref if isinstance(ref, bool) else _auto_reference(conn, b))
        for row in conn.execute("SELECT id FROM items WHERE parent_id = ? AND kind = 'book_page' AND hidden_reason IS NOT ?",
                                (b["id"], books.GONE)).fetchall():
            books.apply_review(conn, int(row["id"]), now)
        for row in conn.execute("SELECT id FROM items WHERE parent_id = ? AND kind = 'spread' AND hidden_reason IS NOT ?",
                                (b["id"], books.GONE)).fetchall():
            books.apply_review(conn, int(row["id"]), now)
        books.forget_stage(conn, int(b["id"]), "spreads")  # join / keep-apart decisions may differ
        _after(conn, b)
    _groups_back(conn)


def overridden_books(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]).split(":", 1)[0] for r in conn.execute(
        "SELECT target FROM review_overrides WHERE scope IN (?, ?, ?)", (books.REVIEW_BOOK, books.REVIEW, spreads.PAIR))}


jobs.register_sweep(sweep)
