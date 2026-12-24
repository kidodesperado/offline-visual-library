"""Importer interface shared by every source kind.

An importer module (``vislib/importers/<kind>.py``) exposes an object with:

* ``kind``: the source kind (books, films, games, folders, ...);
* ``scan(watch) -> Iterable[Candidate]``: complete-looking files in a watch folder, with
  their sidecars grouped (never opens a file for writing);
* ``check(path) -> str | None``: decode check of one original; an error text marks it
  as a broken original (it is still imported, with a badge);
* ``read_metadata(candidate) -> RawMeta``: parse sidecars and file metadata (a broken
  sidecar is an error recorded on the item, not a crash);
* ``to_items(candidate, meta) -> list[ItemDraft]``: the items, works, tags and texts the
  file produces. Item keys must be stable so a re-import updates instead of duplicating,
  and must not depend on whether the sidecar is there (derive them from the hash of the
  content, or from the file name when that holds an id of its own).
* optional ``same_shared(recorded, new) -> bool``: whether a changed folder-level file
  (``Candidate.shared``) changed only in ways that do not matter (e.g. a save date); else
  every imported file of that folder takes the new one in as an update.
* optional ``editions = True``: different content under a source id that is already taken
  by a healthy original is another edition (it gets ``<source id>#<sha prefix>``), not a
  conflict; a copy that fails ``check`` is then skipped as a damaged duplicate (books);
  optional ``damaged_copy(error) -> bool`` says which check errors mean a damaged copy
  (default all; a locked or DRM book is whole, so it stays an edition).
* optional ``merge_copies = True``: files with the same content in one watch folder are one
  candidate (``Candidate.copies`` lists the other paths, ``Candidate.sha256`` the hash; a
  file with a sidecar, else the shallowest path is the main); with optional
  ``stale(item_meta, cand) -> bool`` an imported file whose recorded item no longer matches
  (a copy added or removed) is updated (folders, films, games).

The framework (``vislib.importer``) does completeness, hashing, copy/move with verify,
read-only attributes, duplicates, name clashes, provenance, supersede and database writes.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from PIL import Image

from .. import heic, mp4info, paths
from ..config import Watch
from ..trouble import told, trouble

# The user's own files are trusted: no decompression-bomb refusal for big art scans (Pillow's
# default refuses ~179 MP); pictures above BIG_PIXELS are checked without a full decode.
Image.MAX_IMAGE_PIXELS = None
BIG_PIXELS = 120_000_000

PARTIAL_SUFFIXES = (".crdownload", ".part", ".tmp", ".download", ".partial")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif", *heic.ENDINGS)
JPEG_NAMES = (".jfif", ".jif", ".jpe", ".pjpeg", ".pjp")  # a JPEG under another ending: the library's copy gets .jpg
VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv", ".m4v")
BOOK_EXT = (".pdf", ".cbz", ".cbr", ".epub", ".azw3")


def media_of(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in IMAGE_EXT or ext in JPEG_NAMES:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in BOOK_EXT:
        return "book"
    if ext == ".json":
        return "sidecar"
    return "other"


def stored_name(name: str) -> str:
    """The name (or path) under which the library keeps a file: Windows often saves web pictures as .jfif."""
    stem, ext = os.path.splitext(name)
    return f"{stem}.jpg" if ext.lower() in JPEG_NAMES else name


def is_partial(path: Path) -> bool:
    return path.suffix.lower() in PARTIAL_SUFFIXES or path.name.startswith("~$")


def is_placeholder(path: Path, size: int) -> bool:
    """An empty file or one with a download in progress beside it (Firefox creates the
    final name empty next to ``name.part``): not ready yet, look again next time."""
    return size == 0 or any(os.path.exists(paths.long_path(path.with_name(path.name + s)))
                            for s in PARTIAL_SUFFIXES)


ODD_NAME = "Its name holds half a character, which the library cannot write down. Rename it, then press Update."


def walk_files(root: Path, errors: list[tuple[str, str]] | None = None, every_name: bool = False) -> Iterator[Path]:
    """Every file under ``root``, sorted per folder, read-only. Works past MAX_PATH
    (``Path.rglob``/``is_file`` do not on Windows); yields plain paths without the
    ``\\\\?\\`` prefix. Links are not followed. A subfolder that cannot be read is
    skipped and listed in ``errors`` (path, reason), like a file or folder whose name cannot be
    written down (unless ``every_name``); the top folder itself must be readable."""
    stack = [(paths.long_path(root, always=True), Path(root))]
    while stack:
        lp, p = stack.pop()
        try:
            with os.scandir(lp) as it:
                entries = sorted(it, key=lambda e: e.name, reverse=True)
        except OSError as e:
            if p == Path(root):
                raise
            if errors is not None:
                errors.append((str(p), trouble(e)))
            continue
        files = []
        for e in entries:
            if e.is_junction():  # a link too; one that leads back up would never end
                continue
            if not every_name and not paths.can_be_kept(e.name):
                if errors is not None and (e.is_dir(follow_symlinks=False) or media_of(Path(e.name)) in ("image", "video", "book")):
                    errors.append((paths.printable(str(p / e.name)), ODD_NAME))
                continue
            if e.is_dir(follow_symlinks=False):
                stack.append((e.path, p / e.name))
            elif e.is_file(follow_symlinks=False):
                files.append(p / e.name)
        yield from reversed(files)


def read_text(p: Path) -> str:
    with open(paths.long_path(p), encoding="utf-8-sig") as fh:
        return fh.read()


def without_path(msg: str, *files: Path) -> str:
    """An error text without absolute paths: only file names stay."""
    for f in files:
        for form in (paths.long_path(f), str(f), f.as_posix()):
            msg = msg.replace(form, f.name)
    return msg


def is_webm(p: Path) -> bool:
    """A WebM or Matroska video, whatever its name ends with (they are often mixed up)."""
    with open(paths.long_path(p), "rb") as fh:
        return fh.read(4) == b"\x1a\x45\xdf\xa3"


def check_media(path: Path) -> str | None:
    """Can this picture or video be opened? The reason when it cannot, else None."""
    if media_of(path) == "video":
        try:
            if is_webm(path):  # there is no decoder for it here: only the mark at its beginning and the size
                return None if os.path.getsize(paths.long_path(path)) > 1024 else "damaged video: the file is cut off"
            mp4info.read(path)
        except mp4info.Mp4Error as e:
            return f"damaged video: {e}"
        except OSError as e:
            return f"cannot read the video: {trouble(e)}"
        return None
    try:
        with Image.open(paths.long_path(path)) as im:
            if im.width * im.height > BIG_PIXELS:
                im.verify()  # a huge scan: structure check, no full decode into RAM
            else:
                im.load()
    except Image.UnidentifiedImageError:
        return "not a recognised image (empty or damaged file)"
    except OSError as e:
        return f"cannot read the image: {without_path(trouble(e), path)}"
    except Exception as e:  # noqa: BLE001 - any decode failure marks a broken original
        return without_path(f"cannot decode the image: {told(e)}", path)
    return None


def video_facts(path: Path) -> dict[str, Any]:
    """Width, height and length of a video, as far as its header tells."""
    try:
        info = mp4info.read(path)
    except (mp4info.Mp4Error, OSError):  # check_media reports a damaged one
        return {}
    return {"width": info.width, "height": info.height, "duration_s": info.duration_s}


@dataclass
class Candidate:
    """One original found in a watch folder (``main``), with its sidecar files.

    ``main`` is None for a sidecar without its image (a metadata-only item).
    ``rel`` is the POSIX path relative to the watch folder, kept as the layout inside
    ``sources/<kind>/``. ``sidecars`` belong to this original only (``x.json`` beside
    ``x.webp``); ``shared`` are folder-level files many originals use (``_info.json`` in the
    folder of a film): imported once, always copied, never moved. ``expects_sidecar`` makes
    an original without its sidecar wait up to 10 minutes for it. ``home``: how many folders
    of ``rel`` lead to the folder of its title (films and games; None: it has no title).
    """

    watch: Watch
    main: Path | None
    rel: str
    sidecars: list[Path] = field(default_factory=list)
    source_key: str | None = None
    shared: list[Path] = field(default_factory=list)
    expects_sidecar: bool = False
    note: str = ""
    home: int | None = None
    # set by the engine, never by scan(): sidecars already imported for the original this
    # file replaces (supersede/restore/upgrade) when the watch folder has none. Read-only
    # metadata input; read_metadata uses them only when ``sidecars`` is empty.
    recorded: list[Path] = field(default_factory=list)
    # set by the engine for importers with ``merge_copies``: the content hash, and the other
    # watch-folder paths (same form as ``rel``) holding the very same file
    sha256: str | None = None
    copies: list[str] = field(default_factory=list)


@dataclass
class RawMeta:
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None  # broken or missing sidecar: recorded, never fatal


@dataclass
class WorkDraft:
    kind: str  # film | series | game | book | collection | other
    work_key: str
    title: str
    year: int | None = None
    series: str | None = None
    credits: list[tuple[str, str]] = field(default_factory=list)  # (role, name)
    meta: dict[str, Any] | None = None


@dataclass
class ItemDraft:
    item_key: str
    kind: str  # book | image | video | ...
    title: str | None = None
    work: WorkDraft | None = None
    width: int | None = None
    height: int | None = None
    page_no: int | None = None
    timestamp_s: float | None = None
    tags: list[tuple[str, str]] = field(default_factory=list)  # (facet, value), origin "source"
    texts: list[tuple[str, str]] = field(default_factory=list)  # (kind, text), origin "source"
    credits: list[tuple[str, str]] = field(default_factory=list)  # item-level (role, name)
    meta: dict[str, Any] | None = None
    metadata_only: bool = False


class Importer(Protocol):
    kind: str

    def scan(self, watch: Watch) -> Iterable[Candidate]: ...

    def check(self, path: Path) -> str | None: ...

    def read_metadata(self, cand: Candidate) -> RawMeta: ...

    def to_items(self, cand: Candidate, meta: RawMeta) -> list[ItemDraft]: ...
