"""Run the real local repair API, download its patch, and replay its checks offline."""

import argparse
import json
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from patchpilot.fixture import expected_git_diff, sha256, validate_candidate
from patchpilot.fixture_git import load_revision
from patchpilot.openrouter import setting
from patchpilot.repair import proof_hash
from patchpilot.sandbox import DockerSandbox


API = "http://127.0.0.1:8000/api/v1"


def request(path: str, *, method: str = "GET", payload: dict | None = None):
    headers = {}
    if payload is not None:
        headers = {"Content-Type": "application/json", "Idempotency-Key": uuid4().hex}
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    return urlopen(Request(API + path, data=data, headers=headers, method=method), timeout=20)


def read(path: str, **kwargs) -> dict:
    with request(path, **kwargs) as response:
        return json.load(response)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--authorize-openrouter", action="store_true",
                        help="allow one repair request using the worker's configured OpenRouter setup")
    action.add_argument("--replay-session", type=UUID, help="replay an existing session without another model request")
    parser.add_argument("--output", type=Path, default=Path(".patchpilot/api-acceptance"))
    args = parser.parse_args()

    if args.replay_session:
        receipt = read(f"/repairs/{args.replay_session}")
    else:
        selected = read("/local-fixture-preflight", method="POST")
        receipt = read("/repairs", method="POST", payload={
            "preflight_id": selected["preflight_id"], "confirmed_base_commit_sha": selected["base_commit_sha"],
            "authorize_execution": True,
        })
        print(f"Queued live fixture session {receipt['session_id']}", flush=True)
    session_id = receipt["session_id"]
    target = receipt["target"]
    path = f"/repairs/{session_id}"
    scope = "?" + urlencode({"target_id": target["target_id"]})
    deadline = monotonic() + 9 * 60
    while True:
        saved = read(path + scope)
        if saved["status"] in {"COMPLETED", "ERRORED", "CANCELLED"}:
            break
        require(monotonic() < deadline, "The live fixture did not return a terminal result in time")
        sleep(1)
    if saved.get("verdict") != "VERIFIED" or saved["status"] != "COMPLETED":
        reason = (saved.get("report") or {}).get("provider_outcome") or saved.get("reason")
        raise SystemExit(f"{session_id}: {saved['status']} / {saved.get('verdict')} / {reason}")

    evidence = read(path + "/tests" + scope)
    manifest, tests = evidence["verification"], evidence["tests"]
    require(manifest["session_id"] == session_id and all(manifest[key] == value for key, value in target.items()),
            "Verification manifest does not belong to this session and target")
    require(manifest["computed_verdict"] == "VERIFIED" and all(manifest["integrity_checks"].values()),
            "Verification integrity evidence is incomplete")
    require(saved["report"]["provider"] == "OpenRouter" and bool(saved["report"].get("provider_response_id")),
            "Live provider response identity is missing")
    with request(path + f"/artifacts/{manifest['patch_attempt_id']}" + scope) as response:
        candidate = response.read(4097)
        require(response.headers["X-PatchPilot-Verification-Id"] == manifest["verification_record_id"],
                "Artifact response references a different verification")
        require(response.headers["X-PatchPilot-Diff-SHA256"] == sha256(candidate), "Artifact header hash mismatch")
    require(sha256(candidate) == manifest["candidate_diff_sha256"], "Downloaded patch hash mismatch")

    revision = load_revision()
    diff = candidate.decode("utf-8")
    changed = validate_candidate(revision.source, diff)
    applied_sha = sha256(expected_git_diff(revision.source, changed))
    sandbox = DockerSandbox(setting("PATCHPILOT_SANDBOX_IMAGE"))
    require((revision.commit_sha, applied_sha, sandbox.image_digest, sandbox.image_id) == (
        manifest["base_commit_sha"], manifest["applied_diff_sha256"], manifest["sandbox_image_digest"],
        manifest["sandbox_image_id"]), "The independent runtime or applied patch differs from the manifest")

    profile = revision.profile
    reproducer = profile["reproducer"]
    require((proof_hash(reproducer), proof_hash(profile["regressions"])) == (
        manifest["reproducer_sha256"], manifest["regression_profile_sha256"]), "Approved check profile hashes differ")
    checks = [("BASELINE", reproducer, reproducer["baseline_observed"], 1),
              ("POST_PATCH", reproducer, reproducer["expected"], 0),
              *(("REGRESSION", check, check["expected"], 0) for check in profile["regressions"])]
    require(len(tests) == len(manifest["runs"]) == len(checks), "Unexpected test-run count")
    run_ids = [test["run_id"] for test in tests]
    require(len(set(run_ids)) == len(checks) and run_ids == [manifest["baseline_test_run_id"],
            manifest["post_patch_test_run_id"], *manifest["regression_test_run_ids"]], "Wrong test-run references")
    for (stage, check, observed, exit_code), saved_test, run in zip(checks, tests, manifest["runs"]):
        baseline = stage == "BASELINE"
        require(saved_test["attempt_id"] == manifest["patch_attempt_id"], "Test run belongs to another attempt")
        require((saved_test["stage"], saved_test["check_id"], saved_test["observed"], saved_test["exit_code"]) == (
            stage, check["id"], observed, exit_code), "The saved test result differs from the expected outcome")
        require((run["run_id"], run["stdout_sha256"], run["stderr_sha256"]) == (
            saved_test["run_id"], sha256(saved_test["stdout"]), sha256(saved_test["stderr"])), "Run output hash mismatch")
        repeated = sandbox.check(revision, check, execution_binding=saved_test["execution_binding"],
                                 candidate=None if baseline else diff, patched_source=None if baseline else changed)
        require((repeated.exit_code, repeated.observed, repeated.applied_diff_sha256) == (
            exit_code, observed, None if baseline else applied_sha), "Independent offline replay disagreed")
        print(f"{stage} {check['id']}: exit {exit_code}, observed {observed}", flush=True)

    folder = args.output / session_id
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "candidate.patch").write_bytes(candidate)
    (folder / "report.json").write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
    print(f"Verified live candidate with independent replay. Evidence saved to {folder}")


if __name__ == "__main__":
    main()
