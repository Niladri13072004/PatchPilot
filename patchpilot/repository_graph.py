"""Resolve bounded lexical facts over an authorized set of parsed source files."""

from collections import defaultdict, deque
from pathlib import PurePosixPath
import posixpath
from time import monotonic


MAX_MODULE_EDGES = 1600
MAX_CALL_EDGES = 1800
MAX_EXPORT_EDGES = 1200
MAX_LOOKUPS = 96
MAX_LINK_DEPTH = 16
MAX_GRAPH_BYTES = 1536 * 1024


def module_candidates(path, requested, eligible, extensions):
    direct = [requested] if PurePosixPath(requested).suffix.lower() in extensions else []
    if path.endswith(('.ts', '.tsx')) and requested.endswith('.js'):
        direct = [requested[:-3] + ext for ext in ('.ts', '.tsx')] + direct
    candidates = direct + [requested + ext for ext in extensions]
    candidates += [posixpath.join(requested, 'index' + ext).removeprefix('./') for ext in extensions]
    return [candidate for candidate in candidates if candidate in eligible]


def configured_alias(path, module, configs, eligible, extensions):
    """Resolve only direct, local tsconfig rules. Do not apply a distant config across a boundary."""
    if not path.lower().endswith(('.ts', '.tsx')) or not module or module.startswith(('.', '/')):
        return None
    config = next((configs[dir_path] for parent in PurePosixPath(path).parents
                   if (dir_path := parent.as_posix()) in configs), None)
    if config is None:
        return None
    alias = config.get('path_aliases')
    if alias is None:
        return {'resolution': 'alias_unresolved'} if 'path_aliases' in config or config['parse_status'] != 'ok' else None
    if any(part in ('', '.', '..') or '\\' in part or ':' in part for part in module.split('/')):
        return {'resolution': 'alias_unresolved'}
    rules = alias['rules']
    pattern = module if module in rules else max(
        (rule for rule in rules if rule.endswith('/*') and module.startswith(rule[:-1])), key=len, default=None)
    if pattern is None:
        return None
    suffix = module[len(pattern) - 1:] if pattern.endswith('/*') else ''
    root = PurePosixPath(config['path']).parent
    targets = sorted({candidate for target in rules[pattern]
                      for candidate in module_candidates(path, (root / alias['base'] / target.replace('*', suffix)).as_posix(),
                                                         eligible, extensions)})
    evidence = {'path': config['path'], 'field': 'compilerOptions.paths', 'source_sha256': config['source_sha256']}
    return ({'resolution': 'resolved', 'resolved_path': targets[0], 'config_evidence': evidence} if len(targets) == 1 else
            {'resolution': 'ambiguous' if targets else 'alias_unresolved', 'config_evidence': evidence})


def _evidence(source, point):
    return {'path': source['path'], 'line': point[0], 'column': point[1], 'source_sha256': source['source_sha256']}


class ExportLookup:
    def __init__(self, module_bindings, exports, parsed, commonjs):
        self.modules = module_bindings
        self.exports = exports
        self.parsed = parsed
        self.commonjs = commonjs

    def resolve(self, path, binding, member=None, *, called=False):
        remaining = MAX_LOOKUPS

        def lookup_binding(current, reference, member_name, active):
            nonlocal remaining
            remaining -= 1
            if remaining < 0 or len(active) >= MAX_LINK_DEPTH:
                return 'resolution_limit', None
            kind = reference['kind']
            if kind in {'symbol', 'declaration'}:
                return ('dynamic_unresolved', None) if member_name else (kind, reference['id'])
            if kind not in {'namespace', 'commonjs_namespace', 'import'}:
                return kind, None
            route = self.modules.get((current, tuple(reference['point'])))
            if route is None:
                return 'unresolved_export', None
            if route['resolution'] != 'resolved':
                return route['resolution'], None
            target = route['resolved_path']
            if target not in self.parsed:
                return 'target_unparsed', None
            if kind in {'namespace', 'commonjs_namespace'}:
                if member_name:
                    return find(target, member_name, active)
                if kind == 'commonjs_namespace' and called:
                    return find(target, 'default', active) if target in self.commonjs else ('dynamic_unresolved', None)
                return 'namespace', target
            result = find(target, reference['name'], active)
            if member_name and result[0] == 'namespace':
                return find(result[1], member_name, active)
            return ('dynamic_unresolved', None) if member_name and result[0] in {'symbol', 'declaration'} else result

        def find(current, name, active):
            marker = current, name
            if marker in active:
                return 'circular_unresolved', None
            active = active | {marker}
            names = self.exports.get(current)
            if names is None:
                return 'unresolved_export', None
            if names.get('**'):
                return 'dynamic_unresolved', None
            direct = names.get(name)
            if direct:
                if called and len(direct) > 1:
                    direct = [item for item in direct if item['binding']['kind'] != 'type_only'] or direct
                if len(direct) != 1:
                    return 'ambiguous', None
                return lookup_binding(current, direct[0]['binding'], None, active)
            if name == 'default':
                return 'unresolved_export', None
            found, uncertain, cycle = set(), set(), False
            for star in names.get('*', ()):
                reference = star['binding']
                if reference['kind'] != 'namespace':
                    if reference['kind'] != 'type_only':
                        uncertain.add(reference['kind'])
                    continue
                status, target = lookup_binding(current, reference, member_name=name, active=active)
                if target is not None:
                    found.add((status, target))
                elif status == 'circular_unresolved':
                    cycle = True
                elif status not in {'unresolved_export', 'type_only'}:
                    uncertain.add(status)
                if remaining <= 0:
                    return 'resolution_limit', None
            if len(found) > 1 or len(found) == 1 and uncertain:
                return 'ambiguous', None
            if found:
                return found.pop()
            if uncertain:
                return sorted(uncertain)[0] if len(uncertain) == 1 else 'ambiguous', None
            return ('circular_unresolved' if cycle else 'unresolved_export'), None

        return lookup_binding(path, binding, member, frozenset())


def build_relationships(files, check=lambda: None, *, deadline=None):
    parsed = {file['path']: file for file in files if file['parse_status'] == 'ok'}
    export_names = defaultdict(lambda: defaultdict(list))
    modules, commonjs, calls, exports = {}, set(), [], []
    graph = {'module_edges': [], 'export_edges': [], 'call_edges': []}
    truncated = False

    def allowed(index):
        if index % 64 == 0:
            check()
        return deadline is None or monotonic() <= deadline

    def append(field, edge, cap):
        nonlocal truncated
        if len(graph[field]) < cap:
            graph[field].append(edge)
        else:
            truncated = True

    for index, (path, file) in enumerate(parsed.items()):
        if not allowed(index):
            truncated = True
            break
        lexical = file.get('lexical', {})
        truncated |= lexical.get('incomplete', False)
        if lexical.get('commonjs'):
            commonjs.add(path)
        for edge in file['imports'] + file['exports']:
            if edge['resolution'] == 'local_export':
                continue
            point = edge['line'], edge.get('column', 1)
            if len(modules) < MAX_MODULE_EDGES:
                modules[path, point] = edge
            else:
                truncated = True
            kind = ('require' if edge.get('commonjs') else 'dynamic_import' if edge.get('dynamic') else
                    'reexport' if 'kind' in edge else 'import')
            state = edge['resolution']
            target = edge.get('resolved_path')
            if state == 'resolved' and target not in parsed:
                state = 'target_unparsed'
            row = {'from': path, 'kind': kind, 'resolution': state, 'evidence': _evidence(file, point)}
            if state == 'resolved':
                row['to'] = target
            for field in ('config_evidence', 'specifiers', 'type_only'):
                if field in edge:
                    row[field] = edge[field]
            append('module_edges', row, MAX_MODULE_EDGES)
        for raw in lexical.get('exports', ()):
            if len(exports) >= MAX_EXPORT_EDGES:
                # A partial export table could hide ambiguity in an otherwise resolved lookup.
                export_names[path]['**'].append({})
                truncated = True
                break
            export_names[path][raw['name']].append(raw)
            exports.append((file, raw))
        available = MAX_CALL_EDGES - len(calls)
        pending = lexical.get('calls', ())
        calls.extend((file, raw) for raw in pending[:available])
        if len(pending) > available:
            truncated = True

    resolver = ExportLookup(modules, export_names, parsed, commonjs)
    for index, (file, raw) in enumerate(exports):
        if not allowed(index):
            truncated = True
            break
        path, name = file['path'], raw['name']
        if '**' in export_names[path]:
            status, target = 'dynamic_unresolved', None
        elif name != '*' and len(export_names[path][name]) > 1:
            status, target = 'ambiguous', None
        else:
            status, target = resolver.resolve(path, raw['binding'])
        edge = {'from': path, 'name': name, 'resolution': 'resolved' if target else status,
                'evidence': _evidence(file, raw['point'])}
        if target:
            edge['symbol_id' if status in {'symbol', 'declaration'} else 'to'] = target
        append('export_edges', edge, MAX_EXPORT_EDGES)
    for index, (file, raw) in enumerate(calls):
        if not allowed(index):
            truncated = True
            break
        status, target = resolver.resolve(file['path'], raw['binding'], raw['member'], called=True)
        edge = {'from': file['path'], 'caller_id': raw['caller'],
                'resolution': ('resolved' if status == 'symbol' else 'dynamic_unresolved' if status == 'namespace' else
                               'unresolved_binding' if status == 'declaration' else status),
                'evidence': _evidence(file, raw['point'])}
        if status == 'symbol':
            edge['callee_id'] = target
        append('call_edges', edge, MAX_CALL_EDGES)
    graph['status'] = 'partial' if truncated else 'complete' if parsed else 'unavailable'
    return graph


def reverse_index(graph):
    dependents, callers = defaultdict(list), defaultdict(list)
    for index, edge in enumerate(graph['module_edges']):
        if edge['resolution'] == 'resolved':
            dependents[edge['to']].append(index)
    for index, edge in enumerate(graph['call_edges']):
        if edge['resolution'] == 'resolved':
            callers[edge['callee_id']].append(index)
    return {'dependents': dict(dependents), 'callers': dict(callers)}


def affected_symbols(result, *, paths=(), symbol_ids=(), limit=256):
    """Traverse reverse module and call indexes, returning only supported static impact."""
    graph = result.get('relationship_graph')
    if not graph or not 1 <= limit <= 4096:
        return {'paths': [], 'symbol_ids': [], 'status': 'unavailable'}
    by_path = {file['path']: [symbol['symbol_id'] for symbol in file['symbols'] if 'symbol_id' in symbol]
               for file in result['files'] if file['parse_status'] == 'ok'}
    all_ids = {item for ids in by_path.values() for item in ids}

    def visit(seeds, adjacent):
        visited = set()
        pending = deque(sorted(seeds))
        while pending and len(visited) < limit:
            item = pending.popleft()
            if item not in visited:
                visited.add(item)
                pending.extend(adjacent(item))
        return visited, any(item not in visited for item in pending)

    reverse = graph['reverse']
    impacted, path_limit = visit(set(paths) & by_path.keys(), lambda path: (
        graph['module_edges'][index]['from'] for index in reverse['dependents'].get(path, ())))
    starting_symbols = (set(symbol_ids) & all_ids) | {symbol for path in impacted for symbol in by_path[path]}
    callers, call_limit = visit(starting_symbols, lambda symbol: (
        caller for index in reverse['callers'].get(symbol, ()) if (caller := graph['call_edges'][index]['caller_id'])))
    return {'paths': sorted(impacted), 'symbol_ids': sorted(callers),
            'status': 'partial' if path_limit or call_limit or graph['status'] == 'partial' else graph['status']}
