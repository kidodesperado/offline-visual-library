-- Schema v3. Image-text embeddings, one per item, written by the GPU
-- stage `embed`. The vector is float16, little-endian (dim * 2 bytes), L2-normalised;
-- `model` names the folder under models/ that made it (library.toml models.embedding),
-- so a model change leaves the old rows to be replaced and search never mixes models.
-- Search loads them into memory (vislib.vectors): an exact scan, filters as masks.
CREATE TABLE embeddings (
    item_id    INTEGER PRIMARY KEY REFERENCES items (id) ON DELETE CASCADE,
    model      TEXT    NOT NULL,
    dim        INTEGER NOT NULL CHECK (dim > 0),
    vec        BLOB    NOT NULL CHECK (length(vec) = dim * 2),
    updated_at TEXT    NOT NULL
);
CREATE INDEX embeddings_model ON embeddings (model);
