ALTER TABLE inbox ADD COLUMN tag TEXT;
CREATE INDEX idx_tag ON inbox(tag);
