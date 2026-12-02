"""Validate the live pinned issue's static analysis through the authorized session worker."""
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4
import json
import os

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from patchpilot import reproduction as ci
from patchpilot.api import PreviewPolicy, create_app
from patchpilot.intake_schema import metadata as intake_schema
from patchpilot.intake_store import database_engine
from patchpilot.repair_target import targets
from patchpilot.worker import reproduction_job
from patchpilot.worker_schema import metadata as worker_schema
from patchpilot.worker_store import WorkerStore


def main():
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        os.environ['PATCHPILOT_WORKSPACE_ROOT'] = str(root / 'workspaces')
        url = os.environ.get('DATABASE_URL')
        engine = database_engine(url) if url else create_engine(f'sqlite:///{(root / "state.db").as_posix()}')
        if not url:
            intake_schema.create_all(engine)
            targets.create(engine)
            worker_schema.create_all(engine)
        store = WorkerStore(engine)
        with TestClient(create_app(store=store, policy=PreviewPolicy()), base_url='http://localhost',
                        client=('127.0.0.1', 55000)) as client:
            accepted = client.post('/api/v1/reproductions/issue-2364',
                headers={'Idempotency-Key': f'ast-v1-{uuid4()}'},
                json={'confirmed_base_commit_sha': ci.BASE_SHA, 'authorize_execution': True,
                      'authorize_static_analysis': True})
            accepted.raise_for_status()
            session_id = UUID(accepted.json()['session_id'])
            lease, authorization = store.claim(uuid4(), reproduction_only=True)
            evidence = reproduction_job(store, lease, authorization)
            store.finish_reproduction(lease, *evidence)
            analysis_response = client.get(f'/api/v1/repairs/{session_id}/analysis')
            analysis_response.raise_for_status()
            analysis = analysis_response.json()['analysis']
            output = Path('ast-acceptance.json')
            output.write_text(json.dumps(analysis, indent=2) + '\n', encoding='utf-8')
            assert analysis['status'] == 'COMPLETED', analysis['status']
            assert analysis['base_commit_sha'] == ci.BASE_SHA
            result = analysis['result']
            assert result['scope']['git_blob_sha'] == ci.SOURCE_BLOB
            file, = result['files']
            assert file['path'] == 'extension/content.js' and file['parse_status'] == 'ok'
            symbols = {item['name']: item['start_line'] for item in file['symbols']}
            assert symbols['appAllowsHistoryRetry'] == 13083
            assert 13130 < symbols['recoverConversationLoad'] < 13160
            localized = {item['symbol'] for item in result['localization']}
            assert 'appAllowsHistoryRetry' in localized, result['localization']
            snapshot = client.get(f'/api/v1/repairs/{session_id}').json()
            assert snapshot['analysis'] == analysis, sorted(
                field for field in analysis if snapshot['analysis'].get(field) != analysis[field])
            assert snapshot['reproduction']['verdict'] == 'REPRODUCED', snapshot['reproduction']['reason']
            assert snapshot['reproduction']['execution']['source_sha256'] == result['scope']['source_sha256']
            assert client.get(f'/api/v1/repairs/{session_id}/analysis?target_id=' + '0'*64).status_code == 404
            localization = result['defect_localization']
            assert localization['status'] == 'RANKED', localization
            assert localization['session_id'] == str(session_id) and localization['generation'] == lease.generation
            assert localization['workspace_attempt_id'] == analysis['workspace_attempt_id']
            assert localization['source_sha256'] == file['source_sha256'] == result['scope']['source_sha256']
            assert localization['reproduction_artifact_digest'] == snapshot['reproduction']['execution']['artifact_digest']
            assert len(localization['failed_scenarios']) == len(localization['control_scenarios']) == 3
            candidate = localization['candidates'][0]
            assert (candidate['symbol'], candidate['start_line']) == ('appAllowsHistoryRetry', 13083), candidate
            assert candidate['execution_path']['caller'] == 'recoverConversationLoad'
            assert candidate['execution_path']['guard_line'] == 13188
            assert candidate['execution_path']['action_line'] == 13193
            assert candidate['execution_path']['action'] == 'retry.click'
            print(json.dumps({'session_id': str(session_id), 'generation': lease.generation,
                              'status': analysis['status'], 'symbol_count': len(file['symbols']),
                              'top_candidate': candidate, 'scope': result['scope'],
                              'reproduction_run_id': localization['reproduction_run_id']}))
        engine.dispose()


if __name__ == '__main__':
    main()
