-- Task-level Markdown note preferences (output language, note style, optional extra prompt).
SET LOCAL lock_timeout = '5s';
ALTER TABLE tasks
    ADD COLUMN output_language text NOT NULL DEFAULT 'zh' CHECK (output_language IN ('zh', 'en')),
    ADD COLUMN note_style text NOT NULL DEFAULT 'detailed' CHECK (note_style IN ('detailed', 'minimal', 'tutorial', 'meeting_minutes')),
    ADD COLUMN extra_prompt text NOT NULL DEFAULT '' CHECK (char_length(extra_prompt) <= 500);
