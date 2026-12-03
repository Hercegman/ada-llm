-- A scene is either a window of speech or the caption of one shot.
ALTER TABLE media_scenes
    ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'speech'
    CHECK (kind IN ('speech', 'shot'));
