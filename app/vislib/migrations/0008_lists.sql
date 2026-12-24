-- Schema v8: the user's own lists ('To draw', 'Liked', ...) and Favourites.
--
-- The tables exist since 0001 (collections, collection_items, favorites); the app calls a
-- collection a "list" (the word "Collection" already names folder collections). Added here:
--
-- 1. collections.color: a palette key c1..c8 (the app maps it to a muted colour), not a hex
--    value, so a later palette change needs no migration. Existing rows get the colours in
--    turn, by id.
-- 2. collections.position: the user's order of the lists (the sidebar, the Lists tab, the
--    picker). Existing rows keep the order they were made in (by id).
-- 3. ix_collection_items_pos: a list's pictures in "My order" (position; a new member gets the
--    list's lowest position minus 1, so it shows first).
--
-- collection_items.position and added_at, favorites.added_at exist already. Favourites have
-- no manual order: newest added first.

ALTER TABLE collections ADD COLUMN color TEXT NOT NULL DEFAULT 'c1';
ALTER TABLE collections ADD COLUMN position REAL NOT NULL DEFAULT 0;
UPDATE collections SET position = id, color = 'c' || (((id - 1) % 8) + 1);
CREATE INDEX ix_collection_items_pos ON collection_items (collection_id, position);
CREATE INDEX ix_favorites_added ON favorites (added_at);
-- The user-data export (rewritten after every list or tag change) and a restore read only the
-- manual tag rows; without this index each export scanned all of item_tags (about 0.4 s on
-- 565k rows, so every heart was late). Small: it holds the user's own rows only.
CREATE INDEX ix_item_tags_manual ON item_tags (item_id, tag_id) WHERE origin = 'manual';
