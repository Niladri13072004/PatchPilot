"""Python syntax facts for the isolated parser child."""

import ast
from pathlib import PurePosixPath

from .analysis_report import safe_identifier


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

    def symbol(node, name, kind, parent, parameters=()):
        label = safe_identifier(name) or '[redacted]'
        signature = ' '.join(word for term in (name, *parameters) if (word := safe_identifier(term)))
        result['symbols'].append({'name': label, 'type': kind, 'path': path, 'parent': parent,
                                  'start_line': node.lineno, 'start_column': node.col_offset + 1,
                                  'end_line': node.end_lineno, 'end_column': node.end_col_offset + 1,
                                  'exported': False, 'signature': signature[:512].rsplit(' ', 1)[0]
                                  if len(signature) > 512 else signature})
        if len(result['symbols']) > max_symbols:
            raise limit_error('Python symbol limit exceeded')
        return label

    def edge(node, bindings=(), *, module=None, level=0, dynamic=False):
        if len(result['imports']) >= max_imports or len(bindings) > max_imports:
            raise limit_error('Python import limit exceeded')
        result['imports'].append({'path': path, 'line': node.lineno, 'module': module,
                                  'python_level': level, 'dynamic': dynamic,
                                  'resolution': ('dynamic_unresolved' if dynamic else
                                                 'unresolved_relative' if level else 'external_or_alias'),
                                  'specifiers': [{'name': binding.name.split('.', 1)[0], 'alias': binding.asname}
                                                 for binding in bindings]})

    stack = [(tree, None, None)]
    visited = 0
    while stack:
        node, parent, container = stack.pop()
        visited += 1
        if visited > max_nodes:
            raise limit_error('Python AST node limit exceeded')
        child_parent, child_container = parent, container
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            parameters = [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs,
                                               args.vararg, args.kwarg) if arg is not None]
            child_parent = symbol(node, node.name, 'method' if container == 'class' else 'function', parent, parameters)
            child_container = 'function'
        elif isinstance(node, ast.ClassDef):
            child_parent, child_container = symbol(node, node.name, 'class', parent), 'class'
        elif isinstance(node, ast.TypeAlias):
            symbol(node.name, node.name.id, 'type_alias', parent)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = list(node.targets) if isinstance(node, ast.Assign) else [node.target]
            while targets:
                target = targets.pop()
                if isinstance(target, ast.Name):
                    symbol(target, target.id, 'variable', parent)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    targets.extend(reversed(target.elts))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                edge(node, (alias,))
        elif isinstance(node, ast.ImportFrom):
            edge(node, node.names, module=node.module if node.level else None, level=node.level)
        elif isinstance(node, ast.Call):
            function = node.func
            if ((isinstance(function, ast.Name) and function.id == '__import__')
                    or (isinstance(function, ast.Attribute) and function.attr == 'import_module'
                        and isinstance(function.value, ast.Name) and function.value.id == 'importlib')):
                edge(node, dynamic=True)
        stack.extend((child, child_parent, child_container) for child in reversed(list(ast.iter_child_nodes(node))))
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
