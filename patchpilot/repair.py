"""Evaluate an OpenRouter candidate using evidence from the approved fixture."""

from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import re
from typing import Callable
from uuid import uuid4

from .fixture import canonical_json, load_fixture, sha256, target_symbol, validate_candidate
from .fixture_git import BASE_COMMIT, load_revision
from .openrouter import propose
from .sandbox import CheckResult, DockerSandbox, HARNESS, ISOLATION_FLAGS, PYTHON_CHECK


@dataclass(frozen=True)
class Attempt:
    id: str
    base_commit_sha: str
    base_snapshot_sha256: str
    diff_sha256: str
    reproducer_sha256: str
    regression_profile_sha256: str
    image_digest: str
    image_id: str
    baseline_source_sha256: str
    patched_source_sha256: str
    job_id: str | None = None
    lease_generation: int | None = None


@dataclass(frozen=True)
class Evidence:
    attempt: Attempt
    stage: str
    result: CheckResult


def proof_hash(checks: object) -> str:
    return sha256(canonical_json({
        "harness": HARNESS, "invocation": PYTHON_CHECK, "isolation": ISOLATION_FLAGS, "checks": checks,
    }))


def check_binding(attempt: Attempt, stage: str, check: dict) -> str:
    identity = asdict(attempt)
    if stage == "BASELINE":
        # Reserve the run identity before the model sees the baseline. A candidate
        # cannot yet exist, but all other inputs to the baseline are already fixed.
        identity.pop("diff_sha256")
        identity.pop("patched_source_sha256")
    return sha256(canonical_json({"inputs": identity, "stage": stage, "check": check}))


def verdict(attempt: Attempt, evidence: list[Evidence], profile: dict) -> tuple[str, str]:
    reproducer = profile["reproducer"]
    expected = [
        ("BASELINE", reproducer, attempt.baseline_source_sha256),
        ("POST_PATCH", reproducer, attempt.patched_source_sha256),
        *(("REGRESSION", check, attempt.patched_source_sha256) for check in profile["regressions"]),
    ]
    if (not profile["regressions"]
            or proof_hash(reproducer) != attempt.reproducer_sha256
            or proof_hash(profile["regressions"]) != attempt.regression_profile_sha256
            or len(evidence) != len(expected)):
        return "UNVERIFIED", "MISSING_OR_MISMATCHED_EVIDENCE"
    for entry, (stage, check, source_hash) in zip(evidence, expected):
        result = entry.result
        if (entry.attempt != attempt or entry.stage != stage or result.check_id != check["id"]
                or result.source_sha256 != source_hash or result.image_digest != attempt.image_digest
                or result.image_id != attempt.image_id
                or result.execution_binding != check_binding(attempt, stage, check)):
            return "UNVERIFIED", "PROVENANCE_MISMATCH"
        if result.status in {"PASSED", "FAILED"}:
            passed = result.exit_code == 0 and result.observed == check["expected"]
            failed = result.exit_code == 1 and result.observed != check["expected"]
            if not (passed if result.status == "PASSED" else failed):
                return "UNVERIFIED", "INCONSISTENT_TEST_RESULT"
    if any(entry.result.status == "FAILED" for entry in evidence[1:]):
        return "FAILED", "REQUIRED_CHECK_FAILED"
    if any(entry.result.status != "PASSED" for entry in evidence[1:]):
        return "UNVERIFIED", "REQUIRED_CHECK_INCOMPLETE"
    baseline = evidence[0].result
    if baseline.status == "FAILED" and baseline.observed == reproducer["baseline_observed"]:
        return "VERIFIED", "ISSUE_REPRODUCED_AND_FIXED"
    if baseline.status == "PASSED":
        return "VALIDATED", "CHECKS_PASSED_WITHOUT_BASELINE_REPRODUCTION"
    return "UNVERIFIED", "BASELINE_INCONCLUSIVE"


def evaluate_repair(
    sandbox: DockerSandbox, stage: Callable[[str], None] = lambda name: None,
    *, job_id: str | None = None, lease_generation: int | None = None,
    on_attempt: Callable[[Attempt], None] = lambda attempt: None,
) -> tuple[dict, bytes]:
    revision = load_revision()
    source, profile = revision.source, revision.profile
    symbol = target_symbol(source)
    reproducer = profile["reproducer"]
    baseline_plan = Attempt(
        uuid4().hex, revision.commit_sha, revision.snapshot_sha256, "", proof_hash(reproducer),
        proof_hash(profile["regressions"]), sandbox.image_digest, sandbox.image_id, sha256(source), "",
        job_id, lease_generation,
    )
    stage("BASELINE")
    baseline = sandbox.check(source, reproducer, execution_binding=check_binding(baseline_plan, "BASELINE", reproducer))
    stage("PROPOSING_PATCH")
    proposal = propose({
        "issue": profile["issue"],
        "suspect": symbol,
        "source_excerpt": source,
        "baseline_observation": {
            "expected": reproducer["expected"],
            "observed": baseline.observed,
        },
    })
    diff = proposal["unified_diff"]
    patched = validate_candidate(source, diff)
    attempt = replace(baseline_plan, diff_sha256=sha256(diff), patched_source_sha256=sha256(patched))
    on_attempt(attempt)
    stage("VERIFYING_PATCH")

    def evaluate(stage: str, check: dict) -> Evidence:
        result = sandbox.check(patched, check, execution_binding=check_binding(attempt, stage, check))
        return Evidence(attempt, stage, result)

    evidence = [
        Evidence(attempt, "BASELINE", baseline),
        evaluate("POST_PATCH", reproducer),
        *(evaluate("REGRESSION", check) for check in profile["regressions"]),
    ]
    final_verdict, reason = verdict(attempt, evidence, profile)
    report = {
        "operational_status": "COMPLETED",
        "verdict": final_verdict,
        "reason": reason,
        "provider": "OpenRouter",
        "model": proposal["model"] if safe_model_id(proposal["model"]) else "withheld",
        "attempt": asdict(attempt),
        "issue": profile["issue"],
        "suspect": symbol,
        "approved_invocation": PYTHON_CHECK,
        "tests": [{"attempt_id": entry.attempt.id, "stage": entry.stage, **asdict(entry.result)}
                  for entry in evidence],
    }
    return report, diff.encode("utf-8")


def safe_model_id(model: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:.-]{0,159}", model) and "sk-or-" not in model.lower())


def validate_evaluation(report: dict, diff: bytes, *, job_id: str, generation: int, image_digest: str) -> None:
    """Recompute the admitted verdict from the pinned fixture and exact result bindings."""
    source, profile, snapshot = load_fixture()
    patched = validate_candidate(source, diff.decode("utf-8"))
    attempt = Attempt(**report["attempt"])
    if (attempt.job_id != job_id or attempt.lease_generation != generation
            or attempt.base_commit_sha != BASE_COMMIT or attempt.base_snapshot_sha256 != snapshot
            or attempt.diff_sha256 != sha256(diff) or attempt.image_digest != image_digest
            or attempt.baseline_source_sha256 != sha256(source) or attempt.patched_source_sha256 != sha256(patched)):
        raise ValueError("Evaluation provenance differs from the authorized fixture and lease")
    evidence = []
    for entry in report["tests"]:
        data = entry.copy()
        if data.pop("attempt_id") != attempt.id:
            raise ValueError("Test references a different patch attempt")
        evidence.append(Evidence(attempt, data.pop("stage"), CheckResult(**data)))
    if verdict(attempt, evidence, profile) != (report["verdict"], report["reason"]):
        raise ValueError("Published verdict differs from the independently evaluated result")


def repair(sandbox: DockerSandbox, output_root: Path) -> tuple[Path, str]:
    report, diff = evaluate_repair(sandbox)
    folder = output_root / report["attempt"]["id"]
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "candidate.patch").write_bytes(diff)
    (folder / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return folder, report["verdict"]
