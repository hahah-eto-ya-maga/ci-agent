import hashlib
import hmac
import json
import re
from threading import BoundedSemaphore

from flask import Flask, Response, request
from werkzeug.middleware.proxy_fix import ProxyFix

from server.database import Database, DatabaseError, PoolTimeout, RepositoryIgnored
from service_secrets import read_secret


app = Flask(__name__)
db = Database()
streams = BoundedSemaphore(4)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024

# Доверяем одному nginx. Порт приложения должен быть доступен только ему.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.before_request
def authorize_api():
    if not request.path.startswith("/api/"):
        return
    tokens = [read_secret("ci_agent_admin_token", optional=True)]
    if request.method in ("GET", "HEAD"):
        tokens.append(read_secret("ci_agent_token", optional=True))
    if not any(tokens):
        return {"error": "API disabled"}, 503
    header = request.headers.get("Authorization", "")
    if not any(token and hmac.compare_digest(header.encode(), f"Bearer {token}".encode()) for token in tokens):
        return {"error": "Unauthorized"}, 401


@app.get("/api/repos")
def repositories():
    try:
        return {"repos": db.repositories()}
    except (DatabaseError, PoolTimeout):
        return {"error": "Database unavailable"}, 503


@app.post("/api/repos/<action>")
def change_repository(action):
    if action not in {"add", "enable", "disable", "remove", "configure"}:
        return {"error": "Unknown action"}, 404
    data = request.get_json(silent=True)
    name = data.get("name") if isinstance(data, dict) else None
    if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}", name)
            or name.split("/")[1] in (".", "..")):
        return {"error": "Invalid repository"}, 400
    name = name.lower()
    actor = None
    if action == "add" or (action == "configure" and "actor" in data):
        actor = data.get("actor", name.split("/")[0])
        if not isinstance(actor, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,39}", actor):
            return {"error": "Invalid actor"}, 400
        actor = actor.lower()
    try:
        if action == "configure":
            flags = {"auto_publish", "create_draft_pr"}
            if (len(data) == 1 or data.keys() - flags - {"name", "actor"}
                    or any(not isinstance(data[k], bool) for k in flags & data.keys())):
                return {"error": "Invalid settings"}, 400
            status = db.configure_repository(name, actor=actor, auto_publish=data.get("auto_publish"),
                                             create_draft_pr=data.get("create_draft_pr"))
            if status == "publish_required":
                return {"error": status}, 400
        else:
            status = db.change_repository(name, action, actor)
    except (DatabaseError, PoolTimeout):
        return {"error": "Database unavailable"}, 503
    if status in {"missing", "exists", "busy"}:
        return {"error": status}, 404 if status == "missing" else 409
    return {"name": name, "status": status}


@app.get("/api/tasks")
def tasks():
    try:
        return {"tasks": db.tasks()}
    except (DatabaseError, PoolTimeout):
        return {"error": "Task queue unavailable"}, 503


def stream_events(task_id: int, after: int):
    try:
        for event in db.follow(task_id, after):
            if event is None:
                yield ": heartbeat\n\n"
            else:
                yield f"id: {event['id']}\ndata: {json.dumps(event)}\n\n"
        yield "event: end\ndata: {}\n\n"
    except (DatabaseError, PoolTimeout):
        app.logger.exception("Ошибка потока задания %s", task_id)
        yield "event: error\ndata: {}\n\n"


@app.get("/api/tasks/<int:task_id>/events")
def events(task_id: int):
    try:
        after = int(request.headers.get("Last-Event-ID", request.args.get("after", "0")))
        if not (0 <= after < 2**63 and 0 < task_id < 2**63):
            raise ValueError
    except ValueError:
        return {"error": "Invalid cursor or task id"}, 400
    try:
        page = db.event_page(task_id, after)
    except (DatabaseError, PoolTimeout):
        return {"error": "History unavailable"}, 503
    if page is None:
        return {"error": "Task not found"}, 404
    if request.accept_mimetypes.best != "text/event-stream":
        return page, {"Cache-Control": "no-store"}
    if not streams.acquire(blocking=False):
        return {"error": "Too many streams"}, 429
    response = Response(stream_events(task_id, after), mimetype="text/event-stream",
                        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})
    response.call_on_close(streams.release)
    return response


@app.post("/webhook")
def webhook():
    secret = read_secret("github_webhook_secret", optional=True)
    if not secret:
        return {"error": "Webhook secret is not configured"}, 503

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
    if branch and branch.startswith("ci-agent/"):
        return {"status": "ignored"}

    def field(obj, key):
        value = obj.get(key) if isinstance(obj, dict) else None
        return value.lower() if isinstance(value, str) else None

    actor = field(run.get("actor"), "login")
    if (not actor or not branch or run.get("event") not in ("push", "workflow_dispatch")
            or field(run.get("head_repository"), "full_name") != repository.lower()
            or field(run.get("triggering_actor") or run.get("actor"), "login") != actor):
        return {"status": "ignored"}
    try:
        task_id = db.enqueue_task(
            repository=repository.lower(), run_id=run_id, run_attempt=attempt,
            commit_sha=sha.lower(), branch=branch, actor=actor,
        )
    except RepositoryIgnored:
        return {"status": "ignored"}
    except (DatabaseError, PoolTimeout):
        app.logger.exception("Ошибка записи задания CI: run_id=%s", run_id)
        return {"error": "Task queue unavailable"}, 503

    if task_id is None:
        return {"status": "duplicate", "run_id": run_id}
    return {"status": "queued", "task_id": task_id, "run_id": run_id}, 202
