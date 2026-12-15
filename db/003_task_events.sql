BEGIN;

CREATE TABLE IF NOT EXISTS task_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id BIGINT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    data JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX IF NOT EXISTS task_events_task_id_id_idx ON task_events(task_id, id);

-- Статус и его событие видны читателям одновременно после COMMIT.
CREATE OR REPLACE FUNCTION record_task_status() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM NEW.status THEN
        INSERT INTO task_events(task_id, attempt, event_type, data)
        VALUES (NEW.id, NEW.attempts,
                CASE WHEN NEW.status = 'running' THEN 'task_started' ELSE 'task_' || NEW.status END,
                CASE WHEN NEW.status = 'failed' THEN jsonb_build_object('error', left(NEW.error, 200))
                     ELSE '{}'::jsonb END);
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER task_status_event AFTER INSERT OR UPDATE OF status ON tasks
    FOR EACH ROW EXECUTE FUNCTION record_task_status();

CREATE OR REPLACE FUNCTION notify_task_event() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('task_events_' || NEW.task_id, NEW.id::text);
    RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER task_event_insert AFTER INSERT ON task_events
    FOR EACH ROW EXECUTE FUNCTION notify_task_event();

COMMIT;
