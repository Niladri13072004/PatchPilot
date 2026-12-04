"""Run only the approved fixture checks inside disposable Linux containers."""

from base64 import b64encode
from copy import copy
from dataclasses import dataclass
import json
import os
import re
import shlex
import shutil
import subprocess
from threading import Event, Lock, Thread
import time
from uuid import uuid4

from .fixture import TARGET, expected_git_diff, sha256
from .fixture_git import FixtureRevision
from .fixture_harness import APPLY_COMMANDS, CHECKOUT_COMMANDS, HARNESS
from .github import SECRET_PATTERN


CHECK_TIMEOUT = 45
DOCKER_TIMEOUT = 45
MAX_ATTACHED_OUTPUT = 64 * 1024  # Per stream, before decoding or storing any evidence.
PYTHON_CHECK = ("timeout", "-s", "KILL", str(CHECK_TIMEOUT), "python", "-I", "-B", "-")
IMAGE_PATTERN = r"(?:[a-z0-9][a-z0-9./:_-]*@)?sha256:[0-9a-f]{64}"
ISOLATION_FLAGS = (
    "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
    "--user=65534:65534", "--memory=128m", "--memory-swap=128m", "--pids-limit=32",
    "--cpus=0.5", "--log-driver=none", "--tmpfs=/work:rw,noexec,nosuid,nodev,size=4m,mode=1777",
)


class SandboxError(RuntimeError):
    """The required isolated execution was unavailable or incomplete."""


class CleanedSandboxError(SandboxError):
    """The run has no exit status, but Docker confirmed teardown."""

    def __init__(self, error: SandboxError, run_id: str, duration_ms: int):
        super().__init__(str(error))
        self.run_id = run_id
        self.duration_ms = duration_ms


def bounded_log(value: str, limit: int) -> str:
    """Redact recognized credentials before keeping a bounded UTF-8 excerpt."""
    return SECRET_PATTERN.sub("[redacted]", value).encode("utf-8")[:limit].decode("utf-8", "ignore")


def _bounded_attach(command, script, env, timeout):
    """Drain both attached streams with fixed byte budgets and a shared deadline."""
    deadline = time.monotonic() + timeout
    exceeded = Event()
    io_error = Event()
    stdout, stderr = bytearray(), bytearray()
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, bufsize=0) as process:
        def stop():
            try:
                process.kill()
            except ProcessLookupError:
                pass

        def receive(stream, output):
            try:
                while len(output) <= MAX_ATTACHED_OUTPUT:
                    chunk = stream.read(min(8192, MAX_ATTACHED_OUTPUT + 1 - len(output)))
                    if not chunk:
                        return
                    output.extend(chunk)
                exceeded.set()
                stop()
            except OSError:
                io_error.set()
                stop()

        def send():
            try:
                with process.stdin:
                    remaining = memoryview(script.encode("utf-8"))
                    while remaining:
                        sent = process.stdin.write(remaining)
                        if not sent:
                            raise OSError("Docker stdin stopped accepting input")
                        remaining = remaining[sent:]
            except BrokenPipeError:
                pass  # Preserve the exit code when Docker rejects the start.
            except OSError:
                io_error.set()
                stop()

        threads = (Thread(target=receive, args=(process.stdout, stdout), daemon=True),
                   Thread(target=receive, args=(process.stderr, stderr), daemon=True),
                   Thread(target=send, daemon=True))
        for thread in threads:
            thread.start()
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
            for thread in threads:
                thread.join(max(0, deadline - time.monotonic()))
            if any(thread.is_alive() for thread in threads):
                raise SandboxError("Docker operation exceeded its time limit")
            if exceeded.is_set():
                raise SandboxError("Docker attached output exceeded its byte limit")
            if io_error.is_set():
                raise SandboxError("Docker attached streams could not be read")
        finally:
            if process.poll() is None:
                stop()
    return subprocess.CompletedProcess(command, process.returncode,
                                       stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"))


@dataclass(frozen=True)
class CheckResult:
    check_id: str
    status: str
    observed: int | None
    source_sha256: str
    image_digest: str
    image_id: str
    exit_code: int | None
    duration_ms: int
    execution_binding: str
    run_id: str
    checkout_sha: str
    applied_diff_sha256: str | None
    stdout: str
    stderr: str


class DockerSandbox:
    def __init__(self, image: str, *, scope: str | None = None):
        self.docker = shutil.which("docker")
        self.ssh_config = os.environ.get("PATCHPILOT_DOCKER_SSH_CONFIG")
        self.ssh = shutil.which("ssh") if self.ssh_config else None
        if not self.docker and not self.ssh:
            raise SandboxError("A running Linux Docker engine is required and docker is not on PATH")
        if not re.fullmatch(IMAGE_PATTERN, image):
            raise SandboxError("PATCHPILOT_SANDBOX_IMAGE must pin the approved fixture runtime by digest or image ID")
        self.image = image
        self.image_digest = image.rsplit("@", 1)[-1]
        self.scope = scope
        self.cancelled = Event()
        self.creation_lock = Lock()
        info = self._docker("version", "--format", "{{.Server.Os}}", timeout=DOCKER_TIMEOUT)
        if info.returncode != 0 or info.stdout.strip() != "linux":
            raise SandboxError("Docker is unavailable or is not running Linux containers")
        inspected = self._docker(
            "image", "inspect", "--format", '{{.Os}} {{.Id}} {{index .Config.Labels "studio.patchpilot.fixture-runtime"}}',
            image, timeout=DOCKER_TIMEOUT,
        )
        match = re.fullmatch(r"linux (sha256:[0-9a-f]{64}) git-v1", inspected.stdout.strip())
        if inspected.returncode != 0 or match is None:
            raise SandboxError("Build or pull the pinned PatchPilot fixture runtime before starting a run")
        self.image_id = match[1]
        if "@" not in image and self.image_id != self.image_digest:
            raise SandboxError("The loaded fixture runtime does not match its pinned image ID")

    def with_scope(self, scope: str) -> "DockerSandbox":
        """Reuse the resolved immutable runtime and keep job cancellation state private."""
        scoped = copy(self)
        scoped.scope = scope
        scoped.cancelled = Event()
        scoped.creation_lock = Lock()
        return scoped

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
            if text is not None:
                return _bounded_attach(command, text, env, timeout)
            return subprocess.run(
                command, input=text, capture_output=True, timeout=timeout,
                encoding="utf-8", errors="replace", env=env,
            )
        except subprocess.TimeoutExpired:
            raise SandboxError("Docker operation exceeded its time limit") from None
        except OSError:
            raise SandboxError("Docker could not be started") from None

    def _names(self, *filters: str) -> list[str]:
        result = self._docker("ps", "--all", *filters, "--format", "{{.Names}}", timeout=DOCKER_TIMEOUT)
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
                self._docker("rm", "--force", name, timeout=DOCKER_TIMEOUT)
            if self._names(*filters):
                raise SandboxError("Docker could not confirm fixture container cleanup")

    def _run_isolated(self, script: str):
        run_id = uuid4().hex
        name = f"patchpilot-fixture-{run_id}"
        start = time.monotonic()
        failure = None
        try:
            with self.creation_lock:
                if self.cancelled.is_set():
                    raise SandboxError("This fixture run was cancelled")
                labels = ("--label", f"studio.patchpilot.scope={self.scope}") if self.scope else ()
                create = self._docker(
                    "create", "--name", name, "--interactive", "--pull=never", *labels,
                    *ISOLATION_FLAGS, self.image_id, *PYTHON_CHECK, timeout=DOCKER_TIMEOUT,
                )
            if create.returncode != 0:
                raise SandboxError("Docker could not create the isolated fixture container")
            run = self._docker("start", "--attach", "--interactive", name, text=script,
                               timeout=CHECK_TIMEOUT + DOCKER_TIMEOUT)
        except SandboxError as error:
            failure = error
        finally:
            removed = self._docker("rm", "--force", name, timeout=DOCKER_TIMEOUT)
            if removed.returncode != 0:
                # Container creation can fail before its unique name exists.
                names = self._docker(
                    "ps", "--all", "--filter", f"name={name}",
                    "--format", "{{.Names}}", timeout=DOCKER_TIMEOUT,
                )
                if names.returncode != 0 or name in names.stdout.splitlines():
                    raise SandboxError("Docker could not confirm fixture container cleanup")
        duration_ms = round((time.monotonic() - start) * 1000)
        if failure is not None:
            raise CleanedSandboxError(failure, run_id, duration_ms) from failure
        return run, run_id, duration_ms

    def check(self, revision: FixtureRevision, check: dict, *, execution_binding: str,
              candidate: str | None = None, patched_source: str | None = None) -> CheckResult:
        if not re.fullmatch(r"[0-9a-f]{64}", execution_binding):
            raise SandboxError("A check must have a frozen execution binding")
        updated = revision.source if patched_source is None else patched_source
        expected_diff = None if candidate is None else expected_git_diff(revision.source, updated)
        expected_applied = sha256(expected_diff) if expected_diff is not None else None
        if len(revision.bundle) > 16 * 1024 or len(updated.encode("utf-8")) > 4096:
            raise SandboxError("Fixture inputs exceed the sandbox limit")
        payload = {
            "bundle": b64encode(revision.bundle).decode("ascii"), "base_commit": revision.commit_sha,
            "baseline_sha256": sha256(revision.source), "expected_source_sha256": sha256(updated),
            "candidate": candidate, "candidate_sha256": sha256(candidate) if candidate is not None else None,
            "allowed_paths": (TARGET,), "expected_diff": expected_diff, "checkout_commands": CHECKOUT_COMMANDS,
            "apply_commands": APPLY_COMMANDS, "count": check["count"], "capacity": check["capacity"],
            "expected": check["expected"],
        }
        script = "".join(f"{key} = {value!r}\n" for key, value in payload.items()) + HARNESS
        run, run_id, duration_ms = self._run_isolated(script)
        def incomplete(status):
            return CheckResult(
                check["id"], status, None, "", self.image_digest, self.image_id,
                run.returncode, duration_ms, execution_binding, run_id, "", None,
                bounded_log(run.stdout, 512), bounded_log(run.stderr, 512),
            )

        if run.returncode == 40:
            return incomplete("PATCH_REJECTED" if candidate is not None else "INCONCLUSIVE")
        if run.returncode not in {0, 1} or len(run.stdout) > 512 or run.stderr:
            return incomplete("INCONCLUSIVE")
        try:
            raw = json.loads(run.stdout)
            observed = raw["observed"]
        except (ValueError, KeyError, TypeError):
            return incomplete("INCONCLUSIVE")
        if (observed is not None and type(observed) is not int) or raw != {
            "observed": observed, "commit": revision.commit_sha, "source_sha256": sha256(updated),
            "applied_diff_sha256": expected_applied,
        }:
            return incomplete("INCONCLUSIVE")
        if (run.returncode == 0) != (observed == check["expected"]):
            return incomplete("INCONCLUSIVE")
        return CheckResult(
            check["id"], "PASSED" if run.returncode == 0 else "FAILED", observed,
            raw["source_sha256"], self.image_digest, self.image_id, run.returncode, duration_ms, execution_binding,
            run_id, raw["commit"], raw["applied_diff_sha256"], run.stdout, run.stderr,
        )
