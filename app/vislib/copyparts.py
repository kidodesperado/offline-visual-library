"""What goes along when the library is copied to a drive: the parts the
user can choose from, their files and their sizes on that drive. Only looks, writes nothing
(the few files that are made for the copy are made by ``drivecopy`` with ``File.make``).

A copy leaves out what a running library never opens (C++ headers, import libraries, test
folders, what the page was built from) and what is only of use where the library was installed
(the installer, the sample pictures). All thumbnails and data files become a few big files: a
flash drive writes small files slowly and gives each one a whole block. A move takes everything.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import config, copyinfo, db, inbox, models, packages, paths, prefs, thumbpack, vcruntime
from .drives import allocated

ENTRY = 1024  # bytes a file takes on the drive besides its blocks (its name and dates), rounded up
PYTHON, VENV, VCRUNTIME, LLAMA = "runtime/python", "runtime/venv", "runtime/vcruntime", "runtime/bin/llama"
SITE = f"{VENV}/lib/site-packages/"
SIDECARS = "data/pack/sidecars.zip"
DATABASE, USERDATA, BASE = "data/library.db", "data/userdata/userdata.json", "data/userdata/copy-base.json"
START_FILES = ("Start Library.bat", "Update Library.bat", "Repair Library.bat", "vl.cmd", "vl.sh", "library.toml",
               "README.md", "LICENSE", "THIRD_PARTY_LICENSES.md")
NOT_IN_A_COPY = ("app/tests", "app/samples", "app/scripts/install.ps1", "app/scripts/make_samples.py")
# test folders nothing imports (tried on a real copy: every package of the app still loads)
TESTS = ("certifi", "colorama", "fsspec", "mpmath", "networkx", "numpy", "regex", "shapely", "sympy", "torch")
# what a move leaves behind: made again by itself, or only true for this moment on this PC
# (thumbnails and the database go too, but not as they lie here), what a repair of the packages
# that was cut off left in runtime/, and Windows' own folders when the library is the top of a drive
STAYS = ("data/cache", "data/logs", "data/thumbs", "data/pack", "data/.last_root", "data/server.json",
         "data/copy.json", USERDATA, BASE, *(DATABASE + end for end in ("", "-wal", "-shm", "-journal")),
         "runtime/.new", "runtime/.old", "runtime/.new-python", "runtime/.old-python",
         "system volume information", "$recycle.bin")

README = """\
VISUAL LIBRARY: a copy you can carry

To open it, double-click "Start Library.bat" in this folder. Nothing has to be installed.
The first start from a slow drive can take a minute or two.

- It runs on any PC with Windows 10 or 11 (64-bit).
- Before you unplug the drive: close the library, then use "Safely Remove Hardware" in Windows.
- What you change here (favourites, lists, tags, notes, added files) can come back into the main
  library: plug the drive into that PC and open "Copy to a drive" in the app.
- Please do not rename, move or delete single files in this folder.
- README.md and the folder "docs" are about the program. The Install Library.bat they speak of is
  not here, and a copy does not need it.
"""


@dataclass
class File:
    rel: str  # its place in the library folder, with "/"
    size: int
    stamp: str  # another stamp: the file changed since it was copied
    src: str = ""  # where it is read
    sha: str | None = None  # its SHA-256, when the library knows it
    make: Callable[[Path], None] | None = None  # or: writes the file (`size` is then a guess)
    source_id: int | None = None  # an original: its row in source_files
    key: str = field(init=False)  # as Windows compares names

    def __post_init__(self) -> None:
        self.key = paths.rel_key(self.rel)


@dataclass
class Part:
    id: str
    title: str
    why: str
    choice: str  # "always", or whether it is taken unless the user says otherwise: "on" | "off"
    short: str = ""  # its name in "Not on this copy: ..."
    files: list[File] = field(default_factory=list)

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


def room(files: Iterable[File], block: int) -> int:
    """The bytes these files take on a drive with blocks of ``block`` bytes."""
    return sum(allocated(f.size, block) + ENTRY for f in files)


def _stamp(st: os.stat_result) -> str:
    return f"{st.st_size}-{st.st_mtime_ns}"


def below(rel: str, skip: Callable[[str], bool] | None = None, root: Path | None = None) -> list[File]:
    """Every file below a folder of the library ("" = all of it); links are not followed.
    ``root``: of another library folder (the copy)."""
    root, out, todo = root or paths.root(), [], [rel]
    while todo:
        here = todo.pop()
        try:
            with os.scandir(paths.long_path(root / here, always=True)) as it:
                entries = sorted(it, key=lambda e: e.name)
        except FileNotFoundError:
            continue
        for e in entries:
            r = f"{here}/{e.name}" if here else e.name
            if (skip and skip(r.casefold())) or e.is_symlink() or e.is_junction():
                continue
            if e.is_dir(follow_symlinks=False):
                todo.append(r)
            else:
                st = e.stat(follow_symlinks=False)
                out.append(File(r, st.st_size, _stamp(st), e.path))
    return out


def _one(rel: str, src: Path | None = None) -> list[File]:
    p = src or paths.root() / rel
    try:
        st = os.stat(paths.long_path(p))
    except (FileNotFoundError, NotADirectoryError):
        return []
    return [File(rel, st.st_size, _stamp(st), paths.long_path(p))]


# ------------------------------------------------------------------ what the app needs to run

def _no_app(r: str) -> bool:
    """Of ``app/web`` only the built page goes along."""
    return r in NOT_IN_A_COPY or r.endswith("/__pycache__") or (r.startswith("app/web/") and not f"{r}/".startswith("app/web/dist/"))


def _notes() -> list[File]:
    """What the installer wrote down in ``runtime/`` itself: which PyTorch is there, and for which
    ``app/uv.lock``. A copy that takes the main library's place one day needs both."""
    return [f for n in (packages.KIND_NOTE, packages.LOCK_NOTE) for f in _one(f"runtime/{n}")]


def _no_python(r: str) -> bool:
    """``r`` without the version folder: tcl, include, libs, IDLE, pip."""
    rest = r.split("/", 3)[3] if r.count("/") >= 3 else ""
    return rest in ("tcl", "include", "libs", "lib/idlelib", "lib/turtledemo", "lib/ensurepip") or \
        rest.startswith("lib/site-packages/pip")


def _no_package(r: str) -> bool:
    if not r.startswith(SITE):
        return False
    rest = r[len(SITE):]
    return rest.endswith((".lib", ".pdb")) or rest in ("torch/include", "torch/share") or (
        rest.endswith("/tests") and rest.partition("/")[0] in TESTS)


def _readme() -> File:
    raw = b"\xef\xbb\xbf" + README.replace("\n", "\r\n").encode("utf-8")  # Notepad shows the letters right
    sha = hashlib.sha256(raw).hexdigest()

    def make(out: Path) -> None:
        out.write_bytes(raw)
    return File("READ ME FIRST.txt", len(raw), sha, make=make)


def _vcruntime() -> list[File]:
    """Microsoft's C++ runtime: the library's own folder, or this Windows' files when it has none."""
    files = below(VCRUNTIME)
    if files or os.name != "nt":
        return files
    return [f for d in vcruntime.DLLS for f in _one(f"{VCRUNTIME}/{d}", vcruntime.system_dir() / d)]


def _model(name: str) -> list[File]:
    """A model's files, with the SHA-256 its download was checked against."""
    if not name:
        return []
    base = f"models/{name}"
    files = below(base, lambda r: r.endswith("/.cache"))
    try:
        known = json.loads((paths.models_dir() / name / models.MANIFEST).read_text(encoding="utf-8")).get("files", {})
    except (OSError, ValueError, AttributeError):
        known = {}
    for f in files:
        f.sha = (known.get(f.rel[len(base) + 1:]) or {}).get("sha256")
    return files


# ------------------------------------------------------------------ thumbnails and data files

def _thumbs(conn: sqlite3.Connection) -> list[File]:
    """The pack files of all thumbnails. Each carries a stamp over its pictures' ids, sizes and
    dates, so an update makes and sends only the ones where a thumbnail changed."""
    per, want = thumbpack.PER_FILE, config.settings().thumb_format
    last = int(conn.execute("SELECT coalesce(max(id), 0) FROM items").fetchone()[0])
    loose: dict[int, dict[int, tuple[str, int, int]]] = {}
    root = paths.data_dir() / "thumbs"
    folders = [e.path for e in os.scandir(paths.long_path(root)) if e.name.isdigit()] if root.is_dir() else []
    for d in folders:
        for e in os.scandir(d):
            stem, _, ext = e.name.partition(".")
            if not stem.isdigit() or ext not in ("webp", "jpg") or int(stem) > last:
                continue
            i, st = int(stem), e.stat(follow_symlinks=False)
            here = loose.setdefault(i // per, {})
            if ext == want or i not in here:  # both kinds after a settings change: the current one
                here[i] = (e.path, st.st_size, st.st_mtime_ns)
    out = []
    for n in range(last // per + 1):
        own, old = loose.get(n, {}), _one(f"data/pack/{thumbpack.file_name(n)}")  # a moved library has packs itself
        if not own and not old:
            continue
        stamp = hashlib.sha1(json.dumps([[f.stamp for f in old], sorted((i, s, t) for i, (_, s, t) in own.items())])  # noqa: S324
                             .encode()).hexdigest()
        files, before = {i: p for i, (p, _, _) in own.items()}, Path(old[0].src) if old else None
        size = int(sum(s for _, s, _ in own.values()) * 1.04) + 8192 + sum(f.size for f in old)

        def make(to: Path, files: dict[int, str] = files, before: Path | None = before) -> None:
            thumbpack.build(to, files, before)
        out.append(File(f"data/pack/{thumbpack.file_name(n)}", size, stamp, make=make))
    return out


def _sidecars_zip(rows: list[File]) -> list[File]:
    if not rows:
        return []
    stamp = hashlib.sha1("\n".join(f"{f.rel}|{f.stamp}" for f in rows).encode()).hexdigest()  # noqa: S324

    def make(out: Path) -> None:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for f in rows:
                try:
                    with open(f.src, "rb") as fh:
                        raw = fh.read()
                    when = time.localtime(max(os.stat(f.src).st_mtime, 315619200))[:6]  # a zip knows no year before 1980
                except FileNotFoundError:
                    continue
                info = zipfile.ZipInfo(f.rel, when)
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, raw)
    # packed they take about a quarter, plus twice the name and 100 bytes for each
    return [File(SIDECARS, sum(f.size // 4 + 2 * len(f.rel) + 100 for f in rows), stamp, make=make)]


# ------------------------------------------------------------------ originals

FULL_SIZE = {
    "books": ("Books in full size", "Without them you still see and search every page; opening one shows its small picture.", "Books"),
    "films": ("Film stills in full size",
              "Without them you still see and search every still; opening one shows its small picture.", "Films"),
    "games": ("Game screens and videos in full size",
              "Without them you still see and search every screen; the videos do not play.", "Games"),
}
FOLDER_WHY = "Without them you still see and search every picture; opening one shows its small picture."


def _originals(conn: sqlite3.Connection) -> tuple[list[Part], list[File]]:
    """One part per source and per folder collection, and the data files beside the originals.
    From the database, never from a look into ``sources/``."""
    base = paths.long_path(paths.sources_dir(), always=True)
    parts: dict[str, Part] = {}
    side: list[File] = []
    for r in conn.execute("SELECT id, relpath, size, mtime_ns, sha256, media FROM source_files "
                          "WHERE root_key = 'sources' AND status <> 'missing' ORDER BY relpath_key"):
        rel = str(r["relpath"])
        f = File(f"sources/{rel}", int(r["size"]), r["sha256"] or f"{r['size']}-{r['mtime_ns']}",
                 os.path.join(base, *rel.split("/")), r["sha256"], source_id=int(r["id"]))
        if r["media"] == "sidecar":
            side.append(f)
            continue
        pid = copyinfo.part_of(rel)
        if pid not in parts:
            name = pid.rpartition("/")[2]
            title, why, short = FULL_SIZE.get(pid, (f'Folder "{name}" in full size', FOLDER_WHY, name))
            parts[pid] = Part(pid, title, why, "on", short)
        parts[pid].files.append(f)
    order = list(FULL_SIZE)
    return sorted(parts.values(), key=lambda p: (order.index(p.id) if p.id in order else len(order), p.id.casefold())), side


# ------------------------------------------------------------------ all parts

def _adds() -> set[str]:
    """Added files that still wait in ``data/inbox`` (no room, the app was closed): a move takes them
    along. What came in already is an original now."""
    return {f"data/inbox/{i}" for i in inbox.ids()
            if inbox.batch_dir(i).is_dir() and (inbox.read(i) or {}).get("state") not in ("processing", "done")}


def parts(conn: sqlite3.Connection, move: bool = False) -> list[Part]:
    """Every part with its files. ``conn``: this library's database, or the copy of it that
    goes along (then what is copied and what the database says always belong together)."""
    full, side = _originals(conn)
    always = "always"
    m = config.settings().models
    app = below("app", None if move else _no_app)
    python = below(PYTHON, None if move else _no_python)
    packages = below(VENV, None if move else _no_package) + _notes()
    size = db._db_size(db.db_path()) if db.db_path().exists() else 0  # noqa: SLF001
    user = sum(f.size for f in _one(USERDATA)) or 2000
    out = [
        Part("start", "Start files and guides", "Start Library.bat and the short guides.", always,
             files=[f for n in (*START_FILES, prefs.FILE) for f in _one(n)] + below("docs") + ([] if move else [_readme()])),
        Part("app", "The app", "The program itself.", always, files=app),
        Part("python", "Python", "Runs the app: nothing has to be installed on the other PC.", always, files=python),
        Part("packages", "Building blocks of the app", "What the app needs for pictures, books and search.", always, files=packages),
        Part("vcruntime", "Windows runtime files", "Lets the app start on a PC that does not have them.", always, files=_vcruntime()),
        Part("database", "Your library's data", "Lists, tags, notes, descriptions, colours and the search index.", always,
             files=[File(DATABASE, size, ""), File(USERDATA, user, ""), *([] if move else [File(BASE, user, "")])]),
        Part("thumbs", "All small pictures", "Browsing and searching works for every picture, with or without its full-size file.", always,
             files=_thumbs(conn)),
        Part("sidecars", "Data files that came with the originals", "Kept so that nothing is lost.", always,
             files=side if move else _sidecars_zip(side)),
        *full,
        Part("search", "Search by meaning",
             'Finds pictures by what they show ("castle in the fog"). Search by words and Find similar work without it.',
             "on", "Search by meaning", _model(m.get("embedding", ""))),
        Part("descriptions", "The model that writes descriptions",
             "Only to describe new pictures on the copy. All descriptions you have come along anyway.",
             "off", "The description model", [*_model(m.get("captioner", "")), *(below(LLAMA) if m.get("captioner") else [])]),
    ]
    out = [p for p in out if p.files]
    if move:
        for p in out:
            p.choice = always
        have, adds = {f.key for p in out for f in p.files}, _adds()

        def stays(r: str) -> bool:
            return r in STAYS or r.startswith("data/copy-files.db") or (r.startswith("data/") and r.endswith(".lock")) or (
                r.startswith("data/inbox/") and "/".join(r.split("/")[:3]) not in adds)
        rest = [f for f in below("", stays) if f.key not in have]
        out.append(Part("rest", "Everything else", "Settings, watched folders, backups and the tools the app was built with.", always, files=rest))
    return out
