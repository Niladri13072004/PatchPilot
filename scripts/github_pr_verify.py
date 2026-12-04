"""Trusted entry point for the GitHub PR fixture verifier workflow."""

import json
import os
from pathlib import Path
from re import fullmatch

from patchpilot.fixture import sha256
from patchpilot.github_pr import CHECK, HEAD, GitHubPRClient, PRPolicy, PublicationError, branch_sha, candidate, repository, run_binding
from patchpilot.repair import evaluate_repair
from patchpilot.sandbox import DockerSandbox


def main():
    env = os.environ
    token = env["GITHUB_TOKEN"]
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    config = json.loads(Path(env["PATCHPILOT_PR_POLICY"]).read_text(encoding="utf-8"))
    policy = PRPolicy(**config, base_sha=env["GITHUB_SHA"])
    run_id, run_attempt = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_RUN_ATTEMPT"])
    client = GitHubPRClient(token)
    repository(client, policy)
    if env["GITHUB_EVENT_NAME"] == "pull_request_target":
        pr = event["pull_request"]
        if (pr["base"]["repo"]["id"], pr["base"]["ref"], pr["base"]["sha"], pr["head"]["repo"]["id"],
                pr["head"]["ref"]) != (policy.repository_id, "main", policy.base_sha, policy.repository_id, HEAD):
            raise PublicationError("Unapproved pull request target")
        head = pr["head"]["sha"]
    elif env["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        head = event["inputs"]["head_sha"]
        if branch_sha(client, policy, HEAD) != head:
            raise PublicationError("The requested candidate is no longer on the approved branch")
    else:
        raise PublicationError("Unapproved GitHub event")
    if not fullmatch("[0-9a-f]{40}", head):
        raise PublicationError("Invalid candidate SHA")
    if env.get("PATCHPILOT_PR_FINISH") == "1":
        receipt = json.loads(Path("verification-check.json").read_text(encoding="utf-8"))
        if receipt["head"] != head:
            raise PublicationError("Check receipt does not match the verified head")
        success = env.get("PATCHPILOT_PR_SUCCESS") == "true"
        client.request(policy.api + f"/check-runs/{int(receipt['id'])}", "PATCH", {
            "status":"completed", "conclusion":"success" if success else "failure",
            "output":{"title":"Independent patch verification",
                      "summary":"VERIFIED. Download the evidence from the workflow run." if success else
                                "Verification did not pass. Inspect the workflow run for details."},
        })
        return
    check = client.request(policy.api + "/check-runs", "POST", {
        "name":CHECK, "head_sha":head, "status":"in_progress",
        "details_url":f"https://github.com/{policy.repository}/actions/runs/{run_id}",
        "external_id":f"{run_id}:{run_attempt}",
    })
    Path("verification-check.json").write_text(json.dumps({"id":check["id"], "head":head}), encoding="utf-8")
    patch = candidate(client, policy, head)
    report, _ = evaluate_repair(DockerSandbox(env["PATCHPILOT_SANDBOX_IMAGE"]),
                                job_id=run_binding(policy, head), lease_generation=1,
                                existing_candidate=patch.decode())
    payload = {"run_id":run_id, "run_attempt":run_attempt, "repository_id":policy.repository_id, "check_id":check["id"],
               "base_sha":policy.base_sha, "head_sha":head, "patch_sha256":sha256(patch), "report":report}
    Path("verification.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(report["verdict"], report["reason"])
    if report["verdict"] != "VERIFIED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
