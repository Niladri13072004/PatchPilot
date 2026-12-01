"""Store exact fixture candidate bytes before any patched test runs."""

from alembic import op
from sqlalchemy import Column, LargeBinary


revision = "0006_candidate_staging"
down_revision = "0005_repair_targets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("patch_attempts", Column("candidate", LargeBinary))


def downgrade() -> None:
    op.drop_column("patch_attempts", "candidate")
