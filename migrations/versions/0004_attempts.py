"""Persist immutable candidate identity before running patched checks."""

from alembic import op
from sqlalchemy import JSON, Column, DateTime, ForeignKeyConstraint, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB



revision = "0004_attempts"
down_revision = "0003_retry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "patch_attempts",
        Column("id", String(32), primary_key=True),
        Column("job_id", Uuid, nullable=False),
        Column("generation", Integer, nullable=False),
        Column("provenance", JSON().with_variant(JSONB(), "postgresql"), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        UniqueConstraint("job_id", "generation", name="uq_patch_attempt_generation"),
        ForeignKeyConstraint(["job_id", "generation"], ["worker_leases.job_id", "worker_leases.generation"]),
    )


def downgrade() -> None:
    op.drop_table("patch_attempts")
