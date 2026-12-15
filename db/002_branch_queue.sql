BEGIN;

ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_status_check;
ALTER TABLE tasks ADD CONSTRAINT tasks_status_check CHECK (
    status IN ('queued', 'running', 'completed', 'succeeded', 'failed', 'superseded')
);

-- Задания без имени ветки образуют одну очередь на репозиторий.
CREATE UNIQUE INDEX IF NOT EXISTS tasks_one_running_per_branch
    ON tasks (repository, branch) NULLS NOT DISTINCT
    WHERE status = 'running';

COMMIT;
