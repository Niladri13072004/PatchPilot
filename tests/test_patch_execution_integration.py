from base64 import b64encode
from difflib import unified_diff
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from patchpilot.fixture import sha256
from patchpilot.fixture_git import load_revision
from patchpilot.fixture_harness import APPLY_COMMANDS, APPLY_PATCH, CHECKOUT_COMMANDS, PATCH_WORKSPACE
from patchpilot.sandbox import MAX_ATTACHED_OUTPUT, CleanedSandboxError, DockerSandbox
from patchpilot.test_selection import select_tests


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
import os, socket
from pathlib import Path

assert os.geteuid() == 65534
assert not Path(marker).exists()
assert not Path('/var/run/docker.sock').exists()
assert 'PATCHPILOT_SECURITY_CANARY' not in os.environ
assert {name for _, name in socket.if_nameindex()} == {'lo'}
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert any(line.split()[1:] == ['0' * 16] for line in
           Path('/proc/self/status').read_text().splitlines() if line.startswith('CapEff:'))
assert any(line.split()[1:] == ['1'] for line in
           Path('/proc/self/status').read_text().splitlines() if line.startswith('NoNewPrivs:'))
limits = Path('/sys/fs/cgroup')
assert int((limits / 'memory.max').read_text()) == 128 * 1024 * 1024
assert int((limits / 'memory.swap.max').read_text()) == 0
assert int((limits / 'pids.max').read_text()) == 32
quota, period = map(int, (limits / 'cpu.max').read_text().split())
assert quota * 2 == period
tmpfs = os.statvfs('/work')
assert tmpfs.f_blocks * tmpfs.f_frsize == 4 * 1024 * 1024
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
