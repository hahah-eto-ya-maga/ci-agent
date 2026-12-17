"""Контейнер задачи получает только каталог своего checkout из фиксированного тома."""
import re
from threading import Event, Timer
from uuid import uuid4

import docker
from docker.errors import NotFound
from docker.types import Mount


WORKSPACE = re.compile(
    r"[a-z0-9-]{1,39}/(?!\.{1,2}/)[a-z0-9_.-]{1,100}/workspaces/"
    r"(?:task-[1-9][0-9]*|verify-[a-z0-9_]+/checks)"
)
LABEL = "ci-agent.executor"
COMMAND_SECONDS = 120
MAX_OUTPUT = 200_000


class ContainerManager:
    def __init__(self, volume, image):
        self.volume = volume
        self.image = image
        self.client = docker.DockerClient(base_url="unix:///var/run/docker.sock", timeout=10)
        # Более старый daemon может проигнорировать Subpath и открыть весь том.
        version = self.client.version()["ApiVersion"]
        if tuple(map(int, version.split("."))) < (1, 45):
            raise RuntimeError("Docker Engine API 1.45+ required")

    def create(self, path: str) -> str:
        if not WORKSPACE.fullmatch(path):
            raise ValueError("Invalid workspace path")
        key = uuid4().hex
        mount = Mount("/workspace", self.volume, type="volume", read_only=True, no_copy=True)
        mount["VolumeOptions"]["Subpath"] = path
        container = self.client.containers.create(
            self.image, command=["sleep", "1800"], name=f"ci-task-{key}",
            labels={LABEL: self.volume}, mounts=[mount], working_dir="/workspace",
            user="10001:10001", network_mode="none", read_only=True,
            cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
            mem_limit="1g", nano_cpus=1_000_000_000, pids_limit=128,
            environment={"HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"},
            tmpfs={"/tmp": "rw,nosuid,nodev,size=128m,mode=1777"},
            auto_remove=True, init=True,
        )
        try:
            actual = container.attrs["HostConfig"]["Mounts"]
            if len(actual) != 1 or actual[0].get("VolumeOptions", {}).get("Subpath") != path:
                raise RuntimeError("Docker ignored volume subpath")
            container.start()
        except Exception:
            self._remove(container)
            raise
        return key

    def _container(self, key: str):
        if not re.fullmatch("[a-f0-9]{32}", key):
            raise ValueError("Invalid workspace id")
        container = self.client.containers.get(f"ci-task-{key}")
        if container.labels.get(LABEL) != self.volume:
            raise NotFound("Unknown workspace")
        return container

    @staticmethod
    def _remove(container):
        try:
            container.remove(force=True)
        except NotFound:
            pass

    def close(self, key):
        try:
            self._remove(self._container(key))
        except NotFound:
            pass

    def execute(self, key: str, command: str):
        container = self._container(key)
        api = self.client.api
        execution = api.exec_create(container.id, ["/bin/sh", "-c", command],
                                    user="10001:10001", workdir="/workspace")["Id"]
        # Разрыв HTTP-запроса сам по себе не останавливает дочерние процессы.
        expired = Event()

        def terminate():
            expired.set()
            self._remove(container)

        timer = Timer(COMMAND_SECONDS, terminate)
        timer.start()
        buffers = [bytearray(), bytearray()]
        try:
            for chunks in api.exec_start(execution, stream=True, demux=True):
                for buf, chunk in zip(buffers, chunks):
                    if chunk:
                        buf.extend(chunk[:MAX_OUTPUT - len(buf)])
            code = api.exec_inspect(execution)["ExitCode"]
        finally:
            timer.cancel()
            timer.join()
            if expired.is_set():
                raise TimeoutError("Command timed out")
        if code is None:
            raise RuntimeError("Missing exit code")
        stdout, stderr = (buf.decode("utf-8", errors="replace") for buf in buffers)
        return {"exit_code": code, "stdout": stdout, "stderr": stderr}
