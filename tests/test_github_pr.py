import unittest
from io import BytesIO
import json
from unittest.mock import Mock, patch
from zipfile import ZipFile

from patchpilot.fixture import sha256
from patchpilot.github_pr import (
    CHECK, CHECK_APP_ID, GitHubPRClient, HEAD, PRPolicy, PublicationError, protection, publish, read_verified,
    revise, reviews,
)


class GitHubPRTests(unittest.TestCase):
    policy = PRPolicy("owner/fixture", 17, "a" * 40, 1)
    head = "b" * 40
    report = {"attempt":{"base_commit_sha":"c" * 40, "diff_sha256":"d" * 64,
                         "expected_applied_diff_sha256":"e" * 64, "image_id":"sha256:" + "f" * 64},
              "tests":[{"stage":"BASELINE", "check_id":"repro", "status":"FAILED", "exit_code":1}]}

    def test_native_protection_requires_review_and_trusted_app(self):
        policy = self.policy
        base = {"required_status_checks":{"strict":True, "checks":[{"context":CHECK, "app_id":CHECK_APP_ID}]},
                "required_pull_request_reviews":{"required_approving_review_count":1, "dismiss_stale_reviews":True,
                                                 "require_last_push_approval":True},
                "enforce_admins":{"enabled":True}, "required_conversation_resolution":{"enabled":True},
                "allow_force_pushes":{"enabled":False}}
        client = Mock(spec=GitHubPRClient)
        client.request.side_effect = [base, {"lock_branch":{"enabled":True}, "enforce_admins":{"enabled":True}}]
        protection(client, policy, creating=True)
        for bad in ({"enforce_admins":{"enabled":False}}, {"required_pull_request_reviews":None},
                    {"required_status_checks":{"strict":True, "checks":[{"context":CHECK, "app_id":1}]}}):
            client.request.side_effect = None
            client.request.return_value = {**base, **bad}
            with self.assertRaises(PublicationError):
                protection(client, policy)

    def test_publish_verifies_head_and_reuses_existing_pr(self):
        pr = {"number":2, "state":"open", "head":{"sha":self.head, "ref":HEAD},
              "base":{"repo":{"id":17}}, "body":self.policy.marker}
        client = Mock(spec=GitHubPRClient)
        issue = {"number":1, "state":"open", "title":"Partial cartons"}
        writes = []
        found = []
        def request(path, method="GET", payload=None):
            if "/pulls?" in path:
                return found
            if "/issues/" in path:
                return issue
            writes.append(method)
            found[:] = [{**pr, "body":payload["body"]}]
            return found[0]
        client.request.side_effect = request
        with patch("patchpilot.github_pr.repository"), patch("patchpilot.github_pr.protection"), \
                patch("patchpilot.github_pr.branch_sha", return_value=self.head), \
                patch("patchpilot.github_pr.candidate", return_value=b"patch"), \
                patch("patchpilot.github_pr.read_verified", return_value=(self.report, "https://github.com/evidence")):
            first = publish(client, self.policy, 5)
            self.assertEqual(first, publish(client, self.policy, 5))
            self.assertEqual(writes, ["POST"])
            self.assertIn("## Issue and root cause", first["body"])
            self.assertIn(self.head, first["body"])
        with patch("patchpilot.github_pr.repository"), patch("patchpilot.github_pr.protection"), \
                patch("patchpilot.github_pr.branch_sha", return_value=self.head), \
                patch("patchpilot.github_pr.candidate", return_value=b"patch"), \
                patch("patchpilot.github_pr.read_verified", side_effect=PublicationError("INCONCLUSIVE")):
            with self.assertRaises(PublicationError):
                publish(client, self.policy, 6)
        self.assertEqual(writes, ["POST"])

    def test_reviews_keep_the_commit_of_requested_changes(self):
        client = Mock(spec=GitHubPRClient)
        client.request.side_effect = [
            {"body":self.policy.marker, "head":{"ref":HEAD, "sha":self.head}, "mergeable_state":"blocked"},
            [{"user":{"login":"reviewer"}, "state":"CHANGES_REQUESTED", "commit_id":"c" * 40,
              "body":"Keep existing controls.", "html_url":"https://github.com/review"}],
        ]
        with patch("patchpilot.github_pr.repository"):
            result = reviews(client, self.policy, 2)
        self.assertEqual(result["reviews"][0]["commit_sha"], "c" * 40)
        self.assertEqual(result["reviews"][0]["state"], "CHANGES_REQUESTED")

    def test_revision_fast_forwards_then_dispatches_for_exact_head(self):
        client = Mock(spec=GitHubPRClient)
        previous = "c" * 40
        pr = {"state":"open", "body":self.policy.marker,
              "head":{"ref":HEAD, "sha":previous, "repo":{"id":17}},
              "base":{"ref":"main", "sha":self.policy.base_sha, "repo":{"id":17}}}
        workflow = {"state":"active", "path":".github/workflows/patchpilot-pr-fixture.yml"}
        client.request.side_effect = [pr, workflow, {"sha":self.head, "parents":[{"sha":previous}]},
                                      None, {"workflow_run_id":42}]
        with patch("patchpilot.github_pr.repository"), patch("patchpilot.github_pr.protection"), \
                patch("patchpilot.github_pr.candidate"), \
                patch("patchpilot.github_pr.branch_sha", side_effect=[previous, self.head]):
            result = revise(client, self.policy, 2, self.head)
        self.assertEqual(result, {"number":2, "head_sha":self.head, "workflow_run_id":42})
        self.assertEqual([call.args[1:] for call in client.request.call_args_list[-2:]], [
            ("PATCH", {"sha":self.head, "force":False}),
            ("POST", {"ref":"main", "inputs":{"head_sha":self.head}}),
        ])

        pr["head"]["sha"] = self.head
        client.request.reset_mock()
        client.request.side_effect = [pr, workflow, {"workflow_run_id":43}]
        with patch("patchpilot.github_pr.repository"), patch("patchpilot.github_pr.protection"), \
                patch("patchpilot.github_pr.candidate"), \
                patch("patchpilot.github_pr.branch_sha", return_value=self.head):
            self.assertEqual(revise(client, self.policy, 2, self.head)["workflow_run_id"], 43)
        self.assertFalse(any(call.args[1:2] == ("PATCH",) for call in client.request.call_args_list))

    def test_revision_rejects_wrong_pr_or_non_fast_forward_before_writes(self):
        client = Mock(spec=GitHubPRClient)
        previous = "c" * 40
        pr = {"state":"open", "body":self.policy.marker,
              "head":{"ref":HEAD, "sha":previous, "repo":{"id":17}},
              "base":{"ref":"main", "sha":self.policy.base_sha, "repo":{"id":17}}}
        workflow = {"state":"active", "path":".github/workflows/patchpilot-pr-fixture.yml"}
        cases = [[{**pr, "head":{**pr["head"], "repo":{"id":18}}}],
                 [pr, workflow, {"sha":self.head, "parents":[{"sha":self.policy.base_sha}]}]]
        with patch("patchpilot.github_pr.repository"), patch("patchpilot.github_pr.protection"), \
                patch("patchpilot.github_pr.candidate"), \
                patch("patchpilot.github_pr.branch_sha", return_value=previous):
            for case in cases:
                client.request.reset_mock()
                client.request.side_effect = case
                with self.assertRaises(PublicationError):
                    revise(client, self.policy, 2, self.head)
                self.assertTrue(all(len(call.args) == 1 for call in client.request.call_args_list))

    def test_verification_requires_matching_artifact_and_check_identity(self):
        client = Mock(spec=GitHubPRClient)
        candidate = b"patch"
        check = {"name":CHECK, "head_sha":self.head, "conclusion":"success", "app":{"id":CHECK_APP_ID},
                 "external_id":"5:1", "details_url":"https://github.com/owner/fixture/runs/123"}

        def run(*, verdict="VERIFIED", check_row=check, artifact_head=self.head):
            evidence = BytesIO()
            report = {**self.report, "verdict":verdict,
                      "attempt":{**self.report["attempt"], "image_digest":"sha256:" + "a" * 64}}
            with ZipFile(evidence, "w") as archive:
                archive.writestr("verification.json", json.dumps({
                    "run_id":5, "run_attempt":1, "repository_id":17, "base_sha":self.policy.base_sha,
                    "head_sha":artifact_head, "patch_sha256":sha256(candidate), "report":report,
                }))
            raw = evidence.getvalue()
            client.request.side_effect = [
                {"id":13, "path":".github/workflows/patchpilot-pr-fixture.yml"},
                {"id":5, "workflow_id":13, "head_sha":self.policy.base_sha, "event":"workflow_dispatch",
                 "conclusion":"success", "repository":{"id":17}, "run_attempt":1},
                {"artifacts":[{"id":6, "name":"patchpilot-verification-1", "expired":False,
                               "size_in_bytes":len(raw), "digest":"sha256:" + sha256(raw)}]},
                "https://artifacts.example.invalid",
                {"check_runs":[check_row]},
            ]
            with patch("patchpilot.github_pr._archive", return_value=raw), \
                    patch("patchpilot.github_pr.validate_evaluation") as validate:
                result = read_verified(client, self.policy, self.head, 5, candidate)
                validate.assert_called_once()
                return result

        self.assertEqual(run()[0]["verdict"], "VERIFIED")
        for kwargs in ({"verdict":"INCONCLUSIVE"}, {"verdict":"UNVERIFIED"},
                       {"artifact_head":"c" * 40}, {"check_row":{**check, "external_id":"7:1"}},
                       {"check_row":{**check, "app":{"id":1}}}):
            with self.assertRaises(PublicationError):
                run(**kwargs)
