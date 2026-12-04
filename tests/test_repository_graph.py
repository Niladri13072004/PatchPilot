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
from patchpilot.localization import module_navigation, search_symbols
from patchpilot.repository_graph import affected_symbols
from patchpilot.repository_inventory import inventory


GOLDEN = json.loads((Path(__file__).parent / 'fixtures' / 'ri3-relationships.json').read_text(encoding='utf-8'))
LINUX = sys.platform.startswith('linux')


class RepositoryGraphTests(unittest.TestCase):
    def analyze(self, texts):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for name, source in texts.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.encode())
            if LINUX:
                return analyze_repository(root)
            # Windows runs the same isolated parsers with trusted test-only input.
            with patch('patchpilot.ast_engine.inventory', return_value=inventory(root, secure=False)):
                return analyze_repository(root)

    def test_golden_lexical_and_module_graphs(self):
        for case, fixture in GOLDEN.items():
            with self.subTest(case=case):
                result = self.analyze(fixture['files'])
                graph = result['relationship_graph']
                self.assertEqual(result['coverage']['status'], 'complete')
                self.assertEqual(graph['status'], 'complete')
                symbols = {symbol['symbol_id']: symbol for file in result['files'] for symbol in file['symbols']}
                self.assertEqual(len(symbols), sum(len(file['symbols']) for file in result['files']))
                calls = []
                for edge in graph['call_edges']:
                    if edge['from'] != fixture['focus'] or not edge['caller_id']:
                        continue
                    caller = symbols[edge['caller_id']]['name']
                    target = symbols.get(edge.get('callee_id'))
                    label = '{path}:{start_line}:{name}'.format(**target) if target else None
                    calls.append([edge['evidence']['line'], edge['resolution'], caller, label])
                self.assertEqual(calls, fixture['calls'])
                for collection in ('module_edges', 'call_edges', 'export_edges'):
                    for edge in graph[collection]:
                        source = fixture['files'][edge['from']]
                        self.assertEqual(edge['evidence']['source_sha256'], sha256(source.encode()).hexdigest())
                        self.assertEqual(edge['evidence']['path'], edge['from'])
                        self.assertGreater(edge['evidence']['column'], 0)
                self.assertEqual(normalize_report(result, {'kind': 'snapshot'}), {**result, 'scope': {'kind': 'snapshot'}})
                self.assertNotIn('raw_secret_literal_canary', json.dumps(result))
                if case == 'typescript':
                    duplicates = [row for row in symbols.values() if row['name'] == 'target']
                    self.assertEqual(len({row['scope_id'] for row in duplicates}), 3)
                    routes = [edge for edge in graph['module_edges'] if edge.get('config_evidence')]
                    self.assertEqual({edge['to'] for edge in routes}, {'src/entry.ts', 'src/types.ts'})
                    self.assertTrue(all(edge['config_evidence']['path'] == 'tsconfig.json' for edge in routes))
                    self.assertEqual(sum(bool(edge.get('type_only')) for edge in graph['module_edges']), 2)
                    self.assertTrue(any(spec.get('type_only') for edge in graph['module_edges']
                                        for spec in edge.get('specifiers', ())))
                if case == 'commonjs':
                    self.assertEqual({edge['resolution'] for edge in graph['module_edges'] if edge['kind'] == 'require'},
                                     {'resolved', 'shadowed', 'commonjs_unresolved'})

    def test_determinism_reverse_indexes_navigation_and_cyclic_impact(self):
        texts = GOLDEN['cycles']['files']
        first = self.analyze(texts)
        self.assertEqual(first, self.analyze(dict(reversed(list(texts.items())))))
        sources = {row['name']: row for file in first['files'] for row in file['symbols']}
        b, caller = sources['b']['symbol_id'], sources['open']['symbol_id']
        result = affected_symbols(first, symbol_ids=[b])
        self.assertEqual(set(result['symbol_ids']), {b, caller})
        self.assertEqual(result['status'], 'complete')
        impact = affected_symbols(first, paths=['cycle-b.js'])
        self.assertEqual(set(impact['paths']), {'cycle-a.js', 'cycle-b.js', 'conflicts.js', 'app.js'})
        self.assertEqual(affected_symbols(first, paths=['cycle-b.js'], limit=1)['status'], 'partial')
        nav = module_navigation(first, {'cycle-a.js'})['cycle-a.js']
        self.assertEqual({item['from'] for item in nav['dependents']}, {'app.js','conflicts.js','cycle-b.js'})
        self.assertEqual(search_symbols(first, 'open')[0]['symbol_id'], caller)

    def test_ambiguous_alias_config_boundary_and_graph_budget(self):
        files = {'tsconfig.json': '{"compilerOptions":{"paths":{"@alt/*":["left/*","right/*"],'
                                  '"@exact":["left/tool"]}}}',
                 'left/tool.ts': 'export function run() {}', 'right/tool.ts': 'export function run() {}',
                 'app.ts': "import {run} from '@alt/tool'; import {run as go} from '@exact'; function a(){run();go();}",
                 'nested/tsconfig.json': '{"extends":"../tsconfig.json"}',
                 'nested/more.ts': "import {run} from '@exact'; function b(){run();}"}
        report = self.analyze(files)
        graph = report['relationship_graph']
        self.assertEqual([edge['resolution'] for edge in graph['module_edges']], ['ambiguous', 'resolved', 'alias_unresolved'])
        self.assertEqual([edge['resolution'] for edge in graph['call_edges']], ['ambiguous', 'resolved', 'alias_unresolved'])
        with patch('patchpilot.analysis_report.MAX_GRAPH_BYTES', 128):
            limited = normalize_report(report, {'kind': 'snapshot'})
        self.assertEqual(limited['relationship_graph']['reason'], 'graph_output_limit')
        self.assertEqual(limited['coverage']['status'], 'complete')
        self.assertEqual(limited['relationship_graph']['call_edges'], [])
        self.assertEqual(normalize_report(limited, limited['scope']), limited)

    def test_projection_rejects_forged_graph_evidence(self):
        report = self.analyze({'a.js': 'function f() {}\nfunction g() { f(); }'})
        for change in ({'source_sha256': 'a' * 64}, {'path': 'other.js'}, {'line': 999}):
            changed = deepcopy(report)
            changed['relationship_graph']['call_edges'][0]['evidence'].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                normalize_report(changed, {'kind': 'snapshot'})
        changed = deepcopy(report)
        changed['relationship_graph']['call_edges'][0]['callee_id'] = 'b' * 64
        with self.assertRaises(ValueError):
            normalize_report(changed, {'kind': 'snapshot'})
        changed = deepcopy(report)
        changed['relationship_graph']['reverse']['callers'] = {'forged': [0]}
        self.assertEqual(normalize_report(changed, {'kind': 'snapshot'})['relationship_graph'], report['relationship_graph'])

    def test_escaped_binding_cannot_fabricate_a_commonjs_edge(self):
        report = self.analyze({'a.cjs': r"const \u0072equire = local; function run(){require('./b.cjs');}",
                               'b.cjs': 'module.exports = function target() {};'})
        self.assertEqual(report['coverage']['status'], 'complete')
        graph = report['relationship_graph']
        self.assertEqual(graph['status'], 'partial')
        self.assertNotIn('resolved', {item['resolution'] for item in graph['module_edges'] + graph['call_edges']})
