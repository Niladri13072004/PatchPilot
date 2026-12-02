from datetime import UTC, datetime, timedelta
from email.message import Message
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from fastapi.testclient import TestClient
from pydantic import ValidationError

from patchpilot.api import ApprovedFixture, PreviewPolicy, create_app
from patchpilot.fixture_git import BASE_COMMIT
from patchpilot.github import GitHubClient, GitHubError, METADATA_MEDIA_TYPE, SHA_MEDIA_TYPE


ISSUE_URL = "https://github.com/example/cartons/issues/7"
COMMIT_SHA = BASE_COMMIT
IMAGE_DIGEST = "sha256:" + "b" * 64
REPOSITORY_PATH = "/repos/Example/Cartons"
API_PATH = "/api/v1/issue-preflights"


class FixtureGitHub(GitHubClient):
    def __init__(self):
        self.requests = []
        self.repository = {
            "id": 42, "full_name": "Example/Cartons", "private": False, "visibility": "public",
            "default_branch": "main",
        }
        self.issue = {
            "number": 7, "title": "Carton count wrong", "state": "open",
            "repository_url": "https://api.github.com" + REPOSITORY_PATH,
            "body": "fixture text that must not be returned",
        }
        self.sha = COMMIT_SHA

    def _read(self, path, accept, missing_code, *, limit):
        self.requests.append((path, accept))
        if path.lower() == REPOSITORY_PATH.lower():
            return json.dumps(self.repository).encode("utf-8")
        if path == f"{REPOSITORY_PATH}/issues/7":
            return json.dumps(self.issue).encode("utf-8")
        if path.startswith(f"{REPOSITORY_PATH}/commits/"):
            return self.sha.encode("ascii")
        raise AssertionError(path)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.github = FixtureGitHub()
        self.fixture = ApprovedFixture(
            repository_id=42, issue_number=7, base_commit_sha=COMMIT_SHA,
            sandbox_image_digest=IMAGE_DIGEST,
        )

    def client(self, policy=None, remote="127.0.0.1", base_url="http://127.0.0.1"):
        return TestClient(
            create_app(self.github, policy or PreviewPolicy()),
            base_url=base_url, client=(remote, 50000),
        )

    def test_preflight_is_read_only_and_returns_immutable_revision(self):
        client = self.client()
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        result = response.json()
        self.assertEqual(result["repository_id"], 42)
        self.assertEqual(result["repository"], "Example/Cartons")
        self.assertEqual(result["base_commit_sha"], COMMIT_SHA)
        self.assertEqual(result["target_ref"], "main")
        self.assertEqual(result["denial_code"], "NO_APPROVED_FIXTURE")
        self.assertFalse(result["execution_available"])
        expires = datetime.fromisoformat(result["expires_at"])
        self.assertLess(abs(expires - (datetime.now(UTC) + timedelta(minutes=30))), timedelta(seconds=5))
        self.assertNotIn("body", result)
        self.assertNotIn("fixture text that must not be returned", response.text)
        self.assertEqual(self.github.requests, [
            ("/repos/example/cartons", METADATA_MEDIA_TYPE),
            (f"{REPOSITORY_PATH}/issues/7", METADATA_MEDIA_TYPE),
            (f"{REPOSITORY_PATH}/commits/main", SHA_MEDIA_TYPE),
        ])
        self.assertEqual(client.post("/api/v1/repairs", json=result).status_code, 404)

    def test_invalid_input_never_contacts_github(self):
        client = self.client()
        for url in (
            "https://github.com.attacker.invalid/example/cartons/issues/7",
            "https://github.com@attacker.invalid/example/cartons/issues/7",
            "https://github.com:443/example/cartons/issues/7",
            "https://github.com/example/cartons/pull/7",
            "https://github.com/example/../issues/7",
            ISSUE_URL + "?query=not-allowed",
        ):
            with self.subTest(url=url):
                response = client.post(API_PATH, json={"issue_url": url})
                self.assertEqual(response.json()["error"]["code"], "INVALID_GITHUB_ISSUE_URL")
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL, "target_ref": "main..other"})
        self.assertEqual(response.json()["error"]["code"], "INVALID_GITHUB_REF")
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL, "mode": "HOSTED_ALLOWLIST"})
        self.assertEqual(response.json()["error"]["code"], "INVALID_PREFLIGHT_REQUEST")
        self.assertEqual(self.github.requests, [])

    def test_ref_is_encoded_and_issue_title_is_sanitized(self):
        self.github.issue["title"] = "Carton\ncount " + "sk-or-v1-" + "c" * 40
        response = self.client().post(API_PATH, json={"issue_url": ISSUE_URL, "target_ref": "fix/cartons"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["issue_title"], "Carton count [redacted]")
        self.assertEqual(self.github.requests[-1], (f"{REPOSITORY_PATH}/commits/fix%2Fcartons", SHA_MEDIA_TYPE))

    def test_private_repository_stops_before_issue_and_ref_requests(self):
        self.github.repository["private"] = True
        response = self.client().post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "GITHUB_REPOSITORY_UNAVAILABLE")
        self.assertEqual(len(self.github.requests), 1)

    def test_pull_request_under_issues_path_stops_before_ref_resolution(self):
        self.github.issue["pull_request"] = {}
        response = self.client().post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "GITHUB_PULL_REQUEST_UNSUPPORTED")
        self.assertEqual(len(self.github.requests), 2)

    def test_issue_and_commit_responses_must_match_requested_identity(self):
        client = self.client()
        self.github.issue["repository_url"] = "https://api.github.com/repos/another/cartons"
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.json()["error"]["code"], "GITHUB_RESPONSE_INVALID")
        self.github.issue["repository_url"] = "https://api.github.com" + REPOSITORY_PATH
        self.github.sha = "invalid"
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.json()["error"]["code"], "GITHUB_RESPONSE_INVALID")

    def test_hosted_policy_requires_exact_repository_issue_and_revision(self):
        code = "a-local-test-judge-code-12345"
        with patch.dict(os.environ, {"PATCHPILOT_JUDGE_CODE": code, "PATCHPILOT_VISITOR_SIGNING_KEY": "h" * 48}):
            client = self.client(PreviewPolicy(mode="HOSTED_ALLOWLIST", approved_fixture=self.fixture),
                                 base_url="https://127.0.0.1")
        self.assertEqual(client.post(API_PATH, json={"issue_url": ISSUE_URL}).status_code, 401)
        self.assertEqual(self.github.requests, [])
        self.assertEqual(client.post("/api/v1/judge-access", json={"code": "wrong"}).status_code, 401)
        gate = client.post("/api/v1/judge-access", json={"code": code})
        self.assertEqual(gate.status_code, 200)
        self.assertIn("HttpOnly", gate.headers["set-cookie"])
        self.assertIn("Secure", gate.headers["set-cookie"])
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertTrue(response.json()["eligible"])
        self.assertFalse(response.json()["execution_available"])
        self.assertEqual(response.json()["sandbox_policy"]["sandbox_image_digest"], IMAGE_DIGEST)
        self.github.sha = "b" * 40
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.json()["denial_code"], "REVISION_NOT_APPROVED")
        self.github.repository["id"] = 53
        response = client.post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.json()["denial_code"], "ISSUE_NOT_APPROVED")
        self.assertIsNone(response.json()["sandbox_policy"])

    def test_known_fixture_profile_cannot_approve_a_different_commit(self):
        with self.assertRaises(ValidationError):
            ApprovedFixture(
                repository_id=42, issue_number=7, base_commit_sha="c" * 40,
                sandbox_image_digest=IMAGE_DIGEST,
            )

    def test_non_loopback_clients_are_rejected_before_github_lookup(self):
        response = self.client(remote="192.0.2.10").post(API_PATH, json={"issue_url": ISSUE_URL})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "PREFLIGHT_LOCAL_ONLY")
        self.assertEqual(self.github.requests, [])

    def test_github_quota_has_safe_typed_error(self):
        headers = Message()
        headers["X-RateLimit-Remaining"] = "0"
        http_error = HTTPError("https://api.github.com", 403, "private upstream details", headers, None)
        with patch("patchpilot.github.build_opener") as opener:
            opener.return_value.open.side_effect = http_error
            with self.assertRaises(GitHubError) as raised:
                GitHubClient().resolve(ISSUE_URL, None)
        self.assertEqual((raised.exception.status, raised.exception.code), (429, "GITHUB_RATE_LIMITED"))
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.get_header("Authorization"))
        self.assertNotIn("private upstream details", str(raised.exception))
