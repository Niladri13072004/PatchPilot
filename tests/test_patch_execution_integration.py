from base64 import b64encode
from difflib import unified_diff
import json
import os
from pathlib import Path
from subprocess import CompletedProcess, run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from patchpilot.fixture import sha256
from patchpilot.fixture_git import load_revision
from patchpilot.fixture_harness import APPLY_COMMANDS, APPLY_PATCH, CHECKOUT_COMMANDS, PATCH_WORKSPACE
from patchpilot.sandbox import MAX_ATTACHED_OUTPUT, CleanedSandboxError, DockerSandbox
from patchpilot.test_selection import select_tests
from scripts import verify_repository_milestones as repository_replay


class TestSelectionTests(unittest.TestCase):
    def test_selection_follows_dependents_and_keeps_mandatory_checks(self):
        inventory = {"files": [{"path": name} for name in ("src.js", "api.js", "test.js", "control.js", "unrelated.js")]}
        files = [{"path": source, "parse_status": "ok",
                  "imports": [{"resolution": "resolved", "resolved_path": target}]}
                 for source, target in (("api.js", "src.js"), ("test.js", "api.js"), ("src.js", "api.js"))]
        cases = [{"id": path, "path": path, "covers": [], "required": path == "control.js"}
                 for path in ("test.js", "control.js", "unrelated.js")]
        report = select_tests(inventory, files, ["src.js"], cases)
        self.assertEqual(report["impacted_paths"], ["api.js", "src.js", "test.js"])
        self.assertEqual([item["id"] for item in report["selected"]], ["test.js", "control.js"])
        with self.assertRaises(ValueError):
            select_tests(inventory, files, ["src.js"], cases, limit=1)
        with self.assertRaises(ValueError):
            select_tests(inventory, files, ["missing.js"], cases)

    def test_incomplete_analysis_cannot_drop_approved_optional_tests(self):
        inventory = {"files":[{"path":path} for path in ("src.js", "control.js", "uncertain.js")]}
        cases = [{"id":"control", "path":"control.js", "covers":[], "required":True},
                 {"id":"uncertain", "path":"uncertain.js", "covers":[], "required":False}]
        for files, coverage in [
            ([{"path":"uncertain.js", "parse_status":"error"}], None),
            ([], {"status":"partial"}),
        ]:
            plan = select_tests(inventory, files, ["src.js"], cases, coverage=coverage)
            self.assertEqual([(item["id"], item["reason"]) for item in plan["selected"]],
                             [("control", "required"), ("uncertain", "incomplete_analysis")])
            with self.assertRaises(ValueError):
                select_tests(inventory, files, ["src.js"], cases, coverage=coverage, limit=1)

    def test_replay_redacts_output_in_both_published_evidence_fields(self):
        canary = "sk-" + "syntheticCanary" * 3
        applied = "a" * 64
        paths = sorted({repository_replay.TARGET, *(case["path"] for case in repository_replay.CASES)})
        inventory = {"commit":repository_replay.BASE, "applied_diff_sha256":applied, "paths":paths,
                     "facts":[{"path":repository_replay.TESTS, "parse_status":"ok", "imports":[
                         {"resolution":"resolved", "resolved_path":repository_replay.TARGET}]}]}
        observed = {"commit":repository_replay.BASE, "applied_diff_sha256":applied,
                    "test_exit_code":0, "stdout":canary, "stderr":canary}
        results = [inventory, {**observed, "applied_diff_sha256":None, "stdout":"False", "stderr":""},
                   {**observed, "stdout":"True", "stderr":""}, observed, observed]
        sandbox = Mock(image_id="fixture", image_digest="fixture")
        sandbox._run_isolated.side_effect = [
            (CompletedProcess([], 0, json.dumps(item), ""), uuid4().hex, 1) for item in results]
        with patch.object(repository_replay, "PATCH", sha256(b"candidate")):
            report = repository_replay.replay(sandbox, b"bundle", b"candidate")
        self.assertEqual(report["verdict"], "VERIFIED")
        self.assertNotIn(canary, json.dumps(report))
        self.assertIn("[redacted]", report["runs"][-1]["stdout"])
        self.assertEqual(report["runs"][-1]["result"]["stderr"], "[redacted]")

@unittest.skipUnless(os.environ.get("PATCHPILOT_TEST_REAL_RUNTIME") == "1", "requires the isolated Linux engine")
class PhysicalPatchExecutionTests(unittest.TestCase):
    def test_runtime_denies_host_file_credentials_and_network_and_enforces_limits(self):
        scope = f"{uuid4().hex}-1"
        sandbox = DockerSandbox(os.environ["PATCHPILOT_SANDBOX_IMAGE"], scope=scope)
        self.addCleanup(sandbox.reconcile, scope)
        with TemporaryDirectory() as scratch:
            marker = Path(scratch) / "controller-only.txt"
            marker.write_text("synthetic host canary", encoding="utf-8")
            script = f"marker = {str(marker)!r}\n" + """
import errno, os, socket
from pathlib import Path

assert os.geteuid() == 65534
assert not Path(marker).exists()
assert not Path('/var/run/docker.sock').exists()
assert 'PATCHPILOT_SECURITY_CANARY' not in os.environ
assert {name for _, name in socket.if_nameindex()} == {'lo'}
try:
    with socket.create_connection(('192.0.2.1', 443), timeout=1):
        raise AssertionError('unexpected non-loopback connection')
except OSError as error:
    assert error.errno in {errno.ENETUNREACH, errno.EHOSTUNREACH}
try:
    os.setuid(0)
    raise AssertionError('unexpected privilege elevation')
except PermissionError:
    pass
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert any(line.split()[1:] == ['0' * 16] for line in
           Path('/proc/self/status').read_text().splitlines() if line.startswith('CapEff:'))
assert any(line.split()[1:] == ['1'] for line in
           Path('/proc/self/status').read_text().splitlines() if line.startswith('NoNewPrivs:'))
assert any(line.split()[1:] == ['2'] for line in
           Path('/proc/self/status').read_text().splitlines() if line.startswith('Seccomp:'))
limits = Path('/sys/fs/cgroup')
assert int((limits / 'memory.max').read_text()) == 128 * 1024 * 1024
assert int((limits / 'memory.swap.max').read_text()) == 0
assert int((limits / 'pids.max').read_text()) == 32
quota, period = map(int, (limits / 'cpu.max').read_text().split())
assert quota * 2 == period
tmpfs = os.statvfs('/work')
assert tmpfs.f_blocks * tmpfs.f_frsize == 4 * 1024 * 1024
try:
    with Path('/work/budget-test').open('wb', buffering=0) as stream:
        block = bytes(1024 * 1024)
        for _ in range(5):
            stream.write(block)
        raise AssertionError('expected a full tmpfs')
except OSError as error:
    assert error.errno == errno.ENOSPC
Path('/work/budget-test').unlink()
Path('/work/session-marker').write_text('first sandbox only')
print('container security controls confirmed')
"""
            with patch.dict(os.environ, {"PATCHPILOT_SECURITY_CANARY":"synthetic environment canary"}):
                result, _, _ = sandbox._run_isolated(script)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "container security controls confirmed")
            self.assertEqual(marker.read_text(encoding="utf-8"), "synthetic host canary")
        with self.assertRaisesRegex(CleanedSandboxError, "output exceeded"):
            sandbox._run_isolated(f"import sys; sys.stdout.buffer.write(b'x' * {MAX_ATTACHED_OUTPUT + 1})")
        self.assertEqual(sandbox._names("--filter", f"label=studio.patchpilot.scope={scope}"), [])
        sibling = sandbox.with_scope(f"{uuid4().hex}-1")
        self.addCleanup(sibling.reconcile, sibling.scope)
        result, _, _ = sibling._run_isolated("from pathlib import Path\nassert list(Path('/work').iterdir()) == []")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pinned_checkout_and_patch_admission_ignore_repository_build_scripts(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

            def git(*args):
                return run(["git", *args], cwd=root, env=env, check=True, capture_output=True,
                           text=True, timeout=10).stdout.strip()

            git("init", "--quiet", "--template=", "--initial-branch=main")
            manifest = json.dumps({"scripts":{"preinstall": "touch /work/unapproved-build",
                                               "build":"touch /work/unapproved-build"}}) + "\n"
            (root / "package.json").write_text(manifest, encoding="utf-8")
            (root / "cartons.py").write_text("value = 1\n", encoding="utf-8")
            git("add", "--", "package.json", "cartons.py")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@patchpilot.invalid", "commit", "-qm", "Fixture")
            head = git("rev-parse", "HEAD")
            git("bundle", "create", "fixture.bundle", "refs/heads/main")
            bundle = (root / "fixture.bundle").read_bytes()
        diff = "".join(unified_diff(manifest.splitlines(keepends=True),
                                    manifest.replace("unapproved-build", "unapproved-next").splitlines(keepends=True),
                                    "a/package.json", "b/package.json"))
        scope = f"{uuid4().hex}-1"
        sandbox = DockerSandbox(os.environ["PATCHPILOT_SANDBOX_IMAGE"], scope=scope)
        self.addCleanup(sandbox.reconcile, scope)
        payload = {"bundle":b64encode(bundle).decode(), "base_commit":head, "checkout_commands":CHECKOUT_COMMANDS,
                   "apply_commands":APPLY_COMMANDS, "candidate":diff, "candidate_sha256":sha256(diff),
                   "allowed_paths":("cartons.py",), "expected_diff":None}
        script = "".join(f"{key} = {value!r}\n" for key, value in payload.items()) + PATCH_WORKSPACE
        script += """
import atexit
assert 'preinstall' in (root / 'package.json').read_text()
atexit.register(lambda: print('build hooks remained inert', not Path('/work/unapproved-build').exists()
                              and not Path('/work/unapproved-next').exists() and not git(status)))
"""
        result, _, _ = sandbox._run_isolated(script + APPLY_PATCH)
        self.assertEqual(result.returncode, 40, result.stderr)
        self.assertEqual(result.stdout.strip(), "build hooks remained inert True")

    def test_wrong_revision_conflict_and_off_scope_patch_leave_no_workspaces(self):
        revision = load_revision()
        source = revision.source
        updated = source.replace("count // capacity", "(count + capacity - 1) // capacity")
        candidate = "".join(unified_diff(source.splitlines(keepends=True), updated.splitlines(keepends=True),
                                         "a/cartons.py", "b/cartons.py"))
        scope = f"{uuid4().hex}-1"
        sandbox = DockerSandbox(os.environ["PATCHPILOT_SANDBOX_IMAGE"], scope=scope)
        self.addCleanup(sandbox.reconcile, scope)
        conflicting_file = candidate.replace("cartons.py", "checks.json")
        for base, patch, paths, expected, untouched in (
            ("0" * 40, candidate, ("cartons.py",), 41, False),
            (revision.commit_sha, candidate.replace("-    return count", "-    return 23 + count"),
             ("cartons.py",), 40, True),
            (revision.commit_sha, conflicting_file, ("cartons.py",), 40, True),
            (revision.commit_sha, candidate + conflicting_file, ("cartons.py", "checks.json"), 40, True),
            (revision.commit_sha, candidate, ("cartons.py",), 0, False),
        ):
            with self.subTest(base=base, expected=expected):
                payload = {
                    "bundle": b64encode(revision.bundle).decode(), "base_commit": base,
                    "checkout_commands": CHECKOUT_COMMANDS, "apply_commands": APPLY_COMMANDS,
                    "candidate": patch, "candidate_sha256": sha256(patch), "allowed_paths": paths,
                    "expected_diff": None,
                }
                script = "".join(f"{k} = {v!r}\n" for k, v in payload.items()) + PATCH_WORKSPACE
                if untouched:
                    script += "\nimport atexit\natexit.register(lambda: print('tree-clean', not git(status)))\n"
                script += APPLY_PATCH
                result, _, _ = sandbox._run_isolated(script)
                self.assertEqual(result.returncode, expected, result.stderr)
                if untouched:
                    self.assertEqual(result.stdout.strip(), "tree-clean True")
                self.assertEqual(sandbox._names("--filter", f"label=studio.patchpilot.scope={scope}"), [])
