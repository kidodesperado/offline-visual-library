-- Schema v1. Applied inside one transaction by vislib.db.migrate,
-- which then sets PRAGMA user_version = 1. Never edit a released migration: add a new file.
--
-- Conventions
--   * Paths are root-relative POSIX strings in NFC (`relpath`), resolved at runtime by
--     vislib.paths; `*_key` columns hold the case-folded form used for uniqueness
--     (Windows file names are case-insensitive).
--   * Times are ISO 8601 UTC text ("2026-12-15T14:03:07Z").
--   * `meta_json` keeps the raw source metadata so a mapping change can be re-run
--     without re-reading the originals.
--   * User data (manual tags and tombstones, notes, favorites, collections, boards,
--     review overrides) is never written by automatic stages.
--   * Automatic stages never DELETE items: they hide them (hidden + hidden_reason), so
--     user data attached to an item survives re-runs. Only the user removes items.
--   * items and texts are written with INSERT ... ON CONFLICT (...) DO UPDATE, never
--     INSERT OR REPLACE (REPLACE deletes the old row first).

-- ---------------------------------------------------------------- originals
CREATE TABLE source_files (
    id            INTEGER PRIMARY KEY,
    root_key      TEXT    NOT NULL DEFAULT 'sources',   -- vislib.paths.base_dir(root_key)
    relpath       TEXT    NOT NULL,                     -- e.g. "films/Harbour Lights (2019)/fish market.jpg"
    relpath_key   TEXT    NOT NULL,                     -- case-folded relpath
    kind          TEXT    NOT NULL,                     -- source kind: books | films | games | folders
    media         TEXT    NOT NULL CHECK (media IN ('image', 'video', 'book', 'sidecar', 'other')),
    size          INTEGER NOT NULL CHECK (size >= 0),
    mtime_ns      INTEGER NOT NULL,
    sha256        TEXT    CHECK (sha256 IS NULL OR length(sha256) = 64),
    status        TEXT    NOT NULL DEFAULT 'ok'
                  CHECK (status IN ('ok', 'missing', 'error', 'partial', 'broken')),
    error         TEXT,
    source_key    TEXT,                                 -- stable id inside its source, when it has one
    sidecar_of    INTEGER REFERENCES source_files (id) ON DELETE SET NULL,
    imported_from TEXT,                                 -- "<watch kind>:<path inside the watch folder>", informational only
    imported_at   TEXT,
    import_mode   TEXT    CHECK (import_mode IS NULL OR import_mode IN ('copy', 'move', 'register')),
    UNIQUE (root_key, relpath_key)
);
CREATE INDEX ix_source_files_sha256 ON source_files (sha256);
CREATE INDEX ix_source_files_key    ON source_files (kind, source_key);
CREATE INDEX ix_source_files_status ON source_files (status) WHERE status <> 'ok';

-- Hash cache for files in watch folders: keyed by the watch folder's
-- key (config.Watch.key: kind + a short hash of its configured path) and the path relative
-- to that folder, so no absolute path is stored and two folders of one kind never collide.
CREATE TABLE hash_cache (
    watch_key   TEXT    NOT NULL,
    relpath_key TEXT    NOT NULL,
    size        INTEGER NOT NULL,
    mtime_ns    INTEGER NOT NULL,
    sha256      TEXT    NOT NULL CHECK (length(sha256) = 64),
    checked_at  TEXT    NOT NULL,
    PRIMARY KEY (watch_key, relpath_key)
) WITHOUT ROWID;

CREATE TABLE import_runs (
    id          INTEGER PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    mode        TEXT NOT NULL,
    dry_run     INTEGER NOT NULL DEFAULT 0 CHECK (dry_run IN (0, 1)),
    counts_json TEXT NOT NULL DEFAULT '{}',
    error       TEXT
);

-- ---------------------------------------------------------------- works and credits
CREATE TABLE works (
    id         INTEGER PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('film', 'series', 'game', 'book', 'collection', 'other')),
    work_key   TEXT NOT NULL UNIQUE,                    -- e.g. "film:harbour lights|2019", "book:the art of rain.pdf"
    title      TEXT NOT NULL,
    year       INTEGER,
    series     TEXT,
    meta_json  TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX ix_works_kind_title ON works (kind, title COLLATE NOCASE);

-- A credit belongs to a work (film director, game studio, book publisher) or to one
-- item (the artist of a single artbook page or region).
CREATE TABLE credits (
    id      INTEGER PRIMARY KEY,
    work_id INTEGER REFERENCES works (id) ON DELETE CASCADE,
    item_id INTEGER REFERENCES items (id) ON DELETE CASCADE,
    role    TEXT    NOT NULL,                           -- studio | director | dop | production_designer | artist | publisher | platform ...
    name    TEXT    NOT NULL,
    origin  TEXT    NOT NULL DEFAULT 'source' CHECK (origin IN ('source', 'auto', 'manual')),
    CHECK ((work_id IS NULL) <> (item_id IS NULL))
);
CREATE UNIQUE INDEX ux_credits_work ON credits (work_id, role, name) WHERE work_id IS NOT NULL;
CREATE UNIQUE INDEX ux_credits_item ON credits (item_id, role, name) WHERE item_id IS NOT NULL;
CREATE INDEX ix_credits_name ON credits (name COLLATE NOCASE);

-- ---------------------------------------------------------------- items
CREATE TABLE items (
    id              INTEGER PRIMARY KEY,
    item_key        TEXT    NOT NULL UNIQUE,            -- stable identity for idempotent re-import
    kind            TEXT    NOT NULL
                    CHECK (kind IN ('book', 'image', 'book_page', 'spread', 'page_region', 'video', 'video_frame')),
    -- book -> page/spread -> region, video -> keyframes. RESTRICT: removing a parent must
    -- deal with its children explicitly (no silent cascade over pages that carry user data).
    parent_id       INTEGER REFERENCES items (id) ON DELETE RESTRICT,
    source_file_id  INTEGER REFERENCES source_files (id) ON DELETE SET NULL,
    work_id         INTEGER REFERENCES works (id) ON DELETE SET NULL,
    source_kind     TEXT    NOT NULL,                   -- denormalised from source_files.kind for fast filters
    title           TEXT,
    page_no         INTEGER,
    timestamp_s     REAL,
    bbox_x          REAL, bbox_y REAL, bbox_w REAL, bbox_h REAL,   -- virtual crop on the parent (0..1)
    width           INTEGER,
    height          INTEGER,
    quality         TEXT,                               -- quality tier (books: ok | low)
    phash           INTEGER,                            -- 64-bit perceptual hash (signed)
    hidden          INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1)),
    hidden_reason   TEXT,
    metadata_only   INTEGER NOT NULL DEFAULT 0 CHECK (metadata_only IN (0, 1)),
    broken_original INTEGER NOT NULL DEFAULT 0 CHECK (broken_original IN (0, 1)),
    source_missing  INTEGER NOT NULL DEFAULT 0 CHECK (source_missing IN (0, 1)),
    meta_json       TEXT,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    CHECK (bbox_w IS NULL OR (bbox_w > 0 AND bbox_h > 0))
);
CREATE INDEX ix_items_parent      ON items (parent_id);
CREATE INDEX ix_items_source_file ON items (source_file_id);
CREATE INDEX ix_items_work        ON items (work_id);
CREATE INDEX ix_items_browse      ON items (source_kind, kind, hidden, created_at);
CREATE INDEX ix_items_phash       ON items (phash) WHERE phash IS NOT NULL;

-- ---------------------------------------------------------------- tags (manual always wins)
CREATE TABLE tags (
    id        INTEGER PRIMARY KEY,
    facet     TEXT NOT NULL,                            -- e.g. "Genre", "Screen type", "Medium"
    value     TEXT NOT NULL,
    value_key TEXT NOT NULL,                            -- case-folded value
    UNIQUE (facet, value_key)
);

-- One row per (item, tag, origin). A manual delete is a row with origin 'manual' and
-- tombstone 1: the tag stays hidden for that item even if source or auto re-add it.
CREATE TABLE item_tags (
    item_id    INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    tag_id     INTEGER NOT NULL REFERENCES tags (id) ON DELETE CASCADE,
    origin     TEXT    NOT NULL CHECK (origin IN ('source', 'auto', 'manual')),
    confidence REAL    CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    tombstone  INTEGER NOT NULL DEFAULT 0 CHECK (tombstone IN (0, 1)),
    model      TEXT,                                    -- auto tags: model/stage version that wrote it
    created_at TEXT    NOT NULL,
    PRIMARY KEY (item_id, tag_id, origin),
    CHECK (tombstone = 0 OR origin = 'manual')
) WITHOUT ROWID;
CREATE INDEX ix_item_tags_tag ON item_tags (tag_id, item_id);

-- Effective tags, kept up to date by triggers (facet counts and filters join this):
-- an (item, tag) is effective when some non-tombstone row exists and no manual tombstone.
CREATE TABLE tag_index (
    tag_id  INTEGER NOT NULL REFERENCES tags (id) ON DELETE CASCADE,
    item_id INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    PRIMARY KEY (tag_id, item_id)
) WITHOUT ROWID;
CREATE INDEX ix_tag_index_item ON tag_index (item_id, tag_id);

CREATE TRIGGER item_tags_ai AFTER INSERT ON item_tags BEGIN
    DELETE FROM tag_index WHERE tag_id = new.tag_id AND item_id = new.item_id;
    INSERT INTO tag_index (tag_id, item_id)
    SELECT new.tag_id, new.item_id
    WHERE EXISTS (SELECT 1 FROM item_tags WHERE item_id = new.item_id AND tag_id = new.tag_id AND tombstone = 0)
      AND NOT EXISTS (SELECT 1 FROM item_tags WHERE item_id = new.item_id AND tag_id = new.tag_id AND tombstone = 1);
END;
CREATE TRIGGER item_tags_ad AFTER DELETE ON item_tags BEGIN
    DELETE FROM tag_index WHERE tag_id = old.tag_id AND item_id = old.item_id;
    INSERT INTO tag_index (tag_id, item_id)
    SELECT old.tag_id, old.item_id
    WHERE EXISTS (SELECT 1 FROM item_tags WHERE item_id = old.item_id AND tag_id = old.tag_id AND tombstone = 0)
      AND NOT EXISTS (SELECT 1 FROM item_tags WHERE item_id = old.item_id AND tag_id = old.tag_id AND tombstone = 1)
      AND EXISTS (SELECT 1 FROM items WHERE id = old.item_id);
END;
CREATE TRIGGER item_tags_au AFTER UPDATE ON item_tags BEGIN
    DELETE FROM tag_index WHERE tag_id = old.tag_id AND item_id = old.item_id;
    DELETE FROM tag_index WHERE tag_id = new.tag_id AND item_id = new.item_id;
    INSERT OR IGNORE INTO tag_index (tag_id, item_id)
    SELECT t.tag_id, t.item_id FROM (SELECT old.tag_id AS tag_id, old.item_id AS item_id
                                     UNION SELECT new.tag_id, new.item_id) AS t
    WHERE EXISTS (SELECT 1 FROM item_tags WHERE item_id = t.item_id AND tag_id = t.tag_id AND tombstone = 0)
      AND NOT EXISTS (SELECT 1 FROM item_tags WHERE item_id = t.item_id AND tag_id = t.tag_id AND tombstone = 1);
END;

-- ---------------------------------------------------------------- text (FTS5)
CREATE TABLE texts (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    kind       TEXT    NOT NULL,                        -- title | page_text | ocr | source_caption | credits | vlm_caption | keywords
    origin     TEXT    NOT NULL DEFAULT 'source' CHECK (origin IN ('source', 'auto', 'manual')),
    model      TEXT,
    lang       TEXT,
    text       TEXT    NOT NULL,
    search     TEXT    NOT NULL,                        -- vislib.db.fold(text): what FTS indexes (ı/İ, accents, case folded)
    updated_at TEXT    NOT NULL,
    UNIQUE (item_id, kind, origin)
);
CREATE VIRTUAL TABLE texts_fts USING fts5 (
    search, content = 'texts', content_rowid = 'id',
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER texts_ai AFTER INSERT ON texts BEGIN
    INSERT INTO texts_fts (rowid, search) VALUES (new.id, new.search);
END;
CREATE TRIGGER texts_ad AFTER DELETE ON texts BEGIN
    INSERT INTO texts_fts (texts_fts, rowid, search) VALUES ('delete', old.id, old.search);
END;
CREATE TRIGGER texts_au AFTER UPDATE OF search ON texts BEGIN
    INSERT INTO texts_fts (texts_fts, rowid, search) VALUES ('delete', old.id, old.search);
    INSERT INTO texts_fts (rowid, search) VALUES (new.id, new.search);
END;

-- ---------------------------------------------------------------- colours
CREATE TABLE colors (
    item_id INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    rank    INTEGER NOT NULL CHECK (rank BETWEEN 0 AND 9),
    l       REAL    NOT NULL,
    a       REAL    NOT NULL,
    b       REAL    NOT NULL,
    weight  REAL    NOT NULL CHECK (weight >= 0 AND weight <= 1),
    hex     TEXT    NOT NULL,
    PRIMARY KEY (item_id, rank)
) WITHOUT ROWID;
-- Embeddings have a migration of their own (0003).

-- ---------------------------------------------------------------- user data
CREATE TABLE collections (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    name_key   TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE collection_items (
    collection_id INTEGER NOT NULL REFERENCES collections (id) ON DELETE CASCADE,
    item_id       INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    position      REAL    NOT NULL DEFAULT 0,
    added_at      TEXT    NOT NULL,
    PRIMARY KEY (collection_id, item_id)
) WITHOUT ROWID;
CREATE INDEX ix_collection_items_item ON collection_items (item_id);

CREATE TABLE favorites (
    item_id  INTEGER PRIMARY KEY REFERENCES items (id) ON DELETE CASCADE,
    added_at TEXT NOT NULL
);
CREATE TABLE notes (
    item_id    INTEGER PRIMARY KEY REFERENCES items (id) ON DELETE CASCADE,
    text       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE boards (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    scene_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE review_overrides (
    scope         TEXT NOT NULL CHECK (scope IN ('book', 'page', 'pair', 'region', 'item')),
    target        TEXT NOT NULL,                        -- stable key (book sha256, "sha:page", ...), not a row id
    decision_json TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (scope, target)
) WITHOUT ROWID;
CREATE TABLE settings_kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

-- ---------------------------------------------------------------- groups
CREATE TABLE dup_groups (
    id         INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL
);
CREATE TABLE dup_members (
    group_id INTEGER NOT NULL REFERENCES dup_groups (id) ON DELETE CASCADE,
    item_id  INTEGER NOT NULL UNIQUE REFERENCES items (id) ON DELETE CASCADE,
    distance INTEGER,
    PRIMARY KEY (group_id, item_id)
) WITHOUT ROWID;
CREATE TABLE evolution_groups (
    id         INTEGER PRIMARY KEY,
    name       TEXT,
    work_id    INTEGER REFERENCES works (id) ON DELETE SET NULL,
    origin     TEXT NOT NULL DEFAULT 'auto' CHECK (origin IN ('auto', 'manual')),
    created_at TEXT NOT NULL
);
CREATE TABLE evolution_members (
    group_id INTEGER NOT NULL REFERENCES evolution_groups (id) ON DELETE CASCADE,
    item_id  INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    ord      INTEGER NOT NULL DEFAULT 0,
    stage    TEXT,                                      -- sketch | rough | final ...
    PRIMARY KEY (group_id, item_id)
) WITHOUT ROWID;

-- ---------------------------------------------------------------- processing
CREATE TABLE jobs (
    id          INTEGER PRIMARY KEY,
    item_id     INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,   -- a book's stages key on its 'book' item
    stage       TEXT    NOT NULL,                       -- extract | thumb | color | phash | ocr | embed | autotag | caption ...
    version     TEXT    NOT NULL,                       -- stage version this job produces, e.g. "v1" or "mistral-embed-1b:v1"
    status      TEXT    NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    priority    INTEGER NOT NULL DEFAULT 0,
    attempts    INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    created_at  TEXT    NOT NULL,
    started_at  TEXT,
    finished_at TEXT,
    UNIQUE (item_id, stage)
);
CREATE INDEX ix_jobs_queue ON jobs (status, stage, priority DESC, id);

CREATE TABLE stage_versions (
    item_id INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    stage   TEXT    NOT NULL,
    version TEXT    NOT NULL,
    done_at TEXT    NOT NULL,
    PRIMARY KEY (item_id, stage)
) WITHOUT ROWID;
