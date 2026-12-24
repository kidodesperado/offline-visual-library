"""Plain image folders: ``sources/folders/<collection>/...``.

One ``[[watch]] kind = "folders"`` per collection (``collection`` in machine.toml, default
the folder's name); always copied, never moved (config refuses ``mode = "move"``). Images
and videos become items; any other file (notes, scripts, web pages) is left alone.

Tags come from the folders a file sits in, mapped by taxonomy.yaml ``sources.folders``: a
category folder names a facet and the folder inside it is the value ("Colour/6_Blue" ->
Colour: Blue); other folders become ``Folder`` tags; containers such as "img" say nothing.
One picture often lies in several such folders, so the engine merges
copies of the same content (``merge_copies``): one item per picture, keyed by its hash,
with the tags of every folder it is in, updated when a copy is added or removed
(``stale``). Titles come from the file name; EXIF artist, copyright and description go to
the search text; a ``download_list.txt`` ("<file name> <url>" per line) in the file's
folder or above gives its source URL.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image

from .. import config, db, paths, taxonomy
from ..config import Watch
from .base import Candidate, ItemDraft, RawMeta, check_media, is_partial, is_placeholder, media_of, video_facts, walk_files

# an ordering number in front of a folder name ("2_", "07_", "1. "); never a year or a date
NUMBERING = re.compile(r"^\d{1,2}(?:[_\-]+|\.\s+|\s+)(?=\D)")
LIST_LINE = re.compile(r"^(.+?)\s+(https?://\S.*)$")
LIST_NAME = "download_list.txt"
EXIF_TEXT = {"Artist": "artist", "XPAuthor": "artist", "Copyright": "copyright", "ImageDescription": "description",
             "XPTitle": "description", "XPComment": "description"}
EXIF_META = {"Make": "camera_make", "Model": "camera_model", "DateTimeOriginal": "date", "DateTime": "date"}


def collection_of(watch: Watch) -> str:
    """The collection name: a folder name under the library's folders originals. config
    checks it (``check_collection``); this is a backstop for a Watch made in code."""
    name = paths.nfc(str(watch.collection or watch.path.name)).strip()
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .")[:100]
    if name.split(".")[0].casefold() in config.RESERVED_NAMES:
        name += "_"
    return name or "Folder"


def clean_name(segment: str) -> str:
    """A folder name as words: an ordering number dropped, "_" as space."""
    t = NUMBERING.sub("", paths.nfc(segment))
    t = " ".join(t.replace("_", " ").split())
    return t or paths.nfc(segment)


def file_title(stem: str) -> str:
    """A file name as a title: "_" as space, numbers kept (dates, frame numbers)."""
    t = " ".join(paths.nfc(stem).replace("_", " ").split())
    return t or paths.nfc(stem)


def _inner(cand: Candidate) -> list[str]:
    """The paths of a candidate and its copies inside the collection."""
    return sorted([cand.rel, *cand.copies])


def _shown(name: str, names: dict[str, str]) -> str:
    return names.get(db.fold(name), name)


def folder_tags(rel: str, facet_of_others: str | None = None) -> list[tuple[str, str]]:
    """Tags from the folders of one path inside the collection. ``facet_of_others``: the facet of
    a folder that has no category above it (default: ``folder_facet`` in taxonomy.yaml)."""
    tx = taxonomy.source("folders")
    skip = {db.fold(clean_name(s)) for s in tx["skip_folders"]}
    cats = {db.fold(clean_name(k)): v for k, v in (tx["category_folders"] or {}).items()}
    names = {db.fold(clean_name(k)): v for k, v in (tx["folder_names"] or {}).items()}
    dirs = rel.split("/")[:-1]
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(dirs):
        seg = dirs[i]
        if db.fold(clean_name(seg)) in skip:
            i += 1
            continue
        facet = cats.get(db.fold(clean_name(seg)))
        if facet and i + 1 < len(dirs) and db.fold(clean_name(dirs[i + 1])) not in skip:
            out.append((facet, taxonomy.value(facet, _shown(clean_name(dirs[i + 1]), names))))
            i += 2
            continue
        f = facet_of_others or tx["folder_facet"]
        out.append((f, taxonomy.value(f, _shown(clean_name(seg), names))))
        i += 1
    return out


def path_tags(collection: str, rels: list[str]) -> list[tuple[str, str]]:
    """The tags of a picture that lies at these paths in a collection: its name and every folder."""
    tags = [(taxonomy.source("folders")["collection_facet"], collection)]
    for r in rels:
        tags += [t for t in folder_tags(r) if t not in tags]
    return tags


def _exif_text(v: Any) -> str:
    if isinstance(v, bytes):  # XP* tags are UTF-16LE
        try:
            v = v.decode("utf-16-le")
        except UnicodeDecodeError:
            return ""
    s = str(v)
    if any("\x80" <= c <= "\xff" for c in s):  # Pillow reads UTF-8 EXIF text as Latin-1
        try:
            s = s.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    s = " ".join(s.replace("\x00", " ").split())
    return s if s and not s.startswith("b'") else ""


class FoldersImporter:
    kind = "folders"
    merge_copies = True  # one item per picture, tagged from every folder it is in

    def __init__(self) -> None:
        self._lists: dict[str, tuple[tuple[int, int], dict[str, str]]] = {}

    def scan(self, watch: Watch) -> Iterable[Candidate]:
        files = [f for f in walk_files(watch.path) if not is_partial(f)]
        if watch.mixed:
            from . import mixed  # noqa: PLC0415 - it asks the other importers

            files = mixed.share(files, self.kind)
        for f in files:
            if media_of(f) not in ("image", "video"):
                continue
            try:
                if is_placeholder(f, os.stat(paths.long_path(f)).st_size):
                    continue
            except OSError:
                continue
            yield Candidate(watch, f, f.relative_to(watch.path).as_posix())

    def dest_dir(self, watch: Watch) -> str:
        return f"folders/{collection_of(watch)}"

    def check(self, path: Path) -> str | None:
        return check_media(path)

    def stale(self, item_meta: dict[str, Any], cand: Candidate) -> bool:
        """True when the picture's copies in this watch folder are no longer the recorded ones,
        or the collection was renamed (the item then takes the new name)."""
        coll = collection_of(cand.watch)
        mine = item_meta.get("collection") == coll or item_meta.get("watch") == cand.watch.key
        return mine and (item_meta.get("folder_paths") != _inner(cand) or item_meta.get("collection") != coll)

    def _urls(self, watch: Watch, rel_dir: str) -> dict[str, str]:
        """file name -> URL from the download lists in a folder and the folders above it."""
        out: dict[str, str] = {}
        parts = [p for p in rel_dir.split("/") if p]
        for n in range(len(parts) + 1):
            f = watch.path.joinpath(*parts[:n], LIST_NAME)
            key = str(f)
            try:
                st = os.stat(paths.long_path(f))
            except OSError:
                continue
            stamp = (st.st_size, st.st_mtime_ns)
            cached = self._lists.get(key)
            if cached is None or cached[0] != stamp:
                found: dict[str, str] = {}
                try:
                    with open(paths.long_path(f), encoding="utf-8-sig", errors="replace") as fh:
                        for line in fh:
                            m = LIST_LINE.match(line.strip())
                            if m:
                                found[db.fold(m.group(1).strip())] = m.group(2).strip()
                except OSError:
                    continue
                cached = (stamp, found)
                self._lists[key] = cached
            out.update(cached[1])
        return out

    def read_metadata(self, cand: Candidate) -> RawMeta:
        assert cand.main is not None
        data: dict[str, Any] = {}
        main = cand.main
        if media_of(main) == "video":
            data.update(video_facts(main))
        else:
            try:
                with Image.open(paths.long_path(main)) as im:  # header and EXIF only
                    data["width"], data["height"] = im.size
                    exif: dict[str, str] = {}
                    ex = im.getexif()
                    tags = list(ex.get_ifd(ExifTags.IFD.Exif).items()) + list(ex.items())  # capture date first
                    for k, v in tags:
                        name = ExifTags.TAGS.get(k, "")
                        field = EXIF_TEXT.get(name) or EXIF_META.get(name)
                        text = _exif_text(v)
                        if field and text and field not in exif:
                            exif[field] = text[:300]
                    if exif:
                        data["exif"] = exif
            except Exception:  # noqa: BLE001 - check() reports a damaged image
                pass
        urls: dict[str, str] = {}
        for r in [cand.rel, *cand.copies]:
            rel_dir, _, name = r.rpartition("/")
            url = self._urls(cand.watch, rel_dir).get(db.fold(name))
            if url:
                urls.setdefault("source_url", url)
        data.update(urls)
        return RawMeta(data, None)

    def to_items(self, cand: Candidate, meta: RawMeta) -> list[ItemDraft]:
        tx = taxonomy.source("folders")
        coll = collection_of(cand.watch)
        d = meta.data
        inner = _inner(cand)
        tags: list[tuple[str, str]] = [("Source", taxonomy.value("Source", tx["source"])), *path_tags(coll, inner)]
        assert cand.main is not None
        stems = [Path(r).stem for r in [cand.rel, *cand.copies]]
        title = file_title(max(stems, key=stems.count))  # the most common name: stable when one copy goes
        exif = d.get("exif") or {}
        words = [v for f, v in tags[2:]] + [exif[k] for k in ("artist", "description", "copyright") if exif.get(k)]
        caption = "; ".join(dict.fromkeys(words))
        key = cand.sha256 or paths.rel_key(cand.rel)
        item_meta = {k: v for k, v in {
            "collection": coll, "watch": cand.watch.key, "folder_paths": inner, "exif": exif or None, "source_url": d.get("source_url"),
            "duration_s": d.get("duration_s")}.items() if v is not None}
        kind = "video" if media_of(cand.main) == "video" else "image"
        # keyed by content: a collection rename keeps the item
        return [ItemDraft(item_key=f"folders:{key}", kind=kind, title=title,
                          width=d.get("width"), height=d.get("height"), tags=tags,
                          texts=[(k, v) for k, v in (("title", title), ("source_caption", caption)) if v],
                          credits=[("artist", exif["artist"])] if exif.get("artist") else [],
                          meta=item_meta)]


IMPORTER = FoldersImporter()
