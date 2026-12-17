-- Отметка удаления не даёт POLL_REPOSITORY вернуться при рестарте.
CREATE TABLE IF NOT EXISTS repositories (
    name TEXT PRIMARY KEY CHECK (name = lower(name)),
    actor TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'enabled'
        CHECK (status IN ('enabled', 'disabled', 'removed')),
    enabled_since TIMESTAMPTZ DEFAULT now()
);
