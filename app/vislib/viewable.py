"""Pictures a browser cannot show, as one it can: TIFF and iPhone photos (HEIC), also
under another ending: what is in the file decides, because names and content often do not fit.

Only for looking at them: the original stays as it is ("Show in folder" leads to it, and
``/original?download=1`` gives it). The converted JPEG lies among the rendered book pages
(``data/cache/pages/view/``), so the same limit on the cache's size covers it.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from . import heic, pages, paths
from .importers.base import media_of
from .stages import media

NEEDS = (".tif", ".tiff", *heic.ENDINGS)
# how the pictures begin that every browser shows: JPEG (also a phone's MPO), PNG, GIF, BMP, WebP, AVIF
SHOWN = re.compile(rb"\xff\xd8\xff|\x89PNG|GIF8|BM|RIFF....WEBP|....ftypavi[fs]", re.DOTALL)
MAX_SIDE = 8192  # larger ones are scaled down: a browser refuses pictures over 16,384 pixels a side
VERSION = 1


@dataclass
class _Ref:
    cache_key: str
    render: int = MAX_SIDE


def needed(p: Path) -> bool:
    if media_of(p) != "image":
        return False  # videos come this way too
    if p.name.lower().endswith(NEEDS):
        return True
    try:
        with open(paths.long_path(p), "rb") as fh:
            return not SHOWN.match(fh.read(16))
    except OSError:
        return False


def picture(path: Path, sha256: str) -> bytes:
    """The original as a JPEG a browser shows: upright, in sRGB, transparent parts on white."""
    ref = _Ref(f"view/{sha256[:32]}-v{VERSION}")
    data = pages._cache_get(ref)  # type: ignore[arg-type]
    if data is None:
        data = _convert(path)
        pages._cache_put(ref, data)  # type: ignore[arg-type]
    return data


def _convert(path: Path) -> bytes:
    with Image.open(paths.long_path(path)) as im:
        if im.format not in media.OWN_START:
            im.seek(0)  # the first page of a TIFF with several
        icc = im.info.get("icc_profile")
        im = ImageOps.exif_transpose(im) or im
        im.load()
        if max(im.size) > MAX_SIDE:
            if im.mode in ("P", "1"):
                im = media._rgb(im)
            im.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
        im = media._srgb(im, icc)
    if im.mode == "RGBA":
        flat = Image.new("RGB", im.size, media.JPEG_BACKGROUND)
        flat.paste(im, mask=im.getchannel("A"))
        im = flat
    out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=93, subsampling=0, optimize=False)
    return out.getvalue()
