from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from difflib import unified_diff
import json
import hashlib
import io
import os
import subprocess
import sys
import tarfile
from queue import Queue
from time import monotonic, sleep
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.pool import StaticPool

from patchpilot.access import COOKIE_NAME
from patchpilot.api import PreviewPolicy, create_app
from patchpilot.fixture import expected_git_diff, load_fixture, sha256
from patchpilot.fixture_git import BASE_COMMIT
from patchpilot.github import PublicRepository
from patchpilot.intake_schema import metadata as intake_schema, worker_jobs
from patchpilot.intake_store import IntakeError, database_engine
from patchpilot.repair import evaluate_repair
from patchpilot.repair_target import repair_target, targets
from patchpilot.sandbox import CheckResult, DockerSandbox
from patchpilot.worker_schema import artifacts, attempts, evaluations, metadata as worker_schema, outcomes, workspaces
from patchpilot.worker_store import WorkerStore, leases
from patchpilot.worker import prepared_workspace, reconcile_workspaces, run_job
from patchpilot.workspace import WorkspaceError, WorkspaceManager


IMAGE = "sha256:" + "a" * 64


class TestSandbox:
    image_digest = IMAGE
    image_id = "sha256:" + "b" * 64

    def check(self, revision, check, *, execution_binding, candidate=None, patched_source=None):
        source = revision.source if patched_source is None else patched_source
        fails = "return count // capacity" in source and "baseline_observed" in check
        observed = check["baseline_observed"] if fails else check["expected"]
        applied = sha256(expected_git_diff(revision.source, source)) if candidate is not None else None
        stdout = json.dumps({"observed": observed, "commit": revision.commit_sha, "source_sha256": sha256(source),
                             "applied_diff_sha256": applied})
        return CheckResult(check["id"], "FAILED" if fails else "PASSED", observed, sha256(source),
                           self.image_digest, self.image_id, int(fails), 1, execution_binding, uuid4().hex,
                           revision.commit_sha, applied, stdout, "")


class WorkerLifecycleTests(unittest.TestCase):
    def setUp(self):
        url = os.environ.get("PATCHPILOT_TEST_DATABASE_URL")
        if url:
            self.engine = database_engine(url)
            schema = "worker_test_" + uuid4().hex
            with self.engine.begin() as conn:
                conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            self.addCleanup(self.drop_schema, schema)

            @event.listens_for(self.engine, "checkout")
            def configure_path(connection, record, proxy):
                connection.execute(f"SET search_path TO {schema}")
                connection.commit()
        else:
            self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
            self.addCleanup(self.engine.dispose)
        intake_schema.create_all(self.engine)
        targets.create(self.engine)
        worker_schema.create_all(self.engine)
        self.store = WorkerStore(self.engine)
        self.client = TestClient(create_app(store=self.store), base_url="http://localhost",
                                 client=("127.0.0.1", 55000))
        self.addCleanup(self.client.close)
        self.worker = uuid4()
        resolver = patch("patchpilot.worker.GitHubClient.resolve_repository",
                         side_effect=lambda url, sha: PublicRepository(1, "test/cartons", sha, sha))
        resolver.start()
        self.addCleanup(resolver.stop)

    def drop_schema(self, schema):
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        self.engine.dispose()

    def queue(self, *, base=BASE_COMMIT, title="Partial cartons", principal="local-operator"):
        preview_id = uuid4()
        self.store.save_preflight({
            "id": preview_id, "principal_id": principal, "github_repository_id": 1,
            "repository": "test/cartons", "issue_number": 2, "issue_url": "https://github.com/test/cartons/issues/2",
            "issue_title": title, "target_ref": "main", "base_commit_sha": base,
            "mode": "LOCAL_SELF_HOSTED", "policy_sha256": "2" * 64, "provider_disclosure_sha256": "3" * 64,
        })
        return self.store.enqueue(
            principal, self.store.preview(principal, preview_id), str(preview_id), "4" * 64,
            {"sandbox_image_digest": IMAGE}, {},
        )["session_id"]

    def test_real_worker_prepares_authorized_pinned_source_and_cleans(self):
        session = self.queue()
        lease, authorization = self.store.claim(self.worker)
        contents = b"fixture source\n"
        blob = hashlib.sha1(b"blob 15\0" + contents, usedforsecurity=False).hexdigest()
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            entry = tarfile.TarInfo("repo/source.py")
            entry.size = len(contents)
            tar.addfile(entry, io.BytesIO(contents))
        tree = "b" * 40
        responses = [{"sha": BASE_COMMIT, "tree": {"sha": tree}},
                     {"sha": tree, "truncated": False, "tree": [
                         {"path": "source.py", "type": "blob", "mode": "100644",
                          "sha": blob, "size": len(contents)}]}]
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"PATCHPILOT_WORKSPACE_ROOT": folder}), \
                patch("patchpilot.workspace.GitHubClient._read_json", side_effect=responses) as fetch, \
                patch("patchpilot.workspace.build_opener") as opener, \
                patch("patchpilot.worker.repository_stage") as stage:
            opener.return_value.open.return_value = io.BytesIO(archive.getvalue())
            def next_stage(workspace, check, store, lease, authorization, sandbox):
                check()
                self.assertEqual(workspace["repository"], "test/cartons")
                self.assertEqual(workspace["base_commit_sha"], BASE_COMMIT)
                self.assertEqual((Path(workspace["path"]) / "source.py").read_bytes(), contents)
                return None, None, "STAGE_REACHED"
            stage.side_effect = next_stage
            self.assertEqual(run_job(self.store, lease, authorization, TestSandbox())[2], "STAGE_REACHED")
            self.assertIn(BASE_COMMIT, fetch.call_args_list[0].args[0])
            with self.engine.connect() as connection:
                record = connection.execute(select(workspaces).where(workspaces.c.job_id == lease.job_id)).mappings().one()
            self.assertEqual((record["session_id"], record["generation"], record["status"]),
                             (session, lease.generation, "CLEANED"))
            self.assertFalse(Path(stage.call_args.args[0]["path"]).exists())
            self.assertIn("WORKSPACE_PREPARED", [e["kind"] for e in self.store.events("local-operator", session, 0)[0]])

    def test_real_worker_reports_preparation_failure(self):
        self.queue()
        lease, authorization = self.store.claim(self.worker)
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"PATCHPILOT_WORKSPACE_ROOT": folder}), \
                patch("patchpilot.workspace.GitHubClient._read_json", side_effect=WorkspaceError("failed")):
            self.assertEqual(run_job(self.store, lease, authorization, TestSandbox())[2], "REPOSITORY_PREPARATION_FAILED")
            with self.engine.connect() as connection:
                self.assertEqual(connection.scalar(select(workspaces.c.status)), "CLEANED")

    def test_worker_rejects_repository_id_substitution(self):
        self.queue()
        lease, authorization = self.store.claim(self.worker)
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"PATCHPILOT_WORKSPACE_ROOT": folder}), \
                patch("patchpilot.worker.GitHubClient.resolve_repository", return_value=
                      PublicRepository(99, "test/cartons", BASE_COMMIT, BASE_COMMIT)), \
                patch("patchpilot.workspace.build_opener") as opener:
            self.assertEqual(run_job(self.store, lease, authorization, TestSandbox())[2], "REPOSITORY_PREPARATION_FAILED")
            opener.assert_not_called()

    def test_worker_recovery_retries_with_new_workspace(self):
        session = self.queue()
        lease, authorization = self.store.claim(self.worker)
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"PATCHPILOT_WORKSPACE_ROOT": folder}):
            manager = WorkspaceManager(Path(folder))
            attempt = uuid4()
            repo = PublicRepository(1, "test/cartons", "main", BASE_COMMIT)
            self.store.reserve_workspace(lease, attempt, manager.root, repo)
            path = manager._path(session, attempt)
            path.mkdir()
            (path / "identity.json").write_text(json.dumps({"session_id": session.hex, "attempt_id": attempt.hex}))
            (path / "archive.tar.gz").write_bytes(b"incomplete")
            with self.engine.begin() as connection:
                connection.execute(leases.update().where(leases.c.job_id == lease.job_id).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=5)))
            self.store.expire_leases()
            reconcile_workspaces(self.store, lease.job_id, lease.generation)
            self.store.reconciled(lease.job_id, lease.generation)
            replacement, authorization = self.store.claim(uuid4())
            self.assertGreater(replacement.generation, lease.generation)
            self.assertFalse(path.exists())
            with patch("patchpilot.workspace.GitHubClient._read_json", side_effect=WorkspaceError("fresh attempt")):
                self.assertEqual(run_job(self.store, replacement, authorization, TestSandbox())[2],
                                 "REPOSITORY_PREPARATION_FAILED")
            with self.engine.connect() as connection:
                records = connection.execute(select(workspaces).order_by(workspaces.c.generation)).mappings().all()
            self.assertEqual(len(records), 2)
            self.assertNotEqual(records[0]["attempt_id"], records[1]["attempt_id"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "confined repository analysis requires Linux")
    def test_worker_prepares_a_git_repository_and_searches_persisted_navigation(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            fixture = root / "fixture"
            fixture.mkdir()
            sources = {
                "src/retry.ts": b"import { policy } from './policy.js';\n"
                                b"export function retryDecision() { return policy; }\n",
                "src/policy.ts": b"export const policy = true;\n",
                "src/index.ts": b"export { retryDecision as decide } from './retry';\n",
            }
            for name, data in sources.items():
                path = fixture / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(data)

            def git(*args):
                return subprocess.check_output(["git", "-c", "core.autocrlf=false", "-C", str(fixture), *args])

            git("init", "-q", "--template=")
            git("add", "src")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "-c", "commit.gpgSign=false", "commit", "-qm", "Repository intelligence fixture")
            commit, tree = [git("rev-parse", revision).decode().strip() for revision in ("HEAD", "HEAD^{tree}")]
            entries = [{"path": name, "sha": git("rev-parse", f"HEAD:{name}").decode().strip(),
                        "size": len(data), "type": "blob", "mode": "100644"} for name, data in sources.items()]
            archive = git("archive", "--format=tar.gz", "--prefix=fixture/", commit)
            session = self.queue(base=commit, title="Retry decision fails")
            lease, authorization = self.store.claim(self.worker)
            with (
                patch.dict(os.environ, {"PATCHPILOT_WORKSPACE_ROOT": str(root / "workspaces")}),
                patch("patchpilot.workspace.GitHubClient._read_json", side_effect=[
                    {"sha": commit, "tree": {"sha": tree}}, {"sha": tree, "truncated": False, "tree": entries}]),
                patch("patchpilot.workspace.build_opener") as opener,
            ):
                opener.return_value.open.return_value = io.BytesIO(archive)
                outcome = run_job(self.store, lease, authorization, None)
            self.assertEqual(outcome, (None, None, "REPOSITORY_REPAIR_NOT_SUPPORTED"))
            self.store.finish(lease, *outcome)
            url = f"/api/v1/repairs/{session}/analysis"
            report = self.client.get(url).json()["analysis"]
            self.assertEqual((report["base_commit_sha"], report["status"]), (commit, "COMPLETED"))
            self.assertEqual(report["result"]["inventory"]["file_count"], len(sources))
            best = report["result"]["localization"][0]
            self.assertEqual((best["symbol"], best["line"]), ("retryDecision", 2))
            self.assertEqual(best["dependencies"][0]["to"], "src/policy.ts")
            self.assertEqual(best["dependents"][0]["kind"], "reexport")
            response = self.client.get(url + "/search", params={"q": "retryDecision"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.json()["hits"][0]["dependents"][0]["from"], "src/index.ts")
            self.assertEqual(self.client.get(url + "/search", params={"q": "retry", "target_id": "0" * 64}).status_code, 404)
            self.assertEqual(list((root / "workspaces").glob("patchpilot-*")), [])

    def test_crashed_process_releases_lock_but_recovery_waits_for_cleanup(self):
        from patchpilot.workspace import workspace_lock
        first = self.queue()
        lease, _ = self.store.claim(self.worker)
        self.queue()
        other, _ = self.store.claim(uuid4())
        self.assertNotEqual(other.job_id, lease.job_id)
        repo = PublicRepository(1, "test/cartons", "main", BASE_COMMIT)
        with TemporaryDirectory() as folder:
            manager = WorkspaceManager(Path(folder))
            attempt = uuid4()
            self.store.reserve_workspace(lease, attempt, manager.root, repo)
            path = manager._path(first, attempt)
            ready = manager.root / "ready"
            child = """
import sys
from pathlib import Path
from uuid import UUID
from patchpilot.workspace import WorkspaceManager, workspace_lock
root, session, attempt = Path(sys.argv[1]), UUID(sys.argv[2]), UUID(sys.argv[3])
manager = WorkspaceManager(root)
path = manager._path(session, attempt)
with workspace_lock(manager.root, session, attempt):
    manager._ownership(path).mkdir()
    path.mkdir()
    (path / 'archive.tar.gz').write_bytes(b'interrupted')
    (root / 'ready').touch()
    sys.stdin.buffer.read(1)
"""
            process = subprocess.Popen([sys.executable, "-B", "-c", child, folder, str(first), str(attempt)],
                                       stdin=subprocess.PIPE)
            try:
                deadline = monotonic() + 10
                while not ready.exists() and process.poll() is None and monotonic() < deadline:
                    sleep(0.02)
                self.assertTrue(ready.exists(), "worker child did not hold its lock")
                with self.assertRaises(WorkspaceError):
                    self.store.finish(lease, None, None, "EARLY")
                with self.engine.begin() as connection:
                    connection.execute(leases.update().where(leases.c.job_id == lease.job_id).values(
                        expires_at=datetime.now(UTC) - timedelta(seconds=5)))
                self.store.expire_leases()
                with self.assertRaises(WorkspaceError):
                    reconcile_workspaces(self.store, lease.job_id, lease.generation)
                self.store.reconciled(lease.job_id, lease.generation)
                self.assertIsNone(self.store.claim(uuid4()))
                self.assertTrue(path.exists())
                self.store.heartbeat(other)
                with workspace_lock(manager.root, uuid4(), uuid4()):
                    pass
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=10)
            reconcile_workspaces(self.store, lease.job_id, lease.generation)
            self.store.reconciled(lease.job_id, lease.generation)
            recovered, _ = self.store.claim(uuid4())
            self.assertEqual(recovered.generation, lease.generation + 1)
            self.assertFalse(path.exists())
            self.assertFalse(manager._ownership(path).exists())

    def test_worker_cancel_during_download_is_recovered(self):
        session = self.queue()
        lease, authorization = self.store.claim(self.worker)
        tree = "b" * 40
        responses = [{"sha": BASE_COMMIT, "tree": {"sha": tree}},
                     {"sha": tree, "truncated": False, "tree": []}]
        store = self.store
        class CancelOnRead(io.BytesIO):
            def read(self, size=-1):
                store.cancel("local-operator", session)
                return b"partial archive"
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"PATCHPILOT_WORKSPACE_ROOT": folder}), \
                patch("patchpilot.workspace.GitHubClient._read_json", side_effect=responses), \
                patch("patchpilot.workspace.build_opener") as opener:
            opener.return_value.open.return_value = CancelOnRead()
            with self.assertRaises(IntakeError) as error:
                run_job(self.store, lease, authorization, TestSandbox())
            self.assertEqual(error.exception.code, "STALE_LEASE")
            with self.engine.connect() as connection:
                record = connection.execute(select(workspaces)).mappings().one()
            self.assertEqual(record["status"], "DOWNLOADING")
            self.assertTrue(WorkspaceManager(Path(folder))._path(session, record["attempt_id"]).exists())
            reconcile_workspaces(self.store, lease.job_id, lease.generation)
            self.store.reconciled(lease.job_id, lease.generation)
            self.assertEqual(self.store.session("local-operator", session)["status"], "CANCELLED")
            self.assertFalse(WorkspaceManager(Path(folder))._path(session, record["attempt_id"]).exists())

    def test_workspace_lock_blocks_cleanup_and_stale_lease(self):
        self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        with TemporaryDirectory() as folder:
            manager = WorkspaceManager(Path(folder))

            def make_workspace(session, item, repository, *, lease_check):
                lease_check()
                path = manager._path(session, item)
                path.mkdir()
                (path / "identity.json").write_text(json.dumps({"session_id": session.hex, "attempt_id": item.hex}))
                return {"path": str(path)}

            with patch.object(manager, "_prepare", side_effect=make_workspace):
                with self.assertRaises(IntakeError):
                    repo = SimpleNamespace(repository_id=1, repository="test/cartons", target_ref="main", base_commit_sha=BASE_COMMIT)
                    with prepared_workspace(self.store, lease, repo, attempt, manager) as (result, check):
                        session = self.store.workspace_lease(lease, attempt, {"IN_USE"})["session_id"]
                        with self.assertRaises(WorkspaceError):
                            manager.cleanup(session, attempt)
                        with self.engine.begin() as connection:
                            connection.execute(leases.update().where(leases.c.job_id == lease.job_id).values(
                                expires_at=datetime.now(UTC) - timedelta(seconds=5)))
                        self.store.expire_leases()
                        with self.assertRaises(IntakeError):
                            check()
                        with self.assertRaises(WorkspaceError):
                            reconcile_workspaces(self.store, lease.job_id, lease.generation)
                        self.assertTrue(Path(result["path"]).exists())
            reconcile_workspaces(self.store, lease.job_id, lease.generation)
            reconcile_workspaces(self.store, lease.job_id, lease.generation)
            self.assertFalse(manager._path(session, attempt).exists())

    def test_failed_workspace_cleanup_remains_pending_for_recovery(self):
        self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        with TemporaryDirectory() as folder:
            manager = WorkspaceManager(Path(folder))

            def make_workspace(session, item, repository, *, lease_check):
                path = manager._path(session, item)
                path.mkdir()
                (path / "identity.json").write_text(json.dumps({"session_id": session.hex, "attempt_id": item.hex}))
                return {"path": str(path)}

            with patch.object(manager, "_prepare", side_effect=make_workspace), patch.object(
                manager, "_cleanup", side_effect=OSError("cleanup failed")
            ):
                with self.assertRaises(OSError):
                    repo = SimpleNamespace(repository_id=1, repository="test/cartons", target_ref="main", base_commit_sha=BASE_COMMIT)
                    with prepared_workspace(self.store, lease, repo, attempt, manager):
                        pass
            record = self.store.workspace_lease(lease, attempt, {"CLEANUP_PENDING"})
            self.assertTrue(manager._path(record["session_id"], attempt).exists())
            self.store.needs_cleanup(lease)
            reconcile_workspaces(self.store, lease.job_id, lease.generation)
            self.assertFalse(manager._path(record["session_id"], attempt).exists())

    def test_workspace_rejects_different_authorized_target(self):
        self.queue()
        lease, _ = self.store.claim(self.worker)
        repo = SimpleNamespace(repository_id=99, repository="other/repo", target_ref="main", base_commit_sha=BASE_COMMIT)
        with TemporaryDirectory() as folder:
            with self.assertRaises(IntakeError) as error:
                with prepared_workspace(self.store, lease, repo, uuid4(), WorkspaceManager(Path(folder))):
                    self.fail("Unauthorized workspace was prepared")
            self.assertEqual(error.exception.code, "WORKSPACE_TARGET_MISMATCH")

    def test_worker_loss_fences_old_generation_and_preserves_replay(self):
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        self.store.progress(lease, "BASELINE")
        self.assertEqual([row["sequence"] for row in self.store.events("local-operator", session, 1)[0]], [2, 3])
        with self.engine.begin() as connection:
            connection.execute(leases.update().where(leases.c.job_id == lease.job_id).values(
                expires_at=datetime.now(UTC) - timedelta(seconds=5),
            ))
        self.store.expire_leases()
        self.assertIsNone(self.store.claim(uuid4()))
        for operation in (lambda: self.store.heartbeat(lease), lambda: self.store.progress(lease, "VERIFYING_PATCH"),
                          lambda: self.store.finish(lease, None, None)):
            with self.assertRaisesRegex(IntakeError, "no longer owns"):
                operation()
        self.store.reconciled(lease.job_id, lease.generation)
        recovered, _ = self.store.claim(uuid4())
        self.assertEqual(recovered.generation, lease.generation + 1)
        self.store.finish(recovered, None, None, "TEST_FAILURE")
        base = f"/api/v1/repairs/{session}"
        response = self.client.get(f"{base}/events?after=0", headers={"Last-Event-ID": "3"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([line for line in response.text.splitlines() if line.startswith("id:")],
                         ["id: 4", "id: 5", "id: 6", "id: 7"])
        self.assertEqual(self.client.get(f"{base}/events?after=9999").status_code, 422)
        self.assertEqual(self.client.get(f"{base}/events?after=7").text, "")
        with self.assertRaisesRegex(IntakeError, "not found"):
            self.store.events("different-operator", session, 0)

    def test_recovery_does_not_publish_a_lost_workers_staged_candidate(self):
        session = self.queue()
        lost, _ = self.store.claim(self.worker)
        source, _, _ = load_fixture()
        patched = source.replace("count // capacity", "(count + capacity - 1) // capacity")
        candidate = "".join(unified_diff(source.splitlines(keepends=True), patched.splitlines(keepends=True),
                                         "a/cartons.py", "b/cartons.py"))

        def evaluate(lease):
            return evaluate_repair(TestSandbox(), job_id=lease.job_id.hex, lease_generation=lease.generation,
                                   on_attempt=lambda attempt, diff: self.store.record_attempt(lease, attempt, diff))

        with patch("patchpilot.repair.propose", return_value={"unified_diff": candidate, "model": "test/model"}):
            lost_report, lost_bytes = evaluate(lost)
            with self.engine.begin() as connection:
                connection.execute(leases.update().where(leases.c.job_id == lost.job_id).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=5),
                ))
            self.store.expire_leases()
            self.assertIsNone(self.store.claim(uuid4()))
            self.assertIsNone(self.store.details("local-operator", session).get("report"))
            self.store.reconciled(lost.job_id, lost.generation)
            replacement, _ = self.store.claim(uuid4())
            confirmed_report, confirmed_bytes = evaluate(replacement)

        with self.assertRaisesRegex(IntakeError, "no longer owns"):
            self.store.finish(lost, lost_report, lost_bytes)
        with self.assertRaises(ValueError):
            self.store.finish(replacement, lost_report, lost_bytes)
        self.store.finish(replacement, confirmed_report, confirmed_bytes)
        published = self.store.details("local-operator", session)["report"]
        self.assertEqual(published["attempt"]["id"], confirmed_report["attempt"]["id"])
        self.assertNotEqual(published["attempt"]["id"], lost_report["attempt"]["id"])
        with self.assertRaises(IntakeError):
            self.store.diff("local-operator", session, lost_report["attempt"]["id"])

    def test_running_cancel_fences_results_before_cleanup_then_finishes(self):
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        self.store.progress(lease, "VERIFYING_PATCH")
        base = f"/api/v1/repairs/{session}"
        response = self.client.post(f"{base}/cancel")
        self.assertEqual(response.json()["status"], "CANCELLING")
        with self.assertRaises(IntakeError):
            self.store.finish(lease, None, None)
        self.assertEqual(self.store.cleanup_targets(), [(lease.job_id, lease.generation)])
        self.store.reconciled(lease.job_id, lease.generation)
        final = self.client.get(base).json()
        self.assertEqual(final["status"], "CANCELLED")
        self.assertIsNone(final["verdict"])
        self.assertIn("CANCELLATION_REQUESTED", self.client.get(f"{base}/events").text)

    def test_result_and_terminal_event_roll_back_together(self):
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        source, _, _ = load_fixture()
        patched = source.replace("count // capacity", "(count + capacity - 1) // capacity")
        candidate = "".join(unified_diff(source.splitlines(keepends=True), patched.splitlines(keepends=True),
                                         "a/cartons.py", "b/cartons.py"))
        with patch("patchpilot.repair.propose", return_value={"unified_diff": candidate, "model": "test/model"}):
            report, diff = evaluate_repair(TestSandbox(), job_id=lease.job_id.hex, lease_generation=lease.generation,
                                           on_attempt=lambda attempt, diff: self.store.record_attempt(lease, attempt, diff))
        with self.engine.connect() as connection:
            self.assertEqual(connection.scalar(select(attempts.c.candidate).where(attempts.c.job_id == lease.job_id)), diff)
            self.assertIsNone(connection.scalar(select(evaluations.c.report).where(evaluations.c.job_id == lease.job_id)))
        with self.assertRaises(ValueError):
            self.store.finish(lease, {**report, "tests": []}, diff)
        wrong_test = {**report["tests"][1], "run_id": report["tests"][0]["run_id"]}
        with self.assertRaises(ValueError):
            self.store.finish(lease, {**report, "verdict": "UNVERIFIED", "reason": "PROVENANCE_MISMATCH",
                                      "tests": [report["tests"][0], wrong_test, *report["tests"][2:]]}, diff)
        with self.assertRaises(ValueError):
            self.store.finish(lease, report, b"other attempt")
        with patch.object(self.store, "_change", side_effect=RuntimeError("abort state transition")):
            with self.assertRaises(RuntimeError):
                self.store.finish(lease, report, diff)
        self.assertEqual(self.store.details("local-operator", session)["status"], "RUNNING")
        self.store.finish(lease, report, diff)
        terminal = self.store.session("local-operator", session)
        self.store.finish(lease, report, diff)
        self.assertEqual(self.store.session("local-operator", session), terminal)
        with self.assertRaises(IntakeError):
            self.store.finish(lease, report, b"updated bytes")
        base = f"/api/v1/repairs/{session}"
        self.assertEqual(self.client.get(base).json()["verdict"], "VERIFIED")
        self.assertEqual(self.client.get(f"{base}/diff").content, diff)
        with self.engine.begin() as connection:
            connection.execute(artifacts.update().values(content=b"changed"))
        self.assertEqual(self.client.get(f"{base}/diff").status_code, 409)
        with self.engine.begin() as connection:
            connection.execute(artifacts.update().values(expires_at=datetime.now(UTC) - timedelta(seconds=5)))
        self.store.purge()
        self.assertEqual(self.client.get(f"{base}/diff").status_code, 410)
        self.assertTrue(self.client.get(base).json()["diff_expired"])

    def complete_fixture_evidence(self):
        lease, _ = self.store.claim(self.worker)
        source, _, _ = load_fixture()
        patched = source.replace("count // capacity", "(count + capacity - 1) // capacity")
        candidate = "".join(unified_diff(source.splitlines(keepends=True), patched.splitlines(keepends=True),
                                         "a/cartons.py", "b/cartons.py"))
        with patch("patchpilot.repair.propose", return_value={"unified_diff": candidate, "model": "test/model"}):
            report, diff = evaluate_repair(TestSandbox(), job_id=lease.job_id.hex, lease_generation=lease.generation,
                                           on_attempt=lambda attempt, diff: self.store.record_attempt(lease, attempt, diff))
        self.store.finish(lease, report, diff)
        return lease, report, diff

    def test_report_and_artifact_reads_require_exact_target_and_session(self):
        session_id = self.queue()
        lease, report, diff = self.complete_fixture_evidence()
        other_session = self.queue()

        base = f"/api/v1/repairs/{session_id}"
        target = self.client.get(base).json()["target"]
        self.assertEqual(target, repair_target(1, "test/cartons", 2, "https://github.com/test/cartons/issues/2",
                                               "main", BASE_COMMIT))
        history = self.client.get("/api/v1/repairs").json()["sessions"]
        self.assertEqual({entry["session_id"]: entry["status"] for entry in history},
                         {str(session_id): "COMPLETED", str(other_session): "QUEUED"})
        self.assertEqual(self.store.history("different-operator", offset=0, limit=10), [])

        artifact_id = report["attempt"]["id"]
        wrong_issue = repair_target(1, "test/cartons", 3, "https://github.com/test/cartons/issues/3", "main", BASE_COMMIT)
        wrong_revision = repair_target(1, "test/cartons", 2, target["issue_url"], "other", "c" * 40)
        wrong_repository = repair_target(42, "another/cartons", 2, "https://github.com/another/cartons/issues/2",
                                         "main", BASE_COMMIT)
        for wrong in (wrong_issue, wrong_revision, wrong_repository):
            for suffix in ("", "/tests", "/events", "/diff", f"/artifacts/{artifact_id}"):
                with self.subTest(target=wrong["target_id"], endpoint=suffix):
                    response = self.client.get(f"{base}{suffix}", params={"target_id": wrong["target_id"]})
                    self.assertEqual(response.status_code, 404)
                    self.assertEqual(response.json()["error"]["code"], "REPAIR_TARGET_MISMATCH")
        response = self.client.get(f"/api/v1/repairs/{other_session}/artifacts/{artifact_id}",
                                   params={"target_id": target["target_id"]})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(f"{base}/artifacts/{artifact_id}",
                                         params={"target_id": target["target_id"]}).content, diff)

        foreign_attempt = {**report["attempt"], "job_id": uuid4().hex}
        with self.engine.begin() as connection:
            connection.execute(evaluations.update().where(evaluations.c.job_id == lease.job_id)
                               .values(report={**report, "attempt": foreign_attempt}))
        self.assertEqual(self.client.get(base).json()["error"]["code"], "EVIDENCE_SCOPE_MISMATCH")
        self.assertEqual(self.client.get(f"{base}/diff").status_code, 409)

    def test_hosted_visitors_cannot_read_or_cancel_each_others_evidence(self):
        judge_code = "test visitor sign-in code"
        with patch.dict(os.environ, {"PATCHPILOT_JUDGE_CODE":judge_code,
                                     "PATCHPILOT_VISITOR_SIGNING_KEY":"test-signing-key-used-only-in-tests"}):
            app = create_app(store=self.store, policy=PreviewPolicy(mode="HOSTED_ALLOWLIST"))
        options = {"base_url":"https://localhost", "client":("127.0.0.1", 55000)}
        with TestClient(app, **options) as owner, TestClient(app, **options) as stranger:
            for visitor in (owner, stranger):
                visitor.post("/api/v1/judge-access", json={"code":judge_code}).raise_for_status()
            owner_id = owner.cookies[COOKIE_NAME].split(".", 1)[0]
            stranger_id = stranger.cookies[COOKIE_NAME].split(".", 1)[0]
            self.assertNotEqual(owner_id, stranger_id)
            session_id = self.queue(principal=owner_id)
            _, report, diff = self.complete_fixture_evidence()
            other_session = self.queue(principal=stranger_id)
            base = f"/api/v1/repairs/{session_id}"
            target_id = owner.get(base).json()["target"]["target_id"]
            artifact = f"/artifacts/{report['attempt']['id']}"
            self.assertEqual(owner.get(base + artifact, params={"target_id":target_id}).content, diff)
            self.assertEqual(owner.get(base + "/tests", params={"target_id":target_id}).status_code, 200)
            self.assertEqual(owner.get(base + "/events", params={"target_id":target_id}).status_code, 200)
            for suffix in ("", "/tests", "/events", "/diff", artifact, "/analysis", "/reproduction", "/proposals"):
                with self.subTest(endpoint=suffix):
                    response = stranger.get(base + suffix, params={"target_id":target_id})
                    self.assertEqual(response.status_code, 404)
                    self.assertNotIn(diff, response.content)
            self.assertEqual(stranger.post(base + "/cancel", params={"target_id":target_id}).status_code, 404)
            self.assertEqual(stranger.get(f"/api/v1/repairs/{other_session}{artifact}").status_code, 404)
            sessions = stranger.get("/api/v1/repairs").json()["sessions"]
            self.assertEqual([row["session_id"] for row in sessions], [str(other_session)])

    def test_expired_session_is_unavailable_and_purged(self):
        session = self.queue()
        self.store.cancel("local-operator", session)
        with self.engine.begin() as connection:
            connection.execute(outcomes.update().values(completed_at=datetime.now(UTC) - timedelta(days=31)))
        base = f"/api/v1/repairs/{session}"
        self.assertEqual(self.client.get(base).status_code, 410)
        self.assertEqual(self.client.get(f"{base}/events").json()["error"]["code"], "REPAIR_EXPIRED")
        self.store.purge()
        self.assertEqual(self.client.get(base).status_code, 404)

    def test_blocked_postgres_writer_reads_event_sequence_after_job_lock(self):
        if self.engine.dialect.name != "postgresql":
            self.skipTest("requires PostgreSQL row locks")
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        backend_ids = Queue()

        def competing_writer():
            with self.engine.begin() as connection:
                backend_ids.put(connection.scalar(select(func.pg_backend_pid())))
                row = self.store._job(connection, worker_jobs.c.id == lease.job_id)
                self.store._change(connection, row, "RUNNING", "LEASED", "SECOND_TEST_EVENT")

        with ThreadPoolExecutor(max_workers=1) as executor:
            with self.engine.begin() as connection:
                row = self.store._job(connection, worker_jobs.c.id == lease.job_id)
                competing = executor.submit(competing_writer)
                backend_id = backend_ids.get(timeout=5)
                deadline = monotonic() + 5
                while not connection.scalar(select(func.cardinality(func.pg_blocking_pids(backend_id)))):
                    self.assertLess(monotonic(), deadline, "competing writer did not block on the job row")
                    sleep(0.01)
                self.store._change(connection, row, "RUNNING", "LEASED", "FIRST_TEST_EVENT")
            competing.result(timeout=5)
        events, done = self.store.events("local-operator", session, 2)
        self.assertFalse(done)
        self.assertEqual([(row["sequence"], row["kind"]) for row in events],
                         [(3, "FIRST_TEST_EVENT"), (4, "SECOND_TEST_EVENT")])

    @unittest.skipUnless(os.environ.get("PATCHPILOT_TEST_REAL_RUNTIME") == "1", "requires the isolated Linux engine")
    def test_physical_worker_replays_frozen_candidate_and_publishes_proof(self):
        with patch.dict(os.environ, {"PATCHPILOT_LOCAL_FIXTURE": "1", "PATCHPILOT_MODE": "LOCAL_SELF_HOSTED"}):
            client = self.enterContext(TestClient(create_app(store=self.store), base_url="http://localhost",
                                                  client=("127.0.0.1", 55000)))
            preflight = client.post("/api/v1/local-fixture-preflight")
            self.assertEqual(preflight.status_code, 200, preflight.text)
            authorized = client.post("/api/v1/repairs", headers={"Idempotency-Key": "physical-verification"},
                                     json={"preflight_id": preflight.json()["preflight_id"],
                                           "confirmed_base_commit_sha": BASE_COMMIT, "authorize_execution": True})
            self.assertEqual(authorized.status_code, 202, authorized.text)
            session = authorized.json()["session_id"]
        lease, authorization = self.store.claim(self.worker)
        scope = f"{lease.job_id.hex}-{lease.generation}"
        sandbox = DockerSandbox(os.environ["PATCHPILOT_SANDBOX_IMAGE"], scope=scope)
        self.addCleanup(sandbox.reconcile, scope)
        source, _, _ = load_fixture()
        patched = source.replace("count // capacity", "(count + capacity - 1) // capacity")
        candidate = "".join(unified_diff(source.splitlines(keepends=True), patched.splitlines(keepends=True),
                                         "a/cartons.py", "b/cartons.py"))
        with patch("patchpilot.repair.propose", return_value={"unified_diff": candidate, "model": "test/model"}):
            report, diff, error = run_job(self.store, lease, authorization, sandbox)
        self.assertIsNone(error)
        self.assertEqual(report["verdict"], "VERIFIED", report)
        self.assertEqual(diff, candidate.encode())
        self.assertEqual([r["exit_code"] for r in report["tests"]], [1, 0, 0, 0])
        self.store.finish(lease, report, diff)
        snapshot = self.client.get(f"/api/v1/repairs/{session}").json()
        manifest = snapshot["report"]["verification"]
        self.assertEqual(manifest["computed_verdict"], "VERIFIED")
        self.assertEqual(manifest["candidate_diff_sha256"], sha256(diff))
        self.assertNotIn(manifest["discovery_run_id"], {run["run_id"] for run in manifest["runs"]})
        self.assertEqual(sandbox._names("--filter", f"label=studio.patchpilot.scope={scope}"), [])

    @unittest.skipUnless(os.environ.get("PATCHPILOT_TEST_REAL_RUNTIME") == "1", "requires the isolated Linux engine")
    def test_live_container_cleanup_gates_cancellation_and_worker_recovery(self):
        for terminate in ("cancel", "worker_loss"):
            with self.subTest(terminate=terminate):
                session = self.queue()
                lease, _ = self.store.claim(self.worker)
                scope = f"{lease.job_id.hex}-{lease.generation}"
                sandbox = DockerSandbox(os.environ["PATCHPILOT_SANDBOX_IMAGE"], scope=scope)
                self.addCleanup(sandbox.reconcile, scope)
                label = f"studio.patchpilot.scope={scope}"
                name = f"patchpilot-fixture-{uuid4().hex}"
                command = sandbox._docker(
                    "run", "--detach", "--name", name, "--pull=never", "--label", label,
                    "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                    "--user=65534:65534", "--memory=128m", "--memory-swap=128m", "--pids-limit=32", "--cpus=0.5",
                    "--log-driver=none", sandbox.image_id, "python", "-I", "-B", "-c",
                    "from time import sleep; sleep(60)", timeout=30,
                )
                self.assertEqual(command.returncode, 0)
                self.store.progress(lease, "VERIFYING_PATCH")
                if terminate == "cancel":
                    self.store.cancel("local-operator", session)
                    waiting, finished = "CANCELLING", "CANCELLED"
                else:
                    with self.engine.begin() as connection:
                        connection.execute(leases.update().where(leases.c.job_id == lease.job_id).values(
                            expires_at=datetime.now(UTC) - timedelta(seconds=5),
                        ))
                    self.store.expire_leases()
                    waiting, finished = "RECOVERING", "QUEUED"
                self.assertEqual(self.store.session("local-operator", session)["status"], waiting)
                self.assertIsNone(self.store.claim(uuid4()))
                with self.assertRaises(IntakeError):
                    self.store.heartbeat(lease)
                active = sandbox._docker("inspect", "--format", "{{.State.Running}}", name, timeout=15)
                self.assertEqual(active.stdout.strip(), "true")
                sandbox.reconcile(scope)
                self.assertEqual(sandbox._names("--filter", f"label={label}"), [])
                self.store.reconciled(lease.job_id, lease.generation)
                self.assertEqual(self.store.session("local-operator", session)["status"], finished)
                if terminate == "worker_loss":
                    replacement, _ = self.store.claim(uuid4())
                    self.assertGreater(replacement.generation, lease.generation)
                    self.store.finish(replacement, None, None, "TEST_COMPLETE")
