-- SaaS P0/P1 launch migration: email verification, hybrid credits ledger, redemption codes, and presigned upload intents.

ALTER TABLE users
    ADD COLUMN email_verified_at timestamptz,
    ADD COLUMN trial_credits integer NOT NULL DEFAULT 0 CHECK (trial_credits >= 0),
    ADD COLUMN paid_credits integer NOT NULL DEFAULT 0 CHECK (paid_credits >= 0);

-- Preserve access for existing accounts created prior to email verification launch.
UPDATE users SET email_verified_at = created_at WHERE email_verified_at IS NULL;

CREATE TABLE email_verification_codes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email_normalized text NOT NULL,
    purpose text NOT NULL CHECK (purpose IN ('REGISTER_VERIFY', 'PASSWORD_RESET')),
    code_hash text NOT NULL CHECK (length(code_hash) > 0),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    expires_at timestamptz NOT NULL,
    consumed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX email_verification_codes_user_purpose_idx
    ON email_verification_codes (user_id, purpose, created_at DESC);
CREATE INDEX email_verification_codes_active_idx
    ON email_verification_codes (email_normalized, purpose, expires_at)
    WHERE consumed_at IS NULL;

CREATE TABLE redemption_codes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code_hash text NOT NULL UNIQUE CHECK (length(code_hash) > 0),
    code_prefix text NOT NULL CHECK (length(code_prefix) > 0),
    credits integer NOT NULL CHECK (credits > 0),
    max_uses integer NOT NULL DEFAULT 1 CHECK (max_uses > 0),
    used_count integer NOT NULL DEFAULT 0 CHECK (used_count >= 0 AND used_count <= max_uses),
    expires_at timestamptz,
    disabled_at timestamptz,
    note text NOT NULL DEFAULT '',
    created_by_user_id uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX redemption_codes_created_idx
    ON redemption_codes (created_at DESC);

CREATE TABLE redemption_claims (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code_id uuid NOT NULL REFERENCES redemption_codes(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    credits_granted integer NOT NULL CHECK (credits_granted > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (code_id, user_id)
);
CREATE INDEX redemption_claims_user_created_idx
    ON redemption_claims (user_id, created_at DESC);

ALTER TABLE tasks
    ADD COLUMN billing_bucket text NOT NULL DEFAULT 'NONE' CHECK (billing_bucket IN ('NONE', 'TRIAL', 'PAID')),
    ADD COLUMN billing_amount integer NOT NULL DEFAULT 0 CHECK (billing_amount >= 0);

CREATE TABLE credit_ledger (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    task_id uuid,
    event_key text NOT NULL UNIQUE CHECK (length(event_key) > 0),
    event_type text NOT NULL CHECK (event_type IN (
        'TRIAL_GRANT', 'REDEEM', 'ADMIN_GRANT',
        'SPEND_TRIAL', 'SPEND_PAID',
        'REFUND_TRIAL', 'REFUND_PAID'
    )),
    delta integer NOT NULL,
    bucket text NOT NULL CHECK (bucket IN ('TRIAL', 'PAID')),
    meta jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id) ON DELETE CASCADE
);
CREATE INDEX credit_ledger_user_created_idx
    ON credit_ledger (user_id, created_at DESC);

CREATE TABLE upload_intents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    storage_key text NOT NULL UNIQUE CHECK (length(storage_key) > 0),
    filename text NOT NULL CHECK (length(filename) > 0),
    content_type text NOT NULL DEFAULT 'application/octet-stream',
    declared_bytes bigint NOT NULL CHECK (declared_bytes > 0),
    max_bytes bigint NOT NULL CHECK (max_bytes > 0),
    status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'COMPLETED', 'EXPIRED', 'ABORTED')),
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX upload_intents_pending_expiry_idx
    ON upload_intents (status, expires_at)
    WHERE status = 'PENDING';
CREATE INDEX upload_intents_user_created_idx
    ON upload_intents (user_id, created_at DESC);
