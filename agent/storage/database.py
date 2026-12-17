import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from models.task import PendingFix, PullRequestResult, Task, TaskStatus
from service_secrets import read_secret

DatabaseError = psycopg.Error
DatabaseTimeout = PoolTimeout


class Database:
    def __init__(self):
        self.pool = ConnectionPool(
            min_size=1,
            max_size=3,
            kwargs= {
                "password": read_secret("postgres_password", optional=True),
                "connect_timeout": 5,
                "row_factory": dict_row
            }
        )

    def seed_repository(self, name: str, actor: str):
        with self.pool.connection() as conn:
            conn.execute("""
                INSERT INTO repositories (name, actor, enabled_since) VALUES (%s, %s, NULL)
                ON CONFLICT (name) DO NOTHING
            """, (name, actor))

    def repositories(self):
        with self.pool.connection() as conn:
            return conn.execute("""
                SELECT name, actor, status, enabled_since FROM repositories
                WHERE status <> 'removed' ORDER BY name
            """).fetchall()

    def claim_next_task(self) -> Task | None:
        query = """
            UPDATE tasks
            SET status = 'running', attempts = attempts + 1, started_at = now()
            WHERE id = (
                SELECT q.id FROM tasks q JOIN repositories r ON r.name = q.repository
                WHERE q.status = 'queued' AND r.status = 'enabled'
                AND NOT EXISTS (
                    SELECT 1 FROM tasks active
                    WHERE active.status = 'running'
                      AND active.repository = q.repository
                      AND active.branch IS NOT DISTINCT FROM q.branch
                )
                ORDER BY q.created_at, q.id
                LIMIT 1
                FOR UPDATE OF q SKIP LOCKED FOR SHARE OF r SKIP LOCKED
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

    def wait_for_ci(self, task: Task, branch: str, sha: str, result: str) -> None:
        with self.pool.connection() as conn:
            conn.execute("""
                UPDATE tasks SET status = 'waiting_ci', fix_branch = %s,
                    fix_commit_sha = %s, result = %s, finished_at = NULL
                WHERE id = %s AND status = 'running' AND attempts = %s
            """, (branch, sha, result, task["id"], task["attempts"]))

    def pending_fixes(self, repository: str) -> list[PendingFix]:
        with self.pool.connection() as conn:
            return conn.execute("""
                SELECT id, repository, run_id, run_attempt, branch, commit_sha,
                       fix_branch, fix_commit_sha, fix_run_id,
                       (SELECT count(*) FROM task_events e
                        WHERE e.task_id = t.id AND e.attempt = t.attempts
                          AND e.event_type = 'pull_request' AND e.data->>'status' = 'error') AS pr_failures
                FROM tasks t WHERE status = 'waiting_ci' AND repository = %s ORDER BY id
            """, (repository,)).fetchall()

    def record_ci_run(self, task: PendingFix, run_id: int, conclusion: str | None,
                      *, pr: PullRequestResult | None = None) -> None:
        with self.pool.connection() as conn:
            # Привязка запуска и событие атомарны даже при двух поллерах.
            conn.execute("""
                WITH linked AS (
                    UPDATE tasks SET fix_run_id = %s
                    WHERE id = %s AND status = 'waiting_ci' AND fix_commit_sha = %s
                      AND fix_run_id IS NULL
                    RETURNING id, attempts, repository, fix_run_id
                )
                INSERT INTO task_events(task_id, attempt, event_type, data)
                SELECT id, attempts, 'ci_run_found',
                       jsonb_build_object('repository', repository, 'run_id', fix_run_id)
                FROM linked
            """, (run_id, task["id"], task["fix_commit_sha"]))
            if pr:
                conn.execute("""
                    INSERT INTO task_events(task_id, attempt, event_type, data)
                    SELECT id, attempts, 'pull_request', %s FROM tasks
                    WHERE id = %s AND status = 'waiting_ci'
                      AND fix_run_id = %s AND fix_commit_sha = %s
                    FOR UPDATE
                """, (Jsonb(pr), task["id"], run_id, task["fix_commit_sha"]))
            if conclusion:
                passed = conclusion == "success"
                conn.execute("""
                    UPDATE tasks SET status = %s, error = %s, finished_at = now()
                    WHERE id = %s AND status = 'waiting_ci'
                      AND fix_run_id = %s AND fix_commit_sha = %s
                """, ("succeeded" if passed else "failed",
                      None if passed else f"GitHub Actions: {conclusion}",
                      task["id"], run_id, task["fix_commit_sha"]))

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
