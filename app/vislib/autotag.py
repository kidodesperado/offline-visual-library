"""Zero-shot auto-tags.

The vocabulary (``autotag.yaml``, edited by hand) names about 300 labels in facets, each
with prompt phrases and the facet's templates. The thresholds (``autotag-thresholds.json``,
written by ``vl autotag calibrate``; the switches in it were set after judging the results by
eye) say which facets and labels are on and where they cut.

Scoring, for a picture with the stored embedding ``v`` (mistral-embed-1b, L2-normalised):

* label vector = the normalised mean of the text vectors of all its prompts (every phrase
  in every template of its facet), encoded once with the same model and cached in
  ``data/cache/autotag/`` by model and prompt hash;
* raw score = cosine(v, label); text-to-picture cosines are small and their level differs
  per label, so the score used is the **z-score** of the raw score over all visible
  pictures of the library (``mu`` and ``sd`` per label, stored with the thresholds);
* rule: a label is given when its z-score reaches its facet's threshold (or the label's
  own, when it has one). A ``single`` facet gives at most its best label, and only when it
  leads the second best by the facet's margin. Facets apply to their ``scope`` only, and
  a facet is left alone on a picture that already has a source or manual tag that is one
  of the facet's labels (the source said it; manual wins).

``confidence`` is a logistic of the distance to the threshold: 0.5 at the threshold, about
0.95 two z-units above it.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from . import config, paths
from .trouble import told

FILE = Path(__file__).with_name("autotag.yaml")
THRESHOLDS = Path(__file__).with_name("autotag-thresholds.json")
VERSION = "v1"  # the scoring code; the vocabulary and thresholds add their own hash
MODEL_PREFIX = "zeroshot:"  # item_tags.model of the tags this module writes
SCOPES = ("books", "artbooks", "films", "games", "folders")
CHOICES = ("single", "multi")
ROLES = ("tag", "guard")  # guard: scored only, to keep facets off charts, maps, text pages


class VocabError(Exception):
    pass


@dataclass(frozen=True)
class Label:
    facet: str
    value: str
    phrases: tuple[str, ...]
    prompts: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.facet}|{self.value}"

    @property
    def phash(self) -> str:
        """Hash of the label's prompts: its vector and statistics belong to them."""
        return hashlib.sha1("\n".join(self.prompts).encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class Facet:
    name: str
    choice: str
    scope: tuple[str, ...]
    labels: tuple[Label, ...]
    role: str = "tag"


@dataclass
class Vocab:
    facets: dict[str, Facet]
    labels: list[Label]
    digest: str = ""

    def facet_of(self, k: int) -> Facet:
        return self.facets[self.labels[k].facet]


_cache: dict[str, Any] = {}


def _validate(raw: Any) -> Vocab:
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise VocabError("autotag.yaml: 'version: 1' is missing")
    facets_raw = raw.get("facets")
    if not isinstance(facets_raw, dict) or not facets_raw:
        raise VocabError("autotag.yaml: 'facets' must list facets")
    facets: dict[str, Facet] = {}
    labels: list[Label] = []
    for fname, f in facets_raw.items():
        where = f"autotag.yaml: facets.{fname}"
        if not isinstance(fname, str) or not fname.strip() or not isinstance(f, dict):
            raise VocabError(f"{where} must be a facet name with choice, scope, templates and labels")
        choice = f.get("choice", "multi")
        role = f.get("role", "tag")
        if role not in ROLES:
            raise VocabError(f"{where}.role must be tag or guard")
        if choice not in CHOICES:
            raise VocabError(f"{where}.choice must be single or multi")
        scope = f.get("scope")
        if not isinstance(scope, list) or not scope or any(s not in SCOPES for s in scope):
            raise VocabError(f"{where}.scope must list some of: {', '.join(SCOPES)}")
        templates = f.get("templates", ["{}"])
        if not isinstance(templates, list) or not templates or any(
                not isinstance(t, str) or t.count("{}") != 1 for t in templates):
            raise VocabError(f"{where}.templates must be texts with one {{}} each")
        lab = f.get("labels")
        if not isinstance(lab, dict) or not lab:
            raise VocabError(f"{where}.labels must map shown values to phrases")
        mine = []
        for value, phrases in lab.items():
            if isinstance(phrases, str):
                phrases = [phrases]
            if not isinstance(value, str) or not value.strip() or not isinstance(phrases, list) or not phrases or any(
                    not isinstance(p, str) or not p.strip() for p in phrases):
                raise VocabError(f"{where}.labels.{value}: a value needs a phrase or a list of phrases")
            prompts = tuple(t.replace("{}", p.strip()) for p in phrases for t in templates)
            mine.append(Label(fname, value.strip(), tuple(p.strip() for p in phrases), prompts))
        facets[fname] = Facet(fname, choice, tuple(scope), tuple(mine), role)
        labels.extend(mine)
    keys = [x.key.casefold() for x in labels]
    if len(set(keys)) != len(keys):
        dup = sorted({k for k in keys if keys.count(k) > 1})
        raise VocabError(f"autotag.yaml: a value is listed twice in one facet: {', '.join(dup)}")
    body = json.dumps({"facets": [[f.name, f.choice, f.role, list(f.scope), [[x.value, list(x.prompts)] for x in f.labels]]
                                  for f in facets.values()]}, ensure_ascii=True, sort_keys=True)
    return Vocab(facets, labels, hashlib.sha1(body.encode("utf-8")).hexdigest()[:12])


def load(path: Path | None = None) -> Vocab:
    """The vocabulary, read again when the file changed."""
    p = path or FILE
    st = os.stat(p)
    key = (str(p), st.st_mtime_ns, st.st_size)
    hit = _cache.get("vocab")
    if hit is None or hit[0] != key:
        with open(p, encoding="utf-8") as fh:
            try:
                raw = yaml.safe_load(fh)
            except yaml.YAMLError as e:
                raise VocabError(f"autotag.yaml cannot be read: {e}") from None
        hit = (key, _validate(raw))
        _cache["vocab"] = hit
    return hit[1]


# ------------------------------------------------------------------ thresholds

def load_thresholds(path: Path | None = None) -> dict[str, Any]:
    """``{"model", "labels": {key: {mu, sd, phash, t?, off?}}, "facets": {name: {t, margin, off?}}}``;
    an empty dict when the file is missing (auto-tagging is then off)."""
    p = path or THRESHOLDS
    try:
        st = os.stat(p)
    except FileNotFoundError:
        return {}
    key = (str(p), st.st_mtime_ns, st.st_size)
    hit = _cache.get("thr")
    if hit is None or hit[0] != key:
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
        except ValueError as e:
            raise VocabError(f"autotag-thresholds.json cannot be read: {e}") from None
        if not isinstance(data, dict):
            raise VocabError("autotag-thresholds.json must hold an object")
        hit = (key, data)
        _cache["thr"] = hit
    return hit[1]


def save_thresholds(data: dict[str, Any], path: Path | None = None) -> None:
    p = path or THRESHOLDS
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, p)
    _cache.pop("thr", None)


def model_name() -> str:
    return str(config.settings().models.get("embedding") or "")


def _stat(p: Path) -> tuple[int, int]:
    try:
        st = os.stat(p)
    except FileNotFoundError:
        return (0, -1)
    return (st.st_mtime_ns, st.st_size)


@dataclass
class Rules:
    """What the stage applies. ``labels`` are every calibrated label of the facets that are
    on (labels switched off still compete for the ranks, so a picture whose best match is an
    unreliable label gets nothing rather than its second best); ``on`` says which are given."""
    labels: list[Label]
    on: np.ndarray  # bool per label
    t: np.ndarray  # z threshold per label
    mu: np.ndarray
    sd: np.ndarray
    facets: dict[str, Facet]
    params: dict[str, dict[str, float]]  # per facet: t, top, margin
    vocab: Vocab
    index: dict[str, np.ndarray] = field(default_factory=dict)  # facet -> its label rows
    unless: dict[str, list[tuple[int, float]]] = field(default_factory=dict)  # facet -> (guard row, z) pairs

    @property
    def keys(self) -> list[str]:
        return [x.key for x in self.labels]

    @property
    def active(self) -> bool:
        return bool(self.on.any())


def rules(vocab: Vocab | None = None, thr: dict[str, Any] | None = None) -> Rules:
    """The labels to score and give: calibrated for the current prompts and model, in a facet
    that is on (``t``, ``top`` and ``margin`` set, no ``off``)."""
    vocab = vocab or load()
    thr = load_thresholds() if thr is None else thr
    labs: list[Label] = []
    on: list[bool] = []
    t: list[float] = []
    mu: list[float] = []
    sd: list[float] = []
    params: dict[str, dict[str, Any]] = {}
    index: dict[str, list[int]] = {}
    unless: dict[str, list[tuple[int, float]]] = {}
    if thr and thr.get("model") == model_name():
        fthr = thr.get("facets", {})
        lthr = thr.get("labels", {})
        guard: dict[str, int] = {}
        for f in vocab.facets.values():  # guard labels: scored, never given
            if f.role != "guard":
                continue
            for x in f.labels:
                lt = lthr.get(x.key) or {}
                if lt.get("phash") == x.phash and lt.get("sd"):
                    guard[x.key] = len(labs)
                    labs.append(x)
                    on.append(False)
                    t.append(math.inf)
                    mu.append(float(lt["mu"]))
                    sd.append(float(lt["sd"]))
        for f in vocab.facets.values():
            ft = fthr.get(f.name) or {}
            if f.role != "tag" or ft.get("off") or ft.get("t") is None:
                continue
            p = {"t": float(ft["t"]), "top": int(ft.get("top", 1)), "margin": float(ft.get("margin", 0.0))}
            if f.choice == "single":
                p["top"] = 1
            mine = []
            for x in f.labels:
                lt = lthr.get(x.key) or {}
                if lt.get("phash") != x.phash or not lt.get("sd"):
                    continue  # not calibrated for these prompts: cannot be scored
                mine.append(len(labs))
                labs.append(x)
                on.append(not lt.get("off"))
                t.append(max(p["t"], float(lt.get("t") or -math.inf)))
                mu.append(float(lt["mu"]))
                sd.append(float(lt["sd"]))
            if mine:
                u = {k: float(v) for k, v in sorted((ft.get("unless") or {}).items()) if k in guard}
                if u:
                    p["unless"] = u
                    unless[f.name] = [(guard[k], v) for k, v in u.items()]
                params[f.name] = p
                index[f.name] = mine
    return Rules(labs, np.asarray(on, bool), np.asarray(t, np.float32), np.asarray(mu, np.float32),
                 np.asarray(sd, np.float32), vocab.facets, params, vocab,
                 {k: np.asarray(v, np.int64) for k, v in index.items()}, unless)


def stage_version(vocab: Vocab | None = None, thr: dict[str, Any] | None = None) -> str:
    """Model, code version and a hash of what decides the tags (labels, prompts, statistics,
    thresholds, scopes): any change tags the library again. Remembered while the two files
    and the model stay the same (every job's payload asks)."""
    if vocab is None and thr is None:
        key = (_stat(FILE), _stat(THRESHOLDS), model_name())
        hit = _cache.get("version")
        if hit is not None and hit[0] == key:
            return str(hit[1])
        try:
            v = stage_version(load(), load_thresholds())
        except Exception as e:  # noqa: BLE001 - a broken file must not stop the other stages
            v = f"{model_name()}:{VERSION}:broken-{hashlib.sha1(str(e).encode()).hexdigest()[:6]}"
        _cache["version"] = (key, v)
        return v
    r = rules(vocab, thr)
    body = json.dumps([[[x.key, x.phash, bool(r.on[k]), round(float(min(r.t[k], 1e9)), 4), round(float(r.mu[k]), 6),
                         round(float(r.sd[k]), 6)] for k, x in enumerate(r.labels)],
                       {f: [p, list(r.facets[f].scope)] for f, p in sorted(r.params.items())}], ensure_ascii=True)
    return f"{model_name()}:{VERSION}:{hashlib.sha1(body.encode('utf-8')).hexdigest()[:10]}"


def problem() -> str | None:
    """Why the vocabulary or the thresholds cannot be used (a hand edit gone wrong), or None."""
    if ":broken-" not in stage_version():  # remembered per file change: cheap for every job
        return None
    try:
        rules()
    except Exception as e:  # noqa: BLE001
        return str(e) if isinstance(e, VocabError) else told(e)
    return None


def tag_model() -> str:
    """item_tags.model of the tags this version writes."""
    return MODEL_PREFIX + stage_version()


# ------------------------------------------------------------------ text vectors

def _cache_file(model: str, labels: list[Label]) -> Path:
    h = hashlib.sha1("\n\n".join(x.key + "\n" + "\n".join(x.prompts) for x in labels).encode("utf-8")).hexdigest()[:16]
    return paths.cache_dir() / "autotag" / f"{model}-{h}.npy"


def label_matrix(labels: list[Label], encoder: Any = None, model: str | None = None) -> np.ndarray:
    """One normalised float32 row per label (mean of its prompts' text vectors). Cached on
    disk; on a miss ``encoder`` (an Embedder with ``texts``) is used, or one is loaded."""
    model = model or model_name()
    if not labels:
        return np.zeros((0, 0), np.float32)
    f = _cache_file(model, labels)
    if f.is_file():
        try:
            m = np.load(f)
            if m.shape[0] == len(labels):
                return m.astype(np.float32)
        except (OSError, ValueError):
            pass
    own = encoder is None
    if own:
        from .embedders import EMBEDDERS  # noqa: PLC0415 - torch loads only when needed
        from .vectors import _text_device  # noqa: PLC0415

        if model not in EMBEDDERS:
            raise RuntimeError(f"no embedding model called {model!r} (library.toml models.embedding)")
        encoder = EMBEDDERS[model](device=_text_device())
    try:
        prompts = [p for x in labels for p in x.prompts]
        vecs: list[np.ndarray] = []
        for k in range(0, len(prompts), 64):
            vecs.append(np.asarray(encoder.texts(prompts[k:k + 64]), dtype=np.float32))
        allv = np.concatenate(vecs)
    finally:
        if own and hasattr(encoder, "close"):
            encoder.close()
    allv /= np.maximum(np.linalg.norm(allv, axis=1, keepdims=True), 1e-12)
    out = np.zeros((len(labels), allv.shape[1]), np.float32)
    k = 0
    for i, x in enumerate(labels):
        m = allv[k:k + len(x.prompts)].mean(axis=0)
        out[i] = m / max(float(np.linalg.norm(m)), 1e-12)
        k += len(x.prompts)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp.npy")
    np.save(tmp, out)
    os.replace(tmp, f)
    return out


def rule_matrix(r: Rules, encoder: Any = None) -> np.ndarray:
    """The label vectors of ``r.labels``, taken from the whole vocabulary's matrix (one cache
    file for every rule)."""
    if not r.labels:
        return np.zeros((0, 0), np.float32)
    full = label_matrix(r.vocab.labels, encoder)
    col = {x.key: k for k, x in enumerate(r.vocab.labels)}
    return np.ascontiguousarray(full[[col[x.key] for x in r.labels]])


# ------------------------------------------------------------------ scoring and the rule

def zscores(vecs: np.ndarray, mat: np.ndarray, mu: np.ndarray, sd: np.ndarray) -> np.ndarray:
    """z-scores (pictures x labels) of picture vectors (normalised here)."""
    v = np.asarray(vecs, dtype=np.float32)
    v = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)
    return (v @ mat.T - mu) / np.maximum(sd, 1e-6)


def confidence(z: float, t: float) -> float:
    return round(1.0 / (1.0 + math.exp(-1.5 * (z - t))), 3)


def decide_rows(z: np.ndarray, r: Rules, scopes: list[set[str]],
                skips: list[set[str]]) -> list[list[tuple[str, str, float]]]:
    """The tags of each picture (rows of ``z``, columns = ``r.labels``): per facet, among its
    labels ranked by z-score, the first ``top`` may be given; one is given when it is on,
    reaches its threshold and leads the best label not given by the facet's margin."""
    z = np.asarray(z, dtype=np.float32).reshape(len(scopes), len(r.labels))
    out: list[list[tuple[str, str, float]]] = [[] for _ in scopes]
    for fname, cols in r.index.items():
        f = r.facets[fname]
        p = r.params[fname]
        top = min(int(p["top"]), len(cols))
        rows = np.asarray([i for i, (s, k) in enumerate(zip(scopes, skips, strict=True))
                           if fname not in k and s.intersection(f.scope)], np.int64)
        for gcol, gz in r.unless.get(fname, ()):  # a chart, map or text page: not this facet
            if rows.size:
                rows = rows[z[rows, gcol] < gz]
        if not rows.size:
            continue
        zz = z[np.ix_(rows, cols)]
        order = np.argsort(-zz, axis=1, kind="stable")
        ar = np.arange(rows.size)
        nxt = zz[ar, order[:, top]] if len(cols) > top else np.full(rows.size, -np.inf, np.float32)
        for k in range(top):
            j = order[:, k]
            col = cols[j]
            zj = zz[ar, j]
            ok = r.on[col] & (zj >= r.t[col]) & (zj - nxt >= p["margin"])
            for n in np.nonzero(ok)[0]:
                c = int(col[n])
                out[int(rows[n])].append((fname, r.labels[c].value, confidence(float(zj[n]), float(r.t[c]))))
    return out


def decide(z: np.ndarray, r: Rules, scopes: set[str], skip: set[str]) -> list[tuple[str, str, float]]:
    """The tags of one picture: (facet, value, confidence)."""
    return decide_rows(np.asarray(z)[None, :], r, [scopes], [skip])[0]


def item_scopes(conn: sqlite3.Connection, item_id: int, source_kind: str) -> set[str]:
    """The scopes a picture falls in (autotag.yaml ``scope``)."""
    if source_kind == "books":
        art = conn.execute("SELECT 1 FROM tag_index ti JOIN items i ON i.id = ti.item_id JOIN items b "
                           "ON b.source_file_id = i.source_file_id AND b.kind = 'book' "
                           "JOIN tag_index tb ON tb.item_id = b.id JOIN tags t ON t.id = tb.tag_id "
                           "WHERE i.id = ? AND t.facet = 'Source' AND t.value_key = 'artbook' LIMIT 1",
                           (item_id,)).fetchone()
        return {"books", "artbooks"} if art else {"books"}
    return {source_kind} if source_kind in ("films", "games", "folders") else set()


def given_facets(conn: sqlite3.Connection, item_id: int, vocab: Vocab) -> set[str]:
    """Facets auto-tagging leaves alone on a picture: a single facet with any value from
    elsewhere (source, manual, another stage, a value outside the vocabulary), a multi facet
    with a source or manual value that is one of its labels."""
    out = set()
    for facet, value, origin in conn.execute(
            "SELECT DISTINCT t.facet, t.value, it.origin FROM item_tags it JOIN tags t ON t.id = it.tag_id "
            "WHERE it.item_id = ? AND it.tombstone = 0 AND (it.origin IN ('source', 'manual') "
            "OR (it.origin = 'auto' AND coalesce(it.model, '') NOT LIKE ?))", (item_id, MODEL_PREFIX + "%")):
        f = vocab.facets.get(facet)
        if f is None:
            continue
        if f.choice == "single":
            out.add(facet)  # any value from elsewhere fills a single facet (Stage from evolution, Medium 'Game')
        elif origin != "auto" and any(x.value.casefold() == str(value).casefold() for x in f.labels):
            out.add(facet)
    return out


def given_facets_all(conn: sqlite3.Connection, vocab: Vocab) -> dict[int, set[str]]:
    """given_facets for every picture at once (calibration and reports)."""
    out: dict[int, set[str]] = {}
    labels = {f: {x.value.casefold() for x in fa.labels} for f, fa in vocab.facets.items()}
    single = {f for f, fa in vocab.facets.items() if fa.choice == "single"}
    for item_id, facet, value, origin in conn.execute(
            "SELECT it.item_id, t.facet, t.value, it.origin FROM item_tags it JOIN tags t ON t.id = it.tag_id "
            "WHERE it.tombstone = 0 AND (it.origin IN ('source', 'manual') "
            "OR (it.origin = 'auto' AND coalesce(it.model, '') NOT LIKE ?))", (MODEL_PREFIX + "%",)):
        if facet in single or (origin != "auto" and str(value).casefold() in labels.get(facet, ())):
            out.setdefault(int(item_id), set()).add(facet)
    return out


def scopes_all(conn: sqlite3.Connection) -> dict[int, set[str]]:
    """item_scopes for every item at once."""
    art = {int(r[0]) for r in conn.execute(
        "SELECT i.id FROM items i JOIN items b ON b.source_file_id = i.source_file_id AND b.kind = 'book' "
        "JOIN tag_index tb ON tb.item_id = b.id JOIN tags t ON t.id = tb.tag_id "
        "WHERE t.facet = 'Source' AND t.value_key = 'artbook' AND i.kind <> 'book'")}
    out: dict[int, set[str]] = {}
    for item_id, kind in conn.execute("SELECT id, source_kind FROM items"):
        i = int(item_id)
        if kind == "books":
            out[i] = {"books", "artbooks"} if i in art else {"books"}
        else:
            out[i] = {kind} if kind in ("films", "games", "folders") else set()
    return out


def _library(conn: sqlite3.Connection) -> tuple[np.ndarray, np.ndarray]:
    """Ids and vectors of the visible pictures with a vector of the current model."""
    from . import vectors  # noqa: PLC0415

    idx = vectors.load(conn, model_name())
    if not len(idx):
        return np.zeros(0, np.int64), np.zeros((0, 0), np.float32)
    keep = idx.mask(vectors.visible(conn))
    return idx.ids[keep], idx.mat[keep]


def _split(conn: sqlite3.Connection, ids: list[int]) -> dict[int, int]:
    """Half A (0) or B (1) per picture, by its work (or by itself when it has none), so the
    stills of one film never fall into both halves."""
    out = {}
    for k in range(0, len(ids), 900):
        part = ids[k:k + 900]
        for i, w in conn.execute(f"SELECT id, coalesce(work_id, -id) FROM items WHERE id IN ({','.join('?' * len(part))})",  # noqa: S608
                                 part):
            out[int(i)] = int(hashlib.sha1(str(w).encode()).hexdigest(), 16) % 2
    return out


def measure(conn: sqlite3.Connection, r: Rules, ids: np.ndarray, z: np.ndarray) -> dict[str, Any]:
    """Precision and recall of the rule against source tags with the same facet and value
    (folder categories, the tags of data files), per facet and half. Only pictures
    with a source tag in that facet count, and only labels that exist as source values."""
    out: dict[str, Any] = {}
    scopes = scopes_all(conn)
    for fname, cols in r.index.items():
        values = {r.labels[c].value.casefold(): r.labels[c].value for c in cols}
        truth: dict[int, set[str]] = {}
        for item_id, value in conn.execute(
                "SELECT it.item_id, t.value FROM item_tags it JOIN tags t ON t.id = it.tag_id "
                "WHERE it.origin = 'source' AND t.facet = ?", (fname,)):
            if str(value).casefold() in values:
                truth.setdefault(int(item_id), set()).add(str(value).casefold())
        known = {v for s in truth.values() for v in s}
        rows = [k for k, i in enumerate(ids) if int(i) in truth]
        if not rows:
            continue
        rid = [int(ids[k]) for k in rows]
        tags = decide_rows(z[rows], r, [scopes.get(i, set()) or set(SCOPES) for i in rid], [set() for _ in rid])
        half = _split(conn, rid)
        res = {"A": [0, 0, 0], "B": [0, 0, 0]}  # right, given, true
        for i, given in zip(rid, tags, strict=True):
            h = "AB"[half.get(i, 0)]
            res[h][2] += len(truth[i])
            for f, v, _ in given:
                if f == fname and v.casefold() in known:
                    res[h][1] += 1
                    res[h][0] += int(v.casefold() in truth[i])
        out[fname] = {h: {"right": a, "given": b, "true": c, "precision": round(a / b, 3) if b else None,
                          "recall": round(a / c, 3) if c else None} for h, (a, b, c) in res.items()}
        out[fname]["pictures"] = len(rid)
        out[fname]["labels"] = sorted(values[v] for v in known)
    return out


def calibrate(conn: sqlite3.Connection, encoder: Any = None) -> dict[str, Any]:
    """Score every visible picture against every label of the vocabulary, store each
    label's mean and spread (mu, sd: its z-score basis) for the current prompts and model,
    keep the facet rules and label switches that are already there (set by the judged
    review), and measure the rule against the source tags. Writes the thresholds file."""
    from . import db  # noqa: PLC0415

    vocab = load()
    old = load_thresholds() or {}
    ids, vecs = _library(conn)
    if not ids.size:
        raise RuntimeError("no pictures have an embedding yet: run the embed stage first")
    mat = label_matrix(vocab.labels, encoder)
    s = vecs @ mat.T
    mu, sd = s.mean(axis=0), s.std(axis=0)
    labels = {}
    for k, x in enumerate(vocab.labels):
        prev = (old.get("labels") or {}).get(x.key) or {}
        keep = {key: prev[key] for key in ("off", "t", "why") if key in prev}
        labels[x.key] = {"mu": round(float(mu[k]), 6), "sd": round(float(sd[k]), 6), "phash": x.phash, **keep}
    data = {"model": model_name(), "calibrated_at": db.now()[:10], "pictures": int(ids.size),
            "labels": labels, "facets": old.get("facets") or {}}
    r = rules(vocab, data)
    z = (s - mu) / np.maximum(sd, 1e-6)
    col = {x.key: k for k, x in enumerate(vocab.labels)}
    zr = z[:, [col[x.key] for x in r.labels]] if r.labels else np.zeros((ids.size, 0), np.float32)
    data["measured"] = measure(conn, r, ids, zr)
    save_thresholds(data)
    return {"pictures": int(ids.size), "labels": len(vocab.labels), "active_labels": int(r.on.sum()),
            "facets_on": sorted(r.params), "measured": data["measured"]}


def preview(conn: sqlite3.Connection, r: Rules | None = None) -> dict[str, dict[str, int]]:
    """What the rule would give the library now, per facet and label (no writes)."""
    r = r or rules()
    if not r.active:
        return {}
    ids, vecs = _library(conn)
    z = zscores(vecs, rule_matrix(r), r.mu, r.sd)
    scopes = scopes_all(conn)
    given = given_facets_all(conn, r.vocab)
    out: dict[str, dict[str, int]] = {}
    for tags in decide_rows(z, r, [scopes.get(int(i), set()) for i in ids], [given.get(int(i), set()) for i in ids]):
        for f, v, _ in tags:
            out.setdefault(f, {})
            out[f][v] = out[f].get(v, 0) + 1
    return out


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    """Auto tags in the library per facet and label, and which facets are on."""
    r = rules()
    per: dict[str, dict[str, int]] = {}
    for facet, value, n in conn.execute(
            "SELECT t.facet, t.value, count(*) FROM item_tags it JOIN tags t ON t.id = it.tag_id "
            "JOIN tag_index ti ON ti.tag_id = it.tag_id AND ti.item_id = it.item_id "  # shown: not behind a removal
            "WHERE it.origin = 'auto' AND it.model LIKE ? GROUP BY t.id ORDER BY 3 DESC", (MODEL_PREFIX + "%",)):
        per.setdefault(facet, {})[value] = int(n)
    pictures = conn.execute("SELECT count(DISTINCT it.item_id) FROM item_tags it JOIN tag_index ti "
                            "ON ti.tag_id = it.tag_id AND ti.item_id = it.item_id "
                            "WHERE it.origin = 'auto' AND it.model LIKE ?", (MODEL_PREFIX + "%",)).fetchone()[0]
    thr = load_thresholds()
    return {"version": stage_version(), "facets_on": sorted(r.params), "labels_on": int(r.on.sum()),
            "labels": len(r.vocab.labels), "pictures_tagged": int(pictures),
            "tags": sum(sum(v.values()) for v in per.values()), "per_facet": per,
            "calibrated_at": thr.get("calibrated_at"), "measured": thr.get("measured", {})}
