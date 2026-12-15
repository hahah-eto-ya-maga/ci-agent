import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from models.Task import Task, TaskStatus

DatabaseError = psycopg.Error
DatabaseTimeout = PoolTimeout


class Database:
    def __init__(self):
        self.pool = ConnectionPool(
            min_size=1,
            max_size=3,
            kwargs= {
                "connect_timeout": 5,
                "row_factory": dict_row
            }
        )

    def claim_next_task(self) -> Task | None:
        query = """
            UPDATE tasks
            SET status = 'running', attempts = attempts + 1, started_at = now()
            WHERE id = (
                SELECT q.id FROM tasks q
                WHERE q.status = 'queued'
                AND NOT EXISTS (
                    SELECT 1 FROM tasks active
                    WHERE active.status = 'running'
                      AND active.repository = q.repository
                      AND active.branch IS NOT DISTINCT FROM q.branch
                )
                ORDER BY q.created_at, q.id
                LIMIT 1
                FOR UPDATE OF q SKIP LOCKED
            )
            RETURNING *
        """
        while True:
            try:
                with self.pool.connection() as conn:
                    return conn.execute(query).fetchone()
            except psycopg.errors.UniqueViolation as error:
                # Другой воркер успел занять ветку. Повторяем в новой транзакции.
                if error.diag.constraint_name != "tasks_one_running_per_branch":
                    raise

    def latest_competing_task(self, task: Task) -> int | None:
        query = """
            SELECT max(id) AS id FROM tasks
            WHERE status = 'queued' AND repository = %s AND branch = %s
              AND commit_sha <> %s
        """
        with self.pool.connection() as conn:
            args = (task["repository"], task["branch"], task["commit_sha"])
            return conn.execute(query, args).fetchone()["id"]

    def add_event(self, task: Task, event_type: str, data: dict) -> None:
        query = """
            INSERT INTO task_events(task_id, attempt, event_type, data)
            SELECT id, attempts, %s, %s FROM tasks
            WHERE id = %s AND status = 'running' AND attempts = %s
            FOR UPDATE
        """
        with self.pool.connection() as conn:
            conn.execute(query, (event_type, Jsonb(data), task["id"], task["attempts"]))

    def finish_task(
        self, task: Task, status: TaskStatus, *,
        result: str | None = None, error: str | None = None,
    ) -> None:
        query = """
            UPDATE tasks SET status = %s, result = %s, error = %s, finished_at = now()
            WHERE id = %s AND status = 'running' AND attempts = %s
        """
        with self.pool.connection() as conn:
            conn.execute(query, (status, result, error, task["id"], task["attempts"]))

    def close(self):
        self.pool.close()
