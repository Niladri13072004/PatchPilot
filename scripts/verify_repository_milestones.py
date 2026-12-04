"""Replay the reviewed AST repair against PatchPilot's actual pinned repository.

This CI profile is separate from repair intake and executes only its exact bundle
revision, exact approved patch and controller-owned probes in disposable containers.
"""

import argparse
from base64 import b64encode
import json
from pathlib import Path

from patchpilot.fixture import canonical_json, sha256
from patchpilot.fixture_harness import APPLY_COMMANDS, APPLY_PATCH, CHECKOUT_COMMANDS, PATCH_WORKSPACE
from patchpilot.sandbox import CHECK_TIMEOUT, ISOLATION_FLAGS, PYTHON_CHECK, DockerSandbox, SandboxError, bounded_log
from patchpilot.test_selection import select_tests


BASE = "8dd8db4fd757ceafa867fc97b789a072d741bc78"
PATCH = "312392a21a3c3e5857988cf55a0746fc587c43894af99bf8bb45834c718215e6"
TARGET = "patchpilot/ast_engine.py"
TESTS = "tests/test_ast_engine.py"
REPRODUCER = "namespace-reexport"
CASES = (
    {"id": REPRODUCER, "path": TESTS, "covers": [TARGET], "required": True},
    {"id": "existing-reexports", "path": TESTS, "covers": [], "required": False},
    {"id": "existing-import-bindings", "path": TESTS, "covers": [], "required": False},
    {"id": "inventory-controls", "path": "tests/test_repository_inventory.py", "covers": [], "required": False},
)

INVENTORY = """
import ast
paths = git(('git', 'ls-tree', '-r', '--name-only', '-z', 'HEAD')).decode().split('\\0')[:-1]
facts = []
for path in case_paths:
    if path not in paths:
        sys.exit(41)
    tree = ast.parse(git(('git', 'show', 'HEAD:' + path)))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            module = node.module.replace('.', '/') + '.py'
            if module in paths:
                imports.append({'resolution':'resolved', 'resolved_path':module})
    facts.append({'path': path, 'parse_status':'ok', 'imports':imports})
print(json.dumps({'paths': paths, 'facts': facts, 'commit':commit,
                  'applied_diff_sha256': hashlib.sha256(applied.encode()).hexdigest()}))
"""

PROBES = {
    REPRODUCER: """
from patchpilot.ast_engine import parse_file
result = parse_file('src/index.ts', "export * as tools from './tools';")
if result['parse_status'] != 'ok':
    raise SystemExit(3)
print(any(binding['alias'] == 'tools' for binding in result['exports'][0]['specifiers']))
""",
    "existing-reexports": "test_ast_engine.AstEngineTests.test_default_and_reexports",
    "existing-import-bindings": "test_ast_engine.ImportBindingTests.test_default_named_and_namespace_imports",
    "inventory-controls": "test_repository_inventory",
}

RUN_CASE = """
before = applied
command = ['python', '-I', '-B', '-c', probe]
try:
    checked = subprocess.run(command, cwd=root, env={'PATH':os.environ['PATH'], 'HOME':'/work',
                             'LC_ALL':'C.UTF-8'}, stdin=subprocess.DEVNULL, capture_output=True,
                             timeout=20, text=True, encoding='utf-8', errors='replace')
except subprocess.TimeoutExpired:
    sys.exit(42)
if len(checked.stdout) > 2048 or len(checked.stderr) > 2048:
    sys.exit(43)
if (git(('git', 'ls-files', '--others', '-z')) or git(('git', 'diff', '--quiet')) or
        git(apply_commands[-1]).decode() != (before or '')):
    sys.exit(44)
print(json.dumps({'commit':commit, 'applied_diff_sha256': hashlib.sha256(before.encode()).hexdigest() if before else None,
                  'test_exit_code':checked.returncode, 'stdout':checked.stdout, 'stderr':checked.stderr}))
"""


def probe_for(case):
    prefix = "import sys\nsys.path[:0] = ['/work/repo', '/work/repo/tests']\n"
    if case == REPRODUCER:
        return prefix + PROBES[case]
    return prefix + (
        "import unittest\n"
        f"suite = unittest.defaultTestLoader.loadTestsFromName({PROBES[case]!r})\n"
        "result = unittest.TextTestRunner().run(suite)\n"
        "raise SystemExit(3 if result.errors or not result.testsRun or result.skipped "
        "else 1 if result.failures else 0)\n"
    )


def replay(sandbox, bundle, candidate):
    if not bundle or len(bundle) > 512 * 1024 or sha256(candidate) != PATCH:
        raise ValueError("Repository replay requires the approved bundle size and exact candidate bytes")
    report = {"base_commit_sha": BASE, "candidate_sha256": PATCH, "image_id": sandbox.image_id,
              "image_digest": sandbox.image_digest, "bundle_sha256": sha256(bundle), "runs": [],
              "policy_sha256": sha256(canonical_json({
                  "cases": CASES, "probes": PROBES, "harness": [PATCH_WORKSPACE, APPLY_PATCH, INVENTORY, RUN_CASE],
                  "checkout": CHECKOUT_COMMANDS, "apply": APPLY_COMMANDS, "isolation": ISOLATION_FLAGS,
                  "invocation": PYTHON_CHECK, "timeout_seconds": CHECK_TIMEOUT,
              }))}

    def run(stage, code, *, patched=True, **extra):
        data = {"bundle": b64encode(bundle).decode(), "base_commit": BASE,
                "checkout_commands": CHECKOUT_COMMANDS, "apply_commands": APPLY_COMMANDS,
                "candidate": candidate.decode("utf-8") if patched else None,
                "candidate_sha256": PATCH, "allowed_paths": (TARGET,), "expected_diff": None, **extra}
        script = "".join(f"{k} = {v!r}\n" for k, v in data.items()) + PATCH_WORKSPACE + APPLY_PATCH + code
        binding = sha256(script)
        try:
            result, run_id, elapsed = sandbox._run_isolated(script)
        except SandboxError:
            report["runs"].append({"stage":stage, "binding_sha256":binding, "status":"INFRASTRUCTURE_FAILURE"})
            return None
        record = {"stage":stage, "run_id":run_id, "duration_ms":elapsed, "exit_code":result.returncode,
                  "binding_sha256":binding, "stdout":bounded_log(result.stdout, 4096),
                  "stderr":bounded_log(result.stderr, 2048)}
        report["runs"].append(record)
        if result.returncode == 40 and patched:
            record["status"] = "PATCH_REJECTED"
            return None
        if result.returncode or result.stderr or len(result.stdout) > 32 * 1024:
            record["status"] = "INFRASTRUCTURE_FAILURE"
            return None
        try:
            decoded = json.loads(result.stdout)
        except ValueError:
            record["status"] = "INVALID_EVIDENCE"
            return None
        if not isinstance(decoded, dict) or decoded.get("commit") != BASE:
            record["status"] = "INVALID_EVIDENCE"
            return None
        record["status"] = "OBSERVED"
        return decoded

    staged = run("PATCH_APPLICATION", INVENTORY, case_paths=sorted({case["path"] for case in CASES}))
    if staged is None:
        failure = report["runs"][-1]["status"]
        return {**report, "verdict":"FAILED" if failure == "PATCH_REJECTED" else "INCONCLUSIVE", "reason":failure}
    normalized = staged["applied_diff_sha256"]
    plan = select_tests({"files": [{"path":path} for path in staged["paths"]]}, staged["facts"], [TARGET], CASES)
    report.update(applied_diff_sha256=normalized, test_plan=plan, test_plan_sha256=sha256(canonical_json(plan)))
    stages = [("BASELINE", REPRODUCER, False)]
    stages += [("POST_PATCH" if case["id"] == REPRODUCER else "REGRESSION", case["id"], True)
               for case in plan["selected"]]
    verdict, reason = "VERIFIED", "REPRODUCED_AND_FIXED"
    for stage, case, patched in stages:
        outcome = run(stage, RUN_CASE, patched=patched, probe=probe_for(case))
        record = report["runs"][-1]
        record["check_id"] = case
        if outcome is None:
            failure = record["status"]
            return {**report, "verdict":"FAILED" if failure == "PATCH_REJECTED" else "INCONCLUSIVE", "reason":failure}
        if (set(outcome) != {"commit", "applied_diff_sha256", "test_exit_code", "stdout", "stderr"}
                or type(outcome["test_exit_code"]) is not int
                or not isinstance(outcome["stdout"], str) or not isinstance(outcome["stderr"], str)):
            return {**report, "verdict":"INCONCLUSIVE", "reason":"INVALID_TEST_RESULT"}
        if outcome["applied_diff_sha256"] != (normalized if patched else None):
            return {**report, "verdict":"INCONCLUSIVE", "reason":"DIFF_PROVENANCE_MISMATCH"}
        record["result"] = {**outcome, "stdout":bounded_log(outcome["stdout"], 2048),
                            "stderr":bounded_log(outcome["stderr"], 2048)}
        code = outcome["test_exit_code"]
        if case == REPRODUCER:
            if code != 0 or outcome["stderr"] or outcome["stdout"].strip() not in {"True", "False"}:
                return {**report, "verdict":"INCONCLUSIVE", "reason":"REPRODUCER_EXECUTION_FAILED"}
            expected = "True" if patched else "False"
            if outcome["stdout"].strip() != expected:
                verdict, reason = ("FAILED", "REPRODUCER_STILL_FAILS") if patched else ("INCONCLUSIVE", "BASELINE_NOT_REPRODUCED")
        elif code not in {0, 1}:
            return {**report, "verdict":"INCONCLUSIVE", "reason":"REGRESSION_EXECUTION_FAILED"}
        elif code == 1:
            verdict, reason = "FAILED", "REGRESSION_FAILED"
    run_ids = [item["run_id"] for item in report["runs"]]
    if len(run_ids) != len(set(run_ids)):
        return {**report, "verdict":"INCONCLUSIVE", "reason":"RUN_ID_REUSED"}
    return {**report, "verdict":verdict, "reason":reason}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    with args.bundle.open("rb") as source, args.candidate.open("rb") as diff:
        result = replay(DockerSandbox(args.image), source.read(512 * 1024 + 1), diff.read(32 * 1024 + 1))
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
    print(result["verdict"], result["reason"])
    raise SystemExit(result["verdict"] != "VERIFIED")
