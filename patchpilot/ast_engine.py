"""Bounded offline Tree-sitter analysis of a confined repository snapshot."""
from pathlib import Path, PurePosixPath
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
import os
import posixpath
import subprocess
import sys
from time import monotonic

from .repository_inventory import EXCLUDED, inventory, InventoryLimits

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
MODULE_EXTENSIONS = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs')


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
            callee = (source[function.start_byte:function.end_byte].decode('utf-8')
                      if function is not None and function.type == 'identifier' and
                      function.end_byte - function.start_byte <= 128 else None)
            excerpt = source[condition.start_byte:min(condition.end_byte, condition.start_byte + 192)]
            yield {'kind': 'early_return', 'line': line, 'value': value.type == 'true',
                   'condition': excerpt.decode('utf-8', 'ignore'), 'callee': callee, 'negated': negated}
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
                yield {'kind': 'member_call', 'line': line, 'receiver': receiver.text.decode('utf-8'),
                       'member': member.text.decode('utf-8')}


def _parse_file_child(path, text, *, max_nodes=100000, max_symbols=10000, max_imports=10000):
    """Extract syntax facts. Callers are responsible for authorizing and bounding input."""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in {'.ts', '.tsx'}:
        grammar = tree_sitter_typescript.language_tsx if suffix == '.tsx' else tree_sitter_typescript.language_typescript
    elif suffix in {'.js', '.jsx', '.mjs', '.cjs'}:
        grammar = tree_sitter_javascript.language
    else:
        raise ValueError('Unsupported file type')
    if min(max_nodes, max_symbols, max_imports) <= 0:
        raise ValueError('Node limit must be positive')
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
            raise ValueError('AST node limit exceeded')
        if (node.is_error or node.is_missing) and len(diagnostics) < 32:
            diagnostics.append({'kind': 'missing' if node.is_missing else 'syntax_error',
                                'line': node.start_point.row + 1, 'column': node.start_point.column + 1})
        exported = exported or node.type == 'export_statement'
        next_parent = parent
        default_arrow = node.type == 'arrow_function' and exported and node.parent.type == 'export_statement'
        if node.type in SYMBOLS or (node.type in {'function_expression', 'class'} and exported) or default_arrow:
            name = node.child_by_field_name('name')
            if name is not None or exported:
                label = source[name.start_byte:name.end_byte].decode('utf-8') if name else 'default'
                body = node.child_by_field_name('body')
                end = min(body.start_byte if body else node.end_byte, node.start_byte + 512)
                value = node.child_by_field_name('value')
                kind = ('arrow_function' if default_arrow or (value and value.type == 'arrow_function') else
                        SYMBOLS.get(node.type, 'function' if node.type == 'function_expression' else 'class'))
                symbols.append({'name': label, 'type': kind, 'path': path,
                                'start_line': node.start_point.row + 1, 'start_column': node.start_point.column + 1,
                                'end_line': node.end_point.row + 1, 'end_column': node.end_point.column + 1,
                                'exported': exported, 'parent': parent,
                                'signature': source[node.start_byte:end].decode('utf-8', 'ignore').strip()})
                if kind in {'function', 'method', 'arrow_function'} and not has_error:
                    flow_body = value.child_by_field_name('body') if kind == 'arrow_function' and value else body
                    for fact in _statement_facts(flow_body, source):
                        if flow_count >= MAX_FLOW_FACTS:
                            flow_truncated = True
                            break
                        symbols[-1].setdefault('flow', []).append(fact)
                        flow_count += 1
                if len(symbols) > max_symbols:
                    raise ValueError('AST symbol limit exceeded')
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
                                                       'alias': source[alias.start_byte:alias.end_byte].decode('utf-8') if alias else None})
                if clause.type == 'export_clause':
                    for spec in clause.named_children:
                        original = spec.child_by_field_name('name')
                        alias = spec.child_by_field_name('alias')
                        if original:
                            specifiers.append({'name': source[original.start_byte:original.end_byte].decode('utf-8'),
                                               'alias': source[alias.start_byte:alias.end_byte].decode('utf-8') if alias else None})
                if clause.type == 'namespace_export':
                    alias = clause.named_child(0)
                    if alias:
                        specifiers.append({'name': '*', 'alias': alias.text.decode('utf-8')})
            result = {'path': path, 'line': node.start_point.row + 1, 'module': module, 'specifiers': specifiers,
                      'resolution': ('escaped_specifier_unresolved' if module and '\\' in module else
                                     'unresolved_relative' if module and (module in ('.', '..') or module.startswith(('./', '../'))) else
                                     'external_or_alias' if module else 'local_export')}
            if node.type == 'export_statement':
                tokens = {child.type for child in node.children}
                result['kind'] = ('default' if 'default' in tokens else
                                  'star' if '*' in tokens or 'namespace_export' in tokens else
                                  'named' if specifiers else 'declaration')
            (imports if node.type == 'import_statement' else exports).append(result)
        if node.type == 'call_expression':
            func = node.child_by_field_name('function')
            if func and func.type == 'import':
                arguments = node.child_by_field_name('arguments')
                first = arguments.named_children[0] if arguments and arguments.named_child_count else None
                literal = (source[first.start_byte + 1:first.end_byte - 1].decode('utf-8')
                           if first and first.type == 'string' else None)
                imports.append({'path': path, 'line': node.start_point.row + 1,
                                'module': literal, 'dynamic': True, 'resolution': 'dynamic_unresolved'})
        if len(imports) + len(exports) > max_imports:
            raise ValueError('AST import/export limit exceeded')
        for child in reversed(node.named_children):
            stack.append((child, next_parent, exported if node.type not in SYMBOLS and
                          node.type not in {'function_expression', 'class', 'arrow_function'} else False))
    local_exports = {item['name'] for entry in exports if entry['module'] is None for item in entry['specifiers']}
    for symbol in symbols:
        if symbol['parent'] is None and symbol['name'] in local_exports:
            symbol['exported'] = True
    return {'path': path, 'parse_status': 'error' if has_error else 'ok',
            'symbols': symbols, 'imports': imports, 'exports': exports, 'diagnostics': diagnostics,
            'source_sha256': sha256(source).hexdigest(), 'flow_truncated': flow_truncated}


@dataclass(frozen=True)
class ParserLimits:
    timeout_seconds: float = 5
    memory_bytes: int = 256 * 1024 * 1024
    max_nodes: int = 100000
    max_symbols: int = 10000
    max_imports: int = 10000
    max_file_bytes: int = 256 * 1024


def _memory_limit(size):
    """Set a hard process memory limit before loading grammars into the parser."""
    if os.name == 'posix':
        import resource
        if sys.platform.startswith('linux'):
            # RLIMIT_AS constrains new mappings. Linux permits setting it below
            # existing mappings, which can still serve allocations from free arenas.
            pages = int(Path('/proc/self/statm').read_text(encoding='ascii').split()[0])
            if pages * os.sysconf('SC_PAGE_SIZE') > size:
                raise MemoryError('Parser already exceeds its address space budget')
        resource.setrlimit(resource.RLIMIT_AS, (size, size))
        return None
    if os.name != 'nt':
        raise RuntimeError('Memory limits are unavailable on this platform')
    import ctypes
    from ctypes import wintypes
    class Basic(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                    ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                    ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD),
                    ('SchedulingClass', wintypes.DWORD)]
    class Io(ctypes.Structure):
        _fields_ = [(x, ctypes.c_uint64) for x in ('ReadOperationCount', 'WriteOperationCount',
                    'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]
    class Extended(ctypes.Structure):
        _fields_ = [('BasicLimitInformation', Basic), ('IoInfo', Io), ('ProcessMemoryLimit', ctypes.c_size_t),
                    ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t),
                    ('PeakJobMemoryUsed', ctypes.c_size_t)]
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    handle = k.CreateJobObjectW(None, None)
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x100
    info.ProcessMemoryLimit = size
    if not handle or not k.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)) or not k.AssignProcessToJobObject(handle, k.GetCurrentProcess()):
        raise OSError(ctypes.get_last_error(), 'Could not enforce parser memory limit')
    return handle


def parse_file(path, text, *, max_nodes=100000, max_symbols=10000, max_imports=10000,
               timeout_seconds=5, memory_bytes=256 * 1024 * 1024, max_file_bytes=256 * 1024):
    """Parse a bounded source string in an OS-limited child process."""
    limits = ParserLimits(timeout_seconds, memory_bytes, max_nodes, max_symbols, max_imports, max_file_bytes)
    if not isinstance(path, str) or not isinstance(text, str):
        return {'path': path if isinstance(path, str) else None, 'parse_status': 'invalid_input'}
    relative = PurePosixPath(path)
    if relative.is_absolute() or '..' in relative.parts or '\\' in path or ':' in path:
        return {'path': path, 'parse_status': 'invalid_path'}
    if min(limits.timeout_seconds, limits.memory_bytes, limits.max_nodes, limits.max_symbols,
           limits.max_imports, limits.max_file_bytes) <= 0:
        return {'path': path, 'parse_status': 'invalid_limits'}
    if len(text) > limits.max_file_bytes or len(text.encode('utf-8')) > limits.max_file_bytes:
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
        bootstrap = ("import runpy,sys;sys.path[:0]=sys.argv[1:];"
                     "sys.argv=['patchpilot.ast_engine','--child'];"
                     "runpy.run_module('patchpilot.ast_engine',run_name='__main__')")
        allowed = {'SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'TEMP', 'TMP', 'LANG', 'LC_ALL'}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        result = subprocess.run([sys.executable, '-I', '-B', '-c', bootstrap, *package_roots],
                                input=request, text=True, encoding='utf-8', capture_output=True,
                                timeout=limits.timeout_seconds, check=False, cwd=package_roots[0], env=env)
        if result.returncode:
            return {'path': path, 'parse_status': 'resource_or_process_failure'}
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired:
        return {'path': path, 'parse_status': 'timeout'}
    except (OSError, ValueError):
        return {'path': path, 'parse_status': 'process_error'}


def analyze_repository(root, *, inventory_limits=InventoryLimits(), parser_limits=ParserLimits(), check=lambda: None,
                       verified_files=None, root_identity=None):
    """Analyze inventoried source in isolated child processes; no repository code is run."""
    if min(parser_limits.timeout_seconds, parser_limits.memory_bytes, parser_limits.max_nodes,
           parser_limits.max_symbols, parser_limits.max_imports, parser_limits.max_file_bytes) <= 0:
        return {'status': 'error', 'reason': 'invalid_limits', 'files': []}
    deadline = monotonic() + inventory_limits.timeout_seconds
    try:
        catalog, texts = inventory(root, limits=inventory_limits, check=check, secure=True,
                                   verified_files=verified_files, root_identity=root_identity)
    except (OSError, ValueError, TimeoutError) as exc:
        return {'status': 'error', 'reason': type(exc).__name__, 'files': []}
    eligible = {path for path in texts if PurePosixPath(path).suffix.lower() in MODULE_EXTENSIONS}
    files = []
    output_bytes = 0
    for path, source in sorted(texts.items()):
        if path not in eligible:
            continue
        check()
        remaining = deadline - monotonic()
        if remaining <= 0:
            files.append({'path': path, 'parse_status': 'analysis_timeout'})
            return {'status': 'partial', 'inventory': catalog, 'files': files}
        record = parse_file(path, source, max_nodes=parser_limits.max_nodes,
                            max_symbols=parser_limits.max_symbols, max_imports=parser_limits.max_imports,
                            timeout_seconds=min(parser_limits.timeout_seconds, remaining),
                            memory_bytes=parser_limits.memory_bytes, max_file_bytes=parser_limits.max_file_bytes)
        for item in record.get('imports', []) + record.get('exports', []):
            module = item.get('module')
            if not module or item.get('resolution') != 'unresolved_relative':
                continue
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
            if resolved == '..' or resolved.startswith('../') or resolved.startswith('/'):
                item['resolution'] = 'outside_workspace'
                continue
            candidates = [resolved]
            # TypeScript source commonly names the emitted JS path in ESM imports.
            if path.endswith(('.ts', '.tsx')) and resolved.endswith('.js'):
                candidates += [resolved[:-3] + ext for ext in ('.ts', '.tsx')]
            candidates += [resolved + ext for ext in MODULE_EXTENSIONS]
            candidates += [posixpath.join(resolved, 'index' + ext).removeprefix('./') for ext in MODULE_EXTENSIONS]
            match = next((candidate for candidate in candidates if candidate in eligible), None)
            item['resolution'] = 'resolved' if match else 'unresolved_relative'
            if match:
                item['resolved_path'] = match
        output_bytes += len(json.dumps(record, ensure_ascii=True, separators=(',', ':')))
        if output_bytes > 4 * 1024 * 1024:
            return {'status': 'partial', 'reason': 'analysis_output_limit', 'inventory': catalog, 'files': files}
        files.append(record)
    excluded_source = any(PurePosixPath(item['path']).suffix.lower() in MODULE_EXTENSIONS and item['skipped'] in {
        'file_size_limit', 'total_bytes_limit', 'non_utf8', 'binary', 'unsafe_or_changed'
    } for item in catalog['files'] if item.get('skipped'))
    if verified_files is not None:
        excluded_source |= any(
            path not in eligible and PurePosixPath(path).suffix.lower() in MODULE_EXTENSIONS and
            len(PurePosixPath(path).parts) <= inventory_limits.max_depth + 1 and
            not any(part.lower() in EXCLUDED for part in PurePosixPath(path).parts[:-1])
            for path in verified_files)
    return {'status': 'partial' if excluded_source or any(x['parse_status'] != 'ok' for x in files) else 'ok',
            'inventory': catalog, 'files': files}


if __name__ == '__main__' and sys.argv[1:] == ['--child']:
    try:
        request = json.load(sys.stdin)
        limits = request['limits']
        guard = _memory_limit(limits['memory_bytes'])
        output = _parse_file_child(request['path'], request['text'], max_nodes=limits['max_nodes'],
                                   max_symbols=limits['max_symbols'], max_imports=limits['max_imports'])
        print(json.dumps(output, ensure_ascii=True, separators=(',', ':')))
    except (ValueError, MemoryError, OSError, RuntimeError) as exc:
        print(json.dumps({'path': request.get('path'), 'parse_status': 'resource_or_parse_error',
                          'reason': type(exc).__name__}))
