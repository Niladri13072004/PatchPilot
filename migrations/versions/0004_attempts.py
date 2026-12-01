"""Persist immutable candidate identity before running patched checks."""

from alembic import op

from patchpilot.worker_schema import attempts


revision = "0004_attempts"
down_revision = "0003_retry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    attempts.create(op.get_bind())


def downgrade() -> None:
    attempts.drop(op.get_bind())
