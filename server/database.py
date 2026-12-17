import psycopg
from psycopg import Error as DatabaseError
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from service_secrets import read_secret

__all__ = ["Database", "DatabaseError", "PoolTimeout", "RepositoryIgnored"]


class RepositoryIgnored(Exception):
    """Репозиторий отключён или запуск не соответствует настройкам."""


class Database:
    def __init__(self):
        self.password = read_secret("postgres_password", optional=True)
        self.pool = ConnectionPool(
            min_size=0, max_size=3, timeout=5,
            kwargs={"connect_timeout": 5, "options": "-c statement_timeout=3000", "password": self.password},
        )

    def repositories(self):
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            return cur.execute("""
                SELECT name, actor, status, auto_publish, create_draft_pr
                FROM repositories WHERE status <> 'removed' ORDER BY name
            """).fetchall()

    def change_repository(self, name: str, action: str, actor: str | None = None) -> str:
        with self.pool.connection() as conn:
            if action == "add":
                row = conn.execute("""
                    INSERT INTO repositories (name, actor) VALUES (%s, %s)
                    ON CONFLICT (name) DO UPDATE SET actor = excluded.actor,
                        status = 'enabled', enabled_since = now(),
                        auto_publish = FALSE, create_draft_pr = FALSE
                    WHERE repositories.status = 'removed' RETURNING status
                """, (name, actor)).fetchone()
                return row[0] if row else "exists"
            row = conn.execute("""
                SELECT status FROM repositories WHERE name = %s AND status <> 'removed' FOR UPDATE
            """, (name,)).fetchone()
            if not row:
                return "missing"
            status = {"enable": "enabled", "disable": "disabled", "remove": "removed"}[action]
            if row[0] == status:
                return status
            if action == "remove":
                if conn.execute("""
                    SELECT 1 FROM tasks WHERE repository = %s AND status IN ('running', 'waiting_ci')
                """, (name,)).fetchone():
                    return "busy"
                conn.execute("""
                    UPDATE tasks SET status = 'superseded', finished_at = now()
                    WHERE repository = %s AND status = 'queued'
                """, (name,))
            conn.execute("""
                UPDATE repositories SET status = %s,
                    enabled_since = CASE WHEN %s THEN now() ELSE enabled_since END
                WHERE name = %s
            """, (status, action == "enable", name))
            return status

    def configure_repository(self, name: str, *, actor: str | None = None,
                             auto_publish: bool | None = None, create_draft_pr: bool | None = None) -> str:
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            row = cur.execute("""
                SELECT status, actor, auto_publish, create_draft_pr FROM repositories
                WHERE name = %s AND status <> 'removed' FOR UPDATE
            """, (name,)).fetchone()
            if not row:
                return "missing"
            actor = actor or row["actor"]
            if actor != row["actor"] and cur.execute("""
                SELECT 1 FROM tasks WHERE repository = %s AND status IN ('queued', 'running', 'waiting_ci')
            """, (name,)).fetchone():
                return "busy"
            if auto_publish is None:
                auto_publish = row["auto_publish"]
            if create_draft_pr is None:
                create_draft_pr = auto_publish and row["create_draft_pr"]
            if create_draft_pr and not auto_publish:
                return "publish_required"
            cur.execute("""
                UPDATE repositories
                SET enabled_since = CASE WHEN actor <> %s THEN now() ELSE enabled_since END,
                    actor = %s, auto_publish = %s, create_draft_pr = %s
                WHERE name = %s
            """, (actor, actor, auto_publish, create_draft_pr, name))
            return row["status"]

    def enqueue_task(
        self, *, repository: str, run_id: int, run_attempt: int,
        commit_sha: str, branch: str | None, actor: str,
    ) -> int | None:
        """Вернуть ID новой задачи или None при повторной доставке."""
        query = """
            INSERT INTO tasks (repository, run_id, run_attempt, commit_sha, branch)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (repository, run_id, run_attempt) DO NOTHING
            RETURNING id
        """
        with self.pool.connection() as conn:
            if not conn.execute("""
                SELECT 1 FROM repositories WHERE name = %s AND actor = %s AND status = 'enabled'
                FOR SHARE
            """, (repository, actor)).fetchone():
                raise RepositoryIgnored
            row = conn.execute(query, (repository, run_id, run_attempt, commit_sha, branch)).fetchone()
            return row[0] if row else None

    def tasks(self):
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            return cur.execute("""
                SELECT id, repository, branch, commit_sha, status
                FROM tasks ORDER BY id DESC LIMIT 50
            """).fetchall()

    def event_page(self, task_id: int, after: int):
        with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            task = cur.execute("""
                SELECT id, repository, branch, commit_sha, status, run_attempt
                FROM tasks WHERE id = %s
            """, (task_id,)).fetchone()
            if not task:
                return None
            events = cur.execute("""
                SELECT id, attempt, event_type, data, created_at
                FROM task_events WHERE task_id = %s AND id > %s
                ORDER BY id LIMIT 101
            """, (task_id, after)).fetchall()
            for event in events:
                event["created_at"] = event["created_at"].isoformat()
            return {"task": task, "events": events[:100], "more": len(events) > 100}

    def follow(self, task_id: int, after: int):
        # LISTEN до первой выборки. Уведомления лишь будят читателя.
        with psycopg.connect(autocommit=True, connect_timeout=5, password=self.password) as listener:
            listener.execute(f"LISTEN task_events_{int(task_id)}")
            while True:
                page = self.event_page(task_id, after)
                if page is None:
                    return
                for event in page["events"]:
                    after = event["id"]
                    yield event
                if page["more"]:
                    continue
                if page["task"]["status"] not in ("queued", "running", "waiting_ci"):
                    return
                if not page["events"]:
                    yield None
                for _ in listener.notifies(timeout=5, stop_after=1):
                    break
