"""Page classification and embedded-image regions.

``facts(page)`` reads what a PDF page holds, cheaply (no image is decoded): the placed
images (box on the page, native pixel size, xref when it can be told without decoding),
how much of the page is text, and how much is vector drawing. ``classify(pages)`` then
looks at the whole book at once:

- images painted on many pages (logos, backgrounds, frames: ``REPEAT_PAGES``) are not art;
- images under ``MIN_SIDE`` px on the short side or ``MIN_AREA`` of the page are not regions;
- images that overlap or touch (tiles of one picture, a picture and its frame) merge;
- one image covering ``FLAT_COVER`` of the page: a **flattened** page (scans; the pictures
  in it are found by ``vislib.segment``); every archive / EPUB page is flattened too;
- otherwise images left: a **composed** page, each picture a region, except a single
  picture covering ``PAGE_ONLY`` of the page (the page shows it well enough);
- no picture and little vector drawing: a **text** page if it has any text (hidden behind
  the "Text pages" filter), else **graphic** (only decoration) or **empty**; a page mostly
  covered by vector drawing is **graphic** (art drawn as vectors stays in the grid).

Near-uniform pictures and blank pages are caught later from their thumbnails (pHash stage).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pymupdf

REPEAT_PAGES = 4  # an image painted on this many pages is decoration, not art
MIN_SIDE = 200  # px, short side of a region at native resolution
MIN_AREA = 0.02  # of the page
FLAT_COVER = 0.85  # one image this much of the page: a flattened page
PAGE_ONLY = 0.60  # a lone picture this big: no region, the page is the item
TOUCH = 0.004  # boxes closer than this (fraction of the page side) merge
LOWRES_AREA = 0.05  # a picture under MIN_SIDE px but this big on the page is still art: the page stays
DRAWING_COVER = 0.15  # vector drawing covering this much: art, not a text page


def _clip(box: tuple[float, float, float, float], r: Any) -> tuple[float, float, float, float] | None:
    x0, y0, x1, y1 = max(box[0], r.x0), max(box[1], r.y0), min(box[2], r.x1), min(box[3], r.y1)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _cover(rects: list[tuple[float, float, float, float]], r: Any) -> float:
    """Fraction of the page the rectangles cover (overlaps counted once, on a 64 x 64 grid)."""
    if not rects:
        return 0.0
    n = 64
    cells = set()
    for x0, y0, x1, y1 in rects:
        a = int((x0 - r.x0) / r.width * n)
        b = int((y0 - r.y0) / r.height * n)
        c = min(n, int((x1 - r.x0) / r.width * n + 0.999))
        d = min(n, int((y1 - r.y0) / r.height * n + 0.999))
        cells.update((i, j) for i in range(max(a, 0), c) for j in range(max(b, 0), d))
    return len(cells) / (n * n)


def _turn(page: Any, box: Any) -> tuple[float, float, float, float]:
    """A box from the page's unrotated space (where MuPDF reports images, text and drawings)
    into the space of ``page.rect`` (as shown, with /Rotate applied; what get_pixmap clips in)."""
    if not page.rotation:
        return tuple(box)[:4]  # type: ignore[return-value]
    t = pymupdf.Rect(box) * page.rotation_matrix
    t.normalize()
    return t.x0, t.y0, t.x1, t.y1


def facts(page: Any, info: list[dict[str, Any]]) -> dict[str, Any]:
    """What a PDF page holds. ``info`` is ``page.get_image_info()`` (without xrefs)."""
    r = page.rect
    by_size: dict[tuple[int, int], set[int]] = {}
    for x in page.get_images(full=True):
        by_size.setdefault((int(x[2]), int(x[3])), set()).add(int(x[0]))
    images = []
    for im in info:
        x0, y0, x1, y1 = im["bbox"]
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            continue
        a, b = im["transform"][:2]
        turned = abs(b) > abs(a)  # placed at 90 / 270 degrees: the image's width runs down the page
        iw, ih = (im["height"], im["width"]) if turned else (im["width"], im["height"])
        scale = max(iw / (x1 - x0), ih / (y1 - y0))  # px per point (the same in any page rotation)
        box = _clip(_turn(page, (x0, y0, x1, y1)), r)
        if box is None:
            continue
        xs = by_size.get((int(im["width"]), int(im["height"])), set())
        images.append({"box": [(box[0] - r.x0) / r.width, (box[1] - r.y0) / r.height,
                               (box[2] - box[0]) / r.width, (box[3] - box[1]) / r.height],
                       "scale": scale, "id": next(iter(xs)) if len(xs) == 1 else None})
    try:
        blocks = [_turn(page, b[:4]) for b in page.get_text("blocks") if b[6] == 0 and str(b[4]).strip()]
        chars = sum(len(str(b[4]).strip()) for b in page.get_text("blocks") if b[6] == 0)
    except Exception:  # noqa: BLE001 - a damaged text layer: no text
        blocks, chars = [], 0
    try:
        drawings = [_turn(page, d["rect"]) for d in page.get_cdrawings() if d.get("rect")]
    except Exception:  # noqa: BLE001
        drawings = []
    return {"pt": [r.width, r.height], "images": images, "text_cover": round(_cover(blocks, r), 4),
            "chars": chars, "drawing_cover": round(_cover([d for d in drawings if _clip(d, r)], r), 4)}


def _touch(a: list[float], b: list[float]) -> bool:
    return not (a[0] + a[2] + TOUCH < b[0] or b[0] + b[2] + TOUCH < a[0]
                or a[1] + a[3] + TOUCH < b[1] or b[1] + b[3] + TOUCH < a[1])


def _merge(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Union of boxes that overlap or touch, until nothing changes."""
    groups = [{"box": list(im["box"]), "scale": im["scale"]} for im in images]
    changed = True
    while changed:
        changed = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                a, b = groups[i]["box"], groups[j]["box"]
                if _touch(a, b):
                    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
                    x1, y1 = max(a[0] + a[2], b[0] + b[2]), max(a[1] + a[3], b[1] + b[3])
                    groups[i] = {"box": [x0, y0, x1 - x0, y1 - y0], "scale": max(groups[i]["scale"], groups[j]["scale"])}
                    del groups[j]
                    changed = True
                    break
            if changed:
                break
    return groups


def _px(box: list[float], pt: list[float], scale: float) -> tuple[int, int]:
    return max(1, round(box[2] * pt[0] * scale)), max(1, round(box[3] * pt[1] * scale))


def classify(pages: list[dict[str, Any]]) -> None:
    """Add ``class`` and ``regions`` ([{box, w, h}], box as x, y, w, h fractions of the
    page) to every page of one book, in place."""
    used = Counter(i for p in pages for i in {im["id"] for im in (p.get("facts") or {}).get("images", [])} if i)
    repeated = {i for i, n in used.items() if n >= REPEAT_PAGES}
    for p in pages:
        f = p.get("facts")
        if f is None:  # an image file (archive, EPUB): the picture is the page
            p["class"], p["regions"] = "flattened", []
            continue
        pt = f["pt"]
        # merge first: a picture stored as strips or tiles is judged whole, not by its pieces
        groups = [g for g in _merge([im for im in f["images"] if im["id"] not in repeated])
                  if g["box"][2] * g["box"][3] >= MIN_AREA]
        art, lowres = [], False
        for g in groups:
            if min(_px(g["box"], pt, g["scale"])) >= MIN_SIDE:
                art.append(g)
            else:  # too few pixels for a picture of its own; drawn big, it is still art on the page
                lowres = lowres or g["box"][2] * g["box"][3] >= LOWRES_AREA
        art.sort(key=lambda g: (round(g["box"][1], 2), g["box"][0]))
        biggest = max((g["box"][2] * g["box"][3] for g in groups), default=0.0)
        p["keep_page"] = lowres  # a picture that is no region: the page must stay in the grid
        if biggest >= FLAT_COVER:
            p["class"], p["regions"] = "flattened", []
        elif art or lowres:
            p["class"] = "composed"
            p["regions"] = [] if len(art) == 1 and biggest >= PAGE_ONLY else [
                {"box": [round(v, 5) for v in g["box"]], "w": _px(g["box"], pt, g["scale"])[0],
                 "h": _px(g["box"], pt, g["scale"])[1]} for g in art]
        elif f["drawing_cover"] >= DRAWING_COVER:
            p["class"], p["regions"] = "graphic", []
        elif f["chars"]:
            p["class"], p["regions"] = "text", []
        else:
            p["class"], p["regions"] = "graphic" if f["images"] else "empty", []
