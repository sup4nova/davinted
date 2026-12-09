-- Regions to erase on the derived copies of a photo (a tattoo, a spot): [{"polygon": [[x, y], ...], "skin": [x, y]}],
-- coordinates relative to the photo after rotation (0-1). The original file is never touched.
ALTER TABLE photos
    ADD COLUMN retouch jsonb NOT NULL DEFAULT '[]'::jsonb;
