-- Schema v7: the user's value wins in a one-value facet, and tags are found by
-- the word search.
--
-- 1. single_facets: the facets that keep one value per picture (``choice: single`` in
--    autotag.yaml; vislib.tags.sync_single_facets keeps the table equal to the file). In such
--    a facet a manual value (origin 'manual', tombstone 0) hides every other value of the facet
--    on that picture, whoever writes them now or later (a stage, a re-import). tag_index is
--    now worked out per (picture, facet) from the view tag_effective: a tag is effective when
--    some row gives it, no manual tombstone hides it, and no manual value of another tag of
--    the same one-value facet overrides it (of two manual values, the newest wins). The
--    triggers change only the tag_index rows that really change (plain INSERT ... WHERE NOT
--    EXISTS: an upsert's conflict rule would override a trigger's OR IGNORE). While
--    autotag.yaml cannot be read the table keeps its rows.
-- 2. texts rows of kind 'tags' (one per picture and origin: 'manual' = tags the user added or
--    pinned, 'auto' = the others) hold the picture's effective tag values (folded, from
--    tags.value_key), so the FTS word search finds them (view tag_words). Left out: Source,
--    Format and Quality (every picture has one; "low" would find every small picture) and the
--    Type values that only repeat the picture's kind (Book page, Film still ...: the kind
--    filter does that). Kept by triggers on tag_index and item_tags; the importer and the
--    stages never touch these rows (they own other kinds).

CREATE TABLE single_facets (
    facet TEXT PRIMARY KEY
) WITHOUT ROWID;

CREATE VIEW tag_effective AS
SELECT DISTINCT it.item_id, it.tag_id, t.facet
FROM item_tags it JOIN tags t ON t.id = it.tag_id
WHERE it.tombstone = 0
  AND NOT EXISTS (SELECT 1 FROM item_tags z WHERE z.item_id = it.item_id AND z.tag_id = it.tag_id AND z.tombstone = 1)
  AND NOT (t.facet IN (SELECT facet FROM single_facets) AND EXISTS (
      SELECT 1 FROM item_tags m JOIN tags mt ON mt.id = m.tag_id
      WHERE m.item_id = it.item_id AND m.origin = 'manual' AND m.tombstone = 0
        AND m.tag_id <> it.tag_id AND mt.facet = t.facet
        -- two of the user's values (a facet that became one-value, an older export restored):
        -- the newest wins (then the higher tag id), so the facet always shows one of them
        AND NOT (it.origin = 'manual' AND (it.created_at > m.created_at
                 OR (it.created_at = m.created_at AND it.tag_id > m.tag_id)))));

CREATE VIEW tag_words AS
SELECT ti.item_id, t.facet, t.value, t.value_key,
       CASE WHEN EXISTS (SELECT 1 FROM item_tags m WHERE m.item_id = ti.item_id AND m.tag_id = ti.tag_id
                         AND m.origin = 'manual' AND m.tombstone = 0) THEN 'manual' ELSE 'auto' END AS origin
FROM tag_index ti JOIN tags t ON t.id = ti.tag_id
WHERE t.facet NOT IN ('Source', 'Format', 'Quality')
  AND NOT (t.facet = 'Type' AND t.value IN ('Book page', 'Book picture', 'Book spread', 'Film still',
                                            'Film clip', 'Game screen', 'Game clip'));

DROP TRIGGER item_tags_ai;
DROP TRIGGER item_tags_ad;
DROP TRIGGER item_tags_au;

CREATE TRIGGER item_tags_ai AFTER INSERT ON item_tags BEGIN
    DELETE FROM tag_index WHERE item_id = new.item_id
      AND tag_id IN (SELECT id FROM tags WHERE facet = (SELECT facet FROM tags WHERE id = new.tag_id))
      AND tag_id NOT IN (SELECT tag_id FROM tag_effective WHERE item_id = new.item_id);
    INSERT INTO tag_index (tag_id, item_id)
    SELECT tag_id, item_id FROM tag_effective
    WHERE item_id = new.item_id AND facet = (SELECT facet FROM tags WHERE id = new.tag_id)
      AND NOT EXISTS (SELECT 1 FROM tag_index x WHERE x.tag_id = tag_effective.tag_id AND x.item_id = tag_effective.item_id)
      AND EXISTS (SELECT 1 FROM items WHERE id = new.item_id);
    -- a manual row can move an effective tag's words from 'auto' to 'manual'
    DELETE FROM texts WHERE item_id = new.item_id AND kind = 'tags' AND new.origin = 'manual';
    INSERT INTO texts (item_id, kind, origin, text, search, updated_at)
    SELECT new.item_id, 'tags', w.origin, group_concat(w.value, ', '), group_concat(w.value_key, ' '),
           strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    FROM (SELECT origin, value, value_key FROM tag_words WHERE item_id = new.item_id ORDER BY facet, value_key) w
    WHERE new.origin = 'manual' AND EXISTS (SELECT 1 FROM items WHERE id = new.item_id)
    GROUP BY w.origin;
END;

CREATE TRIGGER item_tags_ad AFTER DELETE ON item_tags BEGIN
    DELETE FROM tag_index WHERE item_id = old.item_id
      AND tag_id IN (SELECT id FROM tags WHERE facet = (SELECT facet FROM tags WHERE id = old.tag_id))
      AND tag_id NOT IN (SELECT tag_id FROM tag_effective WHERE item_id = old.item_id);
    INSERT INTO tag_index (tag_id, item_id)
    SELECT tag_id, item_id FROM tag_effective
    WHERE item_id = old.item_id AND facet = (SELECT facet FROM tags WHERE id = old.tag_id)
      AND NOT EXISTS (SELECT 1 FROM tag_index x WHERE x.tag_id = tag_effective.tag_id AND x.item_id = tag_effective.item_id)
      AND EXISTS (SELECT 1 FROM items WHERE id = old.item_id);
    DELETE FROM texts WHERE item_id = old.item_id AND kind = 'tags' AND old.origin = 'manual';
    INSERT INTO texts (item_id, kind, origin, text, search, updated_at)
    SELECT old.item_id, 'tags', w.origin, group_concat(w.value, ', '), group_concat(w.value_key, ' '),
           strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    FROM (SELECT origin, value, value_key FROM tag_words WHERE item_id = old.item_id ORDER BY facet, value_key) w
    WHERE old.origin = 'manual' AND EXISTS (SELECT 1 FROM items WHERE id = old.item_id)
    GROUP BY w.origin;
END;

-- an update (a tombstone set or cleared, a row touched to run these again): the old and the
-- new (picture, facet) are worked out again
CREATE TRIGGER item_tags_au AFTER UPDATE ON item_tags BEGIN
    DELETE FROM tag_index WHERE item_id IN (old.item_id, new.item_id)
      AND tag_id IN (SELECT id FROM tags WHERE facet IN ((SELECT facet FROM tags WHERE id = old.tag_id),
                                                         (SELECT facet FROM tags WHERE id = new.tag_id)))
      AND NOT EXISTS (SELECT 1 FROM tag_effective e WHERE e.item_id = tag_index.item_id AND e.tag_id = tag_index.tag_id);
    INSERT INTO tag_index (tag_id, item_id)
    SELECT tag_id, item_id FROM tag_effective
    WHERE item_id IN (old.item_id, new.item_id)
      AND facet IN ((SELECT facet FROM tags WHERE id = old.tag_id), (SELECT facet FROM tags WHERE id = new.tag_id))
      AND NOT EXISTS (SELECT 1 FROM tag_index x WHERE x.tag_id = tag_effective.tag_id AND x.item_id = tag_effective.item_id)
      AND EXISTS (SELECT 1 FROM items WHERE id = tag_effective.item_id);
    DELETE FROM texts WHERE item_id IN (old.item_id, new.item_id) AND kind = 'tags'
      AND 'manual' IN (old.origin, new.origin);
    INSERT INTO texts (item_id, kind, origin, text, search, updated_at)
    SELECT w.item_id, 'tags', w.origin, group_concat(w.value, ', '), group_concat(w.value_key, ' '),
           strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    FROM (SELECT item_id, origin, value, value_key FROM tag_words
          WHERE item_id IN (old.item_id, new.item_id) ORDER BY item_id, facet, value_key) w
    WHERE 'manual' IN (old.origin, new.origin) AND EXISTS (SELECT 1 FROM items WHERE id = w.item_id)
    GROUP BY w.item_id, w.origin;
END;

-- the picture's tag words follow every change of its effective tags
CREATE TRIGGER tag_index_ai AFTER INSERT ON tag_index BEGIN
    DELETE FROM texts WHERE item_id = new.item_id AND kind = 'tags';
    INSERT INTO texts (item_id, kind, origin, text, search, updated_at)
    SELECT new.item_id, 'tags', w.origin, group_concat(w.value, ', '), group_concat(w.value_key, ' '),
           strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    FROM (SELECT origin, value, value_key FROM tag_words WHERE item_id = new.item_id ORDER BY facet, value_key) w
    GROUP BY w.origin;
END;

CREATE TRIGGER tag_index_ad AFTER DELETE ON tag_index BEGIN
    DELETE FROM texts WHERE item_id = old.item_id AND kind = 'tags';
    INSERT INTO texts (item_id, kind, origin, text, search, updated_at)
    SELECT old.item_id, 'tags', w.origin, group_concat(w.value, ', '), group_concat(w.value_key, ' '),
           strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    FROM (SELECT origin, value, value_key FROM tag_words WHERE item_id = old.item_id ORDER BY facet, value_key) w
    WHERE EXISTS (SELECT 1 FROM items WHERE id = old.item_id)
    GROUP BY w.origin;
END;

-- the tag words of every picture, once (single_facets is empty here: tag_index stays as it is)
INSERT INTO texts (item_id, kind, origin, text, search, updated_at)
SELECT w.item_id, 'tags', w.origin, group_concat(w.value, ', '), group_concat(w.value_key, ' '),
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM (SELECT item_id, origin, value, value_key FROM tag_words ORDER BY item_id, facet, value_key) w
GROUP BY w.item_id, w.origin;
