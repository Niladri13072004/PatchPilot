"""Python syntax facts for the isolated parser child."""

import ast
from pathlib import PurePosixPath

from .analysis_report import safe_identifier
from .lexical_relationships import LexicalFacts, assign_symbol


def parse_python(path, text, limit_error, *, max_nodes, max_symbols, max_imports):
    result = {'symbols': [], 'imports': [], 'exports': [], 'diagnostics': [], 'parse_status': 'ok'}
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        result.update(parse_status='error', diagnostics=[{'kind': 'syntax_error',
                      'line': error.lineno or 1, 'column': max(1, error.offset or 1)}])
        return result
    except RecursionError:
        raise limit_error('Python parser recursion limit exceeded') from None
    lexical = LexicalFacts(path)
    class_scopes = set()

    def symbol(node, name, kind, parent, scope, parameters=()):
        label = safe_identifier(name) or '[redacted]'
        signature = ' '.join(word for term in (name, *parameters) if (word := safe_identifier(term)))
        result['symbols'].append({'name': label, 'type': kind, 'path': path, 'parent': parent,
                                  'start_line': node.lineno, 'start_column': node.col_offset + 1,
                                  'end_line': node.end_lineno, 'end_column': node.end_col_offset + 1,
                                  'exported': False, 'signature': signature[:512].rsplit(' ', 1)[0]
                                  if len(signature) > 512 else signature})
        if len(result['symbols']) > max_symbols:
            raise limit_error('Python symbol limit exceeded')
        declared = result['symbols'][-1]
        assign_symbol(declared, scope)
        return label, declared['symbol_id']

    def edge(node, bindings=(), *, module=None, level=0, dynamic=False):
        if len(result['imports']) >= max_imports or len(bindings) > max_imports:
            raise limit_error('Python import limit exceeded')
        result['imports'].append({'path': path, 'line': node.lineno, 'column': node.col_offset + 1, 'module': module,
                                  'python_level': level, 'dynamic': dynamic,
                                  'resolution': ('dynamic_unresolved' if dynamic else
                                                 'unresolved_relative' if level else 'external_or_alias'),
                                  'specifiers': [{'name': binding.name.split('.', 1)[0], 'alias': binding.asname}
                                                 for binding in bindings]})

    stack = [(tree, None, None, lexical.root, None)]
    visited = 0
    while stack:
        node, parent, container, scope, caller = stack.pop()
        visited += 1
        if visited > max_nodes:
            raise limit_error('Python AST node limit exceeded')
        child_parent, child_container = parent, container
        child_scope, child_caller = scope, caller
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            parameters = [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs,
                                               args.vararg, args.kwarg) if arg is not None]
            child_parent, child_caller = symbol(node, node.name, 'method' if container == 'class' else 'function',
                                                parent, scope, parameters)
            name = safe_identifier(node.name)
            lexical.bind(scope, name, {'kind': 'symbol', 'id': child_caller} if not node.decorator_list else None)
            enclosing = scope
            while enclosing in class_scopes:
                enclosing = lexical.parents[enclosing]
            child_scope = lexical.scope(enclosing, 'function', (node.lineno, node.col_offset + 1))
            for parameter in parameters:
                lexical.bind(child_scope, safe_identifier(parameter))
            child_container = 'function'
        elif isinstance(node, ast.ClassDef):
            child_parent, _ = symbol(node, node.name, 'class', parent, scope)
            lexical.bind(scope, safe_identifier(node.name))
            child_scope = lexical.scope(scope, 'class', (node.lineno, node.col_offset + 1))
            class_scopes.add(child_scope)
            child_container, child_caller = 'class', None
        elif isinstance(node, ast.TypeAlias):
            symbol(node.name, node.name.id, 'type_alias', parent, scope)
            lexical.bind(scope, safe_identifier(node.name.id))
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = list(node.targets) if isinstance(node, ast.Assign) else [node.target]
            while targets:
                target = targets.pop()
                if isinstance(target, ast.Name):
                    symbol(target, target.id, 'variable', parent, scope)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    targets.extend(reversed(target.elts))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                edge(alias, (alias,), module=alias.name)
                lexical.bind(scope, safe_identifier(alias.asname or alias.name.split('.', 1)[0]))
        elif isinstance(node, ast.ImportFrom):
            edge(node, node.names, module=node.module, level=node.level)
            for alias in node.names:
                if alias.name == '*':
                    lexical.opaque = True
                else:
                    lexical.bind(scope, safe_identifier(alias.asname or alias.name))
        elif isinstance(node, ast.Call):
            function = node.func
            name = safe_identifier(function.id) if isinstance(function, ast.Name) else None
            if name in {'exec', 'eval'}:
                lexical.opaque = True
            if container == 'opaque' or name in {'getattr', 'setattr', 'delattr', 'eval', 'exec', '__import__'}:
                name = None
            lexical.call(scope, caller, (node.lineno, node.col_offset + 1), name)
            if ((isinstance(function, ast.Name) and function.id == '__import__')
                    or (isinstance(function, ast.Attribute) and function.attr == 'import_module'
                        and isinstance(function.value, ast.Name) and function.value.id == 'importlib')):
                edge(node, dynamic=True)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            lexical.bind(scope, safe_identifier(node.id))
        elif isinstance(node, ast.ExceptHandler):
            lexical.bind(scope, safe_identifier(node.name))
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.Match, ast.Lambda, ast.ListComp, ast.SetComp,
                               ast.DictComp, ast.GeneratorExp)):
            if isinstance(node, (ast.Global, ast.Nonlocal, ast.Match)):
                lexical.opaque = True
            else:
                child_scope = lexical.scope(scope, 'dynamic', (node.lineno, node.col_offset + 1))
                child_caller, child_container = None, 'opaque'
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = set(node.body)
            stack.extend((child, child_parent, child_container, child_scope, child_caller) for child in reversed(node.body))
            # Defaults, annotations, bases and decorators run in a different context.
            # Record their call sites without attributing a runtime binding to the new function.
            stack.extend((child, parent, 'opaque', scope, None) for child in reversed(list(ast.iter_child_nodes(node)))
                         if child not in body)
        else:
            stack.extend((child, child_parent, child_container, child_scope, child_caller)
                         for child in reversed(list(ast.iter_child_nodes(node))))
    result['lexical'] = lexical.result()
    return result


def resolve_python_relative(path, item, eligible):
    directory = PurePosixPath(path).parent
    for level in range(item['python_level']):
        if str(directory / '__init__.py') not in eligible:
            return None
        if level + 1 < item['python_level']:
            if directory == PurePosixPath('.'):
                return None
            directory = directory.parent
    module = item.get('module')
    if not module:
        return None  # `from . import name` can refer to a submodule or a package attribute.
    parts = module.split('.')
    for part in parts[:-1]:
        directory = directory / part
        if str(directory / '__init__.py') not in eligible:
            return None
    base = directory / parts[-1]
    matches = [candidate for candidate in (f'{base}.py', str(base / '__init__.py')) if candidate in eligible]
    return matches[0] if len(matches) == 1 else None


def resolve_python_project(path, module, eligible, roots):
    """Find a unique regular local Python module in the nearest declared project."""
    if not module or not all(part.isidentifier() for part in module.split('.')):
        return []
    root = next((parent for parent in PurePosixPath(path).parents if parent.as_posix() in roots), None)
    if root is None:
        return []
    parts = module.split('.')
    matches = []
    for start in (root, root / 'src'):
        folder = start
        for part in parts[:-1]:
            folder /= part
            if str(folder / '__init__.py') not in eligible:
                break
        else:
            base = folder / parts[-1]
            matches.extend(name for name in (f'{base}.py', str(base / '__init__.py')) if name in eligible)
    return sorted(set(matches))
