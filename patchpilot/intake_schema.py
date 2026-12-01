"""Frozen schema for the initial intake migration."""

from sqlalchemy import (
    JSON, BigInteger, Column, DateTime, ForeignKey, Index, Integer, MetaData,
    String, Table, UniqueConstraint, Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB


metadata = MetaData()
json_data = JSON().with_variant(JSONB(), "postgresql")

repositories = Table(
    "repositories", metadata,
    Column("id", Uuid, primary_key=True),
    Column("github_repository_id", BigInteger, nullable=False, unique=True),
    Column("slug", String(140), nullable=False),
)

repair_projects = Table(
    "repair_projects", metadata,
    Column("id", Uuid, primary_key=True),
    Column("repository_id", ForeignKey("repositories.id"), nullable=False),
    Column("issue_number", BigInteger, nullable=False),
    Column("issue_url", String(500), nullable=False),
    Column("issue_title", String(240), nullable=False),
    UniqueConstraint("repository_id", "issue_number", name="uq_project_issue"),
)

issue_preflights = Table(
    "issue_preflights", metadata,
    Column("id", Uuid, primary_key=True),
    Column("principal_id", String(64), nullable=False),
    Column("github_repository_id", BigInteger, nullable=False),
    Column("repository", String(140), nullable=False),
    Column("issue_number", BigInteger, nullable=False),
    Column("issue_url", String(500), nullable=False),
    Column("issue_title", String(240), nullable=False),
    Column("target_ref", String(200), nullable=False),
    Column("base_commit_sha", String(40), nullable=False),
    Column("mode", String(32), nullable=False),
    Column("denial_code", String(64)),
    Column("policy_sha256", String(64), nullable=False),
    Column("provider_disclosure_sha256", String(64), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False, index=True),
)

execution_authorizations = Table(
    "execution_authorizations", metadata,
    Column("id", Uuid, primary_key=True),
    # A receipt must survive expiry of the ephemeral preview that produced it.
    Column("preflight_id", Uuid, nullable=False, unique=True),
    Column("principal_id", String(64), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("request_sha256", String(64), nullable=False),
    Column("github_repository_id", BigInteger, nullable=False),
    Column("issue_number", BigInteger, nullable=False),
    Column("target_ref", String(200), nullable=False),
    Column("base_commit_sha", String(40), nullable=False),
    Column("mode", String(32), nullable=False),
    Column("sandbox_policy", json_data, nullable=False),
    Column("model_disclosure", json_data, nullable=False),
    Column("policy_sha256", String(64), nullable=False),
    Column("provider_disclosure_sha256", String(64), nullable=False),
    Column("consented_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("principal_id", "idempotency_key", name="uq_authorization_idempotency"),
)

repair_sessions = Table(
    "repair_sessions", metadata,
    Column("id", Uuid, primary_key=True),
    Column("project_id", ForeignKey("repair_projects.id"), nullable=False, index=True),
    Column("authorization_id", ForeignKey("execution_authorizations.id"), nullable=False, unique=True),
    Column("principal_id", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    Column("event_sequence", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_sessions_principal_status", "principal_id", "status"),
)

worker_jobs = Table(
    "worker_jobs", metadata,
    Column("id", Uuid, primary_key=True),
    Column("session_id", ForeignKey("repair_sessions.id"), nullable=False, unique=True),
    Column("state", String(32), nullable=False),
    Column("generation", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_worker_jobs_state_created", "state", "created_at"),
)

session_events = Table(
    "session_events", metadata,
    Column("session_id", ForeignKey("repair_sessions.id"), primary_key=True),
    Column("sequence", Integer, primary_key=True),
    Column("kind", String(64), nullable=False),
    Column("payload", json_data, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
