"""The local HTTP API: FastAPI on 127.0.0.1 only.

Endpoints (all JSON unless noted; the web interface in app/web is the only client):

- ``GET  /api/health``                     app, schema, which library this is and how it is
- ``GET  /api/counts``                     pictures, books, films, series and games: the status bar's line
- ``GET  /api/items``                      the grid: filters, text search (words + meaning), find similar (like=), colour, sort, paging
- ``GET  /api/facets``                     facet values with counts under the same filters
- ``GET  /api/works``                      a catalogue shelf: books, films, games or folders, with covers and counts
- ``GET  /api/works/{id}``                 one work's header: title, credits, counts, cover, sections
- ``GET  /api/folders/{name}``             a folder's header (a Folder or Collection tag as a work)
- ``GET  /api/search/state``               search by meaning: on, loading, idle, missing (not downloaded) or off
- ``POST /api/search/image``               a dropped or pasted picture: its token for like=
- ``POST /api/search/release-gpu``         free the GPU of the text encoder (the descriptions need it)
- ``GET  /api/search/image/{token}``       that picture's small preview
- ``GET  /api/items/{id}``                 detail: tags, work, credits, texts, palette, file
- ``GET  /api/items/{id}/thumb``           thumbnail file (cached for good: the URL carries a version)
- ``GET  /api/items/{id}/original``        the original (HTTP Range, so videos can seek)
- ``POST /api/items/{id}/reveal``          Show in Explorer
- ``POST /api/items/{id}/tags``            add, remove or restore one tag on a picture
- ``POST /api/tags/bulk``                  the same on many pictures: ids, or every result of a filter
- ``POST /api/tags/undo``                  undo the newest tag change
- ``GET  /api/tags/values``                values for the add box, most used first
- ``GET  /api/tags/facets``                the groups a user may tag with
- ``GET  /api/lists``                      the user's lists and Favourites with counts and covers
- ``POST /api/lists``                      make a list (name, colour, pictures)
- ``PATCH /api/lists/{id}``                rename or recolour; ``DELETE`` deletes it (its pictures stay)
- ``POST /api/lists/order``                the lists' order
- ``POST /api/lists/{id|fav}/items``       add, remove, toggle, move to top or bottom; ``POST /api/favorites`` too
- ``POST /api/lists/membership``           how many of these pictures each list holds (the picker)
- ``POST /api/lists/undo``                 undo the newest list change
- ``POST /api/update``                     import + process new files in the background
- ``/api/add``, ``/api/watch``, ``GET /api/folders``  files added by hand, the watched folders and the
  app's folder chooser (``server_add``)
- ``/api/guide``                           the page Getting started: sample pictures and downloads (``server_guide``)
- ``GET  /api/books``                      books for the review screen: counts, decisions
- ``GET  /api/books/{id}/review``          one book's pages, spreads and pictures with the decisions
- ``POST /api/books/{id}/review``          the book's decision (accepted, reference, text pages)
- ``POST /api/books/{id}/pair``            join or keep apart two facing pages
- ``POST /api/books/{id}/evolution``       two pictures are (not) the same design at different stages
- ``POST /api/review/items/{id}``          a page's or spread's decision (page only, skip, boxes, drop)
- ``GET  /api/progress``                   that run, the processing queue and the descriptions
- ``POST /api/descriptions/pause``         the user's pause of the descriptions (their pictures stay queued)
- ``POST /api/descriptions/resume``        end it; the app's background run goes on
- ``GET  /api/stats``                      counts per source, disk per folder, queue
- ``POST /api/shutdown``                   stop the server (vl stop, vl smoke)

Safety: the server answers only to Host 127.0.0.1/localhost (no DNS rebinding), every
POST needs the ``X-Visual-Library: 1`` header (a page on another site cannot send it
without a CORS preflight, which is never allowed), and nothing stores an absolute path.
Filter semantics: values of one facet are OR-ed, different facets are AND-ed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Path as PathParam, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from . import (__version__, autotag, child, config, copyinfo, db, dbcheck, describe, dups, importer, inbox, jobs, log, opening, pages,
               parts, paths, review, server_add, server_copy, server_guide, server_library, taxonomy, thumbpack, vectors, viewable,
               watchedit)
from . import lists as listedit
from . import tags as tagedit
from .stages import captions as captions_stage, evolution as evolution_stage, media, quality as quality_stage
from .trouble import plain, told

API = "/api"
HEADER = "x-visual-library"
MAX_LIMIT = 500
GRID_KINDS = ("image", "video", "book_page", "spread", "page_region", "video_frame")  # never the book roots
COLOR_DE = 25.0  # a palette colour within this Lab distance of a wanted colour matches it
# the colour popover's closeness: near=loose|close|exact; close is COLOR_DE
COLOR_NEAR = {"loose": 35.0, "close": COLOR_DE, "exact": 15.0}
COLOR_MIN_WEIGHT = 0.05  # ... if it covers at least 5 % of the picture
STATS_TTL = 60.0  # seconds; walking the folders for disk use is slow
STOP_WAIT_S = 30.0  # how long a closing server waits for its import/ingest child to stop
START_WAIT_S = 180.0  # how long a second start waits for the first one (the first from a stick takes a minute or two)
# The app's background description run
DESCRIBE_TICK_S = 2.0  # the supervisor looks this often whether to start, or stop, its run
DESCRIBE_CHECK_S = 60.0  # with nothing to describe, it counts again this often (pictures added meanwhile)
DESCRIBE_STOP_WAIT_S = 25.0  # a closing app waits this long for its description run to stop
DESCRIBE_RETRY_S = {"disk": 600.0, "busy": 10.0, "error": 300.0, "done": 5.0, "idle": 600.0, "model": 600.0}
DESCRIBE_MODEL_RETRY_MAX_S = 6 * 3600.0  # a broken model is tried again after 10 min, 20, 40, ... at most 6 h
MAX_ID = 2**62  # SQLite INTEGER range; larger numbers are refused, not a 500
MAX_OFFSET = 10**9
RRF_K = 60  # reciprocal rank fusion: score = sum of 1 / (RRF_K + rank) over the word and meaning lists
# ranking by words and meaning: bm25 is negative, larger in size is
# better, so a factor under 1 ranks a match lower. Body text of a page (and its OCR) counts less than
# titles, captions, credits and tags; a match only by the last word's prefix ("dragon" in
# "dragonfly") less than the whole word; very wide or tall strips (a row of tiny frames) less in
# both lists. Measured: words +1 to +7 ms (one letter +45 ms of 200).
PAGE_TEXT_WEIGHT = 0.3
# Tags are found by the words too (texts of kind 'tags'): the user's tags count like a
# title, the automatic ones (a source's labels, zero-shot guesses that may be wrong) less.
AUTO_TAG_WEIGHT = 0.5
# The descriptions written by the captioning model may be wrong like the
# automatic tags: they count as much (below titles and the user's tags, above page text).
VLM_WEIGHT = 0.5
PREFIX_WEIGHT = 0.5
STRIP_WEIGHT = 0.5
STRIP_RATIO = 4  # a strip: one side over 4 times the other
SEM_CACHE = 32  # meaning results remembered per (query, filters, index): the grid and the facets ask alike ...
SEM_TTL = 60.0  # ... for this many seconds (the filters, hidden pictures included, apply on every request)
PRIME = 4294967291  # largest prime below 2^32: the random order is a permutation of ids modulo it
LOG = log.get("vislib.server")
for _t, _e in (("text/javascript", ".js"), ("text/javascript", ".mjs"), ("text/css", ".css"),
               ("image/svg+xml", ".svg"), ("application/json", ".json"), ("font/woff2", ".woff2"),
               ("text/html", ".html"), ("image/png", ".png"), ("image/x-icon", ".ico")):
    mimetypes.add_type(_t, _e)  # not from the Windows registry, which may say text/plain for .js
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("application/epub+zip", ".epub")
mimetypes.add_type("application/vnd.comicbook+zip", ".cbz")
mimetypes.add_type("application/vnd.comicbook-rar", ".cbr")


def web_dist() -> Path:
    return paths.code_root() / "app" / "web" / "dist"


def server_state_file() -> Path:
    return paths.data_dir() / "server.json"


# ------------------------------------------------------------------ database

def _no_database(e: db.DatabaseError) -> HTTPException:
    return HTTPException(503, f"The library's database cannot be opened: {e}." if opening.folder_there() else opening.GONE)


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    """One short read-only connection per request (WAL: readers never block the importer)."""
    try:
        c = db.connect(readonly=True)
    except db.DatabaseError as e:
        raise _no_database(e) from e
    try:
        yield c
    finally:
        c.close()


@contextmanager
def _write() -> Iterator[sqlite3.Connection]:
    """One short writing connection for a user's decision (the review screen)."""
    try:
        c = db.open_db()
    except db.DatabaseError as e:
        raise _no_database(e) from e
    try:
        with db.transaction(c):
            yield c
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    finally:
        c.close()


class BookDecision(BaseModel):
    accepted: bool | None = None
    reference: bool | None = None
    reference_auto: bool = False  # true: back to the title's guess
    text_pages: bool | None = None


class PairDecision(BaseModel):
    left: int
    right: int
    join: bool | None = None


class EvolutionDecision(BaseModel):
    a: int
    b: int
    related: bool


class TagChange(BaseModel):
    facet: str = Field(max_length=200)
    value: str = Field(max_length=500)
    action: str = "add"  # add | remove | restore


class BulkTagChange(TagChange):
    ids: list[int] | None = Field(None, max_length=tagedit.MAX_IDS)
    filter: str | None = Field(None, max_length=20_000)  # the grid's query string: every result of it
    expect: int | None = None  # with filter: the count the user confirmed


class TagUndo(BaseModel):
    change: str | None = Field(None, max_length=64)


# ---- own lists and Favourites

class ListNew(BaseModel):
    name: str = Field(max_length=listedit.MAX_INPUT)
    color: str | None = Field(None, max_length=8)
    ids: list[int] | None = Field(None, max_length=listedit.MAX_IDS)


class ListEdit(BaseModel):
    name: str | None = Field(None, max_length=listedit.MAX_INPUT)
    color: str | None = Field(None, max_length=8)


class ListOrder(BaseModel):
    ids: list[int] = Field(max_length=10_000)
    moved: int | None = None  # the list the user moved (named in the message)


class ListItems(BaseModel):
    action: str = "add"  # add | remove | toggle | top | bottom
    ids: list[int] = Field(max_length=listedit.MAX_IDS)


class ListIds(BaseModel):
    ids: list[int] = Field(max_length=listedit.MAX_IDS)


@contextmanager
def _list_writer() -> Iterator[sqlite3.Connection]:
    """A writing connection for list changes (they make their own short transactions)."""
    try:
        c = db.open_db()
    except db.DatabaseError as e:
        raise _no_database(e) from e
    try:
        yield c
    except LookupError as e:
        raise HTTPException(404, str(e).strip("'\"")) from None
    except listedit.NameTaken as e:
        raise HTTPException(409, str(e)) from None
    except listedit.ListError as e:
        raise HTTPException(400, str(e)) from None
    except listedit.UndoError as e:
        raise HTTPException(409, str(e)) from None
    finally:
        c.close()


@contextmanager
def _tag_writer() -> Iterator[sqlite3.Connection]:
    """A writing connection for tag changes (they make their own short transactions)."""
    try:
        c = db.open_db()
    except db.DatabaseError as e:
        raise _no_database(e) from e
    try:
        yield c
    except LookupError as e:
        raise HTTPException(404, str(e).strip("'\"")) from None
    except tagedit.TagError as e:
        raise HTTPException(400, str(e)) from None
    except tagedit.UndoError as e:
        raise HTTPException(409, str(e)) from None
    finally:
        c.close()


def filter_ids(c: sqlite3.Connection, query: str) -> list[int]:
    """Every result of the grid's filters (its query string, as /api/items reads it)."""
    from urllib.parse import parse_qs  # noqa: PLC0415

    qs = parse_qs(query, keep_blank_values=False)

    def one(k: str, default: str = "") -> str:
        return (qs.get(k) or [default])[0]

    def flag(k: str) -> bool:
        return one(k).lower() in ("1", "true", "yes")

    work = one("work")
    if work and not (work.isdigit() and 1 <= int(work) <= MAX_ID):
        raise HTTPException(400, "work must be a picture group number")
    f = _filters(one("q"), qs.get("tag"), qs.get("source"), qs.get("kind"), int(work) if work else None,
                 qs.get("color"), flag("textpages"), flag("pages"), one("near", "close"), one("list"), one("batch"))
    with _snapshot(c):
        attach_like(c, f, one("like"))
        if one("meaning", "true").lower() not in ("0", "false", "no"):
            attach_semantic(c, f)
        pin(c, f)
        where, args = f.where()
        return [int(r[0]) for r in c.execute(f"SELECT i.id FROM items i WHERE {where} ORDER BY i.id", args)]  # noqa: S608


class ItemDecision(BaseModel):
    mode: str | None = None
    boxes: list[list[float]] | None = None
    drop: list[list[float]] | None = None


def _thumbs(c: sqlite3.Connection, ids: list[int]) -> dict[int, str | None]:
    out: dict[int, str | None] = {}
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        for r in c.execute(f"SELECT item_id, done_at FROM stage_versions WHERE stage = 'thumb' AND item_id IN "  # noqa: S608
                           f"({','.join('?' * len(part))})", part):
            out[int(r["item_id"])] = _thumb_url(int(r["item_id"]), r["done_at"])
    return out


def book_review(c: sqlite3.Connection, book_id: int) -> dict[str, Any]:
    try:
        d = review.book_review(c, book_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    ids = [p["id"] for p in d["pages"]] + [s["id"] for s in d["spreads"]] + \
        [r["id"] for x in d["pages"] + d["spreads"] for r in x["regions"]]
    th = _thumbs(c, ids)
    for x in d["pages"] + d["spreads"]:
        x["thumb"] = th.get(x["id"])
        x["image"] = f"{API}/items/{x['id']}/image"
        for r in x["regions"]:
            r["thumb"] = th.get(r["id"])
    return d


def book_cards(c: sqlite3.Connection, book_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Review rows' links to the catalogue: each book's work (its page) and the
    cover the Books shelf shows, from the cached shelf."""
    covers = {w["id"]: w.get("cover") for w in shelf_cached(c, "books")["works"]}
    out: dict[int, dict[str, Any]] = {b: {"work_id": None, "cover": None} for b in book_ids}
    for k in range(0, len(book_ids), 500):
        part = book_ids[k:k + 500]
        for r in c.execute(f"SELECT id, work_id FROM items WHERE kind = 'book' AND id IN ({','.join('?' * len(part))})",  # noqa: S608
                           part):
            if r["work_id"] is not None:
                out[int(r["id"])] = {"work_id": int(r["work_id"]), "cover": covers.get(int(r["work_id"]))}
    return out


def _rows(c: sqlite3.Connection, sql: str, args: list[Any] | tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in c.execute(sql, args)]


# ------------------------------------------------------------------ filters

class Filters:
    """The grid's filters as SQL over ``items i`` (shared by /items and /facets)."""

    def __init__(self, q: str = "", tags: list[str] | None = None, sources: list[str] | None = None,
                 kinds: list[str] | None = None, work: int | None = None, colors: list[str] | None = None,
                 text_pages: bool = False, pages: bool = False, near: str = "close", lst: str = "",
                 batch: str = "") -> None:
        self.q = (q or "").strip()
        # one of the user's lists: its id, or 0 for Favourites; None: the whole library
        self.list: int | None = None
        if lst:
            try:
                self.list = listedit.list_key(lst)
            except listedit.ListError as e:
                raise HTTPException(400, str(e)) from None
        self.text_pages = text_pages  # also the book pages hidden as text pages
        # a book's Pages mode: every page of the book, hidden ones too (split, text,
        # covered by a spread, empty), so the book can be read through; only removed ones stay out
        self.pages = pages
        self.fts = db.fts_query(self.q) if self.q else ""
        self.tags: dict[str, list[str]] = {}
        self.tag_labels: dict[tuple[str, str], str] = {}  # as the user wrote them
        for t in tags or []:
            facet, sep, val = t.partition(":")
            if not sep or not facet.strip() or not val.strip():
                raise HTTPException(400, f"tag filter {t!r} must look like Facet:Value")
            self.tags.setdefault(facet.strip(), []).append(db.fold(val.strip()))
            self.tag_labels[(facet.strip(), db.fold(val.strip()))] = val.strip()
        self.sources = [s for s in sources or [] if s]
        self.picked_kinds = [k for k in kinds or [] if k]
        self.kinds = ["book_page"] if pages else (self.picked_kinds or list(GRID_KINDS))
        bad = [k for k in self.kinds if k not in GRID_KINDS]
        if bad:
            raise HTTPException(400, f"unknown kind(s): {', '.join(bad)}")
        self.work = work
        self.colors = [_lab_of_hex(h) for h in (colors or [])[:3]]
        if near not in COLOR_NEAR:
            raise HTTPException(400, f"near={near!r} must be one of {', '.join(COLOR_NEAR)}")
        self.near = near
        self.color_de = COLOR_NEAR[near]
        # search by meaning: set by attach_semantic when the text encoder is ready:
        # the pictures that match the words by meaning, best first, over the whole library
        # (the other filters then pick from them, so every count agrees)
        self.semantic: list[int] | None = None
        self.semantic_state = ""  # "" (no words), on, loading, idle, off
        # find similar: the pictures nearest to an item or a dropped picture, best
        # first, over the whole library (set by attach_like); [] = it has no vector yet
        self.like: list[int] | None = None
        self.like_state = ""  # "" (no like=), on, none (the picture has no vector yet)
        # the items whose texts match the words, and those with a matching colour, worked out
        # once per request (pin): JSON id lists; None = not worked out (where() asks SQLite)
        self.word_ids: str | None = None
        self.color_ids: str | None = None
        if batch and not inbox.ID.fullmatch(batch):
            raise HTTPException(400, "batch must be the number of an add")
        self.batch = batch  # only what this add brought in
        self.batch_files: str | None = None  # its originals, worked out once per request too
        self.meaning_shown = 0  # how many of them the filters keep (counted by the relevance sort)

    def where(self, skip_facet: str | None = None, skip_source: bool = False,
              skip_kind: bool = False, skip_text: bool = False) -> tuple[str, list[Any]]:
        kinds = (["book_page"] if self.pages else list(GRID_KINDS)) if skip_kind else self.kinds
        if self.pages:
            shown = "i.hidden_reason IS NOT 'gone'"
        elif self.list is not None:  # a list shows what the user put in it, hidden pages too
            shown = listedit.SHOWN
        else:
            shown = "(i.hidden = 0 OR i.hidden_reason = 'text_page')" if self.text_pages else "i.hidden = 0"
        parts = [shown, f"i.kind IN ({','.join('?' * len(kinds))})"]
        args: list[Any] = list(kinds)
        if self.sources and not skip_source:
            parts.append(f"i.source_kind IN ({','.join('?' * len(self.sources))})")
            args += self.sources
        if self.list is not None:  # the user put them there: spread pieces too (no NOT_SPREAD_PIECE)
            if self.list == 0:
                parts.append("i.id IN (SELECT item_id FROM favorites)")
            else:
                parts.append("i.id IN (SELECT item_id FROM collection_items WHERE collection_id = ?)")
                args.append(self.list)
        if self.batch and self.batch_files is not None:
            parts.append("i.source_file_id IN (SELECT value FROM json_each(?))")
            args.append(self.batch_files)
        elif self.batch:
            parts.append(f"i.source_file_id IN ({BATCH_SQL})")
            args += inbox.provenance(self.batch)
        if self.work is not None:
            parts.append("i.work_id = ?")
            args.append(self.work)
            if not self.pages and self.list is None:  # a picture cut from a spread that is shown whole is that spread again
                parts.append(NOT_SPREAD_PIECE)
        for facet, values in self.tags.items():
            if facet == skip_facet:
                continue
            parts.append("i.id IN (SELECT ti.item_id FROM tag_index ti JOIN tags t ON t.id = ti.tag_id "
                         f"WHERE t.facet = ? AND t.value_key IN ({','.join('?' * len(values))}))")
            args += [facet, *values]
        if self.colors and self.color_ids is not None:
            parts.append("i.id IN (SELECT value FROM json_each(?))")
            args.append(self.color_ids)
        else:
            for lab in self.colors:
                sql, a = _color_sql(lab, self.color_de)
                parts.append(f"i.id IN ({sql})")
                args += a
        if self.like is not None:
            parts.append("i.id IN (SELECT value FROM json_each(?))")
            args.append(json.dumps(self.like))
        if not skip_text:
            sem = self.semantic or []
            if self.word_ids is not None:
                words, warg = "i.id IN (SELECT value FROM json_each(?))", self.word_ids
            else:
                words, warg = f"i.id IN ({WORDS_SQL})", self.fts
            meaning = "i.id IN (SELECT value FROM json_each(?))"
            if self.fts and sem:  # by its words or by its meaning
                parts.append(f"({words} OR {meaning})")
                args += [warg, json.dumps(sem)]
            elif self.fts:
                parts.append(words)
                args.append(warg)
            elif sem:
                parts.append(meaning)
                args.append(json.dumps(sem))
        return " AND ".join(parts), args


# A work's pictures without the pieces of a spread that is itself shown whole: the
# same artwork twice. Two kinds: a piece across the seam is a region of the spread (104 in
# the library), a piece away from the seam stays a region of its half page, which hides as
# 'spread' while the spread (item_key = the page's meta.spread) shows (1,117).
NOT_SPREAD_PIECE = ("(i.kind <> 'page_region' OR NOT EXISTS (SELECT 1 FROM items s WHERE s.id = i.parent_id "
                    "AND s.kind = 'spread' AND s.hidden = 0) AND NOT EXISTS (SELECT 1 FROM items p JOIN items s "
                    "ON s.item_key = json_extract(p.meta_json, '$.spread') WHERE p.id = i.parent_id "
                    "AND p.kind = 'book_page' AND p.hidden_reason = 'spread' AND s.kind = 'spread' AND s.hidden = 0))")

# a very wide or tall picture: a strip of tiny frames (ranked lower in searches by words and meaning)
STRIP_SQL = f"(i.width > {STRIP_RATIO} * i.height OR i.height > {STRIP_RATIO} * i.width)"

# the items whose texts match an FTS query (the covering index: the texts themselves are not read)
WORDS_SQL = ("SELECT t.item_id FROM texts_fts JOIN texts t INDEXED BY ix_texts_id_item ON t.id = texts_fts.rowid "
             "WHERE texts_fts MATCH ?")
BATCH_SQL = "SELECT id FROM source_files WHERE imported_from >= ? AND imported_from < ?"  # what one add brought in
COLOR_BOX = 1e-6  # the box around the colour ball: a little wider, so it never drops a match


def _color_sql(lab: tuple[float, float, float], de: float = COLOR_DE) -> tuple[str, list[Any]]:
    """The items with a palette colour within ``de`` of ``lab`` (weighing at least
    COLOR_MIN_WEIGHT). A box on the colour's stronger axis (ix_colors_b or ix_colors_a) finds
    the candidates, the exact ball decides. A unary plus keeps the planner off a column's index;
    near grey the box holds most colours, so it scans. (A missing index only makes it slower.)"""
    L, A, B = lab
    e = de + COLOR_BOX
    if max(abs(A), abs(B)) < e:
        pb, pa = "+", "+"
    elif abs(B) >= abs(A):
        pb, pa = "", "+"
    else:
        pb, pa = "+", ""
    sql = (f"SELECT c.item_id FROM colors c WHERE {pb}c.b BETWEEN ? AND ? AND {pa}c.a BETWEEN ? AND ? "
           "AND +c.l BETWEEN ? AND ? AND c.weight >= ? "
           "AND (c.l - ?) * (c.l - ?) + (c.a - ?) * (c.a - ?) + (c.b - ?) * (c.b - ?) <= ?")
    return sql, [B - e, B + e, A - e, A + e, L - e, L + e, COLOR_MIN_WEIGHT, L, L, A, A, B, B, de * de]


def pin(c: sqlite3.Connection, f: Filters, words: bool = True) -> None:
    """Work out the expensive sets once per request (every statement of the grid and the
    facets would otherwise run them again): the items matching the words and the colours."""
    if words and f.fts and f.word_ids is None:
        f.word_ids = json.dumps([int(r[0]) for r in c.execute(f"SELECT DISTINCT item_id FROM ({WORDS_SQL})",
                                                              (f.fts,))])
    if f.colors and f.color_ids is None:
        ids: set[int] | None = None
        for lab in f.colors:
            sql, a = _color_sql(lab, f.color_de)
            got = {int(r[0]) for r in c.execute(sql, a)}
            ids = got if ids is None else ids & got
        f.color_ids = json.dumps(sorted(ids or ()))
    if f.batch and f.batch_files is None:
        f.batch_files = json.dumps([int(r[0]) for r in c.execute(BATCH_SQL, inbox.provenance(f.batch))])


@contextmanager
def _snapshot(c: sqlite3.Connection) -> Iterator[None]:
    """One read snapshot for every statement of a request (counts, pages and facets agree
    even while an update writes)."""
    c.execute("BEGIN")
    try:
        yield
    except BaseException:
        if c.in_transaction:  # SQLite may have rolled back already (disk full, I/O error)
            c.execute("ROLLBACK")
        raise
    if c.in_transaction:
        c.execute("COMMIT")


def _lab_of_hex(h: str) -> tuple[float, float, float]:
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", h.strip())
    if not m:
        raise HTTPException(400, f"colour {h!r} must be a hex colour like #3A6EA5")
    import numpy as np  # noqa: PLC0415 - only colour searches need it

    v = int(m.group(1), 16)
    lab = media.lab_of(np.array([[v >> 16, (v >> 8) & 255, v & 255]], np.uint8))[0]
    return float(lab[0]), float(lab[1]), float(lab[2])


def _splitmix(x: int) -> int:
    x = (x + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    return x ^ (x >> 31)


def _shuffle_keys(seed: int) -> tuple[int, int]:
    """A multiplier (1..PRIME-1) and an XOR mask from the seed: each seed gives its own order
    (ids below 2^31 times a multiplier below 2^32 never overflow SQLite's 64-bit integers)."""
    h = _splitmix(seed)
    return 1 + h % (PRIME - 1), (h >> 32) & 0x7FFFFFFF


def _filters(q: str, tag: list[str] | None, source: list[str] | None, kind: list[str] | None,
             work: int | None, color: list[str] | None, textpages: bool = False, pages: bool = False,
             near: str = "close", lst: str = "", batch: str = "") -> Filters:
    return Filters(q, tag, source, kind, work, color, textpages, pages, near, lst, batch)


_SEM_LOCK = threading.Lock()
_SEM: dict[tuple[Any, ...], tuple[float, list[int]]] = {}


def _warm_vectors() -> None:
    try:
        c = db.connect(readonly=True)
        try:
            vectors.current(c)
        finally:
            c.close()
    except Exception as e:  # noqa: BLE001 - only a head start; the first search loads it otherwise
        LOG.warning("vectors did not preload: %r", e)


def attach_semantic(c: sqlite3.Connection, f: Filters) -> None:
    """Let the search words also match by meaning: the embedding
    model's text vector against every picture's vector, cut to the band of good matches
    measured against the best match in the whole library (vectors.band), so a narrow filter
    shows only pictures that really fit the words, and the facets count the same set. Until
    the text encoder is ready (it loads in the background on the first search) the words
    alone match and ``semantic_state`` says so."""
    if not f.fts:  # no word in it (punctuation only): nothing to match, by words or by meaning
        return
    try:
        idx = vectors.current(c)
        if not len(idx):  # nothing embedded yet: the encoder is not even loaded
            f.semantic_state = "missing" if vectors.text_state() == "missing" else "off"
            return
        vec, f.semantic_state = vectors.text_vector_now(f.q)
        if vec is None:
            return
        key = (str(paths.root()), f.q, idx.model, idx.stamp)
        now = time.monotonic()
        with _SEM_LOCK:
            hit = _SEM.get(key)
        if hit is not None and now - hit[0] < SEM_TTL:
            f.semantic = hit[1]
            return
        out = vectors.text_matches(c, vec)
    except Exception as e:  # noqa: BLE001 - out of GPU memory, a broken index: words alone still match
        LOG.warning("search by meaning failed for %r: %r", f.q, e)
        f.semantic_state, f.semantic = "off", None
        return
    with _SEM_LOCK:
        _SEM.pop(key, None)
        if len(_SEM) >= SEM_CACHE:
            _SEM.pop(next(iter(_SEM)))
        _SEM[key] = (now, out)
    f.semantic = out


# one name per source, as the sidebar's Source facet says it (books split there into Artbook and
# Reference book: a card says which through `origin`)
SOURCE_NAMES = {"films": "Film", "games": "Game", "folders": "Folder", "books": "Book"}
LIKE_RE = re.compile(r"(?:[1-9][0-9]{0,8}|img-[0-9a-f]{16})")
_LIKE: dict[tuple[Any, ...], tuple[float, list[int]]] = {}
MAX_DROP_BYTES = 60 * 1024 * 1024  # a dropped or pasted picture
MAX_DROP_PIXELS = 200_000_000


def drops_dir() -> Path:
    """Dropped and pasted pictures' vectors and small previews (cache: safe to delete)."""
    return paths.cache_dir() / "search"


def attach_like(c: sqlite3.Connection, f: Filters, like: str) -> None:
    """Find similar: ``like`` is an item id or the token of a dropped
    picture (POST /api/search/image). Its nearest pictures, computed once over the whole
    library and cached briefly, become a filter the others combine with."""
    if not like:
        return
    if not LIKE_RE.fullmatch(like):
        raise HTTPException(400, f"like={like!r} must be an item id or a dropped picture's token")
    idx = vectors.current(c)
    key = (str(paths.root()), like, idx.model, idx.stamp)
    now = time.monotonic()
    with _SEM_LOCK:
        hit = _LIKE.get(key)
    if hit is not None and now - hit[0] < SEM_TTL:
        f.like = hit[1]
        f.like_state = "on" if hit[1] else "missing" if vectors.missing() else "none"
        return
    if like.startswith("img-"):
        p = drops_dir() / f"{like}.npy"
        if not p.is_file() or _drop_model(drops_dir() / f"{like}.model") != vectors.model_name():
            raise HTTPException(404, "This picture search is no longer available: drop or paste the picture again.")
        import numpy as np  # noqa: PLC0415

        vec, item = np.load(p).astype(np.float32), None
    else:
        item = int(like)
        if c.execute("SELECT 1 FROM items WHERE id = ?", (item,)).fetchone() is None:
            raise HTTPException(404, "No such item.")
        vec = idx.vector(item)
    out = [] if vec is None else vectors.nearest(c, vec, exclude=item)
    f.like_state = "on" if vec is not None else "missing" if vectors.missing() else "none"
    with _SEM_LOCK:
        _LIKE.pop(key, None)
        if len(_LIKE) >= SEM_CACHE:
            _LIKE.pop(next(iter(_LIKE)))
        _LIKE[key] = (now, out)
    f.like = out


def drop_picture(data: bytes) -> str:
    """A dropped or pasted picture: its vector and a small preview go to the cache
    under a token made from its bytes (the same picture twice is one token)."""
    import io  # noqa: PLC0415

    import numpy as np  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415

    from .stages import embed  # noqa: PLC0415

    if not data:
        raise HTTPException(400, "No picture was received.")
    if len(data) > MAX_DROP_BYTES:
        raise HTTPException(413, "This picture is too large (over 60 MB).")
    if (why := vectors.missing()) is not None:
        raise HTTPException(503, why)
    token = "img-" + hashlib.sha256(data).hexdigest()[:16]
    out = drops_dir()
    if ((out / f"{token}.npy").is_file() and (out / f"{token}.jpg").is_file()
            and vectors.model_name() == _drop_model(out / f"{token}.model")):
        return token
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.width * probe.height > MAX_DROP_PIXELS:
                raise HTTPException(413, "This picture is too large (over 200 megapixels).")
        im = media._image(io.BytesIO(data), embed.DECODE_W)  # type: ignore[arg-type]  # noqa: SLF001
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - not a picture Pillow can read
        raise HTTPException(415, "This file is not a picture the library can read (JPEG, PNG, WebP, AVIF, HEIC, GIF, BMP, TIFF).") from None
    arr = embed.to_input(im)
    try:
        vec = vectors.image_vector(Image.fromarray(arr))
    except Exception as e:  # noqa: BLE001
        LOG.warning("picture search could not read the picture: %r", e)
        raise HTTPException(503, "The model that compares pictures could not start. Try again in a minute.") from None
    out.mkdir(parents=True, exist_ok=True)
    tmp = f".{threading.get_ident()}.tmp"  # each file whole or not at all; the vector last
    prev = Image.fromarray(arr)
    prev.thumbnail((240, 240))
    prev.save(out / f"{token}.jpg{tmp}", format="JPEG", quality=88)
    os.replace(out / f"{token}.jpg{tmp}", out / f"{token}.jpg")
    (out / f"{token}.model{tmp}").write_text(vectors.model_name(), encoding="utf-8")
    os.replace(out / f"{token}.model{tmp}", out / f"{token}.model")
    with open(out / f"{token}.npy{tmp}", "wb") as fh:
        np.save(fh, vec.astype(np.float16))
    os.replace(out / f"{token}.npy{tmp}", out / f"{token}.npy")
    return token


def _drop_model(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


# ------------------------------------------------------------------ item shapes

def _thumb_url(item_id: int, done_at: str | None) -> str | None:
    if not done_at:
        return None
    v = hashlib.sha1(done_at.encode("ascii", "replace")).hexdigest()[:10]
    return f"{API}/items/{item_id}/thumb?v={v}"


def _card(r: dict[str, Any]) -> dict[str, Any]:
    w, h = r.get("thumb_w") or r.get("width"), r.get("thumb_h") or r.get("height")
    return {"id": r["id"], "kind": r["kind"], "source": r["source_kind"], "title": r["title"],
            "w": w, "h": h, "thumb": _thumb_url(r["id"], r.get("thumb_done")), "color": r.get("hex"),
            "work": {"id": r["work_id"], "title": r["work_title"], "kind": r.get("work_kind")} if r.get("work_id") else None,
            "broken": bool(r.get("broken_original")), "missing": bool(r.get("source_missing")),
            "not_here": bool(r.get("source_missing")) and copyinfo.is_copy(),  # on a copy that is no loss
            "low": r.get("quality") == "low", "page": r.get("page_no"), "t": r.get("timestamp_s"),
            "hidden": r.get("hidden_reason") if r.get("hidden") else None,
            "size": _size(r), "origin": r.get("origin"), "folder": r.get("folder"),
            "fav": bool(r.get("fav")), "lists": _list_ids(r.get("lists"))}


def _list_ids(text: str | None) -> list[int]:
    return sorted(int(x) for x in str(text).split(",") if x.strip().isdigit()) if text else []


def _size(r: dict[str, Any]) -> list[int] | None:
    """The picture's size in source pixels, the size its quality is graded on: a book page rendered
    larger (or smaller) than its scan counts at the scan's size (meta.native, the long side)."""
    w, h = r.get("width"), r.get("height")
    if not w or not h or w <= 0 or h <= 0:
        return None
    native = r.get("native")
    if isinstance(native, int | float) and native > 0 and native != max(w, h):
        k = native / max(w, h)
        return [max(1, round(w * k)), max(1, round(h * k))]
    return [w, h]


CARD_HEAD = ("SELECT i.id, i.kind, i.source_kind, i.title, i.width, i.height, i.thumb_w, i.thumb_h, i.work_id, "
             "i.broken_original, i.source_missing, i.quality, i.page_no, i.timestamp_s, i.hidden, i.hidden_reason, "
             "w.title AS work_title, w.kind AS work_kind, sv.done_at AS thumb_done, c.hex, "
             "json_extract(i.meta_json, '$.native') AS native, "
             "(SELECT t.value FROM tag_index x JOIN tags t ON t.id = x.tag_id "
             "WHERE x.item_id = i.id AND t.facet = 'Source' LIMIT 1) AS origin, "
             # a folder picture's folder (the hover card and detail name it)
             "CASE WHEN i.source_kind = 'folders' THEN (SELECT t.value FROM tag_index x JOIN tags t ON t.id = x.tag_id "
             "WHERE x.item_id = i.id AND t.facet = 'Folder' LIMIT 1) END AS folder, "
             # the user's lists: a heart on the tile, "In: ..." on the hover card
             "EXISTS (SELECT 1 FROM favorites fv WHERE fv.item_id = i.id) AS fav, "
             "(SELECT group_concat(ci.collection_id) FROM collection_items ci WHERE ci.item_id = i.id) AS lists ")
CARD_JOINS = ("LEFT JOIN works w ON w.id = i.work_id "
              "LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = 'thumb' "
              "LEFT JOIN colors c ON c.item_id = i.id AND c.rank = 0 ")
CARD_SELECT = f"{CARD_HEAD}FROM items i {CARD_JOINS}"

# a book's pages share its date: they follow in page order, front to back, either way
# a book's pages and pictures share its created_at and file: front to back, each page before its pictures
SORTS = {"new": "i.created_at DESC, i.source_file_id DESC, coalesce(i.page_no, 0), i.id",
         "old": "i.created_at, i.source_file_id, coalesce(i.page_no, 0), i.id",
         "title": "i.title COLLATE NOCASE, coalesce(i.page_no, 0), i.id",
         # a work's own order: a book front to back, each page before the pictures cut
         # from it (top to bottom, left to right); films and series by time, episode by episode;
         # games by screen category, videos first
         "page": "coalesce(i.page_no, 0), i.kind = 'page_region', coalesce(i.bbox_y, 0), coalesce(i.bbox_x, 0), i.id",
         # stills with no episode come after the episodes (each still is its own file: nothing
         # else tells which episode they belong to)
         "time": ("json_extract(i.meta_json, '$.episode') IS NULL, coalesce(json_extract(i.meta_json, '$.episode'), ''), "
                  "coalesce(i.timestamp_s, 0), i.id"),
         "category": ("i.kind <> 'video', coalesce((SELECT min(t.value) FROM tag_index ti JOIN tags t ON t.id = ti.tag_id "
                      "WHERE ti.item_id = i.id AND t.facet = 'Screen category'), '~'), i.id")}
WORK_SORT = {"book": "page", "film": "time", "series": "time", "game": "category"}  # sort=work


def list_items(c: sqlite3.Connection, f: Filters, sort: str, seed: int, offset: int, limit: int) -> dict[str, Any]:
    if sort == "relevance" and (f.fts or f.semantic or f.like):
        return _by_relevance(c, f, offset, limit)
    if sort == "work":  # the work's own order, or the newest first outside a work
        kind = c.execute("SELECT kind FROM works WHERE id = ?", (f.work,)).fetchone() if f.work is not None else None
        sort = WORK_SORT.get(kind[0] if kind else "", "new")
    if sort == "list" and f.list is None:  # My order: only on a list's page
        sort = "new"
    where, args = f.where()
    total = int(c.execute(f"SELECT count(*) FROM items i WHERE {where}", args).fetchone()[0])  # noqa: S608
    if sort == "random":
        a, b = _shuffle_keys(seed)
        # (x | b) - (x & b) is x XOR b (SQLite has no XOR operator)
        order = f"((((i.id * ?) % {PRIME}) | ?) - (((i.id * ?) % {PRIME}) & ?)), i.id"
        oargs: list[Any] = [a, b, a, b]
    elif sort == "color" and f.colors:
        terms = []
        oargs = []
        for lab in f.colors:  # nearest palette colour, heavier colours count more
            terms.append("(SELECT min(((c.l - ?) * (c.l - ?) + (c.a - ?) * (c.a - ?) + (c.b - ?) * (c.b - ?)) "
                         "/ (0.2 + c.weight)) FROM colors c WHERE c.item_id = i.id)")
            oargs += [lab[0], lab[0], lab[1], lab[1], lab[2], lab[2]]
        order = " + ".join(terms) + ", i.id"
    elif sort == "list" and f.list == 0:  # Favourites: newest added first
        order = "(SELECT fv.added_at FROM favorites fv WHERE fv.item_id = i.id) DESC, i.id DESC"
        oargs = []
    elif sort == "list":  # My order: a new member first, Move to top / bottom
        order = ("(SELECT ci.position FROM collection_items ci WHERE ci.collection_id = ? AND ci.item_id = i.id), "
                 "(SELECT ci.added_at FROM collection_items ci WHERE ci.collection_id = ? AND ci.item_id = i.id) DESC, i.id")
        oargs = [f.list, f.list]
    else:
        order = SORTS.get(sort, SORTS["new"])
        oargs = []
    # the page's ids first (on the narrow ix_items_grid for the date and title sorts), then the
    # cards of those rows only, in one statement (one snapshot)
    rows = _rows(c, f"{CARD_HEAD}FROM (SELECT i.id AS pid FROM items i WHERE {where} ORDER BY {order} "  # noqa: S608
                    f"LIMIT ? OFFSET ?) p JOIN items i ON i.id = p.pid {CARD_JOINS}ORDER BY {order}",
                 [*args, *oargs, limit, offset, *oargs])
    nxt = offset + len(rows)
    return {"total": total, "offset": offset, "limit": limit, "next": nxt if nxt < total else None,
            "items": [_card(r) for r in rows]}


def _by_relevance(c: sqlite3.Connection, f: Filters, offset: int, limit: int) -> dict[str, Any]:
    """Best match first: reciprocal rank fusion of the word ranking (best BM25 over the
    item's texts) and the meaning ranking (cosine to the query's vector)."""
    score: dict[int, float] = {}
    if f.fts:  # FTS5 allows bm25 only in a direct MATCH query: the CTE
        # rows joined to fr match the words, so the words clause (and words OR meaning) holds;
        # ex: the texts that hold the last word whole (fts ends in a prefix star)
        tw, ta = f.where(skip_text=True)
        exact = f.fts[:-1] if f.fts.endswith("*") else f.fts
        for rank, (item_id,) in enumerate(c.execute(
                "WITH ff AS MATERIALIZED (SELECT rowid AS rid, bm25(texts_fts) AS s FROM texts_fts WHERE texts_fts MATCH ?), "
                "ex AS MATERIALIZED (SELECT rowid AS rid FROM texts_fts WHERE texts_fts MATCH ?), "
                "fr AS (SELECT t.item_id, min(ff.s * CASE WHEN t.kind IN ('page_text', 'ocr') THEN ? "
                "WHEN t.kind = 'tags' AND t.origin <> 'manual' THEN ? WHEN t.kind = 'vlm_caption' THEN ? ELSE 1.0 END "
                "* CASE WHEN ff.rid IN (SELECT rid FROM ex) THEN 1.0 ELSE ? END) AS rel "
                "FROM ff JOIN texts t ON t.id = ff.rid GROUP BY t.item_id) "
                f"SELECT i.id FROM items i JOIN fr ON fr.item_id = i.id WHERE {tw} "  # noqa: S608
                f"ORDER BY fr.rel * CASE WHEN {STRIP_SQL} THEN ? ELSE 1.0 END, i.id",
                [f.fts, exact, PAGE_TEXT_WEIGHT, AUTO_TAG_WEIGHT, VLM_WEIGHT, PREFIX_WEIGHT, *ta, STRIP_WEIGHT]), start=1):
            score[int(item_id)] = 1.0 / (RRF_K + rank)
    if f.semantic or f.like:
        pin(c, f)  # the passes below use the whole filter, words included
        where, args = f.where()
    if f.semantic:  # within the filters; a strip counts less (it ranks lower)
        ok = {int(r[0]): bool(r[1]) for r in c.execute(
            f"SELECT i.id, {STRIP_SQL} FROM items i WHERE {where} AND i.id IN (SELECT value FROM json_each(?))",  # noqa: S608
            [*args, json.dumps(f.semantic)])}
        f.meaning_shown = len(ok)
        for rank, item_id in enumerate((i for i in f.semantic if i in ok), start=1):
            score[item_id] = score.get(item_id, 0.0) + (STRIP_WEIGHT if ok[item_id] else 1.0) / (RRF_K + rank)
    if f.like:  # every result is among them: the nearest first, fused with the words if any
        ok = {int(r[0]) for r in c.execute(
            f"SELECT i.id FROM items i WHERE {where}", args)}  # noqa: S608
        if not (f.fts or f.semantic):
            score = {}
        for rank, item_id in enumerate((i for i in f.like if i in ok), start=1):
            score[item_id] = score.get(item_id, 0.0) + 1.0 / (RRF_K + rank)
        score = {i: s for i, s in score.items() if i in ok}
    order = sorted(score, key=lambda i: (-score[i], i))
    page = order[offset:offset + limit]
    rows = {r["id"]: r for r in _rows(c, f"{CARD_SELECT}WHERE i.id IN (SELECT value FROM json_each(?))",  # noqa: S608
                                      [json.dumps(page)])}
    nxt = offset + len(page)
    total = len(order)  # = the count under the same filters
    return {"total": total, "offset": offset, "limit": limit, "next": nxt if nxt < total else None,
            "items": [_card(rows[i]) for i in page if i in rows]}


def _tag_counts(c: sqlite3.Connection, where: str, args: list[Any], cond: str, extra: list[Any],
                broad: bool) -> list[sqlite3.Row]:
    """Count per tag over the items of ``where``, joined to the tags only for the result rows.
    A broad set (over half the items) is counted as all of tag_index minus the items outside it:
    exact, because every tag_index row names an existing item (ON DELETE CASCADE)."""
    if broad:
        sql = ("SELECT t.facet, t.value, t.value_key, x.n FROM (SELECT tag_id, sum(n) AS n FROM ("  # noqa: S608
               f"SELECT ti.tag_id, count(*) AS n FROM tag_index ti WHERE 1 {cond} GROUP BY ti.tag_id "
               "UNION ALL SELECT ti.tag_id, -count(*) FROM tag_index ti "
               f"WHERE ti.item_id IN (SELECT i.id FROM items i WHERE ({where}) IS NOT 1) {cond} GROUP BY ti.tag_id) "
               "GROUP BY tag_id HAVING sum(n) > 0) x "
               "JOIN tags t ON t.id = x.tag_id ORDER BY t.facet, x.n DESC, t.value")
        return c.execute(sql, [*extra, *args, *extra]).fetchall()
    sql = ("SELECT t.facet, t.value, t.value_key, x.n FROM (SELECT ti.tag_id, count(*) AS n FROM tag_index ti "  # noqa: S608
           f"WHERE ti.item_id IN (SELECT i.id FROM items i WHERE {where}) {cond} GROUP BY ti.tag_id) x "
           "JOIN tags t ON t.id = x.tag_id ORDER BY t.facet, x.n DESC, t.value")
    return c.execute(sql, [*args, *extra]).fetchall()


class FacetCache:
    """Facet results per filter, dropped whenever the database changes, in this process or
    another (the update runs in a child process): the generation is PRAGMA data_version on one
    long-lived read-only connection, which moves on every commit of any other connection. A
    reopened watcher starts a new epoch (its counter starts over). One computation per key at
    a time; results are kept as JSON text, so no caller can change a cached value."""

    MAX = 64

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._watch: sqlite3.Connection | None = None
        self._epoch = 0
        self._gen: tuple[int, int] | None = None
        self._data: OrderedDict[str, str] = OrderedDict()
        self._busy: dict[str, tuple[threading.Event, list[str]]] = {}  # a count under way: done, its result
        self._path: str | None = None
        self.in_tests = False  # tests use it only when they ask (an open watcher would hold their temp library)

    def generation(self) -> tuple[int, int]:
        with self._lock:
            try:
                p = str(db.db_path())
                if self._watch is not None and self._path != p:  # another library (tests)
                    self._close()
                if self._watch is None:
                    self._watch = db.connect(readonly=True, shared=True)
                    self._path = p
                    self._epoch += 1
                    self._data.clear()
                return self._epoch, int(self._watch.execute("PRAGMA data_version").fetchone()[0])
            except sqlite3.Error:
                self._close()
                raise

    def _close(self) -> None:
        if self._watch is not None:
            try:
                self._watch.close()
            finally:
                self._watch = None
                self._data.clear()

    def close(self) -> None:
        with self._lock:
            self._close()

    @staticmethod
    def key(f: Filters, per_facet: int) -> str:
        try:
            st = taxonomy.FILE.stat()
            tax = [st.st_mtime_ns, st.st_size]
        except OSError:
            tax = []
        return json.dumps([str(db.db_path()), tax, f.fts, sorted((k, sorted(v)) for k, v in f.tags.items()),
                           sorted([list(k), v] for k, v in f.tag_labels.items()), f.sources, f.picked_kinds,
                           f.work, f.colors, f.color_de, f.text_pages, f.semantic, f.like, per_facet, f.pages, f.list,
                           f.batch])

    def get(self, c: sqlite3.Connection, f: Filters, per_facet: int) -> dict[str, Any]:
        def compute() -> dict[str, Any]:
            pin(c, f)
            return facets(c, f, per_facet)

        return self.cached(c, self.key(f, per_facet), compute)

    def cached(self, c: sqlite3.Connection, k: str, compute: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """``compute()`` (run in one read snapshot of ``c``) once per key and generation: the
        facets, and the catalogue's shelves and work headers."""
        if paths.testing() and not self.in_tests:
            with _snapshot(c):
                return compute()
        while True:
            gen = self.generation()
            with self._lock:
                if self._gen is None or gen[0] != self._gen[0] or gen[1] > self._gen[1]:  # newer data (never older)
                    self._data.clear()
                    self._gen = gen
                hit = self._data.get(k)
                if hit is not None:
                    self._data.move_to_end(k)
                    return json.loads(hit)
                busy = self._busy.get(k)
                if busy is None:
                    mine: tuple[threading.Event, list[str]] = (threading.Event(), [])
                    self._busy[k] = mine
                    break
            if busy[0].wait(30) and busy[1]:  # the same facets were being counted: take that result
                return json.loads(busy[1][0])
        try:
            with _snapshot(c):
                r = compute()
            text = json.dumps(r)
            mine[1].append(text)
            with self._lock:
                if self._gen == gen:  # nothing was committed meanwhile
                    self._data[k] = text
                    while len(self._data) > self.MAX:
                        self._data.popitem(last=False)
            return r
        finally:
            with self._lock:
                self._busy.pop(k, None)
            mine[0].set()


FACETS = FacetCache()


def _warm_facets() -> None:
    """The first screen's facets, counted before the browser asks (a cache hit then)."""
    try:
        c = db.connect(readonly=True)
        try:
            FACETS.get(c, Filters(), 60)  # what the sidebar asks for
        finally:
            c.close()
    except Exception as e:  # noqa: BLE001 - only a head start
        LOG.warning("facets did not preload: %r", e)


def _warm_shelves() -> None:
    """The catalogue's shelves, beside the facets: a tab opens on a cache hit."""
    try:
        c = db.connect(readonly=True)
        try:
            for name in SHELVES:
                shelf_cached(c, name)
        finally:
            c.close()
    except Exception as e:  # noqa: BLE001 - only a head start
        LOG.warning("shelves did not preload: %r", e)


_AUTO: dict[str, Any] = {"gen": None, "pairs": frozenset()}
_AUTO_LOCK = threading.Lock()


def auto_values(c: sqlite3.Connection) -> frozenset[tuple[str, str]]:
    """(facet, value_key) of the auto-tag facets' values that were mostly added automatically
   : the sidebar marks them. Counted once per database change (about 0.1 s), on
    the caller's connection and snapshot."""
    use_cache = not paths.testing() or FACETS.in_tests
    gen = FACETS.generation() if use_cache else None
    with _AUTO_LOCK:
        if use_cache and _AUTO["gen"] == gen:
            return _AUTO["pairs"]
    try:
        names = list(autotag.load().facets)
    except (OSError, autotag.VocabError):
        names = []
    pairs: frozenset[tuple[str, str]] = frozenset()
    if names:
        pairs = frozenset((r[0], r[1]) for r in c.execute(
            "SELECT t.facet, t.value_key FROM item_tags it JOIN tags t ON t.id = it.tag_id "  # noqa: S608
            "JOIN tag_index ti ON ti.tag_id = it.tag_id AND ti.item_id = it.item_id "  # shown rows only
            f"WHERE it.tag_id IN (SELECT id FROM tags WHERE facet IN ({','.join('?' * len(names))})) AND it.tombstone = 0 "
            "GROUP BY it.tag_id HAVING 2 * sum(it.origin = 'auto') > count(*)", names))
    if use_cache:
        with _AUTO_LOCK:
            _AUTO.update(gen=gen, pairs=pairs)
    return pairs


def facets(c: sqlite3.Connection, f: Filters, per_facet: int) -> dict[str, Any]:
    """Facet values with counts. A facet with a selection is counted without its own
    selection (so its other values stay visible and can be added: OR within a facet)."""
    out: dict[str, list[dict[str, Any]]] = {}
    selected = {k: set(v) for k, v in f.tags.items()}
    passes = [None, *selected]  # one pass for every facet without a selection, one per selected facet
    everything = int(c.execute("SELECT count(*) FROM items").fetchone()[0])
    auto = auto_values(c)
    for skip in passes:
        where, args = f.where(skip_facet=skip)
        if skip is not None:  # this facet, counted without its own selection
            cond, extra = "AND ti.tag_id IN (SELECT id FROM tags WHERE facet = ?)", [skip]
        elif selected:  # every other facet, under all selections
            cond, extra = (f"AND ti.tag_id NOT IN (SELECT id FROM tags WHERE facet IN ({','.join('?' * len(selected))}))",
                           list(selected))
        else:
            cond, extra = "", []
        n = int(c.execute(f"SELECT count(*) FROM items i WHERE {where}", args).fetchone()[0])  # noqa: S608
        for r in _tag_counts(c, where, args, cond, extra, broad=2 * n > everything):
            vals = out.setdefault(r["facet"], [])
            vals.append({"value": r["value"], "count": r["n"],
                         "selected": r["value_key"] in selected.get(r["facet"], set()),
                         **({"auto": True} if (r["facet"], r["value_key"]) in auto else {})})
    for facet, keys in selected.items():  # a selection with no match stays listed, so it can be cleared
        have = {db.fold(v["value"]) for v in out.get(facet, [])}
        for key in sorted(keys - have):
            label = c.execute("SELECT value FROM tags WHERE facet = ? AND value_key = ? LIMIT 1",
                              (facet, key)).fetchone()
            out.setdefault(facet, []).insert(0, {"value": label["value"] if label else f.tag_labels.get((facet, key), key),
                                                 "count": 0, "selected": True, **({"auto": True} if (facet, key) in auto else {})})
    groups: dict[str, list[dict[str, Any]]] = {}
    tax_groups = taxonomy.load()["groups"]
    order = {g: n for n, g in enumerate(tax_groups)}
    # inside a group in taxonomy.yaml's order (Artist, Director, Developer, ...), not by name
    pos = {facet: k for listed in tax_groups.values() for k, facet in enumerate(listed or [])}
    for facet in sorted(out, key=lambda x: (order.get(taxonomy.group_of(x), 99), pos.get(x, 99), x)):
        vals = out[facet]
        shown = [v for v in vals if v["selected"]] + [v for v in vals if not v["selected"]][:per_facet]
        groups.setdefault(taxonomy.group_of(facet), []).append(
            {"facet": facet, "values": shown, "more": max(0, len(vals) - len(shown))})
    sw, sa = f.where(skip_source=True)  # OR within sources and kinds too: their other values stay listed
    src = _rows(c, f"SELECT i.source_kind AS value, count(*) AS count FROM items i WHERE {sw} "  # noqa: S608
                   "GROUP BY 1 ORDER BY 2 DESC", sa)
    for r in src:
        r["selected"] = r["value"] in f.sources
    src += [{"value": v, "count": 0, "selected": True} for v in f.sources if v not in {r["value"] for r in src}]
    kw, ka = f.where(skip_kind=True)
    kinds = _rows(c, f"SELECT i.kind AS value, count(*) AS count FROM items i WHERE {kw} "  # noqa: S608
                     "GROUP BY 1 ORDER BY 2 DESC", ka)
    for r in kinds:
        r["selected"] = r["value"] in f.picked_kinds
    kinds += [{"value": v, "count": 0, "selected": True} for v in f.picked_kinds
              if v not in {r["value"] for r in kinds}]
    tf = Filters(f.q, None, f.sources, f.picked_kinds, f.work, None, True, f.pages, f.near)
    tf.tags, tf.colors, tf.semantic, tf.like, tf.list = f.tags, f.colors, f.semantic, f.like, f.list
    tf.word_ids, tf.color_ids = f.word_ids, f.color_ids  # the same sets
    tf.batch, tf.batch_files = f.batch, f.batch_files
    tw, ta = tf.where()
    text_pages = int(c.execute(f"SELECT count(*) FROM items i WHERE {tw} AND i.hidden_reason = 'text_page'",  # noqa: S608
                               ta).fetchone()[0])
    where, args = f.where()
    if not f.pages and f.work is None and f.list is None:  # each work counted as its own page lists it (no spread pieces)
        where = f"{where} AND {NOT_SPREAD_PIECE}"
    works = _rows(c, f"SELECT w.id, w.title, w.kind, w.year, count(*) AS count FROM items i JOIN works w ON w.id = i.work_id "  # noqa: S608
                     f"WHERE {where} GROUP BY w.id ORDER BY count DESC, w.title LIMIT 300", args)
    return {"groups": [{"group": g, "facets": v} for g, v in groups.items()],
            "sources": src, "kinds": kinds, "works": works, "text_pages": text_pages}


# ------------------------------------------------------------------ catalogue

# shelf -> the kinds of works on it (folders are virtual works: the Collection and Folder tags)
SHELVES: dict[str, tuple[str, ...]] = {"books": ("book",), "films": ("film", "series"), "games": ("game",), "folders": ()}
# the credit a card shows, by kind of work (first role that has one)
CARD_CREDIT = {"film": ("director", "studio"), "series": ("creator", "studio", "director"), "game": ("developer", "studio")}
TITLE_SCREENS = ("Title", "Title screen", "Titles", "Main menu", "Start screen")  # screen categories a game's cover comes from
FOLDER_FACETS = ("Folder", "Collection")  # a folder's name is looked up in this order
NO_NAME = {"", "n/a", "na", "-", "unknown", "none"}  # placeholder credits (a film's director "N/A")
_TRAILING = re.compile(r"^(?P<title>.*\S)\s*\((?P<names>[^()]+)\)\s*$")
_NOT_NAMES = re.compile(r"\d|\b(?:season|edition|vol|volume|part|book|issue|series|collection)\b", re.IGNORECASE)


def split_title(title: str, meta: dict[str, Any]) -> tuple[str, str | None]:
    """A book's title without the trailing "(authors)" some file names carry, and the authors:
    from there, else from the file's own metadata ("Selby, Martin T.;" -> "Selby, Martin T.").
    "(Season Two)" or "(2nd Edition)" stay in the title."""
    m = _TRAILING.match(title)
    if m and not _NOT_NAMES.search(m["names"]):
        return m["title"].strip(" -"), m["names"].strip()
    fm = meta.get("file_metadata") if isinstance(meta.get("file_metadata"), dict) else {}
    raw = str((fm or {}).get("author") or "").strip()
    if not raw:
        return title, None
    names = re.sub(r"\s*[;,]\s*", ", ", raw).strip(" ,")
    return title, names or None


def _meta_of(text: str | None) -> dict[str, Any]:
    try:
        d = json.loads(text) if text else {}
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _covers(c: sqlite3.Connection, ids: list[int]) -> dict[int, dict[str, Any]]:
    """Cover pictures: their thumbnail and size, read for these ids only."""
    out: dict[int, dict[str, Any]] = {}
    if not ids:
        return out
    for r in c.execute("SELECT i.id, coalesce(i.thumb_w, i.width) AS w, coalesce(i.thumb_h, i.height) AS h, "
                       "sv.done_at FROM items i LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = 'thumb' "
                       "WHERE i.id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)):
        out[int(r["id"])] = {"id": int(r["id"]), "thumb": _thumb_url(int(r["id"]), r["done_at"]), "w": r["w"], "h": r["h"]}
    return out


def _shelf_works(c: sqlite3.Connection, name: str, only: int | None = None) -> list[dict[str, Any]]:
    """One shelf's works with their covers and counts: one grouped pass over the shelf's items
    (and small lookups for covers and credits). Cached per library generation (FACETS).
    ``only``: just that work's card (a work page's header, read in its own snapshot)."""
    kinds = SHELVES[name]
    marks = ",".join("?" * len(kinds))
    if only is None:
        wsel, wargs = f"w.kind IN ({marks})", list(kinds)
    else:
        wsel, wargs = f"w.kind IN ({marks}) AND w.id = ?", [*kinds, only]
    works = _rows(c, f"SELECT w.id, w.kind, w.title, w.year, w.series, w.meta_json, w.created_at FROM works w "  # noqa: S608
                     f"WHERE {wsel}", wargs)
    if not works:
        return []
    ids = [int(w["id"]) for w in works]
    inw = f"i.work_id IN (SELECT w.id FROM works w WHERE {wsel})"
    shown_kinds = ",".join("?" * len(GRID_KINDS))
    per: dict[int, dict[str, int]] = {i: {} for i in ids}
    for r in c.execute(f"SELECT i.work_id, i.kind, count(*) AS n FROM items i WHERE {inw} AND i.hidden = 0 "  # noqa: S608
                       f"AND i.kind IN ({shown_kinds}) GROUP BY 1, 2", [*wargs, *GRID_KINDS]):
        per.setdefault(int(r["work_id"]), {})[r["kind"]] = int(r["n"])
    cover: dict[int, int] = {}
    extra: dict[int, dict[str, int]] = {i: {} for i in ids}
    group: dict[int, str] = {}
    book_item: dict[int, int] = {}
    broken: set[int] = set()
    notes: dict[int, str] = {}  # why a book's pages cannot be shown
    if name == "books":
        for r in c.execute(f"SELECT i.work_id, count(*) AS n FROM items i WHERE {inw} AND i.kind = 'book_page' "  # noqa: S608
                           "AND i.hidden_reason IS NOT 'gone' GROUP BY 1", wargs):
            extra[int(r["work_id"])]["pages"] = int(r["n"])
        for r in c.execute(f"SELECT i.work_id, count(*) AS n FROM items i WHERE {inw} AND i.kind = 'page_region' "  # noqa: S608
                           "AND i.hidden = 0 AND NOT " + NOT_SPREAD_PIECE + " GROUP BY 1", wargs):
            extra[int(r["work_id"])]["spread_pieces"] = int(r["n"])
        # the cover: the first page with a thumbnail that is a picture (shown, split into its
        # pictures or shown as part of a spread), else (below) the first picture shown
        for r in c.execute(f"SELECT i.work_id, i.id, min(i.page_no) FROM items i JOIN stage_versions sv ON sv.item_id = i.id "  # noqa: S608
                           f"AND sv.stage = 'thumb' WHERE {inw} AND i.kind = 'book_page' AND coalesce(i.hidden_reason, '') "
                           "NOT IN ('gone', 'text_page', 'empty_page') GROUP BY i.work_id", wargs):
            cover[int(r["work_id"])] = int(r["id"])
        tx = taxonomy.source("books")
        reference = db.fold(taxonomy.value("Source", tx["reference"]))
        # Artbook or Reference book: the book's Source tag, the same one the Source facet counts
        for r in c.execute(f"SELECT i.work_id, i.id, i.broken_original, t.value_key, s.error, json_extract(i.meta_json, '$.pages_note') AS note "  # noqa: S608
                           f"FROM items i LEFT JOIN source_files s ON s.id = i.source_file_id LEFT JOIN tag_index ti ON ti.item_id = i.id "
                           f"AND ti.tag_id IN (SELECT id FROM tags WHERE facet = 'Source') LEFT JOIN tags t ON t.id = ti.tag_id "
                           f"WHERE {inw} AND i.kind = 'book'", wargs):
            book_item.setdefault(int(r["work_id"]), int(r["id"]))
            if r["broken_original"]:
                broken.add(int(r["work_id"]))
            why = r["error"] if r["broken_original"] else r["note"]
            if why:
                notes[int(r["work_id"])] = plain(why)
            if r["value_key"] is not None:
                group[int(r["work_id"])] = "reference" if r["value_key"] == reference else "artbook"
    elif name == "films":  # the still nearest the middle of the film's time range
        spans: dict[int, list[tuple[float, int]]] = {}
        for r in c.execute(f"SELECT i.work_id, i.id, i.timestamp_s FROM items i JOIN stage_versions sv ON sv.item_id = i.id "  # noqa: S608
                           f"AND sv.stage = 'thumb' WHERE {inw} AND i.hidden = 0 AND i.kind = 'image' "
                           "AND i.timestamp_s IS NOT NULL", wargs):
            spans.setdefault(int(r["work_id"]), []).append((float(r["timestamp_s"]), int(r["id"])))
        for wid, pts in spans.items():
            mid = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2
            cover[wid] = min(pts, key=lambda p: (abs(p[0] - mid), p[1]))[1]
    elif name == "games":  # a title screen if the game has one, by the name of its folder
        for r in c.execute(f"SELECT i.work_id, min(i.id) AS id FROM items i JOIN tag_index ti ON ti.item_id = i.id "  # noqa: S608
                           f"JOIN tags t ON t.id = ti.tag_id AND t.facet = 'Screen category' AND t.value_key IN ({','.join('?' * len(TITLE_SCREENS))}) "
                           f"JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = 'thumb' "
                           f"WHERE {inw} AND i.hidden = 0 AND i.kind = 'image' GROUP BY 1",
                           [*map(db.fold, TITLE_SCREENS), *wargs]):
            cover[int(r["work_id"])] = int(r["id"])
    # any other work: its first picture with a thumbnail (a still picture before a video)
    first: dict[int, int] = {}
    for r in c.execute(f"SELECT i.work_id, min(i.id) AS id FROM items i JOIN stage_versions sv ON sv.item_id = i.id "  # noqa: S608
                       f"AND sv.stage = 'thumb' WHERE {inw} AND i.hidden = 0 AND i.kind IN ({shown_kinds}) "
                       "GROUP BY 1, i.kind = 'video' ORDER BY i.kind = 'video' DESC", [*wargs, *GRID_KINDS]):
        first[int(r["work_id"])] = int(r["id"])  # the videos' row first: a picture's row replaces it
    for wid, item in first.items():
        cover.setdefault(wid, item)
    credits: dict[int, list[tuple[str, str]]] = {}
    for r in c.execute(f"SELECT work_id, role, name FROM credits WHERE work_id IN (SELECT w.id FROM works w "  # noqa: S608
                       f"WHERE {wsel}) ORDER BY id", wargs):
        if str(r["name"]).strip().lower() not in NO_NAME:
            credits.setdefault(int(r["work_id"]), []).append((r["role"], r["name"]))
    pics = _covers(c, sorted(set(cover.values())))
    out = []
    for w in works:
        wid = int(w["id"])
        n, x, meta = per.get(wid, {}), extra.get(wid, {}), _meta_of(w["meta_json"])
        shown = sum(n.values())
        counts: dict[str, int] = {"pictures": shown - x.get("spread_pieces", 0)}
        title, author = str(w["title"]), None
        if w["kind"] == "book":
            title, author = split_title(title, meta)
            counts.update(pages=x.get("pages", 0), spreads=n.get("spread", 0))
        elif w["kind"] in ("film", "series"):
            counts.update(stills=n.get("image", 0))
        elif w["kind"] == "game":
            counts.update(screens=n.get("image", 0), videos=n.get("video", 0))
        credit = None
        for role in CARD_CREDIT.get(w["kind"], ()):
            names = [nm for rl, nm in credits.get(wid, []) if rl == role]
            if names:
                credit = ", ".join(names[:2]) + (" and others" if len(names) > 2 else "")
                break
        out.append({"id": wid, "kind": w["kind"], "title": title, "full_title": str(w["title"]), "author": author,
                    "year": w["year"], "credit": credit, "group": group.get(wid, "artbook") if w["kind"] == "book" else w["kind"],
                    "format": meta.get("format"), "counts": counts, "cover": pics.get(cover.get(wid, -1)),
                    "added_at": w["created_at"], "book_item": book_item.get(wid), "broken": wid in broken, "note": notes.get(wid)})
    return out


def _folder_works(c: sqlite3.Connection) -> list[dict[str, Any]]:
    """Folders as works: every Collection and Folder tag of the folder source, its
    pictures counted, its first picture as the cover."""
    shown_kinds = ",".join("?" * len(GRID_KINDS))
    rows = _rows(c, "SELECT t.facet, t.value, count(*) AS n, max(i.created_at) AS added, "  # noqa: S608
                    "min(CASE WHEN sv.done_at IS NOT NULL THEN i.id END) AS cover FROM tags t "
                    "JOIN tag_index ti ON ti.tag_id = t.id JOIN items i ON i.id = ti.item_id "
                    "LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = 'thumb' "
                    f"WHERE t.facet IN ('Collection', 'Folder') AND i.hidden = 0 AND i.kind IN ({shown_kinds}) "
                    "GROUP BY t.id", list(GRID_KINDS))
    home: dict[str, str] = {}  # a folder's collection (where most of its pictures are)
    for r in c.execute("SELECT f.value AS folder, k.value AS coll, count(*) AS n FROM tag_index a JOIN tags f ON f.id = a.tag_id "
                       "AND f.facet = 'Folder' JOIN tag_index b ON b.item_id = a.item_id JOIN tags k ON k.id = b.tag_id "
                       "AND k.facet = 'Collection' GROUP BY 1, 2 ORDER BY 3"):
        home[r["folder"]] = r["coll"]
    pics = _covers(c, sorted({int(r["cover"]) for r in rows if r["cover"]}))
    folders = {r["value"] for r in rows if r["facet"] == "Folder"}
    out = []
    for r in sorted(rows, key=lambda r: (r["facet"] != "Collection", db.fold(r["value"]))):
        if r["facet"] == "Collection" and r["value"] in folders:
            continue  # a folder of the same name wins its address
        out.append({"id": None, "kind": "folder", "facet": r["facet"], "title": r["value"], "name": r["value"],
                    "author": None, "year": None, "credit": None, "group": r["facet"].lower(),
                    "collection": home.get(r["value"]) if r["facet"] == "Folder" else None,
                    "format": None, "counts": {"pictures": int(r["n"])}, "cover": pics.get(int(r["cover"] or -1)),
                    "added_at": r["added"]})
    return out


def _shelf_key(*parts: Any) -> str:
    return json.dumps(["catalogue", str(db.db_path()), *parts])


def shelf_cached(c: sqlite3.Connection, name: str) -> dict[str, Any]:
    if name not in SHELVES:
        raise HTTPException(400, f"unknown shelf {name!r}: books, films, games or folders")
    return FACETS.cached(c, _shelf_key("shelf", name), lambda: {
        "shelf": name, "works": _folder_works(c) if name == "folders" else _shelf_works(c, name)})


def work_header(c: sqlite3.Connection, work_id: int) -> dict[str, Any]:
    """One work's page header: its shelf card (the same cover and counts), all its
    credits with the facet that filters by each, and its sections (a game's screen categories,
    a series' episodes)."""
    row = c.execute("SELECT kind, meta_json FROM works WHERE id = ?", (work_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "This work is not in the library.")
    shelf = next((n for n, k in SHELVES.items() if row["kind"] in k), None)

    def compute() -> dict[str, Any]:  # the card too, in this snapshot: never an older one under a newer generation
        cards = _shelf_works(c, shelf, only=work_id) if shelf else []
        card = cards[0] if cards else None
        d: dict[str, Any] = dict(card) if card else {"id": work_id, "kind": row["kind"], "counts": {}, "cover": None}
        d["shelf"] = shelf
        facet_of = taxonomy.credit_tags()  # a role -> the facet whose tag filters by it
        d["credits"] = [{"role": r["role"], "name": r["name"], "facet": facet_of.get(r["role"])}
                        for r in c.execute("SELECT role, name FROM credits WHERE work_id = ? ORDER BY id", (work_id,))
                        if str(r["name"]).strip().lower() not in NO_NAME]
        if not card:
            w = c.execute("SELECT title, year FROM works WHERE id = ?", (work_id,)).fetchone()
            d.update(title=w["title"], full_title=w["title"], year=w["year"])
        facet = {"game": "Screen category", "series": "Episode", "film": "Section"}.get(row["kind"])
        d["sections"] = None
        if facet:
            vals = _rows(c, "SELECT t.value, count(*) AS count FROM items i JOIN tag_index ti ON ti.item_id = i.id "
                            "JOIN tags t ON t.id = ti.tag_id AND t.facet = ? WHERE i.work_id = ? AND i.hidden = 0 "
                            "GROUP BY t.id ORDER BY " + ("t.value" if facet == "Episode" else "count DESC, t.value"),
                         (facet, work_id))
            d["sections"] = {"facet": facet, "values": vals}
        d["sort"] = WORK_SORT.get(row["kind"], "new")
        return d

    return FACETS.cached(c, _shelf_key("work", work_id), compute)


def folder_header(c: sqlite3.Connection, name: str) -> dict[str, Any]:
    for w in shelf_cached(c, "folders")["works"]:
        if w["name"] == name:
            return {**w, "shelf": "folders", "tag": f"{w['facet']}:{w['name']}", "sort": "new"}
    raise HTTPException(404, "This folder is not in the library.")


def _place_of(c: sqlite3.Connection, item_id: int) -> str:
    """Where a picture lives, in a few words: the book and page, or the work, or the source."""
    r = c.execute("SELECT i.kind, i.page_no, i.source_kind, w.title AS work, p.page_no AS ppage FROM items i "
                  "LEFT JOIN works w ON w.id = i.work_id LEFT JOIN items p ON p.id = i.parent_id WHERE i.id = ?",
                  (item_id,)).fetchone()
    if r is None:
        return ""
    page = r["page_no"] if r["kind"] in ("book_page", "spread") else r["ppage"]
    folder = None if r["work"] else c.execute(
        "SELECT t.value FROM tag_index x JOIN tags t ON t.id = x.tag_id WHERE x.item_id = ? AND t.facet = 'Folder' "
        "LIMIT 1", (item_id,)).fetchone()
    head = r["work"] or (f"Folder {folder[0]}" if folder else SOURCE_NAMES.get(r["source_kind"], r["source_kind"]))
    return f"{head}, page {page}" if page is not None and r["kind"] != "image" else head


# a file's format in a word, for the detail view's meta line and Details (not a MIME type)
FORMAT_NAMES = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WebP", "gif": "GIF", "bmp": "BMP",
                "tif": "TIFF", "tiff": "TIFF", "avif": "AVIF", "pdf": "PDF", "epub": "EPUB", "cbz": "CBZ",
                "cbr": "CBR", "azw3": "AZW3", "mobi": "MOBI", "mp4": "MP4", "webm": "WebM", "mov": "MOV"}
MAX_PAGE_PICTURES = 24  # the "Pictures on this page" strip


def _meta_row(r: sqlite3.Row | dict[str, Any] | None) -> dict[str, Any]:
    try:
        m = json.loads(r["meta_json"]) if r is not None and r["meta_json"] else {}
    except (TypeError, ValueError):
        return {}
    return m if isinstance(m, dict) else {}


def _span(r: sqlite3.Row) -> tuple[int, int] | None:
    """The page numbers a page or spread covers: (n, n) or (left, right)."""
    if r["kind"] == "spread":
        m = _meta_row(r)
        try:
            return int(m["left"]["n"]), int(m["right"]["n"])
        except (KeyError, TypeError, ValueError):
            return (int(r["page_no"]), int(r["page_no"]) + 1) if r["page_no"] is not None else None
    return (int(r["page_no"]), int(r["page_no"])) if r["page_no"] is not None else None


def book_context(c: sqlite3.Connection, it: sqlite3.Row) -> dict[str, Any] | None:
    """Where a book page, spread or picture lies in its book: the book (its id for
    the review screen, its work for the work page), "page n of N", the previous and next page,
    the book's sections with their first page, a spread's two pages, a picture's page with the
    picture's box on it, and the pictures shown from the page. Read only; a few indexed lookups."""
    if it["kind"] not in ("book_page", "spread", "page_region"):
        return None
    host = it
    if it["kind"] == "page_region":
        host = c.execute("SELECT * FROM items WHERE id = ?", (it["parent_id"],)).fetchone() if it["parent_id"] else None
        if host is None or host["kind"] not in ("book_page", "spread"):
            return None
    book = c.execute("SELECT id, title, work_id, hidden FROM items WHERE id = ? AND kind = 'book'",
                     (host["parent_id"],)).fetchone() if host["parent_id"] else None
    if book is None:
        return None
    span = _span(host)
    pages_rows = c.execute("SELECT id, page_no, hidden, hidden_reason, json_extract(meta_json, '$.section') AS section "
                           "FROM items WHERE parent_id = ? AND kind = 'book_page' AND hidden_reason IS NOT 'gone' "
                           "ORDER BY page_no", (book["id"],)).fetchall()
    by_n = {int(r["page_no"]): r for r in pages_rows if r["page_no"] is not None}
    prev_r = next_r = None
    if span:
        prev_r = max((n for n in by_n if n < span[0]), default=None)
        next_r = min((n for n in by_n if n > span[1]), default=None)
    sections: list[dict[str, Any]] = []
    for r in pages_rows:  # each run of pages under one running head, with its first page
        s = str(r["section"]).strip() if r["section"] else ""
        if s and (not sections or sections[-1]["name"] != s):
            sections.append({"name": s, "page": r["page_no"], "id": int(r["id"])})
    out: dict[str, Any] = {
        "id": int(book["id"]), "work_id": book["work_id"], "title": split_title(book["title"] or "", {})[0],
        "page_total": len(pages_rows), "pages": list(span) if span else None,
        "prev_page": {"id": int(by_n[prev_r]["id"]), "n": prev_r} if prev_r is not None else None,
        "next_page": {"id": int(by_n[next_r]["id"]), "n": next_r} if next_r is not None else None,
        "sections": sections,
    }
    want: list[int] = []
    if host["kind"] == "spread" and span:
        out["spread_pages"] = [{"id": int(by_n[n]["id"]), "n": n} for n in span if n in by_n]
        want += [p["id"] for p in out["spread_pages"]]
    if it["kind"] == "page_region":
        out["parent"] = {"id": int(host["id"]), "kind": host["kind"], "pages": list(span) if span else None,
                         "w": host["width"], "h": host["height"]}
        out["bbox"] = [it["bbox_x"], it["bbox_y"], it["bbox_w"], it["bbox_h"]] if it["bbox_w"] is not None else None
        want.append(int(host["id"]))
    # the pictures shown from the page or spread, top to bottom (a picture's own place among them)
    pics = c.execute("SELECT id, bbox_x, bbox_y, bbox_w, bbox_h FROM items WHERE parent_id = ? AND kind = 'page_region' "
                     "AND hidden = 0 ORDER BY coalesce(bbox_y, 0), coalesce(bbox_x, 0), id", (host["id"],)).fetchall()
    out["pictures_total"] = len(pics)
    out["picture_index"] = next((k + 1 for k, r in enumerate(pics) if int(r["id"]) == int(it["id"])), None)
    shown = [r for r in pics if int(r["id"]) != int(it["id"])][:MAX_PAGE_PICTURES] if it["kind"] != "page_region" else []
    out["pictures"] = [{"id": int(r["id"]), "box": [r["bbox_x"], r["bbox_y"], r["bbox_w"], r["bbox_h"]]} for r in shown]
    want += [p["id"] for p in out["pictures"]]
    th = _thumbs(c, want) if want else {}
    for p in out.get("spread_pages", []) + out["pictures"]:
        p["thumb"] = th.get(p["id"])
    if "parent" in out:
        out["parent"]["thumb"] = th.get(out["parent"]["id"])
    return out


def item_detail(c: sqlite3.Connection, item_id: int) -> dict[str, Any]:
    rows = _rows(c, CARD_SELECT + "WHERE i.id = ?", (item_id,))
    if not rows:
        raise HTTPException(404, "No such item.")
    it = c.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    d = _card(rows[0])
    d.update(width=it["width"], height=it["height"], page_no=it["page_no"], timestamp_s=it["timestamp_s"],
             quality=it["quality"], hidden=bool(it["hidden"]), metadata_only=bool(it["metadata_only"]),
             created_at=it["created_at"], updated_at=it["updated_at"], parent_id=it["parent_id"],
             meta=json.loads(it["meta_json"]) if it["meta_json"] else {})
    # the effective tags (manual, auto or source) and the ones the user removed
    d["tags"], d["removed_tags"] = tagedit.item_tags(c, item_id)
    d["favorite"], d["in_lists"] = listedit.item_lists(c, item_id)  # the user's lists
    d["texts"] = _rows(c, "SELECT kind, origin, text FROM texts WHERE item_id = ? AND kind <> 'tags' ORDER BY kind",
                       (item_id,))
    d["credits"] = _rows(c, "SELECT role, name FROM credits WHERE item_id = ? ORDER BY role, name", (item_id,))
    d["section"] = captions_stage.section_of(c, it)
    d["dpi"] = quality_stage.dpi_of(c, it)  # the book chapter a page or picture lies in
    d["palette"] = _rows(c, "SELECT hex, weight, l, a, b FROM colors WHERE item_id = ? ORDER BY rank", (item_id,))
    if it["work_id"]:
        w = c.execute("SELECT id, kind, title, year, series FROM works WHERE id = ?", (it["work_id"],)).fetchone()
        # the work's card as its page shows it: the same title, cover and picture
        # count, and every credit with the facet that filters by it (cached like the shelves)
        head = work_header(c, int(it["work_id"]))
        d["work"] = {**dict(w), "title": head.get("title") or w["title"], "full_title": w["title"],
                     "author": head.get("author"), "cover": head.get("cover"),
                     "credits": head.get("credits") or [],
                     "items": int((head.get("counts") or {}).get("pictures") or 0)}
    d["file"] = None
    if it["source_file_id"]:
        sf = c.execute("SELECT relpath, size, status, kind, imported_at, error, media FROM source_files WHERE id = ?",
                       (it["source_file_id"],)).fetchone()
        if sf:
            ext = Path(sf["relpath"]).suffix.lower().lstrip(".")
            d["file"] = {"name": Path(sf["relpath"]).name, "path": f"sources/{sf['relpath']}", "size": sf["size"],
                         "status": sf["status"], "imported_at": sf["imported_at"],
                         "problem": plain(sf["error"], sf["media"]) if it["broken_original"] else None,  # why it is damaged
                         "type": mimetypes.guess_type(sf["relpath"])[0] or "application/octet-stream",
                         "format": FORMAT_NAMES.get(ext, ext.upper() or "File"),
                         "url": f"{API}/items/{item_id}/original"}
            if it["kind"] in ("book_page", "spread", "page_region"):  # the viewer shows the page
                # name, size and type stay the book's (the Details section describes the book);
                # only a PDF opens in the browser at a page: other book files would download whole
                d["file"]["url"] = f"{API}/items/{item_id}/image"
                if ext == "pdf":
                    d["file"]["book_url"] = f"{API}/items/{item_id}/original#page={it['page_no']}"
                if it["kind"] == "page_region" and it["parent_id"]:  # the whole page it was cut from
                    d["file"]["page_url"] = f"{API}/items/{it['parent_id']}/image"
    d["book"] = book_context(c, it)
    also = dups.also_in(c, item_id)  # the same picture elsewhere (near-duplicate groups)
    cards = {r["id"]: r for r in _rows(c, CARD_SELECT + "WHERE i.id IN (SELECT value FROM json_each(?))",
                                       [json.dumps(also)])} if also else {}
    d["also_in"] = [{**_card(cards[x]), "where": _place_of(c, x)} for x in also if x in cards]
    d["evolution"] = []  # the stages of the same design, sketch -> final
    members = evolution_stage.members(c, item_id)
    if members:
        ids = [m["item_id"] for m in members]
        cards = {r["id"]: _card(r) for r in _rows(c, CARD_SELECT + f"WHERE i.id IN ({','.join('?' * len(ids))})", ids)}  # noqa: S608
        d["evolution"] = [{**cards[m["item_id"]], "stage": m["stage"], "page_no": None} for m in members if m["item_id"] in cards]
        pages_of = dict(c.execute(f"SELECT id, page_no FROM items WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall())  # noqa: S608
        for e in d["evolution"]:
            e["page_no"] = pages_of.get(e["id"])
    d["stages"] = {r["stage"]: r["version"] for r in c.execute(
        "SELECT stage, version FROM stage_versions WHERE item_id = ?", (item_id,))}
    return d


def page_ref(c: sqlite3.Connection, item_id: int) -> pages.PageRef | pages.SpreadRef:
    it = c.execute("SELECT id, kind, parent_id, page_no, meta_json FROM items WHERE id = ?", (item_id,)).fetchone()
    if it is None:
        raise HTTPException(404, "No such item.")
    if it["kind"] not in ("book_page", "spread", "page_region"):
        raise HTTPException(404, "This item is not a book page.")
    book = original_path(c, item_id)
    try:
        return pages.ref_of(dict(it), paths.long_path(book))
    except pages.PageError as e:
        raise HTTPException(404, plain(str(e))) from None


def original_path(c: sqlite3.Connection, item_id: int) -> Path:
    r = c.execute("SELECT sf.root_key, sf.relpath FROM items i JOIN source_files sf ON sf.id = i.source_file_id "
                  "WHERE i.id = ?", (item_id,)).fetchone()
    if r is None:
        raise HTTPException(404, "This item has no original file.")
    p = paths.from_rel(r["root_key"], r["relpath"])
    if not os.path.isfile(paths.long_path(p)):
        raise HTTPException(404, copyinfo.NOT_HERE if copyinfo.is_copy() else "The original file is missing.")
    return p


# ------------------------------------------------------------------ background update

class Update:
    """`vl import` then `vl ingest`, as child processes of this server (they take their
    own locks, so a run started from the command line and one from the app never clash).
    One after the other, in the order they were asked for: updates (the watched folders) and
    adds (files the user chose, ``inbox``)."""

    def __init__(self, on_done: Callable[[], None] | None = None) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"running": False, "what": None, "batch": None, "waiting": 0}
        self.queue: list[tuple[str | None, bool]] = []  # what waits: an add's id (None: an update), with its import
        self.woken: set[str] = set()  # adds that were taken up again (wake)
        self.proc: subprocess.Popen[str] | None = None
        self.stopping = threading.Event()
        self.stop_file = paths.data_dir() / "cache" / f"update-stop-{os.getpid()}"
        self.on_done = on_done  # the description run goes on

    def start(self, do_import: bool) -> bool:
        """An update. False: one runs or waits already, or the library is closing."""
        return self._ask(None, do_import)

    def add(self, batch: str, do_import: bool = True) -> bool:
        """An add that the user started. False: it runs or waits already, or the library is closing."""
        return self._ask(batch, do_import)

    def cancel(self, batch: str) -> bool:
        """Take an add that still waits out of the queue."""
        with self.lock:
            waits = [q for q in self.queue if q[0] == batch]
            self.queue = [q for q in self.queue if q[0] != batch]
            self.state["waiting"] = len(self.queue)
            return bool(waits)

    def _ask(self, batch: str | None, do_import: bool) -> bool:
        with self.lock:
            running = self.state.get("running")
            again = batch is not None and self.state.get("phase") == "ingest"  # it had stopped on the way: "Try again"
            if self.stopping.is_set() or any(b == batch for b, _ in self.queue) or (
                    running and self.state.get("batch") == batch and not again):
                return False
            if running:
                self.queue.append((batch, do_import))
                self.state["waiting"] = len(self.queue)
                return True
            self._begin(batch, do_import)
        threading.Thread(target=self._run, args=(batch, do_import), name="vl-update", daemon=True).start()
        return True

    def _begin(self, batch: str | None, do_import: bool) -> None:
        self.stop_file.unlink(missing_ok=True)
        self.state = {"running": True, "what": "add" if batch else "update", "batch": batch, "waiting": len(self.queue),
                      "phase": "import" if do_import else "ingest", "started_at": db.now(),
                      "finished_at": None, "import": None, "ingest": None, "error": None}

    def _command(self, *args: str) -> list[str]:
        return [sys.executable, "-P", "-m", "vislib.cli", *args, "--json"]

    def _step(self, *args: str) -> dict[str, Any]:
        cmd = self._command(*args)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with self.lock:  # stop() cannot slip in between the check and the start
            if self.stopping.is_set():
                return {"ok": False, "error": "stopped"}
            env = {**os.environ, jobs.STOP_ENV: str(self.stop_file)}
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                 encoding="utf-8", creationflags=flags, env=env)
            self.proc = p
        let_go = child.tie(p)  # a start window that is closed ends it too: nothing goes on without the app
        with p:
            out, _ = p.communicate()
        let_go()
        self.proc = None
        try:  # the whole of stdout is one JSON document (progress goes to stderr)
            return dict(json.loads(out)) if out.strip() else {"ok": False, "error": "no output"}
        except (json.JSONDecodeError, TypeError, ValueError):
            return {"ok": False, "error": "unreadable output"}

    def _run(self, batch: str | None, do_import: bool) -> None:
        last = False
        while not last:
            try:
                self._one(batch, do_import)
            except Exception as e:  # noqa: BLE001 - reported to the UI
                self.state["error"] = told(e)
                LOG.exception("update failed")
            with self.lock:
                last = not self.queue or self.stopping.is_set()  # what still waits then goes on at the next start
                if last:
                    self.state.update(running=False, phase="done", finished_at=db.now())
                else:
                    batch, do_import = self.queue.pop(0)
                    self._begin(batch, do_import)
            if self.on_done is not None:
                try:
                    self.on_done()
                except Exception:  # noqa: BLE001 - never the update's problem
                    LOG.exception("after the update")

    def _one(self, batch: str | None, do_import: bool) -> None:
        if do_import:
            r = self._step("import", *(["--batch", batch] if batch else ["--wait"]))
            if batch:
                r = self._added(batch, r)
            self.state["import"] = {k: r.get(k) for k in ("ok", "imported", "updated", "duplicates", "broken", "failed", "conflicts",
                                                           "not_taken", "not_taken_total", "error", "gb", "limit")}
            if not r.get("ok"):
                self.state["error"] = r.get("error") or "the import did not finish; see vl import --dry-run"
        if self.stopping.is_set():
            self.state["error"] = self.state["error"] or "stopped"
            return
        if batch and (inbox.read(batch) or {}).get("state") != "processing" and not any(inbox.came_in(batch).values()):
            return  # nothing new came in (what did gets its thumbnails, also when the add stopped on the way or was dropped)
        self.state["phase"] = "ingest"
        r = self._step("ingest", "--wait")
        self.state["ingest"] = {k: r.get(k) for k in ("ok", "done", "failed", "seconds", "stopped", "error")}
        if not r.get("ok") and not self.state["error"]:
            self.state["error"] = r.get("error") or (
                "processing paused: the disk is almost full" if r.get("stopped") == "disk"
                else "processing stopped; see vl errors")
        if not r.get("ok") and not self.stopping.is_set():  # `vl ingest` ends the reports itself when it goes through
            inbox.processed("They are in the library. Their thumbnails and search data have to wait: the disk is almost "
                            "full. Free some space, then press Update." if r.get("stopped") == "disk" else
                            "They are in the library, but their thumbnails and search data are not finished. Press "
                            "Update to go on.")

    def _added(self, batch: str, r: dict[str, Any]) -> dict[str, Any]:
        """What the import said about an add, in the form of an update's; its report is in the inbox."""
        b = inbox.read(batch)
        if b is not None and b["state"] in ("queued", "importing") and not self.stopping.is_set():
            LOG.error("the import of the add %s ended with %s", batch, r.get("error"))  # without a word: killed, out of memory
            inbox.stop(b, inbox.BROKE_OFF)
            return {"ok": False, "error": inbox.BROKE_OFF, "imported": sum(b["result"]["added"].values())}
        res = next((x.get("result") for x in r.get("adds") or [] if x.get("id") == batch), None) or {}
        return {"ok": bool(r.get("ok")) or b is None, "error": r.get("error"), "imported": sum((res.get("added") or {}).values()),
                "duplicates": res.get("already", 0), "failed": res.get("failed", [])}

    def resume(self) -> None:
        """At the start of the app: the adds that were cut off or still waited go on, and one
        whose pictures were being processed is processed to its end."""
        try:
            inbox.sweep()
            for bid in inbox.sealed():
                self.add(bid)
            left = [x for x in inbox.ids() if (inbox.read(x) or {}).get("state") == "processing"]
            if left:
                self.add(left[0], do_import=False)
        except Exception:  # noqa: BLE001 - the next Update takes them along
            LOG.exception("could not go on with the files that were being added")

    def busy(self) -> str | None:
        """The add that is being worked on."""
        return self.state.get("batch") if self.state.get("running") else None

    def wake(self) -> str | None:
        """Adds that nobody works on any more go on: the program that did was ended, or the drive
        was away for a moment. Each one once: when that does not help, the user decides (the panel
        shows it as cut off)."""
        if not self.state.get("running") and not self.stopping.is_set():
            lost = [x for x in inbox.sealed() if x not in self.woken]
            if lost and not inbox.at_work():
                self.woken.update(lost)
                for bid in lost:
                    self.add(bid)
        return self.busy()

    def stop(self, wait_s: float = STOP_WAIT_S) -> None:
        """The server is closing: ask the running step to stop (it stops between two files
        or jobs, so no copy is left half done), start no further one, and end it by force,
        with its worker processes, only if it has not stopped after ``wait_s`` seconds."""
        with self.lock:
            self.stopping.set()
            p = self.proc
        if p is None or p.poll() is not None:
            return
        try:
            self.stop_file.parent.mkdir(parents=True, exist_ok=True)
            self.stop_file.touch()
            p.wait(timeout=wait_s)
        except (OSError, subprocess.TimeoutExpired):
            LOG.warning("update step did not stop in %ss; ending it and its workers", wait_s)
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, check=False,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                p.kill()
        finally:
            self.stop_file.unlink(missing_ok=True)


# ------------------------------------------------------------------ background descriptions

def _describe_run(stop_file: Path) -> child.Child:
    """`vl caption run --keep-going` in the background. Its stop file ends it without a user pause;
    if this server dies it ends too, with its llama-server and workers."""
    return child.Child(stop_file, "caption", "run", "--keep-going")


class Describer:
    """The app's background description run. With `vl caption auto on` it
    keeps one `vl caption run` going while the app is open: at start, after each Update and
    after the user's Resume, as long as pictures are left. It starts none while the user's
    pause holds, an Update of this app runs, another run holds the queue or a description run
    already goes. An Update's processing makes the run step aside (hold marker, see
    stages.describe); the run waits and goes on by itself. Closing the app stops it without a
    pause (its own stop file), so the next start goes on."""

    def __init__(self, update: Update, launch: Callable[[Path], Any] | None = None) -> None:
        self.update = update
        self.launch = launch or _describe_run
        self.lock = threading.Lock()
        self.wake_ev = threading.Event()
        self.stopping = threading.Event()
        self.handle: Any = None
        self.last: dict[str, Any] = {}  # the last run's outcome
        self.retry_at = 0.0
        self.next_check = 0.0
        self.stop_file = paths.cache_dir() / f"describe-app-stop-{os.getpid()}"
        self.thread: threading.Thread | None = None
        self.model_fails = 0  # runs in a row that ended with a model problem (the back-off doubles)

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="vl-describer", daemon=True)
        self.thread.start()

    def wake(self, now: bool = False) -> None:
        """Look again at once (after an Update, a Resume); ``now`` also ends a back-off."""
        self.next_check = 0.0
        if now:
            self.retry_at = 0.0
        self.wake_ev.set()

    def _loop(self) -> None:
        while not self.stopping.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - logged; the app goes on without descriptions
                LOG.exception("description supervisor")
            self.wake_ev.wait(DESCRIBE_TICK_S)
            self.wake_ev.clear()

    def running(self) -> bool:
        return self.handle is not None and not self.handle.done()

    def tick(self) -> bool:
        """One look: collect a finished run, stop one that is no longer wanted, or start one.
        True if a run was started."""
        from .stages import describe as describe_stage  # noqa: PLC0415

        h = self.handle
        if h is not None:
            if not h.done():
                if not describe_stage.auto_on():  # `vl caption auto off` while it runs
                    h.stop()
                return False
            self._finished(h.result or {"ok": False, "error": "no output"})
            self.handle = None
        if not self._should_start():
            return False
        with self.lock:
            if self.stopping.is_set():
                return False
            self.stop_file.unlink(missing_ok=True)
            self.handle = self.launch(self.stop_file)
            self.last = {}
        LOG.info("background descriptions started")
        return True

    def _finished(self, r: dict[str, Any]) -> None:
        err = str(r.get("error") or "")
        problem = r.get("problem") or {}
        stopped_on_purpose = r.get("stopped_by") in ("paused", "stop")
        kind = ("disk" if err == "disk" or r.get("stopped") == "disk" else "busy" if err == "busy" or "already" in err
                else "error" if not r.get("ok") else "model" if problem.get("kind") == "model"
                else "idle" if not r.get("done") and not stopped_on_purpose else "done")
        message = r.get("message") or problem.get("reason") or r.get("model_problem")
        if kind == "error" and not message:
            message = f"The description run ended with an error ({err or 'no details'}); see data/logs/vl.log."
        if kind == "idle":
            message = "The last description run described no picture."
        self.last = {"outcome": kind, "at": db.now(), "stopped_by": r.get("stopped_by"), "error": err or None,
                     "message": message}
        delay = DESCRIBE_RETRY_S[kind]
        if kind == "model":
            self.model_fails += 1
            delay = min(delay * 2 ** (self.model_fails - 1), DESCRIBE_MODEL_RETRY_MAX_S)
        elif r.get("done"):
            self.model_fails = 0
        self.retry_at = time.monotonic() + delay
        self.next_check = 0.0
        LOG.info("background descriptions ended: %s", self.last)

    def _should_start(self) -> bool:
        from .stages import describe as describe_stage  # noqa: PLC0415

        now = time.monotonic()
        if now < self.retry_at or self.stopping.is_set() or self.update.state.get("running"):
            return False
        if describe.off_reason():  # no captioner, workers.gpu = 0, or auto off
            return False
        if (describe_stage.stop_requested() or describe_stage.hold_active() or describe_stage.halt_active()
                or describe_stage.run_active() or jobs.lock_owner() is not None):
            return False
        if now < self.next_check:
            return False
        self.next_check = now + DESCRIBE_CHECK_S
        with _conn() as c:
            jobs.load_stages()
            if c.execute("SELECT 1 FROM jobs WHERE stage = ? AND status = 'queued' LIMIT 1",
                         (describe_stage.NAME,)).fetchone():
                return True
            return jobs.has_due(c, [describe_stage.NAME])

    def waiting_state(self) -> str:
        """What the panel says when no description run goes although one is wanted."""
        if self.update.state.get("running"):
            return "waiting_update"
        if time.monotonic() < self.retry_at:
            st = {"disk": "waiting_disk", "model": "model_problem", "error": "error", "idle": "error"}.get(
                str(self.last.get("outcome")))
            if st:
                return st
        return "starting"

    def retry_in_s(self) -> int | None:
        """Seconds until this app tries again after a problem, or None."""
        left = self.retry_at - time.monotonic()
        return int(left) + 1 if left > 0 and self.last.get("outcome") in ("disk", "model", "error", "idle") else None

    def signal_stop(self) -> Any:
        """Start no run any more and ask the running one to stop (not a user pause)."""
        with self.lock:
            self.stopping.set()
            h = self.handle
        self.wake_ev.set()
        if h is not None and not h.done():
            h.stop()
        return h

    def stop(self, wait_s: float = DESCRIBE_STOP_WAIT_S) -> None:
        """The app is closing: stop the run (not a user pause), end it by force only if it has
        not stopped after ``wait_s`` seconds."""
        h = self.signal_stop()
        try:
            if h is not None and not h.done():
                if not h.wait(wait_s):
                    LOG.warning("description run did not stop in %ss; ending it", wait_s)
                    h.kill()
        finally:
            self.stop_file.unlink(missing_ok=True)


# ------------------------------------------------------------------ stats

class StatsCache:
    """`vl stats` numbers for the Stats page. Adding up disk use walks every folder (seconds),
    so the last result is served at once and refreshed in the background when older than
    STATS_TTL; only the very first request waits for it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.data: dict[str, Any] | None = None
        self.at = 0.0
        self.busy = threading.Event()

    def _compute(self) -> None:
        try:
            with _conn() as c:
                r = importer.stats(c)
            r["import_mode"] = config.import_mode()
            with self.lock:
                self.data, self.at = r, time.monotonic()
        except Exception:  # noqa: BLE001 - logged; the page shows the previous numbers
            LOG.exception("stats failed")
        finally:
            self.busy.clear()

    def refresh_soon(self) -> None:
        with self.lock:
            if self.busy.is_set():
                return
            self.busy.set()
        threading.Thread(target=self._compute, name="vl-stats", daemon=True).start()

    def get(self, fresh: bool = False) -> dict[str, Any]:
        if fresh or self.data is None or time.monotonic() - self.at > STATS_TTL:
            self.refresh_soon()
        if self.data is None or fresh:
            deadline = time.monotonic() + 120
            while self.busy.is_set() and time.monotonic() < deadline:
                time.sleep(0.05)
        if self.data is None:
            raise HTTPException(503, "The statistics could not be computed; see the log.")
        # refreshing: newer numbers are being counted; the page asks again until they are in
        return {**self.data, "age_s": round(time.monotonic() - self.at, 1), "refreshing": self.busy.is_set()}


# ------------------------------------------------------------------ web files

class WebFiles(StaticFiles):
    """The built web interface (app/web/dist). A page address of the app itself (/item/5,
    /stats: no file extension) gets index.html, so reloading or a bookmark works. Hashed
    files under /assets/ never change (cached for a year); everything else is checked on
    every load, so a rebuilt interface shows at once."""

    async def get_response(self, path: str, scope: Any) -> Response:  # type: ignore[override]
        url = path.replace("\\", "/")  # Starlette gives an OS path: api\nope on Windows
        try:
            resp = await super().get_response(path, scope)
        except StarletteHTTPException as e:
            if (e.status_code != 404 or url.split("/", 1)[0] in ("api", "assets")
                    or "." in url.rsplit("/", 1)[-1]):
                raise
            resp = await super().get_response("index.html", scope)
            url = "index.html"  # the page itself: never cached as immutable
        if url.startswith("assets/") and resp.status_code in (200, 304):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            resp.headers["Cache-Control"] = "no-cache"
        return resp


# ------------------------------------------------------------------ app

def _placeholder() -> str:
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>Visual Library</title>"
            "<style>body{font:15px system-ui;background:#1b1b1d;color:#ddd;margin:3em}a{color:#8cf}</style></head>"
            "<body><h1>Visual Library</h1><p>The server is running, but the web interface is missing: app/web/dist is not there.</p>"
            f"<p>API: <a href='{API}/health'>{API}/health</a>, <a href='{API}/items?limit=20'>{API}/items</a>, "
            f"<a href='{API}/facets'>{API}/facets</a>, <a href='{API}/stats'>{API}/stats</a></p></body></html>")


_DESC_COUNTS: dict[str, Any] = {"at": 0.0, "v": None}
DESC_COUNTS_S = 30.0  # the described / pictures counts are this fresh at most (a poll is every 1.5 s)


def _descriptions(c: sqlite3.Connection, q: dict[str, Any], waiting: str = "starting",
                  describer: Describer | None = None) -> dict[str, Any]:
    """The description run for the app's Update panel: its state in plain English
    (describe.STATES), how many visible pictures are described, the time left, and whether
    the user paused it. ``waiting`` is the state while no run goes although one is wanted."""
    from .stages import describe as describe_stage  # noqa: PLC0415

    now, key = time.monotonic(), (str(paths.root()), describe_stage.stage_version())
    running = describe_stage.run_active()
    if _DESC_COUNTS["v"] is None or _DESC_COUNTS.get("key") != key or now - _DESC_COUNTS["at"] > DESC_COUNTS_S:
        _DESC_COUNTS.update(at=now, key=key, v=(describe.counts(c), describe.speed(c, running)))
    cnt, (rate, _) = _DESC_COUNTS["v"]
    state = describe.state_of(cnt["todo"], waiting)
    pictures, described = cnt["pictures"], cnt["described"]
    reason = describe.explain(state, cnt["todo"])
    if describer is not None and state in ("model_problem", "error") and not reason:
        reason = describer.last.get("message")
    retry = describer.retry_in_s() if describer is not None and state in (
        "model_problem", "error", "waiting_disk") else None
    return {"state": state, "state_text": describe.STATES[state], "reason": reason, "retry_in_s": retry,
            "auto": describe_stage.auto_on(),
            "running": running, "model_loaded": describe_stage.gpu_busy(), "paused": describe_stage.stop_requested(),
            "queued": int(q.get("queued", 0)) + int(q.get("running", 0)), "described": described,
            "pictures": pictures, "left": cnt["todo"], "failed": cnt["failed"],
            "percent": round(100 * described / pictures, 1) if pictures else 0.0, "per_min": rate,
            "eta_min": round(cnt["todo"] / rate, 1) if rate and cnt["todo"] else None}


def _import_mode() -> dict[str, Any] | None:
    """What an import does: the mode of machine.toml ("copy" or "move") and the watched folders
    that differ from it, by name ({"copy": [...], "move": [...]}; a folder added in the app is
    always copied)."""
    try:
        base = config.import_mode()
        other: dict[str, list[str]] = {"copy": [], "move": []}
        for w in (e[-1] for e in config.watch_entries()):  # an "auto" folder once
            m = config.effective_mode(w)
            if m != base:
                name = w.collection or w.path.name
                if name not in other[m]:
                    other[m].append(name)
    except (config.ConfigError, OSError):
        return None
    return {"mode": base, "other": other}


def create_app(port: int | None = None, on_shutdown: Callable[[], None] | None = None,
               extra_hosts: tuple[str, ...] = (), background_descriptions: bool = False,
               describe_launch: Callable[[Path], Any] | None = None, resume_adds: bool = False) -> FastAPI:
    """``background_descriptions``: this is the library's app (`vl serve` with its state file),
    which keeps the description run going; never a test or smoke server.
    ``resume_adds``: the same for the adds that were cut off: they go on at its start."""
    describer: Describer | None = None
    box, new_files = inbox.Inbox(), watchedit.Counter()

    def done() -> None:  # after each update or add
        new_files.forget()
        if (update.state.get("import") or {}).get("imported"):
            stats.refresh_soon()  # the size of the library: the next add is measured against its limit
        if describer is not None:
            describer.wake()
    update = Update(on_done=done)
    describer = Describer(update, describe_launch) if background_descriptions else None
    copies, stats = server_copy.CopyJob(), StatsCache()

    def running_now() -> list[dict[str, str]]:
        sending = bool(box.under_way) or any(b["state"] == "open" and b["received"] for b in box.listing())
        out = server_library.what_runs(update.state, sending, copies.closing_text(), describer is not None and describer.running(),
                                       any(batch is None for batch, _ in update.queue))
        return out + [x for x in [downloads.closing_text()] if x]

    def library_bytes() -> int | None:
        gb = ((stats.data or {}).get("disk_gb") or {}).get("total")
        return None if gb is None else int(gb * 1024**3)

    def arrived(part: str) -> None:  # a download of the page Getting started
        stats.refresh_soon()
        server_guide.put_to_use(part, update, describer)
    downloads = parts.Downloads(arrived, library_bytes)

    def close_adds() -> None:
        box.closing = True  # what is still being sent stops; what has arrived stays
        new_files.close()

    def signal_stop() -> None:
        """The library closes: all of it is asked to stop at once, before the requests that still
        run have ended. The waits follow (lifespan)."""
        close_adds()
        copies.signal_stop()
        downloads.signal_stop()
        if describer is not None:
            describer.signal_stop()
        threading.Thread(target=update.stop, name="vl-update-stop", daemon=True).start()

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
        stats.refresh_soon()  # disk use takes seconds to add up: start now, in the background
        if not paths.testing():  # the vectors (RAM, about 0.3 GB) load in about 1.5 s: not at the first search
            threading.Thread(target=_warm_vectors, name="vectors-warm", daemon=True).start()
            threading.Thread(target=_warm_facets, name="facets-warm", daemon=True).start()
            threading.Thread(target=_warm_shelves, name="shelves-warm", daemon=True).start()
        if describer is not None:
            describer.start()  # descriptions go on when the app opens (unless the user paused them)
        if resume_adds:
            threading.Thread(target=update.resume, name="vl-resume-adds", daemon=True).start()
        yield
        for step in (signal_stop, update.stop, copies.close, downloads.close, *([describer.stop] if describer is not None else []),
                     FACETS.close):
            try:
                step()
            except Exception:  # noqa: BLE001 - the drive is gone: the others are closed all the same
                LOG.exception("closing")

    app = FastAPI(title="Visual Library", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=f"{API}/openapi.json")
    allowed_hosts = {"127.0.0.1", "localhost", *extra_hosts}
    app.state.signal_stop, app.state.gone = signal_stop, threading.Event()  # for serve

    @app.middleware("http")
    async def guard(request: Request, call_next):  # type: ignore[no-untyped-def]
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in allowed_hosts:
            return JSONResponse({"ok": False, "error": "This server answers only on 127.0.0.1."}, status_code=403)
        # Pages of other sites may not use the library at all, not even <img> or <video>:
        # the browser says where a request comes from (Sec-Fetch-Site, Origin).
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")
        if (site and site not in ("same-origin", "none")) or (
                origin and origin.split("://", 1)[-1].rsplit(":", 1)[0].strip("[]").lower() not in allowed_hosts):
            return JSONResponse({"ok": False, "error": "Requests from other sites are refused."}, status_code=403)
        if request.method not in ("GET", "HEAD") and request.headers.get(HEADER) != "1":
            return JSONResponse({"ok": False, "error": f"Missing the {HEADER} header."}, status_code=403)
        if app.state.gone.is_set() or (request.method not in ("GET", "HEAD") and not opening.folder_there()):
            return JSONResponse({"ok": False, "error": opening.GONE}, status_code=503)  # nothing is written anywhere else
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        return resp

    @app.exception_handler(StarletteHTTPException)  # also the router's own 404 / 405
    async def http_error(_: Request, e: StarletteHTTPException) -> JSONResponse:
        return JSONResponse({"ok": False, "error": e.detail}, status_code=e.status_code,
                            headers=getattr(e, "headers", None))  # keeps Allow on a 405

    app.add_exception_handler(inbox.AddError, server_add.refused)
    app.add_exception_handler(watchedit.WatchError, server_add.refused)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, e: RequestValidationError) -> JSONResponse:
        first = (e.errors() or [{}])[0]
        where = ".".join(str(x) for x in first.get("loc", ()) if x not in ("query", "path"))
        return JSONResponse({"ok": False, "error": f"{where}: {first.get('msg', 'invalid value')}"}, status_code=400)

    @app.exception_handler(Exception)
    async def any_error(request: Request, e: Exception) -> JSONResponse:
        if not opening.folder_there():
            return JSONResponse({"ok": False, "error": opening.GONE}, status_code=503)
        LOG.exception("request %s failed", request.url.path)
        if dbcheck.is_damage(e):
            dbcheck.remember(str(e), dbcheck.kind_of(e))  # the page tells it (health.notice)
        return JSONResponse({"ok": False, "error": "Internal error; see the log in data/logs."}, status_code=500)

    @app.api_route(f"{API}/health", methods=["GET", "HEAD"])
    def health() -> dict[str, Any]:
        """Answers at once, also from a cold stick: the page and a second start take a late answer
        for none. So nothing is counted here (``/api/counts``)."""
        out: dict[str, Any] = {"ok": True, "app": "Visual Library", "version": __version__, "port": port,
                               "copy": copyinfo.public(),  # null, or which copy on a drive this is
                               "root": str(paths.root()), "build": server_library.build_id(web_dist())}
        try:
            with _conn() as c:
                out.update(schema=db.user_version(c), latest_schema=db.latest_version(),
                           thumb_size=config.settings().thumb_size,  # thumbnails are this wide
                           **server_library.health(c))
        except HTTPException as e:
            if e.detail == opening.GONE:
                raise  # without "app": the page takes it for what it is, a library that is not there
            out.update(ok=False, error=e.detail)
        except sqlite3.Error as e:
            if dbcheck.is_damage(e):
                dbcheck.remember(str(e), dbcheck.kind_of(e))
            out.update(ok=False, error="The library's data cannot be read at the moment.", notice=server_library.notice())
        return out

    @app.get(f"{API}/counts")
    def counts() -> dict[str, Any]:
        """The status bar's library line: pictures as the grid counts them, books, films,
        series, games. From a cold stick this takes some seconds."""
        with _conn() as c:
            return FACETS.cached(c, "counts", lambda: {
                "items": int(c.execute("SELECT count(*) FROM items WHERE hidden = 0").fetchone()[0]),
                "pictures": int(c.execute(f"SELECT count(*) FROM items i WHERE i.hidden = 0 AND i.kind IN "
                                          f"({','.join('?' * len(GRID_KINDS))})", GRID_KINDS).fetchone()[0]),
                "works": {str(r[0]): int(r[1]) for r in c.execute("SELECT kind, count(*) FROM works GROUP BY kind")}})

    @app.get(f"{API}/items")
    def items(q: str = "", tag: list[str] | None = Query(None), source: list[str] | None = Query(None),
              kind: list[str] | None = Query(None), work: int | None = Query(None, ge=1, le=MAX_ID),
              color: list[str] | None = Query(None), sort: str = "new", seed: int = Query(0, ge=0, le=2**62),
              offset: int = Query(0, ge=0, le=MAX_OFFSET), textpages: bool = False,
              limit: int = Query(100, ge=1, le=MAX_LIMIT), meaning: bool = True,
              like: str = "", pages: bool = False, near: str = "close",
              lst: str = Query("", alias="list", max_length=24), batch: str = Query("", max_length=40)) -> dict[str, Any]:
        """``meaning=false``: words only (the grid's next pages when its first page had none,
        so one list never changes its mind while it scrolls). ``list``: one of the user's lists
        (its id, or fav), with ``sort=list`` in its own order. ``batch``: what one
        add brought in."""
        f = _filters(q, tag, source, kind, work, color, textpages, pages, near, lst, batch)
        if sort not in (*SORTS, "random", "relevance", "color", "work", "list"):
            raise HTTPException(400, f"unknown sort {sort!r}")
        t0 = time.perf_counter()
        with _conn() as c, _snapshot(c):
            attach_like(c, f, like)
            if meaning:
                attach_semantic(c, f)
            # the words' items are not needed when only the words rank (relevance)
            pin(c, f, words=not (sort == "relevance" and f.fts and not (f.semantic or f.like)))
            r = list_items(c, f, sort, seed, offset, limit)
            if f.semantic and not (sort == "relevance" and f.meaning_shown):
                pin(c, f)
                w, a = f.where()
                f.meaning_shown = int(c.execute(
                    f"SELECT count(*) FROM items i WHERE {w} AND i.id IN (SELECT value FROM json_each(?))",  # noqa: S608
                    [*a, json.dumps(f.semantic)]).fetchone()[0])
        r["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        r["semantic"] = f.semantic_state
        r["meaning"] = f.meaning_shown  # how many of the results match by meaning
        r["like"] = f.like_state  # find similar: on, none (that picture is not compared yet), or missing (no model for it)
        return r

    @app.post(f"{API}/search/image")
    async def search_image(request: Request) -> dict[str, Any]:
        """Find pictures like a dropped or pasted one: the body is the picture's
        bytes. Returns its token for ``like=``. The first one may wait for the model (~20 s)."""
        n = int(request.headers.get("content-length") or 0)
        if n > MAX_DROP_BYTES:
            raise HTTPException(413, "This picture is too large (over 60 MB).")
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_DROP_BYTES:
                raise HTTPException(413, "This picture is too large (over 60 MB).")
        t0 = time.perf_counter()
        token = await asyncio.to_thread(drop_picture, bytes(body))
        return {"like": token, "ms": round((time.perf_counter() - t0) * 1000, 1)}

    @app.api_route(f"{API}/search/image/{{token}}", methods=["GET", "HEAD"])
    def search_image_preview(token: str = PathParam(pattern=r"^img-[0-9a-f]{16}$")) -> Response:
        p = drops_dir() / f"{token}.jpg"
        if not p.is_file():
            raise HTTPException(404, "This picture search is no longer available.")
        return FileResponse(paths.long_path(p), media_type="image/jpeg",
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get(f"{API}/search/state")
    def search_state() -> dict[str, Any]:
        """Is search by meaning ready (on), starting (loading), resting until the next search
        (idle), not downloaded yet (missing) or unavailable (off)? Loads nothing: the grid polls it
        while it starts."""
        return {"semantic": vectors.text_state()}

    @app.post(f"{API}/search/release-gpu")
    def search_release_gpu() -> dict[str, Any]:
        """A description run is starting: one model in VRAM at a time, so the text
        encoder leaves the GPU; the next search loads it on the CPU while the GPU is busy."""
        return {"ok": True, "released": vectors.release_gpu()}

    @app.get(f"{API}/facets")
    def facet_counts(q: str = "", tag: list[str] | None = Query(None), source: list[str] | None = Query(None),
                     kind: list[str] | None = Query(None), work: int | None = Query(None, ge=1, le=MAX_ID),
                     color: list[str] | None = Query(None), per_facet: int = Query(50, ge=1, le=1000),
                     textpages: bool = False, like: str = "", pages: bool = False,
                     near: str = "close", lst: str = Query("", alias="list", max_length=24),
                     batch: str = Query("", max_length=40)) -> dict[str, Any]:
        f = _filters(q, tag, source, kind, work, color, textpages, pages, near, lst, batch)
        t0 = time.perf_counter()
        with _conn() as c:
            attach_like(c, f, like)
            attach_semantic(c, f)
            r = FACETS.get(c, f, per_facet)
        r["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return r

    @app.get(f"{API}/works")
    def works_shelf(shelf: str = "books") -> dict[str, Any]:
        """A catalogue shelf: every work on it with its cover and counts (the page
        sorts and filters the list itself: at most a few hundred)."""
        t0 = time.perf_counter()
        with _conn() as c:
            r = shelf_cached(c, shelf)
        return {**r, "ms": round((time.perf_counter() - t0) * 1000, 1)}

    @app.get(f"{API}/works/{{work_id}}")
    def work_page(work_id: int = PathParam(ge=1, le=MAX_ID)) -> dict[str, Any]:
        with _conn() as c:
            return work_header(c, work_id)

    @app.get(f"{API}/folders/{{name}}")
    def folder_page(name: str) -> dict[str, Any]:
        with _conn() as c:
            return folder_header(c, name)

    @app.get(f"{API}/items/{{item_id}}")
    def detail(item_id: int = PathParam(ge=1, le=MAX_ID)) -> dict[str, Any]:
        with _conn() as c:
            return item_detail(c, item_id)

    @app.api_route(f"{API}/items/{{item_id}}/thumb", methods=["GET", "HEAD"])
    def thumb(item_id: int = PathParam(ge=1, le=MAX_ID), v: str | None = None) -> Response:
        p = media.thumb_path(item_id)
        cache = {"Cache-Control": "public, max-age=31536000, immutable" if v else "no-cache"}
        try:
            there = os.path.getsize(paths.long_path(p)) > 0  # empty: a drive was pulled out while it was written
        except OSError:
            there = False
        if there:
            return FileResponse(paths.long_path(p), media_type=mimetypes.guess_type(p.name)[0], headers=cache)
        packed = thumbpack.read(item_id)  # a copy on a drive keeps them all in a few files
        if packed is None:
            raise HTTPException(404, "No thumbnail yet.")
        return Response(packed[0], media_type="image/jpeg" if packed[1] == "jpg" else "image/webp", headers=cache)

    @app.api_route(f"{API}/items/{{item_id}}/original", methods=["GET", "HEAD"])
    def original(item_id: int = PathParam(ge=1, le=MAX_ID), download: bool = False) -> Response:
        with _conn() as c:
            p = original_path(c, item_id)
            sha = None if download or not viewable.needed(p) else c.execute(
                "SELECT s.sha256 FROM source_files s JOIN items i ON i.source_file_id = s.id WHERE i.id = ?", (item_id,)).fetchone()[0]
        if sha:  # TIFF, HEIC: a browser cannot show them
            try:
                return Response(viewable.picture(p, sha), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})
            except Exception:  # noqa: BLE001 - a damaged file; Pillow's text may hold a path
                LOG.exception("picture %s could not be converted for the viewer", item_id)
                raise HTTPException(500, "This picture could not be read. It may be damaged.") from None
        return FileResponse(paths.long_path(p), media_type=mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                            filename=p.name, content_disposition_type="attachment" if download else "inline",
                            headers={"Cache-Control": "no-cache"})

    @app.api_route(f"{API}/items/{{item_id}}/image", methods=["GET", "HEAD"])
    def page_image(item_id: int = PathParam(ge=1, le=MAX_ID)) -> Response:
        """A book page's picture: the embedded JPEG as it is, or a cached render."""
        with _conn() as c:
            ref = page_ref(c, item_id)
        try:
            data, mime = pages.page_bytes(ref)
        except pages.PageError as e:
            raise HTTPException(404, plain(str(e))) from None
        except Exception:  # noqa: BLE001 - MuPDF/Pillow errors on a damaged page; their text may hold a path
            LOG.exception("page %s could not be produced", item_id)
            raise HTTPException(500, "This page could not be read from its book.") from None
        return Response(data, media_type=mime, headers={"Cache-Control": "no-cache"})

    @app.post(f"{API}/items/{{item_id}}/reveal")
    def reveal(item_id: int = PathParam(ge=0, le=MAX_ID)) -> dict[str, Any]:
        with _conn() as c:
            p = original_path(c, item_id)
        target = paths.strip_long_prefix(paths.long_path(p))
        subprocess.Popen(f'explorer.exe /select,"{target}"')  # noqa: S602,S603 - no shell; a path has no quotes
        return {"ok": True}

    # ---- tag editing

    @app.post(f"{API}/items/{{item_id}}/tags")
    def item_tag(body: TagChange, item_id: int = PathParam(ge=1, le=MAX_ID)) -> dict[str, Any]:
        t0 = time.perf_counter()
        with _tag_writer() as c:
            r = tagedit.change(c, [item_id], body.facet, body.value, body.action)
            r["tags"], r["removed_tags"] = tagedit.item_tags(c, item_id)
        r["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return {"ok": True, **r}

    @app.post(f"{API}/tags/bulk")
    def bulk_tag(body: BulkTagChange) -> dict[str, Any]:
        if (body.ids is None) == (body.filter is None):
            raise HTTPException(400, "Send either the pictures (ids) or the filter.")
        t0 = time.perf_counter()
        with _tag_writer() as c:
            if body.filter is not None:
                ids = filter_ids(c, body.filter)
                if body.expect is not None and len(ids) != body.expect:
                    raise HTTPException(409, f"The results changed: {len(ids):,} pictures now, not {body.expect:,}. "
                                             "Check them and try again.")
            else:
                ids = body.ids or []
            if not ids:
                raise HTTPException(400, "No pictures to change.")
            r = tagedit.change(c, ids, body.facet, body.value, body.action)
        r["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return {"ok": True, **r}

    @app.post(f"{API}/tags/undo")
    def undo_tags(body: TagUndo) -> dict[str, Any]:
        with _tag_writer() as c:
            return {"ok": True, **tagedit.undo(c, body.change)}

    @app.get(f"{API}/tags/values")
    def tag_values(facet: str = Query("", max_length=200), q: str = Query("", max_length=200),
                   limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
        t0 = time.perf_counter()
        with _conn() as c:
            counts = FACETS.cached(c, json.dumps(["tag-values", str(db.db_path())]), lambda: tagedit.value_counts(c))
            try:
                values = tagedit.suggest(c, counts, facet, q, limit)
            except tagedit.TagError as e:
                raise HTTPException(400, str(e)) from None
        return {"ok": True, "values": values, "ms": round((time.perf_counter() - t0) * 1000, 1)}

    @app.get(f"{API}/tags/facets")
    def tag_facets() -> dict[str, Any]:
        with _conn() as c:
            return {"ok": True, "facets": tagedit.facet_list(c), "free": tagedit.FREE_FACET,
                    "max_value": tagedit.MAX_VALUE, "last": tagedit.last_change()}

    # ---- own lists and Favourites

    def _with_covers(c: sqlite3.Connection, d: dict[str, Any]) -> dict[str, Any]:
        ids = [x["cover"] for x in d["lists"] if x["cover"]] + ([d["fav"]["cover"]] if d["fav"]["cover"] else [])
        pics = _covers(c, sorted(set(ids)))
        for x in [*d["lists"], d["fav"]]:
            x["cover"] = pics.get(x["cover"]) if x["cover"] else None
        return d

    @app.get(f"{API}/lists")
    def lists_get() -> dict[str, Any]:
        t0 = time.perf_counter()
        with _conn() as c, _snapshot(c):
            d = _with_covers(c, listedit.overview(c))
        return {"ok": True, **d, "last": listedit.last_change(), "ms": round((time.perf_counter() - t0) * 1000, 1)}

    @app.post(f"{API}/lists")
    def lists_new(body: ListNew) -> dict[str, Any]:
        with _list_writer() as c:
            return {"ok": True, **listedit.create(c, body.name, body.color, body.ids)}

    @app.post(f"{API}/lists/order")
    def lists_order(body: ListOrder) -> dict[str, Any]:
        with _list_writer() as c:
            return {"ok": True, **listedit.reorder(c, body.ids, body.moved)}

    @app.post(f"{API}/lists/membership")
    def lists_membership(body: ListIds) -> dict[str, Any]:
        with _conn() as c, _snapshot(c):
            return {"ok": True, **listedit.membership(c, body.ids)}

    @app.post(f"{API}/lists/undo")
    def lists_undo(body: TagUndo) -> dict[str, Any]:
        with _list_writer() as c:
            return {"ok": True, **listedit.undo(c, body.change)}

    @app.patch(f"{API}/lists/{{list_id}}")
    def lists_edit(body: ListEdit, list_id: int = PathParam(ge=1, le=MAX_ID)) -> dict[str, Any]:
        with _list_writer() as c:
            return {"ok": True, **listedit.update(c, list_id, body.name, body.color)}

    @app.delete(f"{API}/lists/{{list_id}}")
    def lists_delete(list_id: int = PathParam(ge=1, le=MAX_ID)) -> dict[str, Any]:
        with _list_writer() as c:
            return {"ok": True, **listedit.delete(c, list_id)}

    @app.post(f"{API}/lists/{{list_id}}/items")
    def lists_items(body: ListItems, list_id: str = PathParam(pattern=r"^(?:fav|[1-9][0-9]{0,17})$")) -> dict[str, Any]:
        with _list_writer() as c:
            return {"ok": True, **listedit.change(c, list_id, body.action, body.ids)}

    @app.post(f"{API}/favorites")
    def favorites(body: ListItems) -> dict[str, Any]:
        if body.action not in ("add", "remove", "toggle"):
            raise HTTPException(400, "Favourites take add, remove or toggle.")
        with _list_writer() as c:
            return {"ok": True, **listedit.change(c, listedit.FAV, body.action, body.ids)}

    @app.get(f"{API}/books")
    def books_list() -> dict[str, Any]:
        with _conn() as c:
            books = review.list_books(c)
            cards = book_cards(c, [b["id"] for b in books])
            return {"ok": True, "books": [{**b, **cards[b["id"]]} for b in books]}

    @app.get(f"{API}/books/{{book_id}}/review")
    def book_review_get(book_id: int = PathParam(ge=0, le=MAX_ID)) -> dict[str, Any]:
        with _conn() as c:
            d = book_review(c, book_id)
            return {"ok": True, **d, **book_cards(c, [book_id])[book_id]}

    @app.post(f"{API}/books/{{book_id}}/review")
    def book_review_post(body: BookDecision, book_id: int = PathParam(ge=0, le=MAX_ID)) -> dict[str, Any]:
        change: dict[str, Any] = {}
        if body.accepted is not None:
            change["accepted"] = body.accepted
        if body.reference_auto:
            change["reference"] = None
        elif body.reference is not None:
            change["reference"] = body.reference
        if body.text_pages is not None:
            change["text_pages"] = body.text_pages
        with _write() as c:
            decision = review.decide_book(c, book_id, **change)
        return {"ok": True, "decision": decision}

    @app.post(f"{API}/books/{{book_id}}/pair")
    def book_pair(body: PairDecision, book_id: int = PathParam(ge=0, le=MAX_ID)) -> dict[str, Any]:
        with _write() as c:
            review.decide_pair(c, book_id, body.left, body.right, body.join)
        return {"ok": True}

    @app.post(f"{API}/books/{{book_id}}/evolution")
    def book_evolution(body: EvolutionDecision, book_id: int = PathParam(ge=0, le=MAX_ID)) -> dict[str, Any]:
        with _write() as c:
            review.decide_evolution(c, book_id, body.a, body.b, body.related)
        return {"ok": True}

    @app.post(f"{API}/review/items/{{item_id}}")
    def item_review(body: ItemDecision, item_id: int = PathParam(ge=0, le=MAX_ID)) -> dict[str, Any]:
        with _write() as c:
            review.decide_item(c, item_id, body.mode, body.boxes, body.drop)
        return {"ok": True}

    @app.post(f"{API}/update")
    def start_update(do_import: bool = True) -> JSONResponse:
        # the user's pause of the descriptions stays: Resume ends it, not an Update
        if not update.start(do_import):
            return JSONResponse({"ok": False, "error": "An update is already running.", "update": update.state},
                                status_code=409)
        return JSONResponse({"ok": True, "update": update.state}, status_code=202)

    app.include_router(server_add.router(server_add.Adds(box, new_files, update.add, update.cancel, library_bytes,
                                                         update.wake if resume_adds else update.busy), API))

    @app.get(f"{API}/progress")
    def progress() -> dict[str, Any]:
        with _conn() as c:
            jobs.load_stages()
            st = jobs.status(c)
            waiting = (describer.waiting_state() if describer is not None
                       else "waiting_update" if update.state.get("running") else "waiting_app")
            desc = _descriptions(c, st["stages"].get("describe") or {}, waiting, describer)

        # descriptions (an opt-in stage) report apart: their queue, waiting for
        # `vl caption run` or paused, is not "processing" and has no part in the time left
        return {"ok": True, "update": update.state, "queue": st["stages"], "eta_min": st["eta_min"],
                "runner": st["runner"], "last_import": st.get("last_import"), "last_ingest": st.get("last_ingest"),
                "descriptions": desc, "import": _import_mode()}

    @app.post(f"{API}/descriptions/pause")
    def descriptions_pause() -> dict[str, Any]:
        """The user's pause: the run stops within seconds and no run starts again
        until Resume (or `vl caption run`)."""
        _DESC_COUNTS["at"] = 0.0
        return {"ok": True, "was_running": describe.request_stop()}

    @app.post(f"{API}/descriptions/resume")
    def descriptions_resume() -> dict[str, Any]:
        """End the user's pause; the app starts its description run within seconds."""
        was = describe.resume()
        if describer is not None:
            describer.wake(now=True)
        _DESC_COUNTS["at"] = 0.0
        return {"ok": True, "was_paused": was}

    @app.get(f"{API}/stats")
    def stats_page(request: Request, fresh: bool = False) -> dict[str, Any]:
        # a recount walks the whole folder: only the app's own page may ask for one (header)
        return {"ok": True, **stats.get(fresh and request.headers.get(HEADER) == "1")}

    @app.post(f"{API}/shutdown")
    def shutdown() -> dict[str, Any]:
        if on_shutdown is None:
            raise HTTPException(409, "This server cannot be stopped from here.")
        close_adds()  # at once: an upload would hold up the exit
        on_shutdown()  # the lifespan exit stops a running update cleanly (up to STOP_WAIT_S)
        return {"ok": True, "eject": server_library.eject()}  # a drive to remove safely afterwards

    app.include_router(server_library.router(server_library.Server(_conn, _write, running_now), API))
    app.include_router(server_copy.router(_conn, copies, API))
    app.include_router(server_guide.router(server_guide.Guide(_conn, box, update.add, library_bytes, downloads), API))

    @app.api_route(f"{API}/{{rest:path}}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
                   include_in_schema=False)
    def no_such_api(request: Request, rest: str) -> None:
        """Registered last: an unknown /api path is a 404 (a known one with the wrong method a
        405), never the web page."""
        allow: set[str] = set()
        for r in app.routes:
            rx = getattr(r, "path_regex", None)
            if getattr(r, "endpoint", None) is not no_such_api and rx is not None and rx.match(request.url.path):
                allow |= set(getattr(r, "methods", None) or ())
        if allow:
            raise HTTPException(405, "Method Not Allowed", headers={"Allow": ", ".join(sorted(allow))})
        raise HTTPException(404, "Not Found")

    dist = web_dist()
    if (dist / "index.html").is_file():
        app.mount("/", WebFiles(directory=str(dist), html=True), name="web")
    else:
        @app.get("/", response_class=HTMLResponse)
        def index() -> str:
            return _placeholder()

    return app


# ------------------------------------------------------------------ serve

def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes  # noqa: PLC0415

        k = ctypes.windll.kernel32  # type: ignore[attr-defined]
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _server_there() -> dict[str, Any] | None:
    """The library server that data/server.json names, when it answers. ``other``: the folder it
    really belongs to, when that is not this one."""
    f = server_state_file()
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not (isinstance(d, dict) and _pid_alive(int(d.get("pid", 0)))):
        return None
    try:  # a reused process id after a crash or reboot is not the library: ask it
        import urllib.request  # noqa: PLC0415

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy
        with opener.open(f"http://127.0.0.1:{int(d.get('port', 0))}{API}/health", timeout=2) as r:
            h = json.loads(r.read().decode("utf-8"))
        if h.get("app") != "Visual Library":
            return None
        # a folder that was copied while the library was open brought its server.json along: that
        # server belongs to the other folder
        return d if paths.same_real_path(str(h.get("root") or paths.root()), paths.root()) else {**d, "other": str(h["root"])}
    except (OSError, ValueError):
        return None


def running_server() -> dict[str, Any] | None:
    """The server another `vl serve` started for this folder (None if not running)."""
    d = _server_there()
    return d if d is not None and "other" not in d else None


def other_folder() -> bool:
    """Does data/server.json name the running server of another library folder?"""
    return "other" in (_server_there() or {})


# exit codes of vl serve that Windows itself never ends with (5 would be its "access is denied")
PORT_BUSY = 75  # its ports are taken (Start Library.bat says so)
NOT_HERE = 76  # the library cannot be opened in this place now (the text says why and what to do)
DAILY_CHECK_S = 3600.0  # while the app runs, look once an hour whether a new day needs its zip


def _daily_backup(stopped: threading.Event) -> None:
    """The daily user data zip, made in the background while the app runs."""
    from . import backup  # noqa: PLC0415

    while not stopped.is_set():
        try:
            c = db.connect()
            try:
                r = backup.daily(c)
            finally:
                c.close()
            if r.get("made"):
                LOG.info("daily backup: %s", r["made"])
        except Exception:  # noqa: BLE001 - a failed backup must not stop the app; vl doctor shows its age
            LOG.exception("daily backup failed")
        stopped.wait(DAILY_CHECK_S)


def serve(port: int | None = None, open_browser: bool = False, write_state: bool = True,
          say: Callable[[str], None] = print) -> int:
    """Run the server in this process until stopped (Ctrl+C, /api/shutdown)."""
    why = opening.refusal()
    if why:
        say(why)
        return NOT_HERE
    if not write_state:  # vl smoke: it only reads, also beside the running app
        return _serve(port, open_browser, write_state, say)
    # One running library for each folder. Windows gives the lock back when its process ends,
    # however that ends, so nothing stale stays behind or travels with a stick.
    lock, until, told_so = jobs._Lock(paths.data_dir() / "serve.lock"), time.monotonic() + START_WAIT_S, False  # noqa: SLF001
    while True:
        other = running_server()
        if other:
            say(f"The library is already running at {other.get('url')} (pid {other.get('pid')}).")
            if open_browser and other.get("url"):
                from . import launcher  # noqa: PLC0415

                launcher.open_app(str(other["url"]))
            return 0
        try:
            lock.acquire()
            break
        except jobs.Busy:  # it is still starting, or closing at the moment
            if time.monotonic() > until:
                say("The library is being started in another window already, and that takes longer than usual. Look for that window "
                    "in the taskbar and wait for it, or close it and start again.")
                return NOT_HERE
            if not told_so:
                say("The library is being started already, or it is just closing. One moment...")
            told_so = True
            time.sleep(0.5)
    try:
        return _serve(port, open_browser, write_state, say)
    finally:
        lock.release()


def _serve(port: int | None, open_browser: bool, write_state: bool, say: Callable[[str], None]) -> int:
    import uvicorn  # noqa: PLC0415

    s = config.settings()  # refuses any server.host other than 127.0.0.1
    host = s.host
    look = dbcheck.reason(opening.new_place()) if write_state else None  # asked before the database is opened
    try:
        conn = db.open_db()  # migrates first (with its backup), so requests read the current schema
        try:
            tagedit.sync_single_facets(conn)  # the one-value facets of autotag.yaml
        finally:
            conn.close()
    except sqlite3.Error as e:
        if not dbcheck.is_damage(e):
            raise  # locked, or the drive is gone: that says nothing about the database
        dbcheck.remember(str(e), dbcheck.kind_of(e))
        say(dbcheck.text())
        return NOT_HERE
    wanted, sock = port or s.port, opening.take_port(host, port or s.port, only=port is not None)
    if sock is None:
        say(f"Port {wanted} is in use by another program. Choose another: vl serve --port N "
            "(or change server.port in library.toml).")
        return PORT_BUSY
    port = int(sock.getsockname()[1])
    if port != wanted:  # another library is open, for example the main one while this is a copy
        say(f"Port {wanted} is in use, so this library uses {port}.")
    url = f"http://{host}:{port}/"
    server: uvicorn.Server | None = None

    def stop() -> None:
        if server is not None:
            server.should_exit = True
        try:  # at once, not only when the last request has ended: Windows waits 5 s for a window that is closed
            app.state.signal_stop()
        except Exception:  # noqa: BLE001 - the drive is gone
            LOG.exception("closing")

    app = create_app(port, on_shutdown=stop, background_descriptions=write_state and not paths.testing(),
                     resume_adds=write_state)
    cfg = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False, lifespan="on",
                         timeout_graceful_shutdown=2)
    server = uvicorn.Server(cfg)
    state = server_state_file()
    if write_state:
        opening.arrived()
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"pid": os.getpid(), "port": port, "url": url, "started_at": db.now()}),
                         encoding="utf-8")
    say(f"Visual Library is running at {url} (Ctrl+C stops it).")
    if open_browser:
        from . import launcher  # noqa: PLC0415

        threading.Timer(1.0, lambda: launcher.open_app(url)).start()
    backups_stop, ended = threading.Event(), threading.Event()
    opening.when_the_window_closes(stop, ended)
    background: list[threading.Thread | None] = []
    if write_state:
        background.append(threading.Thread(target=_daily_backup, args=(backups_stop,), name="vl-daily-backup", daemon=True))
        background[0].start()
        background.append(dbcheck.start(look, backups_stop))
        opening.watch_folder(app.state.gone, stop, ended)
    try:
        server.run(sockets=[sock])
    finally:
        sock.close()
        backups_stop.set()
        if write_state:
            for t in background:
                if t is not None:
                    t.join(10)  # it may be reading the database right now
            opening.leave()
            try:
                d = json.loads(state.read_text(encoding="utf-8"))
                if d.get("pid") == os.getpid():
                    state.unlink()
            except (OSError, ValueError):
                pass
        ended.set()
    return 0
