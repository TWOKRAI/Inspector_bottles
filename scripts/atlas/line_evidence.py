"""Syntactic context for reported lines. A line number cannot identify a call or its cause."""

from __future__ import annotations

import ast
from collections import Counter, defaultdict

from scripts.atlas.codemap import dotted
from scripts.atlas.contracts import _bindings, _possible_bindings
from scripts.atlas.result_flow import operands, result_links, review_results, target_call
from scripts.atlas.test_catalog import _Expressions
from scripts.atlas.tree import AtlasError

_SCOPES = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def first_line(node):
    return min((d.lineno for d in getattr(node, "decorator_list", ())), default=node.lineno)


def line_roles(definition, lines):
    """Map source positions, including nested scopes, without importing the target."""
    roles = {}

    def scope(node, depth):
        start = first_line(node.body[0])
        kind = "class_body" if isinstance(node, ast.ClassDef) else "function_body"
        direct_method = depth == 1 and isinstance(definition, ast.ClassDef)
        if depth and not direct_method and kind == "function_body":
            kind = "nested_body"
        for number in range(first_line(node), start):
            roles[number] = "declaration"
        for number in range(start, node.end_lineno + 1):
            roles[number] = kind
        for statement in node.body:
            classify(statement, kind, depth)
        if ast.get_docstring(node) is not None:
            for number in range(start, node.body[0].end_lineno + 1):
                roles[number] = "declaration"
        # A header and the first simple statement can share a physical line,
        # even with a multi-line signature. Indentation alone cannot separate them.
        first = node.body[0]
        if start == first.lineno and lines[start - 1].encode()[: first.col_offset].strip():
            roles[start] = "ambiguous"

    def classify(node, parent, depth):
        if isinstance(node, _SCOPES):
            scope(node, depth + 1)
            return
        if parent == "class_body" and isinstance(node, ast.AnnAssign):
            for number in range(node.lineno, node.end_lineno + 1):
                roles[number] = "class_annotation"
        if isinstance(node, (ast.Lambda, ast.GeneratorExp)):
            for number in range(node.lineno, node.end_lineno + 1):
                roles[number] = "ambiguous"
            return
        for child in ast.iter_child_nodes(node):
            classify(child, parent, depth)

    scope(definition, 0)
    return roles


def group_lines(roles, numbers):
    groups = defaultdict(list)
    for n in numbers:
        groups[roles.get(n, "unknown")].append(n)
    return dict(groups)


def _forwarders(tree, names, module, is_init, target):
    """One same-file function, optionally a lazy import, then a transparent return."""
    bound = Counter(name for stmt in tree.body for name in _possible_bindings(stmt))
    if "*" in bound:
        return {}
    helpers = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.decorator_list or bound[node.name] != 1:
            continue
        args = node.args
        if args.defaults or args.kwonlyargs or args.posonlyargs:
            continue
        body = node.body[1:] if ast.get_docstring(node) is not None else node.body
        if not body or not isinstance(body[-1], ast.Return):
            continue
        call = body[-1].value
        if not isinstance(call, ast.Call) or not isinstance(call.func, (ast.Name, ast.Attribute)):
            continue
        scope = names.copy()
        params = {a.arg for a in ast.walk(args) if isinstance(a, ast.arg)}
        for param in params:
            scope.pop(param, None)
        if len(body) == 2 and isinstance(body[0], ast.ImportFrom):
            local = _bindings(ast.Module(body=body[:1], type_ignores=[]), module, is_init)
            if not local or params.intersection(local):
                continue
            scope.update(local)
        elif len(body) != 1:
            continue
        if not target_call(call, scope, target):
            continue
        forwarded = [a.arg for a in args.args]
        if args.vararg:
            forwarded.append("*" + args.vararg.arg)
        if args.kwarg:
            forwarded.append("**" + args.kwarg.arg)
        if forwarded != [ast.unparse(a) for a in [*call.args, *call.keywords]]:
            continue
        helpers[node.name] = (
            not args.args and args.kwarg is not None,
            dict(name=node.name, definition=node.lineno, lines=sorted({call.lineno, *(s.lineno for s in body)})),
        )
    return helpers


class _Checks(_Expressions):
    """Use the catalog's recognition rules, before its display limits."""

    def __init__(self, node, names, target, helpers):
        super().__init__()
        self.node = node
        self.names = names.copy()
        self.target = target
        self.checks = set()
        self.calls = set()
        self.starts = Counter(n.lineno for n in ast.walk(node) if isinstance(n, ast.stmt))
        for arg in ast.walk(node.args):
            if isinstance(arg, ast.arg):
                self.names.pop(arg.arg, None)
        for statement in node.body:
            for name in _possible_bindings(statement):
                self.names.pop(name, None)
        self.helpers = {k: v for k, (_, v) in helpers.items() if k in self.names}
        self.keyword_passthrough = {k: accepts for k, (accepts, _) in helpers.items()}
        self.call_counts = Counter()
        targets = {target.rsplit(".", 1)[-1], *self.helpers}
        for child in ast.walk(node):
            if (
                isinstance(child, ast.Attribute)
                and isinstance(child.ctx, (ast.Store, ast.Del))
                and child.attr in targets
            ):
                self.helpers.clear()
            if not isinstance(child, ast.Call):
                continue
            func = child.func
            operation = getattr(func, "attr", None) or getattr(func, "id", None)
            if operation in {"setattr", "delattr", "patch"} or (
                operation == "object" and isinstance(func, ast.Attribute)
            ):
                self.helpers.clear()
            if target_call(child, self.names, target) or isinstance(func, ast.Name) and func.id in helpers:
                self.call_counts[child.lineno] += 1

    def _expect(self, node):
        if self.starts[node.lineno] > 1:
            return
        self.checks.add(node.lineno)
        if not isinstance(node, ast.Assert):
            return
        for expr in operands(node.test):
            if target_call(expr, self.names, self.target):
                self.calls.add(node.lineno)


def test_checks(path, code, target, wanted):
    tree = ast.parse(code)
    module, is_init = dotted(path), path.endswith("/__init__.py")
    names = _bindings(tree, module, is_init)
    helpers = _forwarders(tree, names, module, is_init, target)
    result = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno in wanted:
            visitor = _Checks(node, names, target, helpers)
            for statement in node.body:
                visitor.visit(statement)
            result[node.lineno] = visitor
    return result


def linked_checks(files, path, cards):
    wanted = defaultdict(dict)
    for card in cards:
        wanted[card["path"]][card["line"]] = card["version"]
    result = {}
    for test, numbers in wanted.items():
        try:
            code = "\n".join(files.text(test))
            target = f"{dotted(path)}.{files.definition_name}"
            result[test] = test_checks(test, code, target, numbers)
        except (OSError, UnicodeError, SyntaxError, RecursionError, ValueError):
            result[test] = {}
        if test in files.versions and set(numbers.values()) != {files.versions[test]}:
            raise AtlasError("atlas context: test source changed, repeat lookup")
    return result


def assess(roles, case, checks, *, file_lines=()):
    grouped = group_lines(roles, case["lines"])
    measured = set(case["test_lines"])
    check_lines = sorted(checks.checks & measured) if checks else []
    assert_calls = sorted(checks.calls & measured) if checks else []
    assigned, links = [], []
    if "function_body" in grouped:
        if checks:
            assigned, links = result_links(checks, measured, file_lines)
        if checks is None:
            signal = "checks_unknown"
        elif assert_calls:
            signal = "assert_call"
        elif check_lines:
            signal = "body_with_check"
        else:
            signal = "body_only"
    elif set(grouped) <= {"class_annotation", "declaration"}:
        signal = "declaration_only"
    elif set(grouped) <= {"class_annotation", "declaration", "class_body"}:
        signal = "class_scope"
    else:
        signal = "ambiguous"
    return dict(
        roles=grouped,
        signal=signal,
        check_lines=check_lines,
        assert_calls=assert_calls,
        assigned_calls=assigned,
        result_checks=links,
        result_review=review_results(assigned, links),
    )


def compare_measurements(observations, roles):
    """Include measured misses. Keep one counterexample per hit without all-pairs growth."""
    if len(observations) < 2:
        return

    def body(lines):
        return tuple(n for n in lines if roles[n] == "function_body")

    counts = Counter(lines for _, lines in observations)
    bodies = Counter(body(lines) for _, lines in observations)
    examples = {}
    body_examples = {}
    for hit, lines in observations:
        examples.setdefault(lines, hit["run"])
        body_examples.setdefault(body(lines), lines)
    for hit, lines in observations:
        if not lines:
            continue
        current = body(lines)
        repeat = {"measured": len(observations), "same": counts[lines], "same_body": bodies[current]}
        if len(examples) > 1:
            if len(body_examples) > 1:
                other = next(value for key, value in body_examples.items() if key != current)
            else:
                other = next(key for key in examples if key != lines)
            repeat.update(different_run=examples[other], different_lines=list(other))
        hit["repeat"] = repeat
