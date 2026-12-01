"""Create worker leases and evaluation storage."""

from alembic import op

from patchpilot.worker_schema import artifacts, evaluations, leases, outcomes


revision = "0002_worker"
down_revision = "0001_intake"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in (leases, outcomes, evaluations, artifacts):
        table.create(op.get_bind())


def downgrade() -> None:
    for table in (artifacts, evaluations, outcomes, leases):
        table.drop(op.get_bind())
