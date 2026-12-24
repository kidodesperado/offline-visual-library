-- Schema v2. The grid lays out tiles before their thumbnails load, so it
-- needs each thumbnail's size: EXIF orientation and the 3:1 crop of very tall pictures
-- make it differ from the original's width and height. Written by the thumb stage (v2).
ALTER TABLE items ADD COLUMN thumb_w INTEGER;
ALTER TABLE items ADD COLUMN thumb_h INTEGER;
