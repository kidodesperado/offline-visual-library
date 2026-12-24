"""Captions and credits of book pages.

Text lines come from the PDF text layer when the page has one, else from RapidOCR reading
the caption boxes segmentation found. This module turns lines into

* credits: ``Name, Name and Name / medium``, ``(top) Role Name, Role Name`` (the role first:
  Concept Art, Storyboard, Lighting Study ...) and ``Art by Name``; each one with the medium
  words, the role and a position hint (top, left, opposite ...);
* captions: blocks of nearby lines, attached by the stage to the nearest picture;
* heading candidates: short large lines, and short lines at the very top or bottom of a page
  (running heads and feet), from which the book's sections are found.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from typing import Any

# medium words as they appear in captions -> Medium tag value ("paper", "on" ... are dropped)
MEDIA = {"digital": "Digital", "ink": "Ink", "pencil": "Pencil", "graphite": "Pencil", "gouache": "Gouache",
         "watercolor": "Watercolour", "watercolour": "Watercolour", "marker": "Marker", "markers": "Marker",
         "acrylic": "Acrylic", "oil": "Oil paint", "pastel": "Pastel", "pastels": "Pastel", "charcoal": "Charcoal",
         "crayon": "Crayon", "chalk": "Chalk", "collage": "Collage", "clay": "Sculpture", "sculpture": "Sculpture",
         "maquette": "Sculpture", "photography": "Photography", "photo": "Photography", "3d": "3D", "cg": "3D",
         "pen": "Ink", "brush": "Ink", "tempera": "Gouache", "airbrush": "Airbrush", "colored": "", "coloured": "",
         "paper": "", "on": "", "and": "", "with": "", "mixed": "Mixed media", "media": "", "vellum": "",
         "board": "", "canvas": "", "illustration": "", "painting": "", "pencils": "Pencil", "inks": "Ink"}
_MEDIUM_WORDS = sorted(k for k in MEDIA if len(k) > 2)

# role words that open a credit -> (facet, value) tag, or None
_ROLE_BASE: dict[str, tuple[str, str] | None] = {
    "concept art": ("Type", "Concept art"), "visual development": ("Type", "Concept art"),
    "visual development art": ("Type", "Concept art"), "concept sketch": ("Type", "Concept art"),
    "concept painting": ("Type", "Concept art"), "concept design": ("Type", "Concept art"),
    "storyboard": ("Type", "Storyboard"), "story sketch": ("Type", "Storyboard"), "story art": ("Type", "Storyboard"),
    "story panel": ("Type", "Storyboard"), "beat board": ("Type", "Storyboard"),
    "color script": ("Type", "Color script"), "colour script": ("Type", "Color script"),
    "character design": ("Type", "Character"), "character art": ("Type", "Character"),
    "character study": ("Type", "Character"), "character sketch": ("Type", "Character"),
    "character exploration": ("Type", "Character"), "character painting": ("Type", "Character"),
    "costume design": ("Type", "Character"), "expression sheet": ("Type", "Character"),
    "3d model": ("Medium", "3D"), "3d sculpt": ("Medium", "Sculpture"), "digital sculpt": ("Medium", "Sculpture"),
    "set design": ("Type", "Environment"), "environment design": ("Type", "Environment"),
    "set art": ("Type", "Environment"), "set exploration": ("Type", "Environment"),
    "set study": ("Type", "Environment"), "environment study": ("Type", "Environment"),
    "environment art": ("Type", "Environment"), "location design": ("Type", "Environment"),
    "prop design": ("Type", "Prop"), "prop art": ("Type", "Prop"), "prop study": ("Type", "Prop"),
    "vehicle design": ("Type", "Vehicle"), "creature design": ("Type", "Creature"), "creature study": ("Type", "Creature"),
    "graphic design": ("Type", "Graphic design / Typography"), "graphic": ("Type", "Graphic design / Typography"),
    "lighting study": ("Stage", "Color key"), "color study": ("Stage", "Color key"), "colour study": ("Stage", "Color key"),
    "spot color study": ("Stage", "Color key"), "color key": ("Stage", "Color key"), "colour key": ("Stage", "Color key"),
    "final color key": ("Stage", "Color key"), "lighting key": ("Stage", "Color key"), "lighting": ("Stage", "Color key"),
    "keyframe": ("Type", "Keyframe"), "key frame": ("Type", "Keyframe"),
    "sketch": ("Stage", "Sketch"), "rough": ("Stage", "Sketch"), "thumbnail": ("Stage", "Thumbnail sketch"),
    "thumbnail sketch": ("Stage", "Thumbnail sketch"), "value study": ("Stage", "Value study"),
    "sculpt": ("Medium", "Sculpture"), "sculpture": ("Medium", "Sculpture"), "maquette": ("Medium", "Sculpture"),
    "digital painting": ("Medium", "Digital"), "photography": ("Medium", "Photography"),
    "layout": None, "shading art": None, "shading": None, "painting": None, "illustration": None,
    "matte painting": None, "model": None, "modeling": None, "texture": None, "art direction": None,
    "production design": None, "design": None, "final color": None, "color": None, "animation": None,
    "exploration": None, "study": None, "art": None, "pencil": ("Medium", "Pencil"), "modelling": None,
    "texturing": None, "drawover": None, "animation drawover": None,
}


def _plural(role: str) -> str:
    last = role.rsplit(" ", 1)[-1]
    if last.endswith("y") and not last.endswith(("ey", "ay", "oy")):
        return role[:-1] + "ies"
    return role + ("es" if last.endswith(("sh", "ch", "s")) else "s")


ROLES: dict[str, tuple[str, str] | None] = {**{_plural(k): v for k, v in _ROLE_BASE.items()}, **_ROLE_BASE}
ROLES.pop("arts", None)
_ROLES_ALT = "|".join(sorted((re.escape(r) for r in ROLES), key=len, reverse=True))
_ROLE_RE = re.compile(r"^(" + _ROLES_ALT + r")\b\s*", re.IGNORECASE)
_ROLE_IN = re.compile(r"\b(" + _ROLES_ALT + r")\b\s*", re.IGNORECASE)
ROLE_WORDS = {w for r in ROLES for w in r.split()}  # no name opens with one ("Sculpt Greg Dystrand")

# position and scope hints: "(top)", "(above and opposite)", "This spread:", "Top row:", "Below:"
_HINT_WORD = (r"(?:this|top|bottom|middle|center|centre|left|right|above|below|opposite|facing|previous|following|"
              r"inset|background|foreground|spread|page|row|column|and|far|upper|lower)")
_HINT_RE = re.compile(r"^\(\s*([a-z ,&/]+?)\s*\)\s*", re.IGNORECASE)
_HINT_COLON = re.compile(r"^(" + _HINT_WORD + r"(?:[ ,&/]+" + _HINT_WORD + r")*)\s*"
                         r"(\(\s*(?:except|unless|other than)[^)]*\))?\s*:\s*", re.IGNORECASE)
# "Back Cover:", "Half-Title Page:", "Next Page:": a credits page naming pictures printed elsewhere
_ELSEWHERE = re.compile(r"^((?:front |back )?cover|half[- ]?title(?: page)?|title page|end ?papers?|jacket|frontispiece|"
                        r"(?:next|following|previous|preceding) page|pages? \d{1,3}(?:\s*[-–]\s*\d{1,3})?)\s*:\s*",
                        re.IGNORECASE)
_TAIL_HINT = re.compile(r"\s*\(\s*([a-z ,&/]+?)\s*\)\s*$", re.IGNORECASE)
HINTS = ("top", "bottom", "left", "right", "center", "centre", "middle", "above", "below", "opposite", "facing",
         "this page", "this spread", "row", "previous", "following", "inset", "background", "foreground")

# "Art by Name": only these roles credit the artist of the picture (not "Foreword by", "Designed by")
BY_ROLES = {"art", "artwork", "illustration", "illustrations", "illustrated", "painting", "paintings", "painted",
            "drawing", "drawings", "drawn", "sketch", "sketches", "concept art", "pencils", "inks", "colors", "colours",
            "sculpture", "sculpted", "model", "storyboard", "storyboards", "artwork and design"}
_BY_RE = re.compile(r"^(?P<role>[^\W\d_][\w ]{1,30}?)\s+by\s+(?P<names>.+)$", re.IGNORECASE)

PLACES = {"los", "las", "san", "santa", "st", "saint", "fort", "port", "mount", "lake", "new"}
# roles too common in titles to follow a subject ("The Art of ...", "Character Study" is fine)
GENERIC = {"art", "study", "studies", "design", "designs", "color", "colors", "exploration", "explorations", "model",
           "models", "painting", "paintings", "illustration", "illustrations", "animation", "texture", "textures",
           "sketch", "sketches", "graphic", "graphics", "rough", "roughs"}
_PARTICLES = {"de", "da", "del", "della", "der", "den", "van", "von", "la", "le", "di", "du", "y", "bin", "al", "el",
              "dos", "das", "ter", "ten", "zu", "af"}
# words that never stand in a person's name here: role and layout words, small words, places that lend pictures
NOT_NAME = {
    "the", "and", "of", "at", "a", "an", "to", "in", "on", "for", "by", "with", "from", "is", "are", "was", "be",
    "art", "arts", "story", "team", "concept", "final", "page", "pages", "chapter", "figure", "studies", "study",
    "key", "keys", "thumbnails", "thumbnail", "sketches", "sketch", "explorations", "exploration", "design",
    "designs", "color", "colour", "colors", "lighting", "layout", "storyboard", "storyboards", "graphics", "graphic",
    "zoo", "museum", "studio", "studios", "gallery", "aquarium", "foundation", "university", "archive", "archives",
    "library", "inc", "ltd", "llc", "company", "corporation", "entertainment", "pictures", "productions", "delivered",
    "later", "date", "spread", "row", "top", "bottom", "left", "right", "above", "below", "opposite", "this",
    "courtesy", "collection", "photo", "photography", "illustration", "painting", "cover", "title", "version",
    "early", "sheet", "model", "models", "script", "scripts", "set", "prop", "props", "character", "characters",
    "environment", "environments", "vehicle", "vehicles", "creature", "creatures", "style", "guide", "sequence",
    "scene", "shot", "test", "tests", "copyright", "rights", "reserved", "disney", "pixar",
}
_WORD = re.compile(r"[^\W\d_][\w'’\-.]*")
_INITIALS = re.compile(r"(?:[^\W\d_]\.)+[^\W\d_]?\.?")
_SPLIT_NAMES = re.compile(r"\s*(?:,\s*(?:and|&)\s+|,\s*|\s+and\s+|\s*&\s*)\s*")
_PFIG = re.compile(r"\s*\(\s*\d{1,3}(?:\s*[,&]\s*\d{1,3})*\s*\)")  # "Vicky Niemar (1, 3)"
_FIG_SEG = re.compile(r"([^\d();,]+?)\s*\(?\s*(\d{1,3}(?:\s*[,&]\s*\d{1,3})*)\s*\)?(?=\s|$|[,;])")
_FIGURES = re.compile(r"(?<=[^\W\d_.])\s+\d{1,3}(?:\s*[,&]\s*\d{1,3})*(?=\s|$|[,;)])")  # "Marc Holte 1, 5, 7"
_INLINE_HINT = re.compile(r"\s*\(\s*[a-z ,&/]+\s*\)", re.IGNORECASE)  # "Erik Bendel (top)"


def _medium(text: str, unknown: int = 0) -> list[str]:
    """Medium tag values of a medium phrase ("ik and pencl on paper" -> Ink, Pencil); []
    when more than ``unknown`` words are not medium words (the phrase is not a medium)."""
    out: list[str] = []
    bad = 0
    words = re.findall(r"[a-zA-Z0-9]+", text.lower())
    if not words:
        return []
    for w in words:
        if len(w) == 1 and w.isalpha():
            continue  # a word OCR broke ("pencil n paper")
        key = w if w in MEDIA else None
        if key is None and len(w) >= 2:
            close = difflib.get_close_matches(w, _MEDIUM_WORDS, n=1, cutoff=0.75)
            key = close[0] if close else None
        if key is None:
            bad += 1
            if bad > unknown:
                return []
            continue
        if MEDIA[key] and MEDIA[key] not in out:
            out.append(MEDIA[key])
    return out


def _name_word(w: str, first: bool) -> bool:
    if w.lower() in _PARTICLES:
        return not first
    if first and w.lower().rstrip(".") in PLACES:
        return False  # "Los Arcanes Zoo" (read "Los Arcnes Zo"), "Port Arden Zoo": a place lent the photo
    if first and w.lower() in ROLE_WORDS:
        return False
    if first and len(w) == 1:
        return False  # "O Tidewaterbay": a name opens with a word or an initial with its dot
    if w.strip(".,").lower() in NOT_NAME:
        return False
    if _INITIALS.fullmatch(w):
        return w[0].isupper()
    return bool(_WORD.fullmatch(w)) and w[0].isupper()  # any script's capital: Ş, İ, Ł, Ž ...


def names_of(text: str) -> list[str]:
    """Personal names in ``text`` ("Ben Ashworth, Cole Marsh, and Nela Vida Orbelian";
    figure numbers "Marc Holte 1, 5, 7 Petra Lohn 3" and "(top)" hints are dropped), or []
    when any part is not a person's name."""
    if re.search(r"(?:[,&]|\band)\s*$", text):
        return []  # "Duy Tranh &": the list goes on in the next line
    text = _INLINE_HINT.sub("", text)
    text = _FIGURES.sub(",", _PFIG.sub(",", text)).strip(" .;:-—–,")
    if not text or len(text) > 200 or any(ch.isdigit() for ch in text):
        return []
    out = []
    for part in _SPLIT_NAMES.split(text):
        words = part.strip(" .,").split()
        if not words:
            continue
        if not 2 <= len(words) <= 5 or not all(_name_word(w, i == 0) for i, w in enumerate(words)):
            return []
        out.append(_case(" ".join(words)))
    return out


def _case(name: str) -> str:
    """A name in capitals as a name ("ANTAL VERES" -> "Antal Veres"; initials stay)."""
    if not name.isupper():
        return name
    return " ".join(w if _INITIALS.fullmatch(w) else w[:1] + w[1:].lower() for w in name.split())


def hint_of(text: str) -> tuple[str | None, str]:
    """A leading position hint and the rest: "(top) Storyboard X" -> ("top", "Storyboard X"),
    "This spread: X / digital" -> ("this spread", "X / digital")."""
    t = text.strip()
    for rx in (_HINT_RE, _HINT_COLON):
        m = rx.match(t)
        if m and any(h in m.group(1).lower() for h in HINTS):
            h = " ".join(m.group(1).lower().split())
            if rx is _HINT_COLON and m.group(2):
                h += " except"  # "This spread (except where noted):" the pictures without their own credit
            return h, t[m.end():]
    m = _ELSEWHERE.match(t)
    if m:
        w = m.group(1).lower()
        h = "following" if w.startswith(("next", "following")) else "previous" if w.startswith("prev") else "elsewhere"
        return h, t[m.end():]
    return None, t


def _piece_hint(piece: str) -> tuple[str | None, str]:
    """A position hint at the start or end of one name of a list: "(left) Soora Kwan",
    "Erik Bendel (top)"."""
    m = _HINT_RE.match(piece)
    if m and any(h in m.group(1).lower() for h in HINTS):
        return " ".join(m.group(1).lower().split()), piece[m.end():]
    m = _TAIL_HINT.search(piece)
    if m and any(h in m.group(1).lower() for h in HINTS):
        return " ".join(m.group(1).lower().split()), piece[:m.start()]
    return None, piece


def figures_of(text: str, names: list[str]) -> dict[str, list[int]]:
    """Figure numbers per name: "Marc Holte 1, 5, 7 Petra Lohn 3" -> {"Marc Holte": [1, 5, 7], ...}."""
    out: dict[str, list[int]] = {}
    for m in _FIG_SEG.finditer(text):
        seg = re.sub(r"[^\w]", "", m.group(1).lower())
        nums = [int(x) for x in re.findall(r"\d+", m.group(2))]
        for name in names:
            if name not in out and seg.endswith(re.sub(r"[^\w]", "", name.lower())):
                out[name] = nums
    return out


def parse(text: str) -> list[dict[str, Any]]:
    """The credits in one caption: [{"names", "role", "tags": [(facet, value)], "medium",
    "hint", "subject"?}]. [] when the caption is not a credit. Parts split by ";" each
    carry their own hint; one part that is no credit makes the caption none."""
    t = " ".join(text.replace("／", "/").split())
    hint, t = hint_of(t)
    out: list[dict[str, Any]] = []
    parts = [p for p in re.split(r"\s*;\s*", t) if p.strip()]
    for k, part in enumerate(parts):
        h = hint
        if k:
            h2, part = hint_of(part)
            h = h2 or hint
        got = _one(part, h)
        if not got:
            return []
        out += got
    return out


def _one(t: str, hint: str | None) -> list[dict[str, Any]]:
    if "/" in t:  # Name, Name and Name / medium
        left, _, right = t.partition("/")
        subject = None
        if ":" in left:  # "Pattern: Name / digital"
            subject, _, left = left.rpartition(":")
        names, words = names_of(left), right.split()
        media = _medium(right, unknown=1)  # one word OCR broke: "ink and pencil oon paper"
        ok = bool(media) or not words
        if names and not ok and len(words) <= 4 and all(w.isalpha() for w in words):
            media = _medium(right, unknown=4)  # "Rory Lindal / animation drawover": the media words known
            ok = bool(media) or right.islower()
        if names and ok:
            c: dict[str, Any] = {"names": names, "role": None, "tags": [("Medium", v) for v in media], "medium": media,
                                 "hint": hint}
            if subject and subject.strip():
                c["subject"] = subject.strip()
            return [c]
        return []
    by = _by(t, hint)  # "Art by Name" before "Art Name"
    if by:
        return by
    if _ROLE_RE.match(t):
        return _roles(t, hint)
    for m in _ROLE_IN.finditer(t):  # "Otto Color Study Bryn Amadire": a subject, then the credit
        if m.start() == 0 or len(t[:m.start()].split()) > 5 or m.group(1).lower() in GENERIC:
            continue  # "THE ART O TIDEWATERBAY": a bare "Art" after a subject is a title, not a credit
        rest = _roles(t[m.start():], hint)
        if rest:
            for c in rest:
                c["subject"] = t[:m.start()].strip(" ,:-—–")
            return rest
    return []


def _roles(t: str, hint: str | None) -> list[dict[str, Any]]:
    """``Role Name, Name and Name, Role Name ...``: a role opens a credit, names follow."""
    out: list[dict[str, Any]] = []
    raw = t
    t = _FIGURES.sub(",", _PFIG.sub(",", t))
    for piece in [p for p in re.split(r"\s*,\s*", t) if p.strip()]:
        piece = re.sub(r"^(?:and|&)\s+", "", piece.strip())
        ph, piece = _piece_hint(piece)
        r = _ROLE_RE.match(piece)
        if r and not names_of(piece):
            roles, rest = [], piece
            while r:  # "Storyboard Thumbnails Will Dresing": roles in a row
                roles.append(r.group(1).lower())
                rest = rest[r.end():]
                r = _ROLE_RE.match(rest)
            ph2, rest = _piece_hint(rest)  # "Color Studies (left) Soora Kwan"
            names = names_of(rest)
            if not names:
                return []
            tags = list(dict.fromkeys(t2 for t2 in (ROLES.get(x) for x in roles) if t2))
            out.append({"names": names, "role": " ".join(roles), "tags": tags, "medium": [], "hint": ph2 or ph or hint})
            continue
        names = names_of(piece)
        if not names or not out:
            return []
        if ph and ph != out[-1]["hint"]:  # "..., (center and right) Rhona Lin": the same role, another picture
            out.append({**out[-1], "names": names, "tags": list(out[-1]["tags"]), "medium": [], "hint": ph})
            continue
        out[-1]["names"] += [n for n in names if n not in out[-1]["names"]]
    for c in out:
        figs = figures_of(raw, c["names"])
        if figs:
            c["figures"] = figs
    return out


def _by(t: str, hint: str | None) -> list[dict[str, Any]]:
    """``Art by Name``, ``Illustration by Name and Name`` (art roles only)."""
    b = _BY_RE.match(t)
    if b and b.group("role").lower() in BY_ROLES:
        names = names_of(b.group("names"))
        if names:
            return [{"names": names, "role": b.group("role").lower(), "tags": [], "medium": [], "hint": hint}]
    return []


def _is_medium_line(text: str) -> bool:
    return bool(_medium(text, unknown=1)) and "/" not in text and not names_of(text)


def blocks(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Captions of a page: lines (text, box x y w h as page fractions) grouped into blocks.

    A line joins the block just above it (in the same column: overlapping across, close
    below, a similar size) unless it is a caption of its own (it parses as a credit or opens
    with a hint or a role). A line of medium words only ("and pencil on paper") continues
    the credit above it."""
    rows = sorted((ln for ln in lines if ln["text"].strip()), key=lambda ln: (round(ln["box"][1], 3), ln["box"][0]))
    out: list[dict[str, Any]] = []
    for ln in rows:
        x, y, w, h = ln["box"]
        text = ln["text"].strip()
        alone = bool(parse(text)) or hint_of(text)[0] is not None or bool(_ROLE_RE.match(text))
        best, best_gap = None, None
        for blk in out:
            px, py, pw, ph = blk["box"]
            gap = y - (py + ph)
            lh = blk["line_h"]
            if not -0.5 * min(h, lh) <= gap <= 0.9 * max(h, lh):
                continue
            if min(x + w, px + pw) - max(x, px) <= 0 or not 0.6 <= h / max(lh, 1e-6) <= 1.6:
                continue
            if blk["closed"] and not (blk["slash"] and _is_medium_line(text)):
                continue
            if alone:
                continue
            if best_gap is None or gap < best_gap:
                best, best_gap = blk, gap
        if best is not None:
            px, py, pw, ph = best["box"]
            best["text"] += " " + text
            nx, ny = min(px, x), min(py, y)
            best["box"] = [nx, ny, max(px + pw, x + w) - nx, max(py + ph, y + h) - ny]
            best["line_h"] = h
            best["closed"] = best["closed"] and not best["slash"]
            continue
        out.append({"text": text, "box": list(ln["box"]), "line_h": h, "closed": bool(parse(text)), "slash": "/" in text})
    out.sort(key=lambda b: (round(b["box"][1], 3), b["box"][0]))
    for b in out:
        b["text"] = re.sub(r"(\w)- (\w)", r"\1\2", b["text"])  # words hyphenated over two lines
        b["credits"] = parse(b["text"])
        for k in ("closed", "slash", "line_h"):
            b.pop(k)
    return out


def heads(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Heading candidates of a page: short lines (1-6 words, mostly letters) that are much
    larger than the page's other lines, or that sit in the top or bottom 7 % of the page."""
    sizes = sorted(float(ln.get("size") or ln["box"][3]) for ln in lines if ln["text"].strip())
    body = sizes[len(sizes) // 2] if sizes else 0.0
    out = []
    for ln in lines:
        t = " ".join(ln["text"].split()).strip(" |·•.-—–")
        words = t.split()
        letters = sum(ch.isalpha() for ch in t)
        if not 1 <= len(words) <= 6 or letters < 3 or letters < 0.7 * len(t.replace(" ", "")):
            continue
        if parse(t) or "/" in t:
            continue
        size = float(ln.get("size") or ln["box"][3])
        if size <= 0:
            continue  # a degenerate (zero-height) line
        y = ln["box"][1]
        band = "top" if y < 0.07 else "bottom" if y + ln["box"][3] > 0.93 else None
        ratio = size / body if body > 0 else 1.0
        if band or (len(sizes) >= 3 and ratio >= 1.6):
            out.append({"text": t, "band": band, "ratio": round(ratio, 2), "y": round(y, 3), "h": size,
                        "x": ln["box"][0], "w": ln["box"][2], "bottom": y + ln["box"][3]})
    out.sort(key=lambda h: h["y"])
    merged: list[dict[str, Any]] = []
    for h in out:  # a head set on two lines ("RAINY" over "EVENING") is one head
        m = merged[-1] if merged else None
        if m is not None and m["band"] == h["band"] and 0.7 <= h["h"] / m["h"] <= 1.4 \
                and h["y"] - m["bottom"] <= 0.8 * m["h"] and min(m["x"] + m["w"], h["x"] + h["w"]) > max(m["x"], h["x"]) \
                and len((m["text"] + " " + h["text"]).split()) <= 6:
            m["text"] += " " + h["text"]
            m["bottom"] = h["bottom"]
            continue
        merged.append(h)
    return [{"text": h["text"], "band": h["band"], "ratio": h["ratio"], "y": h["y"]} for h in merged]


def section_name(t: str) -> str:
    """A running head as a section name: "Chapter 4 CREATURES" -> "CREATURES" (OCR spellings
    of chapter, "Choptor", too); "" when only the chapter number is left."""
    m = re.match(r"^\s*([A-Za-z]{3,8})\s*(\d+|[ivxlIVXL]+\b|[sSoOlIzZ]\b)[\s.:\-—–]*(.*)$", t)
    if m and difflib.SequenceMatcher(None, m.group(1).lower(), "chapter").ratio() >= 0.45 \
            or m and m.group(1).lower() in ("part", "section"):
        return m.group(3).strip()  # the chapter word needs its number: "Characters" stays
    return t.strip()


def _key(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", t.lower())


def _close(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def sections(pages: list[tuple[int, list[dict[str, Any]]]], title: str = "", big: bool = True) -> dict[int, str]:
    """Section name per page number, from the pages' heading candidates (in page order).

    Running heads/feet that change along the book name its sections ("CHARACTERS" in the
    foot of every page of that chapter, "Chapter 4 CREATURES"); spellings that differ a
    little (OCR) count as one. A running text that runs through more than 60 % of the book
    or looks like its title, or is on fewer than 3 pages, is not one. Without running
    heads, and only when ``big`` (sizes from a text layer, not OCR boxes), large headings
    (twice the page's text size) open a section that lasts until the next one; front and
    back matter (Foreword, Introduction, Acknowledgments ...) names only its own page, and a
    heading whose run would cover more than 60 % of the book names nothing."""
    keys: list[str] = []  # one key per spelling group, first seen first
    show: dict[str, Counter[str]] = {}
    where: dict[str, list[int]] = {}

    def group(text: str) -> str | None:
        name = section_name(text)
        k = _key(name)
        if len(k) < 3:
            return None
        for g in keys:
            if g == k or _close(g, k):
                show[g][name] += 1
                return g
        keys.append(k)
        show[k] = Counter({name: 1})
        return k

    found: list[tuple[int, list[str]]] = []
    bands: dict[str, Counter[str]] = {}
    for n, hs in pages:
        gs = []
        for h in hs:
            g = group(h["text"]) if h["band"] else None
            if g:
                gs.append(g)
                bands.setdefault(g, Counter())[h["band"]] += 1
        for g in set(gs):
            where.setdefault(g, []).append(n)
        found.append((n, gs))
    first, last = (pages[0][0], pages[-1][0]) if pages else (0, 0)
    book_span = max(1, last - first + 1)
    tk = _key(title)
    titled = re.sub(r"^(the)?artof(the)?", "", tk)

    def is_title(g: str) -> bool:
        return bool(tk) and (_close(g, tk) or g.startswith("theartof") or g.startswith("artof") or
                             (len(titled) >= 4 and titled in g))

    running = {g for g, ns in where.items() if len(ns) >= 3 and max(ns) - min(ns) + 1 <= 0.6 * book_span
               and not is_title(g)}
    cover: Counter[str] = Counter()
    for g in running:  # the band that names chapters (the other may hold page titles)
        cover[bands[g].most_common(1)[0][0]] += len(where[g])
    if cover:
        band = cover.most_common(1)[0][0]
        running = {g for g in running if bands[g].most_common(1)[0][0] == band}
    if len(running) < 2:
        running = set()  # one running text is no chapter structure
    out: dict[int, str] = {}
    current = None
    if running:
        for n, gs in found:
            hit = [g for g in gs if g in running]
            if hit:
                current = show[hit[0]].most_common(1)[0][0]
            if current:
                out[n] = _title(current)
        return out
    if not big:
        return out
    opens: list[tuple[int, str]] = []
    for n, hs in pages:
        heads_ = [h for h in hs if h["ratio"] >= 2.0 and not h["band"] and len(_key(h["text"])) >= 3
                  and _WORDS.match(h["text"]) and not is_title(_key(h["text"]))]
        if heads_:
            opens.append((n, max(heads_, key=lambda h: h["ratio"])["text"]))
    numbers = [n for n, _ in pages]
    for k, (n, text) in enumerate(opens):
        if _key(text) in MATTER:  # front and back matter: its own page only
            out[n] = _title(text)
            continue
        end = opens[k + 1][0] if k + 1 < len(opens) else last + 1
        run = [m for m in numbers if n <= m < end]
        if len(run) > 0.6 * book_span:
            continue  # a heading that would name most of the book names no part of it
        for m in run:
            out[m] = _title(text)
    return out


def is_head(text: str, section: str | None, title: str) -> bool:
    """Is a caption block only the page's running head: its section ("Chapter 2 Rivers"
    in the Rivers chapter) or the book's title?"""
    k = _key(section_name(text))
    if not k:
        return bool(re.match(r"^\s*[A-Za-z]{3,8}\s*\d+\s*$", text))  # "Chapter 3" alone
    if section and (k == _key(section) or _close(k, _key(section))):
        return True
    tk = _key(title)
    return bool(tk) and (_close(k, tk) or k in ("theartof", "artof"))


MATTER = {"foreword", "preface", "introduction", "contents", "tableofcontents", "acknowledgments",
          "acknowledgements", "abouttheauthor", "abouttheauthors", "afterword", "index", "credits", "dedication",
          "bibliography", "notes", "copyright", "colophon"}
_WORDS = re.compile(r"^[^\W\d_][\w'’\-&,:. ]*$")  # a heading is words, not "6 vururos(l bumed)"
_SMALL = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with"}


def _title(t: str) -> str:
    """Heads in capitals or in lower case are shown in title case ("NO MAN’S LAND" -> "No Man’s Land")."""
    if not (t.isupper() or t.islower()):
        return t
    words = t.lower().split()
    return " ".join(w if i and w in _SMALL else w[:1].upper() + w[1:] for i, w in enumerate(words))
