"""Link retries to the original repair session."""

from alembic import op
from patchpilot.worker_schema import retries


revision = "0003_retry"
down_revision = "0002_worker"
branch_labels = None
depends_on = None


def upgrade() -> None:
    retries.create(op.get_bind())


def downgrade() -> None:
    retries.drop(op.get_bind())
