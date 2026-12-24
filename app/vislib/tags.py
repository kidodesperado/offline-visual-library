"""Manual tag editing.

The user adds and removes tags on one picture (the detail view) or on many (the selection,
or every result of the current filter). Only ``item_tags`` rows with origin 'manual' are
ever written here; source and auto rows are left as the importer and the stages made them,
and the triggers (migrations 0001 and 0007) keep ``tag_index`` (the effective tags) and the
tag words of the word search right.

Rules for one (picture, tag):

* add: a manual row (tombstone 0). A tag the source already gives is left as it is (in a
  multi-value facet); one only an automatic stage gave is pinned by a manual row (no later
  run can take it away); a tag the user removed before (a tombstone) becomes a manual add.
* remove: a manual tombstone, so no stage, re-run or re-import brings it back, also for a
  tag only the user had (a stage could give it later). Only the user's own words
  (``My tags``, which no stage writes) are deleted outright.
* restore: the tombstone is deleted (the tag is back as the source or the stage gave it).
* a facet of one value (``single`` in autotag.yaml: Stage, Medium, Visual style, Time of
  day, Shot scale, Perspective; mirrored into the table ``single_facets``): the user's value
  is a manual row, and the triggers hide every other value of that facet on the picture,
  whoever writes it now or later; adding a value drops the user's other manual value there,
  and restoring a removed value makes it the user's value (the same as adding it).

Every change sends the pictures back to the ``autotag`` stage (it then respects the manual
rows), is written in short transactions of ``CHUNK`` pictures, refreshes the user data
export (``data/userdata/userdata.json``) and can be undone: the server keeps the
last ``UNDO_KEEP`` changes in memory with each touched manual row's state before and after
(an undo puts the "before" back chunk by chunk, keeps what is left undoable when a chunk
fails, and refuses rows that changed since).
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

from . import autotag, backup, db, jobs, log, taxonomy

FREE_FACET = "My tags"  # the user's own words, any value (taxonomy.yaml group My tags)
# facets that say where a picture comes from or what was measured: not edited by hand
LOCKED = frozenset({"Source", "Format", "Quality", "Collection", "Folder"})
CLOSED_EXTRA = frozenset({"Type"})  # besides the single facets: only values the library or the vocabulary has
MAX_VALUE = 60  # a new value
MAX_INPUT = 500  # anything typed (an existing value may be longer than a new one)
MAX_IDS = 100_000
CHUNK = 500  # pictures per transaction
UNDO_KEEP = 20
ACTIONS = ("add", "remove", "restore")
NOT_TAGGED = ("book",)  # a book's root item is not a picture
LOG = log.get("vislib.tags")


class TagError(ValueError):
    """A request the rules refuse (the API answers 400 with the message)."""


class UndoError(RuntimeError):
    """The change cannot be undone (the API answers 409)."""


# ------------------------------------------------------------------ facets and values

def _vocab() -> autotag.Vocab | None:
    try:
        return autotag.load()
    except (OSError, autotag.VocabError):
        return None


def single_facets(conn: sqlite3.Connection | None = None) -> frozenset[str]:
    """The one-value facets of autotag.yaml. A vocabulary that cannot be read says nothing
    new: then the ones stored in the table ``single_facets`` (with ``conn``) still hold."""
    v = _vocab()
    if v:
        return frozenset(f for f, fa in v.facets.items() if fa.choice == "single" and fa.role == "tag")
    if conn is None:
        return frozenset()
    try:
        return frozenset(str(r[0]) for r in conn.execute("SELECT facet FROM single_facets"))
    except sqlite3.Error:
        return frozenset()


def _vocab_values() -> dict[str, list[str]]:
    v = _vocab()
    if not v:
        return {}
    return {f: [x.value for x in fa.labels] for f, fa in v.facets.items() if fa.role == "tag"}


def facet_list(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The facets a user may tag with, in the sidebar's order: every facet of taxonomy.yaml,
    the library and the auto-tag vocabulary, minus the locked ones, plus the free ``My tags``."""
    groups = taxonomy.load()["groups"]
    names: list[str] = [f for listed in groups.values() for f in (listed or [])]
    vocab = _vocab_values()
    names += sorted(vocab)
    names += [str(r[0]) for r in conn.execute("SELECT DISTINCT facet FROM tags ORDER BY facet")]
    single = single_facets(conn)
    seen: set[str] = set()
    out = []
    for f in [FREE_FACET, *names]:
        if f in seen or f in LOCKED or f == "Guard":
            continue
        seen.add(f)
        out.append({"facet": f, "group": taxonomy.group_of(f), "single": f in single,
                    "closed": f in single or f in CLOSED_EXTRA})
    return out


def _clean(text: str) -> str:
    t = unicodedata.normalize("NFC", str(text))
    t = "".join(" " if unicodedata.category(ch)[0] in ("C", "Z") else ch for ch in t)  # tabs, newlines, controls
    return re.sub(r"\s+", " ", t).strip()


def normalise(conn: sqlite3.Connection, facet: str, value: str) -> tuple[str, str]:
    """(facet, value) as stored: the facet's own spelling, an existing value's spelling (any
    case or accents typed), else the value cleaned and starting with a capital letter.
    TagError for a locked or unknown facet, an empty or too long value, a value a closed
    facet does not have, a year that is not one."""
    f = _clean(facet)
    v = _clean(value)
    if not f:
        raise TagError("Choose a group for the tag.")
    if not v:
        raise TagError("Type a tag.")
    if len(v) > MAX_INPUT:
        raise TagError(f"A tag can be at most {MAX_VALUE} characters long.")
    if f.casefold() in {x.casefold() for x in LOCKED}:
        raise TagError(f"{f} tags come from the files and cannot be changed by hand.")
    known = {x["facet"].casefold(): x for x in facet_list(conn)}
    meta = known.get(f.casefold())
    if meta is None:
        raise TagError(f"There is no tag group called {f}.")
    f = meta["facet"]
    v = taxonomy.value(f, v)
    key = db.fold(v)
    row = conn.execute("SELECT value FROM tags WHERE facet = ? AND value_key = ?", (f, key)).fetchone()
    if row:
        return f, str(row[0])
    for x in _vocab_values().get(f, []):
        if db.fold(x) == key:
            return f, x
    if meta["closed"]:
        raise TagError(f"{f} takes one of its listed values; pick one from the list.")
    if len(v) > MAX_VALUE:  # only a new value; existing ones are taken as they are
        raise TagError(f"A tag can be at most {MAX_VALUE} characters long.")
    if f == "Year" and not (re.fullmatch(r"\d{4}", v) and 1800 <= int(v) <= 2100):
        raise TagError("A year is four digits, like 1999.")
    if v == v.lower():
        v = v[:1].upper() + v[1:]
    return f, v


def suggest(conn: sqlite3.Connection, counts: dict[str, Any], facet: str = "", q: str = "",
            limit: int = 20) -> list[dict[str, Any]]:
    """Values for the add box, most used first: the library's values (``counts``: from
    ``value_counts``) and the vocabulary's labels, of one facet or of every editable one,
    whose words start with what was typed."""
    allowed = {x["facet"]: x for x in facet_list(conn)}
    want = None
    if facet:
        want = next((f for f in allowed if f.casefold() == _clean(facet).casefold()), None)
        if want is None:
            raise TagError(f"There is no tag group called {_clean(facet)}.")
    key = db.fold(_clean(q))
    seen: set[tuple[str, str]] = set()
    rows: list[tuple[int, str, str]] = []
    for f, value, n in counts["values"]:
        if f not in allowed or (want and f != want):
            continue
        seen.add((f, db.fold(value)))
        rows.append((int(n), f, value))
    for f, values in _vocab_values().items():
        if f not in allowed or (want and f != want):
            continue
        for v in values:
            if (f, db.fold(v)) not in seen:
                seen.add((f, db.fold(v)))
                rows.append((0, f, v))
    out = []
    for n, f, v in sorted(rows, key=lambda r: (-r[0], r[2].casefold(), r[1])):
        vk = db.fold(v)
        if key and not (vk.startswith(key) or f" {key}" in f" {vk}" or (not want and db.fold(f).startswith(key))):
            continue
        out.append({"facet": f, "value": v, "count": n, "single": allowed[f]["single"]})
        if len(out) >= limit:
            break
    return out


def value_counts(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every tag value with the number of pictures that have it (one grouped count; the
    server caches it until the database changes)."""
    return {"values": [(str(r[0]), str(r[1]), int(r[2])) for r in conn.execute(
        "SELECT t.facet, t.value, x.n FROM (SELECT tag_id, count(*) AS n FROM tag_index GROUP BY tag_id) x "
        "JOIN tags t ON t.id = x.tag_id ORDER BY x.n DESC")]}


# ------------------------------------------------------------------ one picture's tags

def item_tags(conn: sqlite3.Connection, item_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The picture's effective tags (origin: manual when the user added it, else auto when
    a stage did, else source; ``origins`` lists every one) and the tags the user removed."""
    tags = conn.execute(
        "SELECT t.facet, t.value, group_concat(DISTINCT it.origin) AS origins FROM item_tags it "
        "JOIN tags t ON t.id = it.tag_id JOIN tag_index ti ON ti.tag_id = it.tag_id AND ti.item_id = it.item_id "
        "WHERE it.item_id = ? GROUP BY t.id ORDER BY t.facet, t.value", (item_id,)).fetchall()
    shown = []
    for t in tags:
        origins = sorted(str(t["origins"]).split(","))
        shown.append({"facet": t["facet"], "value": t["value"], "group": taxonomy.group_of(t["facet"]),
                      "origin": "manual" if "manual" in origins else "auto" if "auto" in origins else "source",
                      "origins": origins, "locked": t["facet"] in LOCKED})
    removed = [{"facet": r["facet"], "value": r["value"], "group": taxonomy.group_of(r["facet"]),
                "was": r["was"] or None}
               for r in conn.execute(
                   "SELECT t.facet, t.value, (SELECT group_concat(DISTINCT o.origin) FROM item_tags o "
                   "WHERE o.item_id = it.item_id AND o.tag_id = it.tag_id AND o.origin <> 'manual') AS was "
                   "FROM item_tags it JOIN tags t ON t.id = it.tag_id "
                   "WHERE it.item_id = ? AND it.origin = 'manual' AND it.tombstone = 1 ORDER BY t.facet, t.value",
                   (item_id,))]  # every removal is listed (restore it), whether or not something still gives it
    return shown, removed


# ------------------------------------------------------------------ changes

Row = tuple[int, int, "tuple[int, str] | None", "tuple[int, str] | None"]  # item, tag, before, after (tombstone, created_at)


@dataclass
class Change:
    id: str
    label: str
    db: str
    rows: list[Row] = field(default_factory=list)
    items: set[int] = field(default_factory=set)
    replaced: set[int] = field(default_factory=set)  # tags a one-value facet's new value hides
    at: float = field(default_factory=time.time)


_UNDO: deque[Change] = deque(maxlen=UNDO_KEEP)
_UNDO_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()  # one tag change at a time (an undo checks against a settled state)


def _tag_id(conn: sqlite3.Connection, facet: str, value: str) -> int:
    key = db.fold(value)
    row = conn.execute("SELECT id FROM tags WHERE facet = ? AND value_key = ?", (facet, key)).fetchone()
    if row:
        return int(row[0])
    return int(conn.execute("INSERT INTO tags (facet, value, value_key) VALUES (?, ?, ?)",
                            (facet, value, key)).lastrowid)


def _manual(conn: sqlite3.Connection, item: int, tag: int) -> tuple[int, str] | None:
    r = conn.execute("SELECT tombstone, created_at FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin = 'manual'",
                     (item, tag)).fetchone()
    return (int(r[0]), str(r[1])) if r else None


def _others(conn: sqlite3.Connection, item: int, tag: int) -> set[str]:
    """Origins other than manual that give this tag to the picture."""
    return {str(r[0]) for r in conn.execute(
        "SELECT origin FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin <> 'manual'", (item, tag))}


def _set_manual(conn: sqlite3.Connection, ch: Change, item: int, tag: int, after: tuple[int, str] | None) -> None:
    before = _manual(conn, item, tag)
    if before == after or (before and after and before[0] == after[0]):
        return
    conn.execute("DELETE FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin = 'manual'", (item, tag))
    if after is not None:
        conn.execute("INSERT INTO item_tags (item_id, tag_id, origin, tombstone, created_at) VALUES (?, ?, 'manual', ?, ?)",
                     (item, tag, after[0], after[1]))
    ch.rows.append((item, tag, before, after))
    ch.items.add(item)


def _remove_one(conn: sqlite3.Connection, ch: Change, item: int, tag: int, facet: str, now: str) -> None:
    m = _manual(conn, item, tag)
    if m and m[0] == 1:
        return  # removed already
    if facet == FREE_FACET and not _others(conn, item, tag):
        if m:
            _set_manual(conn, ch, item, tag, None)  # the user's own word goes: nothing else writes it
    elif m or _others(conn, item, tag):
        _set_manual(conn, ch, item, tag, (1, now))  # a tombstone: no stage, re-run or re-import brings it back


def _add_one(conn: sqlite3.Connection, ch: Change, item: int, tag: int, facet: str, single: bool, now: str) -> None:
    m = _manual(conn, item, tag)
    others = _others(conn, item, tag)
    if single and not (m and m[0] == 0):  # what the new value hides (for the message)
        ch.replaced.update(int(r[0]) for r in conn.execute(
            "SELECT ti.tag_id FROM tag_index ti JOIN tags t ON t.id = ti.tag_id "
            "WHERE ti.item_id = ? AND t.facet = ? AND ti.tag_id <> ?", (item, facet, tag)))
    if m and m[0] == 0:
        pass  # the user's already
    elif m or single or "source" not in others:
        # a tombstone, nothing yet, a stage's guess, or a one-value facet (the user's value
        # must be a manual row to hide the facet's other values): the user's tag now
        _set_manual(conn, ch, item, tag, (0, now))
    if single:  # one value per picture: the user's other value in the facet goes
        for (other,) in conn.execute(
                "SELECT it.tag_id FROM item_tags it JOIN tags t ON t.id = it.tag_id WHERE it.item_id = ? "
                "AND it.origin = 'manual' AND it.tombstone = 0 AND t.facet = ? AND it.tag_id <> ?",
                (item, facet, tag)).fetchall():
            _set_manual(conn, ch, item, int(other), None)


def _restore_one(conn: sqlite3.Connection, ch: Change, item: int, tag: int, facet: str, single: bool, now: str) -> None:
    m = _manual(conn, item, tag)
    if not (m and m[0] == 1):
        return
    if single:  # brought back in a one-value facet: it is the picture's value again
        _add_one(conn, ch, item, tag, facet, single, now)
    else:
        _set_manual(conn, ch, item, tag, None)


def sync_single_facets(conn: sqlite3.Connection, *, in_transaction: bool = False) -> bool:
    """Keep the table ``single_facets`` equal to the one-value facets of autotag.yaml; when it
    changes, work out the effective tags of those facets again for the pictures with a manual
    value there, and keep only the newest manual value of a facet that became one-value. A
    vocabulary that cannot be read changes nothing (the tags stay until it is fixed).
    True when something changed."""
    v = _vocab()  # read once: a second read could fail in between (an editor saving the file)
    if v is None:
        LOG.warning("autotag.yaml cannot be read: the one-value facets stay as they were")
        return False
    want = {f for f, fa in v.facets.items() if fa.choice == "single" and fa.role == "tag"}
    have = {str(r[0]) for r in conn.execute("SELECT facet FROM single_facets")}
    if want == have:
        return False
    changed = sorted(want ^ have)
    marks = ",".join("?" * len(changed))

    def write() -> None:
        conn.execute("DELETE FROM single_facets")
        conn.executemany("INSERT INTO single_facets (facet) VALUES (?)", [(f,) for f in sorted(want)])
        # touching the user's rows (an update to the same values) runs the triggers for their facet
        conn.execute(f"UPDATE item_tags SET tombstone = tombstone WHERE origin = 'manual' AND tombstone = 0 "  # noqa: S608
                     f"AND tag_id IN (SELECT id FROM tags WHERE facet IN ({marks}))", changed)
        newest_single_values(conn)

    if in_transaction:
        write()
    else:
        with db.transaction(conn):
            write()
    LOG.info("one-value facets now: %s", ", ".join(sorted(want)) or "none")
    return True


def newest_single_values(conn: sqlite3.Connection) -> int:
    """Where a picture has two or more of the user's values in a one-value facet (a facet that
    became one-value, a restored older export), keep the newest (then the highest tag id; the
    one tag_effective shows) and drop the others. Inside the caller's transaction. Returns
    the rows dropped; their pictures go back to zero-shot tagging."""
    rows = conn.execute(
        "SELECT it.item_id, it.tag_id FROM item_tags it JOIN tags t ON t.id = it.tag_id "
        "WHERE it.origin = 'manual' AND it.tombstone = 0 AND t.facet IN (SELECT facet FROM single_facets) "
        "AND EXISTS (SELECT 1 FROM item_tags m JOIN tags mt ON mt.id = m.tag_id WHERE m.item_id = it.item_id "
        "AND m.origin = 'manual' AND m.tombstone = 0 AND m.tag_id <> it.tag_id AND mt.facet = t.facet "
        "AND (m.created_at > it.created_at OR (m.created_at = it.created_at AND m.tag_id > it.tag_id)))").fetchall()
    for item, tag in rows:
        conn.execute("DELETE FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin = 'manual'", (item, tag))
    if rows:
        jobs.forget(conn, sorted({int(r[0]) for r in rows}), "autotag")
        LOG.info("one-value facets: kept the newest of the user's values, dropped %d older ones", len(rows))
    return len(rows)


def existing_items(conn: sqlite3.Connection, ids: Iterable[int]) -> list[int]:
    """The ids that name pictures of the library (any order kept, duplicates dropped)."""
    want = list(dict.fromkeys(int(i) for i in ids))
    have: set[int] = set()
    for k in range(0, len(want), CHUNK):
        part = want[k:k + CHUNK]
        have.update(int(r[0]) for r in conn.execute(
            f"SELECT id FROM items WHERE id IN ({','.join('?' * len(part))}) "  # noqa: S608
            f"AND kind NOT IN ({','.join('?' * len(NOT_TAGGED))})", [*part, *NOT_TAGGED]))
    return [i for i in want if i in have]


def _label(action: str, value: str, n: int, replaced: list[str]) -> str:
    verb = {"add": "Added", "remove": "Removed", "restore": "Restored"}[action]
    where = "" if n == 1 else (" to" if action == "add" else " from" if action == "remove" else " on") + \
        f" {n:,} pictures"
    extra = f" (instead of {', '.join(replaced[:3])})" if replaced else ""
    return f"{verb} {value}{where}{extra}"


def change(conn: sqlite3.Connection, ids: list[int], facet: str, value: str, action: str = "add") -> dict[str, Any]:
    """Add, remove or restore one tag on these pictures, ``CHUNK`` pictures per transaction.
    Returns what changed and the id to undo it with. When a chunk fails after others were
    saved, the saved part is kept (and can be undone): the result then says ``partial`` with
    the ``error``; a failure before anything was saved is raised."""
    if action not in ACTIONS:
        raise TagError(f"Unknown action {action!r}.")
    if len(ids) > MAX_IDS:
        raise TagError(f"At most {MAX_IDS:,} pictures at a time.")
    items = existing_items(conn, ids)
    if not items:
        raise LookupError("This picture is not in the library." if len(ids) == 1 else "None of these pictures is in the library.")
    if action == "add":
        facet, value = normalise(conn, facet, value)
    else:  # a tag the pictures have: the stored spelling, whatever the case typed
        f, v = _clean(facet), _clean(value)
        if not f or not v:
            raise TagError("Say which tag to remove." if action == "remove" else "Say which tag to restore.")
        if f.casefold() in {x.casefold() for x in LOCKED}:
            raise TagError(f"{f} tags come from the files and cannot be changed by hand.")
        row = conn.execute("SELECT facet, value FROM tags WHERE facet = ? COLLATE NOCASE AND value_key = ?",
                           (f, db.fold(v))).fetchone()
        if row is None:
            return {"changed": 0, "pictures": len(items), "change": None, "label": _nothing(action, v, len(items)),
                    "facet": f, "value": v}
        facet, value = str(row[0]), str(row[1])
    with _WRITE_LOCK:
        sync_single_facets(conn)
        single = facet in single_facets(conn)
        ch = Change(id=uuid.uuid4().hex[:12], label="", db=str(db.db_path()))
        now = db.now()
        tag: int | None = None
        error: BaseException | None = None
        try:
            for k in range(0, len(items), CHUNK):
                part = items[k:k + CHUNK]
                start = len(ch.rows)
                try:
                    with db.transaction(conn):
                        tag = _tag_id(conn, facet, value) if tag is None else tag
                        for item in part:
                            if action == "add":
                                _add_one(conn, ch, item, tag, facet, single, now)
                            elif action == "remove":
                                _remove_one(conn, ch, item, tag, facet, now)
                            else:
                                _restore_one(conn, ch, item, tag, facet, single, now)
                        # zero-shot tagging runs again for them and respects the manual rows
                        jobs.forget(conn, sorted({r[0] for r in ch.rows[start:]}), "autotag")
                except BaseException as e:
                    del ch.rows[start:]  # rolled back: only the saved chunks stay in the change
                    ch.items = {r[0] for r in ch.rows}
                    if not ch.rows or not isinstance(e, Exception):
                        raise
                    error = e
                    LOG.exception("tags: a chunk failed after %d pictures were saved", len(ch.items))
                    break
        finally:  # chunks saved before a failure can still be undone and are exported
            others = sorted(ch.replaced - {tag}) if action != "remove" else []
            replaced = [str(r[0]) for r in conn.execute(
                f"SELECT value FROM tags WHERE id IN ({','.join('?' * len(others))}) ORDER BY value",  # noqa: S608
                others)] if others else []
            n = len({r[0] for r in ch.rows if r[1] == tag}) or len(ch.items)
            ch.label = _label(action, value, n, replaced)
            if error is not None:
                ch.label = f"Only partly saved: {ch.label}"
            if ch.rows:
                with _UNDO_LOCK:
                    _UNDO.append(ch)
                export(conn)
    LOG.info("tags: %s (%d rows, %d pictures)", ch.label, len(ch.rows), len(ch.items))
    out: dict[str, Any] = {"changed": len(ch.items), "pictures": len(items), "change": ch.id if ch.rows else None,
                           "label": ch.label if ch.rows else _nothing(action, value, len(items)),
                           "facet": facet, "value": value}
    if error is not None:
        out["partial"] = True
        out["error"] = (f"The change stopped part way ({error}); the {len(ch.items):,} pictures before it "
                        "were saved and can be undone.")
    return out


def _nothing(action: str, value: str, n: int) -> str:
    many = n > 1
    if action == "add":
        return f"{'Every selected picture has' if many else 'This picture has'} {value} already"
    if action == "remove":
        return f"{'No selected picture has' if many else 'This picture does not have'} {value}"
    return f"{value} was not removed {'from these pictures' if many else 'from this picture'}"


def last_change() -> dict[str, Any] | None:
    with _UNDO_LOCK:
        mine = [c for c in _UNDO if c.db == str(db.db_path())]
    return {"change": mine[-1].id, "label": mine[-1].label} if mine else None


def undo(conn: sqlite3.Connection, change_id: str | None = None) -> dict[str, Any]:
    """Put back the manual rows of the newest change (or of ``change_id``, which must be the
    newest). Refused when another change came after it or a row changed since."""
    with _WRITE_LOCK:
        with _UNDO_LOCK:
            mine = [c for c in _UNDO if c.db == str(db.db_path())]
            if not mine:
                raise UndoError("There is nothing to undo.")
            ch = mine[-1]
            if change_id and ch.id != change_id:
                if any(c.id == change_id for c in mine):
                    raise UndoError("A later tag change came after this one; undo that one first.")
                raise UndoError("This change can no longer be undone.")
        pictures = len(ch.items)
        for item, tag, _before, after in ch.rows:  # nothing changed since (vl restore, another window)?
            if _manual(conn, item, tag) != after:
                with _UNDO_LOCK:
                    if ch in _UNDO:
                        _UNDO.remove(ch)
                raise UndoError("These tags were changed since, so the change cannot be undone.")
        # newest rows first, chunk by chunk; a chunk that fails is rolled back and the rows
        # still to undo stay in the change, so the undo can be tried again
        done = 0
        try:
            while ch.rows:
                part = ch.rows[-CHUNK:]
                with db.transaction(conn):
                    for item, tag, before, _after in reversed(part):
                        conn.execute("DELETE FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin = 'manual'",
                                     (item, tag))
                        if before is not None:
                            conn.execute("INSERT INTO item_tags (item_id, tag_id, origin, tombstone, created_at) "
                                         "VALUES (?, ?, 'manual', ?, ?)", (item, tag, before[0], before[1]))
                    jobs.forget(conn, sorted({r[0] for r in part}), "autotag")
                    # a facet that became one-value since: an undone row must not leave two of
                    # the user's values there (the newest stays)
                    newest_single_values(conn)
                del ch.rows[-len(part):]
                done += len(part)
        finally:
            if done:
                export(conn)
            if ch.rows:
                ch.items = {r[0] for r in ch.rows}
                LOG.warning("tags: undo of %s stopped with %d rows left", ch.label, len(ch.rows))
        with _UNDO_LOCK:
            if ch in _UNDO:
                _UNDO.remove(ch)
    LOG.info("tags: undid %s", ch.label)
    return {"undone": ch.id, "label": f"Undone: {ch.label}", "pictures": pictures}


def forget_undo() -> None:
    """Drop the undo history (tests; a restore replaces every manual row)."""
    with _UNDO_LOCK:
        _UNDO.clear()


def export(conn: sqlite3.Connection) -> bool:
    """Keep data/userdata/userdata.json current after a change batch. A failure is
    logged, not raised: the change is saved in the database, the daily zip catches up."""
    try:
        backup.write_export(conn)
        return True
    except (OSError, sqlite3.Error) as e:
        LOG.warning("user data export failed after a tag change: %s", e)
        return False
