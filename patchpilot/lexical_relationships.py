"""Extract bounded lexical facts inside the isolated syntax parser."""

from collections import defaultdict
from hashlib import sha256
import json

from .repository_context import MAX_CASES, TEST_MARKERS


CALLABLE_KINDS = {'function', 'arrow_function', 'method'}
FUNCTIONS = {'function_declaration', 'generator_function_declaration', 'function_expression',
             'generator_function', 'arrow_function', 'method_definition'}
SYMBOL_NODES = FUNCTIONS | {'class_declaration', 'class', 'enum_declaration', 'interface_declaration',
                            'type_alias_declaration', 'variable_declarator'}
BLOCKS = {'statement_block', 'for_statement', 'for_in_statement', 'switch_body', 'catch_clause',
          'class_static_block', 'class_body'}
MAX_CALL_SITES = 1600
MAX_LEXICAL_FACTS = 24000
TEST_FRAMEWORK_MODULES = {'node:test', 'vitest', '@jest/globals', '@playwright/test', 'mocha'}


def identity(*parts):
    return sha256(json.dumps(parts, ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()


def symbol_identity(path, scope, kind, line, column):
    return identity('symbol', path, scope, kind, line, column)


def assign_symbol(symbol, scope):
    symbol['scope_id'] = scope
    symbol['symbol_id'] = symbol_identity(symbol['path'], scope, symbol['type'],
                                          symbol['start_line'], symbol['start_column'])


def _pos(node):
    return node.start_point.row + 1, node.start_point.column + 1


def _name(node, safe_name):
    if (node is not None and node.type in {'identifier', 'property_identifier', 'type_identifier',
                                           'shorthand_property_identifier', 'shorthand_property_identifier_pattern'}
            and node.end_byte - node.start_byte <= 512):
        return safe_name(node.text.decode('utf-8'))
    return None


def _patterns(node):
    pending = [node] if node is not None else []
    while pending:
        item = pending.pop()
        if item.type in {'identifier', 'shorthand_property_identifier_pattern'}:
            yield item
        elif item.type in {'pair_pattern', 'object_assignment_pattern', 'assignment_pattern', 'required_parameter',
                           'optional_parameter'}:
            for field in ('value',) if item.type == 'pair_pattern' else ('pattern', 'left', 'name'):
                if child := item.child_by_field_name(field):
                    pending.append(child)
                    break
        elif item.type in {'formal_parameters', 'array_pattern', 'object_pattern', 'rest_pattern', 'parenthesized_expression'}:
            pending.extend(reversed(item.named_children))


def _member(node, safe_name):
    if node is None or node.type != 'member_expression' or any(c.type == 'optional_chain' for c in node.children):
        return None, None
    return node.child_by_field_name('object'), _name(node.child_by_field_name('property'), safe_name)


def _require(node, safe_name):
    if node is None or node.type != 'call_expression' or any(c.type == 'optional_chain' for c in node.children):
        return False
    return _name(node.child_by_field_name('function'), safe_name) == 'require'


class LexicalFacts:
    def __init__(self, path):
        self.path = path
        self.root = identity('scope', path, 'file')
        self.parents = {self.root: None}
        self.bindings = defaultdict(dict)
        self.writes = []
        self.calls = []
        self.incomplete = False
        self.opaque = False
        self.count = 0

    def scope(self, parent, kind, point):
        key = identity('scope', self.path, parent, kind, *point)
        self.parents[key] = parent
        return key

    def retain(self):
        self.count += 1
        if self.count <= MAX_LEXICAL_FACTS:
            return True
        self.incomplete = self.opaque = True  # Omitted bindings cannot safely participate in resolution.
        return False

    def bind(self, scope, name, target=None):
        if name is None or not self.retain():
            return
        names = self.bindings[scope]
        target = target or {'kind': 'unresolved_binding'}
        old = names.get(name)
        if old is None or old['kind'] == 'type_only':
            names[name] = target
        elif target['kind'] != 'type_only':
            names[name] = {'kind': 'ambiguous'}

    def lookup(self, scope, name):
        while scope is not None:
            if name in self.bindings.get(scope, {}):
                return scope, self.bindings[scope][name]
            scope = self.parents[scope]
        return None, None

    def write(self, scope, name):
        if name is not None and self.retain():
            self.writes.append((scope, name))

    def finish_writes(self):
        for scope, name in self.writes:
            owner, _ = self.lookup(scope, name)
            if owner is not None:
                self.bindings[owner][name] = {'kind': 'unresolved_binding'}
            elif name in {'require', 'module', 'exports'}:
                self.bindings[self.root][name] = {'kind': 'unresolved_binding'}

    def call(self, scope, caller, point, name, member=None):
        if len(self.calls) >= MAX_CALL_SITES:
            self.incomplete = True
        else:
            self.calls.append((scope, caller, point, name, member))

    def result(self, exports=()):
        calls = []
        for scope, caller, point, name, member in self.calls:
            _, target = self.lookup(scope, name)
            if self.opaque or name is None:
                target = {'kind': 'dynamic_unresolved'}
            elif not target:
                target = {'kind': 'unresolved_binding' if not member else 'dynamic_unresolved'}
            elif member and target['kind'] not in {'namespace', 'commonjs_namespace', 'import'}:
                target = {'kind': 'dynamic_unresolved'}
            calls.append({'point': point, 'caller': caller, 'member': member, 'binding': target})
        return {'calls': calls, 'exports': list(exports), 'incomplete': self.incomplete or self.opaque}


def _symbol_binding(symbol, *, callable_allowed=True):
    if symbol:
        kind = 'symbol' if callable_allowed and symbol['type'] in CALLABLE_KINDS else 'declaration'
        return {'kind': kind, 'id': symbol['symbol_id']}
    return {'kind': 'unresolved_binding'}


def _import_binding(edge, name, *, type_only=False, commonjs=False):
    if type_only or edge.get('type_only'):
        return {'kind': 'type_only'}
    kind = ('commonjs_namespace' if commonjs else 'namespace') if name == '*' else 'import'
    return {'kind': kind, 'point': (edge['line'], edge['column']), 'name': name}


def analyze_javascript_relationships(root, path, symbols, imports, exports, safe_name):
    facts = LexicalFacts(path)
    by_point = {(row['start_line'], row['start_column']): row for row in symbols}
    edges = {(row['line'], row['column']): row for row in imports}
    by_export = {(row['line'], row['column']): row for row in exports}
    require_sites, export_sites, cjs_writes, member_writes, export_refs, test_sites = {}, [], [], [], [], []
    test_markers_truncated = False
    stack = [(root, facts.root, facts.root, None)]
    while stack:
        node, scope, function_scope, caller = stack.pop()
        kind, point = node.type, _pos(node)
        symbol = by_point.get(point) if kind in SYMBOL_NODES else None
        if symbol is not None:
            assign_symbol(symbol, scope)
        nested, nested_function, next_caller = scope, function_scope, caller
        if kind in FUNCTIONS:
            name = _name(node.child_by_field_name('name'), safe_name)
            if kind in {'function_declaration', 'generator_function_declaration'}:
                facts.bind(scope, name, _symbol_binding(symbol))
            nested = nested_function = facts.scope(scope, kind, point)
            holder = node.parent
            if symbol is None and holder is not None and holder.type == 'variable_declarator':
                symbol = by_point.get(_pos(holder))
            next_caller = symbol['symbol_id'] if symbol and symbol['type'] in CALLABLE_KINDS else None
            if kind in {'function_expression', 'generator_function'} and name:
                facts.bind(nested, name, _symbol_binding(symbol))
            params = node.child_by_field_name('parameters') or node.child_by_field_name('parameter')
            for binding in _patterns(params):
                facts.bind(nested, _name(binding, safe_name))
        elif kind in BLOCKS:
            nested = facts.scope(scope, kind, point)
            if kind == 'catch_clause':
                for binding in _patterns(node.child_by_field_name('parameter')):
                    facts.bind(nested, _name(binding, safe_name))
            if kind == 'for_in_statement':
                declaration = next((child.type for child in node.children if child.type in {'const', 'let', 'var'}), None)
                for binding in _patterns(node.child_by_field_name('left')):
                    name = _name(binding, safe_name)
                    if declaration:
                        facts.bind(function_scope if declaration == 'var' else nested, name)
                    else:
                        facts.write(nested, name)
        elif kind in {'class_declaration', 'class'}:
            name = _name(node.child_by_field_name('name'), safe_name)
            if kind == 'class_declaration':
                facts.bind(scope, name, _symbol_binding(symbol))
            nested = facts.scope(scope, kind, point)
            facts.bind(nested, name, _symbol_binding(symbol))
        elif kind in {'enum_declaration', 'internal_module'}:
            facts.bind(scope, _name(node.child_by_field_name('name'), safe_name), _symbol_binding(symbol))
        elif kind == 'variable_declarator':
            binding_scope = function_scope if node.parent.type == 'variable_declaration' else scope
            constant = any(child.type == 'const' for child in node.parent.children)
            name_node, value = node.child_by_field_name('name'), node.child_by_field_name('value')
            names = tuple(_name(binding, safe_name) for binding in _patterns(name_node))
            receiver, member = _member(value, safe_name)
            required = receiver if member else value
            for name in names:
                target = _symbol_binding(symbol, callable_allowed=bool(constant and value and value.type in FUNCTIONS))
                if constant and _require(required, safe_name):
                    imported = _required_binding(name_node, name, member, safe_name)
                    if imported:
                        target = {'kind': 'pending_require', 'point': _pos(required), 'name': imported, 'scope': scope}
                facts.bind(binding_scope, name, target)
        elif kind == 'import_statement' and point in edges:
            edge = edges[point]
            for spec in edge['specifiers']:
                original = spec['name'] if spec['name'] == '*' else safe_name(spec['name'])
                local = safe_name(spec['alias'] or spec['name'])
                facts.bind(scope, local, _import_binding(edge, original, type_only=spec.get('type_only', False))
                           if original else None)
        elif kind == 'export_statement' and facts.retain():
            export_sites.append((node, scope))
        elif kind in {'identifier', 'shorthand_property_identifier_pattern'}:
            if b'\\' in node.text:
                # The binding can decode to an otherwise ordinary identifier.
                facts.opaque = True
            if _name(node, safe_name) in {'exports', 'module'} and facts.retain():
                export_refs.append((node, scope))
        elif kind in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'} or (
                kind == 'unary_expression' and node.child(0).type == 'delete'):
            left = node.child_by_field_name('left') or node.child_by_field_name('argument')
            for binding in _patterns(left):
                facts.write(scope, _name(binding, safe_name))
            base, member = _member(left, safe_name)
            if left is not None and left.type == 'subscript_expression':
                base = left.child_by_field_name('object')
            if base is not None and facts.retain():
                member_writes.append((scope, _name(base, safe_name)))
                cjs_writes.append((node, left, base, member, scope))
        elif kind == 'call_expression':
            callee = node.child_by_field_name('function')
            base, member = _member(callee, safe_name)
            name = _name(base if member else callee, safe_name)
            if any(child.type == 'optional_chain' for child in node.children) or name in {'eval', 'Reflect'}:
                if name == 'eval' and not member:
                    facts.opaque = True
                name = None
            if _require(node, safe_name) and point in edges and facts.retain():
                require_sites[point] = scope
            if name and member is None:
                arguments = node.child_by_field_name('arguments')
                if (arguments and arguments.named_child_count in {2, 3} and arguments.named_child(0).type == 'string'
                        and arguments.named_child(arguments.named_child_count - 1).type in FUNCTIONS):
                    if len(test_sites) < MAX_CALL_SITES:
                        test_sites.append((point, scope, name))
                    else:
                        test_markers_truncated = True
            facts.call(scope, caller, point, name, member)
        elif kind == 'new_expression':
            facts.call(scope, caller, point, None)
        elif kind in {'with_statement', 'import_alias', 'ambient_declaration'}:
            facts.opaque = True
        stack.extend((child, nested, nested_function, next_caller) for child in reversed(node.named_children))

    facts.finish_writes()
    for scope, name in member_writes:
        owner, binding = facts.lookup(scope, name)
        if binding and binding['kind'] in {'namespace', 'pending_require'}:
            facts.bindings[owner][name] = {'kind': 'unresolved_binding'}
    for point, scope in require_sites.items():
        edge = edges[point]
        _, shadow = facts.lookup(scope, 'require')
        if shadow:
            edge['resolution'] = 'shadowed'
        elif not facts.opaque and edge.get('module') and edge['module'].startswith(('./', '../')) and '\\' not in edge['module']:
            edge.update(resolution='unresolved_relative', dynamic=False)
        elif not facts.opaque and edge.pop('static_commonjs', False):
            edge.update(resolution='external_or_alias', dynamic=False)
    for names in facts.bindings.values():
        for name, binding in names.items():
            if binding['kind'] == 'pending_require':
                edge = edges.get(binding['point'])
                names[name] = (_import_binding(edge, binding['name'], commonjs=True)
                               if edge and edge['resolution'] in {'unresolved_relative', 'external_or_alias'} else
                               {'kind': 'dynamic_unresolved'})
                if edge and names[name]['kind'] != 'dynamic_unresolved':
                    edge.setdefault('specifiers', []).append({'name': binding['name'], 'alias': name})
    export_facts, commonjs = _export_facts(facts, by_point, by_export, export_sites, cjs_writes, export_refs, safe_name)
    markers = []
    if not facts.opaque:
        for (line, column), scope, name in test_sites:
            _, binding = facts.lookup(scope, name)
            if binding is None:
                kind = name
            elif binding['kind'] == 'import' and (edge := edges.get(binding['point'])) and edge.get('module') in TEST_FRAMEWORK_MODULES:
                kind = 'test' if binding['name'] == 'default' and edge['module'] == 'node:test' else binding['name']
            else:
                continue
            if kind in TEST_MARKERS:
                if len(markers) == MAX_CASES:
                    test_markers_truncated = True
                    break
                markers.append({'kind': kind, 'line': line, 'column': column})
    return {**facts.result(export_facts), 'commonjs': commonjs, 'test_markers': markers,
            'test_markers_truncated': test_markers_truncated}


def _required_binding(pattern, local, member, safe_name):
    if pattern is None or local is None:
        return None
    if pattern.type == 'identifier':
        return member or '*'
    if pattern.type == 'object_pattern' and member is None:
        for part in pattern.named_children:
            if _name(part, safe_name) == local:
                return local
            if part.type == 'pair_pattern' and _name(part.child_by_field_name('value'), safe_name) == local:
                return _name(part.child_by_field_name('key'), safe_name)
    return None


def _export_facts(facts, symbols, edges, sites, writes, references, safe_name):
    results = []
    blocked = {'kind': 'dynamic_unresolved'}

    def add(name, point, binding):
        if name is not None:
            results.append({'name': name, 'point': point, 'binding': blocked if facts.opaque else binding})

    def local(scope, name):
        return facts.lookup(scope, name)[1] or {'kind': 'unresolved_binding'}

    for node, scope in sites:
        point = _pos(node)
        edge = edges.get(point)
        if edge is None:
            continue
        declaration = node.child_by_field_name('declaration')
        value = node.child_by_field_name('value')
        if edge['kind'] == 'default' and not edge.get('module'):
            if (target := declaration or value) is not None:
                name = _name(target.child_by_field_name('name'), safe_name) if declaration else _name(target, safe_name)
                add('default', point, local(scope, name) if name else _symbol_binding(symbols.get(_pos(target))))
        elif edge['kind'] == 'star' and not edge['specifiers']:
            add('*', point, _import_binding(edge, '*'))
        elif edge['specifiers']:
            for spec in edge['specifiers']:
                name = '*' if spec['name'] == '*' else safe_name(spec['name'])
                label = safe_name(spec['alias'] or name)
                binding = (_import_binding(edge, name, type_only=spec.get('type_only', False)) if edge.get('module') else
                           {'kind': 'type_only'} if edge.get('type_only') or spec.get('type_only') else local(scope, name))
                add(label, point, binding)
        elif declaration is not None:
            if (declaration.type in {'interface_declaration', 'type_alias_declaration'}
                    and (symbol := symbols.get(_pos(declaration)))):
                add(symbol['name'], point, _symbol_binding(symbol))
                continue
            names = [_name(declaration.child_by_field_name('name'), safe_name)]
            for child in declaration.named_children:
                if child.type == 'variable_declarator':
                    names.extend(_name(pattern, safe_name) for pattern in _patterns(child.child_by_field_name('name')))
            for name in names:
                add(name, point, local(scope, name))

    whole, members, commonjs, allowed = 0, [], False, set()
    for node, _, base, member, scope in writes:
        object_name = _name(base, safe_name)
        owner, property_name = _member(base, safe_name)
        module = _name(owner, safe_name) == 'module' and property_name == 'exports'
        if object_name not in {'exports', 'module'} and not module:
            continue
        if facts.lookup(scope, 'module' if module or object_name == 'module' else 'exports')[1]:
            continue
        if object_name == 'module' and member not in (None, 'exports'):
            continue
        allowed.add((owner if module else base).start_byte)
        commonjs = True
        point = _pos(node)
        value = node.child_by_field_name('right')
        top_level = node.parent.type == 'expression_statement' and node.parent.parent.type == 'program'
        if node.type != 'assignment_expression' or not top_level or member is None:
            add('**', point, blocked)
        elif object_name == 'module' and member == 'exports':
            whole += 1
            if value is not None and value.type == 'object':
                for item in value.named_children:
                    key = _name(item.child_by_field_name('key'), safe_name) if item.type == 'pair' else _name(item, safe_name)
                    target = _name(item.child_by_field_name('value'), safe_name) if item.type == 'pair' else key
                    add(key or '**', point, local(scope, target) if target else blocked)
            else:
                add('default', point, local(scope, _name(value, safe_name)))
        elif object_name == 'exports' or module:
            members.append((member, point, local(scope, _name(value, safe_name))))
    if whole > 1 or whole and members:
        add('**', members[0][1] if members else next(item['point'] for item in results), blocked)
    if commonjs:
        for reference, scope in references:
            if reference.start_byte not in allowed and not facts.lookup(scope, _name(reference, safe_name))[1]:
                add('**', _pos(reference), blocked)
                break
    for name, point, target in members:
        add(name, point, target)
    return results, commonjs
