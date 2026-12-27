-- Round 5 audit hardening:
-- 1. Anti-farming email digests (survive account deletion without retaining plaintext emails).
-- 2. Preserve anonymized credit_ledger rows (user_id -> NULL, task_id -> NULL) on user deletion.
-- 3. Track upload_intents.object_deleted_at so crash windows never leak orphan S3/R2 objects.

CREATE TABLE trial_grant_emails (
    email_digest text PRIMARY KEY CHECK (length(email_digest) > 0),
    granted_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE redemption_claim_emails (
    code_id uuid NOT NULL REFERENCES redemption_codes(id) ON DELETE CASCADE,
    email_digest text NOT NULL CHECK (length(email_digest) > 0),
    claimed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (code_id, email_digest)
);

ALTER TABLE credit_ledger
    ALTER COLUMN user_id DROP NOT NULL;

DO $$
DECLARE
    fk_name text;
BEGIN
    FOR fk_name IN
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        JOIN pg_class rt ON rt.oid = c.confrelid
        WHERE c.contype = 'f'
          AND t.relname = 'credit_ledger'
          AND rt.relname = 'users'
    LOOP
        EXECUTE format('ALTER TABLE credit_ledger DROP CONSTRAINT %I', fk_name);
    END LOOP;
END $$;

ALTER TABLE credit_ledger
    ADD CONSTRAINT credit_ledger_user_fk
    FOREIGN KEY (user_id) REFERENCES users(id)
    ON DELETE SET NULL (user_id);

ALTER TABLE upload_intents
    ADD COLUMN object_deleted_at timestamptz;

CREATE INDEX upload_intents_cleanup_idx
    ON upload_intents (expires_at ASC)
    WHERE status = 'PENDING'
       OR (status IN ('EXPIRED', 'ABORTED') AND object_deleted_at IS NULL);
