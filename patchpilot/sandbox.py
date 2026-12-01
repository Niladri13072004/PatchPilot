"""Run only the approved fixture checks inside disposable Linux containers."""

from dataclasses import dataclass
import json
import os
import re
import shlex
import shutil
import subprocess
from threading import Event, Lock
import time
from uuid import uuid4

from .fixture import sha256


HARNESS = """import json, sys

scope = {"__builtins__": {"int": int}}
exec(compile(source, "cartons.py", "exec", dont_inherit=True), scope)
try:
    observed = scope["cartons_for"](count, capacity)
except ArithmeticError:
    observed = None
passed = type(observed) is int and observed == expected
if type(observed) is not int or not -1000000 <= observed <= 1000000:
    observed = None
print(json.dumps({"observed": observed}))
sys.exit(0 if passed else 1)
"""
PYTHON_CHECK = ("python", "-I", "-B", "-")
IMAGE_PATTERN = r"(?:(?:docker\.io/)?library/)?python@sha256:[0-9a-f]{64}"
ISOLATION_FLAGS = (
    "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
    "--user=65534:65534", "--memory=128m", "--memory-swap=128m", "--pids-limit=32",
    "--cpus=0.5", "--log-driver=none",
)


class SandboxError(RuntimeError):
    """The required isolated execution was unavailable or incomplete."""


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    status: str
    observed: int | None
    source_sha256: str
    image_digest: str
    image_id: str
    exit_code: int
    duration_ms: int
    execution_binding: str


class DockerSandbox:
    def __init__(self, image: str, *, scope: str | None = None):
        self.docker = shutil.which("docker")
        self.ssh_config = os.environ.get("PATCHPILOT_DOCKER_SSH_CONFIG")
        self.ssh = shutil.which("ssh") if self.ssh_config else None
        if not self.docker and not self.ssh:
            raise SandboxError("A running Linux Docker engine is required and docker is not on PATH")
        if not re.fullmatch(IMAGE_PATTERN, image):
            raise SandboxError("PATCHPILOT_SANDBOX_IMAGE must pin the official Python image by digest")
        self.image = image
        self.image_digest = image.split("@", 1)[1]
        self.scope = scope
        self.cancelled = Event()
        self.creation_lock = Lock()
        info = self._docker("info", "--format", "{{.OSType}}", timeout=15)
        if info.returncode != 0 or info.stdout.strip() != "linux":
            raise SandboxError("Docker is unavailable or is not running Linux containers")
        inspected = self._docker("image", "inspect", "--format", "{{.Os}} {{.Id}}", image, timeout=15)
        match = re.fullmatch(r"linux (sha256:[0-9a-f]{64})", inspected.stdout.strip())
        if inspected.returncode != 0 or match is None:
            raise SandboxError("Pull the configured digest-pinned Python image before starting a run")
        self.image_id = match[1]

    def _docker(self, *args: str, timeout: int, text: str | None = None):
        # These values belong to the controller. The container gets no host
        # environment variables and receives its workload on stdin only.
        runtime_env = {
            "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
            "TEMP", "TMP", "LANG", "LC_ALL", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK",
        }
        env = {key: value for key, value in os.environ.items()
               if key.upper() in runtime_env or key.upper().startswith("DOCKER_")}
        command = [self.docker, *args]
        if self.ssh:
            command = [self.ssh, "-F", self.ssh_config, "patchpilot-worker", shlex.join(("sudo", "-n", "docker", *args))]
        try:
            return subprocess.run(
                command, input=text, capture_output=True, timeout=timeout,
                encoding="utf-8", errors="replace", env=env,
            )
        except subprocess.TimeoutExpired:
            raise SandboxError("Docker operation exceeded its time limit") from None
        except OSError:
            raise SandboxError("Docker could not be started") from None

    def _names(self, *filters: str) -> list[str]:
        result = self._docker("ps", "--all", *filters, "--format", "{{.Names}}", timeout=15)
        if result.returncode != 0:
            raise SandboxError("Docker could not confirm fixture container cleanup")
        return result.stdout.splitlines()

    def reconcile(self, scope: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}-[0-9]+", scope):
            raise ValueError("Invalid worker container scope")
        if scope == self.scope:
            self.cancelled.set()
        with self.creation_lock:
            filters = ("--filter", f"label=studio.patchpilot.scope={scope}")
            for name in self._names(*filters):
                if not re.fullmatch(r"patchpilot-fixture-[0-9a-f]{32}", name):
                    raise SandboxError("Unexpected container in the worker scope")
                self._docker("rm", "--force", name, timeout=15)
            if self._names(*filters):
                raise SandboxError("Docker could not confirm fixture container cleanup")

    def check(self, source: str, check: dict, *, execution_binding: str) -> CheckResult:
        if not re.fullmatch(r"[0-9a-f]{64}", execution_binding):
            raise SandboxError("A check must have a frozen execution binding")
        if len(source.encode("utf-8")) > 4096:
            raise SandboxError("Fixture source exceeds the sandbox input limit")
        name = f"patchpilot-fixture-{uuid4().hex}"
        script = (
            f"source = {source!r}\ncount = {check['count']!r}\n"
            f"capacity = {check['capacity']!r}\nexpected = {check['expected']!r}\n{HARNESS}"
        )
        start = time.monotonic()
        try:
            with self.creation_lock:
                if self.cancelled.is_set():
                    raise SandboxError("This fixture run was cancelled")
                labels = ("--label", f"studio.patchpilot.scope={self.scope}") if self.scope else ()
                create = self._docker(
                    "create", "--name", name, "--interactive", "--pull=never", *labels,
                    *ISOLATION_FLAGS, self.image_id, *PYTHON_CHECK, timeout=15,
                )
            if create.returncode != 0:
                raise SandboxError("Docker could not create the isolated fixture container")
            run = self._docker("start", "--attach", "--interactive", name, text=script, timeout=30)
            duration_ms = round((time.monotonic() - start) * 1000)
        finally:
            removed = self._docker("rm", "--force", name, timeout=15)
            if removed.returncode != 0:
                # Container creation can fail before its unique name exists.
                names = self._docker(
                    "ps", "--all", "--filter", f"name={name}",
                    "--format", "{{.Names}}", timeout=15,
                )
                if names.returncode != 0 or name in names.stdout.splitlines():
                    raise SandboxError("Docker could not confirm fixture container cleanup")
        if run.returncode not in {0, 1} or len(run.stdout) > 256:
            raise SandboxError("Fixture execution did not produce an admissible test result")
        try:
            raw = json.loads(run.stdout)
            observed = raw["observed"]
        except (ValueError, KeyError, TypeError):
            raise SandboxError("Fixture did not emit its expected evidence record") from None
        if observed is not None and type(observed) is not int:
            raise SandboxError("Fixture emitted an invalid observation")
        if (run.returncode == 0) != (observed == check["expected"]):
            raise SandboxError("Fixture output conflicts with its exit status")
        return CheckResult(
            check["id"], "PASSED" if run.returncode == 0 else "FAILED", observed,
            sha256(source), self.image_digest, self.image_id, run.returncode, duration_ms, execution_binding,
        )
