from base64 import b64encode
from difflib import unified_diff
import os
import unittest
from uuid import uuid4

from patchpilot.fixture import sha256
from patchpilot.fixture_git import load_revision
from patchpilot.fixture_harness import APPLY_COMMANDS, APPLY_PATCH, CHECKOUT_COMMANDS, PATCH_WORKSPACE
from patchpilot.sandbox import DockerSandbox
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
