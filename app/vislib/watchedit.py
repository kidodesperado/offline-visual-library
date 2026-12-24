"""The watched folders, changed in the app (the screen is the Add panel).

* ``add`` and ``remove`` edit ``machine.toml`` as text: one ``[[watch]]`` table comes or goes,
  every other byte stays as the user left it. The new text is read before it is written; when it
  does not say exactly what was meant, nothing is changed. The version before the last change
  stays beside it as ``machine.toml.bak``.
* A folder added here is the user's own (``own = true``): its files are copied, never moved, and
  the Downloads clean-up never offers them.
* ``folder_view`` is one page of the app's own folder chooser: a browser never tells a page
  where a folder lies.
* ``Counter`` says how many files of a watched folder are new, without holding up a request.

Nothing here writes, moves or deletes anything in a watched folder.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import stat
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config, db, drives, importer, inbox, log, paths
from .importers import mixed, titles
from .importers.base import BOOK_EXT, IMAGE_EXT, JPEG_NAMES, PARTIAL_SUFFIXES, VIDEO_EXT

Entry = tuple[config.Watch, ...]  # one [[watch]] table; one watch of each kind for "auto", the last for its pictures

FILE = "machine.toml"
KINDS = {  # what a folder of this kind holds, as the app says it
    "books": "Books", "films": "Films and series", "games": "Games",
    "folders": "Pictures and videos", "auto": "Pictures, videos and books"}
PLACES = {"Desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
          "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "Pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB"}
PICTURE_EXT = (*IMAGE_EXT, *JPEG_NAMES)
MAX_FOLDERS = 500
COUNT_SECONDS = 1.0
HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
WINDOWS = "This folder belongs to Windows and its programs. Choose one of your own."
ODD = (f"The list of watched folders ({FILE}) is written in a way the app can't change safely, so nothing was changed. "
       "Change it in a text editor: docs\\troubleshooting.md tells how.")


class WatchError(RuntimeError):
    """A folder that cannot be watched or opened: a sentence for the user, and the HTTP status it is."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ folders and their names

def _home() -> Path:
    return config.expand_user_path("~")


def _library() -> Path:
    return paths.root()


def folder_id(p: Path) -> str:
    return hashlib.sha1(paths.nfc(os.path.normcase(os.path.normpath(str(p)))).encode("utf-8", "replace")).hexdigest()[:12]


def _top(p: Path) -> str:
    """The name of a drive or a shared network folder: "D:", "photos"."""
    return p.drive.rsplit("\\", 1)[-1]


def label(p: Path) -> str:
    """The last two folders of a path, as the app says it: "Downloads › Visual Library"."""
    home = _home()
    parts = p.parts[len(home.parts):] if paths.is_within(p, home) else (_top(p), *p.parts[1:])
    return " › ".join(parts[-2:]) or p.name


def _stored(p: Path) -> str:
    """How a path is written down: ``~/Pictures/Refs`` survives another user name."""
    home = _home()
    return "/".join(("~", *p.parts[len(home.parts):])) if paths.is_within(p, home) else p.as_posix()


def open_folder(raw: str, status: int = 400) -> Path:
    """The folder that a path from outside names, as Windows spells it. WatchError when it is
    none, or cannot be looked into."""
    s = paths.strip_long_prefix(raw.strip().strip('"').strip())
    p = config.expand_user_path(s + "\\" if re.fullmatch(r"[A-Za-z]:", s) else s)
    if not s or re.search(r"[\x00-\x1f]", s) or not p.is_absolute():
        raise WatchError(status, "Give the whole path of the folder, such as D:\\Refs.")
    try:
        with os.scandir(paths.long_path(p)):
            pass
    except NotADirectoryError as e:
        raise WatchError(status, "This is a file, not a folder.") from e
    except FileNotFoundError as e:
        raise WatchError(status, f"This folder is not there: {p}") from e
    except (OSError, ValueError) as e:
        raise WatchError(status, f"This folder can't be opened: {inbox.trouble(e)}.") from e
    real = paths.real(p)
    return Path(real) if os.path.normcase(real) == os.path.normcase(p) else p


def _system() -> list[str]:
    found = (os.environ.get(v) for v in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"))
    return [*(d for d in found if d), str(_home() / "AppData")]


def not_yours(p: Path) -> str | None:
    """Whether a folder belongs to Windows, or holds more than one thing of the user's, as a
    sentence (the copy to a drive asks this too)."""
    home = _home()
    if any(paths.is_within(p, d) for d in _system()) or any(part.casefold() in inbox.JUNK_DIRS for part in p.parts):
        return WINDOWS
    if paths.same_path(p, home):
        return "This is your whole user folder. Choose a folder in it."
    if paths.is_within(home, p):
        return "This folder holds the files of everyone who uses this PC. Choose one of your own."
    return None


def problem(p: Path, entries: list[Entry]) -> str | None:
    """Why the library cannot watch this folder, as a sentence (None: it can)."""
    lib, real = _library(), Path(paths.real(p))
    for x in dict.fromkeys((p, real)):  # as it is written, and where its links lead
        if x == x.parent and not x.drive.startswith("\\\\"):
            return "The library can't watch a whole drive. Choose a folder in it."
        said = not_yours(x)
        if said:
            return said
        if paths.is_within(x, lib):
            return "This folder is a part of the library itself."
        if paths.is_within(lib, x):
            return "The library itself is in this folder. Choose another one."
    if not paths.testing() and paths.overlaps_real(p, lib):  # under another name: a share, a subst drive
        return "The library itself is in this folder. Choose another one."
    return _watched(p, entries)


def _watched(p: Path, entries: list[Entry]) -> str | None:
    """Whether the library watches this folder already, or one in it or around it, as a sentence."""
    real = Path(paths.real(p))
    for w in (e[-1] for e in entries):
        theirs = Path(paths.real(w.path))
        if paths.same_path(p, w.path) or paths.same_path(real, theirs):
            return "The library watches this folder already."
        if paths.is_within(p, w.path) or paths.is_within(real, theirs):
            return f"This folder is in {label(w.path)}, which the library watches already."
        if paths.is_within(w.path, p) or paths.is_within(theirs, real):
            return f"{label(w.path)} is in this folder, and the library watches it already. Choose another folder."
    return None


# ------------------------------------------------------------------ what is in a folder

def _walk(top: Path, stop: Callable[[], bool]) -> Iterator[tuple[str, os.DirEntry[str]]]:
    """Every file below a folder with its path in it, until ``stop()``. Links are not followed;
    a folder that cannot be read is left out."""
    todo = [(paths.long_path(top, always=True), "")]
    while todo and not stop():
        at, rel = todo.pop()
        try:
            with os.scandir(at) as it:
                for e in it:
                    if stop():
                        return
                    if not paths.can_be_kept(e.name):
                        continue  # an import leaves it out too, and says so
                    if e.is_dir(follow_symlinks=False):
                        if not e.is_junction():
                            todo.append((e.path, f"{rel}{e.name}/"))
                    elif e.is_file(follow_symlinks=False) and not e.name.lower().endswith(PARTIAL_SUFFIXES):
                        yield rel + e.name, e
        except OSError:
            continue


def _inside(p: Path, seconds: float) -> tuple[dict[str, Any], dict[str, str] | None]:
    """What is in a folder and the folders in it, looked at for about ``seconds``: how many
    pictures, videos and books, and what kind of folder it looks like."""
    end = time.monotonic() + seconds
    late = False

    def stop() -> bool:
        nonlocal late
        late = time.monotonic() >= end
        return late
    n: dict[str, Any] = {"pictures": 0, "videos": 0, "books": 0}
    infos: list[str] = []  # the data files of titles (_info.json)
    folders: set[str] = set()  # with pictures or videos in them
    for rel, e in _walk(p, stop):
        ext = os.path.splitext(rel)[1].lower()
        if e.name.lower() == titles.INFO_FILE:
            infos.append(rel)
        elif ext in BOOK_EXT:
            n["books"] += 1
        elif ext in PICTURE_EXT or ext in VIDEO_EXT:
            n["pictures" if ext in PICTURE_EXT else "videos"] += 1
            folders.add(rel.rpartition("/")[0])
    n["at_least"] = late
    return n, _looks_like(p, n, infos, folders)


def _looks_like(p: Path, n: dict[str, Any], infos: list[str], folders: set[str]) -> dict[str, str] | None:
    """Films or games when every picture in it lies below the data file of one, as far as a look at a dozen
    of these tells; else "auto", which takes everything, each file by its own importer."""
    if infos and folders and not n["books"]:
        tops = {i.rpartition("/")[0] for i in infos}
        if all(any("/".join(f.split("/")[:k]) in tops for k in range(f.count("/") + 2)) for f in folders):
            kinds = {mixed.kind_of(p / i) for i in infos[::math.ceil(len(infos) / 12)]}
            kind = kinds.pop() if len(kinds) == 1 else None
            if kind:
                return {"kind": kind, "text": KINDS[kind]}
    have = [k for k in ("pictures", "videos", "books") if n[k]]
    if not have:
        return None
    return {"kind": "auto", "text": (", ".join(have[:-1]) + " and " + have[-1] if have[1:] else have[0]).capitalize()}


# ------------------------------------------------------------------ the folder chooser

def _known_folder(guid: str) -> str | None:
    """Where Windows keeps Desktop, Downloads ... of this user (they may lie in OneDrive, or on
    another drive)."""
    if os.name != "nt":
        return None
    import ctypes  # noqa: PLC0415

    out = ctypes.c_wchar_p()
    ok = ctypes.windll.shell32.SHGetKnownFolderPath(uuid.UUID(guid).bytes_le, 0, None, ctypes.byref(out)) == 0
    try:
        return out.value if ok else None
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def places() -> list[dict[str, str]]:
    """Where a search for a folder begins: the user's own folders, then the drives."""
    out = [(name, _known_folder(guid)) for name, guid in PLACES.items()]
    out.append((_home().name, str(_home())))
    out += [(f"{d.root[:2]} {d.label}".strip(), d.root) for d in drives.list_drives()
            if not d.problem or d.problem == drives.SILENT]
    return [{"name": name, "path": p} for name, p in out if p]


def _natural(name: str) -> list[Any]:
    """Names in Explorer's order: 2 before 10, upper and lower case alike."""
    return [int(x) if i % 2 else db.fold(x) for i, x in enumerate(re.split(r"(\d+)", name))]


def _subfolders(p: Path) -> list[str]:
    out = []
    with os.scandir(paths.long_path(p)) as it:
        for e in it:
            try:
                if e.is_dir() and paths.can_be_kept(e.name) \
                        and not getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & HIDDEN:
                    out.append(e.name)
            except OSError:
                continue
    return sorted(out, key=_natural)


def folder_view(raw: str, count: bool = True) -> dict[str, Any]:
    """One folder of this PC with the folders in it and the way to it (``/api/folders``);
    without a path only the places to begin at. ``count``: also look what is in it (about a second)."""
    out: dict[str, Any] = {"path": None, "crumbs": [], "parent": None, "places": places(), "folders": [], "more": 0,
                           "counts": None, "looks_like": None, "problem": None}
    if not raw.strip():
        return out
    p = open_folder(raw, 404)
    try:
        names = _subfolders(p)
    except OSError as e:
        raise WatchError(404, f"This folder can't be opened: {inbox.trouble(e)}.") from e
    try:
        entries = config.watch_entries()
    except config.ConfigError:
        entries = []  # the list of watched folders tells it
    out |= {"path": str(p), "crumbs": [{"name": x.name or _top(x), "path": str(x)} for x in (*reversed(p.parents), p)],
            "parent": None if p == p.parent else str(p.parent), "problem": problem(p, entries),
            "folders": [{"name": n, "path": str(p / n)} for n in names[:MAX_FOLDERS]], "more": max(0, len(names) - MAX_FOLDERS)}
    if count:
        out["counts"], out["looks_like"] = _inside(p, COUNT_SECONDS)
    return out


# ------------------------------------------------------------------ machine.toml as text

_TOKEN = re.compile(r'"""(?:[^\\]|\\.)*?"{3,5}' r"|'''.*?'{3,5}" r'|"(?:[^"\\\n]|\\.)*"' r"|'[^'\n]*'|#[^\n]*|[\[{\]}]|\n", re.S)
_NAME = r"""\s*(?:"watch"|'watch'|watch)\s*"""
_HEAD, _PART = re.compile(rf"\[\[{_NAME}\]\]"), re.compile(rf"\[\[?{_NAME}\.")
_EMPTY = r"[ \t]*\r?\n"  # an empty line
_NOTES = re.compile(rf"(?:[ \t]*#[^\n]*(?:\n|\Z))+(?={_EMPTY}|\Z)")  # comment lines with nothing right below them


def _statements(text: str) -> Iterator[tuple[int, int]]:
    """Where each statement of a TOML text begins and ends (whole lines; a value may take several)."""
    start = depth = 0
    for m in _TOKEN.finditer(text):
        t = m.group()
        if t in "[{":
            depth += 1
        elif t in "]}":
            depth -= 1
        elif t == "\n" and depth == 0:
            yield start, m.end()
            start = m.end()
    if start < len(text):
        yield start, len(text)


def _tables(text: str) -> list[tuple[int, int]]:
    """Where each ``[[watch]]`` table stands: from its head to its last value. A comment below it
    may belong to what comes next, so it is not part of the table."""
    out: list[tuple[int, int]] = []
    inside = False
    for a, b in _statements(text):
        s = text[a:b].strip()
        if not s or s.startswith("#"):
            continue
        if _HEAD.match(s):
            out.append((a, b))
            inside = True
        elif s.startswith("[") and not _PART.match(s):
            inside = False
        elif inside:
            out[-1] = (out[-1][0], b)
    return out


def _with(text: str, table: str) -> str:
    """The text with one more table: after the last ``[[watch]]``, or at its end."""
    nl = "\r\n" if "\r\n" in text else "\n"
    tables = _tables(text)
    at = tables[-1][1] if tables else len(text)
    notes = _NOTES.match(text, at)
    at = notes.end() if notes else at
    head = text[:at] + ("" if at == 0 or text[at - 1] == "\n" else nl)
    return head + (nl if head.strip() else "") + re.sub(r"\r?\n", lambda _: nl, table) + text[at:]


def _without(text: str, table: tuple[int, int]) -> str:
    """The text without this table, and without one of the empty lines around it."""
    head, rest = text[:table[0]], text[table[1]:]
    m = re.match(_EMPTY, rest)
    if m:
        return head + rest[m.end():]
    return re.sub(rf"(\A|\n){_EMPTY}\Z", r"\1", head) + rest


def _toml(values: dict[str, Any]) -> str:
    """A ``[[watch]]`` table. A JSON string is a TOML string, but for the one character JSON lets through."""
    lines = [f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in values.items()]
    return "[[watch]]\n" + "".join(lines).replace("\x7f", "\\u007f")


def _load() -> tuple[str | None, dict[str, Any], list[Entry]]:
    """machine.toml: its text (None: there is none yet), what it says, and its watched folders."""
    try:
        entries = config.watch_entries()  # also refuses the real library in a test
        text = (paths.root() / FILE).read_bytes().decode("utf-8")
        return text, tomllib.loads(text), entries
    except FileNotFoundError:
        return None, {}, []
    except config.TestingSafetyError:
        raise
    except config.ConfigError as e:
        raise WatchError(409, _unreadable(e)) from e
    except (OSError, ValueError) as e:
        raise WatchError(409, f"The list of watched folders ({FILE}) can't be read: {inbox.trouble(e)}.") from e


def _unreadable(e: config.ConfigError) -> str:
    return f"The list of watched folders can't be read. {str(e).rstrip('.')}."


def _store(old: str | None, new: str, meant: dict[str, Any]) -> None:
    """Write machine.toml, if the new text says exactly what is meant; else nothing happens."""
    try:
        if tomllib.loads(new) != meant:
            raise WatchError(409, ODD)
        config.watch_entries(meant)
    except config.TestingSafetyError:
        raise
    except tomllib.TOMLDecodeError as e:
        raise WatchError(409, ODD) from e
    except config.ConfigError as e:
        raise WatchError(409, f"This can't be saved, so nothing was changed. {str(e).rstrip('.')}.") from e
    f = paths.root() / FILE
    try:
        if old is not None:
            inbox.write_whole(f.with_name(f"{FILE}.bak"), old.encode("utf-8"))
        inbox.write_whole(f, new.encode("utf-8"))
    except OSError as e:
        raise WatchError(409, f"The list of watched folders ({FILE}) can't be written: {inbox.trouble(e)}.") from e


# ------------------------------------------------------------------ list, add, remove

@dataclass(frozen=True)
class _Gone:
    """A folder that was removed since the app started, for Undo."""

    before: str
    after: str
    table: str
    values: dict[str, Any]  # what the table said
    kind: str
    mode: str


_GONE: dict[str, _Gone] = {}
_LOCK = threading.Lock()


def _kind(e: Entry) -> str:
    return "auto" if len(e) > 1 else e[0].kind


def _mode(w: config.Watch, machine: dict[str, Any]) -> str:
    return config.effective_mode(w, machine)


def _public(e: Entry, machine: dict[str, Any], counter: Counter | None) -> dict[str, Any]:
    w, kind, there = e[-1], _kind(e), os.path.isdir(paths.long_path(e[-1].path))
    return {"id": folder_id(w.path), "kind": kind, "what": KINDS[kind], "label": label(w.path), "path": str(w.path),
            "folder": w.collection, "mode": _mode(w, machine), "own": w.own, "exists": there,
            "new_files": None if counter is None else counter.get(e) if there else 0}


def listing(counter: Counter | None = None) -> dict[str, Any]:
    """The watched folders, or why they cannot be read."""
    try:
        machine = config.load_machine()
        return {"folders": [_public(e, machine, counter) for e in config.watch_entries(machine)], "error": None}
    except config.TestingSafetyError:
        raise
    except config.ConfigError as e:
        return {"folders": [], "error": _unreadable(e)}


def _name_for(p: Path, folder: str | None, entries: list[Entry]) -> str:
    """The folder in the library that a watched folder fills: the name the user gave, or its own."""
    names = inbox.folder_names()
    taken = {paths.rel_key(e[-1].collection) for e in entries if e[-1].collection}
    if folder is not None and folder.strip():
        name = inbox.in_use(folder, names)
        why = config.collection_problem(name)
        if why is None and paths.rel_key(name) in taken:
            why = f"The pictures of another watched folder go to {name} already. Choose another name."
        if why:
            raise WatchError(400, why)
        return name
    own = inbox.clean_name(p.name or _top(p))[:90].rstrip(" .")
    own = inbox.DEFAULT_FOLDER if config.collection_problem(own) else inbox.in_use(own, names)
    return next(x for x in (own, *(f"{own} ({i})" for i in range(2, 10_000))) if paths.rel_key(x) not in taken)


def add(path: str, folder: str | None = None, kind: str | None = None, mode: str | None = None) -> dict[str, Any]:
    """Watch one more folder. ``folder``: its name in the library (pictures and videos); ``kind``:
    what it holds (None: look). The answer of ``remove`` puts a folder back exactly as it was;
    any other ``mode`` is ignored: a folder that is added here is copied."""
    with _LOCK:
        text, machine, entries = _load()
        p = config.expand_user_path(path.strip())
        gone = _GONE.get(folder_id(p))
        if gone is not None and (gone.kind, gone.mode) == (kind, mode):
            why = _watched(p, entries)
            if why:
                raise WatchError(400, why)
            back = text == gone.after
            meant = tomllib.loads(gone.before) if back else {**machine, "watch": [*machine.get("watch", []), gone.values]}
            _store(text, gone.before if back else _with(text or "", gone.table), meant)
            del _GONE[folder_id(p)]
        else:
            p = open_folder(path)
            why = problem(p, entries)
            if why:
                raise WatchError(400, why)
            if kind is not None and kind not in KINDS:
                raise WatchError(400, f"There is no kind of folder called {kind}.")
            kind = kind or (_inside(p, COUNT_SECONDS)[1] or {"kind": "auto"})["kind"]
            new: dict[str, Any] = {"kind": kind, "path": _stored(p)}
            if kind in ("auto", "folders"):
                new["collection"] = _name_for(p, folder, entries)
            new["own"] = True
            start = "# This computer only (not in git): the folders the library watches.\n" if text is None else text
            _store(text, _with(start, _toml(new)), {**machine, "watch": [*machine.get("watch", []), new]})
        machine = config.load_machine()
        return next(_public(e, machine, None) for e in config.watch_entries(machine) if folder_id(e[-1].path) == folder_id(p))


def remove(ref: str) -> dict[str, Any]:
    """Watch a folder no longer (``ref``: its id, or its path). Its files stay, there and in the
    library. The answer says how to undo it."""
    with _LOCK:
        text, machine, entries = _load()
        at = next((i for i, e in enumerate(entries) if ref in (folder_id(e[-1].path), str(e[-1].path))
                   or folder_id(config.expand_user_path(ref)) == folder_id(e[-1].path)), None)
        if at is None or text is None:
            raise WatchError(404, "The library does not watch this folder.")
        tables = _tables(text)
        if len(tables) != len(entries):
            raise WatchError(409, ODD)
        meant = copy.deepcopy(machine)
        values = meant["watch"].pop(at)
        if not meant["watch"]:
            del meant["watch"]
        new = _without(text, tables[at])
        _store(text, new, meant)
        w, kind = entries[at][-1], _kind(entries[at])
        mode = _mode(w, machine)
        _GONE[folder_id(w.path)] = _Gone(text, new, text[slice(*tables[at])], values, kind, mode)
        return {"ok": True, "undo": {"path": str(w.path), "folder": w.collection, "kind": kind, "mode": mode}}


# ------------------------------------------------------------------ new files

def count_new(e: Entry, stop: Callable[[], bool] = lambda: False) -> int:
    """How many pictures, videos and books of a watched folder are new: no import has seen them in
    this size and with this date, or their content is not in the library. What a finished Update
    has looked at and left where it is (a damaged copy, say) is not new any more, unless it is
    the content of an original that got lost."""
    kind = _kind(e)
    seen_as_picture = (*PICTURE_EXT, *VIDEO_EXT)
    ext = {"books": BOOK_EXT, "auto": (*seen_as_picture, *BOOK_EXT)}.get(kind, seen_as_picture)
    seen: dict[str, set[tuple[int, int]]] = {}
    try:
        conn = db.connect(readonly=True)
    except db.DatabaseError:
        conn = None  # nothing was ever imported
    if conn is not None:
        try:
            last = importer.last_update(conn)
            for w in e:
                for k, size, at in conn.execute(
                        "SELECT h.relpath_key, h.size, h.mtime_ns FROM hash_cache h WHERE h.watch_key = ? AND (EXISTS "
                        "(SELECT 1 FROM source_files s WHERE s.sha256 = h.sha256 AND s.status <> 'missing') OR (h.checked_at <= ? "
                        "AND NOT EXISTS (SELECT 1 FROM source_files s WHERE s.sha256 = h.sha256)) OR EXISTS "
                        "(SELECT 1 FROM removed_files r WHERE r.sha256 = h.sha256))", (w.key, last)):
                    seen.setdefault(k, set()).add((size, at))
        finally:
            conn.close()
    n = 0
    for rel, f in _walk(e[-1].path, stop):
        if not f.name.lower().endswith(ext):
            continue
        try:
            st, known = f.stat(follow_symlinks=False), seen.get(paths.rel_key(rel), ())
            if known and (st.st_size, st.st_mtime_ns) not in known:
                st = os.stat(f.path)  # a folder's own list can be behind for a file with two names
            n += st.st_size > 0 and (st.st_size, st.st_mtime_ns) not in known
        except OSError:
            continue
    return n


class Counter:
    """The number of new files per watched folder. A request gets the last one at once (None:
    not counted yet); when it is older than ``keep`` seconds a thread counts again."""

    def __init__(self, keep: float = 30.0) -> None:
        self.keep = keep
        self._lock = threading.Lock()
        self._known: dict[str, tuple[float, int]] = {}
        self._todo: dict[str, Entry] = {}
        self._thread: threading.Thread | None = None
        self._round = 0
        self._closed = False

    def get(self, e: Entry) -> int | None:
        k = f"{folder_id(e[-1].path)}:{_kind(e)}"
        with self._lock:
            at, n = self._known.get(k, (-math.inf, None))
            if time.monotonic() - at > self.keep and not self._closed:
                self._todo.setdefault(k, e)
                if self._thread is None:
                    self._thread = threading.Thread(target=self._run, daemon=True, name="vl-new-files")
                    self._thread.start()
            return n

    def forget(self) -> None:
        """An import has changed what is new."""
        with self._lock:
            self._known.clear()
            self._round += 1

    def close(self) -> None:
        self._closed = True

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._todo or self._closed:
                    self._thread = None
                    return
                k, e = next(iter(self._todo.items()))
                now = self._round
            try:
                n = count_new(e, lambda now=now: self._closed or self._round != now)  # type: ignore[misc]
            except Exception:  # noqa: BLE001 - only a number in a list
                log.get("vislib.watch").exception("could not count the new files of a watched folder")
                n = 0
            with self._lock:
                if self._round == now:  # else: counted while an import ended, so once more
                    self._todo.pop(k, None)
                    self._known[k] = (time.monotonic(), n)
