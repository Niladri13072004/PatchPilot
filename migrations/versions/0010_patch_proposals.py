"""Store review-only patch versions and fence proposal worker writes."""
from alembic import op
from sqlalchemy import Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, LargeBinary, String, Uuid

from patchpilot.intake_schema import json_data

revision = "0010_patch_proposals"
down_revision = "0009_reproduction_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "patch_proposals",
        Column("session_id", Uuid, ForeignKey("repair_sessions.id"), primary_key=True),
        Column("version", Integer, primary_key=True),
        Column("job_id", Uuid, nullable=False),
        Column("generation", Integer, nullable=False),
        Column("base_commit_sha", String(40), nullable=False),
        Column("status", String(16), nullable=False),
        Column("policy", json_data, nullable=False),
        Column("binding", json_data, nullable=False),
        Column("report", json_data), Column("reason", String(64)),
        Column("sha256", String(64)), Column("diff", LargeBinary),
        Column("worker_token", Uuid), Column("lease_expires_at", DateTime(timezone=True)),
        Column("artifact_expires_at", DateTime(timezone=True)),
        Column("created_at", DateTime(timezone=True), nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["job_id", "generation"], ["worker_leases.job_id", "worker_leases.generation"]),
    )


def downgrade():
    op.drop_table("patch_proposals")
