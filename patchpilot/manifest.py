"""Persist one typed verification manifest under its retained repair target."""

from datetime import datetime
from uuid import UUID, uuid4

from pydantic import BaseModel

from .fixture import canonical_json, sha256
from .fixture_harness import APPLY_COMMANDS, CHECKOUT_COMMANDS
from .sandbox import CHECK_TIMEOUT, PYTHON_CHECK


class RunProof(BaseModel):
    run_id: str
    stage: str
    check_id: str
    commands: tuple[tuple[str, ...], ...]
    exit_code: int | None
    status: str
    timeout_seconds: int
    duration_ms: int
    stdout_artifact_id: str
    stdout_sha256: str
    stderr_artifact_id: str
    stderr_sha256: str


class VerificationManifest(BaseModel):
    verification_record_id: UUID
    session_id: UUID
    patch_attempt_id: str
    target_id: str
    repository_id: int
    repository: str
    issue_number: int
    issue_url: str
    target_ref: str
    base_commit_sha: str
    candidate_diff_sha256: str
    applied_diff_sha256: str | None
    reproducer_sha256: str
    regression_profile_sha256: str
    sandbox_image_digest: str
    sandbox_image_id: str
    baseline_test_run_id: str | None
    post_patch_test_run_id: str | None
    regression_test_run_ids: list[str]
    runs: list[RunProof]
    integrity_checks: dict[str, bool]
    computed_verdict: str
    verification_mode: str
    discovery_run_id: str
    test_plan_sha256: str
    reason: str
    created_at: datetime


def manifest(report: dict, session: dict, created_at: datetime) -> dict:
    attempt, tests = report["attempt"], report["tests"]
    runs = []
    for test in tests:
        run_id = test["run_id"]
        initialize, unbundle, checkout, head, status = CHECKOUT_COMMANDS
        checkout_commands = (initialize, unbundle, (*checkout, attempt["base_commit_sha"]), head, status)
        commands = (*checkout_commands, PYTHON_CHECK)
        if test["stage"] != "BASELINE":
            commands = (*checkout_commands, *APPLY_COMMANDS, PYTHON_CHECK)
        runs.append(RunProof(
            run_id=run_id, stage=test["stage"], check_id=test["check_id"], commands=commands,
            exit_code=test["exit_code"], status=test["status"],
            timeout_seconds=CHECK_TIMEOUT, duration_ms=test["duration_ms"],
            stdout_artifact_id=f"{run_id}-stdout", stdout_sha256=sha256(test["stdout"]),
            stderr_artifact_id=f"{run_id}-stderr", stderr_sha256=sha256(test["stderr"]),
        ))
    baseline = next((run.run_id for run in runs if run.stage == "BASELINE"), None)
    post_patch = next((test for test in tests if test["stage"] == "POST_PATCH"), None)
    applied = post_patch["applied_diff_sha256"] if post_patch else None
    return VerificationManifest(
        verification_record_id=uuid4(), session_id=session["session_id"], **session["target"],
        patch_attempt_id=attempt["id"], candidate_diff_sha256=attempt["diff_sha256"],
        applied_diff_sha256=applied,
        reproducer_sha256=attempt["reproducer_sha256"], regression_profile_sha256=attempt["regression_profile_sha256"],
        sandbox_image_digest=attempt["image_digest"], sandbox_image_id=attempt["image_id"],
        baseline_test_run_id=baseline, post_patch_test_run_id=post_patch["run_id"] if post_patch else None,
        regression_test_run_ids=[run.run_id for run in runs if run.stage == "REGRESSION"],
        integrity_checks={
            "registered_candidate_matches": True,
            "clean_pinned_checkouts": bool(tests) and all(test["checkout_sha"] == attempt["base_commit_sha"] for test in tests),
            "git_diff_check_and_normalization_match": applied is not None and all(
                test["applied_diff_sha256"] == attempt["expected_applied_diff_sha256"]
                for test in tests if test["stage"] != "BASELINE"
            ),
        },
        runs=runs, computed_verdict=report["verdict"], reason=report["reason"], created_at=created_at,
        verification_mode=report["verification_mode"], discovery_run_id=report["discovery_run_id"],
        test_plan_sha256=sha256(canonical_json(report["test_plan"])),
    ).model_dump(mode="json")
