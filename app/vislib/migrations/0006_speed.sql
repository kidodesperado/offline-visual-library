-- Schema v6: indexes for speed, measured on a library of 75,000 pictures.
-- No ANALYZE: plans were measured without statistics, and statistics changed them for the worse.

-- Grid pages sort ids on this narrow index, then read the cards of one page. created_at
-- comes first so that no filter query (hidden, kind, work, parent, file) is drawn to it.
CREATE INDEX ix_items_grid ON items (created_at, source_file_id, page_no, hidden, kind, source_kind,
                                     work_id, hidden_reason, title COLLATE NOCASE);
-- Facets: the text-page count and the works list (partial, so grid queries cannot pick them).
CREATE INDEX ix_items_textpage ON items (kind, source_kind, work_id) WHERE hidden_reason = 'text_page';
CREATE INDEX ix_items_work_nn ON items (work_id, hidden, kind, source_kind) WHERE work_id IS NOT NULL;
-- Search by colour: a box around the wanted colour, on its stronger axis.
CREATE INDEX ix_colors_b ON colors (b, a, l, weight);
CREATE INDEX ix_colors_a ON colors (a, b, l, weight);
-- Search by words: the item of a matching text without reading the text, and one- and
-- two-letter prefixes indexed (the first letters typed match most of the library).
CREATE INDEX ix_texts_id_item ON texts (id, item_id);
DROP TABLE texts_fts;
CREATE VIRTUAL TABLE texts_fts USING fts5 (
    search, content = 'texts', content_rowid = 'id',
    tokenize = 'unicode61 remove_diacritics 2', prefix = '1 2'
);
INSERT INTO texts_fts (texts_fts) VALUES ('rebuild');
