"""Track repository workspaces by lease generation."""

from alembic import op
from sqlalchemy import Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Uuid

revision = "0007_workspaces"
down_revision = "0006_candidate_staging"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "repository_workspaces",
        Column("attempt_id", Uuid, primary_key=True),
        Column("session_id", Uuid, ForeignKey("repair_sessions.id"), nullable=False),
        Column("job_id", Uuid, nullable=False),
        Column("generation", Integer, nullable=False),
        Column("root", String(1000), nullable=False),
        Column("status", String(32), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(["job_id", "generation"], ["worker_leases.job_id", "worker_leases.generation"]),
    )


def downgrade():
    op.drop_table("repository_workspaces")
