"""Bring what the user changed on a copy back into this library.

* ``look(conn, folder)``: what a run would do, for the preview and for "this copy has 14
  changes"; nothing is written anywhere.
* ``run(folder)``: files that were added on the copy come in through the inbox, then the
  user data of both sides is merged in one transaction (after a backup zip of this one),
  then the copy gets its next base, so that the same change is never offered twice.

The rules are in ``merge3`` (a pure function). This module finds the three states (the base
``data/userdata/copy-base.json`` on the copy, the copy's database now, this database now)
and says which picture is which: books are matched by their content, because their keys
carry the file name; other pictures by key, else by content.

The copy is only read, except for its base file. Repeating a run changes nothing, also when
the drive was pulled out after the merge and before the base was written.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import backup, copyinfo, db, handcopy, jobs, log, merge3, paths
from . import tags as tagedit

BASE = Path("data") / "userdata" / "copy-base.json"
INFO = Path("data") / "copy.json"
# "<root>#p0012", "#d0004-0005" (a double page), "...#s01", "#r01", "#m01" (a picture cut out of it);
# a file name may hold a # itself
_CUT = re.compile(r"#[a-z]\d+$")
_BOX = "bbox_x, bbox_y, bbox_w, bbox_h"
_PART = re.compile(r"^(?P<root>.+?)(?P<part>(?:#p\d+|#d\d+-\d+)?(?:#[a-z]\d+)?)$", re.S)
SHOW = 200  # names listed per kind; the counts are always complete
KEPT = "copy.base:"  # settings_kv: a copy's next base that could not be written to it, by the one it replaces
OLDER = "older-"  # in data/cache: a copy of an older app version while it is read
COMING = "\0"  # before the key of a picture that comes along with the run (only in the preview)
LOG = log.get("vislib.bringback")


class BringBackError(RuntimeError):
    """Why changes cannot be brought back; the app shows the text as it is."""


# ------------------------------------------------------------------ reading the copy


def info(folder: Path) -> dict[str, Any]:
    """``data/copy.json`` of the copy ({} when it has none: copied by hand)."""
    try:
        d = json.loads((folder / INFO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _raw_base(folder: Path) -> bytes:
    try:
        return (folder / BASE).read_bytes()
    except OSError as e:
        LOG.warning("no base on the copy: %s", e)
        return b""


def _kept_key(raw: bytes) -> str:
    return KEPT + hashlib.sha256(raw).hexdigest()


def read_base(folder: Path, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    """The user data the copy was made with. None: there is none, or it is damaged (then
    everything on the copy counts as added and nothing as removed). ``conn``: this library, which
    keeps the next base when it could not be written to the copy."""
    raw = _raw_base(folder)
    kept = None if conn is None else conn.execute("SELECT value FROM settings_kv WHERE key = ?", (_kept_key(raw),)).fetchone()
    try:
        d = json.loads(kept[0] if kept else raw.decode("utf-8"))
        if not isinstance(d, dict) or d.get("format") != backup.FORMAT:
            return None
        backup._validate(d)
    except (OSError, ValueError, backup.BackupError) as e:
        LOG.warning("no usable base on the copy: %s", e)
        return None
    return d


@contextmanager
def reading(folder: Path) -> Iterator[sqlite3.Connection]:
    """The copy's database, read-only. One of an older app version is read from a temporary
    copy brought to this version (the drive's own file stays as it is)."""
    p = folder / "data" / "library.db"
    conn = None
    try:
        conn = db.connect(p, readonly=True)
        version = db.user_version(conn)
    except (sqlite3.Error, db.DatabaseError) as e:
        if conn is not None:
            conn.close()  # else the file stays open, and nobody can put a good one in its place
        raise BringBackError(f"The copy's database cannot be read ({e}).") from e
    try:
        if version > db.latest_version():
            raise BringBackError("This copy was used with a newer version of the app. Update this library's app first.")
        if version == db.latest_version():
            yield conn
            return
        paths.cache_dir().mkdir(parents=True, exist_ok=True)
        size = p.stat().st_size
        if shutil.disk_usage(paths.cache_dir()).free < size * 2 + 200 * 1024**2:
            raise BringBackError(f"Reading this older copy needs {size * 2 / 1024**3:.1f} GB of free space on this disk for a moment.")
        with tempfile.TemporaryDirectory(prefix=OLDER, dir=paths.cache_dir()) as d:
            tmp = db.connect(Path(d) / "library.db")
            try:
                conn.backup(tmp)
                db.migrate(tmp, throw_away=True)
                yield tmp
            finally:
                tmp.close()
    finally:
        conn.close()


def tidy() -> None:
    """The app was closed while it read an older copy: its database (1 GB) is still in the cache."""
    for d in paths.cache_dir().glob(OLDER + "*"):
        shutil.rmtree(paths.long_path(d), ignore_errors=True)


class Names:
    """This library's key for a picture of the copy (None: not known here). ``coming``: files that
    come along with the run; for the preview their pictures are here already."""

    def __init__(self, conn: sqlite3.Connection, other: sqlite3.Connection, came_along: int | None,
                 coming: list[dict[str, Any]] | None = None) -> None:
        self.conn, self.other = conn, other
        self.coming = {str(r[0]) for f in coming or [] for r in other.execute(
            "SELECT item_key FROM items WHERE source_file_id = ? AND parent_id IS NULL", (f["id"],))}
        self.cuts: dict[str, str | None] = {}
        self.ids = {str(r[0]): int(r[1]) for r in conn.execute("SELECT item_key, id FROM items")}
        q = ("SELECT i.item_key, sf.sha256, sf.id FROM items i JOIN source_files sf ON sf.id = i.source_file_id "
             "WHERE i.kind = 'book' ORDER BY i.id")
        self.books = {str(r[1]): str(r[0]) for r in conn.execute(q) if r[1]}
        self.theirs = {str(r[0]): (r[1], int(r[2])) for r in other.execute(q)}
        self.came_along = came_along  # the copy's source rows up to this id were in it when it was made
        self.roots: dict[str, str | None] = {}

    def here(self, key: str) -> str | None:
        m = _PART.match(key)
        root, part = (m["root"], m["part"]) if m else (key, "")
        if root not in self.roots:
            self.roots[root] = self._root(root)
        r = self.roots[root]
        if r is None or r.startswith(COMING) or not _CUT.search(part):
            return None if r is None else r + part
        if key not in self.cuts:
            self.cuts[key] = self._same_box(key, r + part)
        return self.cuts[key]

    def _same_box(self, key: str, here: str) -> str | None:
        """A picture cut out of a page is numbered by what was found or drawn there before, so the
        same number can be another picture here: its box on the page tells."""
        box = self.other.execute(f"SELECT {_BOX} FROM items WHERE item_key = ?", (key,)).fetchone()
        if box is None or box[2] is None:
            return here  # a mark on something that is gone
        from .stages import books  # noqa: PLC0415

        kind = here[:here.rindex("#") + 2]  # "...#p0003#m": found (#s, #r) and drawn (#m) ones apart
        rows = self.conn.execute(f"SELECT item_key, hidden_reason, {_BOX} FROM items WHERE item_key >= ? AND item_key < ? "
                                 "AND bbox_w IS NOT NULL", (kind, kind[:-1] + chr(ord(kind[-1]) + 1))).fetchall()
        same = [(r[1] == "gone", r[0] != here, -iou, str(r[0])) for r in rows
                if (iou := books._iou(box, tuple(r)[2:])) >= books.MATCH_IOU]  # noqa: SLF001
        return min(same)[3] if same else None

    def _root(self, root: str) -> str | None:
        if root in self.coming:
            return COMING + root
        if root in self.theirs:
            sha, row = self.theirs[root]
            if sha in self.books:
                return self.books[sha]
            # the same book by name, with other content: it was replaced here (a good copy for a
            # damaged one) if the copy got it from here; else it is another book
            return root if root in self.ids and self.came_along is not None and row <= self.came_along else None
        if root in self.ids:
            return root
        r = self.other.execute("SELECT sf.sha256 FROM items i JOIN source_files sf ON sf.id = i.source_file_id "
                               "WHERE i.item_key = ?", (root,)).fetchone()
        if r is None or not r[0]:
            return None
        same = self.conn.execute(
            "SELECT i.item_key FROM source_files sf JOIN items i ON i.source_file_id = sf.id "
            "WHERE sf.sha256 = ? AND i.parent_id IS NULL ORDER BY i.id LIMIT 1", (r[0],)).fetchone()
        return str(same[0]) if same else None

    def exists(self, key: str) -> bool:
        return key in self.ids or key.startswith(COMING)


def added_files(conn: sqlite3.Connection, other: sqlite3.Connection, folder: Path,
                refused: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """Originals that came into the copy and are not here: file, place below ``sources/``, size,
    content, and the data files that belong to them. One that came along when the copy was made is
    none of them (it may have been replaced here since), unless the copy has it whole and this
    library's own is damaged. An original that is gone here comes back (``lost``).
    ``refused``: what this library did not take the last time, told once."""
    from . import inbox  # noqa: PLC0415
    from .importers import titles  # noqa: PLC0415

    here = {str(r[0]): str(r[1]) for r in conn.execute("SELECT sha256, status FROM source_files WHERE sha256 IS NOT NULL "
                                                       "AND media <> 'sidecar' ORDER BY status = 'missing' DESC")}
    mine = {int(r[0]): str(r[1]) for r in conn.execute("SELECT id, status FROM source_files")}
    base = folder / paths.sources_dir().name
    last = info(folder).get("last_source_id")
    out = []
    for r in other.execute("SELECT id, kind, media, relpath, size, sha256, status FROM source_files WHERE status IN ('ok', 'broken') "
                           "AND media <> 'sidecar' AND sidecar_of IS NULL AND sha256 IS NOT NULL ORDER BY relpath_key").fetchall():
        have = here.get(r["sha256"])
        if have not in (None, "missing") or r["sha256"] in refused:
            continue
        if have is None and last is not None and r["id"] <= last and not (r["status"] == "ok" and mine.get(r["id"]) == "broken"):
            continue
        if have == "missing" and (r["status"] != "ok" or not os.path.isfile(paths.long_path(base / r["relpath"]))):
            continue
        sidecars = [str(s[0]) for s in other.execute("SELECT relpath FROM source_files WHERE sidecar_of = ?", (r["id"],))]
        if r["kind"] in inbox.TITLES:  # one per title, in its folder: it belongs to all its pictures
            up = str(r["relpath"]).split("/")[:-1]
            sidecars += [x for n in range(len(up), 1, -1) if (x := "/".join([*up[:n], titles.INFO_FILE])) not in sidecars]
        out.append({"id": int(r["id"]), "kind": r["kind"], "media": r["media"], "place": r["relpath"], "size": int(r["size"]),
                    "sha256": r["sha256"], "name": str(r["relpath"]).rpartition("/")[2], "lost": have == "missing",
                    "sidecars": [s for s in sidecars if os.path.isfile(paths.long_path(base / s))]})
        if r["kind"] == "folders":
            _folders_of(other, out[-1])
    return out


def _folders_of(other: sqlite3.Connection, f: dict[str, Any]) -> None:
    """A picture of the user's own folders is one file here, but it can lie in several of them:
    each gives it a tag. And the web address it came from (``download_list.txt``)."""
    r = other.execute("SELECT meta_json FROM items WHERE source_file_id = ? AND parent_id IS NULL", (f["id"],)).fetchone()
    try:
        meta = json.loads(r[0] or "{}") if r else {}
    except ValueError:
        meta = {}
    top = "/".join(str(f["place"]).split("/")[:2])  # folders/<collection>
    at = {paths.rel_key(str(f["place"]).rpartition("/")[0])}  # one name for each other folder is enough for its tag
    f["also"] = []
    for x in meta.get("folder_paths") or []:
        if isinstance(x, str) and (d := paths.rel_key(f"{top}/{x}".rpartition("/")[0])) not in at:
            at.add(d)
            f["also"].append(f"{top}/{x}")
    if meta.get("source_url"):
        f["url"] = str(meta["source_url"])


def unfinished(folder: Path) -> int:
    """Files that were still being added on the copy when it was closed: they come in there, the
    next time it is opened."""
    n = 0
    for d in (folder / "data" / "inbox").glob("*/files"):
        try:
            n += sum(1 for e in os.scandir(paths.long_path(d)) if e.name.isdigit())
        except OSError:
            pass
    return n


# ------------------------------------------------------------------ preview


@dataclass
class Look:
    merged: merge3.Merged
    files: list[dict[str, Any]] = field(default_factory=list)
    has_base: bool = True
    lines: list[str] = field(default_factory=list)  # what comes back, one sentence each
    notes: list[str] = field(default_factory=list)  # changed on both sides, and what stays
    waiting: list[str] = field(default_factory=list)
    unfinished: int = 0

    @property
    def total(self) -> int:
        return self.merged.total + len(self.files)

    def as_dict(self) -> dict[str, Any]:
        return {"changes": self.total, "files": len(self.files), "file_bytes": sum(f["size"] for f in self.files),
                "lines": self.lines[:SHOW], "both_sides": self.notes[:SHOW], "both_sides_total": len(self.notes),
                "waiting": self.waiting[:SHOW], "waiting_total": len(self.waiting), "has_base": self.has_base,
                "unfinished": self.unfinished}


def _merge(conn: sqlite3.Connection, other: sqlite3.Connection, folder: Path,
           coming: list[dict[str, Any]] | None = None) -> tuple[merge3.Merged, Names, bool]:
    base = read_base(folder, conn)
    names = Names(conn, other, info(folder).get("last_source_id"), coming)
    m = merge3.merge(base or merge3.empty(), backup.export(other), backup.export(conn), name_here=names.here,
                     exists=names.exists, single=tagedit.single_facets(conn),
                     last_list_id=backup._setting_int(conn, backup.LAST_LIST_KEY))
    m.base["refused"] = sorted(_refused(base))
    return m, names, base is not None


def _refused(base: dict[str, Any] | None) -> frozenset[str]:
    rows = (base or {}).get("refused")
    return frozenset(str(x) for x in rows) if isinstance(rows, list) else frozenset()


def look(conn: sqlite3.Connection, folder: Path) -> Look:
    """What a run would do now."""
    with reading(folder) as other:
        if handcopy.replaced(info(folder), other):  # copied over by hand and not opened since: nobody changed anything
            return Look(merge3.Merged(data={}, base={}))
        files = added_files(conn, other, folder, _refused(read_base(folder, conn)))
        m, names, has_base = _merge(conn, other, folder, files)
        x = _worded(Look(m, files, has_base, unfinished=unfinished(folder)), conn, other)
        if x.unfinished:
            x.lines.append(_not_in_yet(x.unfinished))
        return x


def _not_in_yet(n: int) -> str:
    return (f"{_n(n, 'file')} {'was' if n == 1 else 'were'} still being added on the copy when it was closed. Open the copy once, so "
            f"that {'it comes' if n == 1 else 'they come'} in there")


def pending(conn: sqlite3.Connection, folder: Path) -> int:
    """How many changes wait on the copy (an update of the copy would lose them)."""
    return look(conn, folder).total


# ------------------------------------------------------------------ words for the screen


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def _picture(conns: tuple[sqlite3.Connection, ...], key: str) -> str:
    for c in conns:
        r = c.execute("SELECT title, page_no FROM items WHERE item_key = ?", (key.lstrip(COMING),)).fetchone()
        if r is not None and r[0]:
            return f"{r[0]}, p. {r[1]}" if r[1] else str(r[0])
    return key.lstrip(COMING).partition(":")[2] or key


def _worded(x: Look, conn: sqlite3.Connection, other: sqlite3.Connection) -> Look:
    m = x.merged
    for lost, one, many in ((False, "new file", "new files"), (True, "original that is gone here", "originals that are gone here")):
        files = [f["name"] for f in x.files if f["lost"] == lost]
        if files:
            names = ", ".join(files[:3]) + (f" and {len(files) - 3:,} more" if len(files) > 3 else "")
            x.lines.append(f"{_n(len(files), one, many)}: {names}")
    fav = [_n(n, word) for n, word in ((m.favourites["added"], "new favourite"), (m.favourites["removed"], "favourite removed")) if n]
    if fav:
        x.lines.append(", ".join(fav).replace("favourite removeds", "favourites removed"))
    x.lines += [_list_line(e) for e in m.lists]
    if m.tags:
        x.lines.append(f"{_n(m.tags, 'tag change')} on {_n(len(m.tagged), 'picture')}")
    if m.notes:
        x.lines.append(_n(m.notes, "note"))
    if m.decisions:
        again = "" if not m.books else "; it is processed again" if len(m.books) == 1 else "; they are processed again"
        x.lines.append(f"{_n(m.decisions, 'correction')} in {_n(max(1, len(m.corrected)), 'book')} (Review books){again}")
    if m.boards:
        x.lines.append(_n(m.boards, "board"))
    x.notes = [_both_line(c, (conn, other)) for c in m.conflicts]
    seen: dict[str, int] = {}
    for w in m.waiting:
        seen[w["item"]] = seen.get(w["item"], 0) + 1
    x.waiting = [f"{_picture((other, conn), k)} ({_n(n, 'mark')})" for k, n in seen.items()]
    return x


def _list_line(e: dict[str, Any]) -> str:
    if e["what"] == ["order_of_lists"]:
        return "The order of your lists"
    name = f'"{e["name"]}"'
    pics = [w for n, w in ((e["added"], f"{_n(e['added'], 'picture')} added"), (e["removed"], f"{_n(e['removed'], 'picture')} removed")) if n]
    if "deleted" in e["what"]:
        return f"List {name} deleted"
    if "new" in e["what"] or "back" in e["what"]:
        return f"{'New list' if 'new' in e['what'] else 'List'} {name} " + (f"with {_n(e['added'], 'picture')}" if e["added"] else "(empty)")
    more = [w for k, w in (("colour", "new colour"), ("order", "new order")) if k in e["what"]]
    if "renamed" in e["what"]:
        return ", ".join([f'List "{e["from"]}" is now {name}', *pics, *more])
    return f"List {name}: " + ", ".join([*pics, *more])


def _both_line(c: dict[str, Any], conns: tuple[sqlite3.Connection, ...]) -> str:
    """One sentence for something that was changed here and on the copy."""
    what, lst = c["what"], f'"{c.get("list")}"'
    if what == "tag":
        pic = _picture(conns, c["item"])
        if isinstance(c["here"], str):
            return f'{pic}: "{c["here"]}" was chosen here and "{c["value"]}" on the copy; "{c["here"]}" stays'
        return (f'{pic}: "{c["value"]}" was set here and removed on the copy; it stays' if c["here"]
                else f'{pic}: "{c["value"]}" was removed here and set on the copy; it stays removed')
    if what == "note":
        return {"both": "{}: the note was changed on both sides; both texts are kept",
                "here": "{}: the note was deleted on the copy but changed here; it stays",
                "copy": "{}: the note was deleted here but changed on the copy; it is back"}[c["kept"]].format(_picture(conns, c["item"]))
    if what == "decision":
        return f"{_decided(c, conns)}: corrected in another way here than on the copy; this library's correction stays"
    return {
        "list_deleted_copy": f"List {lst} was deleted on the copy but is not the same here; it stays",
        "list_deleted_here": f"List {lst} was deleted here but changed on the copy; it is back",
        "list_name": f'List {lst} is called "{c.get("copy")}" on the copy; this name stays',
        "list_colour": f"List {lst} has another colour on the copy; this library's stays",
        "order_in_list": f"List {lst} was sorted on both sides; this library's order stays",
        "order_of_lists": "Your lists were sorted on both sides; this library's order stays",
    }[what]


def _decided(c: dict[str, Any], conns: tuple[sqlite3.Connection, ...]) -> str:
    sha, _, part = str(c["target"]).partition(":")
    if c["target"].startswith(merge3.EVO):
        return _picture(conns, c["target"][len(merge3.EVO):].partition("|")[0])
    for conn in conns:
        r = conn.execute("SELECT i.title FROM items i JOIN source_files sf ON sf.id = i.source_file_id "
                         "WHERE i.kind = 'book' AND sf.sha256 = ?", (sha,)).fetchone()
        if r is not None:
            return f"{r[0]}, p. {part}" if part else str(r[0])
    return "A book"


# ------------------------------------------------------------------ writing


class Stopped(RuntimeError):
    """The app closes: what is not here yet is offered again next time."""


def apply(conn: sqlite3.Connection, folder: Path, say: Callable[[str], None] | None = None,
          refused: frozenset[str] = frozenset()) -> tuple[Look, dict[str, Any]]:
    """Merge the user data in one transaction: read here, merge, write, so a change made in
    the app meanwhile is either part of it or comes after it. ``refused``: files that did not
    come in and never will, for the copy's next base."""
    from . import importer  # noqa: PLC0415  (its lock keeps imports out while we write)

    report: dict[str, Any] = {"backup": None, "base_written": False}
    kept = _kept_key(_raw_base(folder))
    lock = importer.import_lock()
    if not _take_turn(lock, say or (lambda m: None)):
        raise Stopped
    try:
        with reading(folder) as other:
            first, _, _ = _merge(conn, other, folder)
            if first.total:
                report["backup"] = backup.make_zip(conn, backup.safety_dir()).relative_to(paths.data_dir()).as_posix()
            with db.transaction(conn):
                m, names, has_base = _merge(conn, other, folder)
                if m.total:
                    backup.write_all(conn, m.data, names.ids, report, books=m.books, tagged=m.tagged)
                m.base["refused"] = sorted(refused | _refused(m.base))
                conn.execute(  # until the drive has it: what is merged is merged
                    "INSERT OR REPLACE INTO settings_kv (key, value) VALUES (?, ?)", (kept, json.dumps(m.base, ensure_ascii=False)))
            seen = _worded(Look(m, [], has_base), conn, other)
        if m.total:
            backup.write_export(conn)
    finally:
        lock.release()
    report["base_written"] = write_base(folder, m.base)
    if report["base_written"]:
        conn.execute("DELETE FROM settings_kv WHERE key = ?", (kept,))
    LOG.info("brought back %d change(s), %d on both sides, %d waiting", m.total, len(m.conflicts), len(m.waiting))
    return seen, report


def write_base(folder: Path, base: dict[str, Any]) -> bool:
    """The copy's next base. False when the drive cannot be written to (or is gone): this library
    keeps it then (``KEPT``)."""
    from . import inbox  # noqa: PLC0415

    raw = json.dumps(base, ensure_ascii=False, indent=1).encode("utf-8")
    try:
        inbox._retry(lambda: backup._atomic_write(folder / BASE, raw))  # noqa: SLF001 - a virus scanner may look at it
        return True
    except OSError as e:
        LOG.warning("the copy's base could not be written: %s", e)
        return False


def check(conn: sqlite3.Connection, folder: Path) -> None:
    """Is this a copy of this library that can be read now? Raises BringBackError."""
    if handcopy.question() is not None:
        raise BringBackError(handcopy.ANSWER_FIRST)
    if not (folder / "library.toml").is_file() or not (folder / "data" / "library.db").is_file():
        raise BringBackError(f"There is no copy of the library in {folder}.")
    d = info(folder)
    if d and d.get("state") != "ready" and d.get("last_source_id") is None:  # an update that was cut off left it whole
        raise BringBackError("This copy is not finished. Finish it first; nobody has worked with it yet.")
    if paths.same_real_path(folder, paths.root()):
        raise BringBackError("This is this library itself, not a copy of it.")
    with reading(folder) as other:
        if db.library_id(conn) != db.library_id(other):
            raise BringBackError("This is a copy of another library: its changes do not belong here.")


def _take_turn(lock: jobs._Lock, say: Callable[[str], None]) -> bool:
    """Take the import lock; an update or an add that runs is waited for. False: the app closes."""
    said = False
    while True:
        try:
            lock.acquire()
            return True
        except jobs.Busy:
            if jobs.stop_requested():
                return False
            if not said:
                say("Waiting until the update that runs is done ...")
                said = True
            time.sleep(0.5)


def bring_files(files: list[dict[str, Any]], folder: Path) -> dict[str, Any]:
    """Import the files that were added on the copy, each to the place it has there, with the
    data files that belong to it. The copy's files are only read. Returns the add's result
    (``inbox.no_result``), with ``error`` when it could not go on."""
    from . import importer, inbox  # noqa: PLC0415

    here, label = folder / paths.sources_dir().name, f"Brought back from {folder.drive or folder.name}"
    take: dict[str, tuple[Path, str, str | None]] = {}
    for f in files:  # data files first: a drive that is pulled out leaves no picture without its own
        for p in f["sidecars"]:  # one _info.json for many pictures
            take.setdefault(p, (here / p, p, None))
        take[f["place"]] = (here / f["place"], f["place"], f["sha256"])
    used = {paths.rel_key(p) for p in take}
    for f in files:  # then its other folders: two pictures can have the same name there
        for n, p in enumerate(f.get("also", [])):
            stem, dot, end = p.rpartition(".")
            free = next(x for x in (p, *(f"{stem} ({k}){dot}{end}" for k in range(2, len(used) + 3))) if paths.rel_key(x) not in used)
            used.add(paths.rel_key(free))
            f["also"][n] = free
            take[free] = (here / f["place"], free, f["sha256"])
    if not any(os.path.isfile(paths.long_path(here / f["place"])) for f in files):
        raise inbox.AddError(409, "They are no longer on the drive.")
    for b in [b for x in inbox.ids() if (b := inbox.read(x))]:  # left by a run that was refused or cut off: read anew
        if b.get("by") == "library" and b.get("label") == label and b["state"] in ("open", "stopped"):
            inbox.Inbox().drop(str(b["id"]))
    with _addresses(files) as lists:
        bid = inbox.from_files([*((p, place, None) for place, p in lists.items()), *take.values()], label=label, stop=jobs.stop_requested)
    r = importer.import_all(batches=[bid])
    add = next(iter(r.get("adds") or []), {})
    return {**(add.get("result") or inbox.no_result()), **({"error": add["error"]} if add.get("error") else {})}


@contextmanager
def _addresses(files: list[dict[str, Any]]) -> Iterator[dict[str, Path]]:
    """The web addresses of pictures as the lists the importer reads: place -> file."""
    from .importers.folders import LIST_NAME  # noqa: PLC0415

    lines: dict[str, list[str]] = {}
    for f in files:
        for p in (f["place"], *f.get("also", [])) if f.get("url") else ():
            at, _, name = p.rpartition("/")
            lines.setdefault(f"{at}/{LIST_NAME}", []).append(f"{name} {f['url']}")
    paths.cache_dir().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=OLDER, dir=paths.cache_dir()) if lines else nullcontext("") as d:
        out = {}
        for n, (place, text) in enumerate(lines.items()):
            out[place] = Path(d) / f"{n}.txt"
            out[place].write_text("\n".join(text), encoding="utf-8")
        yield out


@jobs.keep_awake()
def run(folder: Path, say: Callable[[str], None] | None = None,
        bring_files: Callable[[list[dict[str, Any]], Path], dict[str, Any]] = bring_files,
        process: Callable[[], None] | None = None) -> dict[str, Any]:
    """Everything: files, processing, user data, base. ``process`` runs the quick stages
    (the command line gives it)."""
    say = say or (lambda m: None)
    folder = Path(folder)
    conn = db.open_db()
    conn.execute("PRAGMA synchronous = FULL")  # what is told to be here is on the disk before the copy is told
    try:
        check(conn, folder)
        out: dict[str, Any] = {"ok": True, "added": None}
        with reading(folder) as other:
            if handcopy.replaced(info(folder), other):
                return out | {"added": None, "base_written": True} | Look(merge3.Merged(data={}, base={})).as_dict()
            files = added_files(conn, other, folder, _refused(read_base(folder, conn)))
        refused: frozenset[str] = frozenset()
        if files:
            from . import importer, inbox  # noqa: PLC0415

            say(f"Bringing {_n(len(files), 'new file')} ...")
            try:
                out["added"] = bring_files(files, folder)
            except (importer.ImportRefused, inbox.AddError) as e:  # no room: the rest comes back all the same
                out["added"] = {"error": str(e)}
            else:
                if not (out["added"] or {}).get("error") and not jobs.stop_requested():
                    refused = _not_taken(conn, folder, files)
            if process is not None:
                process()
            if jobs.stop_requested():  # the app closes: the files go on by themselves, the rest is asked for again
                raise Stopped
        say("Bringing your changes ...")
        seen, report = apply(conn, folder, say, refused)
        out |= report | seen.as_dict() | {"unfinished": unfinished(folder)}
        if out["unfinished"]:
            out["lines"].append(_not_in_yet(out["unfinished"]))
        if process is not None and (seen.merged.books or seen.merged.waiting):
            process()  # books whose corrections came along are cut again, pages of new books made; then marks on them
            if seen.merged.waiting:
                late, more = apply(conn, folder, say)
                out["changes"] += late.total
                out["lines"] += late.lines
                out["both_sides"] += late.notes
                out["waiting"], out["waiting_total"] = late.waiting[:SHOW], len(late.waiting)
                out["base_written"] = more["base_written"]
        return out
    except Stopped:
        return out | {"ok": False, "stopped": True}
    finally:
        conn.close()


def _not_taken(conn: sqlite3.Connection, folder: Path, files: list[dict[str, Any]]) -> frozenset[str]:
    """Whole files this library did not take (it has another version, say): told once, and no
    change that waits from now on. They stay on the drive."""
    from . import importer  # noqa: PLC0415

    here = folder / paths.sources_dir().name
    out = set()
    for f in files:
        r = conn.execute("SELECT 1 FROM source_files WHERE sha256 = ? AND status <> 'missing'", (f["sha256"],)).fetchone()
        try:
            if r is None and importer.sha256_file(here / f["place"]) == f["sha256"]:
                out.add(str(f["sha256"]))
        except OSError:
            pass  # not readable: offered again
    return frozenset(out)


def job(folder: Path | str, say: Callable[[str], None] | None = None,
        process: Callable[[], None] | None = None) -> dict[str, Any]:
    """``run`` as the app shows it: its state is where that of a copy is (``drivecopy.status``),
    and the two never run at the same time. Returns how it ended, like ``drivecopy.run``."""
    from . import drivecopy, drives, inbox  # noqa: PLC0415  (drivecopy asks this module what waits on a copy)

    place = drivecopy.place(folder)
    lock = drivecopy._lock()  # noqa: SLF001
    lock.acquire()
    try:
        j = drivecopy.Job("bring_back", drivecopy.Look(place, "update", drives.drive_of(place)), say)

        def told(text: str) -> None:
            j.at(text)
            j.show(True)
            if say is not None:
                say(text)
        try:
            j.phase("Bringing changes back", [])
            r = run(place, told, process=process)
        except BringBackError as e:
            return j.end("failed", error=str(e))
        except (OSError, sqlite3.Error, db.DatabaseError) as e:
            LOG.exception("bringing changes back from %s failed", place)
            why = inbox.trouble(e) if isinstance(e, OSError) else str(e)  # Windows' own words come in its language
            return j.end("failed", error=f"The changes could not be brought back ({why}). Nothing is lost; try again.")
        except Exception as e:  # noqa: BLE001 - the page must not show something that runs for ever
            LOG.exception("bringing changes back from %s failed", place)
            return j.end("failed", error=f"Something went wrong in the app ({type(e).__name__}: {e}). Nothing is lost; try again.")
        if r.get("stopped"):
            return j.end("stopped", "The library was closed before everything was back. Bring the changes back once more: "
                                    "what is here already does not come twice.")
        try:
            copyinfo.remember(place)  # the main page looks there from now on
        except OSError as e:
            LOG.warning("the place of the copy cannot be noted: %s", e)
        return j.end("done", _ending(r, drivecopy.on(place)), report=r)
    finally:
        lock.release()


def _ending(r: dict[str, Any], where: str) -> str:
    """How it went, in some short sentences."""
    added = r.get("added") or {}
    kept = sum(1 for f in added.get("failed") or [] if f.get("kept"))  # damaged, but in the library
    failed = int(added.get("failed_total") or 0) - kept
    n = int(r.get("changes") or 0) + sum((added.get("added") or {}).values()) + kept
    out = []
    if n:
        out.append(f"{_n(n, 'change')} from {where} {'is' if n == 1 else 'are'} in this library now.")
    elif not (failed or added.get("error") or r.get("waiting_total") or r.get("both_sides_total")):
        out.append(f"There is nothing new on {where}.")
    else:
        out.append(f"Nothing from {where} could be taken over.")
    if added.get("error"):
        out.append(f"The files that were added there did not come: {added['error']}")
    elif failed:
        out.append(f"{_n(failed, 'file')} could not be added.")
    if kept:
        out.append(f"{_n(kept, 'file')} that came {'is' if kept == 1 else 'are'} damaged.")
    if not r.get("base_written"):
        out.append("The drive could not be written to. This library remembers what is here already.")
    return " ".join(out)
