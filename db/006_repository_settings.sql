ALTER TABLE repositories
    ADD COLUMN IF NOT EXISTS auto_publish BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS create_draft_pr BOOLEAN NOT NULL DEFAULT FALSE
        CHECK (NOT create_draft_pr OR auto_publish);
