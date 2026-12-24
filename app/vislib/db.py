"""The library database: data/library.db, SQLite in WAL mode.

* Schema changes are numbered migrations (``migrations/NNNN_name.sql``). All pending
  migrations run in ONE transaction under the write lock, together with
  ``PRAGMA user_version``; the version is re-read under the lock, so two processes that
  start at the same time never apply a migration twice. A released migration file is
  never edited; a change is a new file.
* Migrations run with foreign keys OFF (so a table rebuild cannot cascade-delete user
  data) and must pass ``PRAGMA foreign_key_check`` before COMMIT.
* Before migrating an existing database the app copies it (SQLite backup API, under the
  same lock) to ``data/userdata/backups/db/library-<date>-v<N>.db``, checks the copy and
  keeps the newest ``KEEP_BACKUPS``. A failed migration rolls back: the database stays as
  it was.
* A database written by a newer app (user_version above the newest migration) is refused.
* Writes go through :func:`transaction` (BEGIN IMMEDIATE), short. Rows of ``items`` and
  ``texts`` are written with ``INSERT ... ON CONFLICT (...) DO UPDATE``, never
  ``INSERT OR REPLACE`` (REPLACE deletes the row: user data on it would cascade away).
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import unicodedata
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import drives, log, paths

DB_NAME = "library.db"
LIBRARY_ID = "library.id"  # settings_kv: which library this is; its copies on drives have the same id
KEEP_BACKUPS = 3
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_MIGRATION_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")
_BACKUP_RE = re.compile(r"^library-\d{4}-\d{2}-\d{2}-v\d+(-\d+)?\.db$")


class DatabaseError(RuntimeError):
    """A database problem with a message meant for the user."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


def now() -> str:
    """UTC timestamp as stored in the database."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


_FOLD_MAP = str.maketrans({"ı": "i", "ß": "ss", "æ": "ae", "ø": "o", "đ": "d", "ł": "l"})


def fold(text: str) -> str:
    """Search form of a text: case-folded, accents removed, letters like ø, ł and the dotless i
    replaced by the plain letter they look like.

    ``fold("Café CRÈME, Łódź") == "cafe creme, lodz"``. The app stores it in ``texts.search`` and
    folds every query the same way, so "creme" finds "Crème".
    """
    t = unicodedata.normalize("NFKD", text.casefold().translate(_FOLD_MAP))
    return unicodedata.normalize("NFC", "".join(c for c in t if not unicodedata.combining(c)))


def fts_query(user_text: str) -> str:
    """Turn free text into a safe FTS5 query: folded words, each quoted, all required; the
    last word also matches as a prefix (search-as-you-type)."""
    words = [w for w in re.split(r"[^\w]+", fold(user_text)) if w]
    if not words:
        return ""
    quoted = [f'"{w}"' for w in words]
    quoted[-1] += "*"
    return " ".join(quoted)


def db_path() -> Path:
    return paths.data_dir() / DB_NAME


def backups_dir() -> Path:
    return paths.data_dir() / "userdata" / "backups" / "db"


def _isfile(p: Path) -> bool:
    return os.path.isfile(paths.long_path(p))


def _makedirs(p: Path) -> None:
    os.makedirs(paths.long_path(p), exist_ok=True)


def load_migrations(folder: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Numbered migrations in order; the numbers must be 1, 2, 3, ... without gaps."""
    found: list[Migration] = []
    for f in sorted(folder.iterdir()):
        m = _MIGRATION_RE.match(f.name)
        if m:
            found.append(Migration(int(m.group(1)), m.group(2), f.read_text(encoding="utf-8")))
    for i, mig in enumerate(found, start=1):
        if mig.version != i:
            raise DatabaseError(f"migration numbers must run 1, 2, 3, ...: found {mig.version:04d} at position {i}")
    return found


def latest_version(migrations: list[Migration] | None = None) -> int:
    migs = load_migrations() if migrations is None else migrations
    return migs[-1].version if migs else 0


def _own_path() -> Path:
    """The library's database. DatabaseError when the library's folder is not there: its stick was
    pulled out, and another one may have the letter now (no empty library is made on that)."""
    try:
        if _isfile(paths.root() / "library.toml"):
            return db_path()
    except paths.PathError:  # the folder is looked for on every call
        pass
    raise DatabaseError("the library's folder is not there any more")


def connect(path: Path | None = None, readonly: bool = False, shared: bool = False) -> sqlite3.Connection:
    """Open the database with the library's pragmas (no migration; see :func:`open_db`).

    Autocommit mode (``isolation_level=None``): transactions are explicit, via
    :func:`transaction`. ``readonly`` never creates the file and refuses writes. ``shared``:
    usable from several threads (the caller serialises its use).
    """
    p = path or _own_path()
    if readonly:
        if not _isfile(p):
            raise DatabaseError(f"no database yet at {p}")
        lp = paths.long_path(p)
        if lp.startswith("\\\\?\\"):  # SQLite URIs cannot carry the long-path prefix
            conn = sqlite3.connect(lp, timeout=10, isolation_level=None, check_same_thread=not shared)
            conn.execute("PRAGMA query_only = ON")
        else:
            conn = sqlite3.connect(f"{Path(lp).as_uri()}?mode=ro", uri=True, timeout=10, isolation_level=None,
                                   check_same_thread=not shared)
    else:
        _makedirs(p.parent)
        conn = sqlite3.connect(paths.long_path(p), timeout=10, isolation_level=None, check_same_thread=not shared)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA recursive_triggers = ON")  # delete triggers also fire for rows REPLACE removes
    conn.execute("PRAGMA busy_timeout = 10000")
    if not readonly:
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            conn.close()
            raise DatabaseError(f"could not switch {p.name} to WAL mode (got {mode})")
        if drives.unpluggable(str(p.parent)):
            conn.execute("PRAGMA synchronous = FULL")  # nothing that was saved is lost when a stick is pulled out
            conn.execute("PRAGMA wal_autocheckpoint = 200")
        else:
            conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _rollback(conn: sqlite3.Connection) -> None:
    """ROLLBACK if a transaction is still open (SQLite may already have rolled back)."""
    if conn.in_transaction:
        conn.execute("ROLLBACK")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT; ROLLBACK on any exception, also when COMMIT fails."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        _rollback(conn)
        raise


def _has_tables(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' LIMIT 1").fetchone() is not None


def _db_size(p: Path) -> int:
    return sum(os.path.getsize(paths.long_path(p.with_name(p.name + s)))
               for s in ("", "-wal") if _isfile(p.with_name(p.name + s)))


def _file_of(conn: sqlite3.Connection) -> str:
    return str(conn.execute("PRAGMA database_list").fetchone()[2])


def backup(conn: sqlite3.Connection, version: int) -> Path:
    """Copy the database behind ``conn`` to the backups folder, check the copy, rotate.

    The copy is read through a separate connection: SQLite cannot back up from a
    connection that holds the write lock (migrate() holds it, so no one can write while
    the copy is taken). The copy is written under a temporary name and renamed only after
    its check, so a failed or partial copy can never push a good backup out of the rotation.
    """
    folder = backups_dir()
    _makedirs(folder)
    src_file = _file_of(conn)
    need = _db_size(Path(src_file)) if src_file and os.path.isfile(src_file) else 0
    if need and shutil.disk_usage(paths.long_path(folder)).free < need * 2 + 50 * 1024**2:
        raise DatabaseError("not enough free disk space for the database backup; migration not started")
    stamp = datetime.now().strftime("%Y-%m-%d")  # local date: what the user sees in Explorer
    target = folder / f"library-{stamp}-v{version}.db"
    n = 2
    while _isfile(target):
        target = folder / f"library-{stamp}-v{version}-{n}.db"
        n += 1
    part = target.with_name(target.name + ".part")
    try:
        src = sqlite3.connect(src_file, timeout=10, isolation_level=None)
        dst = sqlite3.connect(paths.long_path(part))
        try:
            src.execute("PRAGMA query_only = ON")
            src.backup(dst)
            ok = dst.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            dst.close()
            src.close()
        if ok != "ok":
            raise DatabaseError(f"the backup copy failed its check ({ok}); migration not started")
        os.replace(paths.long_path(part), paths.long_path(target))
    except sqlite3.Error as e:
        raise DatabaseError(f"could not back up the database ({e}); migration not started") from e
    finally:
        if _isfile(part):
            os.remove(paths.long_path(part))  # our own unfinished temp file
    _rotate(folder)
    log.get("vislib.db").info("backup %s (v%d)", target.name, version)
    return target


def _rotate(folder: Path) -> list[Path]:
    """Delete all but the newest KEEP_BACKUPS automatic backups (only names this module makes)."""
    files = sorted((f for f in folder.iterdir() if f.is_file() and _BACKUP_RE.match(f.name)),
                   key=lambda f: (f.stat().st_mtime_ns, f.name), reverse=True)
    removed = files[KEEP_BACKUPS:]
    for f in removed:
        f.unlink()
    return removed


def migrate(conn: sqlite3.Connection, migrations: list[Migration] | None = None, *,
            throw_away: bool = False) -> dict[str, object]:
    """Bring the database to the newest schema. Idempotent: nothing happens when current.
    ``throw_away``: a temporary copy that is only read and then deleted (no backup of it)."""
    migs = load_migrations() if migrations is None else migrations
    latest = latest_version(migs)
    result: dict[str, object] = {"from": None, "to": None, "applied": [], "backup": None}

    def check_version(v: int) -> None:
        if v > latest:
            raise DatabaseError(
                f"the database is schema v{v}, newer than this app (v{latest}); "
                "it was written by a newer version of the app: do not open it with this one")

    current = user_version(conn)  # cheap pre-check without the lock
    check_version(current)
    result["from"] = result["to"] = current
    if current == latest:
        return result

    conn.execute("PRAGMA foreign_keys = OFF")  # no effect inside a transaction: set it before BEGIN
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = user_version(conn)  # re-read under the write lock: another process may have migrated
            check_version(current)
            result["from"] = result["to"] = current
            pending = [m for m in migs if m.version > current]
            if pending and not throw_away and (current > 0 or _has_tables(conn)):
                result["backup"] = str(backup(conn, current))
            for m in pending:
                try:
                    for stmt in _statements(m.sql):
                        conn.execute(stmt)
                except sqlite3.Error as e:
                    raise DatabaseError(f"migration {m.version:04d}_{m.name} failed: {e}") from e
                result["applied"].append(f"{m.version:04d}_{m.name}")  # type: ignore[union-attr]
            if pending:
                bad = conn.execute("PRAGMA foreign_key_check").fetchall()
                if bad:
                    raise DatabaseError(f"migration left {len(bad)} broken reference(s), e.g. {tuple(bad[0])}; "
                                        "rolled back")
                conn.execute(f"PRAGMA user_version = {pending[-1].version:d}")
            conn.execute("COMMIT")
        except BaseException:
            _rollback(conn)
            raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    result["to"] = user_version(conn)
    if result["applied"]:
        log.get("vislib.db").info("migrated v%s -> v%s: %s", result["from"], result["to"], result["applied"])
    return result


def _statements(sql: str) -> list[str]:
    """Split a migration into complete statements: at every ';' that ends a complete
    statement (so triggers keep their inner ';', and two statements on one line split).
    A trailing remainder of only comments or blanks is dropped."""
    out: list[str] = []
    buf = ""
    for piece in re.split(r"(;)", sql):
        buf += piece
        if piece == ";" and sqlite3.complete_statement(buf):
            stmt = _strip_comments(buf).strip()
            if stmt and stmt != ";":
                out.append(stmt)
            buf = ""
    rest = _strip_comments(buf).strip()
    if rest:
        raise DatabaseError(f"incomplete SQL statement at the end of a migration: {rest[:80]}")
    return out


def _strip_comments(sql: str) -> str:
    """Remove leading comment lines, blank lines and leading /* */ blocks."""
    text = sql
    while True:
        s = text.lstrip()
        if s.startswith("--"):
            nl = s.find("\n")
            text = "" if nl < 0 else s[nl + 1:]
        elif s.startswith("/*") and "*/" in s:
            text = s[s.index("*/") + 2:]
        else:
            return s


def library_id(conn: sqlite3.Connection) -> str:
    """This library's id. A library that was made before there were ids has none stored yet: then it
    is worked out from its first import, the same every time."""
    r = conn.execute("SELECT value FROM settings_kv WHERE key = ?", (LIBRARY_ID,)).fetchone()
    if r is not None:
        return str(r[0])
    first = conn.execute("SELECT started_at, counts_json FROM import_runs ORDER BY id LIMIT 1").fetchone()
    return str(uuid.uuid5(uuid.NAMESPACE_OID, f"visual-library|{first[0]}|{first[1]}") if first else uuid.uuid4())


def open_db(path: Path | None = None) -> sqlite3.Connection:
    """Connect and migrate: the normal way the app opens its database."""
    conn = connect(path)
    try:
        migrate(conn)
        if conn.execute("SELECT 1 FROM settings_kv WHERE key = ?", (LIBRARY_ID,)).fetchone() is None:
            conn.execute("INSERT OR IGNORE INTO settings_kv (key, value) VALUES (?, ?)", (LIBRARY_ID, library_id(conn)))
    except BaseException:
        conn.close()
        raise
    return conn


def checkpoint(conn: sqlite3.Connection, mode: str = "TRUNCATE") -> dict[str, int]:
    """WAL checkpoint (before copying the folder). TRUNCATE also empties the -wal file."""
    if mode not in ("PASSIVE", "FULL", "RESTART", "TRUNCATE"):
        raise ValueError(mode)
    busy, log_frames, done = conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
    return {"busy": int(busy), "wal_frames": int(log_frames), "checkpointed": int(done)}


def quick_check(conn: sqlite3.Connection) -> str:
    rows = [r[0] for r in conn.execute("PRAGMA quick_check").fetchall()]
    return "ok" if rows == ["ok"] else "; ".join(rows[:5])


def info(conn: sqlite3.Connection) -> dict[str, object]:
    counts = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]  # noqa: S608 - fixed table names
              for t in ("source_files", "items", "works", "tags", "jobs")
              if conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (t,)).fetchone()}
    p = db_path()
    return {
        "path": "/".join(paths.to_rel(p)) if paths.is_within(p, paths.root()) else str(p),
        "version": user_version(conn),
        "latest": latest_version(),
        "size_mb": round(_db_size(p) / 1e6, 2) if _isfile(p) else 0,
        "counts": counts,
    }
