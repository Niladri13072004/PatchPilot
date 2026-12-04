"""Read static test and documentation evidence from an authorized analysis."""

from collections import defaultdict, deque
from hashlib import sha256
from pathlib import PurePosixPath
import re

from .project_intelligence import SOURCE_LANGUAGES


MAX_DOCUMENTS = 64
MAX_DOCUMENT_BYTES = 96 * 1024
MAX_SECTIONS = 24
MAX_TESTS = 96
MAX_CASES = 32
MAX_MAPPINGS = 512
MAX_CONTEXT_BYTES = 512 * 1024
MAX_TRACE = 6
MAX_TEST_STEPS = 1024
TEST_MARKERS = {'test', 'it', 'describe'}
DOC_EXTENSIONS = {'.md', '.markdown', '.rst', '.txt'}
TOPICS = {
    'overview': {'overview', 'introduction', 'about'},
    'setup': {'install', 'installation', 'setup', 'getting started', 'prerequisites'},
    'usage': {'usage', 'quickstart', 'quick start', 'examples'},
    'development': {'development', 'contributing', 'contribution', 'workflow', 'build'},
    'testing': {'test', 'tests', 'testing', 'running tests'},
    'architecture': {'architecture', 'design', 'system design', 'components', 'data flow', 'project structure'},
    'security': {'security', 'permissions', 'safety'},
    'deployment': {'deployment', 'release'},
    'api': {'api', 'api reference', 'interfaces'},
}
SECTION_KINDS = {'section', *TOPICS}


def doc_kind(path):
    location = PurePosixPath(path)
    name, suffix = location.stem.casefold(), location.suffix.casefold()
    if suffix not in DOC_EXTENSIONS and suffix:
        return None
    if name == 'readme':
        return 'readme'
    if name in {'contributing', 'contributors', 'contribution-guide'}:
        return 'contributor_guide'
    if name in {'agents', 'claude', 'copilot-instructions'}:
        return 'repository_instructions'
    if name in {'architecture', 'design', 'system-design', 'design-decisions'} or (
            suffix in DOC_EXTENSIONS and {'adr', 'architecture', 'decisions'} &
            {part.casefold() for part in location.parts[:-1]}):
        return 'architecture'
    return None


def scan_documents(texts, *, check, expired):
    """Capture locations and a closed topic vocabulary. Prose is never copied."""
    documents = []
    for path in sorted(path for path in texts if doc_kind(path))[:MAX_DOCUMENTS]:
        check()
        if expired():
            break
        source = texts[path]
        raw = source.encode('utf-8')
        checksum = sha256(raw).hexdigest()
        if len(raw) > MAX_DOCUMENT_BYTES:
            documents.append({'path': path, 'status': 'truncated', 'source_sha256': checksum,
                              'reason': 'document_size_limit', 'sections': []})
            continue
        lines = source.splitlines()
        sections, fence = [], None
        truncated = False
        for index, line in enumerate(lines):
            stripped = line.lstrip()
            marker = re.match(r'(`{3,}|~{3,})', stripped)
            if marker:
                token = marker[0]
                if fence is None:
                    fence = token
                    continue
                if token[0] == fence[0] and len(token) >= len(fence) and not stripped[len(token):].strip():
                    fence = None
                    continue
            if fence or len(line) > 512 or line.startswith(('    ', '\t')):
                continue
            heading = re.fullmatch(r'(#{1,6})\s+(.+?)\s*#*\s*', stripped)
            if heading:
                level, title = len(heading[1]), heading[2]
            elif (index + 1 < len(lines) and stripped and len(lines[index + 1]) <= 512
                  and re.fullmatch(r'\s*(?:===+|---+)\s*', lines[index + 1])):
                title = stripped
                level = 1 if lines[index + 1].lstrip().startswith('=') else 2
            else:
                continue
            if len(sections) == MAX_SECTIONS:
                truncated = True
                break
            normalized = ' '.join(title.strip().casefold().split())
            topic = next((kind for kind, labels in TOPICS.items() if normalized in labels), 'section')
            sections.append({'line': index + 1, 'level': level, 'topic': topic})
        documents.append({'path': path, 'status': 'truncated' if truncated else 'parsed', 'line_count': len(lines),
                          'source_sha256': checksum, 'sections': sections,
                          **({'reason': 'document_section_limit'} if truncated else {})})
    return documents


def is_test_path(path):
    location = PurePosixPath(path)
    suffix, stem = location.suffix.lower(), location.stem.lower()
    if suffix == '.py':
        return stem.startswith('test_') or stem.endswith('_test')
    return suffix in SOURCE_LANGUAGES and (stem.endswith(('.test', '.spec')) or '__tests__' in location.parts[:-1])


def _test_mapping(path, graph, symbols, modules, calls, direct_calls):
    matches = {}
    incomplete = False

    def visit(initial, outbound, rows, kind, target):
        nonlocal incomplete
        visited, available = set(initial), MAX_TEST_STEPS
        pending = deque((item, []) for item in initial)
        while pending:
            node, trace = pending.popleft()
            for index in outbound(node):
                available -= 1
                if available < 0:
                    incomplete = True
                    return
                edge = rows[index]
                if edge['resolution'] != 'resolved':
                    incomplete = True
                    continue
                key = target(edge)
                if key in visited:
                    continue
                if len(trace) >= MAX_TRACE:
                    incomplete = True
                    continue
                visited.add(key)
                route = [*trace, index]
                pending.append((key, route))
                source = key if kind == 'module_trace' else symbols[key]['path']
                if source == path or is_test_path(source):
                    continue
                item = matches.setdefault(source, {'path': source})
                if kind not in item:
                    item[kind] = route
                    if kind == 'call_trace':
                        item['symbol_id'] = key

    visit([path], lambda node: modules.get(node, ()), graph['module_edges'], 'module_trace', lambda edge: edge['to'])
    # The first hop can be a test callback with no named caller. Further hops follow exact caller IDs.
    first = object()
    visit([first], lambda node: direct_calls.get(path, ()) if node is first else calls.get(node, ()),
          graph['call_edges'], 'call_trace', lambda edge: edge['callee_id'])
    return [matches[key] for key in sorted(matches)], incomplete


def context_report(report, documents, *, digest, incomplete, limited=False):
    """Derive persisted mappings from validated forward edges, never from submitted mapping rows."""
    if limited:
        return {'reason': 'context_output_limit', 'test_discovery': {'status': 'partial', 'tests': [], 'omitted': None,
                                                                     'source_to_tests': {}},
                'documentation': {'status': 'partial', 'documents': [], 'omitted': None}}
    graph = report.get('relationship_graph')
    pinned = report.get('scope', {}).get('kind') == 'pinned_file'
    files = {file['path']: file for file in report['files'] if file['parse_status'] == 'ok'}
    inventory = {row['path']: row for row in report['inventory']['files']}
    candidates = [path for path in sorted(inventory) if is_test_path(path)]
    symbols = {row['symbol_id']: row for file in files.values() for row in file['symbols'] if 'symbol_id' in row}
    modules, calls, direct_calls = defaultdict(list), defaultdict(list), defaultdict(list)
    if graph:
        for index, edge in enumerate(graph['module_edges']):
            modules[edge['from']].append(index)
        for index, edge in enumerate(graph['call_edges']):
            direct_calls[edge['from']].append(index)
            if edge['caller_id']:
                calls[edge['caller_id']].append(index)
    tests, remaining = [], MAX_MAPPINGS
    test_incomplete = incomplete or pinned or not graph or graph['status'] != 'complete' or len(candidates) > MAX_TESTS
    for path in candidates[:MAX_TESTS]:
        file = files.get(path)
        item = {'path': path, 'language': SOURCE_LANGUAGES[PurePosixPath(path).suffix.lower()],
                'status': 'unavailable', 'cases': [], 'sources': []}
        tests.append(item)
        if not file or not (checksum := file.get('source_sha256')):
            test_incomplete = True
            item['reason'] = inventory[path].get('analysis_reason') or 'not_parsed'
            continue
        item['evidence'] = {'path': path, 'line': 1, 'source_sha256': checksum}
        cases = ([{'kind': 'python_test', 'line': row['start_line'], 'column': row['start_column'],
                   'symbol_id': row['symbol_id'], 'name': row['name']} for row in file['symbols']
                  if row['type'] in {'function', 'method'} and row['name'].startswith('test_') and 'symbol_id' in row]
                 if item['language'] == 'Python' else file.get('test_markers', []))
        item['cases'] = cases[:MAX_CASES]
        if 'test_markers_truncated' in file or len(cases) > MAX_CASES:
            item['case_status'] = 'partial'
        else:
            item['case_status'] = 'identified' if cases else 'convention_only'
        case_partial = item['case_status'] != 'identified'
        if not graph or graph['status'] == 'unavailable':
            test_incomplete = True
            continue
        mappings, uncertain = _test_mapping(path, graph, symbols, modules, calls, direct_calls)
        item['sources'] = mappings[:remaining]
        uncertain |= len(mappings) > remaining or graph['status'] != 'complete' or incomplete or pinned
        remaining -= len(item['sources'])
        item['status'] = ('partial' if uncertain or case_partial else 'mapped') if item['sources'] else 'unmapped'
        test_incomplete |= item['status'] != 'mapped'
    test_status = ('unavailable' if not graph or graph['status'] == 'unavailable' else
                   'partial' if test_incomplete else 'complete' if tests else 'empty')

    docs = {row['path']: row for row in documents}
    expected_docs = [path for path in sorted(inventory) if doc_kind(path)]
    if set(docs) - set(expected_docs) or len(docs) != len(documents) or len(docs) > MAX_DOCUMENTS:
        raise ValueError('Documentation evidence is outside the approved inventory')
    projected = []
    docs_incomplete = incomplete or pinned or len(expected_docs) > MAX_DOCUMENTS
    for path in expected_docs[:MAX_DOCUMENTS]:
        raw = docs.get(path, {})
        item = {'path': path, 'kind': doc_kind(path), 'status': 'unavailable', 'sections': []}
        projected.append(item)
        if not raw or raw.get('status') == 'unavailable':
            item['reason'] = inventory[path].get('analysis_reason') or 'not_scanned'
            docs_incomplete = True
            continue
        status = raw.get('status')
        checksum = digest(raw.get('source_sha256'), 64)
        count = raw.get('line_count', 0)
        sections = raw.get('sections', ())
        if (status not in {'parsed', 'truncated'} or not checksum or inventory[path].get('skipped')
                or type(count) is not int or count < 0 or len(sections) > MAX_SECTIONS):
            raise ValueError('Invalid documentation evidence')
        for section in sections:
            line, level, topic = section['line'], section['level'], section['topic']
            if type(line) is not int or not 1 <= line <= count or type(level) is not int or not 1 <= level <= 6 or topic not in SECTION_KINDS:
                raise ValueError('Invalid documentation section')
            item['sections'].append({'line': line, 'level': level, 'topic': topic})
        item.update(status=status, source_sha256=checksum, line_count=count)
        if status == 'truncated':
            docs_incomplete = True
            reason = raw.get('reason')
            item['reason'] = reason if reason in {'document_size_limit', 'document_section_limit'} else 'document_scan_limit'
    docs_status = 'partial' if docs_incomplete else 'complete' if projected else 'empty'
    source_to_tests = defaultdict(list)
    for index, test in enumerate(tests):
        for source in test['sources']:
            source_to_tests[source['path']].append(index)
    return {'test_discovery': {'status': test_status, 'tests': tests, 'omitted': len(candidates) - len(tests),
                               'source_to_tests': dict(sorted(source_to_tests.items()))},
            'documentation': {'status': docs_status, 'documents': projected, 'omitted': len(expected_docs) - len(projected)}}
