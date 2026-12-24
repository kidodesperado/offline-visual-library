"""Two-page spreads: which facing pages show one picture.

A painting printed across two pages continues over the seam: the right edge of the left
page and the left edge of the right page show the same rows of the same picture. Each page
is shrunk to ``SEAM_H`` px high and only thin strips at its edges are kept. A seam is scored
by how well the two edge columns' fine structure (luminance along the rows, with the slow
shading taken out) correlates, allowing a few px lost in the gutter of a scanned book and a
small vertical shift. Plain seams (paper, one flat colour) prove nothing, and pictures that
merely line up in rows (same edges, different colours) are told apart by the colour jump
across the seam. Pages pair greedily, strongest seam first, so a missing or extra page in
a scanned book (its odd/even order changes) does not matter.

The second half (``merge_halves``) puts the pictures of a spread's two pages together: the
pieces of one picture cut by the seam become one region of the spread.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

SEAM_H = 400             # px: pages are compared at this height
GUTTER_LOSS = 0.03       # share of the page width a scan may lose in the gutter
SHIFT = 0.015            # share of the height two scanned pages may be shifted by
WIDE = 1.3               # a page this wide (w/h) is a stored spread already: never paired
ASPECT_MATCH = 0.06      # facing pages have the same shape (relative difference)
STRONG = 0.60            # seam correlation for an automatic spread
POSSIBLE = 0.40          # ... for a "possible spread" the user decides on
ART = 0.20               # share of the seam that must differ from its plain colour
JUMP = 6.0               # colour jump allowed across the seam beyond the page's own variation
JUMP_POSSIBLE = 12.0
LIGHT_JUMP = 40.0        # lightness jump allowed for an automatic spread (scans shade the gutter)
PLAIN = 10.0             # Lab distance: a seam pixel this close to the seam's median colour is plain
FLAT = 0.8               # a column whose fine structure is weaker than this carries nothing
SEAM_TOUCH = 0.02        # a picture this close to the seam (share of its page width) touches it
SEAM_OVERLAP = 0.5       # pieces of one picture overlap vertically this much (of the smaller)
SINGLE = 0.60            # one picture covering this share of the spread: the spread is the picture


def strips(rgb: np.ndarray) -> dict[str, Any] | None:
    """The edge strips of one page (RGB uint8, any size) as Lab at ``SEAM_H`` px high:
    ``left`` and ``right`` (column 0 = the page edge, inwards), and the page's aspect."""
    h, w = rgb.shape[:2]
    if h < 8 or w < 8:
        return None
    sw = max(1, round(w * SEAM_H / h))
    small = cv2.resize(rgb, (sw, SEAM_H), interpolation=cv2.INTER_AREA)
    g = min(sw, max(4, round(GUTTER_LOSS * sw)) + 4)
    lab = cv2.cvtColor(np.ascontiguousarray(small), cv2.COLOR_RGB2LAB).astype(np.float32)
    return {"left": np.ascontiguousarray(lab[:, :g]), "right": np.ascontiguousarray(lab[:, ::-1][:, :g]),
            "aspect": w / h}


def _fine(a: np.ndarray) -> np.ndarray:
    """Fine structure of each column (rows x columns): the slow change (shading) taken out."""
    b = max(9, SEAM_H // 20) | 1
    return a - cv2.blur(a, (1, b))


def _plain(col: np.ndarray) -> float:
    med = np.median(col, axis=0)
    return float((np.linalg.norm(col - med, axis=1) < PLAIN).mean())


def seam(left_page: dict[str, Any], right_page: dict[str, Any]) -> dict[str, float]:
    """How well the right edge of ``left_page`` continues into the left edge of
    ``right_page`` (both from ``strips``): ``cc`` correlation of the fine structure (best
    gutter loss and shift), ``jump``/``light`` colour and lightness change across the seam,
    ``inner`` the colour change over the same distance inside the page, ``art`` share of the
    seam that is not plain."""
    la, lb = left_page["right"], right_page["left"]
    n = SEAM_H
    g = min(la.shape[1], lb.shape[1], max(1, round(GUTTER_LOSS * SEAM_H * min(left_page["aspect"],
                                                                                right_page["aspect"]))) + 1)
    fa, fb = _fine(la[:, :g, 0]), _fine(lb[:, :g, 0])
    s = max(2, round(SHIFT * n))
    y = fb[s:n - s]
    ys = y.std(0)
    yz = (y - y.mean(0)) / (ys + 1e-6)
    best = (-1.0, 0, 0, 0)
    for dy in range(-s, s + 1):
        x = fa[s + dy:n - s + dy]
        xs = x.std(0)
        xz = (x - x.mean(0)) / (xs + 1e-6)
        c = xz.T @ yz / x.shape[0]  # left column i (from the seam) against right column j
        c = np.where((xs[:, None] > FLAT) & (ys[None, :] > FLAT), c, -1.0)
        i, j = np.unravel_index(int(np.argmax(c)), c.shape)
        if c[i, j] > best[0]:
            best = (float(c[i, j]), int(i), int(j), dy)
    cc, i, j, dy = best
    ca = la[max(0, dy):n + min(0, dy), i]
    cb = lb[max(0, -dy):n + min(0, -dy), j]
    k = min(la.shape[1] - 1, i + 3)
    return {"cc": round(max(0.0, cc), 3),
            "jump": round(float(np.median(np.linalg.norm(ca[:, 1:] - cb[:, 1:], axis=1))), 2),
            "light": round(abs(float(np.median(ca[:, 0]) - np.median(cb[:, 0]))), 2),
            "inner": round(float(np.median(np.linalg.norm(la[:, i, 1:] - la[:, k, 1:], axis=1))), 2),
            "art": round(1.0 - max(_plain(la[:, i]), _plain(lb[:, j])), 3)}


def strong(s: dict[str, float]) -> bool:
    return (s["cc"] >= STRONG and s["art"] >= ART and s["jump"] <= 2 * s["inner"] + JUMP
            and s["light"] <= LIGHT_JUMP)


def possible(s: dict[str, float]) -> bool:
    return s["cc"] >= POSSIBLE and s["art"] >= ART and s["jump"] <= 2 * s["inner"] + JUMP_POSSIBLE


def facing(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    """Could these two pages face each other (both single pages of the same shape)?"""
    if a is None or b is None or a["aspect"] > WIDE or b["aspect"] > WIDE:
        return False
    return abs(a["aspect"] - b["aspect"]) / max(a["aspect"], b["aspect"]) <= ASPECT_MATCH


def pair(edges: list[dict[str, Any] | None], decided: dict[tuple[int, int], bool] | None = None
         ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Spreads of a book from its pages' ``strips`` (in page order; None for a page that is
    no single page). Returns (spreads, possible spreads), each ``{"l", "r", "score", "how"}``
    with 0-based page indexes. ``decided`` holds the user's decisions by index pair: True
    joins the two pages whatever their seam, False keeps them apart. A page is in at most one
    spread; the user's joins come first, then the strongest seams."""
    decided = decided or {}
    scores: dict[tuple[int, int], dict[str, float]] = {}
    for k in range(len(edges) - 1):
        if facing(edges[k], edges[k + 1]):
            scores[(k, k + 1)] = seam(edges[k], edges[k + 1])  # type: ignore[arg-type]
    used: set[int] = set()
    out: list[dict[str, Any]] = []
    for (a, b), join in sorted(decided.items()):
        if join and b == a + 1 and 0 <= a and b < len(edges) and not {a, b} & used:
            out.append({"l": a, "r": b, "score": scores.get((a, b)), "how": "user"})
            used |= {a, b}
    auto = sorted(pr for pr, s in scores.items() if strong(s) and decided.get(pr) is not False
                  and pr[0] not in used and pr[1] not in used)
    for a, b in _choose(auto, scores):
        out.append({"l": a, "r": b, "score": scores[(a, b)], "how": "auto"})
        used |= {a, b}
    maybe = [{"l": a, "r": b, "score": s, "how": "possible"} for (a, b), s in sorted(scores.items())
             if a not in used and b not in used and (a, b) not in decided and (strong(s) or possible(s))]
    return sorted(out, key=lambda x: x["l"]), maybe


def _choose(cands: list[tuple[int, int]], scores: dict[tuple[int, int], dict[str, float]]) -> list[tuple[int, int]]:
    """Strong seams that share a page compete (pages 4-5, 5-6, 6-7 all strong). In each run
    of competing pairs keep the choice with the most spreads, then the most in the book's
    usual order (the left page's odd/even of most strong seams), then the strongest seams.
    A background texture running over three pages must not win over the two real spreads
    beside it."""
    if not cands:
        return []
    odd = sum(a % 2 for a, _ in cands)
    usual = 1 if odd * 2 > len(cands) else 0
    runs: list[list[tuple[int, int]]] = []
    for pr in cands:
        if runs and pr[0] == runs[-1][-1][0] + 1:
            runs[-1].append(pr)
        else:
            runs.append([pr])
    out: list[tuple[int, int]] = []
    for run in runs:
        # best[i]: (spreads, in the usual order, sum of correlation) and the pairs, over run[:i]
        best: list[tuple[tuple[float, float, float], list[tuple[int, int]]]] = [((0, 0, 0.0), [])]
        for i, pr in enumerate(run):
            skip = best[i]
            base = best[i - 1] if i >= 1 else best[0]
            gain = (1, int(pr[0] % 2 == usual), scores[pr]["cc"])
            take = (tuple(x + y for x, y in zip(base[0], gain)), base[1] + [pr])
            best.append(max(skip, take, key=lambda t: t[0]))  # type: ignore[arg-type]
        out.extend(best[-1][1])
    return out


# ------------------------------------------------------------------ pictures of a spread


def _touch(box: list[float], side: str) -> bool:
    return box[0] + box[2] >= 1.0 - SEAM_TOUCH if side == "right" else box[0] <= SEAM_TOUCH


def _overlap(a: list[float], b: list[float]) -> bool:
    top, bottom = max(a[1], b[1]), min(a[1] + a[3], b[1] + b[3])
    return bottom - top >= SEAM_OVERLAP * min(a[3], b[3])


def merge_halves(left: list[list[float]], right: list[list[float]], wl: float, wr: float
                 ) -> dict[str, Any]:
    """Put the pictures of a spread's two pages together. ``left``/``right`` are picture
    boxes (x, y, w, h as fractions of their page; a page that is one picture gives
    [0, 0, 1, 1]); ``wl``/``wr`` the pages' widths at the same height. Pieces touching the
    seam that overlap vertically are one picture. Returns ``{"merged": [{"box", "left",
    "right"}], "single": bool}``: merged boxes as fractions of the spread with the indexes
    of the pieces they are made of; ``single`` when one of them covers ``SINGLE`` of the
    spread (the spread itself is that picture)."""
    total = wl + wr
    lt = [k for k, b in enumerate(left) if _touch(b, "right")]
    rt = [k for k, b in enumerate(right) if _touch(b, "left")]
    groups: list[tuple[set[int], set[int]]] = []
    for i in lt:  # pieces that face each other across the seam, chained (a picture may be in strips)
        for j in rt:
            if _overlap(left[i], right[j]):
                for g in groups:
                    if i in g[0] or j in g[1]:
                        g[0].add(i)
                        g[1].add(j)
                        break
                else:
                    groups.append(({i}, {j}))
    joined = True
    while joined:  # two chains that share a piece are one picture
        joined = False
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                if groups[a][0] & groups[b][0] or groups[a][1] & groups[b][1]:
                    groups[a][0].update(groups[b][0])
                    groups[a][1].update(groups[b][1])
                    del groups[b]
                    joined = True
                    break
            if joined:
                break
    merged = []
    for li, ri in groups:
        xs = [left[i][0] * wl for i in li] + [wl + right[j][0] * wr for j in ri]
        xe = [(left[i][0] + left[i][2]) * wl for i in li] + [wl + (right[j][0] + right[j][2]) * wr for j in ri]
        ys = [left[i][1] for i in li] + [right[j][1] for j in ri]
        ye = [left[i][1] + left[i][3] for i in li] + [right[j][1] + right[j][3] for j in ri]
        box = [min(xs) / total, max(0.0, min(ys)), (max(xe) - min(xs)) / total, min(1.0, max(ye)) - max(0.0, min(ys))]
        merged.append({"box": [round(v, 5) for v in box], "left": sorted(li), "right": sorted(ri)})
    merged.sort(key=lambda m: (m["box"][1], m["box"][0]))
    single = any(m["box"][2] * m["box"][3] >= SINGLE for m in merged)
    return {"merged": merged, "single": single}
