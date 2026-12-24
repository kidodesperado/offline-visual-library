"""Folders of films, series and games: ``sources/films/<title>/...``, ``sources/games/<title>/...``.

One folder per title, called what the title is called: "Harbour Lights (2019)". Its pictures and
videos lie in it, in folders of their own or not. That is all that is needed; the folder's name
gives the title and the year, folders inside it give tags, and a file name can give the episode
("s01e03") and the time of a scene ("at 1h02m03s").

Two optional data files say more (docs/file-format.md):

* ``_info.json`` in the title's folder: title, kind (film, series, game), year, medium, series,
  credits, tags. It is kept once per folder, and a change to it reaches every picture there.
* ``<name>.json`` beside a picture or video: title, time, episode, category, tags, caption, url.

Which folder is the title's: the nearest one with an ``_info.json``, else the nearest one with a
year in its name, else the first one below the watched folder. A picture that lies directly in the
watched folder has no title, unless that folder itself is the folder of one title.

A picture is known by its content, as in ``folders``: one picture in two folders is one item with
the tags of both, and a folder that is renamed keeps its items.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from PIL import Image

from .. import db, paths, taxonomy
from ..config import Watch
from ..trouble import trouble
from .base import (Candidate, ItemDraft, RawMeta, WorkDraft, check_media, is_partial, is_placeholder, media_of, read_text,
                   video_facts, walk_files, without_path)
from .folders import clean_name, folder_tags

INFO_FILE = "_info.json"
KINDS = ("film", "series", "game")
NAMED = re.compile(r"^(.*\S)\s*[(\[]((?:18|19|20)\d\d)[)\]]$")  # "Harbour Lights (2019)"
EPISODE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]?e(\d{1,3})(?![0-9])", re.I)
SEASON = re.compile(r"(?:s|season|series)[ ._-]?\d{1,2}", re.I)
DATE = re.compile(r"(?:19|20)\d\d[-_. ]?[01]\d[-_. ]?[0-3]\d")  # a clock time after a date is no scene time
TIMES = (re.compile(r"(?<![a-z0-9])(?:(\d{1,2})h)?(\d{1,3})m(\d{1,2})s(?![a-z0-9])", re.I),
         re.compile(r"(?:snapshot|(?<![a-z])at)[ _-]?(\d{1,2})[.:_-](\d\d)[.:_-](\d\d)(?!\d)", re.I))
CLOCK = re.compile(r"(?:(\d{1,2}):)?(\d{1,3}):(\d{1,2})(?:[.,]\d+)?")
# words of a file name that say nothing about the picture
NOISE = {"still", "stills", "frame", "screenshot", "screen", "screencap", "snapshot", "capture", "shot", "image", "img", "picture",
         "pic", "photo", "video", "clip", "vlcsnap", "copy", "untitled", "the", "a", "at", "of", "and", "final", "new"}
OWN_FACETS = {"source", "collection"}  # what the library itself writes there
MAX_TEXT, MAX_LIST = 300, 200


# ------------------------------------------------------------------ the data files

def _text(v: Any, most: int = MAX_TEXT) -> str | None:
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = " ".join(paths.nfc(str(v)).split())
    return s[:most] or None


def _names(v: Any) -> list[str]:
    """Names from a text or a list of texts, each once."""
    out = [_text(x) for x in (v if isinstance(v, list) else [v])[:MAX_LIST]]
    return list(dict.fromkeys(x for x in out if x))


def _year(v: Any) -> int | None:
    m = re.match(r"\s*(\d{4})(?!\d)", str(v)) if isinstance(v, (int, str)) and not isinstance(v, bool) else None
    return int(m.group(1)) if m and 1850 <= int(m.group(1)) <= 2100 else None


def _seconds(v: Any) -> float | None:
    """A time in seconds, or as "1:02:33" or "12:33"."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) if 0 <= v < 360_000 else None
    m = CLOCK.fullmatch(v.strip()) if isinstance(v, str) else None
    return float(int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))) if m else None


def load(p: Path) -> dict[str, Any]:
    raw = json.loads(read_text(p))
    if not isinstance(raw, dict):
        raise ValueError("not a json object")
    return raw


def kind_in(info: dict[str, Any]) -> str | None:
    k = str(_text(info.get("kind")) or "").casefold()
    return k if k in KINDS else None


def info_of(p: Path) -> dict[str, Any] | None:
    """What an ``_info.json`` says, or None when the file is not one: it must name a title or a kind."""
    try:
        d = load(p)
    except (OSError, ValueError, RecursionError):
        return None
    return d if _text(d.get("title")) or kind_in(d) else None


def source_of(info: dict[str, Any]) -> str:
    """The source kind an ``_info.json`` belongs to."""
    return "games" if kind_in(info) == "game" else "films"


def folder_name(info: dict[str, Any]) -> str | None:
    """What the folder of this title is called: "Harbour Lights (2019)"."""
    title, year = _text(info.get("title"), 100), _year(info.get("year"))
    return as_folder(f"{title} ({year})" if title and year else title) if title else None


def as_folder(title: str) -> str:
    """Windows has no ":" in names: "Harbour Lights: The Return" lies in "Harbour Lights_ The Return"."""
    return re.sub(r"(?<=\S)\s*: +", "_ ", title)


def as_title(folder: str) -> str:
    return re.sub(r"(?<=\w)_ +", ": ", folder)


# ------------------------------------------------------------------ which folder is the title's

def is_named(folder: str) -> bool:
    """Does this folder's name have a year, as only the folder of one title has?"""
    return bool(NAMED.match(folder))


def home_of(dirs: list[str], infos: set[str] | dict[str, Any], top: str = "", first: int = 1) -> int | None:
    """How many of these folders lead to the title's own one (0: the top folder itself is it).
    ``infos``: the folders with an ``_info.json`` (``paths.rel_key`` of "a/b"); ``top``: the name
    of the top folder, "" when it cannot be a title; ``first``: where a title's folder lies when
    nothing says so."""
    for n in range(len(dirs), -1, -1):
        if paths.rel_key("/".join(dirs[:n])) in infos:
            return n
    for n in range(len(dirs), -1, -1):
        if is_named(dirs[n - 1] if n else top):
            return n
    return first if len(dirs) >= first else None


def library_info(kind: str, home: str) -> Path | None:
    """The library's own copy of a title's ``_info.json`` (``home``: its folder below ``sources/<kind>``)."""
    p = paths.sources_dir().joinpath(kind, *home.split("/"), INFO_FILE)
    return p if os.path.isfile(paths.long_path(p)) else None


# ------------------------------------------------------------------ names

def scene_time(seconds: float) -> str:
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def time_in(stem: str) -> float | None:
    """The time of a scene from a file name: "1h02m03s", "snapshot_01.23.45", "at 01.23.45"."""
    if DATE.search(stem):
        return None
    for rx in TIMES:
        m = rx.search(stem)
        if m:
            return float(int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3)))
    return None


def own_name(stem: str, title: str | None) -> str | None:
    """What a file name says about its picture, beside the title, numbers and words like "still":
    "Harbour Lights - fish market 02" gives "Fish market"; None when nothing is left."""
    s = paths.nfc(stem)
    if DATE.search(s):
        return None
    for rx in (EPISODE, *TIMES):
        s = rx.sub(" ", s)
    s = re.sub(r"[_\s]+|\s[-–—]\s", " ", s).strip(" -–—.,")
    if title and db.fold(s).startswith(db.fold(title)):
        s = s[len(title):].strip(" -–—.,:")
    words = [x for x in s.split() if not re.search(r"\d", x)]
    if not any(len(x) > 2 and db.fold(x.strip("()[].,-")) not in NOISE for x in words):
        return None
    out = " ".join(words).strip(" -–—.,()[]")
    return out[:1].upper() + out[1:] if out else None


def _tags(v: Any) -> list[tuple[str, str]]:
    """Tags from ``{"Genre": ["Adventure"]}``, or from a plain list of words (the user's own tags)."""
    from ..tags import FREE_FACET  # noqa: PLC0415 - it needs the database modules

    known = {db.fold(f): f for facets in taxonomy.load()["groups"].values() for f in facets}
    groups = v.items() if isinstance(v, dict) else [(FREE_FACET, v)]
    out = []
    for facet, values in list(groups)[:MAX_LIST]:
        name = _text(facet, 40)
        if name and db.fold(name) not in OWN_FACETS:
            name = known.get(db.fold(name), name)
            out += [(name, taxonomy.value(name, x)) for x in _names(values)]
    return out


class TitlesImporter:
    merge_copies = True  # one item per picture, tagged from every folder it is in
    shared_names = (INFO_FILE,)  # vl cleanup-downloads keeps it while its folder has other files

    def __init__(self, kind: str) -> None:
        self.kind = kind
        # (folded title, year) of every series: a still without an episode in its name joins its
        # series instead of becoming a film
        self._series: set[tuple[str, int | None]] = set()
        self._infos: dict[str, tuple[tuple[int, int], dict[str, Any] | None]] = {}

    # -------------------------------------------------------------- finding files

    def _info(self, p: Path) -> dict[str, Any] | None:
        try:
            st = os.stat(paths.long_path(p))
        except OSError:
            return None
        stamp, key = (st.st_size, st.st_mtime_ns), str(p)
        if self._infos.get(key, (None,))[0] != stamp:
            self._infos[key] = (stamp, info_of(p))
        return self._infos[key][1]

    def _top(self, watch: Watch) -> str:
        """The watched folder's name when it can be the folder of one title, else ""."""
        return "" if watch.batch or watch.mixed else watch.path.name

    def dest_dir(self, watch: Watch) -> str:
        """The watched folder of one title keeps its name in the library: the title is read from it."""
        own = not watch.batch and (is_named(self._top(watch)) or os.path.isfile(paths.long_path(watch.path / INFO_FILE)))
        return f"{self.kind}/{paths.nfc(watch.path.name)}" if own else self.kind

    def _known_series(self) -> set[tuple[str, int | None]]:
        try:
            conn = db.connect(readonly=True)
        except Exception:  # noqa: BLE001 - no database yet (a dry run on a fresh library)
            return set()
        try:
            return {(db.fold(t), y) for t, y in conn.execute("SELECT title, year FROM works WHERE kind = 'series'")}
        finally:
            conn.close()

    def scan(self, watch: Watch) -> Iterable[Candidate]:
        from . import mixed  # noqa: PLC0415 - it asks this module

        files = [f for f in walk_files(watch.path) if not is_partial(f)]
        if watch.mixed:
            files = mixed.share(files, self.kind)
        infos: dict[str, Path] = {}  # a folder's key -> its _info.json
        jsons: dict[str, Path] = {}
        found: list[tuple[Path, list[str]]] = []
        for f in files:
            dirs = list(f.relative_to(watch.path).parts[:-1])
            if f.name.lower() == INFO_FILE:
                infos[paths.rel_key("/".join(dirs))] = f
            elif media_of(f) == "sidecar":
                jsons[paths.rel_key("/".join([*dirs, f.stem]))] = f
            elif media_of(f) in ("image", "video"):
                try:
                    if not is_placeholder(f, os.stat(paths.long_path(f)).st_size):
                        found.append((f, dirs))
                except OSError:
                    continue
        self._series |= self._known_series()  # added to: every folder is scanned before the first import
        out = []
        for f, dirs in sorted(found, key=lambda x: (media_of(x[0]) == "video", str(x[0]))):  # a picture before a video of its name
            home = home_of(dirs, infos, self._top(watch))
            info = infos.get(paths.rel_key("/".join(dirs[:home]))) if home is not None else None
            side = jsons.pop(paths.rel_key("/".join([*dirs, f.stem])), None)
            cand = Candidate(watch, f, f.relative_to(watch.path).as_posix(), [side] if side else [], shared=[info] if info else [],
                             home=home)
            if home is not None and EPISODE.search("/".join([*dirs[home:], f.stem])):
                title, year, kind = self._title(cand, (self._info(info) if info else None) or {})
                if title and kind != "game":
                    self._series.add((db.fold(title), year))
            out.append(cand)
        return out

    # -------------------------------------------------------------- reading them

    def check(self, path: Path) -> str | None:
        return check_media(path)

    def valid_shared(self, p: Path) -> bool:
        """A whole ``_info.json`` (one that is cut off must not replace a good one)."""
        return info_of(p) is not None

    def stale(self, item_meta: dict[str, Any], cand: Candidate) -> bool:
        """The picture's places in this watched folder are no longer the recorded ones."""
        return item_meta.get("watch") == cand.watch.key and item_meta.get("folder_paths") != sorted([cand.rel, *cand.copies])

    def _home(self, cand: Candidate) -> str:
        """The title's folder below ``sources/<kind>``."""
        inside = cand.rel.split("/")[:cand.home or 0]
        return "/".join([*self.dest_dir(cand.watch).split("/")[1:], *inside])

    def _title(self, cand: Candidate, info: dict[str, Any]) -> tuple[str | None, int | None, str | None]:
        """Title, year and kind of the work a picture belongs to; its folder says what ``_info.json`` does not."""
        if cand.home is None:
            return None, None, None
        folder = paths.nfc(cand.rel.split("/")[cand.home - 1] if cand.home else cand.watch.path.name)
        m = NAMED.match(folder)
        return (_text(info.get("title")) or clean_name(as_title(m.group(1) if m else folder)),
                _year(info.get("year")) or (int(m.group(2)) if m else None), kind_in(info))

    def read_metadata(self, cand: Candidate) -> RawMeta:
        assert cand.main is not None
        data: dict[str, Any] = {}
        errors: list[str] = []
        side = cand.sidecars or cand.recorded  # recorded: the json already imported for this original
        info = cand.shared[0] if cand.shared else library_info(self.kind, self._home(cand)) if cand.home is not None else None
        for what, f in (("own", side[0] if side else None), ("info", info)):
            if f is None:
                continue
            try:
                data[what] = load(f)
            except OSError as e:
                errors.append(f"{f.name}: cannot read it ({trouble(e)})")
            except (ValueError, RecursionError) as e:
                errors.append(f"{f.name}: {without_path(str(e), f)}")
        if media_of(cand.main) == "video":
            data.update(video_facts(cand.main))
        else:
            try:
                with Image.open(paths.long_path(cand.main)) as im:  # header only
                    data["width"], data["height"] = im.size
            except Exception:  # noqa: BLE001 - check() reports a damaged file
                pass
        return RawMeta(data, "; ".join(errors) or None)

    def to_items(self, cand: Candidate, meta: RawMeta) -> list[ItemDraft]:
        assert cand.main is not None
        d = meta.data
        info: dict[str, Any] = d.get("info") or {}
        own: dict[str, Any] = d.get("own") or {}
        stem = Path(cand.rel).stem
        title, year, kind = self._title(cand, info)
        inside = cand.rel.split("/")[cand.home or 0:-1]
        ep = EPISODE.search(str(own.get("episode") or "")) or EPISODE.search("/".join([*inside, stem]))
        episode = f"S{int(ep.group(1)):02d}E{int(ep.group(2)):02d}" if ep else None
        kind = kind or ("game" if self.kind == "games" else "film")
        if kind == "film" and title and (episode or (db.fold(title), year) in self._series):
            kind = "series"
        episode = episode if kind == "series" else None
        seconds = _seconds(own.get("time"))
        seconds = seconds if seconds is not None else time_in(stem) if kind != "game" else None
        tx = taxonomy.source("games" if kind == "game" else "films")

        moves = media_of(cand.main) == "video"
        tags: list[tuple[str, str]] = [("Source", taxonomy.value("Source", tx["source"])),
                                       ("Type", taxonomy.value("Type", tx["video_type" if moves else "type"]))]

        def add(facet: str, *values: str | None) -> None:
            for v in values:
                if v and (t := (facet, taxonomy.value(facet, v))) not in tags:
                    tags.append(t)

        roles: dict[str, str] = taxonomy.credit_tags()
        credits, lines = [], []
        for role, who in list(c.items())[:MAX_LIST] if isinstance(c := info.get("credits"), dict) else []:
            key = "_".join(str(_text(role, 40) or "").casefold().split())
            names = _names(who)
            if key and names:
                credits += [(key, n) for n in names]
                lines.append(f"{roles.get(key) or key.replace('_', ' ').capitalize()}: {', '.join(names)}")
                if key in roles:
                    add(roles[key], *names)
        series = _text(info.get("series"))
        add("Medium", _text(info.get("medium")))
        add("Year", str(year) if year else None)
        add("Series", series)
        add("Episode", episode)
        n_facts = len(tags)
        home = "/".join(cand.rel.split("/")[:cand.home or 0])
        for rel in [cand.rel, *cand.copies]:  # a copy in another title's folder says nothing about this one
            if home and not paths.rel_key(rel).startswith(paths.rel_key(home) + "/"):
                continue
            dirs = [x for x in (rel[len(home) + 1:] if home else rel).split("/")[:-1]
                    if not EPISODE.fullmatch(x.strip()) and not SEASON.fullmatch(x.strip())]
            for t in folder_tags("/".join([*dirs, ""]), tx["folder_facet"]):
                add(*t)
        add(tx["folder_facet"], *_names(own.get("category")))
        for t in (*_tags(info.get("tags") or {}), *_tags(own.get("tags") or {})):
            add(*t)

        name = _text(own.get("title")) or (own_name(stem, title) if title else None)
        when = f"at {scene_time(seconds)}" if seconds is not None else None
        head = " ".join(x for x in (title, episode, when) if x) if title else None
        shown = ": ".join(x for x in (head, name) if x) or clean_name(stem)
        words = [v for _, v in tags[n_facts:]] + [x for x in (_text(own.get("caption"), 2000),) if x]
        url = _text(own.get("url"), 2000)
        work = None
        if title:
            work = WorkDraft(kind, f"{kind}:{db.fold(title)}|{year or ''}", title, year=year, series=series, credits=credits)
        return [ItemDraft(
            item_key=f"{self.kind}:{cand.sha256 or paths.rel_key(cand.rel)}", kind="video" if moves else "image",
            title=shown, work=work, width=d.get("width"), height=d.get("height"), timestamp_s=seconds, tags=tags,
            texts=[(k, v) for k, v in (("title", shown), ("credits", "; ".join(lines)), ("source_caption", "; ".join(dict.fromkeys(words)))) if v],
            meta={k: v for k, v in {
                "watch": cand.watch.key, "folder_paths": sorted([cand.rel, *cand.copies]), "episode": episode, "duration_s": d.get("duration_s"),
                "source_url": url if url and re.match(r"https?://\S+$", url) else None}.items() if v is not None})]
