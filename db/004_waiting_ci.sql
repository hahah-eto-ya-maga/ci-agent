BEGIN;

ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS fix_commit_sha TEXT,
    ADD COLUMN IF NOT EXISTS fix_branch TEXT,
    ADD COLUMN IF NOT EXISTS fix_run_id BIGINT CHECK (fix_run_id > 0),
    DROP CONSTRAINT IF EXISTS tasks_status_check;

ALTER TABLE tasks ADD CONSTRAINT tasks_status_check CHECK (
    status IN ('queued', 'running', 'waiting_ci', 'completed', 'succeeded', 'failed', 'superseded')
    AND (status <> 'waiting_ci' OR
         (fix_commit_sha IS NOT NULL AND fix_branch IS NOT NULL AND finished_at IS NULL))
);

CREATE INDEX IF NOT EXISTS tasks_waiting_ci_idx
    ON tasks (repository, id) WHERE status = 'waiting_ci';

COMMIT;
