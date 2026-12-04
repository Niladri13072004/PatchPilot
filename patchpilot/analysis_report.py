"""Versioned, source-free repository analysis reports."""

import json
from pathlib import PurePosixPath
import re

from .project_intelligence import project_report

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
               'external_or_alias', 'local_export', 'dynamic_unresolved', 'commonjs_unresolved'}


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
                    'specifiers': [{'name': '*' if spec.get('name') == '*' else safe_identifier(spec.get('name')),
                                    'alias': safe_identifier(spec.get('alias'))}
                                   for spec in item_edge.get('specifiers', ())]}
            if resolution == 'resolved':
                if not target:
                    continue
                edge['resolved_path'] = target
            for flag in ('dynamic', 'type_only'):
                if item_edge.get(flag) is True:
                    edge[flag] = True
            if item_edge.get('kind') in {'default', 'star', 'named', 'declaration'}:
                edge['kind'] = item_edge['kind']
            edges.append(edge)
        result[field] = edges
    return {**result, 'symbols': symbols,
            'diagnostics': [{'kind': note['kind'], 'line': _number(note.get('line')) or 1,
                             'column': _number(note.get('column')) or 1}
                            for note in item.get('diagnostics', ()) if note.get('kind') in {'missing', 'syntax_error'}],
            'source_sha256': _digest(item.get('source_sha256'), 64),
            'flow_truncated': item.get('flow_truncated') is True}


def report_bytes(report):
    return len(json.dumps(report, ensure_ascii=True, separators=(',', ':')))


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
                    omitted=0, summary_counts=None, metadata=None):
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
    if report_bytes(report) > MAX_REPORT_BYTES:
        counts['truncated'] += counts['parsed']
        counts['parsed'] = 0
        report.update(status='partial', reason='analysis_output_limit', files=[])
        report['coverage'].update(status='partial', omitted_detail_entries=len(entries) + hidden)
        report['inventory']['files'] = []
        if metadata is not None:
            report['project_intelligence'] = project_report((), (), incomplete=True, safe_path=safe_path,
                                                           digest=_digest, truncation=TRUNCATION, summary=True)
    return report


def normalize_report(result, scope):
    if result.get('schema_version') != SCHEMA_VERSION:
        raise ValueError('Unsupported analysis schema')
    coverage = result['coverage']
    metadata = result['project_intelligence']['metadata'] if 'project_intelligence' in result else None
    return analysis_report(files=result['files'], inventory=result['inventory'], reason=result.get('reason'),
                           failed=coverage['status'] == 'failed', partial=result['status'] == 'partial',
                           scope=scope, omitted=coverage['omitted_detail_entries'],
                           summary_counts=coverage['counts'], metadata=metadata)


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


def navigation_facts(candidates):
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
