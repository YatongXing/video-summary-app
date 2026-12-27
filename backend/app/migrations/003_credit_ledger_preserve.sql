-- Preserve credit_ledger audit history when expired tasks are purged.
-- Uses PostgreSQL 15+ column-list ON DELETE SET NULL (task_id) so user_id remains NOT NULL;
-- deleting a user still cascades via credit_ledger.user_id REFERENCES users(id) ON DELETE CASCADE.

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
          AND rt.relname = 'tasks'
    LOOP
        EXECUTE format('ALTER TABLE credit_ledger DROP CONSTRAINT %I', fk_name);
    END LOOP;
END $$;

ALTER TABLE credit_ledger
    ADD CONSTRAINT credit_ledger_task_user_fk
    FOREIGN KEY (task_id, user_id) REFERENCES tasks(id, user_id)
    ON DELETE SET NULL (task_id);
