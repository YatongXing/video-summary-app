-- Task-level subtitles (source-language cues for display; nullable when absent).
SET LOCAL lock_timeout = '5s';
ALTER TABLE tasks ADD COLUMN subtitles jsonb;
