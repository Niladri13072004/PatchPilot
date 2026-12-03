import unittest
from unittest.mock import Mock, patch

from patchpilot.github_pr import CHECK, CHECK_APP_ID, GitHubPRClient, HEAD, PRPolicy, PublicationError, protection, publish, reviews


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
