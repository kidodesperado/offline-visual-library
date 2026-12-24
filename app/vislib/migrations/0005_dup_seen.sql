-- Schema v5 (review). The duplicate refresh is incremental: it remembers what
-- each picture looked like when its similar pictures were last searched (`sig` = its vector's
-- time, its thumbnail's version and its pHash), so a refresh searches again only for the
-- pictures that are new or changed, and drops the checks of pictures that left.
CREATE TABLE dup_seen (
    item_id INTEGER PRIMARY KEY REFERENCES items (id) ON DELETE CASCADE,
    sig     TEXT    NOT NULL
);
DELETE FROM settings_kv WHERE key = 'dups:state';  -- the first refresh's whole-library state (replaced by dup_seen)
