-- Flat-lay photos are often shot sideways or upside down. Clockwise degrees applied to the derived copies
-- (the original file is never touched), so that the collar is at the top.
ALTER TABLE photos
    ADD COLUMN rotation smallint NOT NULL DEFAULT 0 CHECK (rotation IN (0, 90, 180, 270));
