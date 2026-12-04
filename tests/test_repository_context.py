from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchpilot.analysis_report import normalize_report
from patchpilot.ast_engine import analyze_repository
from patchpilot.repository_inventory import inventory
from patchpilot.test_selection import select_tests


GOLDEN = json.loads((Path(__file__).parent / 'fixtures' / 'ri4-context.json').read_text(encoding='utf-8'))


class RepositoryContextTests(unittest.TestCase):
    def analyze(self, texts):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, source in texts.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.encode())
            if sys.platform.startswith('linux'):
                return analyze_repository(root)
            with patch('patchpilot.ast_engine.inventory', return_value=inventory(root, secure=False)):
                return analyze_repository(root)

    def test_golden_test_mappings_and_document_references(self):
        for name, fixture in GOLDEN.items():
            with self.subTest(project=name):
                files = fixture['files']
                report = self.analyze(files)
                context = report['repository_context']
                graph = report['relationship_graph']
                tests = context['test_discovery']['tests']
                self.assertEqual({row['path']: [source['path'] for source in row['sources']] for row in tests},
                                 fixture['mappings'])
                reverse = {path: [tests[index]['path'] for index in indexes]
                           for path, indexes in context['test_discovery']['source_to_tests'].items()}
                self.assertEqual(reverse, {path: [test for test, mapped in fixture['mappings'].items() if path in mapped]
                                           for path in sorted({item for mapped in fixture['mappings'].values() for item in mapped})})
                self.assertEqual(context['test_discovery']['status'], 'partial')
                self.assertEqual(context['documentation']['status'], 'complete')
                for test in tests:
                    self.assertEqual(test['evidence']['source_sha256'], sha256(files[test['path']].encode()).hexdigest())
                    self.assertTrue(test['cases'])
                    for source in test['sources']:
                        edges = [graph['module_edges'][index] for index in source['module_trace']]
                        self.assertEqual(edges[0]['from'], test['path'])
                        self.assertEqual(edges[-1]['to'], source['path'])
                        self.assertTrue(all(edge['resolution'] == 'resolved' for edge in edges))
                        if source['path'].endswith(('.js', 'studio.ts', 'rate.ts')):
                            calls = [graph['call_edges'][index] for index in source['call_trace']]
                            self.assertEqual(calls[0]['from'], test['path'])
                            self.assertEqual(calls[-1]['callee_id'], source['symbol_id'])
                docs = context['documentation']['documents']
                self.assertEqual({row['path']: [row['kind'], [s['topic'] for s in row['sections']]] for row in docs},
                                 fixture['documents'])
                for row in docs:
                    self.assertEqual(row['source_sha256'], sha256(files[row['path']].encode()).hexdigest())
                    self.assertTrue(all(1 <= section['line'] <= row['line_count'] for section in row['sections']))
                self.assertNotIn('_canary', json.dumps(report))
                self.assertEqual(normalize_report(report, {'kind':'snapshot'}), {**report, 'scope': {'kind':'snapshot'}})

    def test_incomplete_mappings_preserve_mandatory_tests_and_reject_forged_routes(self):
        report = self.analyze(GOLDEN['mixed']['files'])
        tests = report['repository_context']['test_discovery']['tests']
        uncertain = next(row for row in tests if 'uncertain' in row['path'])
        self.assertEqual(uncertain['status'], 'unmapped')
        approved = [{'id':'required', 'path':uncertain['path'], 'covers':[], 'required':True},
                    {'id':'optional', 'path':'apps/web/studio.spec.ts', 'covers':[], 'required':False}]
        selection = select_tests(report['inventory'], report['files'], ['apps/web/src/studio.ts'], approved,
                                 coverage=report['coverage'])
        self.assertEqual({row['id'] for row in selection['selected']}, {'required', 'optional'})
        self.assertEqual(selection['selected'][0]['reason'], 'required')
        forged = deepcopy(report)
        forged['repository_context']['test_discovery']['tests'][0]['sources'] = [{'path':'unrelated.js'}]
        self.assertEqual(normalize_report(forged, {'kind':'snapshot'})['repository_context'], report['repository_context'])

    def test_test_shadowing_document_limits_and_pinned_scope(self):
        texts = {'spec.test.js': "function test() {}\ntest('ignore', () => {});", 'README.md': '# Usage\n' * 80}
        result = self.analyze(texts)
        file, = result['repository_context']['test_discovery']['tests']
        self.assertEqual(file['case_status'], 'convention_only')
        self.assertEqual(file['sources'], [])
        doc, = result['repository_context']['documentation']['documents']
        self.assertEqual((doc['status'], doc['reason'], len(doc['sections'])), ('truncated', 'document_section_limit', 24))
        pinned = self.analyze({'extension/content.js':'export function f() {}'})
        pinned = normalize_report(pinned, {'kind':'pinned_file', 'path':'extension/content.js',
                                           'git_blob_sha':'a' * 40, 'source_sha256':pinned['files'][0]['source_sha256']})
        self.assertEqual(pinned['coverage']['status'], 'complete')
        self.assertEqual(pinned['repository_context']['documentation']['status'], 'partial')
        self.assertEqual(pinned['repository_context']['test_discovery']['status'], 'partial')
        with patch('patchpilot.analysis_report.MAX_CONTEXT_BYTES', 64):
            compact = normalize_report(result, {'kind':'snapshot'})
        self.assertEqual(compact['repository_context']['reason'], 'context_output_limit')
        self.assertEqual(normalize_report(compact, compact['scope']), compact)

    def test_complete_static_mapping_downgrades_on_ambiguous_python_import(self):
        texts = {'pyproject.toml': '[project]\nname="local"\n', 'app.py': 'value = 1\n',
                 'test_app.py': 'from app import value\ndef test_value():\n    assert value == 1\n'}
        initial = self.analyze(texts)
        discovery = initial['repository_context']['test_discovery']
        self.assertEqual(discovery['status'], 'complete')
        self.assertEqual(discovery['source_to_tests'], {'app.py': [0]})
        conflict = self.analyze({**texts, 'src/app.py': 'value = 2\n'})
        self.assertEqual(conflict['relationship_graph']['module_edges'][0]['resolution'], 'ambiguous')
        self.assertEqual(conflict['repository_context']['test_discovery']['status'], 'partial')
        self.assertEqual(conflict['repository_context']['test_discovery']['source_to_tests'], {})
