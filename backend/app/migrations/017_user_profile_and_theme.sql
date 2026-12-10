ALTER TABLE users ADD COLUMN username text;

UPDATE users
SET username = COALESCE(NULLIF(left(btrim(split_part(email_normalized, '@', 1)), 32), ''), 'user')
WHERE username IS NULL OR length(btrim(username)) = 0;

CREATE OR REPLACE FUNCTION users_default_username() RETURNS trigger AS $$
BEGIN
    IF NEW.username IS NULL OR length(btrim(NEW.username)) = 0 THEN
        NEW.username := COALESCE(NULLIF(left(btrim(split_part(NEW.email_normalized, '@', 1)), 32), ''), 'user');
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER users_default_username_trg
    BEFORE INSERT ON users
    FOR EACH ROW
    EXECUTE FUNCTION users_default_username();

ALTER TABLE users
    ALTER COLUMN username SET NOT NULL,
    ADD CONSTRAINT users_username_length_check
        CHECK (length(btrim(username)) BETWEEN 1 AND 32);

ALTER TABLE users
    ADD COLUMN theme_preference text NOT NULL DEFAULT 'system'
        CHECK (theme_preference IN ('system', 'light', 'gray', 'black'));
