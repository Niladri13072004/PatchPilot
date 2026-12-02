"""Trusted local worker. Only the built-in carton fixture reaches the runtime."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import re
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
from . import reproduction as issue2364
from .worker_store import WorkerStore
from .worker_schema import workspaces
from .workspace import WorkspaceError, WorkspaceManager, workspace_lock
from .github import GitHubClient, GitHubError, PublicRepository
from tarfile import TarError
from urllib.error import URLError


LOG = logging.getLogger("patchpilot.worker")
RUNTIME_LOCK = 1346458453
REPRODUCTION_LOCK = 1346458454


@contextmanager
def prepared_workspace(store, lease, repository, attempt_id, manager=None, *, pinned_file=None):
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
            if pinned_file:
                name, blob_sha = pinned_file
                result = manager._prepare_pinned_file(session_id, attempt_id, repository, name=name,
                                                      blob_sha=blob_sha, lease_check=check)
            else:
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
    result = analyze_prepared_workspace(workspace, check, store, lease)
    if result["status"] != "COMPLETED":
        return None, None, 'REPOSITORY_ANALYSIS_FAILED'
    return None, None, "REPOSITORY_REPAIR_NOT_SUPPORTED"


def localization_candidates(analysis, issue_title):
    """Rank candidate symbols using only source facts from the persisted AST."""
    pattern = r'[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|$)'
    def terms(value):
        return {term.lower() for term in re.findall(pattern, value) if len(term) > 3}
    keywords = terms(issue_title)
    candidates = []
    for entry in analysis["result"].get("files", []):
        if entry["parse_status"] != "ok":
            continue
        for symbol in entry["symbols"]:
            matches = sorted(keywords & terms(symbol["name"]))
            if matches:
                candidates.append({"path": entry["path"], "symbol": symbol["name"],
                                   "kind": symbol["type"], "line": symbol["start_line"], "matched_terms": matches})
    candidates.sort(key=lambda item: (-len(item["matched_terms"]), item["path"], item["line"], item["symbol"]))
    return candidates[:12]


def analyze_prepared_workspace(workspace, check, store, lease):
    """Persist the bounded result, then read it back under the lease for localization."""
    from .ast_engine import ParserLimits, InventoryLimits, analyze_repository
    existing = store.begin_repository_analysis(lease, workspace)
    if existing["status"] == "RUNNING":
        scope = workspace.get("scope")
        limits = {}
        if scope and scope["kind"] == "pinned_file":
            size = 2 * 1024 * 1024
            limits = {"inventory_limits": InventoryLimits(max_file_bytes=size),
                      "parser_limits": ParserLimits(max_file_bytes=size, max_nodes=300000, timeout_seconds=12)}
        try:
            result = analyze_repository(Path(workspace["path"]), check=check, **limits)
        except (OSError, ValueError, RuntimeError) as error:
            if isinstance(error, IntakeError):
                raise
            result = {"status": "error", "reason": "ANALYZER_FAILED", "files": []}
        if result["status"] == "ok" and not result.get("files"):
            result = {**result, "status": "error", "reason": "NO_SUPPORTED_SOURCE_FILES"}
        check()
        store.finish_repository_analysis(lease, workspace, {**result, "scope": scope or {"kind": "snapshot"}})
    persisted = store.analysis_for_localization(lease, workspace)
    if persisted["status"] in {"COMPLETED", "PARTIAL"}:
        issue_title = store.workspace_target(lease)["issue_title"]
        store.record_localization(lease, workspace, localization_candidates(persisted, issue_title))
    return persisted


def run_and_check_cleanup(store, lease, authorization, sandbox):
    outcome = run_job(store, lease, authorization, sandbox)
    if sandbox._names("--filter", f"label=studio.patchpilot.scope={sandbox.scope}"):
        raise SandboxError("Resources still exist for the generation")
    return outcome


def reproduction_job(store, lease, authorization):
    target = store.workspace_target(lease)
    if not issue2364.matches_target(target["github_repository_id"], target["repository"],
                                    target["issue_number"], target["issue_url"], target["base_commit_sha"]):
        raise IntakeError(403, "REPRODUCTION_TARGET_MISMATCH", "Issue differs from the approved CI target")
    policy = authorization["sandbox_policy"]
    approved = issue2364.configured_run()
    static_analysis = policy.get("static_analysis") is True
    expected = approved.policy() if approved else None
    if expected and static_analysis:
        expected["static_analysis"] = True
    if expected is None or expected != policy:
        return "BLOCKED", "APPROVED_CI_RUN_CHANGED", None
    if static_analysis:
        if os.environ.get("PATCHPILOT_2364_STATIC_ANALYSIS") != "1":
            return "BLOCKED", "STATIC_ANALYSIS_NOT_APPROVED", None
        repository = PublicRepository(target["github_repository_id"], target["repository"],
                                      target["target_ref"], target["base_commit_sha"])
        try:
            with prepared_workspace(store, lease, repository, uuid4(),
                                    pinned_file=("extension/content.js", issue2364.SOURCE_BLOB)) as (workspace, check):
                analyze_prepared_workspace(workspace, check, store, lease)
        except (WorkspaceError, GitHubError, OSError) as error:
            raise SandboxError("Pinned analysis workspace requires cleanup") from error
    evidence = issue2364.collect(approved, lambda: store.workspace_target(lease))
    if not static_analysis:
        return evidence

    description = None
    if evidence[0] == "REPRODUCED":
        try:
            details = GitHubClient().issue_details(target["issue_url"], target["base_commit_sha"])
            issue = details["issue"]
            if issue2364.matches_target(issue.repository_id, issue.repository, issue.issue_number,
                                        issue.issue_url, issue.base_commit_sha):
                description = details["body"]
        except GitHubError as error:
            LOG.warning("Issue description unavailable for job %s: %s", lease.job_id, error.code)
    store.workspace_target(lease)
    return (*evidence, description)


def serve_reproduction():
    """Consume only reproduction requests, without a connection to the fixture runtime."""
    logging.basicConfig(level=logging.INFO)
    engine = database_engine(os.environ["DATABASE_URL"])
    store = WorkerStore(engine)
    from .proposal_store import ProposalStore
    proposal_store = ProposalStore(store)
    worker_id = uuid4()
    with (engine.connect() as owner, ThreadPoolExecutor(max_workers=1) as executor,
          ThreadPoolExecutor(max_workers=1) as proposal_executor):
        if not owner.scalar(select(func.pg_try_advisory_lock(REPRODUCTION_LOCK))):
            raise RuntimeError("A reproduction worker already owns this queue")
        next_purge = 0
        active_proposal = None
        while True:
            owner.execute(select(1))
            owner.commit()
            if active_proposal is not None and active_proposal.done():
                active_proposal.result()
                active_proposal = None
            store.expire_leases(reproduction_only=True)
            for job_id, generation in store.cleanup_targets(reproduction_only=True):
                try:
                    reconcile_workspaces(store, job_id, generation)
                except (WorkspaceError, OSError):
                    LOG.warning("Waiting for static workspace cleanup for job %s", job_id)
                    continue
                store.reconciled(job_id, generation)
            if monotonic() >= next_purge:
                store.purge(reproduction_only=True)
                next_purge = monotonic() + 60
            claimed = store.claim(worker_id, reproduction_only=True)
            if claimed is None:
                if active_proposal is None and os.environ.get("PATCHPILOT_2364_PATCH_PROPOSALS") == "1":
                    active_proposal = proposal_executor.submit(proposal_store.run_once)
                sleep(1)
                continue
            lease, authorization = claimed
            future = executor.submit(reproduction_job, store, lease, authorization)
            try:
                while not future.done():
                    store.heartbeat(lease)
                    sleep(1)
                try:
                    evidence = future.result()
                except (IntakeError, SandboxError):
                    raise
                except Exception:
                    LOG.error("Reproduction ingestion failed for job %s", lease.job_id)
                    evidence = ("BLOCKED", "REPRODUCTION_INGESTION_FAILED", None)
                store.finish_reproduction(lease, *evidence)
            except IntakeError as error:
                if error.code != "STALE_LEASE":
                    LOG.error("Reproduction admission check failed for job %s", lease.job_id)
                    try:
                        store.finish(lease, None, None, error.code)
                    except IntakeError as stale_error:
                        if stale_error.code != "STALE_LEASE":
                            raise
                # Do not queue another work item while the revoked worker finishes its read.
                try:
                    future.result()
                except Exception:
                    pass
            except ValueError:
                try:
                    store.finish_reproduction(lease, "BLOCKED", "CI_EVIDENCE_REJECTED", None)
                except IntakeError as error:
                    if error.code != "STALE_LEASE":
                        raise
            except SandboxError:
                try:
                    store.needs_cleanup(lease)
                except IntakeError as error:
                    if error.code != "STALE_LEASE":
                        raise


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
                store.purge(reproduction_only=False)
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
                try:
                    store.needs_cleanup(lease)
                except IntakeError as lease_error:
                    if lease_error.code != "STALE_LEASE":
                        raise
            except Exception:
                LOG.error("Unexpected worker failure for job %s; requesting cleanup", lease.job_id)
                try:
                    store.needs_cleanup(lease)
                except IntakeError as lease_error:
                    if lease_error.code != "STALE_LEASE":
                        raise


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reproduction", action="store_true", help="Run the isolated CI evidence worker")
    if parser.parse_args().reproduction:
        serve_reproduction()
    else:
        serve()
