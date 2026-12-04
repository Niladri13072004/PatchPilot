"""Isolated API for browser integration tests, with a real persisted fixture report."""

import os
import sys
from contextlib import nullcontext
from difflib import unified_diff
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import UUID, uuid4
from unittest.mock import patch

import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from patchpilot.api import PreviewPolicy, create_app
from patchpilot.fixture import load_fixture, sha256
from patchpilot.github import PublicIssue, PublicRepository
from patchpilot.intake_schema import metadata as intake_schema
from patchpilot.repair import evaluate_repair
from patchpilot.repair_target import targets
from patchpilot.repository_inventory import inventory
from patchpilot.worker import analyze_prepared_workspace
from patchpilot.worker_schema import metadata as worker_schema
from patchpilot.worker_store import WorkerStore
from test_worker_lifecycle import IMAGE, TestSandbox
from test_repository_context import GOLDEN


ISSUE_URL = "https://github.com/jhehuang/jcode/issues/2417"
OTHER_URL = "https://github.com/jhehuang/jcode/issues/2430"
ISSUES = {
    ISSUE_URL: (2417, "TypeScript SDK corrupts UTF-8 characters split across NDJSON chunks"),
    OTHER_URL: (2430, "Older clients cannot find a compatible release"),
}


class BrowserGitHub:
    def resolve(self, url, ref):
        number, title = ISSUES[url]
        return PublicIssue(42, "jhehuang/jcode", number, url, title, "open", ref or "main", "1" * 40)


def seed(app, store):
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000)) as client:
        preview = client.post("/api/v1/local-fixture-preflight")
        preview.raise_for_status()
        selected = preview.json()
        created = client.post("/api/v1/repairs", headers={"Idempotency-Key": "browser-fixture"},
                              json={"preflight_id": selected["preflight_id"],
                                    "confirmed_base_commit_sha": selected["base_commit_sha"],
                                    "authorize_execution": True})
        created.raise_for_status()

    lease, _ = store.claim(uuid4())
    source, _, _ = load_fixture()
    patched = source.replace("return count // capacity", "return (count + capacity - 1) // capacity")
    candidate = "".join(unified_diff(source.splitlines(keepends=True), patched.splitlines(keepends=True),
                                     "a/cartons.py", "b/cartons.py"))
    with patch("patchpilot.repair.propose", return_value={"unified_diff": candidate, "model": "test/model"}):
        report, diff = evaluate_repair(
            TestSandbox(), job_id=lease.job_id.hex, lease_generation=lease.generation,
            on_attempt=lambda attempt, diff: store.record_attempt(lease, attempt, diff),
        )
    store.finish(lease, report, diff)
    assert store.details("local-operator", UUID(created.json()["session_id"]))["report"]["verdict"] == "VERIFIED"


def seed_repository_intelligence(store):
    repository = PublicRepository(73, "test/ri4-studio", "main", "7" * 40)
    owner, preview = "local-operator", uuid4()
    store.save_preflight({
        "id": preview, "principal_id": owner, "github_repository_id": repository.repository_id,
        "repository": repository.repository, "issue_number": 4,
        "issue_url": "https://github.com/test/ri4-studio/issues/4", "issue_title": "Repository context fixture",
        "target_ref": repository.target_ref, "base_commit_sha": repository.base_commit_sha,
        "mode": "LOCAL_SELF_HOSTED", "policy_sha256": "2" * 64, "provider_disclosure_sha256": "3" * 64,
    })
    session = store.enqueue(owner, store.preview(owner, preview), "browser-ri4", "4" * 64,
                            {"sandbox_image_digest": IMAGE}, {})["session_id"]
    lease, _ = store.claim(uuid4())
    attempt = uuid4()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        fixture = GOLDEN["mixed"]["files"]
        for path, text in fixture.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode())
        store.reserve_workspace(lease, attempt, root, repository)
        store.workspace_lease(lease, attempt, {"DOWNLOADING"}, "IN_USE")
        info = root.stat()
        workspace = {"attempt_id": attempt, "session_id": session, **vars(repository), "path": str(root),
                     "root_identity": (info.st_dev, info.st_ino),
                     "verified_files": {path: sha256(text.encode()) for path, text in fixture.items()}}
        # Only the browser test's synthetic reader input varies on Windows. Real
        # Linux CI uses confinement. Both use the worker, isolated parsers and store.
        access = (nullcontext() if sys.platform.startswith("linux") else
                  patch("patchpilot.ast_engine.inventory", return_value=inventory(root, secure=False)))
        with access:
            analyze_prepared_workspace(workspace, lambda: None, store, lease)
    store.workspace_lease(lease, attempt, {"IN_USE"}, "CLEANED")
    store.finish(lease, None, None, "REPOSITORY_REPAIR_NOT_SUPPORTED")
    assert store.details(owner, session)["analysis"]["result"]["repository_context"]["documentation"]["documents"]


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        engine = create_engine(f"sqlite:///{Path(directory) / 'browser.db'}")
        intake_schema.create_all(engine)
        targets.create(engine)
        worker_schema.create_all(engine)
        store = WorkerStore(engine)
        os.environ["PATCHPILOT_LOCAL_FIXTURE"] = "1"
        os.environ["PATCHPILOT_SANDBOX_IMAGE"] = f"python@{IMAGE}"
        app = create_app(BrowserGitHub(), PreviewPolicy(), store)
        try:
            seed(app, store)
            seed_repository_intelligence(store)
            uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PATCHPILOT_BROWSER_API_PORT", "8009")),
                        proxy_headers=False)
        finally:
            engine.dispose()
