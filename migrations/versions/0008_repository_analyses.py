"""Track lease-fenced repository analysis records."""
from alembic import op
from sqlalchemy import Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Uuid
from patchpilot.intake_schema import json_data

revision = '0008_repository_analyses'
down_revision = '0007_workspaces'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('repository_analyses',
        Column('job_id', Uuid, primary_key=True),
        Column('generation', Integer, primary_key=True),
        Column('session_id', Uuid, ForeignKey('repair_sessions.id'), nullable=False),
        Column('workspace_attempt_id', Uuid, ForeignKey('repository_workspaces.attempt_id'), nullable=False),
        Column('base_commit_sha', String(40), nullable=False),
        Column('status', String(16), nullable=False),
        Column('result', json_data),
        Column('created_at', DateTime(timezone=True), nullable=False),
        Column('updated_at', DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(['job_id', 'generation'], ['worker_leases.job_id', 'worker_leases.generation']))


def downgrade():
    op.drop_table('repository_analyses')
