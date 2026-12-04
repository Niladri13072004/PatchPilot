from uuid import uuid4
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
import test_worker_lifecycle
from patchpilot.github import PublicRepository
from patchpilot.fixture_git import BASE_COMMIT
from patchpilot.analysis_report import analysis_report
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
            self.store.finish_repository_analysis(lease, workspace, analysis_report(partial=True))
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
            self.store.finish_repository_analysis(lease, workspace, analysis_report(partial=True))
            response = self.client.get(f'/api/v1/repairs/{session}/analysis')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['analysis']['status'], 'PARTIAL')
            with self.assertRaises(IntakeError):
                self.store.repository_analysis('other-principal', session)

    def test_worker_does_not_repair_on_failed_or_unsupported_analysis(self):
        from unittest.mock import Mock, patch
        from patchpilot.worker import repository_stage
        for result, expected in [(analysis_report(partial=True), 'REPOSITORY_ANALYSIS_FAILED'),
                                 (analysis_report(), 'REPOSITORY_ANALYSIS_FAILED'),
                                 (analysis_report(files=[{'path': 'a.ts', 'parse_status': 'ok'}]),
                                  'REPOSITORY_REPAIR_NOT_SUPPORTED')]:
            with self.subTest(result=result), patch('patchpilot.ast_engine.analyze_repository', return_value=result):
                store = Mock()
                store.begin_repository_analysis.return_value = {'status': 'RUNNING'}
                state = ('COMPLETED' if result['status'] == 'ok' else
                         'PARTIAL' if result['status'] == 'partial' else 'FAILED')
                store.analysis_for_localization.return_value = {'status': state, 'result': {'files': []}}
                store.workspace_target.return_value = {'issue_title': 'Example issue'}
                workspace = {'base_commit_sha': 'a' * 40, 'path': '/tmp/example'}
                self.assertEqual(repository_stage(workspace, Mock(), store, Mock(), {}, Mock())[2], expected)
                self.assertEqual(store.finish_repository_analysis.call_args.args[2]['status'],
                                 result['status'])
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

    def test_only_sanitized_bound_reports_can_be_persisted_or_replayed(self):
        from sqlalchemy import select
        from patchpilot.ast_engine import parse_file
        from patchpilot.worker_schema import repository_analyses
        import json

        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        root = Path(self.enterContext(TemporaryDirectory()))
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        self.store.reserve_workspace(lease, attempt, root, repository)
        self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
        workspace = {'attempt_id': attempt, 'session_id': session, 'repository_id': 1, 'repository': 'test/cartons',
                     'target_ref': 'main', 'base_commit_sha': BASE_COMMIT}
        self.store.begin_repository_analysis(lease, workspace)
        canary = 'ghp_' + 'Synthetic' * 4
        parsed = parse_file('src/a.js', f"""
            import "{canary}";
            const {canary} = 1;
            const phrase = 'arbitrary_literal_canary';
            function f() {{ if (phrase === 'guard_literal_canary') return false; }}
        """)
        self.assertEqual(parsed['parse_status'], 'ok')
        report = analysis_report(files=[parsed])
        report['files'][0]['raw_source'] = canary
        for override in ({'base_commit_sha': 'f' * 40}, {'session_id': uuid4()}, {'repository_id': 42},
                         {'attempt_id': uuid4()}):
            with self.subTest(override=override), self.assertRaises(IntakeError):
                self.store.finish_repository_analysis(lease, {**workspace, **override}, report)
        with self.assertRaisesRegex(IntakeError, 'omitted verified source'):
            self.store.finish_repository_analysis(lease, {**workspace, 'verified_files': {
                'src/a.js': parsed['source_sha256'], 'src/b.js': 'b' * 64}}, report)
        self.store.finish_repository_analysis(lease, workspace, report)
        self.store.record_localization(lease, workspace, [{'symbol':'f', 'path':'src/a.js', 'excerpt':canary}])
        self.store.finish_repository_analysis(lease, workspace, report)
        with self.assertRaises(IntakeError):
            self.store.finish_repository_analysis(Lease(lease.job_id, lease.generation + 1, lease.worker_id),
                                                  workspace, report)
        with self.assertRaises(IntakeError):
            self.store.finish_repository_analysis(lease, workspace, analysis_report())
        with self.engine.connect() as connection:
            stored = connection.scalar(select(repository_analyses.c.result))
        self.assertEqual(stored['coverage']['status'], 'complete')
        self.assertEqual(stored['provenance']['session_id'], str(session))
        self.assertEqual(stored['provenance']['base_commit_sha'], BASE_COMMIT)
        serialized = json.dumps(stored)
        for forbidden in (canary, 'arbitrary_literal_canary', 'guard_literal_canary', 'raw_source', 'excerpt'):
            self.assertNotIn(forbidden, serialized)

        with self.engine.begin() as connection:
            connection.execute(repository_analyses.update().values(result={**stored, 'files': []}))
        response = self.client.get(f'/api/v1/repairs/{session}/analysis')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['error']['code'], 'EVIDENCE_SCOPE_MISMATCH')

    def test_legacy_report_is_readable_with_unknown_coverage_and_no_source_excerpts(self):
        from patchpilot.worker_schema import repository_analyses
        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        root = Path(self.enterContext(TemporaryDirectory()))
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        self.store.reserve_workspace(lease, attempt, root, repository)
        self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
        self.store.begin_repository_analysis(lease, {'attempt_id':attempt, **vars(repository)})
        old = {'status':'ok', 'files':[{'path':'a.js', 'parse_status':'ok', 'symbols':[
            {'name':'f', 'type':'variable', 'signature':"f = 'old_literal_canary'"}]}],
            'defect_localization':{'reason':'old_literal_canary'}}
        with self.engine.begin() as connection:
            connection.execute(repository_analyses.update().values(status='COMPLETED', result=old))
        response = self.client.get(f'/api/v1/repairs/{session}/analysis')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('old_literal_canary', response.text)
        result = response.json()['analysis']['result']
        self.assertEqual(result['schema_version'], 1)
        self.assertEqual(result['coverage']['status'], 'unknown')
        self.assertEqual(result['files'][0]['symbols'][0]['name'], 'f')

    def test_project_evidence_is_sanitized_and_bound_to_verified_snapshot(self):
        from patchpilot.analysis_report import normalize_report
        from patchpilot.ast_engine import parse_file
        from patchpilot.project_intelligence import resolve_metadata

        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        root = Path(self.enterContext(TemporaryDirectory()))
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        self.store.reserve_workspace(lease, attempt, root, repository)
        self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
        source = parse_file('src/app.py', 'def start(value="source_literal_canary"): return value')
        declaration = parse_file('pyproject.toml', '''[project]
name = "package_name_canary"
dependencies = ["fastapi @ https://registry.invalid/dependency_url_canary"]
[project.scripts]
cli = "app:start"
[tool.pytest.ini_options]
addopts = "arbitrary_value_canary"
''')
        declaration = resolve_metadata(declaration, {'src/app.py'}, {})
        snapshot = {item['path']: item['source_sha256'] for item in (source, declaration)}
        workspace = {'attempt_id': attempt, 'session_id': session, **vars(repository), 'verified_files': snapshot}
        self.store.begin_repository_analysis(lease, workspace)
        report = analysis_report(files=[source], inventory={'files': [{'path': path} for path in snapshot]},
                                 metadata=[declaration])
        with self.assertRaisesRegex(IntakeError, 'Project evidence did not match'):
            self.store.finish_repository_analysis(lease, {**workspace, 'verified_files': {
                **snapshot, 'pyproject.toml': 'c' * 64}}, report)
        with self.assertRaisesRegex(IntakeError, 'omitted verified project metadata'):
            self.store.finish_repository_analysis(lease, {**workspace, 'verified_files': {
                **snapshot, 'plugin/package.json': 'c' * 64}}, report)
        with self.assertRaisesRegex(IntakeError, 'Project evidence did not match'):
            self.store.finish_repository_analysis(lease, workspace, analysis_report(
                files=[source], inventory={'files': [{'path': path} for path in (*snapshot, 'fake.ts')]},
                metadata=[declaration]))
        report['project_intelligence']['raw'] = 'injected_metadata_canary'
        report['project_intelligence']['projects'][0]['frameworks'].append({'name': 'injected_framework_canary'})
        self.store.finish_repository_analysis(lease, workspace, report)
        response = self.client.get(f'/api/v1/repairs/{session}/analysis')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('_canary', response.text)
        result = response.json()['analysis']['result']
        facts = result['project_intelligence']['projects'][0]
        self.assertEqual(facts['frameworks'], [{'name':'fastapi', 'evidence':{
            'path':'pyproject.toml', 'field':'project.dependencies'}}])
        self.assertEqual(facts['entry_points'][0]['target'], 'src/app.py')
        self.assertEqual(normalize_report(result, result['scope'])['project_intelligence'], result['project_intelligence'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'requires Linux openat2 for the real project analysis worker')
    def test_worker_persists_python_and_project_facts_from_a_verified_workspace(self):
        from hashlib import sha256
        from patchpilot.worker import analyze_prepared_workspace

        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        root = Path(self.enterContext(TemporaryDirectory()))
        files = {'pyproject.toml': b'[project]\ndependencies=["flask"]\n',
                 'api.py': b'def locate(item): return item\ndef dispatch(): return locate(1)\n'
                           b'raise RuntimeError("must never execute")\n'}
        for path, payload in files.items():
            (root / path).write_bytes(payload)
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        self.store.reserve_workspace(lease, attempt, root, repository)
        self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
        stat = root.stat()
        workspace = {'attempt_id': attempt, 'session_id': session, **vars(repository), 'path': str(root),
                     'root_identity': (stat.st_dev, stat.st_ino),
                     'verified_files': {path: sha256(payload).hexdigest() for path, payload in files.items()}}
        analyze_prepared_workspace(workspace, lambda: None, self.store, lease)
        response = self.client.get(f'/api/v1/repairs/{session}/analysis')
        self.assertEqual(response.status_code, 200)
        report = response.json()['analysis']['result']
        self.assertEqual(report['coverage']['status'], 'complete')
        self.assertEqual(report['files'][0]['symbols'][0]['name'], 'locate')
        self.assertEqual(report['project_intelligence']['projects'][0]['frameworks'][0]['name'], 'flask')
        self.assertEqual(report['provenance']['session_id'], str(session))
        edge, = [item for item in report['relationship_graph']['call_edges'] if item['resolution'] == 'resolved']
        first, second = report['files'][0]['symbols']
        self.assertEqual((edge['callee_id'], edge['caller_id']), (first['symbol_id'], second['symbol_id']))
        self.assertEqual(edge['evidence']['source_sha256'], workspace['verified_files']['api.py'])

    def test_relationship_report_requires_verified_bytes_and_a_current_lease(self):
        from copy import deepcopy
        from unittest.mock import patch
        from patchpilot.ast_engine import analyze_repository

        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        root = Path(self.enterContext(TemporaryDirectory()))
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        self.store.reserve_workspace(lease, attempt, root, repository)
        self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
        workspace = {'attempt_id': attempt, 'session_id': session, **vars(repository)}
        self.store.begin_repository_analysis(lease, workspace)
        paths = {'a.js': 'export function f() {}', 'b.js': "import {f} from './a'; export function g(){f()}"}
        with patch('patchpilot.ast_engine.inventory', return_value=({'files':[{'path': path} for path in paths]}, paths)):
            report = analyze_repository(root)
        snapshot = {file['path']: file['source_sha256'] for file in report['files']}
        with self.assertRaisesRegex(IntakeError, 'verified snapshot'):
            self.store.finish_repository_analysis(lease, workspace, report)
        with self.assertRaisesRegex(IntakeError, 'verified snapshot'):
            self.store.finish_repository_analysis(lease, {**workspace, 'verified_files': {
                **snapshot, 'b.js': 'e' * 64}}, report)
        workspace['verified_files'] = snapshot
        changed = deepcopy(report)
        changed['relationship_graph']['module_edges'][0]['to'] = 'b.js'
        with self.assertRaises(IntakeError):
            self.store.finish_repository_analysis(lease, workspace, changed)
        self.store.finish_repository_analysis(lease, workspace, report)
        self.store.finish_repository_analysis(lease, workspace, report)
        with self.assertRaises(IntakeError):
            self.store.finish_repository_analysis(Lease(lease.job_id, lease.generation + 1, lease.worker_id),
                                                  workspace, report)
        response = self.client.get(f'/api/v1/repairs/{session}/analysis')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['analysis']['result']['relationship_graph'], report['relationship_graph'])

    def test_documentation_context_requires_verified_file_bytes_and_scope(self):
        from unittest.mock import patch
        from patchpilot.ast_engine import analyze_repository
        from patchpilot.fixture import sha256

        session = self.queue()
        lease, _ = self.store.claim(self.worker)
        attempt = uuid4()
        root = Path(self.enterContext(TemporaryDirectory()))
        repository = PublicRepository(1, 'test/cartons', 'main', BASE_COMMIT)
        self.store.reserve_workspace(lease, attempt, root, repository)
        self.store.workspace_lease(lease, attempt, {'DOWNLOADING'}, 'IN_USE')
        workspace = {'attempt_id': attempt, 'session_id': session, **vars(repository)}
        self.store.begin_repository_analysis(lease, workspace)
        texts = {'README.md': '## Architecture\nraw_document_canary\n', 'app.py': 'def main(): return 1'}
        with patch('patchpilot.ast_engine.inventory', return_value=({'files':[{'path': path} for path in texts]}, texts)):
            report = analyze_repository(root)
        snapshot = {path: sha256(text) for path, text in texts.items()}
        with self.assertRaisesRegex(IntakeError, 'Repository context did not match'):
            self.store.finish_repository_analysis(lease, {**workspace, 'verified_files': {
                **snapshot, 'README.md': 'f' * 64}}, report)
        with self.assertRaisesRegex(IntakeError, 'omitted verified evidence'):
            self.store.finish_repository_analysis(lease, {**workspace, 'verified_files': {
                **snapshot, 'docs/ARCHITECTURE.md':'f' * 64}}, report)
        verified = {**workspace, 'verified_files': snapshot}
        with self.assertRaises(IntakeError):
            self.store.finish_repository_analysis(Lease(lease.job_id, lease.generation + 1, lease.worker_id),
                                                  verified, report)
        self.store.finish_repository_analysis(lease, verified, report)
        self.store.finish_repository_analysis(lease, verified, report)
        response = self.client.get(f'/api/v1/repairs/{session}/analysis')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('raw_document_canary', response.text)
        self.assertEqual(response.json()['analysis']['result']['repository_context'], report['repository_context'])
        self.assertEqual(self.client.get(f'/api/v1/repairs/{session}/analysis?target_id=' + '0' * 64).status_code, 404)
