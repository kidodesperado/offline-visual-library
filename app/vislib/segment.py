"""Region segmentation of flattened book pages.

A flattened page is one picture of the whole page (a scan, or a PDF that stores every page
as one image). Its pictures are found from the pixels:

1. The page background colour comes from the page border (the most common colour there).
   A border that is mostly not that colour means full-bleed art: the page stays whole.
2. Pixels far from the background colour (Lab distance) are "ink".
3. Text lines found by RapidOCR that sit on the plain background are captions: they are
   taken out of the ink and returned as caption boxes (their words are read).
   Text inside a picture (signs, logos, title lettering) is ink like any other.
4. Ink is cut into connected parts. Solid rectangles (photos, paintings with a frame edge)
   stay apart even when a thin gutter separates them; loose parts (cut-out objects, line
   art) that nearly touch are merged into one picture. Parts that are mostly text (a text
   panel) are no pictures.
5. Pictures with at least ``min_area`` of the page and ``min_side`` px on the short side (in
   the page's own pixels) become regions. A lone picture covering most of the page, or a
   sheet of many small sketches (``SKETCH_COUNT``), makes no regions: the page shows them,
   unless text sits beside the picture: then the picture is cut out without it.
6. A page with no picture and several lines of text on the plain page is a text page.
7. A wide page (``WIDE_SCAN``) is a scan of two facing pages: it is cut at the book's fold
   and each half is analysed on its own (its own background, no fold shadow or scan edge
   chaining the pages' pictures together); pictures that meet at the fold are one again.
   Lines along the page edges (the scan's edges, the fold's shadow) are no art.

All boxes are fractions of the page (x, y, w, h), like the pictures embedded in a PDF page.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

import cv2
import numpy as np

ANALYSE_LONG = 1000      # px: the page is analysed at this long side
BORDER = 0.02            # band of the page edge that shows the background colour
INSET = 0.015            # ... taken this far in from the edge (share of the short side): scans have dark edges
BLEED_BORDER = 0.40      # less of the border than this in the background colour: full-bleed art
INK_MIN, INK_MAX = 12.0, 28.0   # Lab distance from the background that counts as ink (noise adaptive)
CAPTION_BG = 0.50        # a text box at least this much background is a caption on the page
TEXT_PANEL = 0.50        # a part at least this much covered by caption-like text is a text panel
SOLID = 0.85             # filled share of its box that makes a part a solid rectangle
SOLID_SIDE = 0.03        # ... and is at least this big on both sides (share of the long side)
EDGE_INK = 0.70          # ... or this much ink along three of its four edges (a framed picture)
GUTTER_INK = 0.10        # a row or column with at most this share of ink is gutter (blips of misaligned panels, a book fold)
GUTTER = 0.003           # gutters at least this wide (share of the long side) cut the page
TOUCH = 1                # px: blocks this close were cut through ink, one picture
MERGE_GAP = 0.015        # loose parts this close (share of the long side) are one picture
LINE_WIDTH, LINE_LENGTH, LINE_ASPECT = 0.03, 0.15, 12  # this thin, long and narrow: a line or a band
SPECK_PX = 40            # px: a stroke of the unblurred page smaller than this is noise
DUST = 4                 # px: blocks with less ink are noise
SMALL = 0.002            # parts from this share up count as small drawings (sketch sheets)
SKETCH_COUNT = 25        # more small drawings than this: a sketch sheet, the page stays whole
PAGE_ONLY = 0.60         # a lone picture this big: the page itself shows it
KEEP_PAGE_INK = 0.05     # art left outside the regions (its area, share of the page) keeps the page visible
KEEP_PIECE = 0.02        # ... and so does one piece of art this big left outside them (a narrow picture)
TEXT_TALL = 0.05         # a "text line" taller than this (share of the long side) is art the OCR took for words
TEXT_READ = 0.85         # ... unless it reads as words this surely (titles: 0.87-1.0; drawings: 0.74 at most)
TEXT_FILL = 0.6          # a text panel: this share of it, outside its lines, one flat colour (paper or a fill)
TEXT_FLAT = 12           # ... within this distance (Lab) of its middle colour (a screenshot full of words is not)
OUTLINE = 0.8            # a part with this share of its ink along its own edges is an empty frame (a page's
OUTLINE_BAND = 0.03      # border, a box round a text panel), within this share of its size (at least 3 px)
CONTAINER = 0.05         # a sparse part (ink share of its box) round a heavier picture: a frame, a page's border
ROWS_PITCH = (6, 40)     # lines of type too small for the OCR: rows repeating every this many px ...
ROWS_REPEAT = 0.7        # ... with the brightness of one line matching the next this much (pictures: 0.52 at most
ROWS_GAP = -0.2          #     of 400 measured pictures) and dark lines over light gaps between them (half a line on)
PAD = 0.004              # regions get this margin (share of the long side), within the page
WIDE_SCAN = 1.3          # a flattened page this wide (w/h) may be a scan of two facing pages (= spreads.WIDE)
FOLD_BAND = 0.06         # the fold is looked for this far (share of the width) either side of the middle
FOLD_SIDE = 0.012        # the fold's shadow is darker than the paper this far (share of the width) either side
FOLD_DARK = 12           # ... by at least this much (grey levels)
FOLD_ROWS = 0.45         # ... in at least this share of the rows: else no fold (measured: folds 0.58+, none 0.26-)
FOLD_CAND = 0.7          # once a column passes, columns dark in this share of FOLD_ROWS compete by depth
FOLD_MARGIN = 0.5        # ... and the fold is dark in at least this share of the top or bottom margin rows
FOLD_TOUCH = 0.006       # a picture this close (share of the width) to the fold or its wiped curve runs on to it
FOLD_SHADE = 0.12        # the book's curve at the fold (shadow, a bright curl of the page) reaches this far
FOLD_TINT = 12           # ... ink there of the paper's own tint (Lab a/b distance), light (at least
FOLD_LIGHT = 0.6         #     this share of the paper's lightness: shaded paper, not dark art) ...
FOLD_GRAIN = 2.0         # ... and smooth from row to row (mean grey step over FOLD_ROWS_SMOOTH rows) is the curve
FOLD_ROWS_SMOOTH = 15    #     (shaded paper: art has its own colours, strokes or texture)
FOLD_STRIP = 4           # px of each piece's edge by the fold compared across it
FOLD_SAME = 0.6          # ... or brightness rows correlating this much, with colours this close (Lab a/b):
FOLD_HUE = 10            # (twice this for the fine structure: one picture keeps its colours across the fold)
FOLD_STROKE = 3          # strokes of a drawing meet across the fold within this many rows (or the gap's width) ...
FOLD_MEET = 0.6          # ... most of them (share of each side's stroke rows)
FOLD_INK = 0.3           # rows compared are ink on both sides, at least this share of the rows both pieces stand in
FOLD_NEAR_GAP = 0.03     # ... when the two edges stand at most this far apart (share of the scan's width)
FOLD_CORR = 0.3          # ... their brightness row by row correlates this much: one picture over the fold
FOLD_LINES = 0.4         # pieces this little solid (ink share of their box) are drawings, strokes on paper
FOLD_TALL = 0.35         # a piece beside a full-bleed page laid out as one picture with it: this tall (of the page)
FOLD_LEVEL = 0.85        # two pieces laid out as one picture share this much of their height (of the taller)
FOLD_PIECE = 0.1         # pieces lower than this (share of the height) never join across the fold (slivers)
DARK_PAPER = 100         # a page's "paper" darker than this (Lab L) is a dark picture's own background
PAPER_FAR = 25           # a half's border colour this far (Lab) from the scan's paper is a picture bleeding off it
PAPER_SHARE = 0.25       # ... when the scan's paper covers at least this share of the half's border
MIDDLE = 0.1             # a wide page with no fold found: its middle (share of the width either side) may hold
                         # a one-sided fold's shadow, wiped like the curve
FOLD_ALIGN = 0.02        # a picture across the fold has the same top and bottom (share of the height) both sides
EDGE = 0.01              # a line this close to the page edge (share of the long side) is the scan's edge
EDGE_BAND = 0.025        # dense rows or columns ending within this band of the page edge are the scan's edge
EDGE_DENSE = 0.6         # ... dense: at least this share of the row or column is ink
BAND_ASPECT = 8          # loose art this long and narrow, of many pieces, is a band of lettering, no picture
BAND_PARTS = 6           # ... at least this many pieces (letters); one long drawing stays art
BAND_WIDTH = 0.08        # ... at most this wide (share of the page's long side)
BAND_EDGE = 0.06         # ... and this close to the page's edge (a title set sideways down the margin)
TEXT_LINES = 4           # no picture and at least this many lines of text on the plain page: a text page
WORDS = 0.08             # a text line at least this wide (share of the page width) is words, not a page number

Box = tuple[float, float, float, float]


# ------------------------------------------------------------------ text detection

_OCR: Any = None
_OCR_LOCK = threading.Lock()


def _engine() -> Any:
    """RapidOCR with the models bundled in its wheel: nothing is downloaded.
    One engine per process; single-threaded, because the job pool runs several processes."""
    global _OCR
    with _OCR_LOCK:
        if _OCR is None:
            from rapidocr import RapidOCR  # noqa: PLC0415 - heavy import, only in workers that segment
            _OCR = RapidOCR(params={
                "Global.use_cls": False,
                "Global.log_level": "error",
                "EngineConfig.onnxruntime.intra_op_num_threads": 1,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            })
        return _OCR


def text_boxes(rgb: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Text line boxes (x, y, w, h in px of ``rgb``) found by RapidOCR detection."""
    out = _engine()(rgb, use_det=True, use_cls=False, use_rec=False)
    boxes = getattr(out, "boxes", None)
    if boxes is None:
        return []
    found = []
    h, w = rgb.shape[:2]
    for quad in boxes:
        q = np.asarray(quad, dtype=np.float32).reshape(-1, 2)
        x0, y0 = max(0, int(q[:, 0].min())), max(0, int(q[:, 1].min()))
        x1, y1 = min(w, int(np.ceil(q[:, 0].max()))), min(h, int(np.ceil(q[:, 1].max())))
        if x1 > x0 and y1 > y0:
            found.append((x0, y0, x1 - x0, y1 - y0))
    return found


def _reads(rgb: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    """The OCR reads ``box`` (x, y, w, h) as words it is sure of: a title, not a drawing."""
    x, y, bw, bh = box
    out = _engine()(np.ascontiguousarray(rgb[y:y + bh, x:x + bw]), use_det=False, use_cls=False, use_rec=True)
    txts, scores = getattr(out, "txts", None) or (), getattr(out, "scores", None) or ()
    return any(str(t).strip() and float(s) >= TEXT_READ for t, s in zip(txts, scores))


# ------------------------------------------------------------------ helpers

def _background(lab: np.ndarray, skip: str = "", paper: np.ndarray | None = None) -> tuple[np.ndarray, float, float]:
    """Background colour (Lab), the share of the border in it and the ink threshold. ``skip``
    leaves out one side ("left" or "right": the fold of a half of a two-page scan, where a
    picture may run on into the other page). The border is taken at the page's edge and a
    little inside it (``INSET``: past a scan's dark edge); the one with more paper wins
    (a page with narrow margins has its art there). ``paper``: the paper colour of the whole
    scan, for a half of a two-page scan whose border is mostly a picture bleeding off it."""
    h, w = lab.shape[:2]
    b = max(3, int(BORDER * min(h, w)))
    i = int(INSET * min(h, w))
    inset = i and h - 2 * i > 4 * b and w - 2 * i > 4 * b
    best = _border_colour(lab, b, skip)
    if inset:
        inner = _border_colour(lab[i:h - i, i:w - i], b, skip)
        best = inner if inner[1] > best[1] else best
    if paper is not None and float(np.linalg.norm(best[0] - paper)) > PAPER_FAR:
        alt = _border_colour(lab[i:h - i, i:w - i] if inset else lab, b, skip, paper)
        if alt[1] >= PAPER_SHARE:
            return alt
    return best


def _border_colour(lab: np.ndarray, b: int, skip: str, colour: np.ndarray | None = None) -> tuple[np.ndarray, float, float]:
    sides = [lab[:b].reshape(-1, 3), lab[-b:].reshape(-1, 3)]
    if skip != "left":
        sides.append(lab[b:-b, :b].reshape(-1, 3))
    if skip != "right":
        sides.append(lab[b:-b, -b:].reshape(-1, 3))
    border = np.concatenate(sides)
    if colour is not None:
        bg = np.asarray(colour, dtype=np.float32)
    else:
        q = np.clip(border // 6, 0, 42).astype(np.int64) + 1
        hist = np.zeros((45, 45, 45), dtype=np.int64)
        np.add.at(hist, (q[:, 0], q[:, 1], q[:, 2]), 1)
        near3 = sum(np.roll(hist, (i, j, k), axis=(0, 1, 2)) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1))
        top = np.unravel_index(int(near3.argmax()), near3.shape)  # the most common colour with its neighbours:
        near_top = (np.abs(q - np.array(top)) <= 1).all(axis=1)  # paper with a slight shading is one colour
        bg = np.median(border[near_top], axis=0)
    dist = np.linalg.norm(border - bg, axis=1)
    near = dist[dist < INK_MAX]
    thr = float(np.clip(3.0 * np.percentile(near, 90) if near.size else INK_MIN, INK_MIN, INK_MAX))
    return bg, float((dist < thr).mean()), thr


def _cuts(mask: np.ndarray, gutter: int) -> list[list[int]]:
    """Recursive XY cut: split the page along straight gutters (at least ``gutter`` px of
    rows or columns with almost no ink, between rows or columns with more) until no gutter
    is left. Returns the blocks' tight boxes [x0, y0, x1, y1]. Grids of pictures
    (storyboards, film stills) fall apart into their cells. No ink is lost: a cut runs
    through the middle of its gutter, and a sparse part of a drawing (legs, a thin line)
    stays in a block; a drawing cut apart by chance is merged again later (``_merge``)."""
    out: list[list[int]] = []
    todo = [(0, 0, mask.shape[1], mask.shape[0])]
    while todo:
        x0, y0, x1, y1 = todo.pop()
        sub = mask[y0:y1, x0:x1]
        r_any, c_any = np.flatnonzero(sub.any(axis=1)), np.flatnonzero(sub.any(axis=0))
        if not r_any.size:
            continue
        x0, y0, x1, y1 = x0 + int(c_any[0]), y0 + int(r_any[0]), x0 + int(c_any[-1]) + 1, y0 + int(r_any[-1]) + 1
        if (x1 - x0) * (y1 - y0) < SMALL * mask.size:  # too small to hold a picture or a sketch:
            out.append([x0, y0, x1, y1])  # kept whole (a dot screen would split into every dot)
            continue
        sub = mask[y0:y1, x0:x1]  # the ink's own extent: shares are of what is really there
        rows, cols = sub.mean(axis=1), sub.mean(axis=0)
        best = None  # (empty gutter?, width, nearness to the middle, axis, cut): an empty gutter wins
        for axis, prof in ((0, rows), (1, cols)):  # over a nearly empty one; among equals the middle
            for start, end, empty in _gutters(prof, gutter):  # one, so a dot screen halves, not peels
                mid = (start + end) // 2
                cand = (empty, end - start, -abs(mid - len(prof) / 2) / len(prof), axis, mid)
                if best is None or cand[:3] > best[:3]:
                    best = cand
        if best is None:
            out.append([x0, y0, x1, y1])
            continue
        _, _, _, axis, cut = best
        if axis == 0:
            todo += [(x0, y0, x1, y0 + cut), (x0, y0 + cut, x1, y1)]
        else:
            todo += [(x0, y0, x0 + cut, y1), (x0 + cut, y0, x1, y1)]
    return out


def _runs(flag: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Start and end (exclusive) of every run of True."""
    d = np.diff(np.concatenate(([0], flag.astype(np.int8), [0])))
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


def _gutters(prof: np.ndarray, gutter: int) -> list[tuple[int, int, bool]]:
    """Gutters of one profile as (start, end, empty): runs of at least ``gutter`` rows with no
    ink at all, anywhere (a sparse sketch beside a picture is cut off from it), and runs of
    nearly empty rows (misaligned panel edges, a book's fold) between two rows with more
    ink. A sparse part of a drawing at the edge of a block (legs, a thin line) is no gutter."""
    out = []
    n = len(prof)
    starts, ends = _runs(prof == 0)
    for s0, e0 in zip(starts.tolist(), ends.tolist()):
        if e0 - s0 >= gutter and s0 > 0 and e0 < n:
            out.append((s0, e0, True))
    dense = np.flatnonzero(prof > GUTTER_INK)
    if dense.size >= 2:
        lo, hi = int(dense[0]), int(dense[-1])
        starts, ends = _runs(prof[lo:hi + 1] <= GUTTER_INK)
        for s0, e0 in zip(starts.tolist(), ends.tolist()):
            if e0 - s0 >= gutter:
                out.append((lo + s0, lo + e0, False))
    return out


def _parts(mask: np.ndarray, gutter: int) -> list[dict[str, Any]]:
    """The blocks of the XY cut with their ink and whether they are solid rectangles (a
    photo or a framed painting: filled, or ink along all four edges even when the inside
    has background-coloured areas)."""
    out = []
    for x0, y0, x1, y1 in _cuts(mask, gutter):
        sub = mask[y0:y1, x0:x1]
        ink = int(sub.sum())
        if ink < DUST:  # a few stray pixels; small pieces of a drawing stay, merged below
            continue
        e = max(1, min(3, (y1 - y0) // 10, (x1 - x0) // 10))
        edges = sorted([sub[:e].mean(), sub[-e:].mean(), sub[:, :e].mean(), sub[:, -e:].mean()])[1]  # 3 of 4 edges
        filled = float(_fill_holes(sub).mean())
        big = min(x1 - x0, y1 - y0) >= SOLID_SIDE * max(mask.shape)  # a stroke or a sliver is no picture frame
        solid = max(filled, 1.0 if edges >= EDGE_INK else 0.0) if big else 0.0
        out.append({"box": [x0, y0, x1, y1], "ink": ink, "solid": solid, "line": _is_line([x0, y0, x1, y1], mask.shape)})
    return out


def _is_line(box: list[int], shape: tuple[int, ...]) -> bool:
    """Thin and long: a rule line, a book's fold, the edge of a scan, or a long stroke."""
    short, long_ = min(box[2] - box[0], box[3] - box[1]), max(box[2] - box[0], box[3] - box[1])
    return short <= LINE_WIDTH * max(shape) and long_ >= max(LINE_LENGTH * max(shape), LINE_ASPECT * short)


def _fill_holes(sub: np.ndarray) -> np.ndarray:
    pad = cv2.copyMakeBorder(sub, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    flood = pad.copy()
    cv2.floodFill(flood, None, (0, 0), 1)
    holes = (flood == 0)
    return (pad.astype(bool) | holes)[1:-1, 1:-1]


def _gap(a: list[int], b: list[int]) -> int:
    """Pixels of background between two boxes (negative when they overlap)."""
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def _merge(parts: list[dict[str, Any]], gap: int) -> list[dict[str, Any]]:
    """Put the pieces of one picture together again: blocks that overlap or touch (the XY cut
    went through ink, so they are one drawing), and loose blocks (strokes, cut-out objects)
    up to ``gap`` px apart. A solid rectangle keeps its distance: pictures with a narrow
    gutter between them stay apart, and a bit of loose art beside a picture does not
    chain it to its neighbours. Thin long blocks (a long stroke, a book's fold, a rule) come
    last: each joins the loose art it touches and never ties two groups together; one that
    joins nothing is returned as it is (``analyse`` drops it as no art)."""
    loose = lambda g: g["solid"] < SOLID  # noqa: E731
    body = _join([dict(p, n=1) for p in parts if not p["line"]],
                 lambda o, p, d: d <= TOUCH or (d <= gap and loose(o) and loose(p)))
    lines = _join([dict(p, n=1) for p in parts if p["line"]], lambda o, p, d: d <= TOUCH)  # one long stroke
    left = []
    for ln in lines:  # a stroke takes in all the loose art it touches (an outline holds its drawing)
        hit = [g for g in body if loose(g) and _gap(g["box"], ln["box"]) <= TOUCH]
        if not hit:
            left.append(ln)
            continue
        for g in hit[1:]:
            _absorb(hit[0], g)
        _absorb(hit[0], ln)
        body = [g for g in body if not any(g is h for h in hit[1:])]
    # loose art now overlapping a grown drawing is part of it (hatching inside an outline);
    # by touch only, so a stroke never pulls in art across a gutter
    body = _join(body, lambda o, p, d: d <= TOUCH and loose(o) and loose(p))
    return body + left


def _absorb(o: dict[str, Any], p: dict[str, Any]) -> None:
    ob, pb = o["box"], p["box"]
    o["box"] = [min(ob[0], pb[0]), min(ob[1], pb[1]), max(ob[2], pb[2]), max(ob[3], pb[3])]
    o["solid"] = o["solid"] if o["ink"] >= p["ink"] else p["solid"]
    o["ink"] += p["ink"]
    o["n"] += p["n"]


def _join(groups: list[dict[str, Any]], ok: Callable[[dict[str, Any], dict[str, Any], int], bool]) -> list[dict[str, Any]]:
    """Merge groups pairwise while ``ok(group, other, gap)`` holds, biggest ink first."""
    changed = True
    while changed:
        changed = False
        out: list[dict[str, Any]] = []
        for p in sorted(groups, key=lambda g: -g["ink"]):
            for o in out:
                if ok(o, p, _gap(o["box"], p["box"])):
                    _absorb(o, p)
                    changed = True
                    break
            else:
                out.append(dict(p))
        groups = out
    return groups


def _covered(box: list[int], rects: list[tuple[int, int, int, int]]) -> float:
    """Share of ``box`` covered by ``rects`` (x, y, w, h)."""
    x0, y0, x1, y1 = box
    if x1 <= x0 or y1 <= y0:
        return 0.0
    m = np.zeros((y1 - y0, x1 - x0), dtype=bool)
    for x, y, w, h in rects:
        a0, b0, a1, b1 = max(x, x0), max(y, y0), min(x + w, x1), min(y + h, y1)
        if a1 > a0 and b1 > b0:
            m[b0 - y0:b1 - y0, a0 - x0:a1 - x0] = True
    return float(m.mean())


def _frac(box: list[int] | tuple[int, int, int, int], w: int, h: int, xywh: bool = False) -> Box:
    if xywh:
        x, y, bw, bh = box
    else:
        x, y, bw, bh = box[0], box[1], box[2] - box[0], box[3] - box[1]
    return (round(x / w, 5), round(y / h, 5), round(bw / w, 5), round(bh / h, 5))


# ------------------------------------------------------------------ public

def analyse(rgb: np.ndarray, native: tuple[int, int], min_area: float = 0.04, min_side: int = 200,
            find_text: Callable[[np.ndarray], list[tuple[int, int, int, int]]] | None = None) -> dict[str, Any]:
    """Segment one page picture. ``rgb`` is the page at about ``ANALYSE_LONG`` px, ``native``
    its own pixel size (w, h). Returns ``{verdict, regions: [{box, w, h}], captions: [box],
    sketch_sheet, keep_page, text_page, bg_share}`` (and ``fold`` for a scan of two pages)
    with boxes as page fractions. ``verdict`` says why the page has the regions it has:
    bleed, single, sketches, regions, none."""
    h, w = rgb.shape[:2]
    found = list((text_boxes if find_text is None else find_text)(rgb))
    tall = TEXT_TALL * max(w, h)  # boxes over drawings (hatching, a row of figures) are no lines of words,
    clipped = [c for c in (_clip(t, w, h) for t in found) if c is not None]  # big titles read as words are
    texts = [c for c in clipped if c[3] <= tall or (find_text is None and _reads(rgb, c))]
    fold = _fold(rgb) if w > WIDE_SCAN * h else None
    if fold is not None:
        return _two_pages(rgb, native, min_area, min_side, texts, fold)
    res, _ = _analyse(rgb, native, min_area, min_side, texts, middle=w > WIDE_SCAN * h)
    return res


def _fold(rgb: np.ndarray) -> int | None:
    """The column of a two-page scan where the book folds, or None when the page shows no
    fold (a single landscape page): the column near the middle that is clearly darker than
    the columns ``FOLD_SIDE`` either side of it in most rows (the fold's shadow)."""
    h, w = rgb.shape[:2]
    lo, hi = int(w * (0.5 - FOLD_BAND)), int(w * (0.5 + FOLD_BAND))
    d = max(3, int(FOLD_SIDE * w))
    if hi - lo <= 8 or lo - d < 0 or hi + d > w or h < 10:
        return None
    full = cv2.blur(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (3, 1)).astype(np.float32)

    def darker(g: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        lft, rgt = g[:, lo - d:hi - d], g[:, lo + d:hi + d]
        c = g[:, lo:hi]
        return ((c + FOLD_DARK) < np.minimum(lft, rgt)).mean(axis=0), (np.maximum(lft, rgt) - c).mean(axis=0)

    dark, depth = darker(full[h // 10: h - h // 10])
    if dark.max() < FOLD_ROWS:
        return None
    # of the columns dark in most rows, the deepest against the paper beside it: the fold's middle
    # (a dark picture bleeding into the fold hides the shadow in some rows; the curl is shallow)
    # the fold runs through a margin too: a dark post or a tree in a picture ends in paper;
    # there, over paper, the fold's shadow is deep, a page's curl beside it shallow
    m0, m1 = int(0.02 * h), max(int(0.02 * h) + 1, h // 10)
    top, top_depth = darker(full[m0:m1])
    bottom, bottom_depth = darker(full[h - m1:h - m0])
    cand = np.flatnonzero(dark >= FOLD_CAND * FOLD_ROWS)  # the fold between dark pictures: dark in paper rows
    c = int(cand[np.argmax((depth + np.maximum(top_depth, bottom_depth))[cand])])
    if max(top[max(0, c - 2):c + 3].max(), bottom[max(0, c - 2):c + 3].max()) < FOLD_MARGIN:
        return None
    return lo + c


def _two_pages(rgb: np.ndarray, native: tuple[int, int], min_area: float, min_side: int,
               texts: list[tuple[int, int, int, int]], fold: int) -> dict[str, Any]:
    """A scan of two facing pages, half by half (step 7)."""
    h, w = rgb.shape[:2]
    halves = []
    pieces: list[dict[str, Any]] = []
    captions: list[tuple[int, int, int, int]] = []
    zone = max(3, int(FOLD_SIDE * w))  # the fold's own shadow: never compared, always wiped
    ink = np.ones((h, w), dtype=bool)  # the halves' art (a full-bleed half is all art)
    dark = True  # both pages dark (a night picture taken for paper): its dark rows are art too
    whole_lab = cv2.cvtColor(cv2.medianBlur(rgb, 3), cv2.COLOR_RGB2LAB).astype(np.float32)
    paper, paper_share, _ = _background(whole_lab)
    hint = paper if paper_share >= BLEED_BORDER else None  # the scan's paper, for a half a picture bleeds off
    for x0, x1, skip in ((0, fold, "right"), (fold, w, "left")):
        sub = np.ascontiguousarray(rgb[:, x0:x1])
        mine = [c for c in (_clip((t[0] - x0, t[1], t[2], t[3]), x1 - x0, h) for t in texts) if c is not None]
        nat = (max(1, round(native[0] * (x1 - x0) / w)), native[1])
        r, info = _analyse(sub, nat, min_area, min_side, mine, skip, zone, hint)  # min_area: of one page
        if info["ink"] is not None:
            ink[:, x0:x1] = info["ink"].astype(bool)
        dark = dark and (info["bg"] is None or float(info["bg"][0]) < DARK_PAPER)
        halves.append(r)
        side = "left" if x0 == 0 else "right"
        for p in info["pieces"]:
            b = p["box"]
            pieces.append(dict(p, box=[b[0] + x0, b[1], b[2] + x0, b[3]], side=side))
        captions += [(c[0] + x0, c[1], c[2], c[3]) for c in info["captions"]]
    # a picture over the fold: pieces of both halves whose art runs on into the fold's shadow and
    # that stand level, tops and bottoms alike for pictures with a frame; pictures of a page
    # grid that only face each other stay apart
    tol = max(2, int(FOLD_TOUCH * w))

    def reaches(p: dict[str, Any]) -> bool:  # its art (the curve wiped) up to the fold's shadow
        gap = fold - zone - p["box"][2] if p["side"] == "left" else p["box"][0] - fold - zone
        return bool(gap <= tol)

    near = [reaches(p) for p in pieces]
    edges = [p["box"][2 if p["side"] == "left" else 0] for p in pieces]  # where the art itself stops, by the fold
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    for p, n in zip(pieces, near):  # art in the wiped curve goes on to the fold (pictures bleed into the gutter)
        if n:
            p["box"][2 if p["side"] == "left" else 0] = fold
    owner = list(range(len(pieces)))

    def root(k: int) -> int:
        while owner[k] != k:
            k = owner[k]
        return k

    for i, a in enumerate(pieces):
        for j, b in enumerate(pieces):
            if not (near[i] and near[j] and a["side"] == "left" and b["side"] == "right"):
                continue
            ab, bb = a["box"], b["box"]
            if min(ab[3] - ab[1], bb[3] - bb[1]) < FOLD_PIECE * h:  # slivers (a scan edge, a page number)
                continue
            if min(a["solid"], b["solid"]) >= SOLID and not (a.get("whole") or b.get("whole")):
                tops, bottoms = abs(ab[1] - bb[1]) <= FOLD_ALIGN * h, abs(ab[3] - bb[3]) <= FOLD_ALIGN * h
                over = min(ab[3], bb[3]) - max(ab[1], bb[1]) >= FOLD_LEVEL * max(ab[3] - ab[1], bb[3] - bb[1])
                level = (tops and bottoms) or ((tops or bottoms) and over)  # a ragged edge (hills, a vignette)
            else:  # drawings without a frame, or art running on into a full-bleed page: they overlap in height
                level = min(ab[3], bb[3]) - max(ab[1], bb[1]) >= 0.5 * min(ab[3] - ab[1], bb[3] - bb[1])
            lines = max(a["solid"], b["solid"]) < FOLD_LINES  # two drawings: strokes on paper
            # laid out as one picture: art into the fold's shadow on both sides, the same top and
            # bottom (or a full-bleed page beside a piece of most of its height); pixels across a
            # real fold rarely go on exactly (the book swallows some), its colours do
            into = edges[i] >= fold - zone - tol and edges[j] <= fold + zone + tol
            if a.get("whole") or b.get("whole"):
                other = bb if a.get("whole") else ab
                shape = (other[3] - other[1]) >= FOLD_TALL * h and not (a.get("sketches") or b.get("sketches"))
            else:
                shape = min(ab[3], bb[3]) - max(ab[1], bb[1]) >= FOLD_LEVEL * max(ab[3] - ab[1], bb[3] - bb[1])
            if level and _continues(lab, ink, ab, bb, min(edges[i], fold - zone), max(edges[j], fold + zone), zone, lines,
                                    laid_out=into and shape and not lines, dark=dark):
                owner[root(j)] = root(i)
    joined: dict[int, list[int]] = {}
    for k in range(len(pieces)):
        joined.setdefault(root(k), []).append(k)
    boxes, frames = [], []
    for ks in joined.values():
        bs = [pieces[k]["box"] for k in ks]
        boxes.append([min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)])
        if all(pieces[k].get("frame") for k in ks):  # a frame round a picture is no picture of its own
            frames.append(boxes[-1])
    total = float(w * h)
    scale = max(native) / max(w, h)
    big = [b for b in boxes if _area(b) >= min_area * total / 2 and min(b[2] - b[0], b[3] - b[1]) * scale >= min_side
           and not any(b is f for f in frames)]
    rest = [b for b in boxes if not any(b is g for g in big)]
    res: dict[str, Any] = {"verdict": "none", "regions": [], "sketch_sheet": False, "text_page": False,
                           "keep_page": False, "bg_share": min(r["bg_share"] for r in halves), "fold": round(fold / w, 4),
                           "captions": [_frac(c, w, h, xywh=True) for c in captions]}
    verdicts = [r["verdict"] for r in halves]
    if verdicts == ["bleed", "bleed"]:
        res["verdict"] = "bleed"
        return res
    if verdicts == ["sketches", "sketches"]:
        res.update(verdict="sketches", sketch_sheet=True)
        return res
    res["sketch_sheet"] = "sketches" in verdicts  # one page of the scan is a sketch sheet
    pages = ((0, fold), (fold, w))

    def left_over(shown: list[list[int]]) -> float:  # art no region shows, of the page it is on
        return max(_share([_cut(b, x0, x1) for b in rest], [_cut(b, x0, x1) for b in shown], x1 - x0, h)
                   for x0, x1 in pages)

    def lost_piece(shown: list[list[int]]) -> float:  # the biggest piece of art no region shows
        return max(_lost_piece([_cut(b, x0, x1) for b in rest], [_cut(b, x0, x1) for b in shown], x1 - x0, h)
                   for x0, x1 in pages)

    if not big:  # pages of text: lines of words and next to no art on either page
        res["text_page"] = (sum(r["words"] for r in halves) >= TEXT_LINES and left_over([]) < KEEP_PAGE_INK
                            and lost_piece([]) < KEEP_PIECE)
        return res
    if len(big) == 1 and _area(big[0]) >= PAGE_ONLY * total and not _words_beside(big[0], captions, w // 2):
        res["verdict"] = "single"
        return res
    pad = int(PAD * max(w, h))
    for x0, y0, x1, y1 in sorted(big, key=lambda b: (b[0] >= fold, b[1] // max(1, h // 20), b[0])):  # left page first
        x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
        fb = _frac([x0, y0, x1, y1], w, h)
        res["regions"].append({"box": fb, "w": max(1, round(fb[2] * native[0])), "h": max(1, round(fb[3] * native[1]))})
    res["keep_page"] = left_over(big) >= KEEP_PAGE_INK or lost_piece(big) >= KEEP_PIECE
    res["verdict"] = "regions"
    return res


def _cut(b: list[int], x0: int, x1: int) -> list[int]:
    """Box ``b`` cut to the columns x0..x1, in their own pixels (empty when outside)."""
    return [max(b[0], x0) - x0, b[1], max(min(b[2], x1), max(b[0], x0)) - x0, b[3]]


def _continues(lab: np.ndarray, ink: np.ndarray, a: list[int], b: list[int], xa: int, xb: int, zone: int = 0,
               lines: bool = False, laid_out: bool = False, dark: bool = False) -> bool:
    """Does the art at the right edge ``xa`` of piece ``a`` go on at the left edge ``xb`` of
    piece ``b`` (across the fold)? The rows where both stand must look alike on both sides:
    their fine structure from row to row correlates, or their brightness from row to row
    correlates strongly and their colours match row by row (one picture, not two that face
    each other: a sky over ground is light to dark in any two landscapes). Only rows of ink on
    both sides count (paper rows, a label under a photo, are alike on any two pages); ``ink``
    is the scan's art, ``zone`` the fold's shadow. Edges far apart are two pictures. Drawings
    (``lines``) go on when their strokes cross the fold in the same rows on both sides. Pieces
    ``laid_out`` as one picture go on unless their colours differ (over all their rows when
    both pages are ``dark``: a night picture's own darks were taken for paper)."""
    m = FOLD_STRIP  # inside both boxes: their outermost rows are paper, alike on both sides
    y0, y1 = max(a[1], b[1]) + m, min(a[3], b[3]) - m
    k = FOLD_STRIP
    if y1 - y0 < 8 or xb + k > lab.shape[1] or xa - k < 0 or xb - xa > 2 * zone + FOLD_NEAR_GAP * lab.shape[1]:
        return False
    lrows = ink[y0:y1, xa - k:xa].mean(axis=1) >= 0.5
    rrows = ink[y0:y1, xb:xb + k].mean(axis=1) >= 0.5
    both = lrows & rrows
    if laid_out and dark and both.sum() < max(8, FOLD_INK * (y1 - y0)):
        both = np.ones_like(both)
    if both.sum() < max(8, FOLD_INK * (y1 - y0)):
        if not lines:
            return False
        u0, u1 = min(a[1], b[1]), max(a[3], b[3])  # a drawing's strokes: all the rows either stands in
        rows = np.arange(u0, u1)
        lr = (ink[u0:u1, xa - k:xa].mean(axis=1) >= 0.5) & (rows >= a[1]) & (rows < a[3])
        rr = (ink[u0:u1, xb:xb + k].mean(axis=1) >= 0.5) & (rows >= b[1]) & (rows < b[3])
        return _strokes_meet(lr, rr, max(FOLD_STROKE, xb - xa))  # strokes up to 45 degrees over the gap
    lstrip = lab[y0:y1, xa - k:xa].mean(axis=1)[both]
    rstrip = lab[y0:y1, xb:xb + k].mean(axis=1)[both]
    left, right = lstrip[:, 0], rstrip[:, 0]
    hue = float(np.abs(lstrip[:, 1:] - rstrip[:, 1:]).mean())  # a and b, row by row
    if laid_out and hue < 2 * FOLD_HUE:  # not lightness: the fold's shadow darkens one side (measured: 30-160)
        return True
    if left.std() < 1 and right.std() < 1:  # flat on both sides: one colour going on
        return bool(abs(float(left.mean()) - float(right.mean())) < FOLD_DARK and hue < FOLD_HUE)
    if left.std() < 1 or right.std() < 1:  # flat against textured: two pictures
        return False
    # the fine structure row by row (a sky over ground is light to dark in any two landscapes)
    win = max(3, left.size // 12) | 1
    fl = left - np.convolve(left, np.ones(win) / win, mode="same")
    fr = right - np.convolve(right, np.ones(win) / win, mode="same")
    cut = win // 2  # the smoothing's own edges
    fl, fr = fl[cut:len(fl) - cut], fr[cut:len(fr) - cut]
    raw = float(np.corrcoef(left, right)[0, 1])
    if (fl.size >= 8 and fl.std() >= 0.5 and fr.std() >= 0.5 and np.corrcoef(fl, fr)[0, 1] >= FOLD_CORR
            and hue < 2 * FOLD_HUE and raw > 0):
        return True
    return bool(raw >= FOLD_SAME and hue < FOLD_HUE)


def _strokes_meet(lrows: np.ndarray, rrows: np.ndarray, tol: int) -> bool:
    """Strokes of a drawing on both sides of the fold, in the same rows give or take ``tol``
    rows: most strokes on each side find one on the other."""
    if lrows.sum() < 2 or rrows.sum() < 2:
        return False
    k = np.ones(2 * tol + 1)
    near_l = np.convolve(lrows.astype(float), k, mode="same") > 0
    near_r = np.convolve(rrows.astype(float), k, mode="same") > 0
    return bool((lrows & near_r).sum() >= FOLD_MEET * lrows.sum() and (rrows & near_l).sum() >= FOLD_MEET * rrows.sum())


def _share(rest: list[list[int]], shown: list[list[int]], w: int, h: int) -> float:
    """The share of the page covered by the art boxes ``rest`` and not by ``shown``."""
    m = np.zeros((h, w), dtype=bool)
    for x0, y0, x1, y1 in rest:
        m[y0:y1, x0:x1] = True
    for x0, y0, x1, y1 in shown:
        m[y0:y1, x0:x1] = False
    return float(m.mean())


def _lost_piece(rest: list[list[int]], shown: list[list[int]], w: int, h: int) -> float:
    """The share of the page of the biggest art box in ``rest`` mostly outside every ``shown`` box."""
    best = 0.0
    for b in rest:
        area = _area(b)
        if area <= 0:
            continue
        if _share([b], shown, w, h) * w * h >= 0.5 * area:
            best = max(best, area / float(w * h))
    return best


def _outline(mask: np.ndarray, box: list[int], ink: int) -> bool:
    """Nearly all of a part's ``ink`` lies along the edges of its ``box``: an empty frame, not a
    picture (another picture standing inside the frame is not its ink)."""
    x0, y0, x1, y1 = box
    if ink <= 0 or min(y1 - y0, x1 - x0) < 20:
        return False
    sub = mask[y0:y1, x0:x1]
    by = max(3, int(OUTLINE_BAND * (y1 - y0)))
    bx = max(3, int(OUTLINE_BAND * (x1 - x0)))
    edge = int(sub.sum()) - int(sub[by:-by, bx:-bx].sum())
    return edge >= OUTLINE * ink


def _container(g: dict[str, Any], groups: list[dict[str, Any]]) -> bool:
    """``g`` is sparse and holds a heavier picture inside its box: a frame or page border with
    stray marks (words the OCR missed), no picture of its own. It stays art the page may keep."""
    x0, y0, x1, y1 = g["box"]
    if g["ink"] >= CONTAINER * _area(g["box"]):
        return False
    return any(o is not g and o["ink"] > g["ink"] and o["box"][0] >= x0 and o["box"][1] >= y0
               and o["box"][2] <= x1 and o["box"][3] <= y1 for o in groups)


def _type_rows(lum: np.ndarray, box: list[int]) -> bool:
    """``box`` is lines of type: its brightness row by row repeats with a line's pitch, and the
    rows half a line on are unlike (dark lines, light gaps)."""
    x0, y0, x1, y1 = box
    prof = lum[y0:y1, x0:x1].mean(axis=1)
    prof = prof - prof.mean()
    lo, hi = ROWS_PITCH
    if len(prof) < 4 * lo or float(prof.std()) < 1e-3:
        return False
    ac = np.correlate(prof, prof, "full")[len(prof) - 1:]
    ac = ac / ac[0]
    for pitch in range(lo, min(hi, len(prof) // 4)):
        if ac[pitch] >= ac[pitch - 1] and ac[pitch] >= ac[pitch + 1] and ac[pitch] >= ROWS_REPEAT:
            return bool(ac[1:pitch].min() < ROWS_GAP)
    return False


def _flat(lab: np.ndarray, box: list[int], texts: list[tuple[int, int, int, int]]) -> bool:
    """Outside its lines of words, ``box`` is mostly one flat colour: a text panel, not a picture."""
    x0, y0, x1, y1 = box
    if x1 <= x0 or y1 <= y0:
        return True
    keep = np.ones((y1 - y0, x1 - x0), dtype=bool)
    for x, y, tw, th in texts:
        a0, b0, a1, b1 = max(x, x0), max(y, y0), min(x + tw, x1), min(y + th, y1)
        if a1 > a0 and b1 > b0:
            keep[b0 - y0:b1 - y0, a0 - x0:a1 - x0] = False
    px = lab[y0:y1, x0:x1][keep]
    if len(px) < 16:
        return True
    mid = np.median(px, axis=0)
    return float((np.linalg.norm(px - mid, axis=1) < TEXT_FLAT).mean()) >= TEXT_FILL


def _words_beside(box: list[int], texts: list[tuple[int, int, int, int]], w: int) -> bool:
    """Lines of words (not a page number) outside the picture: the page is more than it."""
    x0, y0, x1, y1 = box
    for tx, ty, tw, th in texts:
        if tw < WORDS * w:
            continue
        cx, cy = tx + tw / 2, ty + th / 2
        if not (x0 <= cx <= x1 and y0 <= cy <= y1):
            return True
    return False


def _analyse(rgb: np.ndarray, native: tuple[int, int], min_area: float, min_side: int,
             texts: list[tuple[int, int, int, int]], skip: str = "", zone: int = 0, paper: np.ndarray | None = None,
             middle: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """One page (or one half of a two-page scan, ``skip`` its fold side): the result of
    ``analyse`` and, for ``_two_pages``, ``{pieces: [{box, solid}], captions}`` in its pixels:
    every piece of art, small ones too (the whole frame for full-bleed art and sketch sheets),
    and the caption boxes, and ``ink``, its art (after the curve and the edges were wiped).
    ``zone``: the fold's own shadow, wiped whatever it holds; ``paper``: the scan's paper colour;
    ``middle``: a wide page with no fold found, whose middle may hold a fold's shadow."""
    h, w = rgb.shape[:2]
    scale = max(native) / max(w, h)  # page px per analysed px
    res: dict[str, Any] = {"verdict": "none", "regions": [], "captions": [], "sketch_sheet": False,
                           "keep_page": False, "text_page": False, "bg_share": 0.0, "words": 0}
    info: dict[str, Any] = {"pieces": [], "captions": [], "ink": None, "bg": None}
    whole = [{"box": [0, 0, w, h], "solid": 1.0, "whole": True}]
    lab = cv2.cvtColor(cv2.medianBlur(rgb, 3), cv2.COLOR_RGB2LAB).astype(np.float32)  # paper grain goes
    bg, share, thr = _background(lab, skip, paper)
    res["bg_share"] = round(share, 3)
    info["bg"] = bg
    if share < BLEED_BORDER:
        res["verdict"] = "bleed"
        info["pieces"] = whole
        return res, info
    mask = (np.linalg.norm(lab - bg, axis=2) > thr).astype(np.uint8)
    # the blur also wipes out 1 px pencil lines: add back ink of the unblurred page that forms
    # long connected strokes (grain and JPEG noise only make small specks)
    raw = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    mask |= _clean((np.linalg.norm(raw - bg, axis=2) > thr).astype(np.uint8))
    # text on the plain page: captions, not art
    captions = []
    for x, y, bw, bh in texts:
        if 1.0 - float(mask[y:y + bh, x:x + bw].mean()) >= CAPTION_BG:
            captions.append((x, y, bw, bh))
    for x, y, bw, bh in captions:
        mask[max(0, y - 1):y + bh + 1, max(0, x - 1):x + bw + 1] = 0
    res["captions"] = [_frac(c, w, h, xywh=True) for c in captions]
    info["captions"] = captions
    res["words"] = sum(1 for c in captions if c[2] >= WORDS * w)
    if skip:  # the fold's curve first: the edge rule would wipe its shadow without saying how far
        band = min(w, int(FOLD_SHADE * w))
        cols = slice(0, band) if skip == "left" else slice(w - band, w)
        force = slice(0, min(zone, band)) if skip == "left" else slice(band - min(zone, band), band)
        _clear_fold(mask, cols, lab, raw, bg, force)
    elif middle:
        _clear_fold(mask, slice(int((0.5 - MIDDLE) * w), int((0.5 + MIDDLE) * w)), lab, raw, bg)
    _clear_edges(mask)
    info["ink"] = mask.copy()
    gutter = max(2, int(GUTTER * max(w, h)))
    edge = max(2, int(EDGE * max(w, h)))
    parts = [p for p in _parts(mask, gutter) if not (p["line"] and _at_edge(p["box"], mask.shape, edge))]  # scan edges
    total = float(w * h)
    groups = _merge(parts, int(MERGE_GAP * max(w, h)))
    groups = [g for g in groups if not _is_line(g["box"], mask.shape) and not _band(g, mask.shape)]  # rules, lettering
    small = sum(1 for g in groups if SMALL * total <= g["ink"] and _area(g["box"]) < min_area * total)
    groups = [g for g in groups if not (_covered(g["box"], texts) >= TEXT_PANEL and _flat(lab, g["box"], texts))]  # text panels
    groups = [g for g in groups if not _outline(mask, g["box"], g["ink"])]  # empty frames (their words were taken out)
    groups = [g for g in groups if not _type_rows(raw[..., 0], g["box"])]  # columns of small type the OCR missed
    big = [g for g in groups if _area(g["box"]) >= min_area * total
           and min(g["box"][2] - g["box"][0], g["box"][3] - g["box"][1]) * scale >= min_side
           and not _container(g, groups)]
    art = [g for g in groups if any(g is b for b in big) or g["ink"] >= SMALL * total]  # not specks the OCR missed
    info["pieces"] = [{"box": list(g["box"]), "solid": g["solid"], "frame": _container(g, groups)} for g in art]
    if small > SKETCH_COUNT:
        res.update(verdict="sketches", sketch_sheet=True)
        info["pieces"] = [dict(whole[0], sketches=True)]
        return res, info
    if not big:  # a page of text: lines of words and next to no art
        rest = [list(g["box"]) for g in art]
        res["text_page"] = (res["words"] >= TEXT_LINES and _share(rest, [], w, h) < KEEP_PAGE_INK
                            and _lost_piece(rest, [], w, h) < KEEP_PIECE)  # a spot drawing keeps it
        return res, info
    if len(big) == 1 and _area(big[0]["box"]) >= PAGE_ONLY * total and not _words_beside(big[0]["box"], captions, w):
        res["verdict"] = "single"
        return res, info
    pad = int(PAD * max(w, h))
    for g in sorted(big, key=lambda g: (g["box"][1] // max(1, h // 20), g["box"][0])):  # reading order
        x0, y0, x1, y1 = g["box"]
        x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
        fb = _frac([x0, y0, x1, y1], w, h)
        res["regions"].append({"box": fb, "w": max(1, round(fb[2] * native[0])), "h": max(1, round(fb[3] * native[1]))})
    # the area of the art no region shows (line drawings are mostly paper) keeps the page
    rest = [list(g["box"]) for g in groups if not any(g is b for b in big)]
    shown = [list(g["box"]) for g in big]
    res["keep_page"] = _share(rest, shown, w, h) >= KEEP_PAGE_INK or _lost_piece(rest, shown, w, h) >= KEEP_PIECE
    res["verdict"] = "regions"
    return res, info


def _clear_edges(mask: np.ndarray) -> None:
    """Wipe the scan's edges and a fold's shadow: rows or columns at a page edge that are
    nearly all ink, when the dense run ends within ``EDGE_BAND`` (a picture bleeding off the
    edge runs on and is left alone)."""
    h, w = mask.shape
    for axis, n, size in ((0, h, w), (1, w, h)):
        band = max(2, int(EDGE_BAND * max(h, w)))
        if band * 2 >= n:
            continue
        dens = mask.mean(axis=1 - axis) if axis == 0 else mask.mean(axis=0)
        for idx in (range(band + 1), range(n - 1, n - band - 2, -1)):
            run = []
            for i in idx:
                if dens[i] < EDGE_DENSE:
                    break
                run.append(i)
            else:
                continue  # dense all through the band: art
            if run:
                lo, hi = min(run), max(run) + 1
                if axis == 0:
                    mask[lo:hi] = 0
                else:
                    mask[:, lo:hi] = 0


def _clear_fold(mask: np.ndarray, cols: slice, lab: np.ndarray, raw: np.ndarray, bg: np.ndarray,
                force: slice | None = None) -> None:
    """Wipe the book's curve in the columns ``cols`` (beside the fold of a two-page scan, or the
    middle of a wide page): ink of the paper's own tint, light (shaded paper, not dark art) and
    smooth from row to row (above or below: a picture's edge or the scanner's bed is one step);
    light and tint on the unblurred page ``raw`` (a thin stroke is dark there), smoothness on
    the blurred ``lab``; and the columns ``force`` of ``cols`` (the fold's own shadow) whatever
    they hold. Art there has its colours, its darks or its strokes and stays."""
    h = mask.shape[0]
    if h < 3 or cols.stop - cols.start < 1:
        return
    lum = lab[:, cols, 0]
    tint = np.linalg.norm(raw[:, cols, 1:] - bg[1:], axis=2)
    step = np.abs(np.diff(lum, axis=0, prepend=lum[:1]))
    k = FOLD_ROWS_SMOOTH // 2
    cs = np.vstack([np.zeros((1, step.shape[1]), np.float32), np.cumsum(step, axis=0, dtype=np.float32)])
    idx = np.arange(h)
    up = (cs[idx + 1] - cs[np.maximum(0, idx - k)]) / (idx + 1 - np.maximum(0, idx - k))[:, None]
    hi = np.minimum(h, idx + k + 1)
    down = (cs[hi] - cs[idx]) / (hi - idx)[:, None]
    curve = (tint <= FOLD_TINT) & (raw[:, cols, 0] >= FOLD_LIGHT * bg[0]) & (np.minimum(up, down) <= FOLD_GRAIN)
    if force is not None:
        curve[:, force] = True
    sub = mask[:, cols]
    sub[curve] = 0


def _band(g: dict[str, Any], shape: tuple[int, ...]) -> bool:
    """A band of lettering along the page's edge (a title set sideways down the margin): loose
    art far longer than wide, narrow, in many pieces, by the edge. A long drawing in one piece,
    or a row of sketches inside the page, is art."""
    h, w = shape[:2]
    x0, y0, x1, y1 = g["box"]
    bw, bh = x1 - x0, y1 - y0
    if g["solid"] >= SOLID or g["n"] < BAND_PARTS or max(bw, bh) < BAND_ASPECT * max(1, min(bw, bh)):
        return False
    if min(bw, bh) > BAND_WIDTH * max(h, w):
        return False
    m = BAND_EDGE * max(h, w)
    return bool(x0 <= m or y0 <= m or w - x1 <= m or h - y1 <= m)


def _at_edge(box: list[int], shape: tuple[int, ...], edge: int) -> bool:
    """A line running along the page edge (the edge of the scan, the fold's shadow)."""
    h, w = shape[:2]
    x0, y0, x1, y1 = box
    if x1 - x0 < y1 - y0:  # upright
        return x0 <= edge or x1 >= w - edge
    return y0 <= edge or y1 >= h - edge


def _clip(t: Any, w: int, h: int) -> tuple[int, int, int, int] | None:
    """A text box (x, y, w, h) cut to the page; None if nothing of it is on the page."""
    x0, y0 = max(0, int(t[0])), max(0, int(t[1]))
    x1, y1 = min(w, int(t[0]) + int(t[2])), min(h, int(t[1]) + int(t[3]))
    return (x0, y0, x1 - x0, y1 - y0) if x1 > x0 and y1 > y0 else None


def _clean(mask: np.ndarray) -> np.ndarray:
    """Drop specks of noise (scan grain, JPEG artefacts) without blurring thin lines away."""
    n, lbl, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if n <= 1:
        return mask
    keep = stats[:, cv2.CC_STAT_AREA] >= SPECK_PX
    keep[0] = False
    return keep[lbl].astype(np.uint8)


def _area(box: list[int]) -> int:
    return (box[2] - box[0]) * (box[3] - box[1])
