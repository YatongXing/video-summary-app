ALTER TABLE users
    ADD COLUMN language_preference text NOT NULL DEFAULT 'zh'
        CHECK (language_preference IN ('zh', 'en'));
