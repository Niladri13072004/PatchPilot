"""Create the initial durable repair intake tables."""

from alembic import op

from patchpilot.intake_schema import metadata


revision = "0001_intake"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in metadata.sorted_tables:
        table.create(op.get_bind())


def downgrade() -> None:
    for table in reversed(metadata.sorted_tables):
        table.drop(op.get_bind())
