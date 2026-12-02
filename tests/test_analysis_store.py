from uuid import uuid4
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import test_worker_lifecycle
from patchpilot.github import PublicRepository
from patchpilot.fixture_git import BASE_COMMIT
from patchpilot.intake_store import IntakeError
from patchpilot.worker_store import Lease

class AnalysisStoreTests(unittest.TestCase):
    setUp = test_worker_lifecycle.WorkerLifecycleTests.setUp
    drop_schema = test_worker_lifecycle.WorkerLifecycleTests.drop_schema
    queue = test_worker_lifecycle.WorkerLifecycleTests.queue

    def test_ast_migration_round_trip_on_sqlite(self):
        from importlib import import_module
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, inspect
        from patchpilot.intake_schema import metadata
        from patchpilot.worker_schema import leases, workspaces

        migration = import_module('migrations.versions.0008_repository_analyses')
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            metadata.create_all(connection)
            leases.create(connection)
            workspaces.create(connection)
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                columns = inspect(connection).get_columns('repository_analyses')
                self.assertIn('workspace_attempt_id', {item['name'] for item in columns})
                migration.downgrade()
                self.assertFalse(inspect(connection).has_table('repository_analyses'))
    def test_analysis_fenced_and_bound(self):
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        with TemporaryDirectory() as folder:
            self.store.reserve_workspace(lease, attempt, Path(folder), repository)
            self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
            workspace = {'attempt_id': attempt, 'repository_id': 1, 'repository': 'test/cartons', 'target_ref': 'main', 'base_commit_sha': BASE_COMMIT}
            self.assertEqual(self.store.begin_repository_analysis(lease, workspace)['status'], 'RUNNING')
            self.assertEqual(self.store.begin_repository_analysis(lease, workspace)['status'], 'RUNNING')
            with self.assertRaises(IntakeError):
                self.store.finish_repository_analysis(Lease(lease.job_id, lease.generation, uuid4()), workspace, {'status':'ok'})
            self.store.finish_repository_analysis(lease, workspace, {'status':'partial', 'files':[]})
            with self.assertRaises(IntakeError):
                self.store.finish_repository_analysis(lease, workspace, {'status':'ok'})


    def test_analysis_api_scope_and_partial_status(self):
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        with TemporaryDirectory() as folder:
            self.store.reserve_workspace(lease, attempt, Path(folder), repository)
            self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
            workspace = {'attempt_id': attempt, 'repository_id': 1, 'repository': 'test/cartons', 'target_ref': 'main', 'base_commit_sha': BASE_COMMIT}
            self.store.begin_repository_analysis(lease, workspace)
            self.store.finish_repository_analysis(lease, workspace, {'status': 'partial', 'files': []})
            response = self.client.get(f'/api/v1/repairs/{session}/analysis')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['analysis']['status'], 'PARTIAL')
            with self.assertRaises(IntakeError):
                self.store.repository_analysis('other-principal', session)

    def test_worker_does_not_repair_on_failed_or_unsupported_analysis(self):
        from unittest.mock import Mock, patch
        from patchpilot.worker import repository_stage
        for result, expected in [({'status': 'partial', 'files': []}, 'REPOSITORY_ANALYSIS_FAILED'),
                                 ({'status': 'ok', 'files': []}, 'REPOSITORY_ANALYSIS_FAILED'),
                                 ({'status': 'ok', 'files': [{'path': 'a.ts'}]}, 'REPOSITORY_REPAIR_NOT_SUPPORTED')]:
            with self.subTest(result=result), patch('patchpilot.ast_engine.analyze_repository', return_value=result):
                store = Mock()
                store.begin_repository_analysis.return_value = {'status': 'RUNNING'}
                state = ('COMPLETED' if result['status'] == 'ok' and result['files'] else
                         'PARTIAL' if result['status'] == 'partial' else 'FAILED')
                store.analysis_for_localization.return_value = {'status': state, 'result': {'files': []}}
                store.workspace_target.return_value = {'issue_title': 'Example issue'}
                workspace = {'base_commit_sha': 'a' * 40, 'path': '/tmp/example'}
                self.assertEqual(repository_stage(workspace, Mock(), store, Mock(), {}, Mock())[2], expected)
                self.assertEqual(store.finish_repository_analysis.call_args.args[2]['status'],
                                 'error' if not result['files'] and result['status'] == 'ok' else result['status'])
                store.analysis_for_localization.assert_called_once()


    def test_cancellation_marks_running_analysis_and_fences_write(self):
        from sqlalchemy import select
        from patchpilot.worker_schema import repository_analyses
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        with TemporaryDirectory() as folder:
            self.store.reserve_workspace(lease, attempt, Path(folder), PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT))
            self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
            workspace = {'attempt_id': attempt, 'repository_id': 1, 'repository': 'test/cartons', 'target_ref': 'main', 'base_commit_sha': BASE_COMMIT}
            self.store.begin_repository_analysis(lease, workspace)
            self.store.cancel('local-operator', session)
            with self.engine.connect() as connection:
                status = connection.scalar(select(repository_analyses.c.status))
            self.assertEqual(status, 'CANCELLED')
            with self.assertRaises(IntakeError):
                self.store.finish_repository_analysis(lease, workspace, {'status': 'ok'})
