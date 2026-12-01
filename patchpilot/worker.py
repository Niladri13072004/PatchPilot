"""Trusted local worker. Only the built-in carton fixture reaches the runtime."""

from concurrent.futures import ThreadPoolExecutor
import logging
import os
from time import monotonic, sleep
from uuid import uuid4

from sqlalchemy import func, select

from .fixture import APPROVED_SNAPSHOT, PatchRejected
from .fixture_git import BASE_COMMIT
from .intake_store import IntakeError, database_engine
from .openrouter import DEFAULT_MODEL, ProviderError, setting
from .repair import evaluate_repair
from .sandbox import DockerSandbox, SandboxError
from .worker_store import WorkerStore


LOG = logging.getLogger("patchpilot.worker")
RUNTIME_LOCK = 1346458453


def run_job(store, lease, authorization, sandbox):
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


def run_and_check_cleanup(store, lease, authorization, sandbox):
    outcome = run_job(store, lease, authorization, sandbox)
    if sandbox._names("--filter", f"label=studio.patchpilot.scope={sandbox.scope}"):
        raise SandboxError("Resources still exist for the generation")
    return outcome


def serve() -> None:
    logging.basicConfig(level=logging.INFO)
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
                except SandboxError:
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
                    store.reconciled(lease.job_id, lease.generation)
                except SandboxError:
                    LOG.warning("Waiting for cleanup of generation %s", scope)
            except SandboxError as error:
                LOG.warning("Runtime cleanup required for job %s: %s", lease.job_id, error)
                store.needs_cleanup(lease)


if __name__ == "__main__":
    serve()
