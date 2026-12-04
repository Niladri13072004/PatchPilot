"""Bounded offline syntax and project analysis of a confined repository snapshot."""
from pathlib import Path, PurePosixPath
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
import os
import posixpath
import subprocess
import sys
from time import monotonic

from .analysis_report import (
    MAX_REPORT_BYTES, MODULE_EXTENSIONS, SOURCE_EXTENSIONS, UNSUPPORTED_SOURCE,
    analysis_report, report_bytes, safe_identifier, safe_path,
)
from .bounded_process import OutputLimitExceeded, run_bounded
from .lexical_relationships import analyze_javascript_relationships
from .project_intelligence import METADATA_LIMIT, METADATA_NAMES, is_metadata, parse_metadata, resolve_metadata
from .python_analysis import parse_python, resolve_python_project, resolve_python_relative
from .repository_context import doc_kind, scan_documents
from .repository_graph import build_relationships, configured_alias, module_candidates
from .repository_inventory import EXCLUDED, inventory, InventoryLimitExceeded, InventoryLimits

from tree_sitter import Language, Parser
import tree_sitter
import tree_sitter_javascript
import tree_sitter_typescript


SYMBOLS = {
    'function_declaration': 'function', 'generator_function_declaration': 'function',
    'class_declaration': 'class', 'method_definition': 'method',
    'interface_declaration': 'interface', 'type_alias_declaration': 'type_alias',
    'enum_declaration': 'enum', 'variable_declarator': 'variable',
}
MAX_FLOW_FACTS = 4096
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_REQUEST_BYTES = 6 * MAX_SOURCE_BYTES + 8192
MAX_LEXICAL_BYTES = 2 * 1024 * 1024
IDENTIFIERS = {'identifier', 'property_identifier', 'private_property_identifier', 'type_identifier',
               'shorthand_property_identifier', 'shorthand_property_identifier_pattern'}
LITERALS = {'string', 'template_string', 'regex', 'comment', 'number', 'string_fragment', 'escape_sequence'}


class ParserLimitExceeded(ValueError):
    pass


def _terms(node, boundary, budget=512):
    """Project identifiers only, without reading the source text between nodes."""
    stack, words = [node], []
    while stack:
        current = stack.pop()
        if current.start_byte >= boundary or current.type in LITERALS:
            continue
        if current.type in IDENTIFIERS:
            if current.end_byte <= boundary and current.end_byte - current.start_byte <= 128:
                word = safe_identifier(current.text.decode('utf-8'))
                if word:
                    budget -= len(word) + 1
                    if budget < 0:
                        break
                    words.append(word)
        else:
            stack.extend(reversed(current.named_children))
    return ' '.join(words)


def _statement_facts(body, source):
    """Collect simple, ordered facts from a function's own statement block."""
    if body is None or body.type != 'statement_block':
        return
    for statement in body.named_children:
        line = statement.start_point.row + 1
        if statement.type == 'if_statement' and statement.child_by_field_name('alternative') is None:
            condition = statement.child_by_field_name('condition')
            consequence = statement.child_by_field_name('consequence')
            if consequence.type == 'statement_block' and consequence.named_child_count == 1:
                consequence = consequence.named_child(0)
            if consequence.type != 'return_statement' or consequence.named_child_count != 1:
                continue
            value = consequence.named_child(0)
            if value.type not in {'true', 'false'}:
                continue
            expression = condition.named_child(0)
            negated = expression is not None and expression.type == 'unary_expression' and expression.child(0).type == '!'
            if negated:
                expression = expression.child_by_field_name('argument')
            function = (expression.child_by_field_name('function')
                        if expression is not None and expression.type == 'call_expression' else None)
            callee = (safe_identifier(source[function.start_byte:function.end_byte].decode('utf-8'))
                      if function is not None and function.type == 'identifier' and
                      function.end_byte - function.start_byte <= 128 else None)
            yield {'kind': 'early_return', 'line': line, 'value': value.type == 'true',
                   'condition': _terms(condition, condition.end_byte, 192), 'callee': callee, 'negated': negated}
        elif statement.type == 'expression_statement' and statement.named_child_count == 1:
            expression = statement.named_child(0)
            if expression.type != 'call_expression':
                continue
            function = expression.child_by_field_name('function')
            if function is None or function.type != 'member_expression':
                continue
            receiver = function.child_by_field_name('object')
            member = function.child_by_field_name('property')
            if (receiver is not None and receiver.type == 'identifier' and member is not None
                    and member.type == 'property_identifier' and function.end_byte - function.start_byte <= 128):
                receiver_name = safe_identifier(receiver.text.decode('utf-8'))
                member_name = safe_identifier(member.text.decode('utf-8'))
                if receiver_name and member_name:
                    yield {'kind': 'member_call', 'line': line, 'receiver': receiver_name, 'member': member_name}


def _parse_file_child(path, text, *, max_nodes=100000, max_symbols=10000, max_imports=10000):
    """Extract syntax facts. Callers are responsible for authorizing and bounding input."""
    suffix = PurePosixPath(path).suffix.lower()
    if min(max_nodes, max_symbols, max_imports) <= 0:
        raise ValueError('Node limit must be positive')
    if suffix == '.py' or is_metadata(path):
        facts = (parse_metadata(path, text) if is_metadata(path) else
                 parse_python(path, text, ParserLimitExceeded, max_nodes=max_nodes,
                              max_symbols=max_symbols, max_imports=max_imports))
        return {'path': path, 'source_sha256': sha256(text.encode('utf-8')).hexdigest(),
                'source_line_count': text.count('\n') + text.count('\r') - text.count('\r\n') + 1, **facts}
    if suffix in {'.ts', '.tsx'}:
        grammar = tree_sitter_typescript.language_tsx if suffix == '.tsx' else tree_sitter_typescript.language_typescript
    elif suffix in {'.js', '.jsx', '.mjs', '.cjs'}:
        grammar = tree_sitter_javascript.language
    else:
        raise ValueError('Unsupported file type')
    source = text.encode('utf-8')
    tree = Parser(Language(grammar())).parse(source)
    symbols, imports, exports, diagnostics = [], [], [], []
    stack = [(tree.root_node, None, False)]
    visited = 0
    flow_count = 0
    flow_truncated = False
    has_error = tree.root_node.has_error
    while stack:
        node, parent, exported = stack.pop()
        visited += 1
        if visited > max_nodes:
            raise ParserLimitExceeded('AST node limit exceeded')
        if (node.is_error or node.is_missing) and len(diagnostics) < 32:
            diagnostics.append({'kind': 'missing' if node.is_missing else 'syntax_error',
                                'line': node.start_point.row + 1, 'column': node.start_point.column + 1})
        exported = exported or node.type == 'export_statement'
        next_parent = parent
        default_arrow = node.type == 'arrow_function' and exported and node.parent.type == 'export_statement'
        if node.type in SYMBOLS or (node.type in {'function_expression', 'class'} and exported) or default_arrow:
            name = node.child_by_field_name('name')
            if name is not None or exported:
                label = (safe_identifier(name.text.decode('utf-8')) if name is not None
                         and name.type in IDENTIFIERS else 'default' if name is None else None)
                label = label or '[redacted]'
                body = node.child_by_field_name('body')
                end = min(body.start_byte if body else node.end_byte, node.start_byte + 512)
                value = node.child_by_field_name('value')
                kind = ('arrow_function' if default_arrow or (value and value.type == 'arrow_function') else
                        'function' if value and value.type in {'function_expression', 'generator_function'} else
                        SYMBOLS.get(node.type, 'function' if node.type == 'function_expression' else 'class'))
                symbols.append({'name': label, 'type': kind, 'path': path,
                                'start_line': node.start_point.row + 1, 'start_column': node.start_point.column + 1,
                                'end_line': node.end_point.row + 1, 'end_column': node.end_point.column + 1,
                                'exported': exported, 'parent': parent,
                                'signature': _terms(node, end)})
                if kind in {'function', 'method', 'arrow_function'} and not has_error:
                    flow_body = (value.child_by_field_name('body') if value and value.type in {
                        'arrow_function', 'function_expression', 'generator_function'} else body)
                    for fact in _statement_facts(flow_body, source):
                        if flow_count >= MAX_FLOW_FACTS:
                            flow_truncated = True
                            break
                        symbols[-1].setdefault('flow', []).append(fact)
                        flow_count += 1
                if len(symbols) > max_symbols:
                    raise ParserLimitExceeded('AST symbol limit exceeded')
                if kind in {'class', 'function', 'method', 'arrow_function'}:
                    next_parent = label
        if node.type in {'import_statement', 'export_statement'}:
            ref = node.child_by_field_name('source')
            module = source[ref.start_byte + 1:ref.end_byte - 1].decode('utf-8') if ref else None
            specifiers = []
            for clause in node.named_children:
                if clause.type == 'import_clause':
                    for binding in clause.named_children:
                        if binding.type == 'identifier':
                            specifiers.append({'name': 'default', 'alias': source[binding.start_byte:binding.end_byte].decode('utf-8')})
                        elif binding.type == 'namespace_import':
                            identifier = next((x for x in binding.named_children if x.type == 'identifier'), None)
                            if identifier:
                                specifiers.append({'name': '*', 'alias': source[identifier.start_byte:identifier.end_byte].decode('utf-8')})
                        elif binding.type == 'named_imports':
                            for spec in binding.named_children:
                                original = spec.child_by_field_name('name')
                                alias = spec.child_by_field_name('alias')
                                if original:
                                    specifiers.append({'name': source[original.start_byte:original.end_byte].decode('utf-8'),
                                                       'alias': source[alias.start_byte:alias.end_byte].decode('utf-8') if alias else None,
                                                       **({'type_only': True} if any(child.type == 'type' for child in spec.children) else {})})
                if clause.type == 'export_clause':
                    for spec in clause.named_children:
                        original = spec.child_by_field_name('name')
                        alias = spec.child_by_field_name('alias')
                        if original:
                            specifiers.append({'name': source[original.start_byte:original.end_byte].decode('utf-8'),
                                               'alias': source[alias.start_byte:alias.end_byte].decode('utf-8') if alias else None,
                                               **({'type_only': True} if any(child.type == 'type' for child in spec.children) else {})})
                if clause.type == 'namespace_export':
                    alias = clause.named_child(0)
                    if alias:
                        specifiers.append({'name': '*', 'alias': alias.text.decode('utf-8')})
            result = {'path': path, 'line': node.start_point.row + 1, 'column': node.start_point.column + 1,
                      'module': module, 'specifiers': specifiers,
                      'resolution': ('escaped_specifier_unresolved' if module and '\\' in module else
                                     'unresolved_relative' if module and (module in ('.', '..') or module.startswith(('./', '../'))) else
                                     'external_or_alias' if module else 'local_export')}
            if node.type == 'export_statement':
                tokens = {child.type for child in node.children}
                result['kind'] = ('default' if 'default' in tokens else
                                  'star' if '*' in tokens or 'namespace_export' in tokens else
                                  'named' if specifiers else 'declaration')
                if result['kind'] == 'default' and not specifiers:
                    binding = node.child_by_field_name('value')
                    if binding is not None and binding.type == 'identifier':
                        specifiers.append({'name': binding.text.decode('utf-8'), 'alias': 'default'})
            if any(child.type == 'type' for child in node.children):
                result['type_only'] = True
            (imports if node.type == 'import_statement' else exports).append(result)
        if node.type == 'call_expression':
            func = node.child_by_field_name('function')
            commonjs = func is not None and func.type == 'identifier' and func.text == b'require'
            if func and (func.type == 'import' or commonjs):
                arguments = node.child_by_field_name('arguments')
                first = arguments.named_children[0] if arguments and arguments.named_child_count else None
                literal = (source[first.start_byte + 1:first.end_byte - 1].decode('utf-8')
                           if first and first.type == 'string' else None)
                imports.append({'path': path, 'line': node.start_point.row + 1,
                                'column': node.start_point.column + 1, 'module': literal, 'dynamic': True,
                                'commonjs': commonjs, 'static_commonjs': commonjs and literal is not None,
                                'resolution': 'commonjs_unresolved' if commonjs else 'dynamic_unresolved'})
        if len(imports) + len(exports) > max_imports:
            raise ParserLimitExceeded('AST import/export limit exceeded')
        for child in reversed(node.named_children):
            stack.append((child, next_parent, exported if node.type not in SYMBOLS and
                          node.type not in {'function_expression', 'class', 'arrow_function'} else False))
    local_exports = {item['name'] for entry in exports if entry['module'] is None for item in entry['specifiers']}
    for symbol in symbols:
        if symbol['parent'] is None and symbol['name'] in local_exports:
            symbol['exported'] = True
    relationships = ({} if has_error else analyze_javascript_relationships(
        tree.root_node, path, symbols, imports, exports, safe_identifier))
    markers = relationships.pop('test_markers', [])
    markers_truncated = relationships.pop('test_markers_truncated', False)
    return {'path': path, 'parse_status': 'error' if has_error else 'ok', 'lexical': relationships,
            'symbols': symbols, 'imports': imports, 'exports': exports, 'diagnostics': diagnostics,
            'test_markers': markers, 'test_markers_truncated': markers_truncated,
            'source_sha256': sha256(source).hexdigest(), 'source_line_count': text.count('\n') + 1,
            'flow_truncated': flow_truncated}


@dataclass(frozen=True)
class ParserLimits:
    timeout_seconds: float = 5
    memory_bytes: int = 256 * 1024 * 1024
    max_nodes: int = 100000
    max_symbols: int = 10000
    max_imports: int = 10000
    max_file_bytes: int = 256 * 1024


def parse_file(path, text, *, max_nodes=100000, max_symbols=10000, max_imports=10000,
               timeout_seconds=5, memory_bytes=256 * 1024 * 1024, max_file_bytes=256 * 1024):
    """Parse a bounded source string in an OS-limited child process."""
    limits = ParserLimits(timeout_seconds, memory_bytes, max_nodes, max_symbols, max_imports, max_file_bytes)
    if not isinstance(path, str) or not isinstance(text, str):
        return {'path': path if isinstance(path, str) else None, 'parse_status': 'invalid_input'}
    if not safe_path(path):
        return {'path': path, 'parse_status': 'invalid_path'}
    if min(limits.timeout_seconds, limits.memory_bytes, limits.max_nodes, limits.max_symbols,
           limits.max_imports, limits.max_file_bytes) <= 0:
        return {'path': path, 'parse_status': 'invalid_limits'}
    byte_limit = min(limits.max_file_bytes, MAX_SOURCE_BYTES)
    if len(text) > byte_limit or len(text.encode('utf-8')) > byte_limit:
        return {'path': path, 'parse_status': 'file_size_limit'}
    request = json.dumps({'path': path, 'text': text, 'limits': asdict(limits)}, ensure_ascii=True)
    try:
        # Isolated mode ignores the caller's cwd, PYTHONPATH, user site and
        # sitecustomize. Only the already imported, trusted package roots are added.
        package_roots = [str(Path(__file__).resolve().parent.parent)]
        for module in (tree_sitter, tree_sitter_javascript, tree_sitter_typescript):
            package_root = str(Path(module.__file__).resolve().parent.parent)
            if package_root not in package_roots:
                package_roots.append(package_root)
        bootstrap = ("import sys;sys.path[:0]=sys.argv[2:];"
                     "from patchpilot.bounded_process import limit_process_memory;"
                     "guard=limit_process_memory(int(sys.argv[1]));"
                     "from patchpilot.ast_engine import _serve_parser;"
                     "_serve_parser()")
        allowed = {'SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'TEMP', 'TMP', 'LANG', 'LC_ALL'}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        result = run_bounded([sys.executable, '-I', '-B', '-c', bootstrap, str(limits.memory_bytes), *package_roots],
                             request, env, limits.timeout_seconds, max_stdout=MAX_REPORT_BYTES,
                             max_stderr=16 * 1024, cwd=package_roots[0])
        if result.returncode:
            return {'path': path, 'parse_status': 'resource_or_process_failure'}
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        return {'path': path, 'parse_status': 'timeout'}
    except OutputLimitExceeded:
        return {'path': path, 'parse_status': 'parser_output_limit'}
    except (OSError, ValueError):
        return {'path': path, 'parse_status': 'process_error'}


def analyze_repository(root, *, inventory_limits=InventoryLimits(), parser_limits=ParserLimits(), check=lambda: None,
                       verified_files=None, root_identity=None):
    """Analyze inventoried source in isolated child processes; no repository code is run."""
    if min(parser_limits.timeout_seconds, parser_limits.memory_bytes, parser_limits.max_nodes,
           parser_limits.max_symbols, parser_limits.max_imports, parser_limits.max_file_bytes) <= 0:
        return analysis_report(reason='invalid_limits', failed=True, metadata=[])
    deadline = monotonic() + inventory_limits.timeout_seconds
    try:
        catalog, texts = inventory(root, limits=inventory_limits, check=check, secure=True,
                                   verified_files=verified_files, root_identity=root_identity)
    except InventoryLimitExceeded as exc:
        return analysis_report(inventory=exc.inventory, reason=exc.reason, partial=True, metadata=[])
    except (OSError, ValueError, TimeoutError) as exc:
        return analysis_report(reason=type(exc).__name__, failed=True, metadata=[])
    observed = {path for path in texts if safe_path(path)}
    eligible = {path for path in observed if PurePosixPath(path).suffix.lower() in SOURCE_EXTENSIONS}
    if verified_files is not None:
        seen = {item['path'] for item in catalog['files']}
        missing = [{'path': path, 'skipped': 'unsafe_or_changed'} for path in sorted(verified_files)
                   if path not in seen and (is_metadata(path) or doc_kind(path) or
                                            PurePosixPath(path).suffix.lower() in (*SOURCE_EXTENSIONS, *UNSUPPORTED_SOURCE))
                   and not any(part.lower() in EXCLUDED for part in PurePosixPath(path).parts[:-1])]
        catalog = {**catalog, 'files': [*catalog['files'], *missing]}
    files, metadata = [], []
    manifest_roots = {name: set() for name in METADATA_NAMES}
    output_bytes = lexical_bytes = 0
    incomplete_graph = False

    def parse(path):
        check()
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {'path': path, 'parse_status': 'analysis_timeout'}
        return parse_file(path, texts[path], max_nodes=parser_limits.max_nodes,
                          max_symbols=parser_limits.max_symbols, max_imports=parser_limits.max_imports,
                          timeout_seconds=min(parser_limits.timeout_seconds, remaining),
                          memory_bytes=parser_limits.memory_bytes, max_file_bytes=parser_limits.max_file_bytes)

    for path in sorted(path for path in observed if is_metadata(path))[:METADATA_LIMIT]:
        record = parse(path)
        if record['parse_status'] == 'analysis_timeout':
            break
        if record['parse_status'] == 'ok':
            location = PurePosixPath(path)
            manifest_roots[location.name].add(location.parent.as_posix())
        metadata.append(record)
    observed_source = {path for path in observed if PurePosixPath(path).suffix.lower() in (*SOURCE_EXTENSIONS, *UNSUPPORTED_SOURCE)}
    metadata = [resolve_metadata(record, observed_source, manifest_roots) for record in metadata]
    configs = {PurePosixPath(row['path']).parent.as_posix(): {'path': row['path'], 'parse_status': 'unavailable'}
               for row in catalog['files'] if PurePosixPath(row['path']).name == 'tsconfig.json'}
    configs.update((PurePosixPath(row['path']).parent.as_posix(), row)
                   for row in metadata if PurePosixPath(row['path']).name == 'tsconfig.json')

    def finish(reason=None):
        parsed = {file['path'] for file in files if file['parse_status'] == 'ok'}
        for file in files:
            for edge in (*file.get('imports', ()), *file.get('exports', ())):
                if edge['resolution'] == 'resolved' and edge['resolved_path'] not in parsed:
                    edge['resolution'] = 'target_unparsed'
                    edge.pop('resolved_path')
        graph = build_relationships(files, check, deadline=deadline)
        if incomplete_graph:
            graph['status'] = 'partial'
        documents = scan_documents({path: texts[path] for path in observed}, check=check,
                                   expired=lambda: monotonic() >= deadline)
        return analysis_report(files=files, inventory=catalog, reason=reason, partial=reason is not None,
                               metadata=metadata, relationships=graph, documents=documents)

    for path in sorted(eligible):
        record = parse(path)
        if record['parse_status'] == 'analysis_timeout':
            return finish('analysis_timeout')
        for item in record.get('imports', []) + record.get('exports', []):
            module = item.get('module')
            specs = item.get('specifiers', ())
            if specs and all(spec.get('type_only') is True for spec in specs):
                item['type_only'] = True
            if path.lower().endswith('.py') and item['resolution'] == 'external_or_alias':
                candidates = resolve_python_project(path, module, eligible, manifest_roots['pyproject.toml'])
                if len(candidates) == 1:
                    item.update(resolution='resolved', resolved_path=candidates[0])
                elif candidates:
                    item['resolution'] = 'ambiguous'
            if item['resolution'] == 'external_or_alias' and (alias := configured_alias(
                    path, module, configs, eligible, MODULE_EXTENSIONS)):
                item.update(alias)
            if not module or item.get('resolution') != 'unresolved_relative':
                continue
            if path.lower().endswith('.py'):
                if match := resolve_python_relative(path, item, eligible):
                    item.update(resolution='resolved', resolved_path=match)
                continue
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
            if resolved == '..' or resolved.startswith('../') or resolved.startswith('/'):
                item['resolution'] = 'outside_workspace'
                continue
            matches = list(dict.fromkeys(module_candidates(path, resolved, eligible, MODULE_EXTENSIONS)))
            item['resolution'] = 'resolved' if len(matches) == 1 else 'ambiguous' if matches else 'unresolved_relative'
            if len(matches) == 1:
                item['resolved_path'] = matches[0]
        lexical = record.pop('lexical', None)
        output_bytes += report_bytes(record)
        if output_bytes > MAX_REPORT_BYTES:
            return finish('analysis_output_limit')
        if lexical is not None:
            lexical_bytes += report_bytes(lexical)
            if lexical_bytes <= MAX_LEXICAL_BYTES:
                record['lexical'] = lexical
            else:
                incomplete_graph = True
        files.append(record)
    return finish()


def _serve_parser():
    request = {}
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise ValueError('Parser input exceeded its limit')
        request = json.loads(raw)
        limits = request['limits']
        output = _parse_file_child(request['path'], request['text'], max_nodes=limits['max_nodes'],
                                   max_symbols=limits['max_symbols'], max_imports=limits['max_imports'])
        for chunk in json.JSONEncoder(ensure_ascii=True, separators=(',', ':')).iterencode(output):
            sys.stdout.write(chunk)
    except (ParserLimitExceeded, MemoryError):
        print(json.dumps({'path': request.get('path'), 'parse_status': 'parser_resource_limit'}))
    except (ValueError, OSError, RuntimeError) as exc:
        print(json.dumps({'path': request.get('path'), 'parse_status': 'resource_or_parse_error',
                          'reason': type(exc).__name__}))
