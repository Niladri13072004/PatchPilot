"""Preserve each session's canonical issue identity and bind evidence to its attempt."""

from alembic import op

from patchpilot.repair_target import targets


revision = "0005_repair_targets"
down_revision = "0004_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    targets.create(op.get_bind())
    op.execute("""
        INSERT INTO repair_targets (session_id, repository, issue_url, issue_title)
        SELECT s.id, COALESCE(p.repository, r.slug), COALESCE(p.issue_url, project.issue_url),
               COALESCE(p.issue_title, project.issue_title)
        FROM repair_sessions s
        JOIN execution_authorizations a ON a.id = s.authorization_id
        JOIN repair_projects project ON project.id = s.project_id
        JOIN repositories r ON r.id = project.repository_id
        LEFT JOIN issue_preflights p ON p.id = a.preflight_id
          AND p.github_repository_id = a.github_repository_id AND p.issue_number = a.issue_number
          AND p.target_ref = a.target_ref AND p.base_commit_sha = a.base_commit_sha
    """)
    op.create_unique_constraint("uq_attempt_identity", "patch_attempts", ["id", "job_id", "generation"])
    op.create_foreign_key(
        "fk_verification_attempt_scope", "verification_records", "patch_attempts",
        ["attempt_id", "job_id", "generation"], ["id", "job_id", "generation"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_verification_attempt_scope", "verification_records", type_="foreignkey")
    op.drop_constraint("uq_attempt_identity", "patch_attempts", type_="unique")
    targets.drop(op.get_bind())
