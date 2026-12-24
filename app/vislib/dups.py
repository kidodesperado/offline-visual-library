"""Near-duplicate groups: the same picture in several places,
across sources and inside them (a film still that is also printed in an artbook, a page
scanned twice), shown as "Also in" in the detail view.

How a pair is found and checked, measured on 246 labelled pairs and checked on 80 pairs of
the real result (two labellers each):

1. Candidates: every two visible pictures whose embeddings are close (cosine >= ``COS_MIN``)
   and whose pHashes are within ``HAM_MAX`` bits (15k pairs in 75k pictures). Neither
   measure alone tells the same picture from a nearby frame of the same shot (both are as
   high). No "k nearest" cap: a cap is one-sided (B among A's nearest, not A among B's),
   so a refresh of A alone would not find what a full run finds.
2. Pixel check on the two thumbnails: ORB features matched, a RANSAC homography aligns one
   onto the other (pictures too plain for features but of the same shape are laid on each
   other as they are; blank pages never are), and the overlap is compared in 16 px blocks
   (edge blocks and thin pictures included): normalised grey levels
   (the 95th percentile and the worst block) and the colour of each block (95th percentile
   and worst). The same picture, resized, cropped, re-compressed or with a border, matches
   everywhere; a frame where something moved, a number that changed, a map with another
   range coloured in, differs in some blocks.
3. Groups: the pairs that pass are joined (union-find) and stored as ``dup_groups`` /
   ``dup_members``. Pictures of the same book page are never paired (a page, its spread
   and the pictures cut from it are one place, not "also in").

``refresh`` runs as a sweep when a processing run drained its queue. It is incremental:
``dup_seen`` remembers each picture's signature (its vector's time, its thumbnail's
version, its pHash) from the last search, so only new or changed pictures are searched
again (against the whole library) and pictures that left lose their checks. Each check in
``dup_checks`` carries both pictures' signatures, so it stays valid until one of them
changes, and a refresh that was stopped keeps every check it finished. A check that could
not run (a thumbnail missing, an error) is tried again by the next ``TRIES - 1`` refreshes,
then kept as "not the same". A new rule (``VERSION``) or another embedding model starts over.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

import numpy as np

from . import config, db, jobs, vectors

LOG = logging.getLogger(__name__)

VERSION = "v3"  # the rule: changing a threshold below re-checks every pair
COS_MIN = 0.85  # candidates: embedding cosine at least this ...
HAM_MAX = 20  # ... and pHashes at most this many bits apart
MIN_INLIERS = 20  # the pixel check: features that agree on one alignment ...
RATIO_MIN = 0.8  # ... as a share of the good matches ...
COVER_MIN = 0.6  # ... the aligned picture covers this much of the other ...
P95_MAX = 0.47  # ... grey difference (z-scores) of the 95th-percentile block ...
PMAX_MAX = 0.9  # ... and of the worst block (a figure that moved, a number that changed) ...
C95_MAX = 12.0  # ... colour difference (a*b* distance) of the 95th-percentile block ...
CMAX_MAX = 18.0  # ... and of the worst block (a map with another range coloured in)
SHAPE_TOL = 0.02  # too plain for features: laid on each other when the shapes agree this well ...
PLAIN_MAX = 0.2  # ... and then every block must agree this well (grey; render stages of a dark picture differ more)
BLANK_STD = 6.0  # a picture whose grey levels vary less than this is blank (an empty page): never paired
BLOCK = 16
CHUNK = 256  # rows per matrix product (256 x 75k float32: 77 MB, and a same-size mask)
TRIES = 3  # a check that could not run is tried this many times
STATE_KEY = "dups:rule"

SayFn = Callable[[str], None]


# ------------------------------------------------------------------ the pixel check

def _decode(item_id: int) -> Any:
    import cv2  # noqa: PLC0415

    from .stages import media  # noqa: PLC0415

    try:
        raw = media.thumb_bytes(item_id)
    except OSError:
        return None
    return cv2.imdecode(np.frombuffer(raw[0], np.uint8), cv2.IMREAD_COLOR) if raw and raw[0] else None


def _blocks(d: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Mean of ``d`` per block of the overlap ``mask``: BLOCK x BLOCK, narrower along a side
    shorter than BLOCK; the blocks at the right and bottom edges count too."""
    bh, bw = min(BLOCK, d.shape[0]), min(BLOCK, d.shape[1])
    ph, pw = -d.shape[0] % bh, -d.shape[1] % bw
    v = np.pad(np.where(mask, d, np.nan), ((0, ph), (0, pw)), constant_values=np.nan)
    inside = np.pad(np.ones(d.shape, bool), ((0, ph), (0, pw)))
    gh, gw = v.shape[0] // bh, v.shape[1] // bw
    b = v.reshape(gh, bh, gw, bw)
    cnt = np.sum(np.isfinite(b), axis=(1, 3))
    room = np.sum(inside.reshape(gh, bh, gw, bw), axis=(1, 3))
    s = np.nansum(b, axis=(1, 3))
    ok = (cnt * 2 >= room) & (cnt >= 4)  # blocks at least half inside the overlap
    return (s[ok] / cnt[ok]).ravel()


def _plain(ga: np.ndarray, gb: np.ndarray) -> np.ndarray | None:
    """Pictures too plain (or too thin) for features: if their shapes agree, lay one on the
    other as it is (scaled to the same size); else nothing."""
    ra, rb = ga.shape[1] / ga.shape[0], gb.shape[1] / gb.shape[0]
    if abs(ra - rb) > SHAPE_TOL * max(ra, rb):
        return None
    return np.array([[ga.shape[1] / gb.shape[1], 0, 0], [0, ga.shape[0] / gb.shape[0], 0], [0, 0, 1]], np.float64)


def compare(a_id: int, b_id: int) -> dict[str, Any]:
    """The pixel check of two pictures' thumbnails: its measures and ``same``. ``why`` says
    why it could not decide; ``retry`` marks a check that should run again later."""
    import cv2  # noqa: PLC0415

    ca, cb = _decode(a_id), _decode(b_id)
    if ca is None or cb is None:
        return {"same": False, "why": "no thumbnail", "retry": True}
    ga, gb = cv2.cvtColor(ca, cv2.COLOR_BGR2GRAY), cv2.cvtColor(cb, cv2.COLOR_BGR2GRAY)
    orb = cv2.ORB_create(1500)
    ka, da = orb.detectAndCompute(ga, None)
    kb, dbb = orb.detectAndCompute(gb, None)
    hm = None
    out: dict[str, Any] = {}
    if da is not None and dbb is not None and len(ka) >= 8 and len(kb) >= 8:
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(dbb, da, k=2)
        good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.8 * p[1].distance]
        if len(good) >= 8:
            src = np.float32([kb[m.queryIdx].pt for m in good])
            dst = np.float32([ka[m.trainIdx].pt for m in good])
            hm, inl = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
            if hm is not None and inl is not None:
                n_in = int(inl.sum())
                out = {"inliers": n_in, "ratio": round(n_in / len(good), 3)}
            else:
                hm = None
        else:
            out = {"good": len(good)}
    if hm is None:
        if min(float(ga.std()), float(gb.std())) < BLANK_STD:
            return {**out, "same": False, "why": "blank"}
        hm = _plain(ga, gb)
        if hm is None:
            return {**out, "same": False, "why": "no alignment"}
        out = {**out, "how": "plain", "inliers": MIN_INLIERS, "ratio": 1.0}
    size = (ga.shape[1], ga.shape[0])
    warped = cv2.warpPerspective(gb, hm, size)
    mask = cv2.warpPerspective(np.full(gb.shape, 255, np.uint8), hm, size) > 250
    cover = float(mask.mean())
    out["cover"] = round(cover, 3)
    if int(mask.sum()) < min(1000, mask.size // 2):
        return {**out, "same": False, "why": "no overlap"}
    a = ga.astype(np.float32)
    w = warped.astype(np.float32)
    za = (a - a[mask].mean()) / (a[mask].std() + 1e-3)
    zw = (w - w[mask].mean()) / (w[mask].std() + 1e-3)
    grey = _blocks(np.abs(za - zw), mask)
    la = cv2.cvtColor(ca, cv2.COLOR_BGR2LAB).astype(np.float32)
    lb = cv2.warpPerspective(cv2.cvtColor(cb, cv2.COLOR_BGR2LAB), hm, size).astype(np.float32)
    chroma = _blocks(np.hypot(la[..., 1] - lb[..., 1], la[..., 2] - lb[..., 2]), mask)
    if not grey.size or not chroma.size:
        return {**out, "same": False, "why": "no overlap"}
    out.update(p95=round(float(np.percentile(grey, 95)), 3), pmax=round(float(grey.max()), 3),
               c95=round(float(np.percentile(chroma, 95)), 1), cmax=round(float(chroma.max()), 1))
    out["same"] = bool(out["inliers"] >= MIN_INLIERS and out["ratio"] >= RATIO_MIN and cover >= COVER_MIN
                       and out["p95"] <= P95_MAX and out["pmax"] <= PMAX_MAX and out["c95"] <= C95_MAX
                       and out["cmax"] <= CMAX_MAX and (out.get("how") != "plain" or out["pmax"] <= PLAIN_MAX))
    return out


# ------------------------------------------------------------------ candidates

def _ham(a: int, b: int) -> int:
    return int(bin((a ^ b) & 0xFFFFFFFFFFFFFFFF).count("1"))


Places = dict[int, tuple[int | None, frozenset[int]]]


def _places(conn: sqlite3.Connection, ids: Iterable[int] | None = None) -> Places:
    """Per book picture: its book file and the pages it shows (a spread shows two). Only
    ``ids`` when given."""
    out: Places = {}
    sql = ("SELECT i.id, i.kind, i.source_file_id, i.page_no, p.kind AS pkind, p.page_no AS ppage FROM items i "
           "LEFT JOIN items p ON p.id = i.parent_id WHERE i.kind IN ('book_page', 'spread', 'page_region')")
    args: list[Any] = []
    if ids is not None:
        sql += " AND i.id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(sorted({int(x) for x in ids})))
    for r in conn.execute(sql, args):
        if r["kind"] == "spread":
            pages = {r["page_no"], (r["page_no"] or 0) + 1}
        elif r["kind"] == "page_region" and r["pkind"] == "spread":
            pages = {r["ppage"], (r["ppage"] or 0) + 1}
        elif r["kind"] == "page_region":
            pages = {r["ppage"]}
        else:
            pages = {r["page_no"]}
        out[int(r["id"])] = (r["source_file_id"], frozenset(p for p in pages if p is not None))
    return out


def same_place(places: Places, a: int, b: int) -> bool:
    pa, pb = places.get(a), places.get(b)
    return bool(pa and pb and pa[0] == pb[0] and pa[1] & pb[1])


def _signatures(conn: sqlite3.Connection, model: str) -> dict[int, str]:
    """The pictures duplicates are looked for among (visible, with a vector of this model and
    a pHash), with what they look like now."""
    from .stages import embed  # noqa: PLC0415

    return {int(r[0]): f"{r[1]}|{r[2]}|{r[3]}" for r in conn.execute(
        "SELECT i.id, e.updated_at, sv.done_at, i.phash FROM items i "  # noqa: S608
        "JOIN embeddings e ON e.item_id = i.id AND e.model = ? "
        "LEFT JOIN stage_versions sv ON sv.item_id = i.id AND sv.stage = 'thumb' "
        f"WHERE {embed.WHERE} AND i.phash IS NOT NULL", (model,))}


def candidates(conn: sqlite3.Connection, rows_of: Iterable[int] | None = None,
               stop: Callable[[], bool] = lambda: False,
               sigs: dict[int, str] | None = None) -> list[tuple[int, int, float, int]]:
    """(a, b, cosine, pHash bits apart) with a < b: the pairs worth a pixel check that
    involve a picture of ``rows_of`` (all when None)."""
    idx = vectors.current(conn)
    if not len(idx):
        return []
    sigs = sigs if sigs is not None else _signatures(conn, idx.model)
    keep = np.isin(idx.ids, np.fromiter(sigs, dtype=np.int64, count=len(sigs)))
    if keep.all():
        ids, mat = idx.ids, idx.mat  # no copy of the matrix
    else:
        ids, mat = idx.ids[keep], idx.mat[keep]
    if ids.size < 2:
        return []
    ph = dict(conn.execute("SELECT id, phash FROM items WHERE phash IS NOT NULL").fetchall())
    if rows_of is None:
        mine = np.arange(ids.size)
    else:
        mine = np.flatnonzero(np.isin(ids, np.fromiter((int(x) for x in rows_of), dtype=np.int64)))
    found: dict[tuple[int, int], tuple[float, int]] = {}
    for s in range(0, mine.size, CHUNK):
        if stop():
            raise InterruptedError
        part = mine[s:s + CHUNK]
        sc = mat[part] @ mat.T
        r, k = np.nonzero(sc >= COS_MIN)
        cos = sc[r, k]
        del sc
        for j, t2, c in zip(part[r], k, cos, strict=True):
            if j == t2:
                continue
            a, b = int(ids[j]), int(ids[t2])
            key = (a, b) if a < b else (b, a)
            if key not in found:
                h = _ham(int(ph[a]), int(ph[b]))
                if h <= HAM_MAX:
                    found[key] = (round(float(c), 4), h)
    pairs = [(a, b, c, h) for (a, b), (c, h) in found.items()]
    places = _places(conn, {x for a, b, _, _ in pairs for x in (a, b)})
    return [p for p in pairs if not same_place(places, p[0], p[1])]


# ------------------------------------------------------------------ refresh

def _pair_key(sigs: dict[int, str], a: int, b: int) -> str:
    return f"{sigs[a]}#{sigs[b]}"


def refresh(conn: sqlite3.Connection, say: SayFn | None = None, force: bool = False,
            stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Bring the checks and the groups up to date (see the module's doc). Returns counts;
    ``skipped`` when no picture changed since the last refresh (``force`` starts over)."""
    say = say or (lambda m: None)
    stop = stop or jobs.stop_requested
    t0 = time.monotonic()
    model = vectors.model_name()
    rule = f"{VERSION}|{model}"
    old_rule = conn.execute("SELECT value FROM settings_kv WHERE key = ?", (STATE_KEY,)).fetchone()
    if force or old_rule is None or old_rule[0] != rule:  # start over, and say so before any check is made
        with db.transaction(conn):
            conn.execute("DELETE FROM dup_checks")
            conn.execute("DELETE FROM dup_seen")
            conn.execute("INSERT INTO settings_kv (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE "
                         "SET value = excluded.value", (STATE_KEY, rule))
    sigs = _signatures(conn, model) if model else {}
    seen = {int(r[0]): str(r[1]) for r in conn.execute("SELECT item_id, sig FROM dup_seen")}
    gone = [x for x in seen if x not in sigs]
    dirty = [x for x, s in sigs.items() if seen.get(x) != s]
    if not gone and not dirty:
        return {"skipped": True}
    stored: dict[tuple[int, int], str] = {}
    stale: list[tuple[int, int]] = []
    touched = json.dumps(sorted({*gone, *dirty}))
    for a, b, key in conn.execute(
            "SELECT a, b, key FROM dup_checks WHERE a IN (SELECT value FROM json_each(?1)) "
            "OR b IN (SELECT value FROM json_each(?1))", (touched,)):
        a, b = int(a), int(b)
        if a in sigs and b in sigs and str(key).split("~")[0] == _pair_key(sigs, a, b):
            stored[(a, b)] = str(key)  # made with both pictures as they are now (a stopped refresh)
        else:
            stale.append((a, b))
    with db.transaction(conn):  # what left or changed loses its old checks
        conn.executemany("DELETE FROM dup_checks WHERE a = ? AND b = ?", stale)
        conn.executemany("DELETE FROM dup_seen WHERE item_id = ?", [(x,) for x in gone])
    try:
        pairs = candidates(conn, dirty, stop, sigs) if dirty else []
    except InterruptedError:
        return {"stopped": True}
    todo: list[tuple[int, int, float, int, int]] = []  # ... and the try it is
    for a, b, c, h in pairs:
        key = stored.get((a, b))
        if key is None:
            todo.append((a, b, c, h, 1))
        elif "~try" in key:
            todo.append((a, b, c, h, int(key.rsplit("~try", 1)[1]) + 1))
    if len(todo) > 200:
        say(f"Duplicates: checking {len(todo)} pair(s) of similar pictures ...")
    checked, again = 0, set()
    workers = max(1, config.settings().workers_cpu)
    with cf.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vl-dups") as pool:  # OpenCV frees the GIL
        for start in range(0, len(todo), 500):
            if stop():
                return {"stopped": True, "checked": checked}
            part = todo[start:start + 500]
            results = list(pool.map(lambda p: _safe_compare(p[0], p[1]), part))
            with db.transaction(conn):
                for (a, b, c, h, n), r in zip(part, results, strict=True):
                    key = _pair_key(sigs, a, b)
                    if r.pop("retry", False) and n < TRIES:  # tried again by the next refresh
                        key += f"~try{n}"
                        again.update((a, b))
                    r.update(cos=c, ham=h)
                    conn.execute("INSERT INTO dup_checks (a, b, key, same, detail) VALUES (?, ?, ?, ?, ?) "
                                 "ON CONFLICT (a, b) DO UPDATE SET key = excluded.key, same = excluded.same, "
                                 "detail = excluded.detail", (a, b, key, int(bool(r.get("same"))),
                                                              json.dumps(r, sort_keys=True)))
            checked += len(part)
            if len(todo) > 2000:
                say(f"  {checked} of {len(todo)} pairs checked")
    with db.transaction(conn):
        conn.executemany("INSERT INTO dup_seen (item_id, sig) VALUES (?, ?) ON CONFLICT (item_id) DO UPDATE "
                         "SET sig = excluded.sig", [(x, sigs[x]) for x in dirty if x not in again])
    groups = _regroup(conn)
    out = {"searched": len(dirty), "left": len(gone), "candidates": len(pairs), "checked": checked,
           "retry": len(again), "groups": groups["groups"], "pictures": groups["pictures"],
           "seconds": round(time.monotonic() - t0, 1)}
    LOG.info("duplicates refreshed: %s", out)
    return out


def _safe_compare(a: int, b: int) -> dict[str, Any]:
    try:
        return compare(a, b)
    except Exception as e:  # noqa: BLE001 - one odd thumbnail never stops the refresh; tried again later
        return {"same": False, "why": f"error: {e.__class__.__name__}", "retry": True}


def _regroup(conn: sqlite3.Connection) -> dict[str, int]:
    """Rebuild dup_groups / dup_members from the pairs that passed."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in conn.execute("SELECT a, b FROM dup_checks WHERE same = 1"):
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    members: dict[int, list[int]] = {}
    for x in parent:
        members.setdefault(find(x), []).append(x)
    groups = [sorted(m) for m in members.values() if len(m) > 1]
    ph = dict(conn.execute("SELECT id, phash FROM items WHERE phash IS NOT NULL").fetchall())
    now = db.now()
    with db.transaction(conn):
        conn.execute("DELETE FROM dup_members")
        conn.execute("DELETE FROM dup_groups")
        for g in sorted(groups):
            gid = conn.execute("INSERT INTO dup_groups (created_at) VALUES (?)", (now,)).lastrowid
            first = ph.get(g[0])
            conn.executemany("INSERT INTO dup_members (group_id, item_id, distance) VALUES (?, ?, ?)",
                             [(gid, x, _ham(int(first), int(ph[x])) if first is not None and x in ph else None)
                              for x in g])
    return {"groups": len(groups), "pictures": sum(len(g) for g in groups)}


def also_in(conn: sqlite3.Connection, item_id: int, limit: int = 20) -> list[int]:
    """The other visible pictures of this one's group, never the same book page. A picture
    that has no vector (no GPU worker, no model) falls back to pictures with the same pHash."""
    rows = [int(r[0]) for r in conn.execute(
        "SELECT m2.item_id FROM dup_members m1 JOIN dup_members m2 ON m2.group_id = m1.group_id "
        "JOIN items i ON i.id = m2.item_id WHERE m1.item_id = ? AND m2.item_id <> ? AND i.hidden = 0 "
        "ORDER BY i.source_kind, i.id", (item_id, item_id))]
    if not rows and conn.execute("SELECT 1 FROM embeddings WHERE item_id = ?", (item_id,)).fetchone() is None:
        rows = [int(r[0]) for r in conn.execute(
            "SELECT b.id FROM items a JOIN items b ON b.phash = a.phash AND b.id <> a.id AND b.hidden = 0 "
            "WHERE a.id = ? AND a.phash IS NOT NULL ORDER BY b.source_kind, b.id LIMIT 50", (item_id,))]
    if not rows:
        return []
    places = _places(conn, [item_id, *rows])
    return [x for x in rows if not same_place(places, item_id, x)][:limit]


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    g = conn.execute("SELECT count(*) FROM dup_groups").fetchone()[0]
    m = conn.execute("SELECT count(*) FROM dup_members").fetchone()[0]
    cross = conn.execute(
        "SELECT count(*) FROM (SELECT m.group_id FROM dup_members m JOIN items i ON i.id = m.item_id "
        "GROUP BY m.group_id HAVING count(DISTINCT i.source_kind) > 1)").fetchone()[0]
    checks = conn.execute("SELECT count(*), coalesce(sum(same), 0) FROM dup_checks").fetchone()
    return {"groups": int(g), "pictures": int(m), "groups_across_sources": int(cross),
            "pairs_checked": int(checks[0]), "pairs_same": int(checks[1])}


_SWEEP_LOCK = threading.Lock()


def sweep(conn: sqlite3.Connection) -> None:
    """After a run drained its queue (the runner holds the queue's lock): refresh when
    something changed. Never fails the run."""
    if not _SWEEP_LOCK.acquire(blocking=False):
        return
    try:
        refresh(conn)
    except Exception:  # noqa: BLE001 - duplicates are a nicety; the log says what went wrong
        LOG.exception("duplicate refresh failed")
    finally:
        _SWEEP_LOCK.release()


jobs.register_sweep(sweep)
