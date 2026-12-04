"""Rank source candidates against the issue and independently observed failures."""

from collections import Counter, defaultdict
from functools import cache
from heapq import nsmallest
import re

from .fixture import sha256
from .github import clean_title


def _terms(text):
    return {word.lower() for word in re.findall(r'[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|_|$)', text)
            if len(word) > 3}


def search_symbols(result, query, limit=12):
    """Search only parsed facts, with deterministic ranking and bounded results."""
    keywords = _terms(query)
    query = query.strip().casefold()
    if not query:
        return []

    def hits():
        for file in result.get('files', []):
            if file.get('parse_status') != 'ok':
                continue
            path = file['path']
            path_terms = _terms(path)
            for symbol in file['symbols']:
                name = symbol['name']
                exact = name.casefold() == query
                phrase = query in name.casefold() or query in path.casefold()
                matched = keywords & _terms(name)
                path_matches = keywords & path_terms
                if phrase or matched or path_matches:
                    rank = (-exact, -phrase, -len(matched), -len(path_matches),
                            path, symbol['start_line'], name)
                    yield rank, {'path': path, 'symbol': name, 'kind': symbol['type'],
                                 'line': symbol['start_line'], 'end_line': symbol['end_line'],
                                 'exported': symbol['exported'], 'matched_terms': sorted(matched | path_matches),
                                 **({'symbol_id': symbol['symbol_id']} if 'symbol_id' in symbol else {})}

    return [hit for _, hit in nsmallest(limit, hits(), key=lambda item: item[0])]


def module_navigation(result, paths, limit=12):
    """Read resolved import and re-export edges in both directions."""
    navigation = {path: {'dependencies': [], 'dependents': []} for path in paths}

    def add(edge):
        for path, field in ((edge['from'], 'dependencies'), (edge['to'], 'dependents')):
            if path in navigation and len(navigation[path][field]) < limit:
                navigation[path][field].append(edge)

    graph = result.get('relationship_graph')
    if graph and graph['status'] == 'complete':
        for edge in graph['module_edges']:
            if edge['resolution'] == 'resolved':
                add({'from': edge['from'], 'to': edge['to'], 'line': edge['evidence']['line'],
                     'kind': 'reexport' if edge['kind'] == 'reexport' else 'import'})
        return navigation

    for file in result.get('files', []):
        if file.get('parse_status') != 'ok':
            continue
        path = file['path']
        for kind in ('imports', 'exports'):
            for item in file.get(kind, []):
                if item['resolution'] != 'resolved':
                    continue
                target = item['resolved_path']
                edge = {'from': path, 'to': target, 'line': item['line'],
                        'kind': 'import' if kind == 'imports' else 'reexport'}
                add(edge)
    return navigation


def _prose(markdown):
    lines = []
    fence = None
    for line in markdown.splitlines():
        marker = line.lstrip()[:3]
        if marker in {'```', '~~~'}:
            fence = marker if fence is None else None if marker == fence else fence
        elif fence is None:
            lines.append(re.sub(r'`[^`]*`', ' ', line))
    return '\n'.join(lines)


def _candidates(file, title_terms, description_terms, scenario_terms):
    by_name = Counter(symbol['name'] for symbol in file['symbols'])
    functions = {symbol['name']: symbol for symbol in file['symbols']
                 if by_name[symbol['name']] == 1 and symbol['type'] in {'function', 'arrow_function'}}
    local_variables = defaultdict(list)
    for symbol in file['symbols']:
        if symbol['type'] == 'variable' and symbol['parent'] in functions:
            local_variables[symbol['parent']].append(symbol)
    dependencies = [
        {key: item[key] for key in ('line', 'module', 'resolution', 'resolved_path') if key in item}
        for item in (file['imports'] + file['exports'])
        if item['resolution'] == 'resolved'
    ][:12]
    context_terms = description_terms | scenario_terms

    @cache
    def function_context(name):
        branches = [item for item in functions[name].get('flow', []) if item['kind'] == 'early_return']
        references = []
        state_matches = set().union(*(_terms(item['condition']) for item in branches)) & context_terms
        for item in local_variables[name]:
            overlap = _terms(item['signature']) & context_terms
            if overlap:
                state_matches.update(overlap)
                references.append({'line': item['start_line'], 'symbol': item['name'],
                                   'excerpt': clean_title(item['signature']), 'matched_terms': sorted(overlap)})
                if len(references) == 4:
                    break
        return branches, references, state_matches

    ranked = {}
    for caller in file['symbols']:
        next_action = None
        for fact in reversed(caller.get('flow', [])):
            if fact['kind'] == 'member_call':
                action_terms = _terms(fact['receiver']) | _terms(fact['member'])
                matches = action_terms & title_terms
                if matches:
                    next_action = (fact, matches)
                continue
            callee = functions.get(fact['callee'])
            if next_action is None or callee is None or callee is caller or not fact['negated'] or fact['value']:
                continue
            action, matches = next_action
            related = _terms(callee['name']) & title_terms
            branches, references, state_matches = function_context(callee['name'])
            score = (len(matches), len(related), len(state_matches & scenario_terms), len(state_matches),
                     fact['line'] - action['line'])
            candidate = {
                'path': file['path'], 'symbol': callee['name'], 'kind': callee['type'],
                'start_line': callee['start_line'], 'end_line': callee['end_line'],
                'confidence': 'medium' if related and branches else 'low',
                'reasoning': 'The caller returns early when this function denies permission. '
                             'A later call in the same block matches the reported action. '
                             'Compare the guard conditions with the failing and control cases.',
                'matched_terms': sorted(matches | related),
                'state_terms': sorted(state_matches),
                'execution_path': {'kind': 'static_same_block', 'caller': caller['name'],
                                   'guard_line': fact['line'], 'guard_condition': clean_title(fact['condition']),
                                   'action_line': action['line'],
                                   'action': f"{action['receiver']}.{action['member']}"},
                'conditional_returns': [{'line': item['line'], 'condition': clean_title(item['condition']),
                                         'value': item['value']} for item in branches[:8]],
                'related_declarations': references,
                'resolved_modules': dependencies,
            }
            key = callee['name']
            if key not in ranked or score > ranked[key][0]:
                ranked[key] = score, candidate
    ordered = sorted(ranked.values(), key=lambda item: (tuple(-value for value in item[0]),
                                                        item[1]['start_line'], item[1]['symbol']))
    return [candidate for _, candidate in ordered[:12]]


def build_report(analysis, reproduction, issue_title, description, approved_blob):
    """Consume persisted syntax facts and execution evidence bound to identical bytes."""
    result = analysis['result'] or {}
    scope = result.get('scope') or {}
    files = result.get('files', [])
    execution = reproduction['execution'] or {}
    report = {
        'status': 'INSUFFICIENT_EVIDENCE',
        'session_id': reproduction['session_id'], 'job_id': reproduction['job_id'],
        'generation': reproduction['generation'], 'target_id': reproduction['target_id'],
        'base_commit_sha': analysis['base_commit_sha'],
        'workspace_attempt_id': str(analysis['workspace_attempt_id']),
        'source_sha256': scope.get('source_sha256'), 'git_blob_sha': scope.get('git_blob_sha'),
        'issue_description_sha256': sha256(description) if description else None,
        'reproduction_artifact_digest': execution.get('artifact_digest'),
        'reproduction_run_id': execution.get('run_id'), 'reproduction_verdict': reproduction['verdict'],
        'candidates': [],
    }
    if (analysis['status'] != 'COMPLETED' or len(files) != 1 or files[0]['parse_status'] != 'ok'
            or files[0].get('flow_truncated') is not False):
        return {**report, 'reason': 'STATIC_ANALYSIS_INCOMPLETE'}
    source, = files
    if (scope.get('kind') != 'pinned_file' or source['path'] != scope.get('path') or not source.get('source_sha256')
            or scope.get('git_blob_sha') != approved_blob or source.get('source_sha256') != scope.get('source_sha256')):
        return {**report, 'reason': 'ANALYSIS_SOURCE_MISMATCH'}
    if reproduction['verdict'] != 'REPRODUCED' or not execution.get('scenarios'):
        return {**report, 'reason': 'REPRODUCTION_NOT_CONFIRMED'}
    if (not execution.get('artifact_digest') or execution.get('source_sha256') != source['source_sha256']
            or execution.get('source_blob_sha') != approved_blob):
        return {**report, 'reason': 'REPRODUCTION_SOURCE_MISMATCH'}
    if not description or not (description_terms := _terms(_prose(description))):
        return {**report, 'reason': 'ISSUE_DESCRIPTION_UNAVAILABLE'}
    failed = [case for case in execution['scenarios'] if case['actual'] != case['expected']]
    controls = [case for case in execution['scenarios'] if case['actual'] == case['expected']]
    if not failed or not controls:
        return {**report, 'reason': 'REPRODUCTION_NOT_CONFIRMED'}
    scenario_terms = _terms(' '.join(case['name'] for case in failed))
    candidates = _candidates(source, _terms(issue_title), description_terms, scenario_terms)
    return {**report, 'status': 'RANKED' if candidates else 'INSUFFICIENT_EVIDENCE',
            'reason': None if candidates else 'NO_MATCHING_STATIC_PATH',
            'failed_scenarios': failed, 'control_scenarios': controls, 'candidates': candidates}
