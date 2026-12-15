from psycopg import Error as DatabaseError
from psycopg_pool import ConnectionPool, PoolTimeout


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
