import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from patchpilot.analysis_report import normalize_report, report_bytes
from patchpilot.ast_engine import analyze_repository, parse_file
from patchpilot.repository_inventory import InventoryLimits, inventory


GOLDEN = json.loads((Path(__file__).parent / 'fixtures' / 'ri2-projects.json').read_text(encoding='utf-8'))
LINUX = sys.platform.startswith('linux')


class ProjectIntelligenceTests(unittest.TestCase):
    def snapshot(self, files):
        root = Path(self.enterContext(TemporaryDirectory()))
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode())
        return root

    def assert_golden(self, spec, report):
        result = report['project_intelligence']
        self.assertEqual(report['schema_version'], 2)
        self.assertEqual(report['coverage']['status'], 'complete')
        self.assertEqual(result['status'], 'complete')

        def claim_rows(items):
            return [[item['name'], item['evidence']['path'], item['evidence']['field']] for item in items]

        actual = []
        for project in result['projects']:
            self.assertEqual(project['status'], 'detected')
            self.assertTrue(project['evidence'])
            for ev in project['evidence']:
                self.assertIn(ev['path'], spec['files'])
            actual.append({key: project[key] for key in ('root', 'kinds')} | {
                key: [item['name'] for item in project[key]]
                for key in ('languages', 'packages', 'scripts', 'test_conventions')} | {
                key: claim_rows(project[key]) for key in ('frameworks', 'build_targets')} | {
                'entry_points': [entry['target'] for entry in project['entry_points']]})
        self.assertEqual(actual, spec['projects'])
        self.assertEqual([[item['root'], item['evidence']['path'], item['evidence']['field'], item['members']]
                          for item in result['workspaces'] if item['status'] == 'declared'], spec['workspaces'])
        self.assertTrue(all(row['source_sha256'] == hashlib.sha256(spec['files'][row['path']].encode()).hexdigest()
                            for row in result['metadata']))
        self.assertNotIn('_canary', json.dumps(report))
        self.assertEqual(normalize_report(report, {'kind': 'snapshot'}), {**report, 'scope': {'kind': 'snapshot'}})

    def test_golden_fixtures_with_isolated_parsers(self):
        for name, spec in GOLDEN.items():
            with self.subTest(name=name):
                root = self.snapshot(spec['files'])
                # On Windows, use trusted synthetic input for parser and projection only.
                # The production reader and the real Linux golden suite always use confinement.
                if LINUX:
                    report = analyze_repository(root)
                else:
                    with patch('patchpilot.ast_engine.inventory', return_value=inventory(root, secure=False)):
                        report = analyze_repository(root)
                self.assert_golden(spec, report)
                if name == 'python':
                    facts = next(item for item in report['files'] if item['path'] == 'src/demo/cli.py')
                    self.assertEqual(facts['imports'][0]['resolved_path'], 'src/demo/util.py')
                    main = next(item for item in facts['symbols'] if item['name'] == 'main')
                    self.assertEqual(main['signature'], 'main token')

    def test_python_isolated_symbols_errors_and_limits(self):
        code = ('import os.path as p\nclass Runner:\n    async def run(self, item="hidden_literal"):\n'
                '        x, y = 1, 2\n        def nested():\n            return item\n'
                '        return __import__("hidden_module")\ntype Alias = str\nraise AssertionError("do not run this")\n')
        result = parse_file('app.py', code)
        self.assertEqual(result['parse_status'], 'ok')
        self.assertEqual([(item['name'], item['type'], item['parent'], item['start_line']) for item in result['symbols']],
                         [('Runner', 'class', None, 2), ('run', 'method', 'Runner', 3),
                          ('x', 'variable', 'run', 4), ('y', 'variable', 'run', 4),
                          ('nested', 'function', 'run', 5), ('Alias', 'type_alias', None, 8)])
        self.assertEqual(result['imports'][0]['specifiers'], [{'name':'os', 'alias':'p'}])
        self.assertEqual(result['imports'][1]['resolution'], 'dynamic_unresolved')
        self.assertNotIn('hidden_', json.dumps(result))
        for limits, status in (({'max_nodes': 2}, 'parser_resource_limit'), ({'max_symbols': 1}, 'parser_resource_limit'),
                               ({'max_imports': 1}, 'parser_resource_limit'), ({'timeout_seconds': 0.001}, 'timeout'),
                               ({'max_file_bytes': 4}, 'file_size_limit')):
            with self.subTest(limits=limits):
                self.assertEqual(parse_file('app.py', code, **limits)['parse_status'], status)
        self.assertNotEqual(parse_file('app.py', code, memory_bytes=1)['parse_status'], 'ok')
        error = parse_file('broken.py', 'def f(**secret_value = "syntax_canary"): pass')
        self.assertEqual(error['parse_status'], 'error')
        self.assertNotIn('syntax_canary', json.dumps(error))

    def test_ambiguous_invalid_and_unsupported_metadata(self):
        root = self.snapshot({'app.py': 'pass', 'src/app.py': 'pass', 'legacy.mts': 'export {};',
                              'package.json': '{"workspaces":["hidden*/**", "missing/*"],'
                                              '"exports":{"import":"remote_literal_canary"}}',
                              'bad/package.json': '{"main":"one.js","main":"two.js"}',
                              'bad/tsconfig.json': '{"compilerOptions": {,}}',
                              'tsconfig.json': '{"extends":"workspace_secret_canary"}',
                              'pyproject.toml': '[project.scripts]\nhello="app:main"\n'
                                                '[build-system]\nbuild-backend="untrusted_backend_canary"\n'})
        with patch('patchpilot.ast_engine.inventory', return_value=inventory(root, secure=False)):
            report = analyze_repository(root)
        self.assertEqual(report['coverage']['status'], 'partial')
        self.assertEqual(report['coverage']['counts']['unsupported'], 1)
        projects = report['project_intelligence']
        self.assertEqual(projects['status'], 'partial')
        rows = {item['path']: item for item in projects['metadata']}
        self.assertEqual(rows['bad/package.json']['status'], 'failed')
        self.assertEqual(rows['bad/tsconfig.json']['status'], 'failed')
        self.assertEqual(rows['tsconfig.json']['unresolved'], ['unresolved_path_aliases', 'unresolved_tsconfig_inheritance'])
        self.assertEqual(rows['pyproject.toml']['unresolved'], ['ambiguous_target','unresolved_build_backend'])
        self.assertEqual(rows['package.json']['unresolved'], ['unsupported_entry_shape', 'unsupported_workspace_pattern',
                                                              'workspace_member_missing'])
        self.assertEqual(projects['workspaces'][0]['status'], 'unresolved')
        self.assertEqual(projects['projects'][0]['entry_points'], [])
        self.assertEqual(projects['projects'][0]['build_targets'], [])
        self.assertNotIn('_canary', json.dumps(report))

    def test_metadata_only_and_budgeted_coverage(self):
        root = self.snapshot({'package.json': '{"scripts":{"build":"exit 12"}}'})
        with patch('patchpilot.ast_engine.inventory', return_value=inventory(root, secure=False)):
            report = analyze_repository(root)
        self.assertEqual(report['coverage']['status'], 'empty')
        self.assertEqual(report['project_intelligence']['status'], 'complete')
        root = self.snapshot({'app.js': 'const x = 1;', 'package.json': '{}' + ' ' * 512, 'tsconfig.json': '{}'})
        limits = InventoryLimits(max_file_bytes=32)
        with patch('patchpilot.ast_engine.inventory', return_value=inventory(root, secure=False, limits=limits)):
            report = analyze_repository(root, inventory_limits=limits)
        self.assertEqual(report['project_intelligence']['status'], 'partial')
        self.assertEqual(report['project_intelligence']['metadata'][0]['parse_status'], 'file_size_limit')
        with (patch('patchpilot.ast_engine.inventory', return_value=inventory(root, secure=False)),
              patch('patchpilot.ast_engine.METADATA_LIMIT', 1), patch('patchpilot.project_intelligence.METADATA_LIMIT', 1)):
            report = analyze_repository(root)
        self.assertEqual(report['project_intelligence']['metadata'][1]['parse_status'], 'metadata_file_limit')
        self.assertEqual(report['project_intelligence']['status'], 'partial')
        with patch('patchpilot.analysis_report.MAX_REPORT_BYTES', 900):
            summary = normalize_report(report, {'kind': 'snapshot'})
            self.assertEqual(normalize_report(summary, summary['scope']), summary)
        self.assertLessEqual(report_bytes(summary), 900)
        self.assertEqual(summary['project_intelligence']['reason'], 'analysis_output_limit')

    @unittest.skipUnless(LINUX, 'requires Linux openat2 for real metadata confinement')
    def test_real_metadata_cannot_follow_links_or_enter_verified_snapshot(self):
        outside = self.snapshot({'outside.json': '{"dependencies":{"express":"*"}}'})
        root = self.snapshot({'index.js': 'const x = 1;'})
        (root / 'package.json').symlink_to(outside / 'outside.json')
        report = analyze_repository(root)
        self.assertEqual(report['project_intelligence']['metadata'][0]['status'], 'failed')
        self.assertEqual(report['project_intelligence']['projects'][0]['frameworks'], [])
        (root / 'package.json').unlink()
        (root / 'package.json').hardlink_to(outside / 'outside.json')
        self.assertEqual(analyze_repository(root)['coverage']['status'], 'failed')
        (root / 'package.json').unlink()
        (root / 'package.json').write_text('{}', encoding='utf-8')
        verified = {'index.js': hashlib.sha256((root / 'index.js').read_bytes()).hexdigest()}
        self.assertEqual(analyze_repository(root, verified_files=verified)['coverage']['status'], 'failed')

    @unittest.skipUnless(LINUX, 'requires Linux openat2 for repeated real inventory')
    def test_mixed_report_is_deterministic_with_real_inventory(self):
        root = self.snapshot(GOLDEN['mixed']['files'])
        self.assertEqual(analyze_repository(root), analyze_repository(root))
