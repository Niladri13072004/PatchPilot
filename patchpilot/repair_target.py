"""Identify the exact issue and revision selected for a repair."""

from sqlalchemy import Column, ForeignKey, MetaData, String, Table

from .fixture import canonical_json, sha256
from .intake_schema import repair_sessions


targets = Table(
    "repair_targets", MetaData(),
    Column("session_id", ForeignKey(repair_sessions.c.id), primary_key=True),
    Column("repository", String(140), nullable=False),
    Column("issue_url", String(500), nullable=False),
    Column("issue_title", String(240), nullable=False),
)


def repair_target(repository_id, repository, issue_number, issue_url, target_ref, base_commit_sha):
    target = {
        "repository_id": repository_id, "repository": repository, "issue_number": issue_number,
        "issue_url": issue_url, "target_ref": target_ref, "base_commit_sha": base_commit_sha,
    }
    return {"target_id": sha256(canonical_json(target)), **target}
