"""Bounded detection from approved metadata and observed repository paths."""

from collections import defaultdict
import json
from pathlib import PurePosixPath
import re
import tomllib


METADATA_NAMES = {'package.json', 'tsconfig.json', 'pyproject.toml'}
METADATA_LIMIT = 128
REFERENCE_LIMIT = 32
SCRIPT_NAMES = {'build', 'check', 'dev', 'lint', 'start', 'test', 'typecheck', 'test:unit', 'test:e2e', 'build:prod'}
JS_TOOLS = {'react', 'next', 'vue', 'nuxt', 'svelte', '@sveltejs/kit', '@angular/core', 'express',
            'vite', 'webpack', 'rollup', 'typescript', 'jest', 'vitest', '@playwright/test', 'mocha'}
PY_TOOLS = {'django', 'fastapi', 'flask', 'pytest', 'ruff', 'mypy', 'setuptools', 'hatchling', 'poetry'}
BACKENDS = {'setuptools.build_meta': 'setuptools', 'hatchling.build': 'hatchling',
            'poetry.core.masonry.api': 'poetry', 'flit_core.buildapi': 'flit-core', 'uv_build': 'uv-build'}
JS_TOOL_FIELDS = {'dependencies', 'devDependencies', 'peerDependencies', 'optionalDependencies'}
PY_TOOL_FIELDS = {'project.dependencies', 'project.optional-dependencies'}
ENTRY_FIELDS = {'main', 'module', 'types', 'bin', 'exports', 'project.scripts', 'project.gui-scripts'}
WORKSPACE_FIELDS = {'workspaces', 'tool.uv.workspace'}
UNRESOLVED = {'ambiguous_target', 'unresolved_target', 'unsupported_entry_shape', 'unsupported_workspace_pattern',
              'workspace_member_missing', 'workspace_overlap', 'unresolved_tsconfig_inheritance',
              'unresolved_build_backend', 'unsupported_metadata_shape', 'custom_scripts', 'reference_limit',
              'dynamic_project_metadata', 'unsupported_python_entry_points', 'unresolved_path_aliases'}
SOURCE_LANGUAGES = {'.py': 'Python', '.ts': 'TypeScript', '.tsx': 'TypeScript', '.mts': 'TypeScript',
                    '.cts': 'TypeScript', '.js': 'JavaScript', '.jsx': 'JavaScript', '.mjs': 'JavaScript',
                    '.cjs': 'JavaScript'}
JSON_TOKENS = r'"(?:[^"\\]|\\[\s\S])*"'
FRAMEWORKS = {'react', 'next', 'vue', 'nuxt', 'svelte', '@sveltejs/kit', '@angular/core', 'express',
              'django', 'fastapi', 'flask'}
PROJECT_KINDS = {'package.json': 'node_package', 'tsconfig.json': 'typescript_project',
                 'pyproject.toml': 'python_project'}


def is_metadata(path):
    return PurePosixPath(path).name in METADATA_NAMES


def _json_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('Duplicate JSON field')
    return obj


def _invalid_constant(_):
    raise ValueError('Invalid JSON constant')


def _json_metadata(text, comments):
    if comments:
        text = re.sub(JSON_TOKENS + r'|//[^\r\n]*|/\*[\s\S]*?\*/',
                      lambda m: m[0] if m[0].startswith('"') else ' ', text.lstrip('\ufeff'))
        text = re.sub(JSON_TOKENS + r'|(?<=[^\s{\[,:])\s*,(?=\s*[}\]])',
                      lambda m: m[0] if m[0].startswith('"') else '', text)
    result = json.loads(text, object_pairs_hook=_json_object, parse_constant=_invalid_constant)
    if not isinstance(result, dict):
        raise ValueError('Metadata must contain an object')
    return result


def parse_metadata(path, text):
    """Run in the parser child. Return selected fields, never command bodies or arbitrary keys."""
    name = PurePosixPath(path).name
    try:
        data = tomllib.loads(text) if name == 'pyproject.toml' else _json_metadata(text, name == 'tsconfig.json')
    except (ValueError, RecursionError):
        return {'parse_status': 'error'}
    result = {'parse_status': 'ok', 'tools': [], 'scripts': [], 'entries': [], 'unresolved': []}
    unresolved = result['unresolved']

    def table(value):
        if isinstance(value, dict):
            return value
        unresolved.append('unsupported_metadata_shape')
        return {}

    def entry(field, value):
        if not isinstance(value, str):
            unresolved.append('unsupported_entry_shape')
        elif len(value) > 512 or len(result['entries']) >= REFERENCE_LIMIT:
            unresolved.append('reference_limit')
        else:
            result['entries'].append([field, value])

    def workspace(field, members, exclusions):
        if (not isinstance(members, list) or not isinstance(exclusions, list) or
                len(members) + len(exclusions) > REFERENCE_LIMIT or
                any(not isinstance(item, str) or len(item) > 256 for item in [*members, *exclusions])):
            unresolved.append('unsupported_workspace_pattern')
        else:
            result['workspace'] = {'field': field, 'members': members, 'excluded': exclusions}

    if name == 'package.json':
        for field in sorted(JS_TOOL_FIELDS & data.keys()):
            deps = table(data[field])
            result['tools'].extend([tool, field] for tool in sorted(JS_TOOLS & deps.keys())
                                   if isinstance(deps[tool], str) and deps[tool].strip())
        scripts = table(data.get('scripts', {}))
        result['scripts'] = sorted(key for key in SCRIPT_NAMES & scripts.keys()
                                   if isinstance(scripts[key], str) and scripts[key].strip())
        if (SCRIPT_NAMES & scripts.keys()) - set(result['scripts']):
            unresolved.append('unsupported_metadata_shape')
        if scripts.keys() - SCRIPT_NAMES:
            unresolved.append('custom_scripts')
        for field in ('main', 'module', 'types', 'bin', 'exports'):
            if field not in data:
                continue
            value = data[field]
            if field == 'bin' and isinstance(value, dict):
                for declared in list(value.values())[:REFERENCE_LIMIT]:
                    entry(field, declared)
                if len(value) > REFERENCE_LIMIT:
                    unresolved.append('reference_limit')
            elif field == 'exports' and isinstance(value, dict) and isinstance(value.get('.'), str):
                entry(field, value['.'])
                if value.keys() - {'.'}:
                    unresolved.append('unsupported_entry_shape')
            else:
                entry(field, value)
        declaration = data.get('workspaces')
        if 'workspaces' in data:
            workspace('workspaces', declaration.get('packages') if isinstance(declaration, dict) else declaration, [])
    elif name == 'tsconfig.json':
        options = table(data.get('compilerOptions', {}))
        if not unresolved and type(options.get('noEmit', False)) is bool:
            result['ts_target'] = 'typecheck' if options.get('noEmit') else 'compile'
        else:
            unresolved.append('unsupported_metadata_shape')
        if {'extends', 'references'} & data.keys():
            unresolved.append('unresolved_tsconfig_inheritance')
            result.pop('ts_target', None)
        if 'paths' in options or {'extends', 'references'} & data.keys():
            aliases = _alias_rules(data, options)
            if aliases is None:
                unresolved.append('unresolved_path_aliases')
            # The analyzer consumes these private rules before project report projection.
            result['path_aliases'] = aliases
    else:
        project = table(data.get('project', {}))
        dynamic = project.get('dynamic', [])
        if not isinstance(dynamic, list) or any(not isinstance(field, str) for field in dynamic):
            unresolved.append('unsupported_metadata_shape')
        elif set(dynamic) & {'dependencies', 'optional-dependencies', 'scripts', 'gui-scripts', 'entry-points'}:
            unresolved.append('dynamic_project_metadata')
        if project.get('entry-points'):
            unresolved.append('unsupported_python_entry_points')
        optional = table(project.get('optional-dependencies', {}))
        for field, groups in (('project.dependencies', [project.get('dependencies', [])]),
                              ('project.optional-dependencies', optional.values())):
            found = set()
            for group in groups:
                if isinstance(group, list):
                    for dependency in group:
                        if isinstance(dependency, str) and (match := re.match(r'[A-Za-z0-9_.-]+', dependency)):
                            found.add(match[0].lower())
                else:
                    unresolved.append('unsupported_metadata_shape')
            result['tools'].extend([tool, field] for tool in sorted(found & PY_TOOLS))
        for field in ('scripts', 'gui-scripts'):
            scripts = table(project.get(field, {}))
            for reference in list(scripts.values())[:REFERENCE_LIMIT]:
                entry('project.' + field, reference)
            if len(scripts) > REFERENCE_LIMIT:
                unresolved.append('reference_limit')
        build = table(data.get('build-system', {}))
        if 'build-system' in data:
            backend = build.get('build-backend')
            if isinstance(backend, str) and backend in BACKENDS and 'backend-path' not in build:
                result['backend'] = BACKENDS[backend]
            else:
                unresolved.append('unresolved_build_backend')
        tooling = table(data.get('tool', {}))
        if isinstance(tooling.get('pytest'), dict) and isinstance(tooling['pytest'].get('ini_options'), dict):
            result['tools'].append(['pytest', 'tool.pytest.ini_options'])
        if isinstance(tooling.get('poetry'), dict) and tooling['poetry'].get('scripts'):
            unresolved.append('unsupported_python_entry_points')
        uv = table(tooling.get('uv', {}))
        if 'workspace' in uv:
            declaration = table(uv['workspace'])
            workspace('tool.uv.workspace', declaration.get('members', []), declaration.get('exclude', []))
    result['unresolved'] = sorted(set(unresolved))
    return result


def _workspace_pattern(value):
    parts = value.removeprefix('./').rstrip('/').split('/')
    if parts.count('*') <= 1 and all(part == '*' or re.fullmatch(r'(?!\.{1,2}$)[A-Za-z0-9_.@-]+', part) for part in parts):
        return parts
    return None


def _alias_rules(config, options):
    if {'extends', 'references', 'files', 'include', 'exclude'} & config.keys():
        return None
    aliases = options.get('paths')
    base = options.get('baseUrl', '.')
    if (not isinstance(base, str) or len(base) > 256 or not isinstance(aliases, dict)
            or len(aliases) > REFERENCE_LIMIT):
        return None

    def valid(value, wildcard=False):
        if not isinstance(value, str) or not 0 < len(value) <= 256:
            return False
        parts = value.removeprefix('./').split('/')
        if wildcard and parts[-1] == '*':
            parts = parts[:-1]
        return bool(parts) and all(part not in {'.', '..'} and re.fullmatch(r'[A-Za-z0-9@_.$-]+', part)
                                   for part in parts)

    if base != '.' and not valid(base):
        return None
    rules = {}
    for pattern, targets in sorted(aliases.items()):
        if (not valid(pattern, wildcard=True) or not isinstance(targets, list) or not 0 < len(targets) <= 4
                or any(not valid(target, wildcard=True) or target.count('*') != pattern.count('*')
                       for target in targets)):
            return None
        rules[pattern] = targets
    return {'base': base, 'rules': rules}


def _root(path):
    return PurePosixPath(path).parent.as_posix()


def _nearby(root, path):
    return root == '.' or path.startswith(root + '/')


def resolve_metadata(record, observed, manifest_roots):
    """Resolve child-only references to observed paths. Discard all raw values afterwards."""
    if record['parse_status'] != 'ok':
        return record
    record = dict(record)
    root = _root(record['path'])
    unresolved = set(record['unresolved'])
    entries = []
    for field, value in record['entries']:
        ref = value.removeprefix('./')
        parts = ref.split('/')
        if field.startswith('project.'):
            module, _, call = value.partition(':')
            if not all(part.isidentifier() for part in (*module.split('.'), *call.split('.'))):
                unresolved.add('unsupported_entry_shape')
                continue
            module_path = module.replace('.', '/')
            parts = [module_path + '.py', module_path + '/__init__.py']
            candidates = parts + ['src/' + item for item in parts]
        elif ('\\' not in ref and ':' not in ref and all(part and part not in {'.', '..'} for part in parts)
              and PurePosixPath(ref).suffix.lower() in SOURCE_LANGUAGES):
            candidates = [ref]
        else:
            unresolved.add('unsupported_entry_shape')
            continue
        matches = [path for item in candidates if (path := (PurePosixPath(root) / item).as_posix()) in observed]
        if len(matches) == 1:
            entries.append([field, matches[0]])
        else:
            unresolved.add('ambiguous_target' if matches else 'unresolved_target')
    record['entries'] = entries
    if (workspace := record.pop('workspace', None)) is not None:
        roots = manifest_roots['package.json' if workspace['field'] == 'workspaces' else 'pyproject.toml']
        relative = {tuple(PurePosixPath(item).relative_to(root).parts): item for item in roots
                    if item != root and _nearby(root, item)}

        def expand(patterns):
            matches = set()
            for raw in patterns:
                pattern = _workspace_pattern(raw)
                if pattern is None:
                    unresolved.add('unsupported_workspace_pattern')
                    continue
                found = {item for parts, item in relative.items() if len(parts) == len(pattern)
                         and all(p == '*' or p == part for p, part in zip(pattern, parts))}
                if not found:
                    unresolved.add('workspace_member_missing')
                matches.update(found)
            return matches

        record['workspace'] = {'field': workspace['field'],
                               'members': sorted(expand(workspace['members']) - expand(workspace['excluded']))}
    record['unresolved'] = sorted(unresolved)
    return record


def project_report(records, inventory, *, incomplete, safe_path, digest, truncation, summary=False):
    """Project a deterministic public report using only observed paths and a closed vocabulary."""
    if summary:
        return {'status': 'partial', 'reason': 'analysis_output_limit', 'metadata': [], 'projects': [], 'workspaces': []}
    observed = {row['path'] for row in inventory if not row.get('skipped')}
    source = {path for path in observed if PurePosixPath(path).suffix.lower() in SOURCE_LANGUAGES}
    catalog = {row['path']: row for row in inventory if is_metadata(row['path'])
               and row.get('skipped') != 'excluded_directory'}
    supplied = {row['path']: row for row in records if row.get('path') in catalog}
    approved = {name: {_root(path) for path, row in supplied.items()
                       if PurePosixPath(path).name == name and row.get('parse_status') == 'ok'
                       and digest(row.get('source_sha256'), 64) and path in observed} for name in PROJECT_KINDS}
    metadata, workspaces, projects = [], [], {}

    def evidence(path, field):
        return {'path': path, 'field': field}

    def claim(name, path, field, **extra):
        return {'name': name, 'evidence': evidence(path, field), **extra}

    for path, inventory_row in sorted(catalog.items()):
        record = supplied.get(path, {})
        skip = inventory_row.get('skipped')
        state = record.get('parse_status')
        checksum = digest(record.get('source_sha256'), 64)
        status = ('truncated' if skip in truncation or state in truncation or not skip and not record else
                  'parsed' if state == 'ok' and checksum and not skip else 'failed')
        reason = (skip if skip in truncation else state if state in truncation else
                  'metadata_file_limit' if len(supplied) >= METADATA_LIMIT else 'analysis_timeout')
        row = {'path': path, 'status': status, 'parse_status': 'ok' if status == 'parsed' else
               reason if status == 'truncated' else 'error', 'source_sha256': checksum if status == 'parsed' else None}
        metadata.append(row)
        root, name = _root(path), PurePosixPath(path).name
        project = projects.setdefault(root, {'root': root, 'status': 'unresolved', 'kinds': [], 'evidence': [],
                                             'languages': [], 'frameworks': [], 'tools': [], 'scripts': [],
                                             'build_targets': [], 'entry_points': [], 'packages': [], 'test_conventions': []})
        project['evidence'].append(evidence(path, 'manifest' if status == 'parsed' else 'unparsed_manifest'))
        if status != 'parsed':
            continue
        project['status'] = 'detected'
        project['kinds'].append(PROJECT_KINDS[name])
        reasons = set(record.get('unresolved', ())) & UNRESOLVED
        tool_fields = ({tool: JS_TOOL_FIELDS for tool in JS_TOOLS} if name == 'package.json' else
                       {tool: PY_TOOL_FIELDS | ({'tool.pytest.ini_options'} if tool == 'pytest' else set())
                        for tool in PY_TOOLS} if name == 'pyproject.toml' else {})
        row['tools'] = [list(pair) for pair in sorted({(tool, field) for tool, field in record.get('tools', ())
                                                      if field in tool_fields.get(tool, ())})]
        for tool, field in row['tools']:
            project['frameworks' if tool in FRAMEWORKS else 'tools'].append(claim(tool, path, field))
        row['scripts'] = sorted(SCRIPT_NAMES.intersection(record.get('scripts', ()))) if name == 'package.json' else []
        for script in row['scripts']:
            fact = claim(script, path, 'scripts.' + script)
            project['scripts'].append(fact)
            if script in {'build', 'build:prod', 'typecheck'}:
                project['build_targets'].append(fact)
        if name == 'tsconfig.json' and record.get('ts_target') in {'compile', 'typecheck'}:
            row['ts_target'] = record['ts_target']
            field = 'compilerOptions.noEmit' if row['ts_target'] == 'typecheck' else 'typescript_configuration'
            project['build_targets'].append(claim(row['ts_target'], path, field))
        if name == 'pyproject.toml' and record.get('backend') in BACKENDS.values():
            row['backend'] = record['backend']
            project['build_targets'].append(claim('python_package', path, 'build-system.build-backend',
                                                  backend=row['backend']))
        entry_fields = (ENTRY_FIELDS - {'project.scripts', 'project.gui-scripts'} if name == 'package.json' else
                        {'project.scripts', 'project.gui-scripts'} if name == 'pyproject.toml' else set())
        row['entries'] = [list(pair) for pair in sorted({(field, target) for field, target in record.get('entries', ())
                                                        if field in entry_fields and safe_path(target)
                                                        and target in source and _nearby(root, target)})]
        for field, target in row['entries']:
            project['entry_points'].append(claim(field, path, field, target=target))
            if field in {'bin', 'project.scripts', 'project.gui-scripts'}:
                project['scripts'].append(claim(field, path, field, target=target))
        workspace_field = {'package.json': 'workspaces', 'pyproject.toml': 'tool.uv.workspace'}.get(name)
        workspace = record.get('workspace', {})
        if workspace_field and workspace.get('field') == workspace_field:
            members = sorted({member for member in workspace.get('members', ())
                              if safe_path(member) and member != root and member in approved[name] and _nearby(root, member)})
            row['workspace'] = {'field': workspace_field, 'members': members}
            workspaces.append({'root': root, 'members': members, 'evidence': evidence(path, workspace_field),
                               'status': 'declared' if members and not reasons & {
                                   'unsupported_workspace_pattern', 'workspace_member_missing'} else 'unresolved'})
        row['unresolved'] = sorted(reasons)

    parents = defaultdict(list)
    for workspace in workspaces:
        for member in workspace['members']:
            parents[member].append(workspace)
    overlapping = False
    for owners in parents.values():
        if len({owner['root'] for owner in owners}) > 1:
            overlapping = True
            for owner in owners:
                owner.update(status='unresolved', reason='workspace_overlap')

    facts = defaultdict(dict)
    for path in sorted(source):
        location = PurePosixPath(path)
        root = next((parent.as_posix() for parent in location.parents if parent.as_posix() in projects), '.')
        language = SOURCE_LANGUAGES[location.suffix.lower()]
        facts[root].setdefault(('languages', language), claim(language, path, 'source_extension'))
        stem = location.stem.lower()
        if language == 'Python' and (stem.startswith('test_') or stem.endswith('_test')):
            style = 'python_test_filename'
        elif language != 'Python' and stem.endswith(('.test', '.spec')):
            style = language.lower() + '_test_suffix'
        else:
            style = None
        if style:
            facts[root].setdefault(('test_conventions', style), claim(style, path, 'test_filename'))
        if {'tests', '__tests__'} & set(location.parts[:-1]):
            facts[root].setdefault(('test_conventions', 'tests_directory'),
                                  claim('tests_directory', path, 'test_directory'))
        if location.name == '__init__.py':
            package = location.parent.as_posix()
            facts[root][('packages', package)] = claim(package, path, 'python_package_initializer')
        elif location.name == '__main__.py':
            facts[root][('entry_points', path)] = claim('python_module_main', path, 'python_module_main', target=path)

    for root, detected in sorted(facts.items()):
        if root not in projects:
            source_evidence = next(iter(detected.values()))['evidence']
            projects[root] = {'root': root, 'status': 'unresolved', 'kinds': [], 'evidence': [source_evidence],
                              'languages': [], 'frameworks': [], 'tools': [], 'scripts': [], 'build_targets': [],
                              'entry_points': [], 'packages': [], 'test_conventions': []}
        for (field, _), item in sorted(detected.items()):
            projects[root][field].append(item)
    uncertain = (overlapping or any(row['status'] != 'parsed' or row.get('unresolved') for row in metadata)
                 or any(workspace['status'] == 'unresolved' for workspace in workspaces))
    located = bool(projects) and all(project['status'] == 'detected' for project in projects.values())
    status = 'partial' if incomplete or uncertain else 'complete' if located else 'unresolved'
    return {'status': status, 'metadata': metadata, 'projects': [projects[root] for root in sorted(projects)],
            'workspaces': workspaces}
