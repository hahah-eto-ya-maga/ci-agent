import psycopg
from psycopg import Error as DatabaseError
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

__all__ = ["Database", "DatabaseError", "PoolTimeout"]


class Database:
    def __init__(self):
        self.pool = ConnectionPool(
            min_size=0, max_size=3, timeout=5,
            kwargs={"connect_timeout": 5, "options": "-c statement_timeout=3000"},
        )

    def enqueue_task(
        self, *, repository: str, run_id: int, run_attempt: int,
        commit_sha: str, branch: str | None,
    ) -> int | None:
        """Вернуть ID новой задачи или None при повторной доставке."""
        query = """
            INSERT INTO tasks (repository, run_id, run_attempt, commit_sha, branch)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (repository, run_id, run_attempt) DO NOTHING
            RETURNING id
        """
        with self.pool.connection() as conn:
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
        with psycopg.connect(autocommit=True, connect_timeout=5) as listener:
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
