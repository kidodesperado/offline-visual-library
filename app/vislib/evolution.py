"""Design-evolution groups: the same composition drawn in stages (sketch, value study, final)
on nearby pages of a book.

Works on the pictures' thumbnails (400 px), so it needs no page renders, and on the
pictures' embeddings when they have them.

A pair of pictures is a candidate when they are at most two pages apart, do not overlap on a
page, have a similar frame and are in different stages (a line sketch, a monochrome value
study, a colour picture): colour versions of one design and pictures in one style are too
alike in layout to tell apart from real stages without embeddings. The score adds

* how close the middle of the two pictures is (luminance at 16 x 16 plus edge strength at
  32 x 32, the wider picture also tried cropped to the other's frame): templates and series
  share frames and titles, a design and its final share what is in the middle; and
* how much the whole layout (edges + edge orientations) stands out against every other
  picture of the book (a z-score): wide landscapes all look alike to coarse features.

The embeddings (cosine of the two vectors, and how much it stands out against the book: its
own z-score) add pairs the layout misses: a sketch and its painting share content more than
edges. A pair is automatic when either measure is sure (layout score >= AUTO, or embedding
cosine >= EMB_AUTO standing out by EMB_Z); possible pairs for the review screen are layout
pairs the embeddings do not contradict plus embedding pairs from EMB_POSSIBLE. Measured on
186 labelled pairs of the whole library.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

STAGES = ("Sketch", "Value study", "Final")  # tag values (facet Stage), in this order
PAGES = 2  # candidates at most this many pages apart
FRAME = 0.3  # |log aspect ratio| of two regions; whole pages and spreads may frame a picture otherwise
FRAME_PAGE = 0.55
DISTINCT = 1.5  # z-score floor
Z_WEIGHT = 0.15
AUTO = 1.5  # score of a group made automatically
POSSIBLE = 1.2  # listed for the review screen (2.8)
INK = 0.04  # pictures with less ink than this are not compared
FEW = 8  # with fewer pictures the book's own background is guessed
GUESS = (0.9, 0.25)
EMB_AUTO = 0.94  # embedding cosine of an automatic pair ...
EMB_Z = 2.5  # ... standing out this much against the book's other pictures
EMB_ALONE = 0.95  # books with fewer than FEW embedded pictures: cosine alone
EMB_POSSIBLE = 0.90  # embedding pairs listed for the review screen
EMB_AGREE = 0.80  # layout pairs listed only if the embeddings are at least this close


def trim(rgb: np.ndarray) -> np.ndarray:
    """Cut away plain margins (the border's colour) so a picture framed on a page compares by
    its art; the largest block of art, if it is not tiny."""
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    h, w = lab.shape[:2]
    if h < 8 or w < 8:
        return rgb
    border = np.concatenate([lab[:3].reshape(-1, 3), lab[-3:].reshape(-1, 3),
                             lab[:, :3].reshape(-1, 3), lab[:, -3:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    if np.mean(np.linalg.norm(border - bg, axis=1) < 12) < 0.6:
        return rgb  # art up to the edge
    ink = (np.linalg.norm(lab - bg, axis=2) > 18).astype(np.uint8)
    k = max(3, int(0.04 * max(h, w)))
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(ink)
    if n <= 1:
        return rgb
    j = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    x, y, ww, hh = (int(v) for v in st[j, :4])
    if ww * hh < 0.08 * w * h or ww < 8 or hh < 8:
        return rgb
    return rgb[y:y + hh, x:x + ww]


def stage_of(rgb: np.ndarray) -> tuple[int, float]:
    """(stage index into STAGES, share of the picture that is not paper)."""
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    light = lab[..., 0] * 100 / 255
    chroma = np.hypot(lab[..., 1] - 128, lab[..., 2] - 128)
    paper = light > np.percentile(light, 95) - 8
    inkm = ~paper
    ink = float(inkm.mean())
    k = max(3, int(round(rgb.shape[1] / 80)))
    filled = float(cv2.morphologyEx(inkm.astype(np.uint8), cv2.MORPH_OPEN, np.ones((k, k), np.uint8)).mean())
    if paper.mean() > 0.45 and filled < 0.45 * max(ink, 1e-6):
        return 0, ink  # lines on paper
    colourful = float((chroma[inkm] > 14).mean()) if inkm.any() else 0.0
    return (1 if colourful < 0.15 else 2), ink


def _grey(rgb: np.ndarray, n: int) -> np.ndarray:
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    return cv2.resize(g, (n, n), interpolation=cv2.INTER_AREA)


def _unit(v: np.ndarray) -> np.ndarray:
    v = v.ravel().astype(np.float32)
    v = v - v.mean()
    return v / (np.linalg.norm(v) + 1e-9)


def layout(rgb: np.ndarray) -> np.ndarray:
    """Whole-picture layout: edge strength at 32 x 32 and edge orientations in 8 x 8 cells;
    the dot product of two is edge correlation + orientation cosine (-1 .. 2)."""
    g = cv2.GaussianBlur(_grey(rgb, 128), (0, 0), 1.2)
    gx, gy = cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1)
    mag = np.hypot(gx, gy)
    ang = np.arctan2(gy, gx) % np.pi
    e = _unit(cv2.GaussianBlur(cv2.resize(mag, (32, 32), interpolation=cv2.INTER_AREA), (0, 0), 1.0))
    bins = np.minimum((ang / np.pi * 6).astype(int), 5)
    hog = np.stack([cv2.resize(np.where(bins == k, mag, 0), (8, 8), interpolation=cv2.INTER_AREA)
                    for k in range(6)], -1)
    hog /= np.linalg.norm(hog, axis=2, keepdims=True) + 1e-3 * (hog.sum() / 64 + 1e-6)
    hog = hog.ravel()
    return np.concatenate([e, hog / (np.linalg.norm(hog) + 1e-9)])


def middle(rgb: np.ndarray, margin: float = 0.18) -> np.ndarray:
    """The middle of a picture: luminance at 16 x 16 and edge strength at 32 x 32 (-2 .. 2)."""
    h, w = rgb.shape[:2]
    c = rgb[int(margin * h):max(int(margin * h) + 1, int((1 - margin) * h)),
            int(margin * w):max(int(margin * w) + 1, int((1 - margin) * w))]
    g = cv2.GaussianBlur(_grey(c, 128), (0, 0), 1.2)
    mag = np.hypot(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
    return np.concatenate([_unit(_grey(c, 16)), _unit(cv2.resize(mag, (32, 32), interpolation=cv2.INTER_AREA))])


def crops(rgb: np.ndarray, aspect: float, n: int = 3) -> list[np.ndarray]:
    """``n`` crops of ``rgb`` to ``aspect`` (w/h), from one end to the other."""
    h, w = rgb.shape[:2]
    if w / h > aspect:
        cw = max(1, int(round(h * aspect)))
        return [rgb[:, int(o * (w - cw)):int(o * (w - cw)) + cw] for o in np.linspace(0, 1, n)]
    ch = max(1, int(round(w / aspect)))
    return [rgb[int(o * (h - ch)):int(o * (h - ch)) + ch] for o in np.linspace(0, 1, n)]


def describe(rgb: np.ndarray) -> dict[str, Any] | None:
    """What the comparison needs of one picture (``None``: nothing to compare)."""
    if rgb.ndim != 3 or min(rgb.shape[:2]) < 8:
        return None
    art = trim(rgb)
    stage, ink = stage_of(art)
    if ink < INK:
        return None
    return {"img": art, "aspect": art.shape[1] / art.shape[0], "stage": stage,
            "layout": layout(art), "middle": middle(art)}


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Do two pictures lie on the same spot? Boxes compare only in the same frame: the same
    page, or the same two-page spread."""
    if not set(a["pages"]) & set(b["pages"]):
        return False
    if a.get("box") is None or b.get("box") is None or sorted(a["pages"]) != sorted(b["pages"]):
        return True  # a whole page or spread, or a picture of a spread against one of its pages
    ax, ay, aw, ah = a["box"]
    bx, by, bw, bh = b["box"]
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    return ix * iy > 0.3 * min(aw * ah, bw * bh)


def _emb(pics: list[dict[str, Any]]) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray | None]:
    """Cosine matrix of the pictures' vectors (NaN where one has none) and each picture's
    mean and spread against the others (None: too few vectors for a z-score)."""
    vec = [p.get("vec") for p in pics]
    have = [k for k, v in enumerate(vec) if v is not None]
    if len(have) < 2:
        return None, None, None
    m = np.stack([np.asarray(vec[k], dtype=np.float32).reshape(-1) for k in have])
    m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)  # cosine, as search uses (not centred)
    sim = np.full((len(pics), len(pics)), np.nan, dtype=np.float32)
    sim[np.ix_(have, have)] = m @ m.T
    if len(have) < FEW:
        return sim, None, None
    sub = m @ m.T
    off = ~np.eye(len(have), dtype=bool)
    mu = np.full(len(pics), np.nan, dtype=np.float32)
    sd = np.full(len(pics), np.nan, dtype=np.float32)
    mu[have] = [sub[r][off[r]].mean() for r in range(len(have))]
    sd[have] = [sub[r][off[r]].std() + 1e-3 for r in range(len(have))]
    return sim, mu, sd


def _emb_score(e: float) -> float:
    """An embedding cosine on the layout score's scale (EMB_POSSIBLE -> POSSIBLE, EMB_AUTO ->
    AUTO), so the review screen ranks both kinds of pairs together."""
    return POSSIBLE + (AUTO - POSSIBLE) * (e - EMB_POSSIBLE) / (EMB_AUTO - EMB_POSSIBLE)


def pairs(pics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Scored candidate pairs of ``pics`` (each: id, pages [n...], box or None, region bool,
    the fields of describe() and optionally "vec", the picture's embedding). Returns
    {"a", "b" (indexes), "auto", "score", "middle", "z", "emb", "ez"} for every automatic or
    possible pair, automatic ones first, then by score."""
    n = len(pics)
    if n < 2:
        return []
    lay = np.stack([p["layout"] for p in pics])
    sim = lay @ lay.T
    if n >= FEW:
        off = ~np.eye(n, dtype=bool)
        mu = np.array([sim[i][off[i]].mean() for i in range(n)])
        sd = np.array([sim[i][off[i]].std() for i in range(n)]) + 1e-3
    else:
        mu, sd = np.full(n, GUESS[0]), np.full(n, GUESS[1])
    esim, emu, esd = _emb(pics)
    out = []
    for i in range(n):
        a = pics[i]
        for j in range(i + 1, n):
            b = pics[j]
            if a["stage"] == b["stage"]:
                continue
            if min(abs(x - y) for x in a["pages"] for y in b["pages"]) > PAGES or _overlap(a, b):
                continue
            frame = abs(float(np.log(a["aspect"] / b["aspect"])))
            if frame > (FRAME if a["region"] and b["region"] else FRAME_PAGE):
                continue
            e = None if esim is None or np.isnan(esim[i, j]) else float(esim[i, j])
            ez = None
            if e is not None and emu is not None and esd is not None and not np.isnan(emu[i] + emu[j]):
                ez = min((e - float(emu[i])) / float(esd[i]), (e - float(emu[j])) / float(esd[j]))
            s = float(sim[i, j])
            wide, narrow = (a, b) if a["aspect"] > b["aspect"] else (b, a)
            cut = crops(wide["img"], narrow["aspect"]) if frame > 0.08 else []
            if cut:
                s = max([s] + [float(layout(c) @ narrow["layout"]) for c in cut])
            z = min((s - mu[i]) / sd[i], (s - mu[j]) / sd[j])
            score, mid = None, None
            if z >= DISTINCT:
                mid = max([float(narrow["middle"] @ wide["middle"])] + [float(narrow["middle"] @ middle(c)) for c in cut])
                score = mid + Z_WEIGHT * float(z)
            by_layout = score is not None and score >= AUTO
            by_emb = e is not None and (e >= EMB_ALONE if ez is None else (e >= EMB_AUTO and ez >= EMB_Z))
            maybe = (score is not None and score >= POSSIBLE and (e is None or e >= EMB_AGREE)) or (
                e is not None and e >= EMB_POSSIBLE and (ez is None or ez >= EMB_Z))
            if not (by_layout or by_emb or maybe):
                continue
            stands_out = e is not None and (ez is None or ez >= EMB_Z)  # a cosine every picture shares ranks nothing
            best = max(x for x in (score, _emb_score(e) if stands_out else None, POSSIBLE) if x is not None)  # type: ignore[arg-type]
            auto = by_layout or by_emb
            if not auto:
                best = min(best, AUTO - 0.001)  # the review list stays below the automatic bar
            out.append({"a": i, "b": j, "auto": auto, "score": round(best, 3),
                        "middle": None if mid is None else round(mid, 3), "z": round(float(z), 2),
                        "emb": None if e is None else round(e, 4), "ez": None if ez is None else round(ez, 2)})
    out.sort(key=lambda x: (not x["auto"], -x["score"]))
    return out


def groups(pics: list[dict[str, Any]], scored: list[dict[str, Any]]) -> list[list[int]]:
    """Pictures joined by automatic pairs, each group ordered sketch -> final,
    then by page and position."""
    parent = list(range(len(pics)))

    def root(k: int) -> int:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for x in scored:
        if x["auto"]:
            parent[root(x["a"])] = root(x["b"])
    found: dict[int, list[int]] = {}
    for k in range(len(pics)):
        found.setdefault(root(k), []).append(k)
    out = []
    for members in found.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda k: (pics[k]["stage"], min(pics[k]["pages"]),
                                    (pics[k].get("box") or (0, 0, 0, 0))[1], (pics[k].get("box") or (0, 0, 0, 0))[0]))
        out.append(members)
    out.sort(key=lambda m: min(min(pics[k]["pages"]) for k in m))
    return out
