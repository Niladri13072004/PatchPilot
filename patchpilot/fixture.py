"""Read and validate the single curated Python fixture."""

import ast
import difflib
import hashlib
import json
from pathlib import Path


FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "cartons"
TARGET = "cartons.py"
MAX_DIFF_BYTES = 4096
APPROVED_SNAPSHOT = "18340f6d369a86f540b5acae4ff7d2cffedc78930d32cb58d64168bf2945a96b"


class PatchRejected(ValueError):
    """A candidate did not meet the fixture's edit policy."""


def sha256(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def load_fixture() -> tuple[str, dict, str]:
    source = (FIXTURE_PATH / TARGET).read_text(encoding="utf-8")
    profile = json.loads((FIXTURE_PATH / "checks.json").read_text(encoding="utf-8"))
    snapshot = sha256(canonical_json({TARGET: source, "checks.json": profile}))
    if snapshot != APPROVED_SNAPSHOT:
        raise PatchRejected("Fixture inputs do not match the approved snapshot")
    return source, profile, snapshot


def target_symbol(source: str) -> dict:
    function, = ast.parse(source).body
    if not isinstance(function, ast.FunctionDef) or function.name != "cartons_for":
        raise PatchRejected("Fixture target does not match its configured symbol")
    return {
        "path": TARGET,
        "symbol": function.name,
        "line_start": function.lineno,
        "line_end": function.end_lineno,
    }


def validate_candidate(source: str, diff: str) -> str:
    if len(diff.encode("utf-8")) > MAX_DIFF_BYTES or not diff.endswith("\n"):
        raise PatchRejected("Candidate diff must be a bounded, newline-terminated patch")
    old_lines = source.splitlines(keepends=True)
    rows = diff.splitlines(keepends=True)
    if rows[:1] == [f"diff --git a/{TARGET} b/{TARGET}\n"]:
        rows = rows[1:]
    if rows[:2] != [f"--- a/{TARGET}\n", f"+++ b/{TARGET}\n"]:
        raise PatchRejected("Candidate can change only the approved fixture file")
    body = rows[2:]
    removed = [line[1:] for line in body if line.startswith("-")]
    added = [line[1:] for line in body if line.startswith("+")]
    if (len(removed) != 1 or len(added) != 1
            or removed[0] != old_lines[-1] or "#" in added[0]):
        raise PatchRejected("Candidate must replace only the return statement")

    updated = "".join([*old_lines[:-1], added[0]])
    for context in (0, 1, 2, 3):
        expected = list(difflib.unified_diff(
            old_lines, updated.splitlines(keepends=True),
            f"a/{TARGET}", f"b/{TARGET}", n=context,
        ))
        if rows == expected:
            break
    else:
        raise PatchRejected("Candidate diff does not apply to the exact fixture snapshot")

    try:
        function, = ast.parse(updated).body
        statements = function.body
    except (SyntaxError, ValueError, AttributeError):
        raise PatchRejected("Candidate has invalid Python syntax or structure") from None
    if len(statements) != 2 or not isinstance(statements[-1], ast.Return):
        raise PatchRejected("Candidate must preserve the function and its docstring")

    for node in ast.walk(statements[-1]):
        if isinstance(node, ast.Name) and node.id in {"count", "capacity"}:
            continue
        if isinstance(node, ast.Constant) and type(node.value) is int and 0 <= node.value <= 1000:
            continue
        if type(node) in {ast.Return, ast.Load, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod}:
            continue
        raise PatchRejected("Candidate may use only arithmetic on the two fixture inputs")
    return updated


def expected_git_diff(source: str, updated: str) -> str:
    """Expected full-index Git diff for the approved single-file arithmetic change."""
    def blob_id(content: str) -> str:
        data = content.encode("utf-8")
        return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data, usedforsecurity=False).hexdigest()

    body = difflib.unified_diff(source.splitlines(keepends=True), updated.splitlines(keepends=True),
                               f"a/{TARGET}", f"b/{TARGET}", n=3)
    return f"diff --git a/{TARGET} b/{TARGET}\nindex {blob_id(source)}..{blob_id(updated)} 100644\n" + "".join(body)
