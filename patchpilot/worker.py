"""Trusted local worker. Only the built-in carton fixture reaches the runtime."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging
import os
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from sqlalchemy import func, select

from .fixture import APPROVED_SNAPSHOT, PatchRejected
from .fixture_git import BASE_COMMIT
from .intake_store import IntakeError, database_engine
from .intake_schema import worker_jobs
from .openrouter import DEFAULT_MODEL, ProviderError, setting
from .repair import evaluate_repair
from .sandbox import DockerSandbox, SandboxError
from .worker_store import WorkerStore
from .worker_schema import workspaces
from .workspace import WorkspaceError, WorkspaceManager, workspace_lock
from .github import GitHubClient, GitHubError, PublicRepository
from tarfile import TarError
from urllib.error import URLError


LOG = logging.getLogger("patchpilot.worker")
RUNTIME_LOCK = 1346458453


@contextmanager
def prepared_workspace(store, lease, repository, attempt_id, manager=None):
    """Keep the process lock throughout preparation and use by the leased worker."""
    manager = manager or WorkspaceManager()
    session_id = store.reserve_workspace(lease, attempt_id, manager.root, repository)
    with workspace_lock(manager.root, session_id, attempt_id):
        def check():
            store.workspace_lease(lease, attempt_id, {"DOWNLOADING", "IN_USE"})

        check()
        try:
            resolved = GitHubClient().resolve_repository(
                f"https://github.com/{repository.repository}", repository.base_commit_sha)
            check()
            if (resolved.repository_id, resolved.repository, resolved.base_commit_sha) != (
                    repository.repository_id, repository.repository, repository.base_commit_sha):
                raise WorkspaceError("GitHub repository identity or pinned commit changed")
            result = manager._prepare(session_id, attempt_id, repository, lease_check=check)
        except Exception:
            check()
            if not manager._path(session_id, attempt_id).exists():
                store.workspace_lease(lease, attempt_id, {"DOWNLOADING"}, "CLEANED")
            raise
        store.workspace_lease(lease, attempt_id, {"DOWNLOADING"}, "IN_USE")
        try:
            yield result, check
        finally:
            store.workspace_lease(lease, attempt_id, {"IN_USE"}, "CLEANUP_PENDING")
            manager._cleanup(session_id, attempt_id)
            store.workspace_lease(lease, attempt_id, {"CLEANUP_PENDING"}, "CLEANED")


def reconcile_workspaces(store, job_id, generation):
    """Remove tracked workspaces only after revocation and exclusive lock acquisition."""
    with store.engine.connect() as connection:
        records = connection.execute(select(workspaces).where(
            workspaces.c.job_id == job_id, workspaces.c.generation == generation,
            workspaces.c.status != "CLEANED",
        )).mappings().all()
    for record in records:
        manager = WorkspaceManager(Path(record["root"]))
        with workspace_lock(manager.root, record["session_id"], record["attempt_id"]):
            with store.engine.begin() as connection:
                row = store._job(connection, worker_jobs.c.id == job_id)
                if row is None or row["generation"] != generation or row["state"] not in {"RECOVERY_PENDING", "TEARDOWN"}:
                    raise WorkspaceError("Workspace cleanup requires a revoked worker generation")
                manager._cleanup(record["session_id"], record["attempt_id"])
                connection.execute(workspaces.update().where(workspaces.c.attempt_id == record["attempt_id"])
                                   .values(status="CLEANED"))


def discover_orphan_workspaces(store, manager):
    """Report untracked workspace directories without modifying them."""
    with store.engine.connect() as connection:
        records = connection.execute(select(workspaces.c.session_id, workspaces.c.attempt_id).where(
            workspaces.c.root == str(manager.root), workspaces.c.status != "CLEANED",
        )).all()
    known = {manager._path(session_id, attempt_id).name for session_id, attempt_id in records}
    return sorted(path.name for path in manager.root.glob("patchpilot-*")
                  if path.name not in known and path.is_dir() and not path.is_symlink())


def run_job(store, lease, authorization, sandbox):
    target = store.workspace_target(lease)
    if target["github_repository_id"] > 0:
        repository = PublicRepository(target["github_repository_id"], target["repository"],
                                      target["target_ref"], target["base_commit_sha"])
        try:
            with prepared_workspace(store, lease, repository, uuid4()) as (workspace, check):
                check()
                store.workspace_prepared(lease, workspace)
                return repository_stage(workspace, check, store, lease, authorization, sandbox)
        except (WorkspaceError, GitHubError, OSError, TarError, URLError) as error:
            LOG.warning("Repository preparation failed for job %s: %s", lease.job_id, error)
            with store.engine.connect() as connection:
                pending = connection.scalar(select(workspaces.c.attempt_id).where(
                    workspaces.c.job_id == lease.job_id, workspaces.c.generation == lease.generation,
                    workspaces.c.status != "CLEANED").limit(1))
            if pending:
                raise SandboxError("Workspace cleanup requires recovery") from error
            return None, None, "REPOSITORY_PREPARATION_FAILED"
    return fixture_job(store, lease, authorization, sandbox)


def fixture_job(store, lease, authorization, sandbox, attempt_id=None):
    policy = authorization["sandbox_policy"]
    disclosure = authorization["model_disclosure"]
    if (authorization["base_commit_sha"] != BASE_COMMIT
            or policy["test_profile"] != "cartons-v1"
            or policy["fixture_snapshot_sha256"] != APPROVED_SNAPSHOT
            or policy["sandbox_image_digest"] != sandbox.image_digest
            or disclosure["model"] != (setting("OPENROUTER_MODEL") or DEFAULT_MODEL)):
        return None, None, "AUTHORIZATION_POLICY_CHANGED"
    try:
        report, diff = evaluate_repair(
            sandbox, lambda stage: store.progress(lease, stage),
            job_id=lease.job_id.hex, lease_generation=lease.generation,
            attempt_id=attempt_id,
            on_attempt=lambda attempt, diff: store.record_attempt(lease, attempt, diff),
        )
        return report, diff, None
    except PatchRejected:
        return {"verdict": "FAILED", "reason": "PATCH_REJECTED", "attempt": None, "tests": []}, None, None
    except ProviderError as error:
        verdict, reason = ("FAILED", "NO_ACCEPTABLE_PATCH") if error.outcome == "MODEL_NO_PATCH" else (
            "UNVERIFIED", "ASSESSMENT_BLOCKED")
        return {"verdict": verdict, "reason": reason, "provider_outcome": error.outcome,
                "attempt": None, "tests": []}, None, None
    except SandboxError as error:
        LOG.warning("Isolated fixture operation failed for job %s: %s", lease.job_id, error)
        return None, None, "ISOLATED_EXECUTION_FAILED"


def repository_stage(workspace, check, store, lease, authorization, sandbox):
    """Boundary for a future authorized repository repair stage."""
    check()
    if workspace["base_commit_sha"] == BASE_COMMIT:
        return fixture_job(store, lease, authorization, sandbox, attempt_id=workspace["attempt_id"])
    return None, None, "REPOSITORY_REPAIR_NOT_SUPPORTED"


def run_and_check_cleanup(store, lease, authorization, sandbox):
    outcome = run_job(store, lease, authorization, sandbox)
    if sandbox._names("--filter", f"label=studio.patchpilot.scope={sandbox.scope}"):
        raise SandboxError("Resources still exist for the generation")
    return outcome


def serve() -> None:
    logging.basicConfig(level=logging.INFO)
    LOG.info("Workspace storage root: %s", os.environ.get("PATCHPILOT_WORKSPACE_ROOT")
             or Path.home() / ".patchpilot" / "workspaces")
    image = setting("PATCHPILOT_SANDBOX_IMAGE")
    runtime = DockerSandbox(image)
    engine = database_engine(os.environ["DATABASE_URL"])
    store = WorkerStore(engine)
    worker_id = uuid4()
    # One controller owns this execution environment. The DB session lock is
    # released when the worker disconnects, even if its process was killed.
    with engine.connect() as owner, ThreadPoolExecutor(max_workers=1) as executor:
        if not owner.scalar(select(func.pg_try_advisory_lock(RUNTIME_LOCK))):
            raise RuntimeError("A PatchPilot worker already owns this execution environment")
        next_purge = 0
        while True:
            owner.execute(select(1))
            owner.commit()
            store.expire_leases()
            pending = store.cleanup_targets()
            for job_id, generation in pending:
                try:
                    runtime.reconcile(f"{job_id.hex}-{generation}")
                    reconcile_workspaces(store, job_id, generation)
                except (SandboxError, WorkspaceError, OSError):
                    LOG.warning("Waiting for runtime cleanup for job %s generation %s", job_id, generation)
                    continue
                store.reconciled(job_id, generation)
            if monotonic() >= next_purge:
                store.purge()
                next_purge = monotonic() + 60
            if pending:
                sleep(1)
                continue
            claimed = store.claim(worker_id)
            if claimed is None:
                sleep(1)
                continue
            lease, authorization = claimed
            scope = f"{lease.job_id.hex}-{lease.generation}"
            sandbox = runtime.with_scope(scope)
            try:
                result = executor.submit(run_and_check_cleanup, store, lease, authorization, sandbox)
                while not result.done():
                    store.heartbeat(lease)
                    sleep(1)
                report, diff, error = result.result()
                try:
                    store.finish(lease, report, diff, error)
                except ValueError:
                    LOG.error("Rejected incomplete or mismatched evidence for job %s", lease.job_id)
                    store.finish(lease, None, None, "EVIDENCE_REJECTED")
            except IntakeError as error:
                if error.code != "STALE_LEASE":
                    raise
                try:
                    sandbox.reconcile(scope)
                    reconcile_workspaces(store, lease.job_id, lease.generation)
                    store.reconciled(lease.job_id, lease.generation)
                except (SandboxError, WorkspaceError, OSError):
                    LOG.warning("Waiting for cleanup of generation %s", scope)
            except SandboxError as error:
                LOG.warning("Runtime cleanup required for job %s: %s", lease.job_id, error)
                store.needs_cleanup(lease)


if __name__ == "__main__":
    serve()
