"""Additional tables for fenced repair execution and retained proof."""

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, LargeBinary,
    MetaData, String, Table, UniqueConstraint, Uuid,
)

from .intake_schema import json_data, repair_sessions, worker_jobs


metadata = MetaData()

leases = Table(
    "worker_leases", metadata,
    Column("job_id", ForeignKey(worker_jobs.c.id), primary_key=True),
    Column("generation", Integer, primary_key=True),
    Column("worker_id", Uuid, nullable=False),
    Column("heartbeat_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False, index=True),
    Column("revoked_at", DateTime(timezone=True)),
)

evaluations = Table(
    "verification_records", metadata,
    Column("job_id", Uuid, primary_key=True),
    Column("generation", Integer, primary_key=True),
    Column("attempt_id", String(32), unique=True),
    Column("report", json_data, nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["job_id", "generation"], [leases.c.job_id, leases.c.generation]),
)

artifacts = Table(
    "artifacts", metadata,
    Column("attempt_id", ForeignKey(evaluations.c.attempt_id), primary_key=True),
    Column("sha256", String(64), nullable=False),
    Column("content", LargeBinary),
    Column("expires_at", DateTime(timezone=True), nullable=False, index=True),
)

outcomes = Table(
    "worker_outcomes", metadata,
    Column("job_id", ForeignKey(worker_jobs.c.id), primary_key=True),
    Column("reason", String(64), nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=False),
    Column("has_evaluation", Boolean, nullable=False),
)

retries = Table(
    "repair_retries", metadata,
    Column("session_id", ForeignKey(repair_sessions.c.id), primary_key=True),
    Column("prior_session_id", ForeignKey(repair_sessions.c.id), nullable=False),
)

attempts = Table(
    "patch_attempts", metadata,
    Column("id", String(32), primary_key=True),
    Column("job_id", Uuid, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("provenance", json_data, nullable=False),
    Column("candidate", LargeBinary),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("job_id", "generation", name="uq_patch_attempt_generation"),
    ForeignKeyConstraint(["job_id", "generation"], [leases.c.job_id, leases.c.generation]),
)

workspaces = Table(
    "repository_workspaces", metadata,
    Column("attempt_id", Uuid, primary_key=True),
    Column("session_id", ForeignKey(repair_sessions.c.id), nullable=False),
    Column("job_id", Uuid, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("root", String(1000), nullable=False),
    Column("status", String(32), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["job_id", "generation"], [leases.c.job_id, leases.c.generation]),
)

repository_analyses = Table(
    "repository_analyses", metadata,
    Column("job_id", Uuid, primary_key=True),
    Column("generation", Integer, primary_key=True),
    Column("session_id", ForeignKey(repair_sessions.c.id), nullable=False),
    Column("workspace_attempt_id", ForeignKey(workspaces.c.attempt_id), nullable=False),
    Column("base_commit_sha", String(40), nullable=False),
    Column("status", String(16), nullable=False),
    Column("result", json_data),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["job_id", "generation"], [leases.c.job_id, leases.c.generation]),
)

reproduction_reports = Table(
    "reproduction_reports", metadata,
    Column("job_id", Uuid, primary_key=True),
    Column("generation", Integer, primary_key=True),
    Column("session_id", ForeignKey(repair_sessions.c.id), nullable=False),
    Column("verdict", String(20), nullable=False),
    Column("report", json_data, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["job_id", "generation"], [leases.c.job_id, leases.c.generation]),
)

proposals = Table(
    "patch_proposals", metadata,
    Column("session_id", ForeignKey(repair_sessions.c.id), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("job_id", Uuid, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("base_commit_sha", String(40), nullable=False),
    Column("status", String(16), nullable=False),
    Column("policy", json_data, nullable=False),
    Column("binding", json_data, nullable=False),
    Column("report", json_data),
    Column("reason", String(64)),
    Column("sha256", String(64)),
    Column("diff", LargeBinary),
    Column("worker_token", Uuid),
    Column("lease_expires_at", DateTime(timezone=True)),
    Column("artifact_expires_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["job_id", "generation"], [leases.c.job_id, leases.c.generation]),
)
