import hashlib
import hmac
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, request
from werkzeug.middleware.proxy_fix import ProxyFix

from server.database import Database, DatabaseError, PoolTimeout


load_dotenv(Path(__file__).resolve().parents[1] / ".env")

app = Flask(__name__)
db = Database()
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024

# Доверяем одному nginx. Порт приложения должен быть доступен только ему.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/webhook")
def webhook():
    secret = os.getenv("GITHUB_WEBHOOK_SECRET")
    if not secret:
        return {"error": "GITHUB_WEBHOOK_SECRET is not configured"}, 503

    signature = request.headers.get("X-Hub-Signature-256", "")
    expected = "sha256=" + hmac.new(
        secret.encode(), request.get_data(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        return {"error": "Invalid signature"}, 401

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return {"error": "Expected a JSON object"}, 400

    event = request.headers.get("X-GitHub-Event")
    if event == "ping":
        return {"status": "pong"}

    if event != "workflow_run" or payload.get("action") != "completed":
        return {"status": "ignored"}

    run = payload.get("workflow_run")
    if not isinstance(run, dict):
        return {"error": "Missing workflow_run"}, 400
    if run.get("conclusion") != "failure":
        return {"status": "ignored"}

    repo = payload.get("repository")
    repository = repo.get("full_name") if isinstance(repo, dict) else None
    run_id = run.get("id")
    attempt = run.get("run_attempt")
    sha = run.get("head_sha")
    branch = run.get("head_branch")

    if (
        not isinstance(repository, str)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", repository)
        or any(part in {".", ".."} for part in repository.split("/"))
    ):
        return {"error": "Invalid repository.full_name"}, 400
    if type(run_id) is not int or not 0 < run_id < 2**63:
        return {"error": "Invalid workflow_run.id"}, 400
    if type(attempt) is not int or not 0 < attempt < 2**31:
        return {"error": "Invalid workflow_run.run_attempt"}, 400
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        return {"error": "Invalid workflow_run.head_sha"}, 400
    if branch is not None and (not isinstance(branch, str) or "\x00" in branch):
        return {"error": "Invalid workflow_run.head_branch"}, 400

    try:
        task_id = db.enqueue_task(
            repository=repository.lower(), run_id=run_id, run_attempt=attempt,
            commit_sha=sha.lower(), branch=branch,
        )
    except (DatabaseError, PoolTimeout):
        app.logger.exception("Ошибка записи задания CI: run_id=%s", run_id)
        return {"error": "Task queue unavailable"}, 503

    if task_id is None:
        return {"status": "duplicate", "run_id": run_id}
    return {"status": "queued", "task_id": task_id, "run_id": run_id}, 202
