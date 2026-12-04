"""Evaluate an OpenRouter candidate using evidence from the approved fixture."""

from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import re
from typing import Callable
from uuid import uuid4

from .fixture import TARGET, canonical_json, expected_git_diff, load_fixture, sha256, target_symbol, validate_candidate
from .fixture_git import BASE_COMMIT, load_revision
from .fixture_harness import APPLY_COMMANDS, CHECKOUT_COMMANDS, HARNESS
from .openrouter import propose
from .sandbox import (
    CHECK_TIMEOUT, CheckResult, CleanedSandboxError, DockerSandbox, ISOLATION_FLAGS, PYTHON_CHECK, SandboxError,
)
from .test_selection import select_tests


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
    expected_applied_diff_sha256: str
    job_id: str | None = None
    lease_generation: int | None = None


@dataclass(frozen=True)
class Evidence:
    attempt: Attempt
    stage: str
    result: CheckResult


def proof_hash(checks: object) -> str:
    return sha256(canonical_json({
        "harness": HARNESS, "checkout": CHECKOUT_COMMANDS, "apply": APPLY_COMMANDS,
        "invocation": PYTHON_CHECK, "isolation": ISOLATION_FLAGS, "timeout": CHECK_TIMEOUT, "checks": checks,
    }))


def check_binding(attempt: Attempt, stage: str, check: dict, *, independent=False) -> str:
    identity = asdict(attempt)
    if stage == "BASELINE" and not independent:
        # Reserve the run identity before the model sees the baseline. A candidate
        # cannot yet exist, but all other inputs to the baseline are already fixed.
        identity.pop("diff_sha256")
        identity.pop("patched_source_sha256")
        identity.pop("expected_applied_diff_sha256")
    data = {"inputs": identity, "stage": stage, "check": check}
    if independent:
        data["purpose"] = "independent-v1"
    return sha256(canonical_json(data))


def verdict(attempt: Attempt, evidence: list[Evidence], profile: dict, *, independent=False) -> tuple[str, str]:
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
    run_ids = set()
    for entry, (stage, check, source_hash) in zip(evidence, expected):
        result = entry.result
        applied = None if stage == "BASELINE" else attempt.expected_applied_diff_sha256
        if (entry.attempt != attempt or entry.stage != stage or result.check_id != check["id"]
                or result.image_digest != attempt.image_digest or result.image_id != attempt.image_id
                or not re.fullmatch(r"[0-9a-f]{32}", result.run_id)
                or result.run_id in run_ids
                or result.execution_binding != check_binding(attempt, stage, check, independent=independent)):
            return "UNVERIFIED", "PROVENANCE_MISMATCH"
        run_ids.add(result.run_id)
        if independent and result.status in {"INCONCLUSIVE", "PATCH_REJECTED"}:
            if (result.observed is not None or result.source_sha256 or result.checkout_sha
                    or result.applied_diff_sha256 is not None or result.duration_ms < 0
                    or len(result.stdout) > 512 or len(result.stderr) > 512
                    or (result.status == "PATCH_REJECTED" and (stage == "BASELINE" or result.exit_code != 40))):
                return "UNVERIFIED", "INCONSISTENT_TEST_RESULT"
            continue
        if (result.source_sha256 != source_hash or result.checkout_sha != attempt.base_commit_sha
                or result.applied_diff_sha256 != applied):
            return "UNVERIFIED", "PROVENANCE_MISMATCH"
        try:
            output = json.loads(result.stdout)
        except (ValueError, TypeError):
            return "UNVERIFIED", "INCONSISTENT_TEST_RESULT"
        if (len(result.stdout) > 512 or result.stderr or result.duration_ms < 0 or output != {
            "observed": result.observed, "commit": result.checkout_sha, "source_sha256": source_hash,
            "applied_diff_sha256": applied,
        } or type(output["observed"]) is not type(result.observed)
                or (result.observed is not None and type(result.observed) is not int)):
            return "UNVERIFIED", "INCONSISTENT_TEST_RESULT"
        if result.status in {"PASSED", "FAILED"}:
            passed = result.exit_code == 0 and result.observed == check["expected"]
            failed = result.exit_code == 1 and result.observed != check["expected"]
            if not (passed if result.status == "PASSED" else failed):
                return "UNVERIFIED", "INCONSISTENT_TEST_RESULT"
    if independent and any(entry.result.status == "PATCH_REJECTED" for entry in evidence[1:]):
        return "FAILED", "PATCH_APPLICATION_REJECTED"
    if any(entry.result.status == "FAILED" for entry in evidence[1:]):
        return "FAILED", "REQUIRED_CHECK_FAILED"
    if any(entry.result.status != "PASSED" for entry in evidence[1:]):
        return ("INCONCLUSIVE" if independent else "UNVERIFIED"), "REQUIRED_CHECK_INCOMPLETE"
    baseline = evidence[0].result
    if baseline.status == "FAILED" and baseline.observed == reproducer["baseline_observed"]:
        return "VERIFIED", "ISSUE_REPRODUCED_AND_FIXED"
    if baseline.status == "PASSED" and not independent:
        return "VALIDATED", "CHECKS_PASSED_WITHOUT_BASELINE_REPRODUCTION"
    return ("INCONCLUSIVE" if independent else "UNVERIFIED"), "BASELINE_INCONCLUSIVE"


def fixture_test_plan(profile):
    checks = [profile["reproducer"], *profile["regressions"]]
    # The pinned fixture declares its cases in checks.json and edits only one source file.
    catalog = {"files": [{"path": TARGET}, {"path": "checks.json"}]}
    cases = [{"id": check["id"], "path": "checks.json", "covers": [TARGET], "required": True} for check in checks]
    return select_tests(catalog, [], [TARGET], cases)


def independent_fixture_evidence(sandbox, revision, attempt, candidate):
    if sha256(candidate) != attempt.diff_sha256 or revision.commit_sha != attempt.base_commit_sha:
        raise ValueError("Independent verification requires the exact frozen candidate and base")
    diff = candidate.decode("utf-8")
    patched = validate_candidate(revision.source, diff)
    profile = revision.profile
    plan = fixture_test_plan(profile)
    checks = {check["id"]: check for check in [profile["reproducer"], *profile["regressions"]]}
    reproducer = checks[plan["selected"][0]["id"]]
    stages = [("BASELINE", reproducer), ("POST_PATCH", reproducer)]
    stages.extend(("REGRESSION", checks[item["id"]]) for item in plan["selected"][1:])
    evidence = []
    for stage, check in stages:
        inputs = {} if stage == "BASELINE" else {"candidate": diff, "patched_source": patched}
        binding = check_binding(attempt, stage, check, independent=True)
        try:
            result = sandbox.check(revision, check, execution_binding=binding, **inputs)
        except CleanedSandboxError as error:
            result = CheckResult(
                check["id"], "INCONCLUSIVE", None, "", sandbox.image_digest, sandbox.image_id,
                None, error.duration_ms, binding, error.run_id, "", None, "", str(error)[:512],
            )
        evidence.append(Evidence(attempt, stage, result))
    return plan, evidence


def evaluate_repair(
    sandbox: DockerSandbox, stage: Callable[[str], None] = lambda name: None,
    *, job_id: str | None = None, lease_generation: int | None = None,
    attempt_id: str | None = None,
    on_attempt: Callable[[Attempt, bytes], None] = lambda attempt, diff: None,
    read_attempt: Callable[[Attempt], bytes] | None = None,
    existing_candidate: str | None = None,
) -> tuple[dict, bytes]:
    revision = load_revision()
    source, profile = revision.source, revision.profile
    symbol = target_symbol(source)
    reproducer = profile["reproducer"]
    baseline_plan = Attempt(
        attempt_id or uuid4().hex, revision.commit_sha, revision.snapshot_sha256, "", proof_hash(reproducer),
        proof_hash(profile["regressions"]), sandbox.image_digest, sandbox.image_id, sha256(source), "", "",
        job_id, lease_generation,
    )
    stage("BASELINE")
    baseline = sandbox.check(revision, reproducer, execution_binding=check_binding(baseline_plan, "BASELINE", reproducer))
    if baseline.status not in {"PASSED", "FAILED"}:
        raise SandboxError("The discovery baseline did not produce a valid observation")
    stage("PROPOSING_PATCH")
    proposal = {"unified_diff": existing_candidate, "model": "retained-candidate"} if existing_candidate is not None else propose({
        "issue": profile["issue"],
        "suspect": symbol,
        "source_excerpt": source,
        "baseline_observation": {
            "expected": reproducer["expected"],
            "observed": baseline.observed,
        },
    })
    diff = proposal["unified_diff"]
    candidate = diff.encode("utf-8")
    patched = validate_candidate(source, diff)
    attempt = replace(baseline_plan, diff_sha256=sha256(candidate), patched_source_sha256=sha256(patched),
                      expected_applied_diff_sha256=sha256(expected_git_diff(source, patched)))
    on_attempt(attempt, candidate)
    stage("VERIFYING_PATCH")
    frozen = read_attempt(attempt) if read_attempt is not None else candidate
    plan, evidence = independent_fixture_evidence(sandbox, revision, attempt, frozen)
    if any(entry.result.run_id == baseline.run_id for entry in evidence):
        raise ValueError("Independent verification reused the discovery run")
    final_verdict, reason = verdict(attempt, evidence, profile, independent=True)
    report = {
        "operational_status": "COMPLETED",
        "verdict": final_verdict,
        "reason": reason,
        "provider": "OpenRouter" if existing_candidate is None else "retained",
        "model": proposal["model"] if safe_model_id(proposal["model"]) else "withheld",
        "provider_response_id": proposal.get("provider_response_id"),
        "attempt": asdict(attempt),
        "issue": profile["issue"],
        "suspect": symbol,
        "approved_invocation": PYTHON_CHECK,
        "verification_mode": "independent-v1",
        "discovery_run_id": baseline.run_id,
        "test_plan": plan,
        "diff_format": "raw-candidate; applied diff uses Git full-index headers and three context lines",
        "tests": [{"attempt_id": entry.attempt.id, "stage": entry.stage, **asdict(entry.result)}
                  for entry in evidence],
    }
    return report, candidate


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
            or attempt.baseline_source_sha256 != sha256(source) or attempt.patched_source_sha256 != sha256(patched)
            or attempt.expected_applied_diff_sha256 != sha256(expected_git_diff(source, patched))):
        raise ValueError("Evaluation provenance differs from the authorized fixture and lease")
    evidence = []
    for entry in report["tests"]:
        data = entry.copy()
        if data.pop("attempt_id") != attempt.id:
            raise ValueError("Test references a different patch attempt")
        evidence.append(Evidence(attempt, data.pop("stage"), CheckResult(**data)))
    if (report.get("verification_mode") != "independent-v1" or report.get("test_plan") != fixture_test_plan(profile)
            or not re.fullmatch(r"[0-9a-f]{32}", report.get("discovery_run_id", ""))
            or any(item.result.run_id == report["discovery_run_id"] for item in evidence)):
        raise ValueError("A complete independent run and its approved test plan are required")
    actual = verdict(attempt, evidence, profile, independent=True)
    if actual[1] in {"MISSING_OR_MISMATCHED_EVIDENCE", "PROVENANCE_MISMATCH", "INCONSISTENT_TEST_RESULT"}:
        raise ValueError("Publishing requires complete, consistent test-run observations")
    if actual != (report["verdict"], report["reason"]):
        raise ValueError("Published verdict differs from the independently evaluated result")


def repair(sandbox: DockerSandbox, output_root: Path) -> tuple[Path, str]:
    def save_candidate(attempt: Attempt, diff: bytes) -> None:
        folder = output_root / attempt.id
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "candidate.patch").write_bytes(diff)

    report, _ = evaluate_repair(sandbox, on_attempt=save_candidate,
                                read_attempt=lambda attempt: (output_root / attempt.id / "candidate.patch").read_bytes())
    folder = output_root / report["attempt"]["id"]
    (folder / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return folder, report["verdict"]
