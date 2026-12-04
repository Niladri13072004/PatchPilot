import hashlib
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch
from uuid import UUID, uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from patchpilot import reproduction as ci
from patchpilot.api import create_app
from patchpilot.ast_engine import parse_file
from patchpilot.analysis_report import analysis_report
from patchpilot.github import PublicIssue
from patchpilot.github import PublicRepository
from patchpilot.intake_schema import metadata as intake_schema, worker_jobs
from patchpilot.intake_store import IntakeError, now
from patchpilot.repair_target import targets
from patchpilot.worker import reproduction_job
from patchpilot.worker_schema import leases, metadata as worker_schema, reproduction_reports, repository_analyses
from patchpilot.worker_store import WorkerStore
import test_worker_lifecycle


APPROVED = ci.ApprovedRun(4200, 'a' * 40)
ISSUE = PublicIssue(ci.REPOSITORY_ID, ci.REPOSITORY, ci.ISSUE_NUMBER, ci.ISSUE_URL,
                    'Bridge history retry', 'open', ci.BASE_SHA, ci.BASE_SHA)
REQUEST = {'confirmed_base_commit_sha': ci.BASE_SHA, 'authorize_execution': True}
ENDPOINT = '/api/v1/reproductions/issue-2364'


def artifact(counts=(0, 1, 1, 1, 1, 0), *, source='b' * 64, **changes):
    report = {'repository': ci.REPOSITORY, 'issue_number': ci.ISSUE_NUMBER,
              'base_commit_sha': ci.BASE_SHA, 'source_blob_sha': ci.SOURCE_BLOB,
              'source_sha256': source, 'harness_sha256': 'c' * 64, 'controller_sha': APPROVED.controller_sha,
              'run_id': APPROVED.run_id, 'run_attempt': 1, 'exit_code': 0, 'stderr': '',
              'environment': {'os': 'Linux', 'architecture': 'x86_64', 'kernel': 'test', 'image_id': 'sha256:'+'d'*64},
              'stdout': json.dumps({'source_sha256': source, 'node': 'v22.1.2', 'scenarios': [
                {'name': name, 'expected': expected, 'actual': actual}
                for (name, expected), actual in zip(ci.CASE_EXPECTATIONS, counts)]})}
    stream = io.BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr('report.json', json.dumps({**report, **changes}))
    raw = stream.getvalue()
    return raw, 'sha256:' + hashlib.sha256(raw).hexdigest()


class EvidenceTests(unittest.TestCase):
    def test_recomputes_verdict_with_controls_and_requires_all_cases(self):
        for counts, verdict in [((0, 1, 1, 1, 1, 0), 'REPRODUCED'), ((0, 0, 0, 0, 1, 0), 'NOT_REPRODUCED'),
                                ((1, 1, 1, 1, 1, 0), 'BLOCKED')]:
            with self.subTest(counts=counts):
                self.assertEqual(ci.validate_archive(*artifact(counts), APPROVED, 1)[0], verdict)
        with self.assertRaises(ci.EvidenceBlocked):
            ci.validate_archive(*artifact((0,)), APPROVED, 1)

    def test_digest_commit_and_run_attempt_are_required(self):
        good, _ = artifact()
        with self.assertRaises(ci.EvidenceBlocked):
            ci.validate_archive(good, 'sha256:'+'0'*64, APPROVED, 1)
        with self.assertRaises(ci.EvidenceBlocked):
            ci.validate_archive(*artifact(base_commit_sha='f'*40), APPROVED, 1)
        with self.assertRaises(ci.EvidenceBlocked):
            ci.validate_archive(*artifact(), APPROVED, 2)

    def test_collect_rejects_untrusted_head_before_download(self):
        with patch('patchpilot.reproduction._api', return_value={'id': APPROVED.run_id, 'head_sha': 'f'*40}), \
             patch('patchpilot.reproduction._archive') as download:
            self.assertEqual(ci.collect(APPROVED, lambda: None)[:2], ('BLOCKED', 'CI_RUN_IDENTITY_INVALID'))
        download.assert_not_called()


class ReproductionLifecycleTests(unittest.TestCase):
    drop_schema = test_worker_lifecycle.WorkerLifecycleTests.drop_schema

    def setUp(self):
        if os.environ.get('PATCHPILOT_TEST_DATABASE_URL'):
            test_worker_lifecycle.WorkerLifecycleTests.setUp(self)
        else:
            folder = self.enterContext(TemporaryDirectory())
            self.engine = create_engine('sqlite:///' + str(Path(folder) / 'state.db'))
            self.addCleanup(self.engine.dispose)
            intake_schema.create_all(self.engine)
            targets.create(self.engine)
            worker_schema.create_all(self.engine)
            self.store = WorkerStore(self.engine)
        self.enterContext(patch('patchpilot.reproduction.configured_run', return_value=APPROVED))
        self.github = Mock()
        self.github.resolve.return_value = ISSUE
        self.client = self.enterContext(TestClient(create_app(client=self.github, store=self.store),
                                        base_url='http://localhost', client=('127.0.0.1', 55000)))

    def submit(self, key='issue2364', **patch_fields):
        return self.client.post(ENDPOINT, headers={'Idempotency-Key': key}, json={**REQUEST, **patch_fields})

    def test_authorization_and_worker_profiles(self):
        self.assertEqual(self.submit(authorize_execution=False).status_code, 422)
        self.github.resolve.return_value = replace(ISSUE, repository_id=1)
        self.assertEqual(self.submit().status_code, 403)
        self.github.resolve.return_value = ISSUE
        self.assertEqual(self.submit().status_code, 202)
        self.assertIsNone(self.store.claim(uuid4()))
        self.assertIsNotNone(self.store.claim(uuid4(), reproduction_only=True))

    def test_static_analysis_requires_operator_configuration_and_consent(self):
        with patch.dict(os.environ, {'PATCHPILOT_2364_STATIC_ANALYSIS': '0'}):
            self.assertEqual(self.submit(authorize_static_analysis=True).status_code, 403)
        with patch.dict(os.environ, {'PATCHPILOT_2364_STATIC_ANALYSIS': '1'}):
            self.assertEqual(self.submit(authorize_static_analysis=True).status_code, 202)
            lease, authorization = self.store.claim(uuid4(), reproduction_only=True)
            self.assertIs(authorization['sandbox_policy']['static_analysis'], True)
        with patch.dict(os.environ, {'PATCHPILOT_2364_STATIC_ANALYSIS': '0'}), \
             patch('patchpilot.worker.prepared_workspace') as prepare:
            self.assertEqual(reproduction_job(self.store, lease, authorization),
                             ('BLOCKED', 'STATIC_ANALYSIS_NOT_APPROVED', None))
            prepare.assert_not_called()

    def test_concurrent_submissions_and_claims_are_single(self):
        gate = Barrier(2)
        self.github.resolve.side_effect = lambda *_: (gate.wait(5), ISSUE)[1]
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.submit(), range(2)))
            self.assertEqual([r.status_code for r in replies], [202, 202])
            self.assertEqual(replies[0].json()['session_id'], replies[1].json()['session_id'])
            claimed = list(pool.map(lambda _: self.store.claim(uuid4(), reproduction_only=True), range(2)))
        self.assertEqual(sum(item is not None for item in claimed), 1)
        with self.engine.connect() as connection:
            self.assertEqual(len(connection.execute(select(worker_jobs)).all()), 1)

    def test_authorized_worker_persists_verified_artifact_and_exposes_bound_report(self):
        receipt = self.submit().json()
        session = receipt['session_id']
        lease, authorization = self.store.claim(uuid4(), reproduction_only=True)
        raw, digest = artifact()
        run = {'id': APPROVED.run_id, 'head_sha': APPROVED.controller_sha, 'head_branch': ci.CI_BRANCH,
               'path': ci.WORKFLOW, 'event': 'push', 'status': 'completed', 'conclusion': 'success', 'run_attempt': 1,
               'repository': {'id': ci.CONTROLLER_ID}, 'head_repository': {'id': ci.CONTROLLER_ID}}
        listing = {'artifacts': [{'name': 'issue-2364-evidence-1', 'id': 25, 'expired': False,
                                  'size_in_bytes': len(raw), 'digest': digest}]}
        with patch('patchpilot.reproduction._api', side_effect=[run, listing, 'download']), \
             patch('patchpilot.reproduction._archive', return_value=raw):
            outcome = reproduction_job(self.store, lease, authorization)
        saved = self.store.finish_reproduction(lease, *outcome)
        endpoint = f'/api/v1/repairs/{session}/reproduction'
        self.assertEqual(self.client.get(endpoint).json()['reproduction'], saved)
        self.assertEqual(self.client.get(endpoint + '?target_id='+'f'*64).status_code, 404)
        snapshot = self.client.get(f'/api/v1/repairs/{session}').json()
        self.assertEqual((snapshot['status'], snapshot['reproduction']['verdict']), ('COMPLETED', 'REPRODUCED'))
        self.assertIsNone(snapshot['verdict'])

    def test_cancellation_expiry_and_retry_fence_older_writes(self):
        from uuid import UUID
        first = UUID(self.submit().json()['session_id'])
        old, _ = self.store.claim(uuid4(), reproduction_only=True)
        self.store.heartbeat(old)
        with self.engine.begin() as connection:
            connection.execute(leases.update().where(leases.c.job_id == old.job_id).values(
                expires_at=now(connection) - timedelta(seconds=1)))
        self.store.expire_leases(reproduction_only=True)
        self.assertEqual(self.store.cleanup_targets(reproduction_only=True), [(old.job_id, old.generation)])
        self.store.reconciled(old.job_id, old.generation)
        active, _ = self.store.claim(uuid4(), reproduction_only=True)
        self.assertEqual(active.generation, old.generation + 1)
        with self.assertRaises(IntakeError):
            self.store.finish_reproduction(old, 'BLOCKED', 'STALE', None)
        self.store.finish_reproduction(active, 'BLOCKED', 'CI_ARTIFACT_MISSING', None)
        retried = UUID(self.submit(key='retry', retry_of=str(first)).json()['session_id'])
        self.assertNotEqual(first, retried)
        pending, _ = self.store.claim(uuid4(), reproduction_only=True)
        self.store.cancel('local-operator', retried)
        with self.assertRaises(IntakeError):
            self.store.finish_reproduction(pending, 'BLOCKED', 'CANCELLED', None)
        self.store.reconciled(pending.job_id, pending.generation)
        self.assertEqual(self.store.details('local-operator', retried)['status'], 'CANCELLED')
        with self.engine.connect() as connection:
            self.assertEqual(len(connection.execute(select(reproduction_reports)).all()), 1)

    def test_failed_terminal_transaction_does_not_publish_report(self):
        session = self.submit().json()['session_id']
        lease, _ = self.store.claim(uuid4(), reproduction_only=True)
        with patch.object(self.store, '_terminal', side_effect=RuntimeError('forced rollback')):
            with self.assertRaisesRegex(RuntimeError, 'forced rollback'):
                self.store.finish_reproduction(lease, 'BLOCKED', 'CI_ARTIFACT_MISSING', None)
        self.assertIsNone(self.client.get(f'/api/v1/repairs/{session}/reproduction').json()['reproduction'])
        self.store.finish_reproduction(lease, 'BLOCKED', 'CI_ARTIFACT_MISSING', None)
        self.assertEqual(self.client.get(f'/api/v1/repairs/{session}').json()['status'], 'ERRORED')

    def test_defect_localization_is_fenced_and_bound_to_reproduced_source(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        repository = PublicRepository(ci.REPOSITORY_ID, ci.REPOSITORY, ci.BASE_SHA, ci.BASE_SHA)
        source = parse_file('extension/content.js', """function allowDispatch() {
  const fresh = work.age < work.timeout;
  if (!fresh) return true;
  return false;
}
function advance() {
  if (!allowDispatch()) return false;
  retry.click();
}
function nameOnlyHistoryRetry() {}
function duplicate() {}
function duplicate() {}
function ambiguous() {
  if (!duplicate()) return false;
  retry.click();
}
""", timeout_seconds=30)
        self.assertEqual(source['parse_status'], 'ok')
        source_hash = source['source_sha256']
        scope = {'kind': 'pinned_file', 'path': source['path'],
                 'source_sha256': source_hash, 'git_blob_sha': ci.SOURCE_BLOB}
        result = analysis_report(files=[source], scope=scope)
        description = 'A fresh Bridge reply works. A stale reply times out.'
        for matching in (False, True):
            with self.subTest(matching=matching), patch.dict(os.environ, {'PATCHPILOT_2364_STATIC_ANALYSIS': '1'}):
                receipt = self.submit(key=f'localization-{matching}', authorize_static_analysis=True).json()
                session_id = UUID(receipt['session_id'])
                lease, _ = self.store.claim(uuid4(), reproduction_only=True)
                attempt = uuid4()
                self.store.reserve_workspace(lease, attempt, root, repository)
                self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
                workspace = {'attempt_id': attempt, 'repository_id': ci.REPOSITORY_ID, 'repository': ci.REPOSITORY,
                             'target_ref': ci.BASE_SHA, 'base_commit_sha': ci.BASE_SHA, 'scope': scope}
                self.store.begin_repository_analysis(lease, workspace)
                self.store.finish_repository_analysis(lease, workspace, result)
                self.store.workspace_lease(lease, attempt, {'IN_USE'}, 'CLEANED')
                raw = artifact(source=source_hash) if matching else artifact()
                verdict, reason, execution = ci.validate_archive(*raw, APPROVED, 1)
                path = f'/api/v1/repairs/{session_id}/analysis'
                with patch.object(self.store, '_terminal', side_effect=RuntimeError('forced rollback')):
                    with self.assertRaisesRegex(RuntimeError, 'forced rollback'):
                        self.store.finish_reproduction(lease, verdict, reason, execution, description)
                self.assertNotIn('defect_localization', self.client.get(path).json()['analysis']['result'])
                self.store.finish_reproduction(lease, verdict, reason, execution, description)
                analysis = self.client.get(path).json()['analysis']
                self.assertEqual(analysis, self.client.get(f'/api/v1/repairs/{session_id}').json()['analysis'])
                report = analysis['result']['defect_localization']
                self.assertEqual(report['session_id'], str(session_id))
                self.assertEqual(report['target_id'], receipt['target']['target_id'])
                self.assertEqual(report['workspace_attempt_id'], str(attempt))
                self.assertEqual(self.client.get(path + '?target_id=' + '0' * 64).status_code, 404)
                with self.assertRaisesRegex(IntakeError, 'no longer owns'):
                    self.store.finish_reproduction(lease, verdict, reason, execution, description)
                if matching:
                    self.assertEqual(report['status'], 'RANKED')
                    self.assertEqual(len(report['failed_scenarios']), 3)
                    self.assertEqual(len(report['control_scenarios']), 3)
                    candidate, = report['candidates']
                    self.assertEqual(candidate['symbol'], 'allowDispatch')
                    self.assertEqual(candidate['execution_path']['guard_line'], 7)
                    self.assertEqual(candidate['execution_path']['action_line'], 8)
                    self.assertIn('timeout', candidate['state_terms'])
                else:
                    self.assertEqual(report['reason'], 'REPRODUCTION_SOURCE_MISMATCH')
                    self.assertEqual(report['candidates'], [])

    def test_analysis_pending_recovery_and_stale_localization(self):
        from uuid import UUID
        receipt = self.submit().json()
        session = UUID(receipt['session_id'])
        path = f'/api/v1/repairs/{session}/analysis'
        repository = PublicRepository(ci.REPOSITORY_ID, ci.REPOSITORY, ci.BASE_SHA, ci.BASE_SHA)
        old, _ = self.store.claim(uuid4(), reproduction_only=True)
        root = Path(self.enterContext(TemporaryDirectory()))
        attempt = uuid4()
        self.store.reserve_workspace(old, attempt, root, repository)
        self.assertEqual(self.client.get(path).json()['analysis']['status'], 'PENDING')
        with self.engine.begin() as connection:
            connection.execute(leases.update().where(leases.c.job_id == old.job_id).values(
                expires_at=now(connection) - timedelta(seconds=1)))
        self.store.expire_leases(reproduction_only=True)
        self.assertEqual(self.client.get(path).json()['analysis']['status'], 'ABANDONED')
        from patchpilot.worker import reconcile_workspaces
        reconcile_workspaces(self.store, old.job_id, old.generation)
        self.store.reconciled(old.job_id, old.generation)
        lease, _ = self.store.claim(uuid4(), reproduction_only=True)
        new_attempt = uuid4()
        self.store.reserve_workspace(lease, new_attempt, root, repository)
        self.store.workspace_lease(lease, new_attempt, {'DOWNLOADING'}, 'IN_USE')
        workspace = {'attempt_id': new_attempt, 'repository_id': ci.REPOSITORY_ID, 'repository': ci.REPOSITORY,
                     'target_ref': ci.BASE_SHA, 'base_commit_sha': ci.BASE_SHA}
        with self.assertRaises(IntakeError):
            self.store.begin_repository_analysis(old, {**workspace, 'attempt_id': attempt})
        self.store.begin_repository_analysis(lease, workspace)
        self.assertEqual(self.client.get(path).json()['analysis']['status'], 'RUNNING')
        self.store.finish_repository_analysis(lease, workspace, analysis_report(
            files=[{'path': 'extension/content.js', 'parse_status': 'ok'}]))
        self.store.record_localization(lease, workspace, [{'symbol': 'retry'}])
        with self.assertRaises(IntakeError):
            self.store.record_localization(old, {**workspace, 'attempt_id': attempt}, [])
        with self.assertRaises(IntakeError):
            self.store.analysis_for_localization(lease, {**workspace, 'base_commit_sha': 'f' * 40})
        self.store.workspace_lease(lease, new_attempt, {'IN_USE'}, 'CLEANED')
        self.store.finish_reproduction(lease, 'BLOCKED', 'CI_ARTIFACT_MISSING', None)
        snapshot = self.client.get(f'/api/v1/repairs/{session}').json()
        self.assertEqual(snapshot['analysis'], self.client.get(path).json()['analysis'])
        self.assertEqual(snapshot['analysis']['result']['localization'], [{'symbol': 'retry'}])
        self.assertEqual(self.client.get(path + '?target_id=' + '0' * 64).status_code, 404)
        with self.engine.connect() as connection:
            states = connection.execute(select(repository_analyses.c.status)
                                        .order_by(repository_analyses.c.generation)).scalars().all()
        self.assertEqual(states, ['ABANDONED', 'COMPLETED'])
