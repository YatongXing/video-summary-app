-- Additive, backward-compatible migration for:
-- 1. Caching ASR transcripts for FULL_MEDIA Bilibili tasks
-- 2. Checkpointing completed visual_facts batches across manual retries
-- 3. Relaxing requested_model CHECK for future registered models
-- 4. Recording sanitized structural diagnostic_reason in model_calls (Admin-only)

ALTER TABLE tasks
    DROP CONSTRAINT IF EXISTS tasks_bilibili_evidence_check,
    ADD CONSTRAINT tasks_bilibili_evidence_check CHECK (
        bilibili_evidence IN ('FULL_MEDIA', 'PLATFORM_SUBTITLES', 'AUDIO_ONLY')
        AND (input_kind = 'BILIBILI' OR bilibili_evidence = 'FULL_MEDIA')
        AND (bilibili_transcript IS NULL OR bilibili_evidence IN ('AUDIO_ONLY', 'FULL_MEDIA'))
    );

ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS visual_facts_cache jsonb;

ALTER TABLE tasks
    DROP CONSTRAINT IF EXISTS tasks_requested_model_check,
    ADD CONSTRAINT tasks_requested_model_check CHECK (
        requested_model ~ '^[A-Za-z0-9_.:-]{1,128}$'
    );

ALTER TABLE model_calls
    ADD COLUMN IF NOT EXISTS diagnostic_reason text
        CHECK (diagnostic_reason IS NULL OR length(diagnostic_reason) <= 512);
