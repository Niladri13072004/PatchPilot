"""Exercise proposal generation with a fresh authorized and disposable session."""

from argparse import ArgumentParser
from pathlib import Path
import json
import os
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from patchpilot import reproduction as ci
from patchpilot.analysis_report import SCHEMA_VERSION
from patchpilot.api import PreviewPolicy, create_app
from patchpilot.fixture import sha256
from patchpilot.github import GitHubClient, PublicRepository
from patchpilot.intake_schema import metadata as intake_schema
from patchpilot.proposal_store import ProposalStore
from patchpilot.repair_target import targets
from patchpilot.worker import prepared_workspace, reproduction_job
from patchpilot.worker_schema import metadata as worker_schema
from patchpilot.worker_store import WorkerStore


def replay_linux_analysis(store, lease, recorded):
    """Replay a retained, trusted CI result in the disposable acceptance database."""
    report = json.loads(recorded.read_text(encoding="utf-8"))
    result = {key: value for key, value in report["result"].items()
              if key not in {"provenance", "localization", "defect_localization"}}
    if (report["status"] != "COMPLETED" or report["base_commit_sha"] != ci.BASE_SHA
            or result.get("schema_version") != SCHEMA_VERSION):
        raise ValueError("Expected the retained Linux report for the approved commit")
    repository = PublicRepository(ci.REPOSITORY_ID, ci.REPOSITORY, ci.BASE_SHA, ci.BASE_SHA)
    with prepared_workspace(store, lease, repository, uuid4(),
                            pinned_file=("extension/content.js", ci.SOURCE_BLOB)) as (workspace, check):
        if (result["scope"] != workspace["scope"] or len(result["files"]) != 1
                or result["files"][0]["path"] != workspace["scope"]["path"]
                or result["files"][0]["source_sha256"] != workspace["scope"]["source_sha256"]):
            raise ValueError("The retained AST report does not match the verified pinned source")
        store.begin_repository_analysis(lease, workspace)
        check()
        store.finish_repository_analysis(lease, workspace, result)
    evidence = ci.collect(ci.configured_run(), lambda: store.workspace_target(lease))
    description = GitHubClient().issue_details(ci.ISSUE_URL, ci.BASE_SHA)["body"]
    return (*evidence, description)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--authorize-openrouter", action="store_true", required=True)
    parser.add_argument("--output", required=True, type=Path, help="New directory for the disposable database and evidence")
    parser.add_argument("--retained-linux-analysis", type=Path, help="Replay a trusted AST artifact from Linux CI")
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    os.environ.update(PATCHPILOT_WORKSPACE_ROOT=str(root / "workspaces"),
                      PATCHPILOT_2364_STATIC_ANALYSIS="1", PATCHPILOT_2364_PATCH_PROPOSALS="1")
    engine = create_engine(f"sqlite:///{(root / 'session.sqlite').as_posix()}")
    intake_schema.create_all(engine)
    targets.create(engine)
    worker_schema.create_all(engine)
    store = WorkerStore(engine)
    try:
        with TestClient(create_app(store=store, policy=PreviewPolicy()), base_url="http://localhost",
                        client=("127.0.0.1", 55000)) as client:
            response = client.post("/api/v1/reproductions/issue-2364", headers={"Idempotency-Key": str(uuid4())},
                json={"confirmed_base_commit_sha": ci.BASE_SHA, "authorize_execution": True,
                      "authorize_static_analysis": True})
            response.raise_for_status()
            session_id = UUID(response.json()["session_id"])
            lease, authorization = store.claim(uuid4(), reproduction_only=True)
            evidence = (replay_linux_analysis(store, lease, args.retained_linux_analysis)
                        if args.retained_linux_analysis else reproduction_job(store, lease, authorization))
            observed = store.finish_reproduction(lease, *evidence)
            assert observed["verdict"] == "REPRODUCED", observed["reason"]
            policy = client.get("/api/v1/patch-proposal-policy").json()
            path = f"/api/v1/repairs/{session_id}/proposals"
            queued = client.post(path, json={"authorize_provider": True, "policy_id": policy["policy_id"]})
            queued.raise_for_status()
            worker_result = ProposalStore(store).run_once()
            record, = client.get(path).json()["proposals"]
            assert worker_result == record
            (root / "proposal.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            assert record["status"] == "PROPOSED", record["reason"]
            diff = client.get(f"{path}/1/diff")
            diff.raise_for_status()
            assert sha256(diff.content) == record["patch_sha256"] == diff.headers["X-PatchPilot-Diff-SHA256"]
            assert diff.headers["X-PatchPilot-Verification-Status"] == "UNVERIFIED"
            assert client.get(f"{path}/1/diff?target_id=" + "0" * 64).status_code == 404
            assert client.get(f"/api/v1/repairs/{session_id}").json()["verdict"] is None
            (root / "proposal.patch").write_bytes(diff.content)
            print(json.dumps({
                "session_id": str(session_id), "generation": record["generation"], "version": record["version"],
                "patch_sha256": record["patch_sha256"], "verification_status": record["verification_status"],
                "model": record["report"]["model"], "provider_response_id": record["report"]["provider_response_id"],
                "affected_files": record["report"]["affected_files"],
            }))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
