-- Dynamic model provider management (video processing & ASR) and relaxed model ID constraints.

-- Relax task model ID CHECK constraints to allow '/' (e.g. SiliconFlow, OpenRouter, Together).
ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_requested_model_check;
ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_requested_asr_model_check;

ALTER TABLE tasks
    ADD CONSTRAINT tasks_requested_model_check
        CHECK (requested_model ~ '^[A-Za-z0-9_.:/-]{1,128}$');
ALTER TABLE tasks
    ADD CONSTRAINT tasks_requested_asr_model_check
        CHECK (requested_asr_model IS NULL OR requested_asr_model ~ '^[A-Za-z0-9_.:/-]{1,128}$');

CREATE TABLE model_providers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id uuid REFERENCES users(id) ON DELETE CASCADE,
    builtin_key text UNIQUE,
    category text NOT NULL CHECK (category IN ('video', 'asr')),
    provider_type text NOT NULL CHECK (provider_type IN ('built-in', 'custom')),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 64),
    protocol text NOT NULL DEFAULT 'openai_compat'
        CHECK (protocol IN ('openai_compat', 'dashscope_filetrans')),
    base_url text NOT NULL DEFAULT '',
    api_key_encrypted text,
    api_key_hint text NOT NULL DEFAULT '',
    supports_vision boolean NOT NULL DEFAULT true,
    discovered_models jsonb NOT NULL DEFAULT '[]'::jsonb,
    selected_models jsonb NOT NULL DEFAULT '[]'::jsonb,
    enabled boolean NOT NULL DEFAULT false,
    verified boolean NOT NULL DEFAULT false,
    verified_at timestamptz,
    last_test_error text,
    sort_order integer NOT NULL DEFAULT 100,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (
        (provider_type = 'built-in' AND owner_user_id IS NULL AND builtin_key IS NOT NULL)
        OR (provider_type = 'custom' AND owner_user_id IS NOT NULL AND builtin_key IS NULL)
    )
);

CREATE INDEX model_providers_owner_category_idx
    ON model_providers (owner_user_id, category, sort_order, created_at);

CREATE TABLE user_builtin_provider_prefs (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider_id uuid NOT NULL REFERENCES model_providers(id) ON DELETE CASCADE,
    enabled boolean NOT NULL DEFAULT true,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, provider_id)
);

ALTER TABLE tasks
    ADD COLUMN requested_model_provider_id uuid REFERENCES model_providers(id) ON DELETE SET NULL,
    ADD COLUMN requested_asr_provider_id uuid REFERENCES model_providers(id) ON DELETE SET NULL;
