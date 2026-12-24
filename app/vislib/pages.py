"""Book pages: list a book's pages and produce a page's image.

A page is never copied to disk as an original. Its image comes from the book on demand:

- PDF: when the page is one upright JPEG (grey or RGB, no mask) covering the page, with
  no visible text or vector drawing on top, the embedded JPEG bytes are served as they
  are (no re-encode). Every other page is rendered with MuPDF at its native resolution
  (the largest image's pixels per point), long side 1200..3000 px, 2000 px for pages
  without pictures, and the JPEG is kept in ``data/cache/pages`` (size-capped, oldest
  first out). JPEG 2000 and CMYK images are rendered too: browsers cannot show them.
- CBZ / CBR / EPUB: the pages are the image files, in reading order (EPUB: spine order;
  archives: natural name order). Browser formats are served as they are; others are
  converted to JPEG. Images under 200 px on the short side (icons, ornaments) are not pages.
  CBR (RAR) archives are read with Windows' own tar.exe (libarchive).
- AZW3: no pages (Calibre is not installed); the book carries a clear note.

MuPDF is not thread-safe: every call into it holds ``_MUPDF``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import posixpath
import re
import subprocess
import threading
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree

import numpy as np
import pymupdf
from PIL import Image, ImageOps

from . import config, layout, paths
from .importers import books
from .importers.base import IMAGE_EXT

PAGE_MAX = 3000  # long side of a rendered page, px
RENDER_MIN = 1200
NO_PICTURE_LONG = 2000  # pages with only text and vector art
COVER = 0.97  # a single image this much of the page (and not much larger) is the page
OVERSHOOT = 0.02  # an image may reach this far past each page edge (bleed) and still be the page
MIN_SIDE = 200  # images in archives / EPUBs smaller than this on the short side are not pages
TEXT_MAX = 20_000  # characters of page text kept per page
JPEG_QUALITY = 90
BROWSER_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "GIF": "image/gif"}
NOTE_AZW3 = "Kindle (AZW3) book: its pages cannot be shown (this needs Calibre, which is not installed)."
NOTE_NO_PAGES = "No page images were found in this book."

_MUPDF = threading.RLock()
_NATURAL = re.compile(r"(\d+)")
_IMG_REF = re.compile(r"<(?:img|image)\b[^>]*?\s(?:src|xlink:href|href)\s*=\s*[\"']([^\"']+)[\"']", re.I | re.S)
_TAGS = re.compile(r"<(script|style)\b.*?</\1\s*>|<[^>]+>", re.I | re.S)


class PageError(Exception):
    """A page that cannot be produced. The text never holds a path."""


@dataclass
class PageRef:
    """Everything needed to produce one page's image (no database access)."""

    book_path: str  # absolute, long-path form; resolved at call time, never stored
    fmt: str  # PDF | EPUB | CBZ | CBR
    loc: dict[str, Any]  # {"index": i} (PDF) or {"member": name} (archives, EPUB)
    render: int  # long side to render a PDF page at
    passthrough: bool
    cache_key: str  # "<book item id>-<sha prefix>/<page no>-<location hash>[-r<box>]"
    clip: tuple[float, float, float, float] | None = None  # a region: x, y, w, h as fractions of the page


@dataclass
class SpreadRef:
    """Two facing pages shown side by side as one picture: both halves scaled to
    the same height (``height`` px at full size, ``width`` px wide together)."""

    left: PageRef
    right: PageRef
    widths: tuple[int, int]  # each half's width at ``height``
    height: int
    cache_key: str
    clip: tuple[float, float, float, float] | None = None  # a region of the spread

    @property
    def fmt(self) -> str:
        return self.left.fmt

    @property
    def passthrough(self) -> bool:
        return False

    @property
    def render(self) -> int:  # long side of the cached render
        return min(SPREAD_MAX, max(sum(self.widths), self.height))


SPREAD_MAX = 6000  # long side of a stitched spread served to the viewer, px


def natural_key(name: str) -> list[Any]:
    return [int(t) if t.isdigit() else t.casefold() for t in _NATURAL.split(name)]


def book_format(path: Path, ext_format: str) -> str:
    """CBZ and CBR are judged by their content (misnamed archives are common)."""
    if ext_format in ("CBZ", "CBR"):
        kind = books._container(path)  # noqa: SLF001 - one shared rule for the importer and the pages
        return {"zip": "CBZ", "rar": "CBR"}.get(kind, ext_format)
    return ext_format


_FOLIO = re.compile(r"^\d{1,4}$")


def clean_text(text: str) -> str:
    """Whitespace tidied; lines that are only a page number (folios) dropped."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out = "\n".join(line for line in lines if line and not _FOLIO.match(line))
    return out[:TEXT_MAX]


# ------------------------------------------------------------------ PDF

@contextmanager
def _pdf(path: str) -> Iterator[Any]:
    with _MUPDF, books._doc(Path(path), "pdf") as doc:  # noqa: SLF001 - same safe opener as the importer
        yield doc


def _drawn_xref(page: Any, im: dict[str, Any]) -> int:
    """The xref of the one image drawn on the page: among the page's own images (not inside
    a form), the only one of that pixel size, and a JPEG whose resource name the page's
    content actually paints (``/Name Do``): shared or inherited resources often list images
    of other pages. ``get_image_info(xrefs=True)`` would find it by decoding every image
    for a digest, which took 13 s a page on a real book (JPEG 2000 scans); 0 when unsure."""
    same = [x for x in page.get_images(full=True) if (int(x[2]), int(x[3])) == (im["width"], im["height"])]
    if len({int(x[0]) for x in same}) != 1:
        return 0
    x = same[0]
    if x[8] != "DCTDecode" or x[1] or x[9] or not x[7]:
        return 0  # not a plain JPEG, has a soft mask, or painted from inside a form
    content = page.read_contents()
    return int(x[0]) if re.search(rb"/" + re.escape(str(x[7]).encode("latin-1")) + rb"\s+Do\b", content) else 0


def _single_jpeg(doc: Any, page: Any, info: list[dict[str, Any]]) -> int:
    """The xref of the page's picture when the page is exactly one upright JPEG that a
    browser shows correctly, else 0."""
    if page.rotation or len(info) != 1:
        return 0
    im = info[0]
    if im.get("colorspace") not in (1, 3) or im.get("bpc", 8) != 8:
        return 0
    a, b, c, d = im["transform"][:4]
    if abs(b) > 1e-3 or abs(c) > 1e-3 or a <= 0 or d <= 0:
        return 0  # rotated, skewed or mirrored
    r = page.rect
    x0, y0, x1, y1 = im["bbox"]
    ox, oy = r.width * OVERSHOOT, r.height * OVERSHOOT
    if x0 < r.x0 - ox or y0 < r.y0 - oy or x1 > r.x1 + ox or y1 > r.y1 + oy:
        return 0  # much larger than the page: the page shows only part of it
    cover = (max(0.0, min(x1, r.x1) - max(x0, r.x0)) * max(0.0, min(y1, r.y1) - max(y0, r.y0))) / (r.width * r.height)
    if cover < COVER:
        return 0
    xref = _drawn_xref(page, im)
    if not xref:
        return 0
    filt = doc.xref_get_key(xref, "Filter")[1].replace("[", "").replace("]", "").split()
    if filt != ["/DCTDecode"]:
        return 0  # e.g. Flate over DCT: not plain JPEG bytes
    for key in ("SMask", "Mask", "Decode"):
        if doc.xref_get_key(xref, key)[0] != "null":
            return 0
    if page.get_cdrawings():
        return 0  # lines, frames or shapes drawn over the picture
    # text in render mode 3 is invisible (an OCR layer over a scan): it does not count
    if any(s.get("type") != 3 and s.get("opacity", 1) > 0 for s in page.get_texttrace()):
        return 0
    return xref


def _render_long(page: Any, info: list[dict[str, Any]]) -> int:
    r = page.rect
    long_pt = max(r.width, r.height)
    area = r.width * r.height
    scales = [im["width"] / max(im["bbox"][2] - im["bbox"][0], 1e-6) for im in info
              if (im["bbox"][2] - im["bbox"][0]) * (im["bbox"][3] - im["bbox"][1]) >= 0.05 * area]
    if not scales:
        return min(PAGE_MAX, NO_PICTURE_LONG)
    return int(min(PAGE_MAX, max(RENDER_MIN, round(long_pt * max(scales)))))


def _scaled(w: float, h: float, long_side: int) -> tuple[int, int]:
    z = long_side / max(w, h)
    return max(1, round(w * z)), max(1, round(h * z))


def _pdf_pages(path: str) -> list[dict[str, Any]]:
    out = []
    with _pdf(path) as doc:
        if doc.needs_pass:
            raise PageError("password-protected: its pages cannot be read")
        for i in range(doc.page_count):
            page = doc.load_page(i)
            try:
                info = page.get_image_info()  # no xrefs: see _drawn_xref
                single = _single_jpeg(doc, page, info)
                long_side = max(info[0]["width"], info[0]["height"]) if single else _render_long(page, info)
            except Exception:  # noqa: BLE001 - one damaged image (e.g. a broken JPX): MuPDF still draws the page
                single, long_side = False, _fallback_long(page)
            if single:
                w, h = info[0]["width"], info[0]["height"]
            else:
                w, h = _scaled(page.rect.width, page.rect.height, long_side)
            try:
                text = clean_text(page.get_text())
            except Exception:  # noqa: BLE001 - a damaged text layer only costs the page's text
                text = ""
            try:
                found = layout.facts(page, page.get_image_info())
            except Exception:  # noqa: BLE001 - unreadable placement (a broken image): judged as a picture page
                found = None  # flattened, never hidden
            loc = {"index": i, "xref": single} if single else {"index": i}
            out.append({"loc": loc, "w": int(w), "h": int(h), "render": long_side, "pass": bool(single),
                        "text": text, "facts": found})
    return out


def _fallback_long(page: Any) -> int:
    """Native size from the image list alone (when the image placement cannot be read)."""
    try:
        sizes = [max(int(im[2]), int(im[3])) for im in page.get_images(full=True)]
    except Exception:  # noqa: BLE001
        sizes = []
    return int(min(PAGE_MAX, max(RENDER_MIN, max(sizes)))) if sizes else min(PAGE_MAX, NO_PICTURE_LONG)


def _pdf_bytes(ref: PageRef, long_side: int | None = None) -> tuple[bytes, str]:
    with _pdf(ref.book_path) as doc:
        i = int(ref.loc["index"])
        if not 0 <= i < doc.page_count:
            raise PageError("the page is no longer in the book")
        page = doc.load_page(i)
        if ref.passthrough and long_side is None and ref.clip is None:
            xref = int(ref.loc.get("xref") or 0)
            try:  # the xref must still be one of this page's images (the book may have changed)
                ok = xref > 0 and any(int(x[0]) == xref for x in page.get_images(full=True))
                img = doc.extract_image(xref) if ok else None
            except Exception:  # noqa: BLE001 - rendered below instead
                img = None
            if img and img.get("ext") == "jpeg" and _orientation(img["image"]) == 1:
                return img["image"], "image/jpeg"
        r = page.rect
        if ref.clip is not None:  # a region: the part of the page, long side as asked
            x, y, w, h = ref.clip
            area = pymupdf.Rect(r.x0 + x * r.width, r.y0 + y * r.height, r.x0 + (x + w) * r.width,
                                r.y0 + (y + h) * r.height) & r
            if area.is_empty:
                raise PageError("the region is outside its page")
            z = (long_side or ref.render) / max(area.width, area.height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), clip=area, alpha=False, colorspace=pymupdf.csRGB)
        else:
            z = (long_side or ref.render) / max(r.width, r.height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, colorspace=pymupdf.csRGB)
        return pix.tobytes("jpg", jpg_quality=JPEG_QUALITY), "image/jpeg"


# ------------------------------------------------------------------ archives and EPUB

def _tar() -> str:
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
    if not exe.is_file():
        raise PageError("RAR comic books need Windows' tar.exe (Windows 10 1803 or later); it was not found")
    return str(exe)


def _tar_pattern(name: str) -> str:
    """tar (libarchive) treats member names as patterns: backslash-escape * ? [ ] and \\."""
    return re.sub(r"([*?\[\]\\])", r"\\\1", name)


def _tar_run(how: str, book: str, *args: str, timeout: float = 120, partial: bool = False) -> bytes:
    """Run Windows' tar.exe on an archive. ``partial``: a listing that skipped unreadable entries
    (names outside the ANSI code page) still counts when it printed the others. tar turns its
    arguments into that code page too, so a library below "Łódź" would be out of reach on an
    English Windows: it runs in the book's folder and gets only the file's name."""
    folder, name = os.path.split(paths.strip_long_prefix(book))
    if len(folder) > 240:  # Windows starts no program in a folder with a longer path
        folder, name = "", book
    try:
        r = subprocess.run([_tar(), how, name, *args], capture_output=True, timeout=timeout, cwd=folder or None,  # noqa: S603
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    except subprocess.TimeoutExpired:
        raise PageError("reading the RAR archive took too long") from None
    if r.returncode != 0 and not (partial and r.stdout.strip()):
        raise PageError("the RAR archive cannot be read")
    return r.stdout


def _tar_names(path: str) -> list[str]:
    """Member names as tar.exe prints them: in the ANSI code page, so names it cannot show
    come out with '?' (or not at all); those cannot be asked for by name and are left out."""
    out = _tar_run("-tf", path, partial=True)
    try:
        text = out.decode("mbcs")
    except (LookupError, UnicodeDecodeError):  # not on Windows (tests)
        text = out.decode("utf-8", "replace")
    return [n for n in text.splitlines() if n and "?" not in n and "\ufffd" not in n]


def _image_members(names: list[str]) -> list[str]:
    keep = [n for n in names if not n.endswith("/") and Path(n).suffix.lower() in IMAGE_EXT
            and not any(part.startswith(".") or part == "__MACOSX" for part in n.split("/"))]
    return sorted(dict.fromkeys(keep), key=natural_key)


def _orientation(data: bytes) -> int:
    """The EXIF orientation of a JPEG (1 = as stored)."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            return int(im.getexif().get(0x0112, 1) or 1)
    except Exception:  # noqa: BLE001
        return 1


DEEP_GREY = ("I;16", "I;16B", "I;16L", "I;16N", "I", "F")


def deep_grey(im: Image.Image) -> Image.Image:
    """A 16/32-bit grey picture as 8-bit RGB, scaled by its bit depth (a plain convert clips
    everything above 255 to white)."""
    a = np.asarray(im, dtype=np.float32)
    top = float(a.max()) if a.size else 0.0
    if im.mode.startswith("I;16"):
        scale = 255.0 / 65535.0  # by the bit depth, whatever the picture holds
    elif im.mode == "F":
        scale = 255.0 if top <= 1.0 else 255.0 / top  # 0..1 floats, else stretched to the brightest
    else:
        scale = 255.0 / 65535.0 if top > 255 else 1.0  # 32-bit "I": 16-bit data or 8-bit data
    return Image.fromarray(np.clip(a * scale, 0, 255).astype(np.uint8), "L").convert("RGB")


def to_rgb(im: Image.Image) -> Image.Image:
    """Any page picture as RGB for analysis and the viewer."""
    if im.mode == "RGB":
        return im
    return deep_grey(im) if im.mode in DEEP_GREY else im.convert("RGB")


def _probe(data: bytes) -> tuple[int, int, str, int] | None:
    """Width and height as shown (EXIF rotation applied), Pillow format, EXIF orientation."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            orient = int(im.getexif().get(0x0112, 1) or 1)  # any format: camera MPO and TIFF carry it too
            orient = orient if 1 <= orient <= 8 else 1
            fmt = im.format or ""
    except Exception:  # noqa: BLE001 - a damaged or unknown image is not a page
        return None
    if orient in (5, 6, 7, 8):
        w, h = h, w
    return w, h, fmt, orient


def _member_bytes(ref_fmt: str, book_path: str, member: str) -> bytes:
    if ref_fmt == "CBR":
        data = _tar_run("-xOqf", book_path, "--", _tar_pattern(member))
        if not data:
            raise PageError("the page is no longer in the book")
        return data
    with zipfile.ZipFile(book_path) as z:
        try:
            return z.read(member)
        except KeyError:
            raise PageError("the page is no longer in the book") from None


def _sequence_page(member: str, data: bytes, text: str = "") -> dict[str, Any] | None:
    """A page from an image file. It is served as it is only in a browser format and
    without an EXIF rotation (browsers would turn it, the thumbnail too, but not always alike)."""
    found = _probe(data)
    if found is None or min(found[0], found[1]) < MIN_SIDE:
        return None
    w, h, fmt, orient = found
    return {"loc": {"member": member}, "w": w, "h": h, "render": max(w, h),
            "pass": fmt in BROWSER_FORMATS and orient == 1, "text": text}


def _archive_pages(path: str, fmt: str) -> list[dict[str, Any]]:
    out = []
    if fmt == "CBR":
        for m in _image_members(_tar_names(path)):
            try:
                page = _sequence_page(m, _member_bytes("CBR", path, m))
            except PageError:
                continue  # one unreadable member costs that page only
            if page:
                out.append(page)
        return out
    with zipfile.ZipFile(path) as z:
        for m in _image_members(z.namelist()):
            page = _sequence_page(m, z.read(m))
            if page:
                out.append(page)
    return out


def _epub_order(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    """(image member, text of the documents before it) in reading order."""
    names = set(z.namelist())
    try:
        container = ElementTree.fromstring(z.read("META-INF/container.xml"))
        opf_path = next(e.get("full-path") for e in container.iter() if e.tag.endswith("rootfile"))
        opf = ElementTree.fromstring(z.read(opf_path))
    except (KeyError, StopIteration, ElementTree.ParseError):
        return []
    base = posixpath.dirname(opf_path)
    manifest = {e.get("id"): (e.get("href") or "", e.get("media-type") or "")
                for e in opf.iter() if e.tag.endswith("}item") or e.tag == "item"}
    spine = [e.get("idref") for e in opf.iter() if e.tag.endswith("itemref") or e.tag == "itemref"]
    order: list[tuple[str, str]] = []
    pending: list[str] = []
    for idref in spine:
        href, mtype = manifest.get(idref, ("", ""))
        doc = posixpath.normpath(posixpath.join(base, unquote(href))) if href else ""
        if doc not in names:
            continue
        if mtype.startswith("image/"):
            order.append((doc, "\n".join(pending)))
            pending = []
            continue
        try:
            html = z.read(doc).decode("utf-8", "replace")
        except KeyError:
            continue
        text = clean_text(unescape(_TAGS.sub(" ", html)))
        if text:
            pending.append(text)
        for src in _IMG_REF.findall(html):
            if re.match(r"^[a-z][a-z0-9+.-]*:", src, re.I):
                continue  # data: or web URLs are not files in the book
            m = posixpath.normpath(posixpath.join(posixpath.dirname(doc), unquote(src.split("#")[0])))
            if m in names:
                order.append((m, "\n".join(pending)))
                pending = []
    if pending and order:
        last, text = order[-1]
        order[-1] = (last, "\n".join([text, *pending]).strip())
    return order


def _epub_pages(path: str) -> list[dict[str, Any]]:
    out = []
    seen: set[str] = set()
    with zipfile.ZipFile(path) as z:
        order = _epub_order(z) or [(m, "") for m in _image_members(z.namelist())]
        carry = ""
        for m, text in order:
            text = "\n".join(t for t in (carry, text) if t)
            if m in seen or Path(m).suffix.lower() not in IMAGE_EXT:
                carry = text
                continue
            seen.add(m)
            page = _sequence_page(m, z.read(m), text[:TEXT_MAX])
            carry = "" if page else text  # text before a skipped image goes to the next page
            if page:
                out.append(page)
        if carry and out:  # text after the last picture belongs to the last page
            out[-1]["text"] = "\n".join(t for t in (out[-1]["text"], carry) if t)[:TEXT_MAX]
    return out


# ------------------------------------------------------------------ public

def ref_of(item: dict[str, Any], book_path: str | None) -> PageRef | SpreadRef:
    """A page item's PageRef, or a SpreadRef for a spread and its regions (``item`` holds
    the items row fields; ``book_path`` is the book's resolved original)."""
    if not book_path:
        raise PageError("the book's original file is missing")
    meta = item.get("meta")
    if meta is None:
        meta = json.loads(item["meta_json"]) if item.get("meta_json") else {}
    if "left" in meta and "right" in meta:
        return _spread_ref(item, meta, book_path)
    if "loc" not in meta or "fmt" not in meta:
        raise PageError("this page has not been read from its book yet")
    sha = str(meta.get("book_sha") or "")[:12]
    loc = dict(meta["loc"])
    clip = tuple(float(v) for v in meta["clip"]) if meta.get("clip") else None
    where = hashlib.sha1(json.dumps([loc, clip], sort_keys=True).encode("utf-8")).hexdigest()[:8]  # noqa: S324 - a cache key
    return PageRef(book_path=book_path, fmt=str(meta["fmt"]), loc=loc, render=int(meta.get("render") or 2000),
                   passthrough=bool(meta.get("pass")) and clip is None,
                   cache_key=f"{item['parent_id']}-{sha}/{item['page_no']}-{where}",
                   clip=clip)  # type: ignore[arg-type]


def _spread_ref(item: dict[str, Any], meta: dict[str, Any], book_path: str) -> SpreadRef:
    sha = str(meta.get("book_sha") or "")[:12]
    halves = []
    for side in ("left", "right"):
        h = meta[side]
        if "loc" not in h or "fmt" not in meta:
            raise PageError("this spread has not been read from its book yet")
        halves.append(PageRef(book_path=book_path, fmt=str(meta["fmt"]), loc=dict(h["loc"]),
                              render=int(h.get("render") or 2000),
                              passthrough=bool(h.get("pass")) and meta["fmt"] != "PDF",  # PDFs: the page's own frame
                              cache_key=f"{sha}/{h.get('n')}"))
    left, right = meta["left"], meta["right"]
    height = max(1, min(int(left["h"]), int(right["h"])))
    widths = (max(1, round(int(left["w"]) * height / int(left["h"]))),
              max(1, round(int(right["w"]) * height / int(right["h"]))))
    clip = tuple(float(v) for v in meta["clip"]) if meta.get("clip") else None
    where = hashlib.sha1(json.dumps([left.get("loc"), right.get("loc"), clip], sort_keys=True).encode("utf-8")).hexdigest()[:8]  # noqa: S324
    return SpreadRef(left=halves[0], right=halves[1], widths=widths, height=height,
                     cache_key=f"{item['parent_id']}-{sha}/{left.get('n')}-{right.get('n')}-{where}",
                     clip=clip)  # type: ignore[arg-type]


def _half(ref: PageRef, w: int, h: int) -> Image.Image:
    """One page of a spread, upright, RGB, exactly ``w`` x ``h``."""
    with page_image(ref, w) as raw:
        im = to_rgb(ImageOps.exif_transpose(raw) or raw)
        return im.resize((w, h), Image.Resampling.LANCZOS, reducing_gap=3.0)


def _stitch(ref: SpreadRef, scale: float) -> Image.Image:
    h = max(1, round(ref.height * scale))
    wl, wr = (max(1, round(v * scale)) for v in ref.widths)
    out = Image.new("RGB", (wl + wr, h))
    out.paste(_half(ref.left, wl, h), (0, 0))
    out.paste(_half(ref.right, wr, h), (wl, 0))
    if ref.clip is not None:
        cropped = _crop(out, ref.clip)
        out.close()
        return cropped
    return out


def _spread_scale(ref: SpreadRef, width: int | None) -> float:
    full = sum(ref.widths)
    shown = full * (ref.clip[2] if ref.clip else 1.0)
    cap = min(1.0, SPREAD_MAX / max(full, ref.height))
    return cap if width is None else min(cap, max(width, 1) / max(shown, 1.0))


def list_pages(path: str, fmt: str) -> tuple[list[dict[str, Any]], str | None]:
    """The pages of a book: ``[{loc, w, h, render, pass, text}]`` and a note for the user
    when the book has no pages."""
    if fmt == "AZW3":
        return [], NOTE_AZW3
    try:
        if fmt == "PDF":
            pages = _pdf_pages(path)
        elif fmt == "EPUB":
            pages = _epub_pages(path)
        elif fmt in ("CBZ", "CBR"):
            pages = _archive_pages(path, fmt)
        else:
            raise PageError(f"unknown book format {fmt}")
    except (books.BookError, zipfile.BadZipFile) as e:
        raise PageError(str(e) if isinstance(e, books.BookError) else "damaged archive") from None
    layout.classify(pages)  # class and regions
    for p in pages:
        p.pop("facts", None)
    return pages, None if pages else NOTE_NO_PAGES


def page_bytes(ref: PageRef | SpreadRef) -> tuple[bytes, str]:
    """The page's image for the viewer: original bytes when possible, else a cached render."""
    if isinstance(ref, SpreadRef):
        hit = _cache_get(ref)
        if hit is not None:
            return hit, "image/jpeg"
        buf = io.BytesIO()
        with _stitch(ref, _spread_scale(ref, None)) as im:
            im.save(buf, "JPEG", quality=JPEG_QUALITY)
        _cache_put(ref, buf.getvalue())
        return buf.getvalue(), "image/jpeg"
    if ref.fmt == "PDF":
        if ref.passthrough:
            return _pdf_bytes(ref)
        hit = _cache_get(ref)
        if hit is not None:
            return hit, "image/jpeg"
        data, mime = _pdf_bytes(ref)
        _cache_put(ref, data)
        return data, mime
    if not ref.passthrough or ref.clip is not None:
        hit = _cache_get(ref)
        if hit is not None:
            return hit, "image/jpeg"
    data = _member_bytes(ref.fmt, ref.book_path, str(ref.loc["member"]))
    try:
        with Image.open(io.BytesIO(data)) as im:
            mime = BROWSER_FORMATS.get(im.format or "")
            if ref.passthrough and mime and ref.clip is None:
                return data, mime
            shown = ImageOps.exif_transpose(im) or im
            if ref.clip is not None:
                shown = _crop(shown, ref.clip)
            buf = io.BytesIO()
            to_rgb(shown).save(buf, "JPEG", quality=JPEG_QUALITY)
    except Exception:  # noqa: BLE001 - Pillow errors on damaged data
        raise PageError("the page image is damaged") from None
    _cache_put(ref, buf.getvalue())
    return buf.getvalue(), "image/jpeg"


def page_image(ref: PageRef | SpreadRef, width: int) -> Image.Image:
    """A page as a Pillow image at least ``width`` px wide (if the page is that big), for
    thumbnails: PDF pages are rendered straight at that size, which is much faster."""
    if isinstance(ref, SpreadRef):
        return _stitch(ref, _spread_scale(ref, width))
    if ref.fmt == "PDF" and (not ref.passthrough or ref.clip is not None):
        with _pdf(ref.book_path) as doc:
            page = doc.load_page(int(ref.loc["index"]))
            pw, ph = page.rect.width, page.rect.height
        if ref.clip is not None:
            pw, ph = pw * ref.clip[2], ph * ref.clip[3]
        long_side = min(ref.render, max(1, round(max(pw, ph) * width / pw)))
        data, _ = _pdf_bytes(ref, long_side)
    elif ref.fmt == "PDF":
        data, _ = _pdf_bytes(ref)
    else:
        data = _member_bytes(ref.fmt, ref.book_path, str(ref.loc["member"]))
    im = Image.open(io.BytesIO(data))
    if im.format == "JPEG" and ref.clip is None:
        im.draft("RGB", (width, width))
    if ref.clip is not None and ref.fmt != "PDF":  # a region of an archive page: turned as shown, then cut
        try:
            shown = ImageOps.exif_transpose(im) or im
            return _crop(shown, ref.clip)
        finally:
            im.close()
    return im


def _crop(im: Image.Image, clip: tuple[float, float, float, float]) -> Image.Image:
    """The region ``clip`` (fractions x, y, w, h) of an archive page that is already turned
    upright; its EXIF orientation is gone, so nothing turns it again."""
    w, h = im.size
    x, y, cw, ch = clip
    box = (max(0, round(x * w)), max(0, round(y * h)), min(w, round((x + cw) * w)), min(h, round((y + ch) * h)))
    if box[2] <= box[0] or box[3] <= box[1]:
        raise PageError("the region is outside its page")
    return im.crop(box)


# ------------------------------------------------------------------ render cache (data/cache/pages)

_CACHE_LOCK = threading.Lock()
_puts = 0
TRIM_EVERY = 20


def cache_root() -> Path:
    return paths.cache_dir() / "pages"


def _cache_file(ref: PageRef | SpreadRef) -> Path:
    return cache_root() / f"{ref.cache_key}-{ref.render}.jpg"


def _cache_get(ref: PageRef | SpreadRef) -> bytes | None:
    p = _cache_file(ref)
    try:
        data = p.read_bytes()
    except OSError:
        return None
    try:
        os.utime(p)  # last use: the oldest unused renders leave first
    except OSError:
        pass
    return data


def _cache_put(ref: PageRef | SpreadRef, data: bytes) -> None:
    global _puts  # noqa: PLW0603 - a counter shared by the server's threads
    p = _cache_file(ref)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)
    except OSError:
        return  # a full disk or a locked file only costs a re-render later
    with _CACHE_LOCK:
        _puts += 1
        due = _puts % TRIM_EVERY == 1
    if due:
        trim()


def cache_cap_bytes() -> int:
    """The rendered pages share ``disk.cache_gb`` with everything else in data/cache."""
    cap = config.settings().disk.cache_gb * 1e9
    other = 0
    root = paths.cache_dir()
    pages = cache_root()
    for dirpath, _dirs, files in os.walk(root):
        if Path(dirpath) == pages or pages in Path(dirpath).parents:
            continue
        for f in files:
            try:
                other += os.stat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return int(max(cap - other, 0.5e9 if cap else 0))


def trim(cap: int | None = None) -> int:
    """Delete the least recently used renders until the folder fits; returns bytes freed.
    Only files in data/cache/pages are ever deleted."""
    root = cache_root()
    if not root.is_dir():
        return 0
    cap = cache_cap_bytes() if cap is None else cap
    files: list[tuple[float, int, Path]] = []
    total = 0
    now = time.time()
    for f in root.rglob("*"):
        try:
            st = f.stat()
        except OSError:
            continue
        if not f.is_file():
            continue
        if f.name.endswith(".tmp") and now - st.st_mtime < 600:
            continue  # being written right now
        files.append((st.st_mtime, st.st_size, f))
        total += st.st_size
    freed = 0
    if total <= cap:
        return 0
    for _m, size, f in sorted(files, key=lambda x: x[0]):
        if total - freed <= cap * 0.9:
            break
        try:
            f.unlink()
            freed += size
        except OSError:
            pass
    return freed
