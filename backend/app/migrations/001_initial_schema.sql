-- Clean baseline schema for Video Summary App.
-- Platform-agnostic, shared-nothing, PostgreSQL-backed queue, dynamic model providers & metadata store.

CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email_normalized text NOT NULL UNIQUE CHECK (length(email_normalized) > 0),
    username text NOT NULL CHECK (length(btrim(username)) BETWEEN 1 AND 32),
    password_hash text NOT NULL CHECK (length(password_hash) > 0),
    role text NOT NULL DEFAULT 'USER' CHECK (role IN ('USER', 'ADMIN')),
    credits_available smallint NOT NULL DEFAULT 1 CHECK (credits_available >= 0),
    recovery_started_at timestamptz,
    theme_preference text NOT NULL DEFAULT 'system'
        CHECK (theme_preference IN ('system', 'light', 'gray', 'black')),
    language_preference text NOT NULL DEFAULT 'zh'
        CHECK (language_preference IN ('zh', 'en')),
    disabled_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE CHECK (length(token_hash) > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    CHECK (expires_at > created_at),
    CHECK (revoked_at IS NULL OR revoked_at >= created_at)
);
CREATE INDEX sessions_user_active_idx ON sessions (user_id, expires_at)
    WHERE revoked_at IS NULL;

CREATE TABLE auth_limits (
    scope text NOT NULL,
    subject_hash text NOT NULL,
    window_started_at timestamptz NOT NULL DEFAULT now(),
    failure_count integer NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    blocked_until timestamptz,
    PRIMARY KEY (scope, subject_hash)
);
CREATE INDEX auth_limits_expiry_idx ON auth_limits (window_started_at);

CREATE TABLE model_providers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope text NOT NULL DEFAULT 'personal' CHECK (scope IN ('global', 'personal')),
    owner_user_id uuid REFERENCES users(id) ON DELETE CASCADE,
    category text NOT NULL CHECK (category IN ('video', 'asr')),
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
        (scope = 'global' AND owner_user_id IS NULL)
        OR (scope = 'personal' AND owner_user_id IS NOT NULL)
    )
);
CREATE INDEX model_providers_owner_category_idx
    ON model_providers (owner_user_id, category, sort_order, created_at);
CREATE INDEX model_providers_scope_category_idx
    ON model_providers (scope, category, sort_order, created_at);

CREATE TABLE user_global_provider_prefs (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider_id uuid NOT NULL REFERENCES model_providers(id) ON DELETE CASCADE,
    enabled boolean NOT NULL DEFAULT true,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, provider_id)
);

CREATE TABLE tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source_type text NOT NULL CHECK (source_type IN ('LOCAL', 'URL')),
    source_platform text,
    source_url text,
    source_meta jsonb,
    combine_visual boolean NOT NULL DEFAULT false,
    display_filename text,
    duration_seconds numeric(12, 3) CHECK (duration_seconds IS NULL OR duration_seconds > 0),
    requested_model text NOT NULL
        CHECK (requested_model ~ '^[A-Za-z0-9_.:/-]{1,128}$'),
    requested_model_provider_id uuid REFERENCES model_providers(id) ON DELETE SET NULL,
    requested_asr_model text
        CHECK (requested_asr_model IS NULL OR requested_asr_model ~ '^[A-Za-z0-9_.:/-]{1,128}$'),
    requested_asr_provider_id uuid REFERENCES model_providers(id) ON DELETE SET NULL,
    evidence_mode text NOT NULL DEFAULT 'FULL_MEDIA'
        CHECK (evidence_mode IN ('FULL_MEDIA', 'PLATFORM_SUBTITLES', 'AUDIO_ONLY')),
    output_language text NOT NULL DEFAULT 'zh'
        CHECK (output_language IN ('zh', 'en')),
    note_style text NOT NULL DEFAULT 'detailed'
        CHECK (note_style IN ('detailed', 'minimal', 'tutorial', 'meeting_minutes')),
    extra_prompt text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'QUEUED'
        CHECK (status IN ('QUEUED', 'PROCESSING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    stage text NOT NULL DEFAULT 'QUEUED'
        CHECK (stage IN ('QUEUED', 'DOWNLOADING', 'PREPARING', 'TRANSCRIBING', 'SUMMARIZING', 'COMPLETED')),
    transcript jsonb,
    subtitles jsonb,
    visual_facts_cache jsonb,
    failure_category text CHECK (failure_category IS NULL OR failure_category IN
        ('USER_INPUT', 'INTERNAL', 'EXTERNAL_TIMEOUT', 'EXTERNAL_RATE_LIMIT',
         'EXTERNAL_UNAVAILABLE', 'UNKNOWN', 'USER_CANCELLED')),
    failure_code text,
    retry_count integer NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
    cooldown_until timestamptz,
    lease_generation bigint NOT NULL DEFAULT 0 CHECK (lease_generation >= 0),
    lease_owner text,
    lease_expires_at timestamptz,
    last_heartbeat_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    submitted_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    deletion_requested_at timestamptz,
    deleted_at timestamptz,
    UNIQUE (id, user_id),
    CHECK (deleted_at IS NULL OR deletion_requested_at IS NOT NULL)
);
CREATE INDEX tasks_queue_idx ON tasks (submitted_at, user_id, id)
    WHERE status = 'QUEUED' AND deletion_requested_at IS NULL;
CREATE INDEX tasks_user_history_idx ON tasks (user_id, created_at DESC, id DESC)
    WHERE deletion_requested_at IS NULL AND deleted_at IS NULL;
CREATE INDEX tasks_expired_lease_idx ON tasks (lease_expires_at)
    WHERE status = 'PROCESSING';
CREATE INDEX tasks_deletion_idx ON tasks (deletion_requested_at)
    WHERE deletion_requested_at IS NOT NULL AND deleted_at IS NULL;

CREATE TABLE task_attempts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    user_id uuid NOT NULL,
    attempt_number integer NOT NULL CHECK (attempt_number >= 0),
    lease_generation bigint NOT NULL CHECK (lease_generation >= 0),
    status text NOT NULL CHECK (status IN ('PROCESSING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    failure_category text CHECK (failure_category IS NULL OR failure_category IN
        ('USER_INPUT', 'INTERNAL', 'EXTERNAL_TIMEOUT', 'EXTERNAL_RATE_LIMIT',
         'EXTERNAL_UNAVAILABLE', 'UNKNOWN', 'USER_CANCELLED')),
    failure_code text,
    FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE,
    UNIQUE (task_id, attempt_number),
    UNIQUE (task_id, lease_generation),
    UNIQUE (id, task_id, user_id),
    CHECK (finished_at IS NULL OR finished_at >= started_at)
);
CREATE INDEX task_attempts_task_started_idx ON task_attempts (task_id, started_at);

CREATE TABLE task_results (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    user_id uuid NOT NULL,
    language text NOT NULL CHECK (language IN ('zh', 'en')),
    lease_generation bigint NOT NULL,
    note_style text NOT NULL CHECK (note_style IN ('detailed', 'minimal', 'tutorial', 'meeting_minutes')),
    markdown text NOT NULL CHECK (length(markdown) > 0),
    export_document jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE,
    UNIQUE (task_id, language)
);
CREATE INDEX task_results_owner_idx ON task_results (user_id, task_id);

CREATE TABLE media_assets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    user_id uuid NOT NULL,
    asset_kind text NOT NULL CHECK (asset_kind IN ('ORIGINAL')),
    storage_key text NOT NULL UNIQUE CHECK (length(storage_key) > 0),
    byte_size bigint CHECK (byte_size IS NULL OR byte_size >= 0),
    has_audio boolean,
    cleanup_state text NOT NULL DEFAULT 'REGISTERED'
        CHECK (cleanup_state IN ('REGISTERED', 'DELETED', 'FAILED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE,
    CHECK (deleted_at IS NULL OR cleanup_state = 'DELETED')
);
CREATE INDEX media_assets_task_cleanup_idx ON media_assets (task_id, cleanup_state);

CREATE TABLE model_calls (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    user_id uuid NOT NULL,
    attempt_id uuid NOT NULL,
    lease_generation bigint NOT NULL,
    status text NOT NULL CHECK (status IN ('RUNNING', 'SUCCEEDED', 'FAILED')),
    model_version text NOT NULL,
    execution_phase text,
    asr_provider_task_id text,
    request_id text,
    input_tokens bigint CHECK (input_tokens IS NULL OR input_tokens >= 0),
    output_tokens bigint CHECK (output_tokens IS NULL OR output_tokens >= 0),
    cached_tokens bigint CHECK (cached_tokens IS NULL OR cached_tokens >= 0),
    error_category text,
    diagnostic_reason text CHECK (diagnostic_reason IS NULL OR length(diagnostic_reason) <= 512),
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    FOREIGN KEY (attempt_id, task_id, user_id) REFERENCES task_attempts(id, task_id, user_id) ON DELETE CASCADE,
    UNIQUE (task_id, lease_generation)
);
CREATE INDEX model_calls_task_time_idx ON model_calls (task_id, created_at);

CREATE TABLE quota_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    task_id uuid,
    event_key text NOT NULL UNIQUE CHECK (length(event_key) > 0),
    event_type text NOT NULL CHECK (event_type IN ('SPEND', 'REFUND', 'RECOVER')),
    delta smallint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE,
    CHECK ((event_type = 'SPEND' AND delta = -1 AND task_id IS NOT NULL)
        OR (event_type = 'REFUND' AND delta = 1 AND task_id IS NOT NULL)
        OR (event_type = 'RECOVER' AND delta = 1 AND task_id IS NULL))
);
CREATE UNIQUE INDEX quota_once_spend_idx ON quota_events (task_id)
    WHERE event_type = 'SPEND';
CREATE UNIQUE INDEX quota_once_refund_idx ON quota_events (task_id)
    WHERE event_type = 'REFUND';
CREATE INDEX quota_events_user_time_idx ON quota_events (user_id, created_at);
