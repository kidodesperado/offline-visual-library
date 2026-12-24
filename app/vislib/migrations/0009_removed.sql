-- Schema v9: pictures, videos and books that were taken out of the library stay away.
--
-- 1. removed_files: the content of every file the user took out (the original, its data file,
--    a title's _info.json). The same file may still lie in a watched folder: an update leaves
--    it there (vislib.importer, "removed_by_you"). A row goes as soon as a file with this
--    content is in source_files again (the user added it by hand). source_key: only of a
--    book, so that a damaged copy of it in a watched folder stays away too.
-- 2. items and source_files never give an id a second time (AUTOINCREMENT). Thumbnails are
--    named by the id, Undo holds ids, and a copy on a drive knows by them what is new. The
--    ids that are there stay as they are. A table cannot get this later, so both are built
--    anew: put aside, made again under their own name (triggers and views name them), filled.
-- 3. Two indexes: without them every row that goes looks through a whole table.

CREATE TABLE removed_files (
    sha256     TEXT    PRIMARY KEY CHECK (length(sha256) = 64),
    size       INTEGER NOT NULL,
    source_key TEXT,
    removed_at TEXT    NOT NULL
) WITHOUT ROWID;
CREATE INDEX ix_removed_files_key ON removed_files (source_key) WHERE source_key IS NOT NULL;

-- ---------------------------------------------------------------- source_files
CREATE TABLE v9_source_files AS SELECT * FROM source_files;
DROP TABLE source_files;
CREATE TABLE source_files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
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
INSERT INTO source_files (id, root_key, relpath, relpath_key, kind, media, size, mtime_ns, sha256, status, error,
                          source_key, sidecar_of, imported_from, imported_at, import_mode)
SELECT id, root_key, relpath, relpath_key, kind, media, size, mtime_ns, sha256, status, error,
       source_key, sidecar_of, imported_from, imported_at, import_mode
FROM v9_source_files ORDER BY id;
DROP TABLE v9_source_files;
CREATE INDEX ix_source_files_sha256  ON source_files (sha256);
CREATE INDEX ix_source_files_key     ON source_files (kind, source_key);
CREATE INDEX ix_source_files_status  ON source_files (status) WHERE status <> 'ok';
CREATE INDEX ix_source_files_sidecar ON source_files (sidecar_of) WHERE sidecar_of IS NOT NULL;

-- ---------------------------------------------------------------- items
CREATE TABLE v9_items AS SELECT * FROM items;
DROP TABLE items;
CREATE TABLE items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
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
    thumb_w         INTEGER,                            -- the thumbnail's size: the grid lays out tiles before they load
    thumb_h         INTEGER,
    CHECK (bbox_w IS NULL OR (bbox_w > 0 AND bbox_h > 0))
);
INSERT INTO items (id, item_key, kind, parent_id, source_file_id, work_id, source_kind, title, page_no, timestamp_s,
                   bbox_x, bbox_y, bbox_w, bbox_h, width, height, quality, phash, hidden, hidden_reason, metadata_only,
                   broken_original, source_missing, meta_json, created_at, updated_at, thumb_w, thumb_h)
SELECT id, item_key, kind, parent_id, source_file_id, work_id, source_kind, title, page_no, timestamp_s,
       bbox_x, bbox_y, bbox_w, bbox_h, width, height, quality, phash, hidden, hidden_reason, metadata_only,
       broken_original, source_missing, meta_json, created_at, updated_at, thumb_w, thumb_h
FROM v9_items ORDER BY id;
DROP TABLE v9_items;
CREATE INDEX ix_items_parent      ON items (parent_id);
CREATE INDEX ix_items_source_file ON items (source_file_id);
CREATE INDEX ix_items_work        ON items (work_id);
CREATE INDEX ix_items_browse      ON items (source_kind, kind, hidden, created_at);
CREATE INDEX ix_items_phash       ON items (phash) WHERE phash IS NOT NULL;
CREATE INDEX ix_items_grid        ON items (created_at, source_file_id, page_no, hidden, kind, source_kind,
                                            work_id, hidden_reason, title COLLATE NOCASE);
CREATE INDEX ix_items_textpage    ON items (kind, source_kind, work_id) WHERE hidden_reason = 'text_page';
CREATE INDEX ix_items_work_nn     ON items (work_id, hidden, kind, source_kind) WHERE work_id IS NOT NULL;

CREATE INDEX ix_evolution_members_item ON evolution_members (item_id);
