"""User data backup and restore.

User data is what the user made by hand and must never be lost: manual tags and their
tombstones, notes, favorites, collections, boards and review overrides. Everything else
in the database can be rebuilt from ``sources/`` by import and ingest.

* ``export(conn)`` turns it into plain JSON. Items are named by their stable ``item_key``
  (not the row id), so the export can be restored into a fresh database after a re-import.
* ``write_export`` keeps ``data/userdata/userdata.json`` current.
* ``make_zip`` writes ``userdata-<date>-<time>.zip`` (one ``userdata.json`` inside), checks it
  and only then gives it its name; the default folder ``data/userdata/backups/`` keeps the
  newest ``KEEP`` zips (only names this module makes). A second disk set as
  ``[backup] mirror`` in machine.toml gets a copy, rotated the same way.
* ``daily`` makes one zip a day, and none when nothing changed since the newest zip.
* ``restore`` reads a zip, reports what it would do and, with ``apply=True``, first zips the
  current user data, then replaces the user data in one transaction.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sqlite3
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config, db, jobs, log, paths

FORMAT = "visual-library-userdata"
VERSION = 2  # 2: lists carry their id, colour and place in the order
RESTORES_KEY = "userdata.restores"  # settings_kv: how many restores replaced the user data (undo checks it)
LAST_LIST_KEY = "lists.last_id"  # settings_kv: the highest list id ever given (ids are never reused)
_EXPORT_LOCK = threading.Lock()  # one export file write at a time in this process (lists, tags, the daily backup)
KEEP = 10
MEMBER = "userdata.json"
_ZIP_RE = re.compile(r"^userdata-(\d{4}-\d{2}-\d{2})-(\d{6})(?:-(\d+))?\.zip$")
SCOPES = ("book", "page", "pair", "region", "item")  # review_overrides.scope (migration 0001)
MAX_ZIP_BYTES = 512 * 1024**2  # far above any real export; refuses a wrong file early


class BackupError(RuntimeError):
    pass


def userdata_dir() -> Path:
    return paths.data_dir() / "userdata"


def backups_dir() -> Path:
    return userdata_dir() / "backups"


# ------------------------------------------------------------------ export

def export(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every piece of user data, read in one snapshot (a change between two tables can't
    give a mixed export)."""
    if conn.in_transaction:  # already inside one: it is the snapshot
        return _export(conn)
    conn.execute("BEGIN")
    try:
        return _export(conn)
    finally:
        conn.execute("COMMIT")  # read only: nothing to keep or lose


def _export(conn: sqlite3.Connection) -> dict[str, Any]:
    q = conn.execute
    tags = [
        {"item": r[0], "facet": r[1], "value": r[2], "tombstone": bool(r[3]), "created_at": r[4]}
        for r in q("SELECT i.item_key, t.facet, t.value, it.tombstone, it.created_at FROM item_tags it "
                   "JOIN items i ON i.id = it.item_id JOIN tags t ON t.id = it.tag_id "
                   "WHERE it.origin = 'manual' ORDER BY i.item_key, t.facet, t.value_key")
    ]
    notes = [{"item": r[0], "text": r[1], "updated_at": r[2]}
             for r in q("SELECT i.item_key, n.text, n.updated_at FROM notes n JOIN items i ON i.id = n.item_id "
                        "ORDER BY i.item_key")]
    favorites = [{"item": r[0], "added_at": r[1]}
                 for r in q("SELECT i.item_key, f.added_at FROM favorites f JOIN items i ON i.id = f.item_id "
                            "ORDER BY i.item_key")]
    collections = []
    for c in q("SELECT id, name, created_at, updated_at, color, position FROM collections "
               "ORDER BY position, name_key").fetchall():
        members = [{"item": r[0], "position": r[1], "added_at": r[2]}
                   for r in q("SELECT i.item_key, ci.position, ci.added_at FROM collection_items ci "
                              "JOIN items i ON i.id = ci.item_id WHERE ci.collection_id = ? "
                              "ORDER BY ci.position, i.item_key", (c[0],))]
        collections.append({"id": c[0], "name": c[1], "color": c[4], "position": c[5], "created_at": c[2],
                            "updated_at": c[3], "items": members})
    boards = [{"name": r[0], "scene_json": r[1], "created_at": r[2], "updated_at": r[3]}
              for r in q("SELECT name, scene_json, created_at, updated_at FROM boards ORDER BY id")]
    overrides = [{"scope": r[0], "target": r[1], "decision_json": r[2], "updated_at": r[3]}
                 for r in q("SELECT scope, target, decision_json, updated_at FROM review_overrides "
                            "ORDER BY scope, target")]
    return {
        "format": FORMAT,
        "version": VERSION,
        "created_at": db.now(),
        "schema_version": db.user_version(conn),
        "manual_tags": tags,
        "notes": notes,
        "favorites": favorites,
        "collections": collections,
        "boards": boards,
        "review_overrides": overrides,
    }


def counts(data: dict[str, Any]) -> dict[str, int]:
    return {
        "manual_tags": len(data.get("manual_tags", [])),
        "notes": len(data.get("notes", [])),
        "favorites": len(data.get("favorites", [])),
        "collections": len(data.get("collections", [])),
        "collection_items": sum(len(c.get("items", [])) for c in data.get("collections", [])),
        "boards": len(data.get("boards", [])),
        "review_overrides": len(data.get("review_overrides", [])),
    }


def _content(data: dict[str, Any]) -> str:
    """The export without its time stamp: equal strings mean nothing changed."""
    return json.dumps({k: v for k, v in data.items() if k != "created_at"}, sort_keys=True, ensure_ascii=False)


def _atomic_write(target: Path, raw: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    # a name of its own per writer: two writers never share (and truncate) one unfinished file
    part = target.with_name(f"{target.name}.{os.getpid()}-{threading.get_ident()}.part")
    with open(paths.long_path(part), "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(paths.long_path(part), paths.long_path(target))


def write_export(conn: sqlite3.Connection, data: dict[str, Any] | None = None) -> Path:
    target = userdata_dir() / MEMBER
    with _EXPORT_LOCK:  # read and write in turn: the newest export is always the one left in place
        data = data or export(conn)
        _atomic_write(target, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
    return target


# ------------------------------------------------------------------ zips

def _order(f: Path) -> tuple[str, str, int]:
    m = _ZIP_RE.match(f.name)
    assert m
    return m.group(1), m.group(2), int(m.group(3) or 1)  # "-2" is the second zip of that second


def _zip_names(folder: Path) -> list[Path]:
    """Backup zips this module named, newest first."""
    try:
        files = [f for f in folder.iterdir() if f.is_file() and _ZIP_RE.match(f.name)]
    except OSError:
        return []
    return sorted(files, key=_order, reverse=True)


def rotate(folder: Path, keep: int = KEEP, protect: tuple[Path, ...] = ()) -> list[Path]:
    """Remove all but the newest ``keep`` backup zips that this module named (never one in ``protect``)."""
    removed = [f for f in _zip_names(folder)[keep:] if not any(paths.same_path(f, x) for x in protect)]
    for f in removed:
        f.unlink()
        log.get("vislib.backup").info("rotated out %s", f.name)
    return removed


def read_zip(zip_path: Path) -> dict[str, Any]:
    """The export inside a backup zip, checked; BackupError with a plain reason otherwise."""
    try:
        size = os.path.getsize(paths.long_path(zip_path))
    except OSError as e:
        raise BackupError(f"cannot read the backup file: {zip_path.name}") from e
    if size > MAX_ZIP_BYTES:
        raise BackupError(f"{zip_path.name} is too big to be a Visual Library backup")
    try:
        with zipfile.ZipFile(paths.long_path(zip_path)) as z:
            info = z.getinfo(MEMBER)
            if info.file_size > MAX_ZIP_BYTES:
                raise BackupError(f"{zip_path.name} is too big to be a Visual Library backup")
            data = json.loads(z.read(info).decode("utf-8"))
    except KeyError as e:
        raise BackupError(f"{zip_path.name} is not a Visual Library backup (no {MEMBER} inside)") from e
    except (zipfile.BadZipFile, OSError, ValueError, UnicodeDecodeError) as e:
        raise BackupError(f"{zip_path.name} is damaged or not a Visual Library backup") from e
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise BackupError(f"{zip_path.name} is not a Visual Library backup")
    if not isinstance(data.get("version"), int) or data["version"] > VERSION:
        raise BackupError(f"{zip_path.name} was made by a newer version of the app (format {data.get('version')})")
    _validate(data)
    return data


def _validate(data: dict[str, Any]) -> None:
    def rows(key: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
        v = data.get(key, [])
        if not isinstance(v, list) or not all(isinstance(r, dict) for r in v):
            raise BackupError(f"the backup is damaged ({key})")
        for r in v:
            for f in fields:
                if not isinstance(r.get(f), str):
                    raise BackupError(f"the backup is damaged ({key}.{f})")
        return v

    def optional(r: dict[str, Any], where: str, fields: tuple[str, ...]) -> None:
        for f in fields:  # times and texts that may be missing; anything else is damage
            if r.get(f) is not None and not isinstance(r[f], str):
                raise BackupError(f"the backup is damaged ({where}.{f})")

    for r in rows("manual_tags", ("item", "facet", "value")):
        optional(r, "manual_tags", ("created_at",))
        if not isinstance(r.get("tombstone", False), (bool, int)):
            raise BackupError("the backup is damaged (manual_tags.tombstone)")
    for r in rows("notes", ("item", "text")):
        optional(r, "notes", ("updated_at",))
    for r in rows("favorites", ("item",)):
        optional(r, "favorites", ("added_at",))
    def number(v: Any) -> bool:
        try:
            return v is None or (not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v))
        except (OverflowError, ValueError):  # an integer too big for a float
            return False

    for c in rows("collections", ("name",)):
        optional(c, "collections", ("created_at", "updated_at", "color"))  # id, color, position: version 2
        if not number(c.get("position")):
            raise BackupError("the backup is damaged (collections.position)")
        cid = c.get("id")
        if cid is not None and (isinstance(cid, bool) or not isinstance(cid, int) or not 0 < cid < 2 ** 62):
            raise BackupError("the backup is damaged (collections.id)")
        if not isinstance(c.get("items", []), list):
            raise BackupError("the backup is damaged (collections.items)")
        for m in c.get("items", []):
            if not isinstance(m, dict) or not isinstance(m.get("item"), str):
                raise BackupError("the backup is damaged (collections.items)")
            optional(m, "collections.items", ("added_at",))
            if not number(m.get("position")):
                raise BackupError("the backup is damaged (collections.items.position)")
    for b in rows("boards", ("name",)):
        optional(b, "boards", ("scene_json", "created_at", "updated_at"))
    for o in rows("review_overrides", ("scope", "target", "decision_json")):
        optional(o, "review_overrides", ("updated_at",))
        if o["scope"] not in SCOPES:
            raise BackupError("the backup is damaged (review_overrides.scope)")


def safety_dir() -> Path:
    """Zips of the user data as it was just before a restore (rotated on their own)."""
    return backups_dir() / "before-restore"


def make_zip(conn: sqlite3.Connection, dest: Path | None = None, data: dict[str, Any] | None = None,
             protect: tuple[Path, ...] = ()) -> Path:
    """Write a checked backup zip. In the default folder: rotate it and copy to the mirror;
    in ``safety_dir()``: rotate that folder only. Never removes a zip in ``protect``."""
    data = data or export(conn)
    folder = dest or backups_dir()
    folder.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    if shutil.disk_usage(paths.long_path(folder)).free < len(raw) * 2 + 20 * 1024**2:
        raise BackupError(f"not enough free disk space in {folder}")
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")  # local time: what the user sees in Explorer
    target = folder / f"userdata-{stamp}.zip"
    n = 2
    while target.exists():
        target = folder / f"userdata-{stamp}-{n}.zip"
        n += 1
    part = target.with_name(target.name + ".part")
    try:
        with zipfile.ZipFile(paths.long_path(part), "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr(MEMBER, raw)
        with open(paths.long_path(part), "rb+") as f:
            os.fsync(f.fileno())
        if _content(read_zip(part)) != _content(data):
            raise BackupError("the backup zip did not read back the same")
        os.replace(paths.long_path(part), paths.long_path(target))
    finally:
        if part.exists():
            part.unlink()  # our own unfinished file
    if dest is None:
        rotate(folder, protect=protect)
        _mirror(target)
    elif paths.same_path(folder, safety_dir()):
        rotate(folder, protect=(*protect, target))
    log.get("vislib.backup").info("backup %s %s", target.name, counts(data))
    return target


def _mirror(zip_path: Path) -> Path | None:
    """Copy a backup zip to the second disk named in machine.toml, if any (a failure is logged, not fatal)."""
    try:
        mirror = config.machine_settings().backup_mirror
    except config.ConfigError:
        return None
    if mirror is None:
        return None
    try:
        mirror.mkdir(parents=True, exist_ok=True)
        target = mirror / zip_path.name
        part = target.with_name(target.name + ".part")
        shutil.copyfile(paths.long_path(zip_path), paths.long_path(part))
        read_zip(part)
        os.replace(paths.long_path(part), paths.long_path(target))
        rotate(mirror)
        return target
    except (OSError, BackupError) as e:
        log.get("vislib.backup").warning("mirror copy failed: %s", e)
        return None


def latest(folder: Path | None = None) -> Path | None:
    names = _zip_names(folder or backups_dir())
    return names[0] if names else None


def daily(conn: sqlite3.Connection) -> dict[str, Any]:
    """Keep userdata.json current; make today's zip unless one exists or nothing changed."""
    data = export(conn)
    write_export(conn, data)
    newest = latest()
    today = datetime.now().strftime("%Y-%m-%d")
    if newest is not None:
        m = _ZIP_RE.match(newest.name)
        if m and m.group(1) == today:  # (only zips of this module; the date part is local time)
            return {"made": None, "reason": "today's backup exists", "latest": newest.name}
        try:
            if _content(read_zip(newest)) == _content(data):
                return {"made": None, "reason": "nothing changed since the last backup", "latest": newest.name}
        except BackupError:
            pass  # a damaged newest zip: make a good one
    z = make_zip(conn, data=data)
    return {"made": z.name, "reason": "daily backup", "latest": z.name, "counts": counts(data)}


def changed_since(zip_path: Path) -> bool:
    """Does the library's user data differ from this zip? (True when it cannot be read.)"""
    try:
        old = read_zip(zip_path)
        conn = db.connect(readonly=True)
    except (BackupError, db.DatabaseError, sqlite3.Error):
        return True
    try:
        return _content(export(conn)) != _content(old)
    finally:
        conn.close()


def age_days(folder: Path | None = None) -> float | None:
    """Days since the newest backup zip (None when there is none), for vl doctor."""
    newest = latest(folder)
    if newest is None:
        return None
    return (datetime.now().timestamp() - newest.stat().st_mtime) / 86400


# ------------------------------------------------------------------ restore

def _setting_int(conn: sqlite3.Connection, key: str) -> int:
    r = conn.execute("SELECT value FROM settings_kv WHERE key = ?", (key,)).fetchone()
    try:
        return int(r[0]) if r else 0
    except (TypeError, ValueError):
        return 0


def _set_setting(conn: sqlite3.Connection, key: str, value: int) -> None:
    conn.execute("INSERT INTO settings_kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                 (key, str(int(value))))


def _tag_id(conn: sqlite3.Connection, facet: str, value: str) -> int:
    key = db.fold(value)
    row = conn.execute("SELECT id FROM tags WHERE facet = ? AND value_key = ?", (facet, key)).fetchone()
    if row:
        return int(row[0])
    return int(conn.execute("INSERT INTO tags (facet, value, value_key) VALUES (?, ?, ?)",
                            (facet, value, key)).lastrowid)


def plan_restore(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    """What a restore would do: counts in the backup, items it names that this library lacks."""
    keys: set[str] = set()
    for k in ("manual_tags", "notes", "favorites"):
        keys.update(r["item"] for r in data.get(k, []))
    for c in data.get("collections", []):
        keys.update(m["item"] for m in c.get("items", []))
    known: set[str] = set()
    ks = sorted(keys)
    for i in range(0, len(ks), 500):
        chunk = ks[i:i + 500]
        known.update(r[0] for r in conn.execute(
            f"SELECT item_key FROM items WHERE item_key IN ({','.join('?' * len(chunk))})", chunk))  # noqa: S608
    missing = sorted(keys - known)
    return {
        "backup": counts(data),
        "current": counts(export(conn)),
        "created_at": data.get("created_at"),
        "items_named": len(keys),
        "items_missing": len(missing),
        "missing_examples": missing[:10],
    }


def restore(conn: sqlite3.Connection, zip_path: Path, apply: bool = False) -> dict[str, Any]:
    """Replace the library's user data with a backup's. Without ``apply`` only reports.

    Records whose item is not in this library are skipped and counted (they come back
    with a later restore once the item is imported again). Before anything changes, the
    current user data is zipped into ``safety_dir()``; a failed restore changes nothing.
    """
    data = read_zip(zip_path)
    report = plan_restore(conn, data)
    report["applied"] = False
    if not apply:
        return report
    from . import importer  # noqa: PLC0415  (the import lock keeps imports out while we write)

    lock = importer.import_lock()
    lock.acquire()  # jobs.Busy while an import runs
    try:
        report["safety_backup"] = make_zip(conn, safety_dir(), protect=(zip_path,)).relative_to(
            paths.data_dir()).as_posix()
        ids = {r[0]: r[1] for r in conn.execute("SELECT item_key, id FROM items")}
        try:
            _replace(conn, data, ids, report)
        except sqlite3.Error as e:  # rolled back: the user data is as it was
            raise BackupError(f"the restore did not go through and nothing was changed ({e})") from e
        write_export(conn)
    finally:
        lock.release()
    report["applied"] = True
    report["after"] = counts(export(conn))
    log.get("vislib.backup").info("restored %s: %s, %d skipped", zip_path.name, report["after"],
                                  report["skipped_records"])
    return report


def _replace(conn: sqlite3.Connection, data: dict[str, Any], ids: dict[str, int], report: dict[str, Any]) -> None:
    with db.transaction(conn):
        write_all(conn, data, ids, report)


def write_all(conn: sqlite3.Connection, data: dict[str, Any], ids: dict[str, int], report: dict[str, Any],
              books: set[str] | None = None, tagged: set[str] | None = None) -> None:
    """Make the user data in the database equal to ``data``, inside the caller's transaction.
    ``ids``: item key -> id. A merge says what differs: ``books`` (SHA-256) whose
    review decisions do and ``tagged`` (item keys) whose tags do; a restore treats every book
    and picture with user data as changed."""
    from . import review  # noqa: PLC0415  (loads the stages)
    from . import tags as tagedit  # noqa: PLC0415  (tags imports this module)

    skipped = 0
    now = db.now()
    before = review.overridden_books(conn)
    # the pictures whose manual tags change go back to zero-shot tagging (it respects them)
    again = {int(r[0]) for r in conn.execute("SELECT DISTINCT item_id FROM item_tags WHERE origin = 'manual'")}
    tagedit.sync_single_facets(conn, in_transaction=True)  # the user's one-value facets hide the others
    conn.execute("DELETE FROM item_tags WHERE origin = 'manual'")
    # list ids stay what they were (an address /list/5, the last list used and the file all
    # name the same list) and are never given twice: a list made later gets a new one
    high = max(int(conn.execute("SELECT coalesce(max(id), 0) FROM collections").fetchone()[0]),
               _setting_int(conn, LAST_LIST_KEY))
    for t in ("notes", "favorites", "collection_items", "collections", "boards", "review_overrides"):
        conn.execute(f"DELETE FROM {t}")  # noqa: S608 (fixed names)
    for r in data.get("manual_tags", []):
        iid = ids.get(r["item"])
        if iid is None:
            skipped += 1
            continue
        conn.execute("INSERT OR REPLACE INTO item_tags (item_id, tag_id, origin, tombstone, created_at) "
                     "VALUES (?, ?, 'manual', ?, ?)",
                     (iid, _tag_id(conn, r["facet"], r["value"]), 1 if r.get("tombstone") else 0,
                      r.get("created_at") or now))
    tagedit.newest_single_values(conn)  # an older export may hold two values of a one-value facet
    for r in data.get("notes", []):
        iid = ids.get(r["item"])
        if iid is None:
            skipped += 1
            continue
        conn.execute("INSERT OR REPLACE INTO notes (item_id, text, updated_at) VALUES (?, ?, ?)",
                     (iid, r["text"], r.get("updated_at") or now))
    for r in data.get("favorites", []):
        iid = ids.get(r["item"])
        if iid is None:
            skipped += 1
            continue
        conn.execute("INSERT OR REPLACE INTO favorites (item_id, added_at) VALUES (?, ?)",
                     (iid, r.get("added_at") or now))
    # a version 1 file has no colours or order: the colours in turn, the order by name (as
    # the file lists them); a missing or unknown colour gets its turn's colour too
    palette = [f"c{i}" for i in range(1, 9)]
    wanted = [c.get("id") for c in data.get("collections", [])]
    taken = {w for w in wanted if isinstance(w, int) and wanted.count(w) == 1}
    high = max([high, *taken])
    for n, c in enumerate(data.get("collections", [])):
        key = db.fold(c["name"])
        color = c.get("color") if c.get("color") in palette else palette[n % len(palette)]
        place = float(c["position"]) if isinstance(c.get("position"), (int, float)) else float(n + 1)
        if c.get("id") in taken:
            new_id = int(c["id"])
        else:  # a version 1 file (or a repeated id): a new id, never one used before
            high += 1
            new_id = high
        cid = conn.execute("INSERT INTO collections (id, name, name_key, color, position, created_at, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (name_key) DO UPDATE SET "
                           "updated_at = excluded.updated_at RETURNING id",
                           (new_id, c["name"], key, color, place, c.get("created_at") or now,
                            c.get("updated_at") or now)).fetchone()[0]
        for m in c.get("items", []):
            iid = ids.get(m["item"])
            if iid is None:
                skipped += 1
                continue
            pos = m.get("position")
            conn.execute("INSERT OR REPLACE INTO collection_items (collection_id, item_id, position, added_at) "
                         "VALUES (?, ?, ?, ?)",
                         (cid, iid, float(pos) if isinstance(pos, (int, float)) else 0.0, m.get("added_at") or now))
    _set_setting(conn, LAST_LIST_KEY, high)
    # every Undo the app still holds for lists refers to the data before the restore
    _set_setting(conn, RESTORES_KEY, _setting_int(conn, RESTORES_KEY) + 1)
    for b in data.get("boards", []):
        conn.execute("INSERT INTO boards (name, scene_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                     (b["name"], b.get("scene_json") or "{}", b.get("created_at") or now, b.get("updated_at") or now))
    for o in data.get("review_overrides", []):
        conn.execute("INSERT OR REPLACE INTO review_overrides (scope, target, decision_json, updated_at) "
                     "VALUES (?, ?, ?, ?)", (o["scope"], o["target"], o["decision_json"], o.get("updated_at") or now))
    again |= {int(r[0]) for r in conn.execute("SELECT DISTINCT item_id FROM item_tags WHERE origin = 'manual'")}
    if tagged is not None:
        again = {ids[k] for k in tagged if k in ids}
    jobs.forget(conn, sorted(again), "autotag")
    # the books follow the restored review decisions, in the same transaction
    review.reapply(conn, before | review.overridden_books(conn) if books is None else books)
    report["skipped_records"] = skipped
