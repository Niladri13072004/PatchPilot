import unittest
import sys
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from patchpilot.ast_engine import parse_file, analyze_repository, ParserLimits
from patchpilot.repository_inventory import InventoryLimits


class AstEngineTests(unittest.TestCase):
    def test_typescript_symbols_and_modules(self):
        result = parse_file('src/a.ts', '''
import { x } from './x';
export interface Shape { size: number }
export type Name = string;
export enum Color { Red }
export class Widget { method(x: number) { function nested() {} } }
export const value = 1;
export { x } from './x';
''', timeout_seconds=30)
        self.assertEqual(result['parse_status'], 'ok')
        symbols = {(x['name'], x['type']) for x in result['symbols']}
        for expected in [('Shape', 'interface'), ('Name', 'type_alias'), ('Color', 'enum'),
                         ('Widget', 'class'), ('method', 'method'), ('nested', 'function'), ('value', 'variable')]:
            self.assertIn(expected, symbols)
        self.assertEqual(result['imports'][0]['module'], './x')
        self.assertEqual(result['exports'][-1]['module'], './x')
        self.assertEqual(next(x for x in result['symbols'] if x['name'] == 'nested')['parent'], 'method')

    def test_js_dynamic_and_parse_errors(self):
        self.assertEqual(parse_file('a.js', 'const a = import(name)', timeout_seconds=30)['imports'][0]['resolution'],
                         'dynamic_unresolved')
        self.assertEqual(parse_file('a.ts', 'function {', timeout_seconds=30)['parse_status'], 'error')
        self.assertEqual(parse_file('a.js', 'const a = 1;', max_nodes=1, timeout_seconds=30)['parse_status'],
                         'parser_resource_limit')

    def test_public_parse_is_isolated_and_bounded(self):
        self.assertEqual(parse_file('a.js', 'x' * 12, max_file_bytes=4)['parse_status'], 'file_size_limit')
        self.assertEqual(parse_file('../outside.js', 'x')['parse_status'], 'invalid_path')
        self.assertEqual(parse_file('a.js', 'const a=1;', timeout_seconds=0.000001)['parse_status'], 'timeout')
        self.assertNotEqual(parse_file('a.js', 'const a=1;', memory_bytes=1)['parse_status'], 'ok')

    def test_parser_child_ignores_untrusted_cwd_and_pythonpath(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / 'executed'
            payload = 'from pathlib import Path\nPath(%r).write_text("executed")\n' % str(marker)
            (root / 'sitecustomize.py').write_text(payload, encoding='utf-8')
            (root / 'tree_sitter.py').write_text(payload, encoding='utf-8')
            previous = Path.cwd()
            try:
                os.chdir(root)
                with patch.dict(os.environ, {'PYTHONPATH': str(root)}):
                    result = parse_file('sample.js', 'export const safe = 1;', timeout_seconds=30)
            finally:
                os.chdir(previous)
            self.assertEqual(result['parse_status'], 'ok')
            self.assertFalse(marker.exists())

    def test_repository_analysis_requests_confined_inventory_and_never_falls_back(self):
        from patchpilot.secure_workspace import WorkspaceAccessUnavailable
        with patch('patchpilot.ast_engine.inventory', side_effect=WorkspaceAccessUnavailable('unavailable')) as reader:
            result = analyze_repository(Path.cwd())
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['reason'], 'WorkspaceAccessUnavailable')
        self.assertEqual(reader.call_count, 1)
        self.assertIs(reader.call_args.kwargs['secure'], True)

    def test_default_arrow_and_named_export(self):
        result = parse_file('a.ts', 'export default function() {}\nconst f = (x:number) => x; export {f as renamed};', timeout_seconds=30)
        names = {item['name']: item for item in result['symbols']}
        self.assertEqual(names['default']['type'], 'function')
        self.assertEqual(names['f']['type'], 'arrow_function')
        self.assertTrue(names['f']['exported'])
        self.assertEqual(result['exports'][-1]['specifiers'][0]['alias'], 'renamed')

    def test_default_and_reexports(self):
        result = parse_file('exports.ts', "export * from './other'; export { default as Widget } from './widget'; export default class {}", timeout_seconds=30)
        self.assertEqual([entry['kind'] for entry in result['exports']], ['star', 'named', 'default'])
        self.assertEqual(result['exports'][1]['specifiers'][0]['alias'], 'Widget')

    def test_default_arrow_and_namespace_reexport(self):
        result = parse_file('a.ts', "export /* keep */ default () => { const local = 1; };"
                                    " export * as tools from './tools';", timeout_seconds=30)
        self.assertEqual(result['parse_status'], 'ok')
        self.assertEqual(result['exports'][0]['kind'], 'default')
        self.assertEqual(result['exports'][1]['specifiers'], [{'name': '*', 'alias': 'tools'}])
        symbols = {item['name']: item for item in result['symbols']}
        self.assertEqual(symbols['default']['type'], 'arrow_function')
        self.assertEqual(symbols['local']['parent'], 'default')
        self.assertFalse(symbols['local']['exported'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'secure workspace analysis requires Linux openat2')
    def test_isolated_deterministic_resolution_and_limits(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'a.ts').write_text("import { b } from './b'; import './missing';", encoding='utf-8')
            (root / 'b.ts').write_text("import './a'; export const b = 1;", encoding='utf-8')
            generous_inventory = InventoryLimits(timeout_seconds=120)
            generous_parser = ParserLimits(timeout_seconds=30)
            one = analyze_repository(root, inventory_limits=generous_inventory, parser_limits=generous_parser)
            self.assertEqual(one['status'], 'ok')
            self.assertEqual(one, analyze_repository(root, inventory_limits=generous_inventory, parser_limits=generous_parser))
            files = {item['path']: item for item in one['files']}
            self.assertEqual(files['a.ts']['imports'][0]['resolved_path'], 'b.ts')
            self.assertEqual(files['a.ts']['imports'][1]['resolution'], 'unresolved_relative')
            self.assertEqual(files['b.ts']['imports'][0]['resolved_path'], 'a.ts')
            limited = analyze_repository(root, parser_limits=ParserLimits(timeout_seconds=0.000001))
            self.assertEqual(limited['files'][0]['parse_status'], 'timeout')
            mem = analyze_repository(root, parser_limits=ParserLimits(memory_bytes=1))
            self.assertNotEqual(mem['files'][0]['parse_status'], 'ok')
            small = analyze_repository(root, inventory_limits=InventoryLimits(max_file_bytes=2))
            self.assertEqual(small['files'], [])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'secure workspace analysis requires Linux openat2')
    def test_symbol_import_limits_and_workspace_escape(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'a.js').write_text("import '../outside'; import './missing'; const a=1,b=2;", encoding='utf-8')
            report = analyze_repository(root)
            self.assertEqual(report['files'][0]['imports'][0]['resolution'], 'outside_workspace')
            for limits in (ParserLimits(max_symbols=1), ParserLimits(max_imports=1)):
                report = analyze_repository(root, parser_limits=limits)
                self.assertEqual(report['files'][0]['parse_status'], 'parser_resource_limit')
                self.assertEqual(report['coverage']['counts']['truncated'], 1)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'secure workspace analysis requires Linux openat2')
    def test_symlink_is_not_read(self):
        with TemporaryDirectory() as folder, TemporaryDirectory() as outside:
            root = Path(folder)
            secret = Path(outside) / 'secret.js'
            secret.write_text('const secret = 42;', encoding='utf-8')
            try:
                (root / 'linked.js').symlink_to(secret)
            except OSError:
                self.skipTest('Creating symbolic links is unavailable')
            result = analyze_repository(root)
            self.assertEqual(result['files'], [])
            self.assertEqual(result['inventory']['files'][0]['skipped'], 'link')

    @unittest.skipUnless(sys.platform == 'win32', 'Windows fail-closed behavior')
    def test_windows_workspace_analysis_fails_closed(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'secret.js').write_text('const example = 1;', encoding='utf-8')
            result = analyze_repository(root)
            self.assertEqual(result['status'], 'error')
            self.assertEqual(result['reason'], 'WorkspaceAccessUnavailable')
            self.assertEqual(result['files'], [])

class ImportBindingTests(unittest.TestCase):
    def test_default_named_and_namespace_imports(self):
        result = parse_file('src/a.ts', 'import d, { x as y, z } from "./x"; import * as q from "./q";', timeout_seconds=30)
        self.assertEqual(result['parse_status'], 'ok')
        self.assertEqual(result['imports'][0]['specifiers'], [
            {'name': 'default', 'alias': 'd'}, {'name': 'x', 'alias': 'y'}, {'name': 'z', 'alias': None}])
        self.assertEqual(result['imports'][1]['specifiers'], [{'name': '*', 'alias': 'q'}])

class ResolutionTests(unittest.TestCase):
    def test_does_not_resolve_import_to_unsupported_inventory_file(self):
        catalog = {'files': [{'path': 'a.js', 'skipped': None}, {'path': 'data.json', 'skipped': None}]}
        with patch('patchpilot.ast_engine.inventory', return_value=(catalog, {'a.js': 'import "./data.json";'})):
            result = analyze_repository(Path.cwd())
        self.assertEqual(result['files'][0]['imports'][0]['resolution'], 'unresolved_relative')

class ExtractionEdgeCases(unittest.TestCase):
    def test_aliases_dynamic_and_duplicate_names(self):
        source = 'import { oldName as local } from "./mod"; function same() {} function outer() { function same() {} } const p = import(name);'
        result = parse_file('src/a.js', source, timeout_seconds=30)
        self.assertEqual(result['parse_status'], 'ok')
        self.assertEqual(result['imports'][0]['specifiers'], [{'name': 'oldName', 'alias': 'local'}])
        self.assertEqual(result['imports'][1]['resolution'], 'dynamic_unresolved')
        names = [symbol for symbol in result['symbols'] if symbol['name'] == 'same']
        self.assertEqual(len(names), 2)
        self.assertEqual([item['parent'] for item in names], [None, 'outer'])

    def test_missing_circular_nested_index_and_unsupported_modules(self):
        catalog = {'files': [{'path': path, 'skipped': None} for path in (
            'src/a.ts', 'src/b/index.ts', 'src/b/inner.ts', 'src/data.json')]}
        texts = {'src/a.ts': 'import "./b"; import "./missing"; import "./data.json";',
                 'src/b/index.ts': 'import "./inner";', 'src/b/inner.ts': 'import "../a";'}
        with patch('patchpilot.ast_engine.inventory', return_value=(catalog, texts)):
            report = analyze_repository(Path.cwd(), parser_limits=ParserLimits(timeout_seconds=30))
        files = {item['path']: item for item in report['files']}
        self.assertEqual(files['src/a.ts']['imports'][0]['resolved_path'], 'src/b/index.ts')
        self.assertEqual(files['src/a.ts']['imports'][1]['resolution'], 'unresolved_relative')
        self.assertEqual(files['src/a.ts']['imports'][2]['resolution'], 'unresolved_relative')
        self.assertEqual(files['src/b/index.ts']['imports'][0]['resolved_path'], 'src/b/inner.ts')
        self.assertEqual(files['src/b/inner.ts']['imports'][0]['resolved_path'], 'src/a.ts')

    def test_malformed_and_unsupported(self):
        malformed = parse_file('bad.ts', 'function {', timeout_seconds=30)
        self.assertEqual(malformed['parse_status'], 'error')
        self.assertEqual(malformed['diagnostics'][0]['line'], 1)
        self.assertNotEqual(parse_file('not.json', '{}', timeout_seconds=30)['parse_status'], 'ok')

    def test_dynamic_import_is_reported_without_preserving_the_raw_literal(self):
        catalog = {'files': [{'path': name, 'skipped': None} for name in ('main.js', 'dep.js')]}
        texts = {'main.js': 'void import("./dep");', 'dep.js': 'export const x = 1;'}
        with patch('patchpilot.ast_engine.inventory', return_value=(catalog, texts)):
            result = analyze_repository(Path.cwd(), parser_limits=ParserLimits(timeout_seconds=30))
        event, = next(item for item in result['files'] if item['path'] == 'main.js')['imports']
        self.assertTrue(event['dynamic'])
        self.assertIsNone(event['module'])
        self.assertEqual(event['resolution'], 'dynamic_unresolved')
        self.assertNotIn('resolved_path', event)

    def test_empty_unsupported_and_omitted_subtree_never_report_complete(self):
        for files, texts, expected in [
            ([], {}, 'empty'),
            ([{'path':'only.mts', 'skipped':None}], {'only.mts':'export {};'}, 'unsupported'),
            ([{'path':'ok.ts', 'skipped':None}, {'path':'too/deep', 'skipped':'depth_limit'}],
             {'ok.ts':'const value = 1;'}, 'partial'),
        ]:
            with self.subTest(expected=expected), patch('patchpilot.ast_engine.inventory',
                                                       return_value=({'files': files}, texts)):
                report = analyze_repository(Path.cwd())
                self.assertEqual(report['schema_version'], 2)
                self.assertEqual(report['coverage']['status'], expected)
                self.assertNotEqual(report['status'], 'ok')
                if expected == 'partial':
                    self.assertEqual(report['coverage']['counts']['truncated'], 1)

    def test_coverage_buckets_and_parser_output_limit(self):
        rows = [
            {'path':'ok.js', 'skipped':None}, {'path':'bad.ts', 'skipped':None},
            {'path':'source.cts', 'skipped':None}, {'path':'test.env', 'skipped':'sensitive_filename'},
            {'path':'oversized.ts', 'skipped':'file_size_limit'},
        ]
        with patch('patchpilot.ast_engine.inventory', return_value=(
                {'files': rows}, {'ok.js':'const a = 1;', 'bad.ts':'function {'})):
            report = analyze_repository(Path.cwd())
        self.assertEqual(report['coverage']['counts'],
                         {'parsed':1, 'skipped':1, 'unsupported':1, 'failed':1, 'truncated':1})
        with patch('patchpilot.ast_engine.MAX_REPORT_BYTES', 64):
            result = parse_file('a.js', 'const a = 1;')
        self.assertEqual(result['parse_status'], 'parser_output_limit')

    def test_named_default_bindings_and_dependency_uncertainty(self):
        source = """
            import type { Shape } from './types';
            const dep = require('./module');
            const runtime = require(suppliedName);
            function named() { return dep(); }
            export default named;
        """
        facts = parse_file('main.ts', source)
        self.assertEqual(facts['parse_status'], 'ok')
        self.assertTrue(next(item for item in facts['symbols'] if item['name'] == 'named')['exported'])
        self.assertTrue(facts['imports'][0]['type_only'])
        self.assertEqual(facts['imports'][1]['resolution'], 'unresolved_relative')
        self.assertEqual(facts['imports'][2]['resolution'], 'commonjs_unresolved')

    def test_report_budget_omits_details_without_losing_truncation_counts(self):
        from patchpilot.analysis_report import analysis_report, normalize_report, report_bytes
        files = [{'path':f'file-{index}.ts', 'parse_status':'ok'} for index in range(25)]
        with patch('patchpilot.analysis_report.MAX_REPORT_BYTES', 512):
            report = analysis_report(files=files)
        self.assertLessEqual(report_bytes(report), 512)
        self.assertEqual(report['coverage']['counts']['truncated'], 25)
        self.assertEqual(report['files'], [])
        rebuilt = normalize_report(report, {'kind':'snapshot'})
        self.assertEqual(rebuilt['coverage'], report['coverage'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'secure workspace analysis requires Linux openat2')
    def test_real_depth_limited_workspace_is_explicitly_partial(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'visible.ts').write_text('const value = 1;', encoding='utf-8')
            deeper = root / 'nested' / 'deeper'
            deeper.mkdir(parents=True)
            (deeper / 'omitted.ts').write_text('const unseen = 1;', encoding='utf-8')
            report = analyze_repository(root, inventory_limits=InventoryLimits(max_depth=1))
        self.assertEqual(report['coverage']['status'], 'partial')
        self.assertEqual(report['coverage']['counts']['parsed'], 1)
        self.assertEqual(report['coverage']['counts']['truncated'], 1)
        skipped = next(item for item in report['inventory']['files'] if item['path'] == 'nested/deeper')
        self.assertEqual(skipped['analysis_reason'], 'depth_limit')
