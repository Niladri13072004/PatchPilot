"""Publish verified curated repairs and inspect their GitHub review lifecycle."""

import base64
import difflib
from dataclasses import dataclass
from hashlib import sha1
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
            or (write and (result.get("permissions", {}).get("push") is not True
                           or result.get("allow_auto_merge") is not False))):
        raise PublicationError("Repository identity or write permission differs from policy")
    if branch_sha(client, policy, BASE) != policy.base_sha:
        raise PublicationError("The protected base moved")
    return result


def protection(client, policy, *, creating=False):
    protected = client.request(policy.api + "/branches/main/protection")
    reviews = protected.get("required_pull_request_reviews") or {}
    required_approvals = reviews.get("required_approving_review_count")
    checks = protected.get("required_status_checks") or {}
    if (checks.get("strict") is not True or
            not any(check.get("context") == CHECK and check.get("app_id") == CHECK_APP_ID
                    for check in checks.get("checks", []))
            or type(required_approvals) is not int or required_approvals < 1
            or reviews.get("dismiss_stale_reviews") is not True
            or reviews.get("require_last_push_approval") is not True
            or any((reviews.get("bypass_pull_request_allowances") or {}).values())
            or protected.get("enforce_admins", {}).get("enabled") is not True
            or protected.get("required_conversation_resolution", {}).get("enabled") is not True
            or protected.get("allow_force_pushes", {}).get("enabled") is not False):
        raise PublicationError("Required branch protection is missing")
    if creating:
        head = client.request(policy.api + "/branches/" + quote(HEAD, safe="") + "/protection")
        if (head.get("lock_branch", {}).get("enabled") is not True
                or head.get("enforce_admins", {}).get("enabled") is not True):
            raise PublicationError("Lock the verified candidate branch during PR creation")
    return required_approvals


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
        content = base64.b64decode("".join(value["content"].split()), validate=True)
        if len(content) != value["size"] or sha1(
                f"blob {len(content)}\0".encode("ascii") + content, usedforsecurity=False).hexdigest() != oid:
            raise PublicationError("GitHub blob bytes differ from the approved commit tree")
        return content.decode("utf-8")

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


def trusted_run(policy, workflow, run, run_id):
    workflow_id = workflow.get("id")
    return (type(workflow_id) is int and workflow_id > 0
            and workflow.get("path") == ".github/workflows/" + WORKFLOW
            and run.get("id") == run_id and run.get("workflow_id") == workflow_id
            and run.get("head_sha") == policy.base_sha
            and run.get("event") in {"workflow_dispatch", "pull_request_target"}
            and run.get("repository", {}).get("id") == policy.repository_id)


def read_verified(client, policy, head, run_id, patch):
    if type(run_id) is not int or run_id < 1:
        raise PublicationError("A GitHub verification run ID is required")
    api = policy.api + "/actions"
    workflow = client.request(api + "/workflows/" + WORKFLOW)
    run = client.request(api + f"/runs/{run_id}")
    if not trusted_run(policy, workflow, run, run_id) or run.get("conclusion") != "success":
        raise PublicationError("The trusted workflow did not verify this base")
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise PublicationError("The verification run attempt is invalid")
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
    check_id = envelope.get("check_id")
    if check_id is not None and (type(check_id) is not int or check_id < 1):
        raise PublicationError("The verification artifact has an invalid check receipt")
    # Actions may rewrite details_url to the custom check's own GitHub page.
    # The verified artifact, fetched from the trusted workflow, remains authoritative.
    if not any(check.get("name") == CHECK and check.get("head_sha") == head
               and check.get("conclusion") == "success" and check.get("external_id") == f"{run_id}:{attempt}"
               and (check_id is None or check.get("id") == check_id)
               and check.get("details_url") in {link, f"https://github.com/{policy.repository}/runs/{check.get('id')}"}
               and check.get("app", {}).get("id") == CHECK_APP_ID for check in checks):
        raise PublicationError("The trusted verification status is missing on this commit")
    return report, link + f"/artifacts/{item['id']}"


def pr_body(policy, head, report, artifact):
    attempt = report["attempt"]
    lines = "\n".join(f"- {item['stage']} / {item['check_id']}: {item['status']} (exit {item['exit_code']})"
                      for item in report["tests"])
    return f"""{policy.marker}
<!-- patchpilot-verified:{head} -->
## Issue and root cause

Refs #{policy.issue_number}. The carton count omits a partially filled carton. Integer floor division rounds down.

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


def managed_pr(client, policy, number):
    if type(number) is not int or number < 1:
        raise PublicationError("Invalid pull request number")
    pr = client.request(policy.api + f"/pulls/{number}")
    base, head = pr["base"], pr["head"]
    if (pr.get("number") != number or pr.get("state") != "open"
            or policy.marker not in (pr.get("body") or "")
            or (head["repo"]["id"], head["ref"]) != (policy.repository_id, HEAD)
            or (base["repo"]["id"], base["ref"], base["sha"]) != (policy.repository_id, BASE, policy.base_sha)):
        raise PublicationError("The PR is outside the protected publication lifecycle")
    return pr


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
        pr = managed_pr(client, policy, pulls[0]["number"])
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
    pr = managed_pr(client, policy, number)
    target = pr["head"]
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
        pending_body = (f"{policy.marker}\n## Revision awaiting verification\n\n"
                        f"Refs #{policy.issue_number}. Proposed head: `{head}`. "
                        "GitHub will require independent verification and a fresh review of this commit.")
        if pr["body"] != pending_body:
            client.request(policy.api + f"/pulls/{number}", "PATCH", {"body": pending_body})
        client.request(policy.api + "/git/refs/heads/" + quote(HEAD, safe="/"), "PATCH", {
            "sha":head, "force":False,
        })
    if branch_sha(client, policy, HEAD) != head:
        raise PublicationError("The branch moved before verification could be dispatched")
    # Prefer a check that the trusted verifier already started for this head.
    # A lost dispatch before check creation may still repeat the harmless CI run.
    for check in client.request(policy.api + f"/commits/{head}/check-runs?" +
                                urlencode({"check_name": CHECK, "filter": "latest"}))["check_runs"]:
        binding = re.fullmatch(r"([1-9][0-9]{0,19}):([1-9][0-9]{0,8})", check.get("external_id") or "")
        if (binding and check.get("name") == CHECK and check.get("head_sha") == head
                and check.get("app", {}).get("id") == CHECK_APP_ID
                and check.get("status") in {"queued", "in_progress", "completed"}
                and check.get("conclusion") in {None, "success"}):
            run_id, attempt = map(int, binding.groups())
            run = client.request(policy.api + f"/actions/runs/{run_id}")
            if (trusted_run(policy, metadata, run, run_id) and run.get("run_attempt") == attempt
                    and run.get("conclusion") in {None, "success"}):
                return {"number": number, "head_sha": head, "workflow_run_id": run_id}
    run = client.request(workflow + "/dispatches", "POST", {"ref":BASE, "inputs":{"head_sha":head}})
    return {"number":number, "head_sha":head, "workflow_run_id":(run or {}).get("workflow_run_id")}


def _review_rows(client, policy, number):
    rows = client.request(policy.api + f"/pulls/{number}/reviews?per_page=100")
    if len(rows) >= 100:
        raise PublicationError("The review response exceeded the bounded page")
    return rows


def reviews(client, policy, number):
    repository(client, policy)
    pr = managed_pr(client, policy, number)
    rows = _review_rows(client, policy, number)
    comments = client.request(policy.api + f"/pulls/{number}/comments?per_page=100")
    if len(comments) >= 100:
        raise PublicationError("The inline review response exceeded the bounded page")
    return {"head_sha":pr["head"]["sha"], "mergeable_state":pr["mergeable_state"],
            "reviews":[{"author":item["user"]["login"], "state":item["state"], "commit_sha":item["commit_id"],
                        "body":item["body"], "url":item["html_url"]} for item in rows],
            "inline_comments":[{"author":item["user"]["login"], "review_id":item["pull_request_review_id"],
                               "commit_sha":item["original_commit_id"], "path":item["path"],
                               "line":item.get("original_line"), "body":item["body"], "url":item["html_url"]}
                              for item in comments]}


def merge_readiness(client, policy, number, run_id):
    """Check the exact published revision. Merging remains a manual GitHub action."""
    repository(client, policy, write=True)
    required_approvals = protection(client, policy)
    pr = managed_pr(client, policy, number)
    head = pr["head"]["sha"]
    if branch_sha(client, policy, HEAD) != head:
        raise PublicationError("GitHub has not observed the current revision on this PR")
    report, artifact = read_verified(client, policy, head, run_id, candidate(client, policy, head))
    if pr["body"] != pr_body(policy, head, report, artifact):
        raise PublicationError("Publish the current verification evidence before reviewing merge readiness")
    latest = {}
    for review in _review_rows(client, policy, number):
        reviewer = review.get("user") or {}
        if (reviewer.get("type") != "User" or reviewer.get("id") == pr["user"]["id"]
                or review["state"] not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}):
            continue
        latest[reviewer["id"]] = review
    approvals = []
    changes = []
    for reviewer_id, review in latest.items():
        login = review["user"]["login"]
        permission = client.request(policy.api + "/collaborators/" + quote(login, safe="") + "/permission")
        if (permission.get("user", {}).get("id") != reviewer_id
                or permission.get("permission") not in {"write", "maintain", "admin"}):
            continue
        if review["state"] == "APPROVED" and review["commit_id"] == head:
            approvals.append(login)
        elif review["state"] == "CHANGES_REQUESTED":
            changes.append(login)
    current = managed_pr(client, policy, number)
    if (current["head"]["sha"] != head or current["body"] != pr["body"]
            or branch_sha(client, policy, HEAD) != head or branch_sha(client, policy, BASE) != policy.base_sha):
        raise PublicationError("GitHub PR evidence or branches changed during the approval check")
    ready = (len(approvals) >= required_approvals and not changes and current.get("draft") is False
             and current.get("mergeable_state") == "clean")
    return {"head_sha": head, "verified_run_id": run_id, "human_approvals": approvals,
            "requested_changes": changes, "ready_for_manual_merge": ready, "url": pr["html_url"]}
