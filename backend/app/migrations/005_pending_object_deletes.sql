-- Transactional outbox table for S3/R2 object deletions triggered by account deletion.

CREATE TABLE pending_object_deletes (
    storage_key text PRIMARY KEY CHECK (length(storage_key) > 0),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX pending_object_deletes_created_idx
    ON pending_object_deletes (created_at ASC);
