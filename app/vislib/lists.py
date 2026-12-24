"""The user's own lists and Favourites.

The user makes lists ('To draw', 'Liked', ...) with a name, a colour and a place in the
order, and puts pictures in them: one picture or a selection, a picture in any number of
lists. Favourites is a built-in list (key F, a heart): it cannot be renamed, recoloured or
deleted and keeps no manual order (newest added first).

Storage (migration 0008): ``collections`` (name, name_key, color c1..c8, position),
``collection_items`` (list, picture, position, added_at; a new member gets the list's lowest
position minus 1, so it shows first in "My order") and ``favorites`` (picture, added_at). The
UI calls them lists ("Collection" already names folder collections). A book's root item is
refused, as tag editing refuses it; every other kind (a page, a spread, a picture cut from a
page, a video) is its own member, so what the user looks at is what goes in.

Every change works like tag editing: it runs in transactions of ``CHUNK`` pictures,
refreshes the user data export (``data/userdata/userdata.json``) and can be undone: the server
keeps the last ``UNDO_KEEP`` changes in memory with each touched row's state before and
after; only the newest can be undone, and rows that changed since are refused (409).
Removing a picture from a list or deleting a list never touches the picture.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from . import backup, db, log

FAV = "fav"  # Favourites' key in the API (a list's key is its id)
FAV_NAME = "Favourites"
COLORS = tuple(f"c{i}" for i in range(1, 9))  # palette keys; the web app maps them to muted colours
MAX_NAME = 60
MAX_INPUT = 500
MAX_IDS = 100_000
CHUNK = 500  # pictures per transaction
UNDO_KEEP = 20
ACTIONS = ("add", "remove", "toggle", "top", "bottom")
NOT_LISTED = ("book",)  # a book's root item is not a picture
GRID_KINDS = ("image", "video", "book_page", "spread", "page_region", "video_frame")  # what the grid shows
RESERVED = frozenset({db.fold("Favourites"), db.fold("Favorites")})
# a list's grid shows every member the user put there, pages hidden elsewhere (cut into
# pictures, under a spread, text only) too; only files that are gone can't be shown
SHOWN = "i.hidden_reason IS NOT 'gone'"
GONE = "This list no longer exists."
BOOK_REFUSED = "A book itself can't go in a list: add its pages or pictures."
LOG = log.get("vislib.lists")


class ListError(ValueError):
    """A request the rules refuse (the API answers 400 with the message)."""


class NameTaken(ListError):
    """Another list has this name (case and accents folded; the API answers 409)."""


class UndoError(RuntimeError):
    """The change cannot be undone (the API answers 409)."""


# ------------------------------------------------------------------ names and keys

def _clean(text: str) -> str:
    t = unicodedata.normalize("NFC", str(text))
    t = "".join(" " if unicodedata.category(ch)[0] in ("C", "Z") else ch for ch in t)
    return re.sub(r"\s+", " ", t).strip()


def check_name(conn: sqlite3.Connection, name: str, own_id: int | None = None) -> tuple[str, str]:
    """(name, name_key) as stored. ListError for an empty, too long or reserved name;
    NameTaken when another list has it (any case or accents)."""
    n = _clean(name)
    if not n:
        raise ListError("Type a name for the list.")
    if len(n) > MAX_NAME:
        raise ListError(f"A list name can be at most {MAX_NAME} characters long.")
    key = db.fold(n)
    if key in RESERVED:
        raise ListError(f"{FAV_NAME} is the built-in list; choose another name.")
    row = conn.execute("SELECT id, name FROM collections WHERE name_key = ?", (key,)).fetchone()
    if row is not None and int(row[0]) != own_id:
        raise NameTaken(f'A list called "{row[1]}" already exists.')
    return n, key


def list_key(value: str | int) -> int:
    """The internal key of a list: 0 for Favourites, else the list's id. ListError otherwise."""
    if isinstance(value, int) and not isinstance(value, bool):
        if value >= 1:
            return value
    elif isinstance(value, str):
        v = value.strip().lower()
        if v == FAV:
            return 0
        if v.isdigit() and 1 <= int(v) <= 2**62:
            return int(v)
    raise ListError("A list is named by its number or 'fav'.")


def _api_key(lkey: int) -> str | int:
    return FAV if lkey == 0 else lkey


def _shown(name: str, lkey: int) -> str:
    return FAV_NAME if lkey == 0 else f'"{name}"'


def existing_items(conn: sqlite3.Connection, ids: Iterable[int], books: bool = False) -> list[int]:
    """The ids that name pictures of the library (order kept, duplicates and book roots
    dropped); with ``books``, only the book roots among them."""
    want = list(dict.fromkeys(int(i) for i in ids))
    have: set[int] = set()
    for k in range(0, len(want), CHUNK):
        part = want[k:k + CHUNK]
        have.update(int(r[0]) for r in conn.execute(
            f"SELECT id FROM items WHERE id IN ({','.join('?' * len(part))}) "  # noqa: S608
            f"AND kind {'' if books else 'NOT '}IN ({','.join('?' * len(NOT_LISTED))})", [*part, *NOT_LISTED]))
    return [i for i in want if i in have]


# ------------------------------------------------------------------ reading

def overview(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every list in the user's order with its counts (pictures its grid shows: every member,
    hidden pages too, since the user put them there; members it can't show: files that are gone) and its
    cover (the first picture in My order with a thumbnail), plus Favourites. One grouped pass
    per table."""
    marks = ",".join("?" * len(GRID_KINDS))
    counts: dict[int, tuple[int, int]] = {}
    for r in conn.execute(
            f"SELECT ci.collection_id, sum({SHOWN} AND i.kind IN ({marks})), sum(NOT {SHOWN}) "  # noqa: S608
            "FROM collection_items ci JOIN items i ON i.id = ci.item_id GROUP BY 1", GRID_KINDS):
        counts[int(r[0])] = (int(r[1] or 0), int(r[2] or 0))
    lists = []
    for r in conn.execute("SELECT id, name, color, position, created_at FROM collections ORDER BY position, id").fetchall():
        lid = int(r[0])
        n, hidden = counts.get(lid, (0, 0))
        # the cover: the first picture in My order with a thumbnail (the (list, position) index
        # walks from the top, so this stops at the first fit instead of ranking every member)
        cover = conn.execute(
            "SELECT ci.item_id FROM collection_items ci JOIN items i ON i.id = ci.item_id "  # noqa: S608
            f"WHERE ci.collection_id = ? AND {SHOWN} AND i.kind IN ({marks}) AND EXISTS (SELECT 1 FROM stage_versions sv "
            "WHERE sv.item_id = i.id AND sv.stage = 'thumb') ORDER BY ci.position, ci.added_at DESC, ci.item_id LIMIT 1",
            (lid, *GRID_KINDS)).fetchone() if n else None
        lists.append({"id": lid, "name": str(r[1]), "color": str(r[2]) if r[2] in COLORS else COLORS[0],
                      "position": float(r[3]), "count": n, "hidden": hidden, "cover": int(cover[0]) if cover else None,
                      "created_at": r[4]})
    f = conn.execute(f"SELECT sum({SHOWN} AND i.kind IN ({marks})), sum(NOT {SHOWN}) FROM favorites fv "  # noqa: S608
                     "JOIN items i ON i.id = fv.item_id", GRID_KINDS).fetchone()
    cover = conn.execute(
        f"SELECT fv.item_id FROM favorites fv JOIN items i ON i.id = fv.item_id JOIN stage_versions sv "  # noqa: S608
        f"ON sv.item_id = i.id AND sv.stage = 'thumb' WHERE {SHOWN} AND i.kind IN ({marks}) "
        "ORDER BY fv.added_at DESC, fv.item_id DESC LIMIT 1", GRID_KINDS).fetchone()
    return {"lists": lists, "fav": {"count": int(f[0] or 0), "hidden": int(f[1] or 0),
                                    "cover": int(cover[0]) if cover else None}}


def membership(conn: sqlite3.Connection, ids: Iterable[int]) -> dict[str, Any]:
    """How many of these pictures each list (and Favourites) holds: the picker's ticks."""
    items = existing_items(conn, ids)
    per: dict[int, int] = {}
    fav = 0
    for k in range(0, len(items), CHUNK):
        part = items[k:k + CHUNK]
        marks = ",".join("?" * len(part))
        for r in conn.execute(f"SELECT collection_id, count(*) FROM collection_items WHERE item_id IN ({marks}) "  # noqa: S608
                              "GROUP BY 1", part):
            per[int(r[0])] = per.get(int(r[0]), 0) + int(r[1])
        fav += int(conn.execute(f"SELECT count(*) FROM favorites WHERE item_id IN ({marks})", part).fetchone()[0])  # noqa: S608
    return {"total": len(items), "fav": fav, "lists": {str(k): v for k, v in per.items()}}


def item_lists(conn: sqlite3.Connection, item_id: int) -> tuple[bool, list[dict[str, Any]]]:
    """Is the picture a favourite, and the lists that hold it (in the user's order)."""
    fav = conn.execute("SELECT 1 FROM favorites WHERE item_id = ?", (item_id,)).fetchone() is not None
    rows = [{"id": int(r[0]), "name": str(r[1]), "color": str(r[2]) if r[2] in COLORS else COLORS[0]}
            for r in conn.execute("SELECT c.id, c.name, c.color FROM collection_items ci JOIN collections c "
                                  "ON c.id = ci.collection_id WHERE ci.item_id = ? ORDER BY c.position, c.id", (item_id,))]
    return fav, rows


# ------------------------------------------------------------------ changes

State = tuple[Any, ...]
Row = tuple[str, int, int, "State | None", "State | None"]  # kind (m member, l list), list key, item, before, after


@dataclass
class Change:
    id: str
    label: str
    db: str
    gen: int = 0  # the user data's restore count when it was made (a restore makes it stale)
    rows: list[Row] = field(default_factory=list)
    at: float = field(default_factory=time.time)


_UNDO: deque[Change] = deque(maxlen=UNDO_KEEP)
_UNDO_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()  # one list change at a time (an undo checks against a settled state)


def _member(conn: sqlite3.Connection, lkey: int, item: int) -> State | None:
    """(position, added_at) of a picture in a list, or None. Favourites have no position (0)."""
    if lkey == 0:
        r = conn.execute("SELECT added_at FROM favorites WHERE item_id = ?", (item,)).fetchone()
        return (0.0, str(r[0])) if r else None
    r = conn.execute("SELECT position, added_at FROM collection_items WHERE collection_id = ? AND item_id = ?",
                     (lkey, item)).fetchone()
    return (float(r[0]), str(r[1])) if r else None


def _write_member(conn: sqlite3.Connection, lkey: int, item: int, state: State | None) -> None:
    if lkey == 0:
        conn.execute("DELETE FROM favorites WHERE item_id = ?", (item,))
        if state is not None:
            conn.execute("INSERT INTO favorites (item_id, added_at) VALUES (?, ?)", (item, state[1]))
        return
    conn.execute("DELETE FROM collection_items WHERE collection_id = ? AND item_id = ?", (lkey, item))
    if state is not None:
        conn.execute("INSERT INTO collection_items (collection_id, item_id, position, added_at) VALUES (?, ?, ?, ?)",
                     (lkey, item, state[0], state[1]))


def _set_member(conn: sqlite3.Connection, ch: Change, lkey: int, item: int, after: State | None) -> None:
    before = _member(conn, lkey, item)
    if before == after:
        return
    _write_member(conn, lkey, item, after)
    ch.rows.append(("m", lkey, item, before, after))


def _list_row(conn: sqlite3.Connection, lid: int) -> State | None:
    r = conn.execute("SELECT name, name_key, color, position, created_at, updated_at FROM collections WHERE id = ?",
                     (lid,)).fetchone()
    return (str(r[0]), str(r[1]), str(r[2]), float(r[3]), str(r[4]), str(r[5])) if r else None


def _write_list(conn: sqlite3.Connection, lid: int, state: State | None) -> None:
    if state is None:
        conn.execute("DELETE FROM collections WHERE id = ?", (lid,))  # its members went before (recorded)
        return
    conn.execute("INSERT INTO collections (id, name, name_key, color, position, created_at, updated_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET name = excluded.name, "
                 "name_key = excluded.name_key, color = excluded.color, position = excluded.position, "
                 "created_at = excluded.created_at, updated_at = excluded.updated_at", (lid, *state))


def _set_list(conn: sqlite3.Connection, ch: Change, lid: int, after: State | None) -> None:
    before = _list_row(conn, lid)
    if before == after:
        return
    _write_list(conn, lid, after)
    ch.rows.append(("l", lid, 0, before, after))


def _current(conn: sqlite3.Connection, row: Row) -> State | None:
    kind, lkey, item = row[0], row[1], row[2]
    return _member(conn, lkey, item) if kind == "m" else _list_row(conn, lkey)


def _patch(rows: list[Row], undo: bool = False) -> list[dict[str, Any]]:
    """What changed in which list, for the grid's tiles: pictures that came in or went out."""
    out: dict[int, dict[str, Any]] = {}
    for kind, lkey, item, before, after in rows:
        if kind != "m":
            continue
        b, a = (after, before) if undo else (before, after)
        if (b is None) == (a is None):
            continue  # moved inside the list
        p = out.setdefault(lkey, {"list": _api_key(lkey), "add": [], "remove": []})
        p["add" if b is None else "remove"].append(item)
    return list(out.values())


def _moved(rows: list[Row]) -> list[str | int]:
    """The lists whose order changed (pictures moved inside them): their grid must be read again."""
    out: list[str | int] = []
    for kind, lkey, _item, before, after in rows:
        if kind == "m" and before is not None and after is not None and _api_key(lkey) not in out:
            out.append(_api_key(lkey))
    return out


def _push(conn: sqlite3.Connection, ch: Change) -> None:
    if ch.rows:
        with _UNDO_LOCK:
            _UNDO.append(ch)
        export(conn)


def _restores(conn: sqlite3.Connection) -> int:
    return backup._setting_int(conn, backup.RESTORES_KEY)


def _new_change(conn: sqlite3.Connection) -> Change:
    return Change(id=uuid.uuid4().hex[:12], label="", db=str(db.db_path()), gen=_restores(conn))


def _chunks(conn: sqlite3.Connection, ch: Change, items: list[int], one: Any) -> BaseException | None:
    """Run ``one(item)`` for every picture, ``CHUNK`` per transaction. A chunk that fails is
    rolled back; when others were saved before it, they stay (and can be undone) and the error
    is returned, else it is raised."""
    for k in range(0, len(items), CHUNK):
        start = len(ch.rows)
        try:
            with db.transaction(conn):
                for item in items[k:k + CHUNK]:
                    one(item)
        except BaseException as e:
            del ch.rows[start:]
            if not ch.rows or not isinstance(e, Exception):
                raise
            LOG.exception("lists: a chunk failed after %d rows were saved", len(ch.rows))
            return e
    return None


def _n(n: int) -> str:
    return f"{n:,} picture{'' if n == 1 else 's'}"


def _result(conn: sqlite3.Connection, ch: Change, error: BaseException | None, **extra: Any) -> dict[str, Any]:
    if error is not None:
        ch.label = f"Only partly saved: {ch.label}"
    _push(conn, ch)
    out: dict[str, Any] = {"change": ch.id if ch.rows else None, "label": ch.label, "patch": _patch(ch.rows), **extra}
    if error is not None:
        out["partial"] = True
        out["error"] = f"The change stopped part way ({error}); what was saved before it can be undone."
    LOG.info("lists: %s (%d rows)", ch.label, len(ch.rows))
    return out


def _next_color(conn: sqlite3.Connection) -> str:
    r = conn.execute("SELECT color FROM collections ORDER BY id DESC LIMIT 1").fetchone()
    if r is None or r[0] not in COLORS:
        return COLORS[0]
    return COLORS[(COLORS.index(r[0]) + 1) % len(COLORS)]


def _color(value: str | None) -> str | None:
    if value is None:
        return None
    if value not in COLORS:
        raise ListError(f"A colour is one of {', '.join(COLORS)}.")
    return value


def create(conn: sqlite3.Connection, name: str, color: str | None = None,
           ids: list[int] | None = None) -> dict[str, Any]:
    """A new list at the end of the order (with the next colour unless one is given), and,
    with ``ids``, those pictures in it: one change, one Undo."""
    color = _color(color)
    if ids is not None and len(ids) > MAX_IDS:
        raise ListError(f"At most {MAX_IDS:,} pictures at a time.")
    items = existing_items(conn, ids) if ids else []
    if ids and not items:
        if existing_items(conn, ids, books=True):
            raise ListError(BOOK_REFUSED)
        raise LookupError("This picture is not in the library." if len(ids) == 1 else "None of these pictures is in the library.")
    with _WRITE_LOCK:
        name, key = check_name(conn, name)
        ch = _new_change(conn)
        now = db.now()
        with db.transaction(conn):
            pos = conn.execute("SELECT coalesce(max(position), 0) + 1 FROM collections").fetchone()[0]
            lid = 1 + max(int(conn.execute("SELECT coalesce(max(id), 0) FROM collections").fetchone()[0]),
                          backup._setting_int(conn, backup.LAST_LIST_KEY))
            conn.execute("INSERT INTO collections (id, name, name_key, color, position, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", (lid, name, key, color or _next_color(conn), float(pos), now, now))
            backup._set_setting(conn, backup.LAST_LIST_KEY, lid)
            ch.rows.append(("l", lid, 0, None, _list_row(conn, lid)))
        error = None
        if items:
            base = -float(len(items))  # the first picture on top, the rest in the order given
            pos_of = {item: base + k for k, item in enumerate(items)}
            error = _chunks(conn, ch, items, lambda item: _set_member(conn, ch, lid, item, (pos_of[item], now)))
        added = sum(1 for r in ch.rows if r[0] == "m")
        ch.label = f'Made list "{name}"' + (f" and added {_n(added)}" if added else "")
        row = _list_row(conn, lid)
        return _result(conn, ch, error, id=lid, name=name, color=row[2] if row else color, added=added, already=0,
                       action="add", list=lid)


def update(conn: sqlite3.Connection, lid: int, name: str | None = None, color: str | None = None) -> dict[str, Any]:
    """Rename or recolour a list."""
    color = _color(color)
    with _WRITE_LOCK:
        old = _list_row(conn, lid)
        if old is None:
            raise LookupError(GONE)
        new_name, new_key = check_name(conn, name, own_id=lid) if name is not None else (old[0], old[1])
        new_color = color or old[2]
        if (new_name, new_color) == (old[0], old[2]):
            return {"change": None, "label": "Nothing to change", "patch": [], "id": lid, "name": old[0], "color": old[2]}
        ch = _new_change(conn)
        with db.transaction(conn):
            _set_list(conn, ch, lid, (new_name, new_key, new_color, old[3], old[4], db.now()))
        if new_name != old[0]:
            ch.label = f'Renamed "{old[0]}" to "{new_name}"'
        else:
            ch.label = f'Changed the colour of "{new_name}"'
        return _result(conn, ch, None, id=lid, name=new_name, color=new_color)


def reorder(conn: sqlite3.Connection, ids: list[int], moved: int | None = None) -> dict[str, Any]:
    """Put the lists in this order (lists not named keep their order, after them). ``moved``:
    the list the user moved (Move up, Move down, a drag), named in the message."""
    with _WRITE_LOCK:
        rows = [(int(r[0]), str(r[1])) for r in conn.execute("SELECT id, name FROM collections ORDER BY position, id")]
        have = {r[0] for r in rows}
        want = list(dict.fromkeys(int(i) for i in ids))
        missing = [i for i in want if i not in have]
        if missing:
            raise LookupError("One of these lists no longer exists.")
        order = want + [r[0] for r in rows if r[0] not in set(want)]
        ch = _new_change(conn)
        with db.transaction(conn):
            for k, lid in enumerate(order, start=1):
                old = _list_row(conn, lid)
                if old is not None and old[3] != float(k):
                    _set_list(conn, ch, lid, (*old[:3], float(k), old[4], old[5]))
        if not ch.rows:
            return {"change": None, "label": "The lists are in this order already", "patch": []}
        names = {r[0]: r[1] for r in rows}
        old = [r[0] for r in rows]
        # one list moved (Move up or down, a drag): name it
        one = [lid for lid in old if old.index(lid) != order.index(lid)
               and [x for x in old if x != lid] == [x for x in order if x != lid]]
        if moved in one or (moved is None and one):
            ch.label = f'Moved "{names[moved if moved in one else one[0]]}"'
        else:
            ch.label = "Changed the order of the lists"
        return _result(conn, ch, None)


def delete(conn: sqlite3.Connection, lid: int) -> dict[str, Any]:
    """Delete a list: its pictures stay in the library. Undo brings back the name, colour,
    place, members, their order and when they were added."""
    with _WRITE_LOCK:
        old = _list_row(conn, lid)
        if old is None:
            raise LookupError(GONE)
        members = [int(r[0]) for r in conn.execute(
            "SELECT item_id FROM collection_items WHERE collection_id = ? ORDER BY position, item_id", (lid,))]
        ch = _new_change(conn)
        error = _chunks(conn, ch, members, lambda item: _set_member(conn, ch, lid, item, None))
        if error is None:
            try:
                with db.transaction(conn):
                    _set_list(conn, ch, lid, None)
            except Exception as e:
                if not ch.rows:
                    raise
                error = e
        n = len(members)
        ch.label = f'Deleted "{old[0]}".' + (f" Its {_n(n)} {'stays' if n == 1 else 'stay'} in the library." if n else "")
        return _result(conn, ch, error, id=lid, name=old[0])


def change(conn: sqlite3.Connection, which: str | int, action: str, ids: list[int]) -> dict[str, Any]:
    """Add, remove, toggle (all in: remove, else add the missing ones), or move to the top or
    the bottom of a list (not Favourites) these pictures."""
    lkey = list_key(which)
    if action not in ACTIONS:
        raise ListError(f"Unknown action {action!r}.")
    if lkey == 0 and action in ("top", "bottom"):
        raise ListError(f"{FAV_NAME} keep the order they were added in.")
    if len(ids) > MAX_IDS:
        raise ListError(f"At most {MAX_IDS:,} pictures at a time.")
    items = existing_items(conn, ids)
    if not items:
        if ids and existing_items(conn, ids, books=True):
            raise ListError(BOOK_REFUSED)
        raise LookupError("This picture is not in the library." if len(ids) == 1 else "None of these pictures is in the library.")
    with _WRITE_LOCK:
        try:
            return _change(conn, lkey, action, items)
        except sqlite3.IntegrityError as e:  # the list went away between our check and the write
            if lkey and _list_row(conn, lkey) is None:
                raise LookupError(GONE) from e
            raise


def _change(conn: sqlite3.Connection, lkey: int, action: str, items: list[int]) -> dict[str, Any]:
    if lkey:
        row = _list_row(conn, lkey)
        if row is None:
            raise LookupError(GONE)
        name = row[0]
    else:
        name = FAV_NAME
    shown = _shown(name, lkey)
    have = _members_of(conn, lkey, items)
    if action == "toggle":
        action = "remove" if len(have) == len(items) else "add"
    ch = _new_change(conn)
    now = db.now()
    error: BaseException | None = None
    one_pic = len(items) == 1
    if action == "add":
        new = [i for i in items if i not in have]
        already = len(items) - len(new)
        if new:
            low = _bound(conn, lkey, "min")
            pos_of = {item: low - len(new) + k for k, item in enumerate(new)}
            error = _chunks(conn, ch, new, lambda item: _set_member(conn, ch, lkey, item, (pos_of[item] if lkey else 0.0, now)))
        n = sum(1 for r in ch.rows if r[0] == "m")
        if not n:
            ch.label = f"Already in {shown}" if one_pic else f"Every selected picture is in {shown} already"
        elif one_pic:
            ch.label = f"Added to {shown}"
        else:
            ch.label = f"Added {_n(n)} to {shown}" + (f" ({already:,} {'was' if already == 1 else 'were'} already there)" if already else "")
        return _result(conn, ch, error, action="add", list=_api_key(lkey), added=n, already=already)
    if action == "remove":
        gone = [i for i in items if i in have]
        if gone:
            error = _chunks(conn, ch, gone, lambda item: _set_member(conn, ch, lkey, item, None))
        n = sum(1 for r in ch.rows if r[0] == "m")
        if not n:
            ch.label = f"Not in {shown}" if one_pic else f"No selected picture is in {shown}"
        else:
            ch.label = f"Removed from {shown}" if one_pic else f"Removed {_n(n)} from {shown}"
        return _result(conn, ch, error, action="remove", list=_api_key(lkey), removed=n)
    # top or bottom: the members among them, keeping their order in the list
    moving = sorted((have[i][0], i) for i in items if i in have)
    if moving:
        if action == "top":
            base = _bound(conn, lkey, "min") - len(moving)
        else:
            base = _bound(conn, lkey, "max") + 1
        pos_of = {item: base + k for k, (_p, item) in enumerate(moving)}
        error = _chunks(conn, ch, [m[1] for m in moving],
                        lambda item: _set_member(conn, ch, lkey, item, (pos_of[item], have[item][1])))
    n = sum(1 for r in ch.rows if r[0] == "m")
    where = "top" if action == "top" else "bottom"
    if not n:
        ch.label = f"Already at the {where} of {shown}" if moving else f"Not in {shown}"
    else:
        ch.label = f"Moved to the {where} of {shown}" if one_pic else f"Moved {_n(n)} to the {where} of {shown}"
    return _result(conn, ch, error, action=action, list=_api_key(lkey), moved=n)


def _members_of(conn: sqlite3.Connection, lkey: int, items: list[int]) -> dict[int, State]:
    out: dict[int, State] = {}
    for k in range(0, len(items), CHUNK):
        part = items[k:k + CHUNK]
        marks = ",".join("?" * len(part))
        if lkey == 0:
            for r in conn.execute(f"SELECT item_id, added_at FROM favorites WHERE item_id IN ({marks})", part):  # noqa: S608
                out[int(r[0])] = (0.0, str(r[1]))
        else:
            for r in conn.execute(f"SELECT item_id, position, added_at FROM collection_items WHERE collection_id = ? "  # noqa: S608
                                  f"AND item_id IN ({marks})", [lkey, *part]):
                out[int(r[0])] = (float(r[1]), str(r[2]))
    return out


def _bound(conn: sqlite3.Connection, lkey: int, which: str) -> float:
    if lkey == 0:
        return 0.0
    r = conn.execute(f"SELECT {which}(position) FROM collection_items WHERE collection_id = ?", (lkey,)).fetchone()  # noqa: S608
    return float(r[0]) if r and r[0] is not None else 0.0


# ------------------------------------------------------------------ undo

def last_change() -> dict[str, Any] | None:
    with _UNDO_LOCK:
        mine = [c for c in _UNDO if c.db == str(db.db_path())]
    return {"change": mine[-1].id, "label": mine[-1].label} if mine else None


def undo(conn: sqlite3.Connection, change_id: str | None = None) -> dict[str, Any]:
    """Put back the rows of the newest change (or of ``change_id``, which must be the newest).
    Refused when another change came after it or a row changed since."""
    with _WRITE_LOCK:
        with _UNDO_LOCK:
            mine = [c for c in _UNDO if c.db == str(db.db_path())]
            if not mine:
                raise UndoError("There is nothing to undo.")
        now = _restores(conn)
        stale = [c for c in mine if c.gen != now]  # made before a restore replaced every list
        if stale:
            with _UNDO_LOCK:
                for c in stale:
                    if c in _UNDO:
                        _UNDO.remove(c)
            mine = [c for c in mine if c.gen == now]
            if not mine or (change_id and any(c.id == change_id for c in stale)):
                raise UndoError("All lists were changed since (a backup was restored, or changes came from a copy), so this change cannot be undone.")
        ch = mine[-1]
        if change_id and ch.id != change_id:
            if any(c.id == change_id for c in mine):
                raise UndoError("A later list change came after this one; undo that one first.")
            raise UndoError("This change can no longer be undone.")
        for row in ch.rows:
            if _current(conn, row) != row[4]:
                with _UNDO_LOCK:
                    if ch in _UNDO:
                        _UNDO.remove(ch)
                raise UndoError("These lists were changed since, so the change cannot be undone.")
        all_rows = list(ch.rows)
        done: list[Row] = []
        try:
            while ch.rows:  # newest rows first, chunk by chunk; a failed chunk stays in the change
                part = ch.rows[-CHUNK:]
                try:
                    with db.transaction(conn):
                        for kind, lkey, item, before, _after in reversed(part):
                            if kind == "m":
                                _write_member(conn, lkey, item, before)
                            else:
                                _write_list(conn, lkey, before)
                except sqlite3.IntegrityError as e:
                    raise UndoError("Another list has this name now, so the change cannot be undone.") from e
                del ch.rows[-len(part):]
                done += part
        finally:
            if done:
                export(conn)
            if ch.rows:
                LOG.warning("lists: undo of %s stopped with %d rows left", ch.label, len(ch.rows))
        with _UNDO_LOCK:
            if ch in _UNDO:
                _UNDO.remove(ch)
    LOG.info("lists: undid %s", ch.label)
    return {"undone": ch.id, "label": f"Undone: {ch.label}", "patch": _patch(all_rows, undo=True),
            "lists": any(r[0] == "l" for r in all_rows), "moved": _moved(all_rows)}


def forget_undo() -> None:
    """Drop the undo history (tests; a restore replaces every list)."""
    with _UNDO_LOCK:
        _UNDO.clear()


def export(conn: sqlite3.Connection) -> bool:
    """Keep data/userdata/userdata.json current after a change. A failure is logged,
    not raised: the change is saved in the database, the daily zip catches up."""
    try:
        backup.write_export(conn)
        return True
    except (OSError, sqlite3.Error) as e:
        LOG.warning("user data export failed after a list change: %s", e)
        return False
