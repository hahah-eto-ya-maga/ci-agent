import hmac
import os
from pathlib import Path

from docker.errors import DockerException, NotFound
from flask import Flask, request

from executor.container_manager import ContainerManager


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 128 * 1024
token = Path("/run/secrets/executor_token").read_text(encoding="ascii").strip()
if not token:
    raise RuntimeError("Empty /run/secrets/executor_token")
manager = ContainerManager(os.environ["REPOS_VOLUME"], os.environ["RUNTIME_IMAGE"])


@app.before_request
def authenticate():
    if request.path != "/health" and not hmac.compare_digest(
        request.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()
    ):
        return {"error": "Unauthorized"}, 401


@app.errorhandler(DockerException)
def docker_error(error):
    if isinstance(error, NotFound):
        return {"error": "Workspace or runtime unavailable"}, 404
    app.logger.error("Docker operation failed: %s", type(error).__name__)
    return {"error": "Docker operation failed"}, 502


@app.errorhandler(ValueError)
def bad_request(error):
    return {"error": "Invalid workspace request"}, 400


def argument(name):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {name}:
        raise ValueError()
    value = data[name]
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError()
    return value


@app.get("/health")
@app.get("/ready")
def health():
    return {"ok": manager.client.ping()}


@app.post("/workspaces")
def create():
    return {"id": manager.create(argument("path"))}, 201


@app.post("/workspaces/<key>/exec")
def execute(key):
    try:
        return manager.execute(key, argument("command"))
    except TimeoutError:
        return {"error": "Command timed out"}, 504


@app.delete("/workspaces/<key>")
def close(key):
    manager.close(key)
    return "", 204
