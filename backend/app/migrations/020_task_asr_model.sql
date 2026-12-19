-- Additive, backward-compatible migration for selectable modular ASR models.
ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS requested_asr_model text NOT NULL DEFAULT 'qwen-audio-3.1-asr-flash-filetrans'
        CHECK (requested_asr_model ~ '^[A-Za-z0-9_.:-]{1,128}$');
