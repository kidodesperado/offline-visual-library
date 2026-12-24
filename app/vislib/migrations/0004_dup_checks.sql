-- Schema v4. Near-duplicate checks: one row per candidate pair of pictures
-- (a < b) that the pixel check has looked at, so a refresh only checks new or changed pairs.
-- `key` = the rule's version and both thumbnails' versions: any change checks the pair again.
-- `same` = 1 when the check found the same picture; `detail` holds its measures (JSON).
-- dup_groups / dup_members (schema v1) are rebuilt from the `same` pairs after each refresh.
CREATE TABLE dup_checks (
    a      INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    b      INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    key    TEXT    NOT NULL,
    same   INTEGER NOT NULL CHECK (same IN (0, 1)),
    detail TEXT,
    PRIMARY KEY (a, b),
    CHECK (a < b)
) WITHOUT ROWID;
CREATE INDEX dup_checks_b ON dup_checks (b);
