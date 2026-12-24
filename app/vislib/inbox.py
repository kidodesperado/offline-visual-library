"""Files added by hand: one "add" is a batch in ``data/inbox/<id>/``
from the moment the user chose its files until they are in the library.

* ``Inbox`` receives: ``create`` looks at the announced names and sizes and says what can be
  added, ``upload`` takes one file, ``start`` seals the batch, ``drop`` forgets it. The import
  (``vislib.importer``) then calls ``take`` (sorts the files into watch roots, which the
  ordinary importers read), ``finish`` (keeps the report) and ``clear`` (our copies go).
* Names come from outside. A file is staged under its number; its name is cleaned once, in
  ``create``, and only that clean path is ever used, below the batch's own folder.
* States in ``batch.json``: open, queued, importing, stopped (it could not go on: no room, an
  error), then processing and done, when only the report ``<id>.json`` is left. The app calls
  an open batch nobody sends to any more, and a stopped one, "interrupted".
* A crash at any moment is repaired by the next run: every step can be done twice.

The user's own files are never touched here: the browser (or ``fill``) only reads them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config, db, heic, jobs, log, paths, taxonomy
from .importers import titles
from .importers.base import is_partial, media_of, stored_name, walk_files
from .importers.folders import LIST_NAME
from .trouble import trouble

GB = 1024**3
BLOCK = 4 * 1024**2  # this much of a file is copied at a time
MAX_FILES = 20_000
MAX_SKIPPED, MAX_FAILED, MAX_NAMES = 200, 200, 50  # rows kept in a batch; the totals are always whole
MAX_TRIES = 3  # an import that broke off this often is not tried again by itself
MAX_DEPTH = 16  # folders of a path that are kept
MAX_NAME = 180  # UTF-16 units of one name: Windows allows 255, a temp name and " (2)" must fit
MAX_DATA = 8 * 1024**2  # a json or list larger than this is not one of ours
QUIET_SECONDS = 120.0  # an open batch nothing came in for this long is shown as interrupted
KEEP_REPORTS = 5
DEFAULT_FOLDER = "My pictures"
MEDIA = {"picture": "pictures", "video": "videos", "book": "books"}
TITLES = {"films": "Film and series pictures, sorted by title", "games": "Game pictures and videos, sorted by title"}
ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{4}")
GONE = "This add is not here any more."
STARTED = "This add has been started already: no more files can be sent to it."
BEGUN = "These files are being added right now."
CLOSING = "The library is closing."
BROKE_OFF = "Adding these files broke off. Try again."
GARBLED = "This file is damaged on the drive it comes from."
AWAY = "It could not be read any more: it was moved or changed, or the copying was cut off. Choose it again."


class AddError(RuntimeError):
    """Why something cannot be added: a sentence for the user, and the HTTP status it is."""

    def __init__(self, status: int, message: str, skipped: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.status, self.skipped = status, skipped or []
        self.limit: dict[str, int] | None = None  # the library's own limit is in the way: the next one (``disklimit``)


# ------------------------------------------------------------------ what can be added

def _not(exts: str, sentence: str) -> dict[str, str]:
    return {f".{e}": sentence for e in exts.split()}


_AS_PNG = "can't be shown. Save it as PNG or JPEG first."
# Files the library cannot show, with what to do about it. The one place that says so: when a
# decoder for one of them is added, its line goes here and its ending into importers/base.py.
REASONS: dict[str, str] = {
    **({} if heic.READY else _not("heic heif hif", "HEIC photos can't be read on this PC. Save it as JPEG first.")),
    **_not("psd psb", f"Photoshop files {_AS_PNG}"),
    **_not("clip lip", f"Clip Studio Paint files {_AS_PNG}"),
    **_not("kra krz", f"Krita files {_AS_PNG}"),
    **_not("procreate", f"Procreate files {_AS_PNG}"),
    **_not("sai sai2", f"PaintTool SAI files {_AS_PNG}"),
    **_not("af afphoto afdesign afpub", f"Affinity files {_AS_PNG}"),
    **_not("xcf", f"GIMP files {_AS_PNG}"),
    **_not("mdp", f"MediBang Paint files {_AS_PNG}"),
    **_not("ora pdn reb rebelle ase aseprite", f"Files of this painting program {_AS_PNG}"),
    **_not("tga", f"TGA pictures {_AS_PNG}"),
    **_not("exr hdr", f"EXR and HDR pictures {_AS_PNG}"),
    **_not("dds jxl jp2 j2k jpx ico icns pcx ppm pgm", f"Pictures of this type {_AS_PNG}"),
    **_not("cr2 cr3 nef arw dng orf rw2 raf pef srw raw", "Camera raw files can't be shown. Save it as JPEG first."),
    **_not("pur", "PureRef boards can't be shown. Save their pictures from PureRef first, then add those."),
    **_not("svg svgz ai eps cdr wmf emf fig sketch xd", "Vector files can't be shown. Save it as PNG first."),
    **_not("blend fbx obj stl glb gltf ztl zpr zbr ma mb max c4d spp 3ds usd usdz dae",
           "3D files can't be shown. Save a picture of it first."),
    **_not("zip rar 7z tar gz tgz bz2 xz cab iso", "Unzip it first, then add the folder."),
    **_not("mobi azw djvu djv fb2 lit cb7 cbt chm kfx", "This kind of book can't be read. Save it as PDF or EPUB first."),
    **_not("avi wmv flv mpg mpeg m2ts mts ts 3gp ogv vob", "This kind of video can't be played here. Save it as MP4 first."),
    **_not("doc docx odt rtf pages ppt pptx odp key xls xlsx ods csv numbers txt md html htm mht mhtml",
           "Text and office files can't be shown. Save it as PDF first."),
    **_not("mp3 wav flac ogg m4a aac wma opus", "This is a sound file. The library takes pictures, videos and books."),
    **_not("exe msi bat cmd com scr dll jar apk", "This is a program, not a picture."),
    **_not("lnk url webloc desktop website", "This is a shortcut, not the file itself."),
}
UNFINISHED = "This download is not finished yet."
EMPTY = "The file is empty."
OUTSIDE = "This name can't be used: it points outside of its folder."
NOTHING = "There is nothing in it that the library can show. It takes pictures, videos and books."

# what Windows and macOS leave in every folder: skipped without a word
JUNK = {"thumbs.db", "ehthumbs.db", "desktop.ini", ".ds_store"}
JUNK_DIRS = {"__macosx", "$recycle.bin", "system volume information"}


def look(parts: list[str], size: int) -> tuple[str | None, str | None]:
    """What a file is (picture, video, book or data), or why it cannot be added.
    (None, None): not worth a word, one of Windows' own files or a data file of no use."""
    name = parts[-1]
    low, ext = name.casefold(), os.path.splitext(name)[1].lower()
    if low in JUNK or low.startswith(("._", "~$")) or any(p.casefold() in JUNK_DIRS for p in parts[:-1]):
        return None, None
    if ext == ".json" or low == LIST_NAME:
        return ("data", None) if 0 < size <= MAX_DATA else (None, None)
    if is_partial(Path(name)):
        return None, UNFINISHED
    if ext in REASONS:
        return None, REASONS[ext]
    what = {"image": "picture", "video": "video", "book": "book"}.get(media_of(Path(name)))
    if what is None:
        return None, (f"The library can't show {ext} files." if 1 < len(ext) <= 12
                      else "The library can't tell what kind of file this is.")
    return (what, None) if size > 0 else (None, EMPTY)


# ------------------------------------------------------------------ names from outside

_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f\ud800-\udfff]')  # Windows' own list, control characters, half characters
_RESERVED = config.RESERVED_NAMES | {"conin$", "conout$", "com0", "lpt0"} | {f"{d}{n}" for d in ("com", "lpt") for n in "¹²³"}


def clean_name(name: str) -> str:
    """One file or folder name as Windows can have it, never empty, never "." or ".."."""
    name = _BAD.sub("_", paths.nfc(name)).strip().rstrip(" .")
    stem, ext = os.path.splitext(stored_name(name))
    if paths.units(stem + ext) > MAX_NAME:
        if paths.units(ext) > 20:
            stem, ext = stem + ext, ""
        stem = stem[:MAX_NAME]
        while paths.units(stem + ext) > MAX_NAME:
            stem = stem[:-1]
        stem = stem.rstrip(" .")
    head, dot, rest = (stem + ext).partition(".")
    if head.rstrip(" ").casefold() in _RESERVED:  # CON.jpg is the console to Windows, whatever the ending
        head = head.rstrip(" ") + "_"
    return head + dot + rest or "_"


def clean_path(raw: str) -> list[str]:
    """The folders and the name of a relative path from outside, each one clean. ValueError
    (a sentence) for a path that is absolute or climbs out of its folder."""
    if raw[:1] in ("/", "\\") or re.match(r"[A-Za-z]:", raw):
        raise ValueError(OUTSIDE)
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or ".." in (p.strip() for p in parts):
        raise ValueError(OUTSIDE)
    if len(parts) > MAX_DEPTH + 1:
        parts = parts[:MAX_DEPTH] + parts[-1:]
    return [clean_name(p) for p in parts]


def _shown(raw: str) -> str:
    """A name from outside as the report shows it (whatever it holds, it can be printed and stored)."""
    t = re.sub(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", "?", raw)
    return t if len(t) <= 300 else t[:299] + "…"


def _name_all(rows: list[dict[str, Any]]) -> None:
    """Give every row its own ``path``: Windows sees no difference between A and a, and a file
    cannot have the name of a folder beside it. The second of two equal names gets " (2)"."""
    folders: dict[str, str] = {"": ""}  # key -> the spelling that came first
    for r in rows:
        at = ""
        for p in r["parts"][:-1]:
            at = folders.setdefault(paths.rel_key(f"{at}/{p}".lstrip("/")), f"{at}/{p}".lstrip("/"))
        r["dir"] = at
    taken, following = set(folders), {}
    for r in rows:
        name = r.pop("parts")[-1]
        base = path = f"{r['dir']}/{name}".lstrip("/")
        n = following.get(paths.rel_key(base), 2)
        while paths.rel_key(path) in taken:
            stem, ext = os.path.splitext(base)
            path = f"{stem} ({n}){ext}"
            n += 1
        following[paths.rel_key(base)] = n
        taken.add(paths.rel_key(path))
        r["path"] = path


# ------------------------------------------------------------------ on disk

def inbox_dir() -> Path:
    return paths.data_dir() / "inbox"


def _checked(bid: str) -> str:
    """Every path of a batch is made from its id, so the id is looked at first."""
    if not ID.fullmatch(bid):
        raise AddError(404, GONE)
    return bid


def batch_dir(bid: str) -> Path:
    return inbox_dir() / _checked(bid)


def _report(bid: str) -> Path:
    return inbox_dir() / f"{_checked(bid)}.json"


def _retry(fn: Callable[[], Any]) -> Any:
    """Windows refuses to open or replace a file another program (the virus scanner, our own
    other process) has open for a moment: try again for about two seconds."""
    for i in range(40):
        try:
            return fn()
        except PermissionError:
            if i == 39:
                raise
            time.sleep(0.05)
    return None


def write_whole(p: Path, data: bytes) -> None:
    """A file, whole or not at all."""
    tmp = paths.long_path(p.with_name(f".{p.name}.{secrets.token_hex(4)}.tmp"))
    try:
        with open(tmp, "xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _retry(lambda: os.replace(tmp, paths.long_path(p)))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _write(p: Path, obj: Any) -> None:
    write_whole(p, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _read(p: Path) -> Any:
    def load() -> Any:
        with open(paths.long_path(p), encoding="utf-8") as fh:
            return json.load(fh)
    try:
        return _retry(load)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except ValueError:
        log.get("vislib.inbox").warning("%s cannot be read", p.name)
        return None


def read(bid: str) -> dict[str, Any] | None:
    """A batch as it is on disk: the report once it is through, else its folder's ``batch.json``."""
    return _read(_report(bid)) or _read(batch_dir(bid) / "batch.json")


def rows(bid: str) -> list[dict[str, Any]]:
    """The accepted files of a batch that is not finished: n (their number in the request), path
    (clean, in what was dropped), name (as it was given), what, size, mtime_ns; later got and to."""
    return _read(batch_dir(bid) / "files.json") or []


def _save(b: dict[str, Any]) -> None:
    if b["state"] == "done":  # the reports stand in the order in which the adds were finished, whatever the clock says
        others = [read(x) for x in ids() if x != b["id"]]
        b["made"] = max([time.time_ns(), *(1 + o["made"] for o in others if o and o["state"] == "done")])
    _write(_report(b["id"]) if b["state"] in ("processing", "done") else batch_dir(b["id"]) / "batch.json", b)


def ids() -> list[str]:
    try:
        with os.scandir(paths.long_path(inbox_dir())) as it:
            found = {e.name.removesuffix(".json") for e in it}
    except OSError:
        return []
    return sorted((x for x in found if ID.fullmatch(x)), reverse=True)


def sealed() -> list[str]:
    """Batches an import run should finish: started, and cut off or still waiting. Oldest first."""
    return [x for x in reversed(ids()) if (read(x) or {}).get("state") in ("queued", "importing")]


def provenance(bid: str) -> tuple[str, str]:
    """``imported_from`` of everything a batch brought in lies in [first, second)."""
    return f"add:{_checked(bid)}:", f"add:{_checked(bid)};"


def came_in(bid: str) -> dict[str, int]:
    """How many pictures, videos and books of a batch are in the library, also when it was cut off."""
    out = dict.fromkeys(MEDIA.values(), 0)
    try:
        conn = db.connect(readonly=True)
    except db.DatabaseError:
        return out
    try:
        for media, n in conn.execute("SELECT media, count(*) FROM source_files WHERE imported_from >= ? AND imported_from < ? "
                                     "AND media IN ('image', 'video', 'book') GROUP BY 1", provenance(bid)):
            out[MEDIA["picture" if media == "image" else media]] = n
    finally:
        conn.close()
    return out


def at_work() -> bool:
    """Does any program import at the moment? One that was ended has let go of the lock."""
    return jobs.lock_owner(paths.data_dir() / "import.lock") is not None


# ------------------------------------------------------------------ room

def size_text(n: float) -> str:
    """A size as Windows counts it: 820 KB, 3.4 MB, 1.4 GB."""
    if n < 1000 * 1024:
        return f"{max(1, round(n / 1024)) if n > 0 else 0} KB"
    v, unit = (n / 1024**2, "MB") if n < 1000 * 1024**2 else (n / GB, "GB")
    short = v < 10 or (unit == "GB" and v < 100)
    return f"{v:.1f} {unit}".replace(".0 ", " ") if short else f"{round(v):,} {unit}"


def free_bytes() -> int:
    return shutil.disk_usage(paths.long_path(paths.root())).free


def no_room(need: int, library: int | None = None, grow: int = 0) -> str | None:
    """Why ``need`` more bytes do not fit on this disk, or why the library may not grow by
    ``grow`` (``library``: its size now, None: not known here). None: there is room."""
    disk = config.settings().disk
    free, floor, budget = free_bytes(), disk.min_free_gb * GB, disk.budget_gb * GB
    if free - need < floor:
        have = f"these files need {size_text(need)}, {size_text(free)} is free" if need else f"{size_text(free)} is free"
        return (f"There is not enough room on this disk: {have}, and the library always leaves {size_text(floor)} "
                "free. Free some space, then try again.")
    if library is not None and grow and library + grow > budget:
        return (f"With these files the library would grow to {size_text(library + grow)}, over its limit of "
                f"{size_text(budget)}.")
    return None


def links_work() -> bool:
    """Can a file on this drive have two names (NTFS can, exFAT cannot)? Then a staged copy
    goes into the library without being written a second time."""
    a, b = (paths.long_path(inbox_dir() / f".link-{secrets.token_hex(4)}{x}") for x in ("", "-2"))
    os.makedirs(paths.long_path(inbox_dir()), exist_ok=True)
    try:
        if os.stat(paths.long_path(inbox_dir())).st_dev != os.stat(paths.long_path(paths.root())).st_dev:
            return False
        with open(a, "xb"):
            pass
        os.link(a, b)
        return True
    except OSError:
        return False
    finally:
        for p in (b, a):
            if os.path.exists(p):
                os.remove(p)


# ------------------------------------------------------------------ folders in the library

def folder_names() -> list[str]:
    """The folders of the library in use: the collections with pictures, and the ones the
    watched folders fill."""
    names: dict[str, str] = {}
    try:
        conn = db.connect(readonly=True)
    except db.DatabaseError:
        conn = None  # nothing was ever added
    if conn is not None:
        try:
            for (v,) in conn.execute("SELECT t.value FROM tags t WHERE t.facet = ? AND EXISTS (SELECT 1 FROM item_tags it "
                                     "WHERE it.tag_id = t.id) ORDER BY t.id", (taxonomy.source("folders")["collection_facet"],)):
                names.setdefault(paths.rel_key(v), v)
        finally:
            conn.close()
    try:
        for w in config.watch_folders():
            if w.collection:
                names.setdefault(paths.rel_key(w.collection), w.collection)
    except config.ConfigError:
        pass  # the panel shows it with the watched folders
    return sorted(names.values(), key=db.fold)


def title_names(kind: str) -> list[str]:
    """The films and series (``films``) or the games (``games``) of the library, by the names of their folders."""
    try:
        conn = db.connect(readonly=True)
    except db.DatabaseError:
        return []
    try:
        found = {str(r[0]).split("/")[1] for r in conn.execute(
            "SELECT DISTINCT substr(relpath, 1, length(kind) + 1 + instr(substr(relpath, length(kind) + 2), '/')) FROM source_files "
            "WHERE kind = ? AND root_key = 'sources' AND relpath LIKE kind || '/%/%'", (kind,))}
    finally:
        conn.close()
    return sorted((titles.as_title(x) for x in found), key=db.fold)


def in_use(name: str, names: Iterable[str]) -> str:
    """The spelling of a folder that is there already ("my pictures" joins "My pictures")."""
    name = paths.nfc(name).strip()
    return next((x for x in names if paths.rel_key(x) == paths.rel_key(name)), name)


def default_folder(names: Iterable[str]) -> str:
    """Where loose files go: the folder they went to last time."""
    last = _read(inbox_dir() / "last.json")
    name = last.get("folder") if isinstance(last, dict) else None
    return in_use(name if isinstance(name, str) and not config.collection_problem(name) else DEFAULT_FOLDER, names)


# ------------------------------------------------------------------ receiving

@dataclass
class _Live:
    """What this process knows about an open batch: the files tell the same after a restart."""

    rows: dict[int, dict[str, Any]]
    got: dict[int, int]  # number -> bytes of what has arrived
    seen: float | None = None  # time.monotonic() when a page last sent something
    shut: bool = False  # started or dropped: nothing more comes in
    lock: threading.Lock = field(default_factory=threading.Lock)


class Upload:
    """One file on its way into an open batch, written beside its place and put there when it is whole."""

    def __init__(self, box: Inbox, bid: str, n: int, live: _Live) -> None:
        self.box, self.live, self.n, self.row, self.size = box, live, n, live.rows[n], 0
        self.place = batch_dir(bid) / "files" / str(n)
        self.part = paths.long_path(self.place.with_name(f"{n}.{secrets.token_hex(4)}.part"))
        self.fh = open(self.part, "xb")  # noqa: SIM115 - closed by done() or abort()
        box.under_way.add(self)

    def _check(self) -> None:
        if self.box.closing:
            raise AddError(503, CLOSING)
        if self.live.shut:
            raise AddError(409, STARTED)

    def write(self, data: bytes) -> None:
        self._check()
        self.size += len(data)
        if self.size > self.row["size"]:
            raise AddError(409, "The file is not the size it was announced with. Choose it again.")
        self.live.seen = time.monotonic()
        jobs.put_off_sleep()
        try:
            self.fh.write(data)
        except OSError as e:
            raise AddError(507, no_room(self.row["size"]) or f"The file could not be saved: {trouble(e)}.") from e

    def done(self) -> int:
        """The file is whole: put it in its place. Returns how many files have arrived."""
        if self.size != self.row["size"]:
            raise AddError(409, "The file is not the size it was announced with. Choose it again.")
        try:
            self.fh.flush()
            os.fsync(self.fh.fileno())
            self.fh.close()
            if self.row["mtime_ns"]:
                try:
                    os.utime(self.part, ns=(self.row["mtime_ns"], self.row["mtime_ns"]))
                except (OSError, OverflowError, ValueError):
                    pass  # a date Windows cannot store: today's then
            with self.live.lock:
                self._check()
                _retry(lambda: os.replace(self.part, paths.long_path(self.place)))
                self.live.got[self.n] = self.size
                self.live.seen = time.monotonic()
                return len(self.live.got)
        except OSError as e:
            raise AddError(507, no_room(0) or f"The file could not be saved: {trouble(e)}.") from e

    def abort(self) -> None:
        """Always safe to call, also after ``done``."""
        self.box.under_way.discard(self)
        try:
            self.fh.close()
            if os.path.exists(self.part):
                _retry(lambda: os.remove(self.part))
        except OSError as e:  # it goes with the batch's folder
            log.get("vislib.inbox").warning("could not remove a half file: %s", e)


class Inbox:
    """The batches of this process: the app's server has one, a command makes one of its own."""

    def __init__(self) -> None:
        self.closing = False  # set when the app closes: uploads stop, what has arrived stays
        self.under_way: set[Upload] = set()  # files that are being received at this moment
        self._lock = threading.Lock()
        self._all: dict[str, _Live] = {}

    def _live(self, bid: str) -> _Live:
        with self._lock:
            if bid not in self._all:
                mine = {int(r["n"]): r for r in rows(bid)}
                got: dict[int, int] = {}
                try:
                    with os.scandir(paths.long_path(batch_dir(bid) / "files")) as it:
                        for e in it:
                            n = int(e.name) if e.name.isdecimal() else -1
                            if n in mine and e.stat().st_size == mine[n]["size"]:
                                got[n] = mine[n]["size"]
                except OSError:
                    pass
                self._all[bid] = _Live(mine, got, shut=(read(bid) or {}).get("state") != "open")
            return self._all[bid]

    # -------------------------------------------------------------- making a batch

    def create(self, files: list[dict[str, Any]], library: int | None = None, by: str = "app",
               label: str = "") -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Look at the announced files ({path, size, mtime in ms}): the new batch, and per file
        what it is or why it cannot be added. ``library``: the library's size in bytes when the
        caller knows it. ``by``: "app" shows in the app at once, a batch of a command ("vl add")
        or of the library itself ("library": its places are known) only once it is started."""
        if self.closing:
            raise AddError(503, CLOSING)
        if by == "app" and len(files) > MAX_FILES:  # what a page can send; a command reads the disk itself
            raise AddError(413, f"That is {len(files):,} files. Watch the folder instead: the library then reads it directly.")
        said: list[dict[str, Any]] = []
        good: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for n, f in enumerate(files):
            size, why = int(f.get("size") or 0), None
            try:
                parts = clean_path(str(f["path"]))
                what, why = look(parts, size)
            except ValueError as e:
                parts, what, why = [], None, str(e)
            if what:
                said.append({"n": n, "ok": True, "what": what})
                good.append({"n": n, "parts": parts, "name": _shown(str(f["path"])), "what": what, "size": size,
                             "mtime_ns": _mtime(f)})
            else:
                said.append({"n": n, "ok": False, "reason": why})
                if why:
                    skipped.append({"name": _shown(str(f["path"])), "reason": why})
        if not any(r["what"] in MEDIA for r in good):
            reasons = {s["reason"] for s in skipped}
            raise AddError(400, reasons.pop() if len(reasons) == 1 else NOTHING, skipped)
        _name_all(good)
        total = sum(r["size"] for r in good)
        why = no_room(total + (0 if links_work() else max(r["size"] for r in good)), library, total)
        if why:
            from . import disklimit  # noqa: PLC0415  (it edits machine.toml through watchedit, which needs this module)

            full = AddError(507, why)
            full.limit = disklimit.refusal(library, total).get("limit") if library is not None else None
            raise full
        counts, groups = _groups(good, folder_names(), placed=by == "library")
        while True:
            bid = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"  # local time: what the user's clock said
            try:
                os.makedirs(paths.long_path(batch_dir(bid) / "files"))
                break
            except FileExistsError:
                continue
        b: dict[str, Any] = {
            "id": bid, "state": "open", "created_at": db.now(), "finished_at": None, "by": by, "label": label or None,
            "files": len(good), "bytes": total, "received": 0, "received_bytes": 0, "counts": counts, "groups": groups,
            "known": [], "skipped": skipped[:MAX_SKIPPED], "skipped_total": len(skipped), "result": None,
            "library_bytes": library, "tries": 0, "roots": [], "sorted": False, "made": time.time_ns()}
        _write(batch_dir(bid) / "files.json", good)
        _save(b)
        with self._lock:
            self._all[bid] = _Live({r["n"]: r for r in good}, {}, seen=time.monotonic())
        return self.public(b), said

    def upload(self, bid: str, n: int) -> Upload:
        """Begin to receive file ``n`` of an open batch (again: the new copy replaces the old one)."""
        if self.closing:
            raise AddError(503, CLOSING)
        if read(bid) is None:
            raise AddError(404, GONE)
        live = self._live(bid)
        if live.shut:
            raise AddError(409, STARTED)
        if n not in live.rows:
            raise AddError(404, "This file is not part of the add.")
        why = no_room(live.rows[n]["size"])
        if why:
            raise AddError(507, why)
        live.seen = time.monotonic()
        try:
            return Upload(self, bid, n, live)
        except FileNotFoundError:
            raise AddError(404, GONE) from None  # dropped at this very moment

    def fill(self, bid: str, files: dict[int, Path], stop: Callable[[], bool] | None = None,
             known: dict[int, str] | None = None) -> None:
        """Copy files of this PC into an open batch (number -> file). They are only read; one
        that cannot be read (any more) counts as not arrived. ``stop`` is asked at every block:
        AddError(503) when it says so. ``known``: the SHA-256 a file must have; one with other
        bytes stays out, and the report says why."""
        for n, src in files.items():
            up, digest = self.upload(bid, n), hashlib.sha256()
            try:
                with open(paths.long_path(src), "rb") as fh:
                    while chunk := fh.read(BLOCK):
                        if stop is not None and stop():
                            raise AddError(503, CLOSING)
                        digest.update(chunk)
                        up.write(chunk)
                if known and n in known and digest.hexdigest() != known[n].lower():
                    up.row["why"] = GARBLED
                    log.get("vislib.inbox").warning("%s is not what it was recorded as: left out", src.name)
                    continue
                up.done()
            except OSError as e:
                log.get("vislib.inbox").warning("could not read %s: %s", src.name, e)
            except AddError as e:
                if e.status != 409:
                    raise
            finally:
                up.abort()

    # -------------------------------------------------------------- starting and dropping

    def start(self, bid: str, folders: dict[str, str] | None = None, kinds: dict[str, str] | None = None) -> dict[str, Any]:
        """Nothing more comes: add what has arrived. ``folders``: group -> folder in the library, or the
        name of the one title in it; ``kinds``: group -> what its pictures are, ``films`` or ``games`` for
        pictures with a title each (one folder per title), else ``folders``."""
        b = read(bid)
        if b is None:
            raise AddError(404, GONE)
        if b["state"] in ("queued", "processing") or (b["state"] == "importing" and at_work()):
            return self.public(b)  # pressed twice
        if b["state"] == "done":
            raise AddError(409, "This add is finished.")
        names = folder_names()
        wanted, what = ({paths.rel_key(clean_name(k)) if k else "": v for k, v in (x or {}).items()} for x in (folders, kinds))
        for g in b["groups"]:
            key = paths.rel_key(g["name"])
            if not (g["pictures"] or g["videos"]):
                continue  # only books: they have their own place
            g["kind"] = what.get(key, g["kind"])
            if g["kind"] not in ("folders", *TITLES):
                raise AddError(400, f"There is no kind of pictures called {g['kind']}.")
            title = g["kind"] in TITLES
            if title and g["titles"] != 1:
                continue  # each of its folders is a title, with the name it has
            name = titles.as_folder(wanted.get(key, g["title"])) if title else wanted.get(key, g["folder"])
            why = config.collection_problem(name)
            if why:
                whose = f'"{g["name"]}"' if g["name"] else "the loose files"
                raise AddError(400, f'"{name.strip()}" can\'t be used. {why}' if name.strip()
                               else f"Give {whose} a title, such as Harbour Lights (2019)." if title
                               else f"Give the folder for {whose} a name.")
            g["folder"] = in_use(name, map(titles.as_folder, title_names(g["kind"])) if title else names)
        live = self._live(bid)
        with live.lock:
            if b["state"] == "open":
                files = [live.rows[n] for n in sorted(live.rows)]
                if not any((r["n"] in live.got and r["what"] in MEDIA) or r.get("why") for r in files):
                    raise AddError(400, "None of the files has arrived. Choose them again.")
                live.shut = True
                for r in files:
                    r["got"] = r["n"] in live.got
                _write(batch_dir(bid) / "files.json", files)
                b["received"], b["received_bytes"] = len(live.got), sum(live.got.values())
            b.update(state="queued", tries=0, result=None)
            _save(b)
        with self._lock:
            self._all[bid] = _Live({}, {}, shut=True)  # its list is not needed any more
        loose = next((g["folder"] for g in b["groups"] if not g["name"] and (g["pictures"] or g["videos"]) and g["kind"] == "folders"), None)
        if loose and b["by"] != "library":
            _write(inbox_dir() / "last.json", {"folder": loose})
        return self.public(b)

    def drop(self, bid: str) -> None:
        """Forget a batch: its staged copies, or the report of a finished one."""
        b = read(bid)
        if b is None:
            raise AddError(404, GONE)
        if b["state"] == "processing" or (b["state"] == "importing" and at_work()):
            raise AddError(409, BEGUN)
        if b["state"] == "done":
            _retry(lambda: os.remove(paths.long_path(_report(bid))))
        else:
            live = self._live(bid)
            with live.lock:
                was, live.shut = live.shut, True  # what is still being sent stops at its next bytes
            gone = inbox_dir() / f".gone-{bid}"
            try:  # in one step: an import that comes to it now finds nothing
                _retry(lambda: os.rename(paths.long_path(batch_dir(bid)), paths.long_path(gone)))
            except PermissionError as e:
                live.shut = was
                raise AddError(409, "Some of the files are still being copied. Try again in a moment.") from e
            if (_read(gone / "batch.json") or {}).get("state") == "importing" and at_work():  # it began at this very moment
                _retry(lambda: os.rename(paths.long_path(gone), paths.long_path(batch_dir(bid))))
                raise AddError(409, BEGUN)
            try:
                _remove(gone)
            except OSError as e:  # sweep() gets the rest
                log.get("vislib.inbox").warning("could not remove %s: %s", gone.name, e)
        with self._lock:
            self._all.pop(bid, None)

    # -------------------------------------------------------------- what the app shows

    def public(self, b: dict[str, Any], busy: str | None = None) -> dict[str, Any]:
        """A batch as the app gets it (scratch fields left out, interrupted worked out). ``busy``:
        the add this server is on; its program may not have begun yet."""
        out = {k: b[k] for k in ("id", "state", "created_at", "finished_at", "label", "files", "bytes", "received",
                                 "received_bytes", "counts", "groups", "known", "skipped", "skipped_total", "result")}
        if b["state"] == "open":
            live = self._live(b["id"])
            out["received"], out["received_bytes"] = len(live.got), sum(live.got.values())
            if live.seen is None or time.monotonic() - live.seen > QUIET_SECONDS:
                out["state"] = "interrupted"
        elif b["state"] == "stopped":
            out["state"] = "interrupted"
        elif b["state"] == "importing" and b["id"] != busy and not at_work():  # the program that did it was ended
            out["state"], out["result"] = "interrupted", {**no_result(), "added": came_in(b["id"]), "error": BROKE_OFF}
        return out

    def listing(self, busy: str | None = None) -> list[dict[str, Any]]:
        """Every batch that still needs something, newest first, then the reports of the last ones."""
        found = [b for b in (read(x) for x in ids()) if b and not (b["state"] == "open" and b["by"] != "app")]
        found.sort(key=lambda b: b["made"], reverse=True)
        live = [b for b in found if b["state"] != "done"]
        return [self.public(b, busy) for b in live + [b for b in found if b["state"] == "done"][:KEEP_REPORTS]]


def _mtime(f: dict[str, Any]) -> int:
    """The file's own date in ns; 0 when it has none or none Windows could store."""
    ns = int(f.get("mtime_ns") or int(f.get("mtime") or 0) * 1_000_000)
    return ns if 0 < ns < 7_000_000_000 * 10**9 else 0  # up to the year 2191


def _groups(files: list[dict[str, Any]], names: list[str], placed: bool) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """Count the files, in all and per dropped folder, and propose each folder's place. ``titles``: how
    many films or games a folder would be if the user said that its pictures are of some; ``title``:
    the name of the only one."""
    counts = dict.fromkeys(MEDIA.values(), 0)
    groups: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    for r in files:
        parts = r["path"].split("/")
        name = parts[0] if len(parts) > 1 else ""
        if placed:  # "folders/Refs/x.jpg": the place is known, the folder is Refs
            name = parts[1] if name == "folders" else name
        key = paths.rel_key(name)
        if key not in index:
            index[key] = len(groups)
            folder = in_use(name[:100].rstrip(" ."), names) if name else default_folder(names)
            groups.append({"name": name, **dict.fromkeys(MEDIA.values(), 0), "folder": folder, "kind": "folders"})
        r["g"] = index[key]
        if r["what"] in MEDIA:
            counts[MEDIA[r["what"]]] += 1
            groups[r["g"]][MEDIA[r["what"]]] += 1
    first = _first(files)
    own: list[dict[str, str]] = [{} for _ in groups]
    for r in files:
        if r["what"] in ("picture", "video"):
            at = _title_folder(r, first)
            own[r["g"]].setdefault(paths.rel_key(at), at.rpartition("/")[2])
    for g, x in zip(groups, own):
        g["titles"], g["title"] = len(x), titles.as_title(next(iter(x.values()))) if len(x) == 1 else ""
    return counts, groups


def _first(files: list[dict[str, Any]]) -> dict[int, int]:
    """Per group, where the folders of its titles lie when their names do not say it: 1, the dropped
    folder is the folder of one title (pictures lie right in it), or 2, the folders in it are."""
    out: dict[int, int] = {}
    for r in files:
        if r["what"] in ("picture", "video"):
            out[r["g"]] = min(out.get(r["g"], 2), max(1, r["path"].count("/")))
    return out


def _title_folder(r: dict[str, Any], first: dict[int, int]) -> str:
    """The folder of the title that a picture belongs to, in what was dropped ("": a loose file)."""
    dirs = r["path"].split("/")[:-1]
    return "/".join(dirs[:titles.home_of(dirs, {}, first=first[r["g"]]) or 0])


def gather(given: Iterable[Path]) -> tuple[list[dict[str, Any]], list[Path]]:
    """Files and folders of this PC as ``create`` wants them, a folder with its own name in
    front, and beside each the file itself (for ``fill``). Only looks at them."""
    files: list[dict[str, Any]] = []
    src: list[Path] = []
    for top in given:
        if paths.is_within(top, paths.root()) or paths.is_within(paths.root(), top):
            raise AddError(400, "The library can't be added to itself.")
        try:
            folder = stat.S_ISDIR(os.stat(paths.long_path(top)).st_mode)
            found = list(walk_files(top, every_name=True)) if folder else [top]  # ``create`` cleans the names
        except OSError as e:
            raise AddError(400, f"{top} can't be added: {trouble(e)}.") from e
        for p in found:
            try:
                st = os.stat(paths.long_path(p))
            except OSError:
                continue  # gone meanwhile
            name = f"{top.name or top.drive[:1]}/{p.relative_to(top).as_posix()}" if folder else p.name
            files.append({"path": name, "size": st.st_size, "mtime_ns": st.st_mtime_ns})
            src.append(p)
    return files, src


def from_files(files: Iterable[tuple[Path, str] | tuple[Path, str, str | None]], label: str = "",
               stop: Callable[[], bool] | None = None) -> str:
    """A started batch of files whose place in the library is known: (the file, its path below
    ``sources/``, and the SHA-256 it should have if that is known), a picture's data file as an
    entry of its own. For bringing files back from a copy of the library: they are
    only read, and nothing is sorted by its folder. ``stop``: see ``fill``; nothing is left then.
    Returns the id for ``importer.import_all(batches=[id])``."""
    listed, src, known = [], {}, {}
    for p, place, *sha in files:
        try:
            parts = clean_path(place)
        except ValueError:
            parts = [""]
        if parts[0] not in config.SOURCE_KINDS or len(parts) < (3 if parts[0] == "folders" else 2):
            raise AddError(400, f"{_shown(place)} is not a place in the library.")
        try:
            st = os.stat(paths.long_path(p))
        except OSError:
            continue  # gone meanwhile
        src[len(listed)] = p
        if sha and sha[0]:
            known[len(listed)] = sha[0]
        listed.append({"path": "/".join(parts), "size": st.st_size, "mtime_ns": st.st_mtime_ns})
    box = Inbox()
    b, said = box.create(listed, by="library", label=label)
    try:
        box.fill(b["id"], {v["n"]: src[v["n"]] for v in said if v["ok"]}, stop, known)
        box.start(b["id"])
    except BaseException:
        box.drop(b["id"])
        raise
    return str(b["id"])


# ------------------------------------------------------------------ sorting (the import's side)

_INFO = re.compile(r"_info(?: \(\d+\))?\.json", re.I)  # with a number: the second one of loose files


def _sort_plan(b: dict[str, Any], files: list[dict[str, Any]]) -> None:
    """Decide where every file goes (``to``: "<watch root>/<path in it>") and which roots there
    are. What lies in a folder with the ``_info.json`` of a title, or in a folder below it, goes to
    the films or the games, and so does every picture and video of a group that the user said is of
    films or of games: into the folder of its title, with the data file beside it. Books go to the
    books with their folders, all other pictures and videos to the group's folder in the library.
    Data that belongs to nothing gets no place. Only reads."""
    here = batch_dir(b["id"]) / "files"
    came = [r for r in files if r.get("got")]
    roots: dict[str, dict[str, Any]] = {}
    known: dict[str, dict[str, int]] = {}
    taken: set[tuple[str, str]] = set()

    def put(r: dict[str, Any], kind: str, layer: int, rel: str, group: int = 0) -> None:
        root = f"{kind}-{layer}"
        roots.setdefault(root, {"dir": root, "kind": kind, "group": group})
        taken.add((root, paths.rel_key(rel)))
        r["to"] = f"{root}/{rel}"
        if kind in TITLES and r["what"] in MEDIA:
            known.setdefault(kind, {"pictures": 0, "videos": 0})[MEDIA[r["what"]]] += 1

    def free_layer(kind: str, rels: list[str]) -> int:  # the same name twice: a second root, so nothing is renamed
        layer = 0
        while any((f"{kind}-{layer}", paths.rel_key(x)) in taken for x in rels):
            layer += 1
        return layer

    used = [paths.rel_key(x) for x in (*folder_names(), *(g["folder"] for g in b["groups"]))]

    def below(r: dict[str, Any]) -> str:
        """The path in the group's folder in the library. The dropped folder's own name is part of
        it when that is a folder with other things in it: its name says what these pictures are."""
        g = b["groups"][r["g"]]
        joins = paths.rel_key(g["folder"]) != paths.rel_key(g["name"]) and used.count(paths.rel_key(g["folder"])) > 1
        return r["path"] if joins or not g["name"] else r["path"].partition("/")[2]

    by_path = {paths.rel_key(r["path"]): r for r in came}
    infos: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}  # a folder -> its _info.json, and what that says
    for r in came:
        if r["path"].rpartition("/")[2].lower() == titles.INFO_FILE:
            info = titles.info_of(here / str(r["n"]))
            if info and (r["dir"] or titles.folder_name(info)):
                infos[paths.rel_key(r["dir"])] = (r, info)
    if sum(not r["dir"] and bool(_INFO.fullmatch(r["path"])) for r in came) > 1:
        infos.pop("", None)  # loose data files of several titles: nothing says which picture is of which

    def told(at: str) -> str | None:
        """The nearest folder with the data file of a title, this one or one around it ("": it was
        dropped as a loose file, with what lay beside it in its folder)."""
        while paths.rel_key(at) not in infos:
            if not at:
                return None
            at = at.rpartition("/")[0]
        return at

    first = _first(files)
    homes: dict[tuple[str, str], tuple[str, str, list[dict[str, Any]]]] = {}  # a title: its name here, its folder there, its files
    for r in came:
        if r["what"] not in ("picture", "video"):
            continue
        g, at = b["groups"][r["g"]], told(r["dir"])
        if at is not None:  # called what the data file says: two titles never end up in one folder
            info = infos[paths.rel_key(at)][1]
            kind, name = titles.source_of(info), titles.folder_name(info) or at.rpartition("/")[2]
        elif g["kind"] in TITLES:
            kind, at = g["kind"], _title_folder(r, first)
            name = g["folder"] if g["titles"] == 1 else at.rpartition("/")[2]
        else:
            continue
        homes.setdefault((kind, paths.rel_key(at)), (clean_name(name), at, []))[2].append(r)
    for (kind, key), (name, at, mine) in homes.items():
        with_data = {r["n"]: r for r in mine}
        for r in mine:
            side = by_path.get(paths.rel_key(os.path.splitext(r["path"])[0] + ".json"))
            if side is not None and not _INFO.fullmatch(side["path"].rpartition("/")[2]):
                with_data.setdefault(side["n"], side)
        if key in infos:
            with_data[infos[key][0]["n"]] = infos[key][0]
        rels = [f"{name}/{r['path'][len(at) + 1 if at else 0:]}" for r in with_data.values()]
        layer = free_layer(kind, rels)
        for r, rel in zip(with_data.values(), rels):
            put(r, kind, layer, rel)
    for r in came:
        if r["what"] == "book":
            put(r, "books", 0, r["path"])
        elif r["what"] in MEDIA and "to" not in r:
            put(r, "folders", r["g"], below(r), r["g"])
    for r in came:  # the list of addresses stays beside the pictures it is about
        if r["path"].rsplit("/", 1)[-1].lower() == LIST_NAME and f"folders-{r['g']}" in roots:
            put(r, "folders", r["g"], below(r), r["g"])
    b["roots"] = sorted(roots.values(), key=lambda x: x["kind"] == "folders")  # a title's picture comes before a plain copy of it
    b["known"] = [{"kind": k, **known[k], "text": text} for k, text in TITLES.items() if k in known]


def _place_plan(b: dict[str, Any], files: list[dict[str, Any]]) -> None:
    """The same for ``from_files``: the first part of the path is the kind, for ``folders`` the
    second one the folder in the library."""
    roots: dict[str, dict[str, Any]] = {}
    for r in files:
        if r.get("got"):
            kind, _, rel = r["path"].partition("/")
            layer = r["g"] if kind == "folders" else 0
            roots.setdefault(f"{kind}-{layer}", {"dir": f"{kind}-{layer}", "kind": kind, "group": r["g"]})
            r["to"] = f"{kind}-{layer}/{rel.partition('/')[2] if kind == 'folders' else rel}"
    b["roots"] = list(roots.values())


def take(bid: str) -> dict[str, Any] | None:
    """Claim a started batch for this import run (the caller holds the import lock) and sort its
    files. None: it is through already. Every step may have been done before: a run that was cut
    off is continued."""
    try:
        return _take(bid)
    except FileNotFoundError:
        if os.path.isdir(paths.long_path(batch_dir(bid))):
            raise
        raise AddError(404, GONE) from None  # dropped at this very moment


def _take(bid: str) -> dict[str, Any] | None:
    b = read(bid)
    if b is None:
        raise AddError(404, GONE)
    if b["state"] in ("processing", "done"):
        return None
    if b["state"] not in ("queued", "importing"):
        raise AddError(409, "This add has not been started.")
    if b["tries"] >= MAX_TRIES:
        why = "Adding these files broke off several times. Try it once more, or drop them."
        stop(b, why)
        raise AddError(409, why)
    b["tries"] += 1
    b["state"] = "importing"
    _save(b)
    if not b["sorted"]:
        files = rows(bid)
        if not b["roots"]:
            for r in files:
                r.pop("to", None)  # from a run that was cut off before it kept its plan
            (_place_plan if b["by"] == "library" else _sort_plan)(b, files)
            _write(batch_dir(bid) / "files.json", files)
            _save(b)
        base, made = batch_dir(bid), set()
        for r in sorted(files, key=lambda r: "~" not in r.get("to", "")):  # else Windows gives such a name (ANATOM~1.JPG) to another one
            if r.get("to"):
                src, dst = base / "files" / str(r["n"]), base / "sorted" / r["to"]
                if not paths.is_within(dst, base / "sorted" / r["to"].partition("/")[0]):
                    raise AddError(400, OUTSIDE)  # cannot happen: the names were cleaned
                if dst.parent not in made:
                    os.makedirs(paths.long_path(dst.parent), exist_ok=True)
                    made.add(dst.parent)
                if os.path.exists(paths.long_path(src)):  # else moved by the run that was cut off
                    _retry(lambda s=src, d=dst: os.rename(paths.long_path(s), paths.long_path(d)))
        b["sorted"] = True
        _save(b)
    return b


def watches(b: dict[str, Any]) -> list[config.Watch]:
    """The sorted files as watch folders for the importers. They are moved: the copies are ours."""
    came: dict[str, dict[str, str]] = {}
    for r in rows(b["id"]):
        if r.get("to"):
            root, _, rel = r["to"].partition("/")
            came.setdefault(root, {})[paths.rel_key(rel)] = r["path"]
    return [config.Watch(kind=x["kind"], path=batch_dir(b["id"]) / "sorted" / x["dir"], mode="move", batch=b["id"],
                         collection=b["groups"][x["group"]]["folder"] if x["kind"] == "folders" else None,
                         came_from=came.get(x["dir"], {})) for x in b["roots"]]


def is_staged(src: Path, w: config.Watch) -> bool:
    """Is this one of the sorted files of a batch that is being imported? They are the only
    files inside the library the importer may take away from their place. Exact on purpose: the
    batch must say so itself, and the file must really lie there, not behind a link."""
    if not w.batch or not ID.fullmatch(w.batch):
        return False
    b = _read(batch_dir(w.batch) / "batch.json") or {}
    base = batch_dir(w.batch) / "sorted"
    if b.get("state") != "importing" or not b.get("sorted") or b.get("id") != w.batch \
            or not any(paths.same_path(w.path, base / x["dir"]) and x["kind"] == w.kind for x in b.get("roots", [])):
        return False
    if not paths.is_within(src, w.path) or paths.same_path(src, w.path):
        return False
    lp = paths.long_path(src)
    real_inbox = os.path.realpath(paths.long_path(inbox_dir()))
    meant = os.path.join(real_inbox, os.path.relpath(os.path.normpath(str(src)), inbox_dir()))
    return paths.same_path(os.path.realpath(lp), meant) and stat.S_ISREG(os.lstat(lp).st_mode)


# ------------------------------------------------------------------ the end of a batch

def stop(b: dict[str, Any], error: str, result: dict[str, Any] | None = None) -> None:
    """It cannot go on: the user decides (try again, or drop it). What came in until then is in
    the library."""
    b.update(state="stopped", result={**(result or {**no_result(), "added": came_in(b["id"])}), "error": error})
    _save(b)


def no_result() -> dict[str, Any]:
    return {"added": dict.fromkeys(MEDIA.values(), 0), "already": 0, "already_names": [], "failed": [],
            "failed_total": 0, "kept_total": 0, "error": None}


def requeue(b: dict[str, Any]) -> None:
    """The app closes in the middle: the rest is added next time."""
    b.update(state="queued", tries=0)
    _save(b)


def finish(b: dict[str, Any], result: dict[str, Any]) -> None:
    """Keep the report. New pictures still have to be processed; with nothing new it is done."""
    more = any(result["added"].values()) or any(f.get("kept") for f in result["failed"])
    b.update(state="processing" if more else "done", finished_at=None if more else db.now(), result=result, roots=[])
    _save(b)
    _prune()


def processed(error: str | None = None) -> None:
    """The processing went through (or broke off: ``error``, a sentence): the reports that waited
    for it are finished."""
    waiting = [b for b in (read(x) for x in ids()) if b and b["state"] == "processing"]
    for b in sorted(waiting, key=lambda b: b["made"]):
        b.update(state="done", finished_at=db.now())
        if error:
            b["result"]["error"] = error
        _save(b)
    _prune()


def _prune() -> None:
    old = [b for b in (read(x) for x in ids()) if b and b["state"] == "done"]
    old.sort(key=lambda b: b["made"], reverse=True)
    for b in old[KEEP_REPORTS:]:  # the app and a command may both be at it
        _retry(lambda p=Path(paths.long_path(_report(b["id"]))): p.unlink(missing_ok=True))


def clear(bid: str) -> None:
    """Remove a finished batch's folder: only our own staged copies are in it."""
    if (read(bid) or {}).get("state") in ("processing", "done") and batch_dir(bid).is_dir():
        try:
            _remove(batch_dir(bid))
        except OSError as e:  # something still looks into it: sweep() gets the rest
            log.get("vislib.inbox").warning("could not remove %s: %s", bid, e)


def sweep() -> None:
    """Remove what nobody will ask for: folders of finished or dropped batches a crash left
    behind, and adds that got no file at all, or were made by a command that is gone, for a day."""
    try:
        with os.scandir(paths.long_path(inbox_dir())) as it:
            entries = [(e.name, e.is_dir(follow_symlinks=False), e.stat(follow_symlinks=False).st_mtime) for e in it]
    except OSError:
        return
    for name, folder, mtime in entries:
        old = time.time() - mtime > 24 * 3600
        try:
            if name.startswith(".gone-") and folder:
                _remove(inbox_dir() / name)
            elif folder and ID.fullmatch(name):
                b = read(name)
                empty = b is None or (b["state"] == "open" and (b["by"] != "app" or not any(
                    e.name.isdecimal() for e in os.scandir(paths.long_path(batch_dir(name) / "files")))))
                if b is not None and b["state"] in ("processing", "done") or (old and empty):
                    _remove(batch_dir(name))
            elif old and name.startswith((".link-", ".")) and not folder:
                os.remove(paths.long_path(inbox_dir() / name))
        except OSError as e:
            log.get("vislib.inbox").warning("could not remove %s: %s", name, e)


def _remove(folder: Path) -> None:
    """Delete a folder of the inbox. A copy that is one file with an original (an import cut off
    in the middle) is only let go: clearing its read-only mark would unlock the original too."""
    if not paths.is_within(folder, inbox_dir()) or paths.same_path(folder, inbox_dir()):
        raise ValueError(f"not a folder of the inbox: {folder}")
    top = paths.long_path(folder, always=True)
    if os.path.isjunction(top) or os.path.islink(top):  # nothing of ours makes one: only the link goes
        (os.rmdir if os.path.isjunction(top) or os.path.isdir(top) else os.remove)(top)
        return

    def clear_out(at: str) -> None:
        with os.scandir(at) as it:
            entries = list(it)
        for e in entries:
            if e.is_junction() or e.is_symlink():  # not ours: the link goes, never what it points at
                (os.rmdir if os.path.isdir(e.path) else os.remove)(e.path)
            elif e.is_dir(follow_symlinks=False):
                clear_out(e.path)
            else:
                st = os.lstat(e.path)
                others = _originals(e.path) if st.st_nlink > 1 else []
                if not st.st_mode & stat.S_IWRITE:
                    os.chmod(e.path, stat.S_IREAD | stat.S_IWRITE)
                _retry(lambda p=e.path: os.remove(p))
                for o in others:
                    os.chmod(o, stat.S_IREAD)
        _retry(lambda: os.rmdir(at))

    clear_out(top)


def _originals(p: str) -> list[str]:
    """The files in ``sources/`` that are this very file under another name."""
    from .importer import sha256_file  # noqa: PLC0415 - the importer builds on this module

    out = []
    try:
        conn = db.connect(readonly=True)
    except db.DatabaseError:
        return out
    try:
        for (rel,) in conn.execute("SELECT relpath FROM source_files WHERE root_key = 'sources' AND sha256 = ?",
                                   (sha256_file(Path(p)),)):
            o = paths.long_path(paths.from_rel("sources", rel))
            if os.path.exists(o) and os.path.samefile(o, p):
                out.append(o)
    finally:
        conn.close()
    return out
