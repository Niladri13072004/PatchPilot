import difflib
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
from subprocess import CompletedProcess, run
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
import unittest
from unittest.mock import patch

from patchpilot.fixture import PatchRejected, expected_git_diff, load_fixture, sha256, validate_candidate
from patchpilot.fixture_git import BASE_COMMIT, load_revision
from patchpilot.openrouter import ProviderError, propose
from patchpilot.repair import Attempt, Evidence, check_binding, proof_hash, repair, verdict
from patchpilot.sandbox import (
    MAX_ATTACHED_OUTPUT, CheckResult, CleanedSandboxError, DockerSandbox, SandboxError, _bounded_attach,
)


class FixtureRunnerTests(unittest.TestCase):
    def setUp(self):
        self.source, self.profile, self.snapshot = load_fixture()
        self.patched = self.source.replace("count // capacity", "(count + capacity - 1) // capacity")
        self.diff = self.make_diff(self.patched)
        self.attempt = Attempt(
            "attempt-1", BASE_COMMIT, self.snapshot, sha256(self.diff),
            proof_hash(self.profile["reproducer"]), proof_hash(self.profile["regressions"]),
            "sha256:" + "a" * 64, "sha256:" + "b" * 64, sha256(self.source), sha256(self.patched),
            sha256(expected_git_diff(self.source, self.patched)),
        )

    def make_diff(self, patched):
        return "".join(difflib.unified_diff(
            self.source.splitlines(keepends=True), patched.splitlines(keepends=True),
            "a/cartons.py", "b/cartons.py",
        ))

    def check_evidence(self):
        attempt = self.attempt
        repro = self.profile["reproducer"]
        checks = [
            ("BASELINE", repro, 1, "FAILED", attempt.baseline_source_sha256),
            ("POST_PATCH", repro, 2, "PASSED", attempt.patched_source_sha256),
            *(("REGRESSION", check, check["expected"], "PASSED", attempt.patched_source_sha256)
              for check in self.profile["regressions"]),
        ]
        return [
            Evidence(attempt, stage, CheckResult(
                check["id"], status, observed, source_hash, attempt.image_digest,
                attempt.image_id, 0 if status == "PASSED" else 1, 1, check_binding(attempt, stage, check),
                uuid4().hex, attempt.base_commit_sha,
                None if stage == "BASELINE" else attempt.expected_applied_diff_sha256,
                json.dumps({"observed": observed, "commit": attempt.base_commit_sha, "source_sha256": source_hash,
                            "applied_diff_sha256": None if stage == "BASELINE"
                            else attempt.expected_applied_diff_sha256}), "",
            ))
            for stage, check, observed, status, source_hash in checks
        ]

    def test_exact_diff_and_scope(self):
        self.assertEqual(validate_candidate(self.source, self.diff), self.patched)
        for candidate in (
            self.diff.replace("+++ b/cartons.py", "+++ b/checks.json"),
            self.diff.replace("@@ -1,3 +1,3 @@", "@@ -5,3 +5,3 @@"),
            self.make_diff(self.source.replace("count // capacity", "abs(count)")),
        ):
            with self.subTest(candidate=candidate), self.assertRaises(PatchRejected):
                validate_candidate(self.source, candidate)

    def test_verdict_requires_same_patch_and_environment(self):
        evidence = self.check_evidence()
        self.assertEqual(verdict(self.attempt, evidence, self.profile)[0], "VERIFIED")
        for field, value in (
            ("id", "attempt-2"), ("diff_sha256", "wrong"), ("base_commit_sha", "wrong"),
            ("base_snapshot_sha256", "wrong"),
            ("reproducer_sha256", "wrong"), ("regression_profile_sha256", "wrong"),
            ("image_digest", "wrong"),
        ):
            entry = replace(evidence[1], attempt=replace(self.attempt, **{field: value}))
            with self.subTest(field=field):
                self.assertEqual(
                    verdict(self.attempt, [evidence[0], entry, *evidence[2:]], self.profile)[0],
                    "UNVERIFIED",
                )
        self.assertEqual(verdict(self.attempt, evidence[:-1], self.profile)[0], "UNVERIFIED")

    def test_passing_observation_cannot_be_relabelled_for_another_attempt(self):
        evidence = self.check_evidence()
        replacement = replace(self.attempt, id="attempt-2", diff_sha256="0" * 64)
        relabelled = [replace(entry, attempt=replacement) for entry in evidence]
        self.assertEqual(verdict(replacement, relabelled, self.profile), ("UNVERIFIED", "PROVENANCE_MISMATCH"))

    def test_regression_failure_is_not_verified(self):
        evidence = self.check_evidence()
        evidence[-1] = replace(
            evidence[-1], result=replace(evidence[-1].result, status="FAILED", exit_code=1, observed=1,
                                         stdout=evidence[-1].result.stdout.replace('"observed": 0', '"observed": 1')),
        )
        self.assertEqual(verdict(self.attempt, evidence, self.profile)[0], "FAILED")

    def test_independent_verdict_separates_runtime_failure_and_patch_rejection(self):
        evidence = self.check_evidence()
        checks = [self.profile["reproducer"], self.profile["reproducer"], *self.profile["regressions"]]
        evidence = [replace(entry, result=replace(entry.result,
                    execution_binding=check_binding(self.attempt, entry.stage, check, independent=True)))
                    for entry, check in zip(evidence, checks)]
        self.assertEqual(verdict(self.attempt, evidence, self.profile, independent=True)[0], "VERIFIED")
        for status, exit_code, expected in (
            ("INCONCLUSIVE", 137, ("INCONCLUSIVE", "REQUIRED_CHECK_INCOMPLETE")),
            ("PATCH_REJECTED", 40, ("FAILED", "PATCH_APPLICATION_REJECTED")),
        ):
            with self.subTest(status=status):
                failed = replace(evidence[1].result, status=status, exit_code=exit_code, observed=None,
                                 checkout_sha="", source_sha256="", applied_diff_sha256=None, stdout="", stderr="")
                actual = [evidence[0], replace(evidence[1], result=failed), *evidence[2:]]
                self.assertEqual(verdict(self.attempt, actual, self.profile, independent=True), expected)

    def test_pass_label_with_wrong_observation_is_unverified(self):
        evidence = self.check_evidence()
        evidence[1] = replace(evidence[1], result=replace(evidence[1].result, observed=0))
        self.assertEqual(
            verdict(self.attempt, evidence, self.profile),
            ("UNVERIFIED", "INCONSISTENT_TEST_RESULT"),
        )

    def test_openrouter_missing_key_rejected_before_network(self):
        with patch("patchpilot.openrouter.setting", return_value=""), patch(
            "patchpilot.openrouter.build_opener"
        ) as opener:
            with self.assertRaises(ProviderError):
                propose({"issue": "approved fixture"})
            opener.assert_not_called()

    def test_openrouter_rejects_malformed_empty_and_truncated_candidates(self):
        with patch("patchpilot.openrouter.setting", return_value="sk-or-test"), patch(
            "patchpilot.openrouter.build_opener"
        ) as opener:
            for finish, content, outcome in (
                ("stop", "bad json", "MODEL_RESPONSE_INVALID"),
                ("stop", '{"unified_diff":"","summary":"none"}', "MODEL_NO_PATCH"),
                ("length", "", "MODEL_RESPONSE_LIMIT"),
            ):
                with self.subTest(outcome=outcome):
                    opener.return_value.open.return_value = BytesIO(json.dumps({
                        "choices": [{"finish_reason": finish, "message": {"content": content}}],
                    }).encode("utf-8"))
                    with self.assertRaises(ProviderError) as error:
                        propose({"issue": "approved fixture"})
                    self.assertEqual(error.exception.outcome, outcome)

    def test_runner_writes_exact_candidate_and_separate_checks(self):
        results = [entry.result for entry in self.check_evidence()]
        with TemporaryDirectory() as folder, patch("patchpilot.repair.propose") as provider, patch(
            "patchpilot.repair.DockerSandbox"
        ) as sandbox_type:
            provider.return_value = {"unified_diff": self.diff, "model": "fixture-test"}
            sandbox = sandbox_type.return_value
            sandbox.image_id = self.attempt.image_id
            sandbox.image_digest = self.attempt.image_digest
            discovery = replace(results[0], run_id=uuid4().hex)
            pending = iter([discovery, *results])
            sandbox.check.side_effect = lambda revision, check, **kwargs: replace(
                next(pending), execution_binding=kwargs["execution_binding"])

            attempt_folder, result = repair(sandbox, Path(folder))
            report = json.loads((attempt_folder / "report.json").read_text(encoding="utf-8"))
            candidate = (attempt_folder / "candidate.patch").read_bytes()

        self.assertEqual(result, "VERIFIED")
        self.assertEqual(candidate, self.diff.encode("utf-8"))
        self.assertEqual(report["attempt"]["diff_sha256"], sha256(candidate))
        self.assertEqual(report["attempt"]["base_commit_sha"], BASE_COMMIT)
        self.assertEqual([check["stage"] for check in report["tests"]],
                         ["BASELINE", "POST_PATCH", "REGRESSION", "REGRESSION"])
        self.assertEqual({check["attempt_id"] for check in report["tests"]}, {report["attempt"]["id"]})
        self.assertEqual(report["verification_mode"], "independent-v1")
        self.assertNotIn(report["discovery_run_id"], {check["run_id"] for check in report["tests"]})

    def test_verdict_requires_unique_runs_and_git_attestation(self):
        evidence = self.check_evidence()
        for changed in (
            replace(evidence[1].result, run_id=evidence[0].result.run_id),
            replace(evidence[1].result, checkout_sha="0" * 40),
            replace(evidence[1].result, applied_diff_sha256=None),
        ):
            wrong = [evidence[0], replace(evidence[1], result=changed), *evidence[2:]]
            self.assertEqual(verdict(self.attempt, wrong, self.profile), ("UNVERIFIED", "PROVENANCE_MISMATCH"))

    def test_docker_check_sends_valid_harness_and_removes_container(self):
        image = "python@" + self.attempt.image_digest
        revision = load_revision()
        results = [
            CompletedProcess([], 0, "linux\n"),
            CompletedProcess([], 0, f"linux {self.attempt.image_id} git-v1\n"),
            CompletedProcess([], 0, "container-id\n"),
            CompletedProcess([], 1, self.check_evidence()[0].result.stdout, ""),
            CompletedProcess([], 0, ""),
        ]
        with patch("patchpilot.sandbox.shutil.which", return_value="docker"), patch.object(
            DockerSandbox, "_docker", side_effect=results
        ) as docker:
            worker = DockerSandbox(image)
            result = worker.check(revision, self.profile["reproducer"], execution_binding="a" * 64)

        create, start, remove = docker.call_args_list[2:]
        self.assertIn("--network=none", create.args)
        self.assertIn("--read-only", create.args)
        self.assertIn("--cap-drop=ALL", create.args)
        self.assertIn("--user=65534:65534", create.args)
        compile(start.kwargs["text"], "<fixture sandbox input>", "exec")
        self.assertEqual(remove.args, ("rm", "--force", start.args[-1]))
        self.assertEqual((result.status, result.observed), ("FAILED", 1))

    def test_docker_check_cleans_up_after_start_timeout(self):
        image = "python@" + self.attempt.image_digest
        revision = load_revision()
        results = [
            CompletedProcess([], 0, "linux\n"),
            CompletedProcess([], 0, f"linux {self.attempt.image_id} git-v1\n"),
            CompletedProcess([], 0, "container-id\n"),
            SandboxError("Docker operation exceeded its time limit"),
            CompletedProcess([], 0, ""),
        ]
        with patch("patchpilot.sandbox.shutil.which", return_value="docker"), patch.object(
            DockerSandbox, "_docker", side_effect=results
        ) as docker:
            worker = DockerSandbox(image)
            with self.assertRaisesRegex(CleanedSandboxError, "time limit") as rejected:
                worker.check(revision, self.profile["reproducer"], execution_binding="a" * 64)

        self.assertRegex(rejected.exception.run_id, r"^[0-9a-f]{32}$")
        self.assertEqual(docker.call_args.args, ("rm", "--force", docker.call_args_list[3].args[-1]))

    def test_invalid_observation_redacts_credentials_before_truncating_logs(self):
        revision = load_revision()
        token = "ghp_" + ("syntheticCanary" * 3)
        output = CompletedProcess([], 2, token, "é" * 251 + token)
        sandbox = object.__new__(DockerSandbox)
        sandbox.image_digest = self.attempt.image_digest
        sandbox.image_id = self.attempt.image_id
        with patch.object(sandbox, "_run_isolated", return_value=(output, "a" * 32, 5)):
            result = sandbox.check(revision, self.profile["reproducer"], execution_binding="b" * 64)
        self.assertEqual(result.status, "INCONCLUSIVE")
        self.assertEqual(result.stdout, "[redacted]")
        self.assertEqual(result.stderr, "é" * 251 + "[redacted]")
        self.assertEqual(len(result.stderr.encode("utf-8")), 512)

    def test_attached_process_output_and_input_are_bounded_without_losing_valid_output(self):
        script = "x" * (128 * 1024)
        command = [sys.executable, "-B", "-c",
                   "import sys; print(len(sys.stdin.buffer.read())); print('ok', file=sys.stderr)"]
        result = _bounded_attach(command, script, os.environ, 15)
        self.assertEqual((result.returncode, result.stdout.splitlines(), result.stderr.splitlines()),
                         (0, [str(len(script))], ["ok"]))
        for stream in ("stdout", "stderr"):
            command = [sys.executable, "-B", "-c",
                       f"import sys; sys.{stream}.buffer.write(b'x' * {MAX_ATTACHED_OUTPUT + 1})"]
            with self.subTest(stream=stream), self.assertRaisesRegex(SandboxError, "output exceeded"):
                _bounded_attach(command, "", os.environ, 15)

    def test_git_bundle_pins_exact_fixture_commit(self):
        with TemporaryDirectory() as folder:
            bundle = Path(folder) / "cartons.bundle"
            revision = load_revision(bundle_path=bundle)
            refs = run(
                ["git", "bundle", "list-heads", str(bundle)], check=True, capture_output=True,
                text=True, timeout=10,
            ).stdout.splitlines()
        self.assertEqual(refs, [f"{BASE_COMMIT} refs/heads/main"])
        self.assertEqual(revision.commit_sha, BASE_COMMIT)
        self.assertEqual(revision.source, self.source)
        self.assertEqual(revision.profile, self.profile)
