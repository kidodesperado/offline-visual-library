"""Stage ``autotag``: zero-shot auto-tags from the stored embeddings.

Runs after ``embed`` on every visible picture with a vector of the current model. The
vocabulary (``autotag.yaml``) and the calibrated thresholds (``autotag-thresholds.json``)
are part of the stage version, so editing either tags the library again; new pictures are
tagged as their vectors arrive (``embed.save`` sends a picture back here when its vector
changes). It is a GPU-device stage only because the first run after a vocabulary change
encodes the prompts with the embedding model's text side (once, then cached in
``data/cache/autotag``); scoring itself is a NumPy matrix product, ``BATCH`` pictures at a time.

Writes ``item_tags`` rows with origin 'auto', a confidence and ``model`` =
``zeroshot:<version>``; each save first drops the picture's older zero-shot tags (any
version). Source and manual tags are never touched: a facet the picture already has a
source or manual value of is left alone, a tag the user added by hand is not written, one
the user deleted is written behind the manual tombstone (hidden; a restore brings it back at
once), and other stages' auto tags (Stage from evolution, Type and Medium from book
captions) are kept.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import numpy as np

from .. import autotag, db, jobs
from ..vectors import missing, model_name
from . import books
from . import embed as embed_stage

BATCH = 512
_STATE: dict[str, Any] = {}


HAS_ZEROSHOT = ("EXISTS (SELECT 1 FROM item_tags zt WHERE zt.item_id = i.id AND zt.origin = 'auto' "
                f"AND zt.model LIKE '{autotag.MODEL_PREFIX}%')")


def _where() -> str:
    """Pictures with a vector of the current model, and every item that still carries
    zero-shot tags (hidden since, its vector gone, or the rule switched off: they are
    cleared). A broken vocabulary or thresholds file queues one job, which fails with the
    reason, so the other stages keep running."""
    try:
        on = autotag.rules().active
    except Exception:  # noqa: BLE001 - reported by the one job below
        return f"i.id = (SELECT min(i.id) FROM items i WHERE {embed_stage.WHERE})"  # inner i shadows the outer one
    if not on:
        return HAS_ZEROSHOT  # nothing to give: clear what an earlier rule gave
    if missing():
        return "0"  # tags are given with the search model: when it is here, or in the main library of a copy without it
    m = model_name().replace("'", "''")
    return (f"(({embed_stage.WHERE}) AND EXISTS (SELECT 1 FROM embeddings e WHERE e.item_id = i.id "
            f"AND e.model = '{m}')) OR {HAS_ZEROSHOT}")


def _payload(conn: sqlite3.Connection, item: sqlite3.Row) -> dict[str, Any]:
    bad = autotag.problem()
    if bad:
        raise autotag.VocabError(f"auto-tagging is off until this is fixed: {bad}")
    vocab = autotag.load()
    visible = conn.execute(f"SELECT 1 FROM items i WHERE i.id = ? AND {embed_stage.WHERE}", (item["id"],)).fetchone()
    row = conn.execute("SELECT vec FROM embeddings WHERE item_id = ? AND model = ?",
                       (item["id"], model_name())).fetchone() if visible else None
    return {"id": int(item["id"]), "vec": bytes(row[0]) if row else None,
            "scopes": sorted(autotag.item_scopes(conn, int(item["id"]), str(item["source_kind"]))),
            "skip": sorted(autotag.given_facets(conn, int(item["id"]), vocab)),
            "model": autotag.tag_model()}


def _open() -> None:
    r = autotag.rules()
    _STATE["rules"] = r
    _STATE["mat"] = autotag.rule_matrix(r)  # encodes the prompts once per vocabulary (text model loads and leaves)


def _close() -> None:
    _STATE.clear()


def compute(pairs: list[tuple[dict[str, Any], Any]]) -> list[Any]:
    """In the GPU thread (NumPy): the tags of each picture; none for a picture without a
    (visible) vector, so its old zero-shot tags are cleared."""
    if "rules" not in _STATE:
        _open()
    r, mat = _STATE["rules"], _STATE["mat"]
    out: list[Any] = [[] for _ in pairs]
    ok = [k for k, (p, _) in enumerate(pairs) if p.get("vec")]
    if not ok or not r.active:
        return out
    vecs = np.stack([np.frombuffer(pairs[k][0]["vec"], dtype="<f2").astype(np.float32) for k in ok])
    z = autotag.zscores(vecs, mat, r.mu, r.sd)
    tags = autotag.decide_rows(z, r, [set(pairs[k][0]["scopes"]) for k in ok], [set(pairs[k][0]["skip"]) for k in ok])
    for k, t in zip(ok, tags, strict=True):
        out[k] = t
    return out


def save(conn: sqlite3.Connection, p: dict[str, Any], tags: list[tuple[str, str, float]]) -> None:
    item = p["id"]
    conn.execute("DELETE FROM item_tags WHERE item_id = ? AND origin = 'auto' AND model LIKE ?",
                 (item, autotag.MODEL_PREFIX + "%"))
    now = db.now()
    for facet, value, conf in tags:
        tid = books._tag_id(conn, facet, value)  # noqa: SLF001 - the one place tags are made
        if conn.execute("SELECT 1 FROM item_tags WHERE item_id = ? AND tag_id = ? AND origin = 'manual' "
                        "AND tombstone = 0", (item, tid)).fetchone():
            continue  # the user added it: manual wins (a tombstone hides the row written behind it)
        conn.execute("INSERT INTO item_tags (item_id, tag_id, origin, confidence, model, created_at) "
                     "VALUES (?, ?, 'auto', ?, ?, ?) ON CONFLICT (item_id, tag_id, origin) DO NOTHING",
                     (item, tid, float(conf), p["model"], now))


def sweep(conn: sqlite3.Connection) -> int:
    """After every run (and on demand): drop the zero-shot tags no rule stands behind any
    more, without waiting for embed: pictures hidden or gone since they were tagged, pictures
    without a vector of the current model (the model changed and they are not embedded
    again), and every picture while the rule is off. Those pictures are tagged again when
    they come back. A broken vocabulary keeps the tags until it is fixed. Returns pictures.
    Also keeps the table of one-value facets equal to the vocabulary."""
    from .. import tags as tagedit  # noqa: PLC0415 - tags imports the stages' helpers

    try:
        tagedit.sync_single_facets(conn)
        active = autotag.rules().active
    except Exception:  # noqa: BLE001 - reported by the stage's one failed job
        return 0
    cond = f"item_tags.origin = 'auto' AND item_tags.model LIKE '{autotag.MODEL_PREFIX}%'"
    if active:
        m = model_name().replace("'", "''")
        cond += (f" AND NOT EXISTS (SELECT 1 FROM items i WHERE i.id = item_tags.item_id AND {embed_stage.WHERE} "
                 f"AND EXISTS (SELECT 1 FROM embeddings e WHERE e.item_id = i.id AND e.model = '{m}'))")
    ids = [int(r[0]) for r in conn.execute(f"SELECT DISTINCT item_id FROM item_tags WHERE {cond}")]  # noqa: S608
    if ids:
        with db.transaction(conn):
            conn.execute(f"DELETE FROM item_tags WHERE {cond}")  # noqa: S608
            jobs.forget(conn, ids, "autotag")
    return len(ids)


jobs.register_sweep(sweep)

AUTOTAG = jobs.register(jobs.Stage(
    name="autotag", version="", version_of=autotag.stage_version, device="gpu", where="0", where_of=_where,
    compute=compute, save=save, payload=_payload, open=_open, close=_close, batch=BATCH,
    after=("embed",), needs_original=False, priority=4))

__all__ = ["AUTOTAG", "compute", "save"]
