"""Bring the user's own changes back from a copy: the rules.

A pure function over three exports of the user data (``backup.export``): ``base`` as it was
when the copy was made (or when changes were last brought back), ``copy`` as it is on the
copy now, ``here`` as it is in this library now. No database, no files, no clock.

The result is the merged export for this library (``backup._replace`` writes it in one
transaction) and the next base for the copy. For every single mark (a favourite, a tag, a
picture in a list, a name, a colour, a note, a review decision):

* changed only on the copy: taken over;
* changed only here: stays;
* changed on both sides to the same thing: nothing to do;
* changed on both sides differently: this library's stays and the difference is reported
  (notes: both texts are kept). Dates never decide.

Nothing of either side gets lost without being named, and a second run changes nothing. A
mark whose picture is not in this library (yet) waits: it stays on the copy, is named, and
the next base still lacks it, so a later run applies it.

Pictures are named by item keys. The copy's keys are not always this library's (the same
book under another file name), so the caller passes ``name_here`` (the copy's key -> this
library's, None when the picture or its book is unknown here) and ``exists`` (is there such
a picture now?). ``base`` and ``copy`` use the copy's keys, the merged data this library's.
"""

from __future__ import annotations

import copy as copylib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import db

MAX_NAME = 60  # lists.MAX_NAME
EVO = "evo:"  # review decisions on two pictures ("evo:<key>|<key>", scope "item")


@dataclass
class Merged:
    data: dict[str, Any]  # this library's user data after the merge (backup.export's format)
    base: dict[str, Any]  # what the copy keeps as its next base (its own keys; lists carry main_id)
    favourites: dict[str, int] = field(default_factory=lambda: {"added": 0, "removed": 0})
    tags: int = 0
    notes: int = 0
    boards: int = 0
    lists: list[dict[str, Any]] = field(default_factory=list)  # one entry per list that changes
    decisions: int = 0
    corrected: set[str] = field(default_factory=set)  # SHA-256 of the books whose decisions change
    books: set[str] = field(default_factory=set)  # those of them that have to be processed again
    tagged: set[str] = field(default_factory=set)  # this library's keys of the pictures whose tags change
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    waiting: list[dict[str, Any]] = field(default_factory=list)

    @property
    def total(self) -> int:
        """How many changes this makes here (for "14 changes")."""
        return (sum(self.favourites.values()) + self.tags + self.notes + self.boards + self.decisions
                + sum(max(1, e["added"] + e["removed"]) for e in self.lists))


def empty() -> dict[str, Any]:
    """The base of a copy that has none (copied by hand): everything on it counts as added,
    nothing as removed."""
    return {"manual_tags": [], "notes": [], "favorites": [], "collections": [], "boards": [], "review_overrides": []}


def merge(base: dict[str, Any], copy: dict[str, Any], here: dict[str, Any], *,
          name_here: Callable[[str], str | None], exists: Callable[[str], bool],
          single: frozenset[str] = frozenset(), last_list_id: int = 0) -> Merged:
    """``single``: the one-value facets (compared as a whole). ``last_list_id``: the highest
    list id this library ever gave (new lists get the next ones)."""
    m = Merged(data=copylib.deepcopy(here), base=copylib.deepcopy(copy))

    def at(key: str) -> str | None:
        k = name_here(key)
        return k if k is not None and exists(k) else None

    _favourites(m, base, copy, at)
    _tags(m, base, copy, at, single)
    _notes(m, base, copy, at)
    _decisions(m, base, copy, name_here)
    _lists(m, base, copy, at, last_list_id)
    _boards(m, base, copy)
    return m


# ------------------------------------------------------------------ single marks


def _favourites(m: Merged, base: dict[str, Any], copy: dict[str, Any], at: Callable[[str], str | None]) -> None:
    b = {r["item"]: r for r in base.get("favorites", [])}
    c = {r["item"]: r for r in copy.get("favorites", [])}
    h = {r["item"]: r for r in m.data.get("favorites", [])}
    still = {at(k) for k in c}  # a picture can be on the copy twice, under two keys
    late: set[str] = set()
    for k in sorted(b.keys() ^ c.keys()):
        k2 = at(k)
        if k in c:
            if k2 is None:
                late.add(k)
                m.waiting.append({"what": "favourite", "item": k})
            elif k2 not in h:
                h[k2] = {**c[k], "item": k2}
                m.favourites["added"] += 1
        elif k2 not in still and h.pop(k2 or "", None) is not None:
            m.favourites["removed"] += 1
    m.data["favorites"] = [h[k] for k in sorted(h)]
    m.base["favorites"] = [r for r in copy.get("favorites", []) if r["item"] not in late]


def _tag_rows(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
    return {(r["item"], r["facet"], db.fold(r["value"])): r for r in rows}


def _tags(m: Merged, base: dict[str, Any], copy: dict[str, Any], at: Callable[[str], str | None],
          single: frozenset[str]) -> None:
    """Value by value, each one of: no mark, shown, removed by the user (a tombstone). In a
    one-value facet two different new values are a difference too: this library's stays."""
    b, c = _tag_rows(base.get("manual_tags", [])), _tag_rows(copy.get("manual_tags", []))
    h = _tag_rows(m.data.get("manual_tags", []))
    before = dict(h)
    late: set[tuple[str, str, str]] = set()
    changed: set[tuple[str, str, str]] = set()
    new: dict[tuple[str, str], list[str]] = {}  # values the copy shows anew, per picture and one-value facet
    for k in sorted(b.keys() | c.keys()):
        sb, sc = _shown(b.get(k)), _shown(c.get(k))
        if sb == sc:
            continue
        item = at(k[0])
        if item is None:
            if sc is not None:  # a mark that is gone on the copy has nothing to wait for
                late.add(k)
                m.waiting.append({"what": "tag", "item": k[0], "facet": k[1], "value": c[k]["value"]})
            continue
        k2 = (item, k[1], k[2])
        sh = _shown(h.get(k2))
        if sh == sc:
            continue
        if sh != sb and sb is False and sh is not False and sc is not False:
            pass  # the removal was taken back on both sides, in two ways
        elif sh != sb:
            if sh or sc:  # shown on one side, removed on the other
                m.conflicts.append({"what": "tag", "item": item, "facet": k[1], "value": c.get(k, b.get(k))["value"],  # type: ignore[index]
                                    "here": bool(sh)})
                continue
            if sc is None:  # removed on both sides, in two ways: the tombstone wins
                continue
        if sc is None and sb is False and sh:
            continue  # chosen here since: that says more
        if sc is None:
            h.pop(k2, None)
        else:
            h[k2] = {**c[k], "item": item}
        changed.add(k2)
        if sc and k[1] in single:
            new.setdefault((item, k[1]), []).append(k[2])
    if new:  # find the other values of these facets in one pass
        shown: dict[tuple[str, str], list[str]] = {}
        for (item, facet, v), r in h.items():
            if (item, facet) in new and _shown(r):
                shown.setdefault((item, facet), []).append(v)
        marked = {(at(k[0]), k[1], k[2]) for k, r in b.items() if _shown(r)}
        for (item, facet), values in sorted(new.items()):
            mine = [v for v in shown[(item, facet)] if v not in values]
            if any((item, facet, v) not in marked for v in mine):  # chosen here since the copy was made
                for v in values:
                    m.conflicts.append({"what": "tag", "item": item, "facet": facet, "value": h[(item, facet, v)]["value"],
                                        "here": ", ".join(sorted(h[(item, facet, x)]["value"] for x in mine))})
                    if (item, facet, v) in before:
                        h[(item, facet, v)] = before[(item, facet, v)]
                    else:
                        del h[(item, facet, v)]
            else:
                for v in mine:
                    del h[(item, facet, v)]
                    changed.add((item, facet, v))
    changed = {k for k in changed if _shown(h.get(k)) != _shown(before.get(k))}
    m.tags = len(changed)
    m.tagged = {k[0] for k in changed}
    m.data["manual_tags"] = [h[k] for k in sorted(h)]
    m.base["manual_tags"] = [b[k] if k in late else c[k] for k in sorted((c.keys() - late) | (late & b.keys()))]


def _shown(r: dict[str, Any] | None) -> bool | None:
    """None: the user said nothing; True: shown; False: removed by the user."""
    return None if r is None else not r.get("tombstone")


def _notes(m: Merged, base: dict[str, Any], copy: dict[str, Any], at: Callable[[str], str | None]) -> None:
    b = {r["item"]: r for r in base.get("notes", [])}
    c = {r["item"]: r for r in copy.get("notes", [])}
    h = {r["item"]: r for r in m.data.get("notes", [])}
    late: set[str] = set()
    for k in sorted(b.keys() | c.keys()):
        tb, tc = _text(b.get(k)), _text(c.get(k))
        if tb == tc:
            continue
        k2 = at(k)
        if k2 is None:
            if tc is not None:
                late.add(k)
                m.waiting.append({"what": "note", "item": k})
            continue
        th = _text(h.get(k2))
        if th == tc or _has(th, tc):
            continue  # the same already, or the copy's text is in this one
        if th != tb:
            m.conflicts.append({"what": "note", "item": k2, "kept": "both" if th and tc else "here" if th else "copy"})
            if tc is None:
                continue
        if tc is None:
            h.pop(k2, None)
        elif th is None or th == tb or _has(tc, th):
            h[k2] = {**c[k], "item": k2}
        else:
            h[k2] = {**h[k2], "text": f"{th}\n\n{tc}"}
        m.notes += 1
    m.data["notes"] = [h[k] for k in sorted(h)]
    m.base["notes"] = [b[k] if k in late else c[k] for k in sorted((c.keys() - late) | (late & b.keys()))]


def _text(r: dict[str, Any] | None) -> str | None:
    return r["text"] if r and r["text"].strip() else None


def _has(text: str | None, part: str | None) -> bool:
    """Do the lines of ``part`` stand together in ``text``? (Not "art" in "party".)"""
    return bool(text and part) and f"\n{part}\n" in f"\n{text}\n"


def _decisions(m: Merged, base: dict[str, Any], copy: dict[str, Any], name_here: Callable[[str], str | None]) -> None:
    """Review decisions are named by the book's content (SHA-256), so they need no picture
    here; only "the same design" pairs carry item keys."""
    def rows(d: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
        return {(r["scope"], r["target"]): r for r in d.get("review_overrides", [])}

    b, c, h = rows(base), rows(copy), rows(m.data)
    late: set[tuple[str, str]] = set()
    for k in sorted(b.keys() | c.keys()):
        db_, dc = _decision(b.get(k)), _decision(c.get(k))
        if db_ == dc:
            continue
        target = _pair_here(k[1], name_here) if k[1].startswith(EVO) else k[1]
        if target is None:
            if dc is not None:
                late.add(k)
                m.waiting.append({"what": "decision", "item": k[1][len(EVO):].partition("|")[0]})
            continue
        k2 = (k[0], target)
        dh = _decision(h.get(k2))
        if dh == dc:
            continue
        if dh != db_ or (k[0] == "pair" and _joins(dc) and any(
                r[0] == "pair" and r != k2 and _share_a_page(r[1], target) and _joins(_decision(h[r])) and not _joins(_decision(b.get(r)))
                for r in h)):  # a page can be joined with one other only
            m.conflicts.append({"what": "decision", "scope": k[0], "target": target})
            continue
        if dc is None:
            h.pop(k2, None)
        else:
            h[k2] = {**c[k], "target": target}
        m.decisions += 1
        if not target.startswith(EVO):
            m.corrected.add(target.split(":", 1)[0])
            if _cuts(dh) != _cuts(dc):
                m.books.add(target.split(":", 1)[0])
    m.data["review_overrides"] = [h[k] for k in sorted(h)]
    m.base["review_overrides"] = [b[k] if k in late else c[k] for k in sorted((c.keys() - late) | (late & b.keys()))]


def _decision(r: dict[str, Any] | None) -> Any:
    if r is None:
        return None
    try:
        return json.loads(r["decision_json"]) or None  # an empty decision is none
    except ValueError:
        return r["decision_json"]


def _joins(decision: Any) -> bool:
    return isinstance(decision, dict) and bool(decision.get("join"))


def _share_a_page(a: str, b: str) -> bool:
    """Two pairs ("<book>:3-4") of one book with a page in common."""
    (book, _, pages), (book2, _, pages2) = a.partition(":"), b.partition(":")
    return book == book2 and bool(set(pages.split("-")) & set(pages2.split("-")))


def _cuts(decision: Any) -> Any:
    """What of a decision changes the pictures of the book: not that it was looked at."""
    if not isinstance(decision, dict):
        return decision
    return {k: v for k, v in decision.items() if k != "accepted"} or None


def _pair_here(target: str, name_here: Callable[[str], str | None]) -> str | None:
    a, _, b = target[len(EVO):].partition("|")
    ka, kb = name_here(a), name_here(b)
    if ka is None or kb is None:
        return None
    return EVO + "|".join(sorted((ka, kb)))


# ------------------------------------------------------------------ lists


def _lists(m: Merged, base: dict[str, Any], copy: dict[str, Any], at: Callable[[str], str | None], last_id: int) -> None:
    """Lists are matched by the id they had when the copy was made. The base remembers which
    list here belongs to a list of the copy (``main_id``; None: it was deleted here)."""
    b = {x["id"]: x for x in base.get("collections", [])}
    c = {x["id"]: x for x in copy.get("collections", [])}
    h = {x["id"]: x for x in m.data.get("collections", [])}
    old = {i: {**x, "items": list(x.get("items", []))} for i, x in h.items()}  # as it was before the merge
    here_id: dict[int, int | None] = {i: x.get("main_id", i) for i, x in b.items()}
    high = max([last_id, 0, *h])
    entries: dict[int, dict[str, Any]] = {}  # list here -> what changes
    waits: dict[int, set[str]] = {}  # list of the copy -> members that wait

    def entry(lid: int) -> dict[str, Any]:
        return entries.setdefault(lid, {"name": h[lid]["name"], "what": [], "added": 0, "removed": 0})

    # deleted on the copy: here too, unless it changed here
    for i in sorted(b.keys() - c.keys()):
        lid = here_id[i]
        if lid is None or lid not in h or any(here_id[j] == lid for j in b.keys() & c.keys()):
            continue  # gone here too, or another list of the copy became the same one here
        if _same_list(b[i], h[lid], at):
            entries[lid] = {"name": h[lid]["name"], "what": ["deleted"], "added": 0, "removed": 0}
            del h[lid]
        else:
            m.conflicts.append({"what": "list_deleted_copy", "list": h[lid]["name"]})

    # names, colours and pictures of the lists both sides know
    renamed: list[int] = []
    arrivals = [(i, "new") for i in c.keys() - b.keys()]
    for i in sorted(b.keys() & c.keys()):
        lid = here_id[i]
        if lid is None or lid not in h:
            here_id[i] = None  # deleted here: it stays so, unless the copy went on with it
            if not _same_list(b[i], c[i], lambda k: k):
                m.conflicts.append({"what": "list_deleted_here", "list": c[i]["name"]})
                arrivals.append((i, "back"))
            continue
        x = h[lid]
        if c[i]["name"] != b[i]["name"] and x["name"] != c[i]["name"]:
            if x["name"] == b[i]["name"]:
                entry(lid)["from"] = x["name"]
                x["name"] = c[i]["name"]
                renamed.append(lid)
            else:
                m.conflicts.append({"what": "list_name", "list": x["name"], "at": lid, "copy": c[i]["name"]})
        if c[i].get("color") != b[i].get("color") and x.get("color") != c[i].get("color"):
            if x.get("color") == b[i].get("color"):
                x["color"] = c[i].get("color")
                entry(lid)["what"].append("colour")
            else:
                m.conflicts.append({"what": "list_colour", "list": x["name"], "at": lid})
        found = {"name": x["name"], "what": [], "added": 0, "removed": 0}
        _members(m, b[i], c[i], x, at, found, waits.setdefault(i, set()))
        if found["added"] or found["removed"] or found["what"]:
            e = entry(lid)
            e["added"], e["removed"] = found["added"], found["removed"]
            e["what"] += found["what"]

    # a new name may be in use here: "name (2)"
    taken = {db.fold(x["name"]) for lid, x in h.items() if lid not in renamed}
    for lid in renamed:
        h[lid]["name"] = _free_name(h[lid]["name"], taken)
        taken.add(db.fold(h[lid]["name"]))
        entry(lid)["name"] = h[lid]["name"]
        entry(lid)["what"].insert(0, "renamed")
    for r in m.conflicts:
        if (at_list := r.pop("at", None)) in h:
            r["list"] = h[at_list]["name"]

    # the order of the lists (only the lists that all three know are compared)
    both = {i: lid for i in b.keys() & c.keys() if (lid := here_id[i]) in old and lid in h}
    was, now = _order(both, b), _order(both, c)
    mine = [i for lid in _order(old, old) for i, x in both.items() if x == lid]
    if now != was and mine == was:
        for n, lid in enumerate(_like(_order(h, h), [both[i] for i in now]), start=1):  # type: ignore[misc]
            h[lid]["position"] = float(n)
        entries[-1] = {"name": "", "what": ["order_of_lists"], "added": 0, "removed": 0}
    elif now != was and mine != now:
        m.conflicts.append({"what": "order_of_lists"})

    # lists that come here: into the list with the same name if there is one, else at the end
    for i, what in sorted(arrivals, key=lambda a: (_num(c[a[0]]), a[0])):
        lid = next((k for k, x in sorted(h.items()) if db.fold(x["name"]) == db.fold(c[i]["name"])), None)
        joined = lid is not None
        if lid is None:
            high += 1
            lid = high
            h[lid] = {**c[i], "id": lid, "position": max([0.0, *(_num(x) for x in h.values())]) + 1.0, "items": []}
            h[lid].pop("main_id", None)
        here_id[i] = lid
        found = {"name": h[lid]["name"], "what": [], "added": 0, "removed": 0}
        _members(m, {}, c[i], h[lid], at, found, waits.setdefault(i, set()))
        if found["added"] or not joined:
            entry(lid)["added"] += found["added"]
            entry(lid)["what"].append("joined" if joined else what)

    m.lists = [entries[k] for k in sorted(entries)]
    m.data["collections"] = sorted(h.values(), key=lambda x: (_num(x), x["id"]))
    m.base["collections"] = [
        {**x, "main_id": here_id[x["id"]],
         "items": [r for r in x.get("items", []) if r["item"] not in waits.get(x["id"], ())]}
        for x in copy.get("collections", [])]


def _members(m: Merged, b: dict[str, Any], c: dict[str, Any], x: dict[str, Any], at: Callable[[str], str | None],
             found: dict[str, Any], late: set[str]) -> None:
    """The pictures of one list: both sides' additions and removals, and their order. ``x``
    is this library's list (changed in place)."""
    rb = {r["item"]: r for r in b.get("items", [])}
    rc = {r["item"]: r for r in c.get("items", [])}
    rh = {r["item"]: r for r in x.get("items", [])}
    names = {k: at(k) for k in rb.keys() | rc.keys()}
    still = {names[k] for k in rc}  # a picture can be on the copy twice, under two keys
    seq = _order(rh, rh)
    both = [k for k in _order(rb, rb) if k in rc and names[k] in rh]
    was, now = [names[k] for k in both], [names[k] for k in _order(both, rc)]
    if now != was:
        known = set(was)
        mine = [k for k in seq if k in known]
        if mine == was:
            seq = _like(seq, now)
            found["what"].append("order")
        elif mine != now:
            m.conflicts.append({"what": "order_in_list", "list": x["name"], "at": x["id"]})
    # what is new on the copy goes behind the picture it follows there, or on top
    behind: dict[str | None, list[str]] = {}
    came: set[str] = set()
    last: str | None = None
    for k in _order(rc, rc):
        k2 = names[k]
        if k2 is not None and k2 in rh:
            last = last if k2 in came else k2
        elif k in rb:
            pass  # removed here
        elif k2 is None:
            late.add(k)
            m.waiting.append({"what": "list", "item": k, "list": x["name"]})
        else:
            rh[k2] = {**rc[k], "item": k2}
            behind.setdefault(last, []).append(k2)
            came.add(k2)
            found["added"] += 1
    for k in rb.keys() - rc.keys():
        k2 = names[k]
        if k2 not in still and rh.pop(k2 or "", None) is not None:
            found["removed"] += 1
    if behind or "order" in found["what"]:
        seq = [*behind.get(None, []), *(y for k in seq for y in (k, *behind.get(k, [])))]
        for n, k in enumerate((k for k in seq if k in rh), start=1):
            rh[k]["position"] = float(n)
    x["items"] = [rh[k] for k in _order(rh, rh)]


def _order(keys: Any, rows: dict[Any, dict[str, Any]]) -> list[Any]:
    """The keys in the order their rows show them."""
    return sorted(keys, key=lambda k: (_num(rows[k]), k))


def _like(seq: list[Any], wanted: list[Any]) -> list[Any]:
    """``seq`` with the members of ``wanted`` in that order, on the places they hold together."""
    names, it = set(wanted), iter(wanted)
    return [next(it) if k in names else k for k in seq]


def _same_list(b: dict[str, Any], x: dict[str, Any], at: Callable[[str], str | None]) -> bool:
    """Is ``x`` still the list ``b`` was: name, colour, pictures and their order? (Pictures
    that are no longer in the library don't count.)"""
    rb, rx = ({r["item"]: r for r in y.get("items", [])} for y in (b, x))
    was = [k2 for k in _order(rb, rb) if (k2 := at(k)) is not None]
    return b["name"] == x["name"] and b.get("color") == x.get("color") and was == _order(rx, rx)


def _num(r: dict[str, Any]) -> float:
    p = r.get("position")
    return float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) else 0.0


def _free_name(name: str, taken: set[str]) -> str:
    if db.fold(name) not in taken:
        return name
    n = 2
    while True:
        end = f" ({n})"
        out = name[:MAX_NAME - len(end)].rstrip() + end
        if db.fold(out) not in taken:
            return out
        n += 1


# ------------------------------------------------------------------ boards


def _boards(m: Merged, base: dict[str, Any], copy: dict[str, Any]) -> None:
    """Boards have no screen yet and no ids in the export, so only the safe half: a
    board that is new or changed on the copy is added beside this library's, nothing is
    replaced or deleted. The task that builds boards makes this finer."""
    def sig(r: dict[str, Any]) -> tuple[str, str]:
        return r["name"], r.get("scene_json") or "{}"

    known = {sig(r) for r in base.get("boards", [])}
    here = {sig(r) for r in m.data.get("boards", [])}
    taken = {db.fold(r["name"]) for r in m.data.get("boards", [])}
    for r in copy.get("boards", []):
        if sig(r) in known or sig(r) in here:
            continue
        name = _free_name(r["name"], taken)
        taken.add(db.fold(name))
        here.add(sig(r))
        m.data.setdefault("boards", []).append({**r, "name": name})
        m.boards += 1
