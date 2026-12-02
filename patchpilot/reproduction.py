"""Fetch and verify evidence from the approved, offline Issue 2364 CI workflow."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from zipfile import BadZipFile, ZipFile

from .github import API_ORIGIN, GitHubError, RejectRedirect, SECRET_PATTERN


REPOSITORY = "totec448-spec/chat-on-steroids"
REPOSITORY_ID = 1342876750
ISSUE_NUMBER = 2364
ISSUE_URL = f"https://github.com/{REPOSITORY}/issues/{ISSUE_NUMBER}"
BASE_SHA = "7b1bfad61cb6c8a7ca173fc4af1ce9be221530ec"
SOURCE_BLOB = "2e39222638dedaa144c40c9c0badef7ec780dee5"
PROFILE = "issue-2364-ci-v1"
CONTROLLER = "Niladri13072004/PatchPilot"
CONTROLLER_ID = 1478965535
CI_BRANCH = "ci/issue-2364"
WORKFLOW = ".github/workflows/reproduce-issue-2364.yml"
CASE_EXPECTATIONS = (
    ("fresh idle", 0),
    ("stale idle", 0),
    ("no Bridge reply after timeout", 0),
    ("first Bridge pull failed before timeout", 0),
    ("fresh pending work", 1),
    ("fresh pending work during provider hold", 0),
)
SCENARIOS = tuple(name for name, _ in CASE_EXPECTATIONS)
EXPECTED = tuple(expected for _, expected in CASE_EXPECTATIONS)
MAX_ARCHIVE = 128 * 1024
MAX_REPORT = 256 * 1024
HEX_DIGEST = r"[a-f0-9]{64}"


class EvidenceBlocked(ValueError):
    """No conclusive, trusted execution evidence is available."""


@dataclass(frozen=True)
class ApprovedRun:
    run_id: int
    controller_sha: str

    def __post_init__(self):
        if (type(self.run_id) is not int or not 0 < self.run_id < 10**19
                or not isinstance(self.controller_sha, str)
                or not re.fullmatch(r"[0-9a-f]{40}", self.controller_sha)):
            raise ValueError("Invalid approved CI run")

    def policy(self):
        return {"test_profile": PROFILE, "run_id": self.run_id, "controller_sha": self.controller_sha}


def configured_run():
    run_id = os.environ.get("PATCHPILOT_2364_CI_RUN_ID", "")
    commit = os.environ.get("PATCHPILOT_2364_CONTROLLER_SHA", "")
    return ApprovedRun(int(run_id), commit) if run_id or commit else None


def matches_target(repository_id, repository, issue_number, issue_url, base_sha):
    return (repository_id, repository, issue_number, issue_url, base_sha) == (
        REPOSITORY_ID, REPOSITORY, ISSUE_NUMBER, ISSUE_URL, BASE_SHA)


def reproduction_report(target, cases, *, execution, logs):
    """Summarize trusted local observations. Sessions use GitHub-verified evidence."""
    complete = (
        (target.get("repository"), target.get("issue_number"), target.get("base_commit_sha"))
        == (REPOSITORY, ISSUE_NUMBER, BASE_SHA)
        and execution.get("isolated") is True and execution.get("network_disabled") is True
        and type(execution.get("exit_code")) is int and execution["exit_code"] == 0
        and isinstance(execution.get("image_digest"), str)
        and re.fullmatch(r"sha256:" + HEX_DIGEST, execution["image_digest"])
        and bool(execution.get("node_version"))
        and len(cases) == len(SCENARIOS)
        and all(isinstance(case, dict) and case.get("name") == name
                and type(case.get("clicks")) is int and case["clicks"] in (0, 1)
                for name, case in zip(SCENARIOS, cases))
    )
    verdict = "BLOCKED"
    if complete:
        verdict = "NOT_REPRODUCED" if tuple(case["clicks"] for case in cases) == EXPECTED else "REPRODUCED"
    return {**target, "verdict": verdict, "scenarios": cases, "execution": execution,
            "logs": SECRET_PATTERN.sub("[redacted]", logs[:64 * 1024])}


def _api(path, token, limit, *, url_only=False):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
               "User-Agent": "PatchPilot-Studio"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(API_ORIGIN + f"/repos/{CONTROLLER}/actions" + path, headers=headers)
    # Handle the single archive redirect explicitly, without forwarding credentials.
    if url_only:
        from urllib.request import HTTPRedirectHandler

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        try:
            with build_opener(NoRedirect()).open(request, timeout=8):
                raise EvidenceBlocked("ARTIFACT_REDIRECT_REQUIRED")
        except HTTPError as error:
            with error:
                if error.code != 302:
                    raise EvidenceBlocked("ARTIFACT_DOWNLOAD_UNAVAILABLE") from None
                return error.headers.get("Location", "")
    with build_opener(RejectRedirect()).open(request, timeout=8) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise EvidenceBlocked("GITHUB_EVIDENCE_TOO_LARGE")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise EvidenceBlocked("GITHUB_METADATA_INVALID")
    return value


def _archive(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443)
            or not host.endswith((".actions.githubusercontent.com", ".blob.core.windows.net"))):
        raise EvidenceBlocked("ARTIFACT_DOWNLOAD_ORIGIN_INVALID")
    with build_opener(RejectRedirect()).open(Request(url), timeout=8) as response:
        return response.read(MAX_ARCHIVE + 1)


def _digest(value):
    return isinstance(value, str) and bool(re.fullmatch(HEX_DIGEST, value))


def validate_archive(raw, digest, approved, attempt):
    if len(raw) > MAX_ARCHIVE or digest != "sha256:" + sha256(raw).hexdigest():
        raise EvidenceBlocked("ARTIFACT_DIGEST_OR_SIZE_INVALID")
    try:
        with ZipFile(BytesIO(raw)) as zipped:
            members = zipped.infolist()
            if (len(members) != 1 or members[0].filename != "report.json"
                    or members[0].file_size > MAX_REPORT):
                raise EvidenceBlocked("ARTIFACT_CONTENTS_INVALID")
            report = json.loads(zipped.read(members[0]))
    except (BadZipFile, RuntimeError, TypeError, UnicodeError, RecursionError) as error:
        raise EvidenceBlocked("ARTIFACT_CONTENTS_INVALID") from error
    if not isinstance(report, dict) or any(report.get(key) != value for key, value in {
        "repository": REPOSITORY, "issue_number": ISSUE_NUMBER, "base_commit_sha": BASE_SHA,
        "source_blob_sha": SOURCE_BLOB, "controller_sha": approved.controller_sha,
        "run_id": approved.run_id, "run_attempt": attempt,
    }.items()):
        raise EvidenceBlocked("EVIDENCE_TARGET_MISMATCH")
    env = report.get("environment")
    stdout, stderr = report.get("stdout"), report.get("stderr")
    if (not _digest(report.get("source_sha256")) or not _digest(report.get("harness_sha256"))
            or not isinstance(env, dict) or env.get("os") != "Linux" or env.get("architecture") != "x86_64"
            or not isinstance(env.get("kernel"), str) or len(env["kernel"]) > 100
            or not isinstance(env.get("image_id"), str) or not re.fullmatch(r"sha256:" + HEX_DIGEST, env["image_id"])
            or any(not isinstance(log, str) or len(log.encode("utf-8")) > 96 * 1024 for log in (stdout, stderr))
            or type(report.get("exit_code")) is not int):
        raise EvidenceBlocked("EXECUTION_METADATA_INVALID")
    execution = {key: report[key] for key in ("source_sha256", "source_blob_sha", "harness_sha256",
                 "controller_sha", "run_id", "run_attempt", "exit_code")}
    execution.update(artifact_digest=digest, environment={key: env[key] for key in (
        "os", "architecture", "kernel", "image_id")}, stdout=SECRET_PATTERN.sub("[redacted]", stdout),
        stderr=SECRET_PATTERN.sub("[redacted]", stderr))
    if report["exit_code"] != 0:
        return "BLOCKED", "HARNESS_EXITED_UNSUCCESSFULLY", execution
    try:
        harness = json.loads(stdout)
    except (ValueError, RecursionError):
        raise EvidenceBlocked("HARNESS_OUTPUT_INVALID") from None
    if (not isinstance(harness, dict) or harness.get("source_sha256") != report["source_sha256"]
            or not isinstance(harness.get("node"), str) or not re.fullmatch(r"v22\.\d+\.\d+", harness["node"])
            or not isinstance(harness.get("scenarios"), list) or len(harness["scenarios"]) != len(CASE_EXPECTATIONS)):
        raise EvidenceBlocked("HARNESS_OUTPUT_INVALID")
    actual = []
    for scenario, (name, expected) in zip(harness["scenarios"], CASE_EXPECTATIONS):
        if (not isinstance(scenario, dict) or scenario.get("name") != name
                or type(scenario.get("expected")) is not int or scenario["expected"] != expected
                or type(scenario.get("actual")) is not int or scenario["actual"] not in (0, 1)):
            raise EvidenceBlocked("HARNESS_SCENARIO_INVALID")
        actual.append(scenario["actual"])
    execution["scenarios"] = [{"name": name, "expected": expected, "actual": count}
                              for (name, expected), count in zip(CASE_EXPECTATIONS, actual)]
    execution["environment"]["node"] = harness["node"]
    # Reproduction requires the three excess clicks and all three controls.
    controls_match = all(actual[i] == EXPECTED[i] for i in (0, 4, 5))
    if controls_match and all(actual[i] > EXPECTED[i] for i in (1, 2, 3)):
        return "REPRODUCED", "ISSUE_2364_PATTERN_OBSERVED", execution
    if tuple(actual) == EXPECTED:
        return "NOT_REPRODUCED", "ALL_SCENARIOS_MATCH_EXPECTATIONS", execution
    return "BLOCKED", "INCONCLUSIVE_SCENARIO_RESULTS", execution


def collect(approved, check):
    token = os.environ.get("PATCHPILOT_ACTIONS_READ_TOKEN", "")
    try:
        run = _api(f"/runs/{approved.run_id}", token, MAX_REPORT)
        check()
        if (run.get("id") != approved.run_id or run.get("head_sha") != approved.controller_sha
                or run.get("head_branch") != CI_BRANCH or run.get("path") != WORKFLOW
                or run.get("event") not in {"push", "workflow_dispatch"}
                or (run.get("repository") or {}).get("id") != CONTROLLER_ID
                or (run.get("head_repository") or {}).get("id") != CONTROLLER_ID):
            raise EvidenceBlocked("CI_RUN_IDENTITY_INVALID")
        attempt = run.get("run_attempt")
        if run.get("status") != "completed" or run.get("conclusion") != "success" or type(attempt) is not int or attempt < 1:
            raise EvidenceBlocked("CI_RUN_NOT_SUCCESSFUL")
        artifacts = _api(f"/runs/{approved.run_id}/artifacts?per_page=10", token, MAX_REPORT)
        check()
        name = f"issue-2364-evidence-{attempt}"
        matches = [item for item in artifacts.get("artifacts", []) if item.get("name") == name]
        if len(matches) != 1:
            raise EvidenceBlocked("CI_ARTIFACT_MISSING_OR_AMBIGUOUS")
        artifact = matches[0]
        size, artifact_id = artifact.get("size_in_bytes"), artifact.get("id")
        if (artifact.get("expired") is not False or type(size) is not int or not 0 < size <= MAX_ARCHIVE
                or type(artifact_id) is not int or artifact_id <= 0):
            raise EvidenceBlocked("CI_ARTIFACT_INVALID")
        url = _api(f"/artifacts/{artifact_id}/zip", token, 0, url_only=True)
        raw = _archive(url)
        check()
        if len(raw) != size:
            raise EvidenceBlocked("CI_ARTIFACT_SIZE_MISMATCH")
        return validate_archive(raw, artifact.get("digest"), approved, attempt)
    except EvidenceBlocked as error:
        return "BLOCKED", str(error), None
    except (OSError, URLError, GitHubError, ValueError, TypeError, AttributeError, RecursionError):
        return "BLOCKED", "CI_EVIDENCE_UNAVAILABLE_OR_INVALID", None
