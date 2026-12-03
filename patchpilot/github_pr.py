"""Publish verified curated repairs and inspect their GitHub review lifecycle."""

import base64
import difflib
from dataclasses import dataclass
from io import BytesIO
import json
import re
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from .fixture import canonical_json, load_fixture, sha256, validate_candidate
from .github import API_ORIGIN, REPO_PATH, SHA_PATTERN, RejectRedirect, clean_title
from .repair import validate_evaluation
from .reproduction import _archive

CHECK = "patchpilot/independent"
CHECK_APP_ID = 15368  # GitHub Actions
WORKFLOW = "patchpilot-pr-fixture.yml"
HEAD = "patchpilot/candidate"
BASE = "main"
MAX_REPORT = 128 * 1024


class PublicationError(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GitHubPRClient:
    def __init__(self, token):
        if not token or any(char.isspace() for char in token):
            raise PublicationError("A GitHub credential is required")
        self.token = token

    def request(self, path, method="GET", payload=None, *, redirect=False):
        if not path.startswith("/repos/") or "\\" in path:
            raise PublicationError("Invalid GitHub API route")
        request = Request(API_ORIGIN + path, method=method,
                          data=canonical_json(payload).encode() if payload is not None else None,
                          headers={"Authorization": f"Bearer {self.token}", "User-Agent": "PatchPilot-Studio",
                                   "Accept": "application/vnd.github+json", "Content-Type": "application/json",
                                   "X-GitHub-Api-Version": "2026-03-10"})
        try:
            with build_opener(_NoRedirect() if redirect else RejectRedirect()).open(request, timeout=15) as response:
                raw = response.read(1024 * 1024 + 1)
        except HTTPError as error:
            if redirect and error.code == 302 and error.headers.get("Location"):
                return error.headers["Location"]
            raise PublicationError(f"GitHub {method} returned HTTP {error.code}") from None
        if redirect or len(raw) > 1024 * 1024:
            raise PublicationError("Unexpected GitHub response")
        return json.loads(raw) if raw else None


@dataclass(frozen=True)
class PRPolicy:
    repository: str
    repository_id: int
    base_sha: str
    issue_number: int

    def __post_init__(self):
        if (not re.fullmatch(REPO_PATH, self.repository) or any(p in {".", ".."} for p in self.repository.split("/"))
                or type(self.repository_id) is not int or self.repository_id < 1
                or type(self.issue_number) is not int or self.issue_number < 1
                or not re.fullmatch(SHA_PATTERN, self.base_sha)):
            raise PublicationError("Invalid trusted repository policy")

    @property
    def api(self):
        return "/repos/" + self.repository

    @property
    def marker(self):
        return f"<!-- patchpilot:{self.repository_id}:{self.issue_number}:{HEAD} -->"


def branch_sha(client, policy, branch):
    value = client.request(policy.api + "/git/ref/heads/" + quote(branch, safe="/"))
    sha = value.get("object", {}).get("sha", "")
    if value.get("ref") != "refs/heads/" + branch or not re.fullmatch(SHA_PATTERN, sha):
        raise PublicationError("GitHub returned an unexpected branch")
    return sha


def repository(client, policy, *, write=False):
    result = client.request(policy.api)
    if ((result.get("id"), result.get("full_name"), result.get("default_branch")) !=
            (policy.repository_id, policy.repository, BASE)
            or result.get("archived") is not False
            or (write and result.get("permissions", {}).get("push") is not True)):
        raise PublicationError("Repository identity or write permission differs from policy")
    if branch_sha(client, policy, BASE) != policy.base_sha:
        raise PublicationError("The protected base moved")
    return result


def protection(client, policy, *, creating=False):
    protected = client.request(policy.api + "/branches/main/protection")
    reviews = protected.get("required_pull_request_reviews") or {}
    checks = protected.get("required_status_checks") or {}
    if (checks.get("strict") is not True or
            not any(check.get("context") == CHECK and check.get("app_id") == CHECK_APP_ID
                    for check in checks.get("checks", []))
            or reviews.get("required_approving_review_count", 0) < 1
            or reviews.get("dismiss_stale_reviews") is not True
            or reviews.get("require_last_push_approval") is not True
            or protected.get("enforce_admins", {}).get("enabled") is not True
            or protected.get("required_conversation_resolution", {}).get("enabled") is not True
            or protected.get("allow_force_pushes", {}).get("enabled") is not False):
        raise PublicationError("Required branch protection is missing")
    if creating:
        head = client.request(policy.api + "/branches/" + quote(HEAD, safe="") + "/protection")
        if (head.get("lock_branch", {}).get("enabled") is not True
                or head.get("enforce_admins", {}).get("enabled") is not True):
            raise PublicationError("Lock the verified candidate branch during PR creation")


def candidate(client, policy, head):
    """Bind GitHub commits to the approved fixture files before passing bytes to Docker."""
    if not re.fullmatch(SHA_PATTERN, head) or head == policy.base_sha:
        raise PublicationError("The candidate SHA is invalid")
    comparison = client.request(policy.api + f"/compare/{policy.base_sha}...{head}")
    files = comparison.get("files", [])
    if (comparison.get("status") != "ahead" or comparison.get("merge_base_commit", {}).get("sha") != policy.base_sha
            or len(files) != 1 or files[0].get("filename") != "cartons.py" or files[0].get("status") != "modified"):
        raise PublicationError("The candidate differs from the authorized source boundary")

    def tree(sha):
        commit = client.request(policy.api + f"/git/commits/{sha}")
        if commit.get("sha") != sha or not re.fullmatch(SHA_PATTERN, commit.get("tree", {}).get("sha", "")):
            raise PublicationError("Unexpected Git commit")
        root = commit["tree"]["sha"]
        result = client.request(policy.api + f"/git/trees/{root}?recursive=1")
        if result.get("sha") != root or result.get("truncated") is not False:
            raise PublicationError("Incomplete Git tree")
        return {item["path"]: (item["mode"], item["type"], item["sha"])
                for item in result["tree"] if item["type"] != "tree"}

    before, after = tree(policy.base_sha), tree(head)
    if set(before) != set(after) or any(before[p] != after[p] for p in before if p != "cartons.py"):
        raise PublicationError("Candidate includes unintended changes")

    def blob(entry):
        mode, kind, oid = entry
        if mode != "100644" or kind != "blob" or not re.fullmatch(SHA_PATTERN, oid):
            raise PublicationError("Expected a tracked regular file")
        value = client.request(policy.api + "/git/blobs/" + oid)
        if value.get("sha") != oid or value.get("encoding") != "base64" or not (0 < value.get("size", 0) <= 4096):
            raise PublicationError("Unexpected Git blob")
        return base64.b64decode("".join(value["content"].split()), validate=True).decode("utf-8")

    source, profile, _ = load_fixture()
    if blob(before["cartons.py"]) != source or json.loads(blob(before["checks.json"])) != profile:
        raise PublicationError("The GitHub base does not match the approved fixture")
    updated = blob(after["cartons.py"])
    patch = "".join(difflib.unified_diff(source.splitlines(keepends=True), updated.splitlines(keepends=True),
                                        "a/cartons.py", "b/cartons.py"))
    if validate_candidate(source, patch) != updated:
        raise PublicationError("The candidate bytes are outside the patch policy")
    return patch.encode()


def run_binding(policy, head):
    return sha256(canonical_json({"repository_id": policy.repository_id, "base": policy.base_sha,
                                  "candidate": head}))[:32]


def read_verified(client, policy, head, run_id, patch):
    if type(run_id) is not int or run_id < 1:
        raise PublicationError("A GitHub verification run ID is required")
    api = policy.api + "/actions"
    workflow = client.request(api + "/workflows/" + WORKFLOW)
    run = client.request(api + f"/runs/{run_id}")
    if (run.get("id") != run_id or run.get("workflow_id") != workflow.get("id")
            or workflow.get("path") != ".github/workflows/" + WORKFLOW
            or run.get("head_sha") != policy.base_sha or run.get("event") not in {"workflow_dispatch", "pull_request_target"}
            or run.get("conclusion") != "success" or run.get("repository", {}).get("id") != policy.repository_id):
        raise PublicationError("The trusted workflow did not verify this base")
    attempt = run.get("run_attempt")
    data = client.request(api + f"/runs/{run_id}/artifacts?per_page=100")
    reports = [item for item in data["artifacts"] if item["name"] == f"patchpilot-verification-{attempt}"]
    if len(reports) != 1 or reports[0]["expired"] or reports[0]["size_in_bytes"] > MAX_REPORT:
        raise PublicationError("The verification artifact is missing or expired")
    item = reports[0]
    raw = _archive(client.request(api + f"/artifacts/{item['id']}/zip", redirect=True))
    if item.get("digest") != "sha256:" + sha256(raw):
        raise PublicationError("The verification artifact digest differs")
    with ZipFile(BytesIO(raw)) as archive:
        if archive.namelist() != ["verification.json"] or archive.getinfo("verification.json").file_size > MAX_REPORT:
            raise PublicationError("Unexpected verification artifact contents")
        envelope = json.loads(archive.read("verification.json"))
    report = envelope["report"]
    if (envelope.get("repository_id"), envelope.get("base_sha"), envelope.get("head_sha"),
            envelope.get("run_id"), envelope.get("run_attempt"), envelope.get("patch_sha256"),
            report.get("verdict")) != (policy.repository_id, policy.base_sha, head, run_id, attempt,
                                       sha256(patch), "VERIFIED"):
        raise PublicationError("Verification does not match the exact current candidate")
    validate_evaluation(report, patch, job_id=run_binding(policy, head), generation=1,
                        image_digest=report["attempt"]["image_digest"])
    query = urlencode({"check_name": CHECK, "filter": "latest"})
    checks = client.request(policy.api + f"/commits/{head}/check-runs?" + query)["check_runs"]
    link = f"https://github.com/{policy.repository}/actions/runs/{run_id}"
    if not any(check.get("name") == CHECK and check.get("head_sha") == head
               and check.get("conclusion") == "success" and check.get("external_id") == f"{run_id}:{attempt}"
               and check.get("app", {}).get("id") == CHECK_APP_ID for check in checks):
        raise PublicationError("The trusted verification status is missing on this commit")
    return report, link + f"/artifacts/{item['id']}"


def pr_body(policy, head, report, artifact):
    attempt = report["attempt"]
    lines = "\n".join(f"- {item['stage']} / {item['check_id']}: {item['status']} (exit {item['exit_code']})"
                      for item in report["tests"])
    return f"""{policy.marker}
## Issue and root cause

Refs #{policy.issue_number}. Integer floor division drops a partially filled carton.

## Patch

Updates the approved arithmetic return in `cartons.py`.

## Independent verification

**VERIFIED for `{head}`**. Baseline reproduced the defect. The patched reproducer and regressions passed.

{lines}

- [Exact GitHub commit](https://github.com/{policy.repository}/commit/{head})
- GitHub base `{policy.base_sha}`
- Sandbox fixture base `{attempt['base_commit_sha']}`
- Candidate SHA-256 `{attempt['diff_sha256']}`
- Applied diff SHA-256 `{attempt['expected_applied_diff_sha256']}`
- Sandbox image `{attempt['image_id']}`
- [Verification evidence]({artifact})
"""


def publish(client, policy, run_id):
    repository(client, policy, write=True)
    protection(client, policy)
    head = branch_sha(client, policy, HEAD)
    listing = policy.api + "/pulls?" + urlencode({"state":"all", "base":BASE,
                                                  "head":policy.repository.split("/")[0] + ":" + HEAD})
    pulls = client.request(listing)
    if len(pulls) > 1 or (pulls and (pulls[0]["state"] != "open" or policy.marker not in (pulls[0]["body"] or ""))):
        raise PublicationError("This branch already has a PR outside this publication lifecycle")
    if not pulls:
        protection(client, policy, creating=True)
    patch = candidate(client, policy, head)
    report, artifact = read_verified(client, policy, head, run_id, patch)
    issue = client.request(policy.api + f"/issues/{policy.issue_number}")
    if issue.get("number") != policy.issue_number or issue.get("state") != "open" or "pull_request" in issue:
        raise PublicationError("The authorized issue is unavailable")
    body = pr_body(policy, head, report, artifact)
    repository(client, policy, write=True)
    protection(client, policy, creating=not pulls)
    if branch_sha(client, policy, HEAD) != head:
        raise PublicationError("The candidate moved during verification")
    if pulls:
        pr = pulls[0]
        if pr.get("head", {}).get("sha") != head:
            raise PublicationError("GitHub has not observed the verified head on this PR")
        if pr["body"] != body:
            pr = client.request(policy.api + f"/pulls/{pr['number']}", "PATCH", {"body":body})
    else:
        try:
            pr = client.request(policy.api + "/pulls", "POST", {
                "title": "Fix: " + clean_title(issue["title"])[:150], "base":BASE, "head":HEAD, "body":body,
            })
        except PublicationError:
            # An overlapping publication may already have created the same managed PR.
            existing = client.request(listing)
            if len(existing) != 1 or existing[0].get("state") != "open" or existing[0].get("body") != body:
                raise
            pr = existing[0]
    if (pr.get("head", {}).get("sha") != head or pr.get("base", {}).get("repo", {}).get("id") != policy.repository_id):
        raise PublicationError("GitHub returned a PR for different Git references")
    return pr


def revise(client, policy, number, head):
    """Fast-forward the managed head and dispatch verification from the protected base."""
    repository(client, policy, write=True)
    protection(client, policy)
    pr = client.request(policy.api + f"/pulls/{number}")
    target = pr.get("head", {})
    base = pr.get("base", {})
    if (pr.get("state") != "open" or policy.marker not in (pr.get("body") or "")
            or (target.get("ref"), target.get("repo", {}).get("id")) != (HEAD, policy.repository_id)
            or (base.get("ref"), base.get("repo", {}).get("id"), base.get("sha")) !=
            (BASE, policy.repository_id, policy.base_sha)):
        raise PublicationError("The revision must belong to the open managed PR")
    current = branch_sha(client, policy, HEAD)
    if target.get("sha") != current:
        raise PublicationError("GitHub has not observed the current PR head")
    candidate(client, policy, head)
    workflow = policy.api + "/actions/workflows/" + WORKFLOW
    metadata = client.request(workflow)
    if metadata.get("state") != "active" or metadata.get("path") != ".github/workflows/" + WORKFLOW:
        raise PublicationError("The trusted verification workflow is unavailable")
    if head != current:
        commit = client.request(policy.api + f"/git/commits/{head}")
        if commit.get("sha") != head or [parent["sha"] for parent in commit["parents"]] != [current]:
            raise PublicationError("A revision must build directly on the current managed head")
        client.request(policy.api + "/git/refs/heads/" + quote(HEAD, safe="/"), "PATCH", {
            "sha":head, "force":False,
        })
    if branch_sha(client, policy, HEAD) != head:
        raise PublicationError("The branch moved before verification could be dispatched")
    # Retrying after a lost dispatch response never changes the branch again.
    run = client.request(workflow + "/dispatches", "POST", {"ref":BASE, "inputs":{"head_sha":head}})
    return {"number":number, "head_sha":head, "workflow_run_id":(run or {}).get("workflow_run_id")}


def reviews(client, policy, number):
    repository(client, policy)
    pr = client.request(policy.api + f"/pulls/{number}")
    if policy.marker not in (pr.get("body") or "") or pr.get("head", {}).get("ref") != HEAD:
        raise PublicationError("The PR is outside this publication lifecycle")
    rows = client.request(policy.api + f"/pulls/{number}/reviews?per_page=100")
    if len(rows) >= 100:
        raise PublicationError("The review response exceeded the bounded page")
    return {"head_sha":pr["head"]["sha"], "mergeable_state":pr["mergeable_state"],
            "reviews":[{"author":item["user"]["login"], "state":item["state"], "commit_sha":item["commit_id"],
                        "body":item["body"], "url":item["html_url"]} for item in rows]}
