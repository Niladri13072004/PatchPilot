"""Versioned, source-free repository analysis reports."""

import json
from pathlib import PurePosixPath
import re

from .project_intelligence import project_report
from .lexical_relationships import CALLABLE_KINDS, symbol_identity
from .repository_graph import MAX_GRAPH_BYTES, MAX_MODULE_EDGES, MAX_CALL_EDGES, MAX_EXPORT_EDGES, reverse_index
from .repository_context import MAX_CASES, MAX_CONTEXT_BYTES, TEST_MARKERS, context_report, is_test_path

from .github import SECRET_PATTERN


SCHEMA_VERSION = 2
MAX_REPORT_BYTES = 4 * 1024 * 1024
MODULE_EXTENSIONS = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs')
SOURCE_EXTENSIONS = (*MODULE_EXTENSIONS, '.py')
UNSUPPORTED_SOURCE = frozenset(('.mts', '.cts'))
FILE_STATES = ('parsed', 'skipped', 'unsupported', 'failed', 'truncated')
TRUNCATION = {'depth_limit', 'file_size_limit', 'total_bytes_limit', 'parser_output_limit',
              'analysis_timeout', 'analysis_output_limit', 'timeout',
              'parser_resource_limit', 'resource_or_process_failure', 'flow_limit',
              'inventory_timeout', 'directory_entry_limit', 'inventory_file_limit', 'metadata_file_limit'}
SKIPS = {'excluded_directory', 'sensitive_filename', 'unsupported_file_type', 'special_file',
         'unsafe_or_changed', 'link', 'binary', 'non_utf8', 'out_of_scope'} | TRUNCATION
PARSE_STATES = {'ok', 'error', 'invalid_input', 'invalid_path', 'invalid_limits', 'unsupported_file_type',
                'resource_or_parse_error', 'process_error'} | TRUNCATION
REPORT_REASONS = {'invalid_limits', 'ValueError', 'OSError', 'TimeoutError', 'WorkspaceAccessUnavailable',
                  'FileNotFoundError', 'PermissionError', 'ANALYZER_FAILED', 'NO_SUPPORTED_SOURCE_FILES',
                  'ANALYSIS_EMPTY', 'LEGACY_ANALYSIS'} | TRUNCATION
SYMBOL_KINDS = {'function', 'class', 'method', 'interface', 'type_alias', 'enum', 'variable', 'arrow_function'}
RESOLUTIONS = {'resolved', 'unresolved_relative', 'escaped_specifier_unresolved', 'outside_workspace',
               'external_or_alias', 'local_export', 'dynamic_unresolved', 'commonjs_unresolved',
               'ambiguous', 'shadowed', 'alias_unresolved', 'target_unparsed'}
GRAPH_RESOLUTIONS = (RESOLUTIONS - {'local_export'}) | {'unresolved_binding', 'unresolved_export', 'type_only',
                                                       'circular_unresolved', 'resolution_limit'}


def safe_identifier(value):
    if (isinstance(value, str) and 0 < len(value) <= 128 and not SECRET_PATTERN.search(value)
            and value.removeprefix('#').replace('$', '_').isidentifier()):
        return value
    return None


def safe_path(value):
    if (isinstance(value, str) and 0 < len(value) <= 1024 and not SECRET_PATTERN.search(value)
            and all(ch.isprintable() for ch in value) and not any(ch in value for ch in '\\:')):
        path = PurePosixPath(value)
        if not path.is_absolute() and '..' not in path.parts and path.as_posix() == value and path.parts:
            return value
    return None


def _words(value):
    # The parser emits identifier terms only. Never extract words from legacy source excerpts.
    if not isinstance(value, str) or len(value) > 512:
        return ''
    words = value.split()
    return ' '.join(words) if all(safe_identifier(word) for word in words) else ''


def _digest(value, size):
    return value if isinstance(value, str) and re.fullmatch(f'[a-f0-9]{{{size}}}', value) else None


def _number(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _flow(item):
    line = _number(item.get('line')) or 1
    if item.get('kind') == 'early_return':
        return {'kind': 'early_return', 'line': line, 'value': item.get('value') is True,
                'condition': _words(item.get('condition')), 'callee': safe_identifier(item.get('callee')),
                'negated': item.get('negated') is True}
    if item.get('kind') == 'member_call':
        receiver, member = safe_identifier(item.get('receiver')), safe_identifier(item.get('member'))
        if receiver and member:
            return {'kind': 'member_call', 'line': line, 'receiver': receiver, 'member': member}
    return None


def _specifiers(items):
    return [{'name': '*' if spec.get('name') == '*' else safe_identifier(spec.get('name')),
             'alias': safe_identifier(spec.get('alias')),
             **({'type_only': True} if spec.get('type_only') is True else {})} for spec in items]


def _file(item):
    path = safe_path(item.get('path'))
    if path is None:
        return None
    state = item.get('parse_status')
    if state not in PARSE_STATES:
        state = 'error'
    result = {'path': path, 'parse_status': state}
    if state != 'ok' and 'symbols' not in item:
        return result
    symbols = []
    for symbol in item.get('symbols', ()):
        if symbol.get('type') not in SYMBOL_KINDS:
            continue
        row = {'path': path, 'name': safe_identifier(symbol.get('name')) or '[redacted]',
               'type': symbol['type'], 'parent': safe_identifier(symbol.get('parent')),
               'exported': symbol.get('exported') is True, 'signature': _words(symbol.get('signature'))}
        for field in ('start_line', 'start_column', 'end_line', 'end_column'):
            row[field] = _number(symbol.get(field)) or 1
        if (scope_id := _digest(symbol.get('scope_id'), 64)) is not None:
            computed = symbol_identity(path, scope_id, row['type'], row['start_line'], row['start_column'])
            if symbol.get('symbol_id') != computed:
                raise ValueError('Symbol identity did not match the source location')
            row.update(scope_id=scope_id, symbol_id=computed)
        flow = [fact for raw in symbol.get('flow', ()) if (fact := _flow(raw)) is not None]
        if flow:
            row['flow'] = flow
        symbols.append(row)
    for field in ('imports', 'exports'):
        edges = []
        for item_edge in item.get(field, ()):
            resolution = item_edge.get('resolution')
            if resolution not in RESOLUTIONS:
                continue
            target = safe_path(item_edge.get('resolved_path'))
            edge = {'path': path, 'line': _number(item_edge.get('line')) or 1,
                    'resolution': resolution, 'module': target if resolution == 'resolved' else None,
                    'specifiers': _specifiers(item_edge.get('specifiers', ()))}
            if column := _number(item_edge.get('column')):
                edge['column'] = column
            if resolution == 'resolved':
                if not target:
                    continue
                edge['resolved_path'] = target
            for flag in ('dynamic', 'type_only', 'commonjs'):
                if item_edge.get(flag) is True:
                    edge[flag] = True
            if item_edge.get('kind') in {'default', 'star', 'named', 'declaration'}:
                edge['kind'] = item_edge['kind']
            edges.append(edge)
        result[field] = edges
    markers, line_count = [], _number(item.get('source_line_count'))
    if is_test_path(path) and state == 'ok' and line_count:
        supplied = item.get('test_markers', ())
        if len(supplied) > MAX_CASES:
            raise ValueError('Too many test declarations')
        for marker in supplied:
            kind, line, column = marker.get('kind'), _number(marker.get('line')), _number(marker.get('column'))
            if kind not in TEST_MARKERS or not line or line > line_count or not column:
                raise ValueError('Invalid test declaration location')
            markers.append({'kind': kind, 'line': line, 'column': column})
        if item.get('test_markers_truncated') is True:
            result['test_markers_truncated'] = True
    return {**result, 'symbols': symbols, **({'test_markers': markers} if markers else {}),
            **({'source_line_count': size} if (size := _number(item.get('source_line_count'))) else {}),
            'diagnostics': [{'kind': note['kind'], 'line': _number(note.get('line')) or 1,
                             'column': _number(note.get('column')) or 1}
                            for note in item.get('diagnostics', ()) if note.get('kind') in {'missing', 'syntax_error'}],
            'source_sha256': _digest(item.get('source_sha256'), 64),
            'flow_truncated': item.get('flow_truncated') is True}


def report_bytes(report):
    return len(json.dumps(report, ensure_ascii=True, separators=(',', ':')))


def _graph_report(raw, files, project, incomplete):
    module_paths = {path for path, file in files.items() if file['parse_status'] == 'ok'}
    symbols = {row['symbol_id']: row for file in files.values() if file['parse_status'] == 'ok'
               for row in file['symbols'] if 'symbol_id' in row}
    metadata = {row['path']: row['source_sha256'] for row in (project or {}).get('metadata', ())
                if row['status'] == 'parsed'}
    references = {(path, item['line'], item.get('column', 1), item.get('resolved_path'))
                  for path, file in files.items() if path in module_paths
                  for item in file['imports'] + file['exports'] if item['resolution'] == 'resolved'}
    graph = {'status': 'unavailable' if not module_paths else
             'partial' if incomplete or raw.get('status') != 'complete' else 'complete',
             'module_edges': [], 'export_edges': [], 'call_edges': []}
    if raw.get('reason') == 'graph_output_limit':
        graph.update(status='partial', reason='graph_output_limit')

    def evidence(path, value):
        line, column = _number(value.get('line')), _number(value.get('column'))
        checksum = _digest(value.get('source_sha256'), 64)
        if (path not in module_paths or value.get('path') != path or not line or not column or not checksum
                or checksum != files[path]['source_sha256'] or line > files[path].get('source_line_count', 0)):
            raise ValueError('Relationship evidence did not match parsed source')
        return {'path': path, 'line': line, 'column': column, 'source_sha256': checksum}

    def callable_symbol(value):
        if value not in symbols or symbols[value]['type'] not in CALLABLE_KINDS:
            raise ValueError('Relationship references an unknown callable')
        return symbols[value]

    for field, cap in (('module_edges', MAX_MODULE_EDGES), ('export_edges', MAX_EXPORT_EDGES), ('call_edges', MAX_CALL_EDGES)):
        incoming = raw.get(field, ())
        if len(incoming) > cap:
            raise ValueError('Relationship limit exceeded')
        for item in incoming:
            path, resolution = item.get('from'), item.get('resolution')
            if resolution not in GRAPH_RESOLUTIONS:
                raise ValueError('Invalid relationship resolution')
            proof = evidence(path, item['evidence'])
            row = {'from': path, 'resolution': resolution, 'evidence': proof}
            if field == 'module_edges':
                if item.get('kind') not in {'import', 'reexport', 'require', 'dynamic_import'}:
                    raise ValueError('Invalid module relationship kind')
                row['kind'] = item['kind']
                if resolution == 'resolved':
                    if (item.get('to') not in module_paths
                            or (path, proof['line'], proof['column'], item['to']) not in references):
                        raise ValueError('Module relationship references unparsed source')
                    row['to'] = item['to']
                if item.get('type_only') is True:
                    row['type_only'] = True
                specs = _specifiers(item.get('specifiers', ()))
                if specs:
                    row['specifiers'] = specs
                if config := item.get('config_evidence'):
                    config_path = config.get('path')
                    if (config_path not in metadata or not metadata[config_path]
                            or config.get('source_sha256') != metadata[config_path]
                            or PurePosixPath(config_path).name != 'tsconfig.json'
                            or config.get('field') != 'compilerOptions.paths'
                            or PurePosixPath(config_path).parent not in PurePosixPath(path).parents):
                        raise ValueError('Alias evidence did not match verified project metadata')
                    row['config_evidence'] = {key: config[key] for key in ('path', 'field', 'source_sha256')}
            elif field == 'export_edges':
                name = item.get('name')
                if name not in {'*', '**'} and not safe_identifier(name):
                    raise ValueError('Invalid export identity')
                row['name'] = name
                if resolution == 'resolved':
                    if symbol := item.get('symbol_id'):
                        if symbol not in symbols:
                            raise ValueError('Export references an unknown symbol')
                        row['symbol_id'] = symbol
                    elif item.get('to') in module_paths:
                        row['to'] = item['to']
                    else:
                        raise ValueError('Resolved export has no source target')
            else:
                caller = item.get('caller_id')
                if caller is not None:
                    owner = callable_symbol(caller)
                    point = proof['line'], proof['column']
                    if (owner['path'] != path or not (owner['start_line'], owner['start_column']) <= point
                            <= (owner['end_line'], owner['end_column'])):
                        raise ValueError('Call site is outside its declared caller')
                row['caller_id'] = caller
                if resolution == 'resolved':
                    callable_symbol(item.get('callee_id'))
                    row['callee_id'] = item['callee_id']
            graph[field].append(row)
    graph['reverse'] = reverse_index(graph)
    return graph


def _graph_summary():
    return {'status': 'partial', 'reason': 'graph_output_limit', 'module_edges': [], 'call_edges': [],
            'export_edges': [], 'reverse': {'dependents': {}, 'callers': {}}}


def _file_coverage(row, file, pending):
    skip = row.get('skipped')
    suffix = PurePosixPath(row['path']).suffix.lower()
    if skip in TRUNCATION:
        return 'truncated', skip
    if skip == 'sensitive_filename':
        return 'skipped', skip
    if skip == 'unsafe_or_changed':
        return 'failed', skip
    if suffix in UNSUPPORTED_SOURCE:
        return 'unsupported', 'unsupported_file_type'
    if file is not None:
        state = file['parse_status']
        if state in TRUNCATION or file.get('flow_truncated'):
            return 'truncated', 'flow_limit' if file.get('flow_truncated') else state
        return ('parsed', None) if state == 'ok' else ('failed', state)
    if suffix in SOURCE_EXTENSIONS:
        return ('failed', skip or 'process_error') if skip else ('truncated', pending)
    return 'skipped', skip or 'out_of_scope'


def analysis_report(*, files=(), inventory=None, reason=None, failed=False, partial=False, scope=None,
                    omitted=0, summary_counts=None, metadata=None, relationships=None, documents=None,
                    context_limited=False):
    """Construct a report from structured facts. Do not retain raw source or arbitrary fields."""
    inventory = inventory or {}
    source = [item for raw in files if (item := _file(raw)) is not None]
    by_path = {file['path']: file for file in source}
    partial = partial or len(files) != len(by_path)
    rows = {row['path']: row for row in inventory.get('files', ()) if safe_path(row.get('path'))}
    hidden = (_number(omitted) or 0) + sum(1 for row in inventory.get('files', ()) if not safe_path(row.get('path')))
    for path in by_path:
        rows.setdefault(path, {'path': path})
    counts = dict.fromkeys(FILE_STATES, 0)
    counts['skipped'] = hidden
    entries = []
    pending = reason if reason in TRUNCATION else 'analysis_timeout'
    for path, row in sorted(rows.items()):
        status, why = _file_coverage(row, by_path.get(path), pending)
        counts[status] += 1
        skip = row.get('skipped')
        entry = {'path': path, 'skipped': skip if skip in SKIPS else None,
                 'analysis_status': status, 'analysis_reason': why if why in SKIPS | PARSE_STATES else None}
        for field in ('is_test', 'is_config', 'is_instruction'):
            if field in row:
                entry[field] = row[field] is True
        for field, domain in (
            ('language', {'JavaScript', 'TypeScript', 'Python'}),
            ('category', {'source', 'test', 'instruction', 'configuration', 'documentation', 'asset'}),
        ):
            if row.get(field) in domain:
                entry[field] = row[field]
        if 'size' in row:
            entry['size'] = _number(row['size'])
        if 'extension' in row:
            suffix = PurePosixPath(path).suffix.lower()
            entry['extension'] = suffix if re.fullmatch(r'\.[a-z0-9]{1,16}', suffix) else ''
        entries.append(entry)
    if summary_counts is not None and not rows and reason == 'analysis_output_limit':
        counts = {state: _number(summary_counts.get(state)) or 0 for state in FILE_STATES}
        counts['truncated'] += counts['parsed']
        counts['parsed'] = 0
    incomplete = partial or bool(hidden) or any(counts[key] for key in ('unsupported', 'failed', 'truncated'))
    if failed:
        status, coverage = 'error', 'failed'
    elif counts['parsed']:
        status, coverage = ('partial', 'partial') if incomplete else ('ok', 'complete')
    elif counts['failed'] or counts['truncated'] or partial or hidden:
        status, coverage = 'partial', 'partial'
    elif counts['unsupported']:
        status, coverage, reason = 'error', 'unsupported', 'NO_SUPPORTED_SOURCE_FILES'
    else:
        status, coverage, reason = 'error', 'empty', 'ANALYSIS_EMPTY'
    report = {'schema_version': SCHEMA_VERSION, 'status': status, 'files': list(by_path.values()),
              'coverage': {'status': coverage, 'counts': counts,
                           'omitted_detail_entries': hidden},
              'inventory': {'files': entries, 'analyzed_bytes': _number(inventory.get('analyzed_bytes')) or 0,
                            'file_count': _number(inventory.get('file_count')) or len(rows)}}
    if reason in REPORT_REASONS:
        report['reason'] = reason
    if scope is not None:
        report['scope'] = {'kind': 'snapshot'}
        if scope.get('kind') == 'pinned_file':
            report['scope'] = {'kind': 'pinned_file', 'path': safe_path(scope.get('path')),
                               'git_blob_sha': _digest(scope.get('git_blob_sha'), 40),
                               'source_sha256': _digest(scope.get('source_sha256'), 64)}
    if metadata is not None:
        report['project_intelligence'] = project_report(metadata, entries, incomplete=incomplete or failed,
                                                       safe_path=safe_path, digest=_digest, truncation=TRUNCATION,
                                                       summary=reason == 'analysis_output_limit' and not entries)
    if relationships is not None:
        graph = _graph_report(relationships, by_path, report.get('project_intelligence'), incomplete or failed)
        report['relationship_graph'] = graph
        if report_bytes(graph) > MAX_GRAPH_BYTES or report_bytes(report) > MAX_REPORT_BYTES:
            report['relationship_graph'] = _graph_summary()
    if documents is not None:
        context = context_report(report, documents, digest=_digest, incomplete=incomplete or failed,
                                 limited=context_limited)
        report['repository_context'] = context
        if report_bytes(context) > MAX_CONTEXT_BYTES or report_bytes(report) > MAX_REPORT_BYTES:
            report['repository_context'] = context_report(report, (), digest=_digest, incomplete=True, limited=True)
    if report_bytes(report) > MAX_REPORT_BYTES:
        counts['truncated'] += counts['parsed']
        counts['parsed'] = 0
        report.update(status='partial', reason='analysis_output_limit', files=[])
        report['coverage'].update(status='partial', omitted_detail_entries=len(entries) + hidden)
        report['inventory']['files'] = []
        if metadata is not None:
            report['project_intelligence'] = project_report((), (), incomplete=True, safe_path=safe_path,
                                                           digest=_digest, truncation=TRUNCATION, summary=True)
        if relationships is not None:
            report['relationship_graph'] = _graph_summary()
        if documents is not None:
            report['repository_context'] = context_report(report, (), digest=_digest, incomplete=True, limited=True)
    return report


def normalize_report(result, scope):
    if result.get('schema_version') != SCHEMA_VERSION:
        raise ValueError('Unsupported analysis schema')
    coverage = result['coverage']
    metadata = result['project_intelligence']['metadata'] if 'project_intelligence' in result else None
    context = result.get('repository_context')
    return analysis_report(files=result['files'], inventory=result['inventory'], reason=result.get('reason'),
                           failed=coverage['status'] == 'failed', partial=result['status'] == 'partial',
                           scope=scope, omitted=coverage['omitted_detail_entries'],
                           summary_counts=coverage['counts'], metadata=metadata,
                           relationships=result.get('relationship_graph'),
                           documents=context['documentation']['documents'] if context is not None else None,
                           context_limited=context is not None and context.get('reason') == 'context_output_limit')


def legacy_report(result):
    """Keep legacy navigation metadata available without returning old source excerpts."""
    files = []
    for file in result.get('files', ()):
        if not isinstance(file, dict):
            continue
        symbols = [{**symbol, 'signature': '', 'flow': []} for symbol in file.get('symbols', ())]
        files.append({**file, 'symbols': symbols})
    projected = analysis_report(files=files, inventory=result.get('inventory'), scope=result.get('scope'),
                                partial=True, reason='LEGACY_ANALYSIS')
    projected['schema_version'] = 1
    projected['coverage']['status'] = 'unknown'
    return projected


def navigation_facts(candidates, report=None):
    sources = {row['symbol_id']: row for file in (report or {}).get('files', ())
               if file['parse_status'] == 'ok' for row in file['symbols'] if 'symbol_id' in row}
    graph = (report or {}).get('relationship_graph')
    result = []
    for candidate in candidates[:12]:
        name = safe_identifier(candidate.get('symbol'))
        if not name:
            continue
        entry = {'symbol': name}
        path = safe_path(candidate.get('path'))
        if path:
            entry['path'] = path
        if candidate.get('kind') in SYMBOL_KINDS:
            entry['kind'] = candidate['kind']
        for field in ('line', 'end_line'):
            if (value := _number(candidate.get(field))) is not None:
                entry[field] = value
        symbol_id = candidate.get('symbol_id')
        if (symbol := sources.get(symbol_id)) and (
                symbol['path'], symbol['start_line'], symbol['name']) == (path, entry.get('line'), name):
            entry['symbol_id'] = symbol_id
            if graph:
                entry['callers'] = list(graph['reverse']['callers'].get(symbol_id, ())[:8])
        if 'exported' in candidate:
            entry['exported'] = candidate['exported'] is True
        if 'matched_terms' in candidate:
            entry['matched_terms'] = [word for word in candidate['matched_terms'][:32] if safe_identifier(word)]
        for field in ('dependencies', 'dependents'):
            if field not in candidate:
                continue
            entry[field] = [{'from': start, 'to': end, 'line': _number(edge.get('line')) or 1, 'kind': edge['kind']}
                            for edge in candidate[field][:12]
                            if (start := safe_path(edge.get('from'))) and (end := safe_path(edge.get('to')))
                            and edge.get('kind') in {'import', 'reexport'}]
        result.append(entry)
    return result
