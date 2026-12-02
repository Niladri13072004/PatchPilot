"""Store generation-fenced reproduction reports."""
from alembic import op
from sqlalchemy import Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, Uuid
from patchpilot.intake_schema import json_data
revision = '0009_reproduction_reports'
down_revision = '0008_repository_analyses'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('reproduction_reports',
        Column('job_id', Uuid, primary_key=True), Column('generation', Integer, primary_key=True),
        Column('session_id', Uuid, ForeignKey('repair_sessions.id'), nullable=False),
        Column('verdict', String(20), nullable=False), Column('report', json_data, nullable=False),
        Column('created_at', DateTime(timezone=True), nullable=False),
        ForeignKeyConstraint(['job_id', 'generation'], ['worker_leases.job_id', 'worker_leases.generation']))

def downgrade():
    op.drop_table('reproduction_reports')
