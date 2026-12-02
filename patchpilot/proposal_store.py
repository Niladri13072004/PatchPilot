"""Persist patch proposals without reopening a completed reproduction session."""

from datetime import timedelta
import logging
from uuid import uuid4

from sqlalchemy import select

from . import proposal, reproduction
from .fixture import sha256
from .github import GitHubError
from .intake_schema import repair_sessions, worker_jobs
from .intake_store import IntakeError, now, utc
from .openrouter import ProviderError
from .worker_schema import proposals
from .worker_store import ARTIFACT_TTL, stale
from .workspace import WorkspaceError


LEASE_TTL = timedelta(minutes=3)
LOG = logging.getLogger("patchpilot.proposal")


def _scope(session_id, version):
    return proposals.c.session_id == session_id, proposals.c.version == version


def _view(row, current):
    return {
        **row["binding"], "version": row["version"],
        "previous_version": row["version"] - 1 or None,
        "status": row["status"], "verification_status": "UNVERIFIED",
        "reason": row["reason"], "patch_sha256": row["sha256"],
        "report": row["report"], "provider_disclosure": row["policy"],
        "created_at": utc(row["created_at"]).isoformat(),
        "updated_at": utc(row["updated_at"]).isoformat(),
        "diff_available": row["diff"] is not None and utc(row["artifact_expires_at"]) > current,
    }


class ProposalStore:
    def __init__(self, worker):
        self.worker = worker

    def _evidence(self, owner, session_id, target_id):
        session = self.worker.session(owner, session_id, target_id=target_id)
        target = session["target"]
        if session["status"] != "COMPLETED" or not reproduction.matches_target(
                target["repository_id"], target["repository"], target["issue_number"],
                target["issue_url"], target["base_commit_sha"]):
            raise IntakeError(409, "PROPOSAL_SESSION_INELIGIBLE", "A completed authorized reproduction is required")
        analysis = self.worker.repository_analysis(owner, session_id, target_id=target_id)
        result = self.worker.reproduction_report(owner, session_id, target_id=target_id)
        try:
            binding = proposal.evidence(session, analysis, result)
        except proposal.ProposalBlocked as error:
            raise IntakeError(409, str(error), "This session lacks matching reproduction and localization evidence") from None
        return session, analysis, result, binding

    def queue(self, owner, session_id, target_id, policy, previous):
        _, _, _, binding = self._evidence(owner, session_id, target_id)
        version = 1 if previous is None else previous + 1
        if version > proposal.MAX_VERSIONS:
            raise IntakeError(409, "PROPOSAL_VERSION_LIMIT", "The session reached its proposal limit")
        with self.worker._write() as connection:
            job = self.worker._job(connection, worker_jobs.c.session_id == session_id,
                                   repair_sessions.c.principal_id == owner)
            if (job is None or job["status"] != "COMPLETED" or str(job["id"]) != binding["job_id"]
                    or job["generation"] != binding["generation"]):
                raise IntakeError(409, "PROPOSAL_SESSION_CHANGED", "The proposal evidence is no longer current")
            current = now(connection)
            existing = connection.execute(select(proposals).where(*_scope(session_id, version))).mappings().one_or_none()
            if existing is not None:
                if existing["policy"] != policy or existing["binding"] != binding:
                    raise IntakeError(409, "PROPOSAL_VERSION_CONFLICT", "The version already has different authorization")
                return _view(existing, current)
            if previous is not None:
                prior = connection.execute(select(proposals).where(*_scope(session_id, previous))).mappings().one_or_none()
                if prior is None or prior["status"] not in {"REJECTED", "BLOCKED"}:
                    raise IntakeError(409, "PROPOSAL_REGENERATION_NOT_READY", "Reject or resolve the previous version first")
            row = connection.execute(proposals.insert().values(
                session_id=session_id, version=version, job_id=job["id"], generation=job["generation"],
                base_commit_sha=binding["base_commit_sha"], status="QUEUED", policy=policy, binding=binding,
                created_at=current, updated_at=current,
            ).returning(proposals)).mappings().one()
            return _view(row, current)

    def list(self, owner, session_id, target_id):
        self.worker.session(owner, session_id, target_id=target_id)
        with self.worker.engine.connect() as connection:
            current = now(connection)
            rows = connection.execute(select(proposals).where(
                proposals.c.session_id == session_id).order_by(proposals.c.version)).mappings()
            return [_view(row, current) for row in rows]

    def reject(self, owner, session_id, target_id, version):
        self.worker.session(owner, session_id, target_id=target_id)
        with self.worker._write() as connection:
            current = now(connection)
            criteria = _scope(session_id, version)
            row = connection.execute(select(proposals).where(*criteria).with_for_update()).mappings().one_or_none()
            if row is None:
                raise IntakeError(404, "PROPOSAL_NOT_FOUND", "Patch proposal not found")
            if row["status"] == "REJECTED":
                return _view(row, current)
            if row["status"] != "PROPOSED":
                raise IntakeError(409, "PROPOSAL_NOT_REVIEWABLE", "Only a proposed patch can be rejected")
            changes = {"status": "REJECTED", "updated_at": current}
            connection.execute(proposals.update().where(*criteria).values(**changes))
            return _view({**row, **changes}, current)

    def download(self, owner, session_id, target_id, version):
        self.worker.session(owner, session_id, target_id=target_id)
        with self.worker.engine.connect() as connection:
            row = connection.execute(select(proposals).where(*_scope(session_id, version))).mappings().one_or_none()
            if row is None or row["status"] not in {"PROPOSED", "REJECTED"}:
                raise IntakeError(404, "PROPOSAL_NOT_FOUND", "Patch proposal not found")
            if not _view(row, now(connection))["diff_available"]:
                raise IntakeError(410, "PROPOSAL_DIFF_EXPIRED", "Patch proposal bytes have expired")
            diff = bytes(row["diff"])
            if sha256(diff) != row["sha256"]:
                raise IntakeError(409, "PROPOSAL_DIFF_MISMATCH", "Patch bytes do not match their recorded hash")
            return diff, row["sha256"]

    def claim(self):
        with self.worker._write() as connection:
            current = now(connection)
            connection.execute(proposals.update().where(proposals.c.status == "RUNNING",
                proposals.c.lease_expires_at <= current).values(
                status="BLOCKED", reason="PROPOSAL_WORKER_LOST", updated_at=current,
                worker_token=None, lease_expires_at=None))
            row = connection.execute(select(proposals).where(proposals.c.status == "QUEUED").order_by(
                proposals.c.created_at, proposals.c.session_id).limit(1).with_for_update(skip_locked=True)).mappings().first()
            if row is None:
                return None
            token = uuid4()
            connection.execute(proposals.update().where(*_scope(row["session_id"], row["version"])).values(
                status="RUNNING", worker_token=token, lease_expires_at=current + LEASE_TTL, updated_at=current))
            return {**row, "worker_token": token}

    def _lease(self, connection, claim, *, lock=False):
        query = select(proposals).join(worker_jobs, worker_jobs.c.id == proposals.c.job_id).join(
            repair_sessions, repair_sessions.c.id == proposals.c.session_id).where(
            *_scope(claim["session_id"], claim["version"]),
            proposals.c.worker_token == claim["worker_token"], proposals.c.status == "RUNNING",
            worker_jobs.c.session_id == proposals.c.session_id,
            worker_jobs.c.generation == proposals.c.generation, worker_jobs.c.state == "DONE",
            repair_sessions.c.status == "COMPLETED",
        )
        if lock:
            query = query.with_for_update(of=proposals)
        row = connection.execute(query).mappings().one_or_none()
        current = now(connection)
        if row is None or utc(row["lease_expires_at"]) <= current:
            raise stale()
        return row, current

    def _check(self, claim):
        with self.worker.engine.connect() as connection:
            self._lease(connection, claim)

    def _finish(self, claim, *, reason=None, diff=None, report=None):
        with self.worker._write() as connection:
            row, current = self._lease(connection, claim, lock=True)
            digest = sha256(diff) if diff else None
            if digest and connection.scalar(select(proposals.c.version).where(
                    proposals.c.session_id == row["session_id"], proposals.c.sha256 == digest).limit(1)) is not None:
                diff, report, digest = None, None, None
                reason = "PROPOSAL_ALREADY_PRODUCED"
            changes = {
                "status": "PROPOSED" if diff else "BLOCKED", "reason": reason,
                "diff": diff, "sha256": digest, "report": report,
                "artifact_expires_at": current + ARTIFACT_TTL if diff else None,
                "updated_at": current, "worker_token": None, "lease_expires_at": None,
            }
            connection.execute(proposals.update().where(*_scope(row["session_id"], row["version"])).values(**changes))
            return _view({**row, **changes}, current)

    def run_once(self):
        claim = self.claim()
        if claim is None:
            return None
        try:
            if claim["policy"] != proposal.disclosure():
                raise proposal.ProposalBlocked("PROPOSAL_PROVIDER_POLICY_CHANGED")
            self._check(claim)
            with self.worker.engine.connect() as connection:
                owner = connection.scalar(select(repair_sessions.c.principal_id).where(
                    repair_sessions.c.id == claim["session_id"]))
                previous = None
                if claim["version"] > 1:
                    previous = connection.execute(select(proposals.c.diff, proposals.c.sha256).where(
                        *_scope(claim["session_id"], claim["version"] - 1), proposals.c.status == "REJECTED",
                        proposals.c.artifact_expires_at > now(connection))).one_or_none()
            if previous and previous.diff is not None and sha256(bytes(previous.diff)) != previous.sha256:
                raise proposal.ProposalBlocked("PROPOSAL_DIFF_MISMATCH")
            session, analysis, reproduction_report, binding = self._evidence(
                owner, claim["session_id"], claim["binding"]["target_id"])
            if binding != claim["binding"]:
                raise proposal.ProposalBlocked("PROPOSAL_EVIDENCE_MISMATCH")
            diff, report = proposal.generate(session, analysis, reproduction_report, claim["policy"], binding,
                bytes(previous.diff) if previous and previous.diff else None, lambda: self._check(claim))
            return self._finish(claim, diff=diff, report=report)
        except IntakeError as error:
            if error.code == "STALE_LEASE":
                return None
            reason = error.code
        except proposal.ProposalBlocked as error:
            reason = str(error)
        except ProviderError as error:
            reason = error.outcome
        except (GitHubError, WorkspaceError, OSError, UnicodeError):
            reason = "PROPOSAL_SOURCE_UNAVAILABLE"
        except Exception:
            LOG.error("Unexpected patch proposal failure for session %s", claim["session_id"])
            reason = "PROPOSAL_GENERATION_FAILED"
        try:
            return self._finish(claim, reason=reason)
        except IntakeError as error:
            if error.code != "STALE_LEASE":
                raise
            return None
