"""Local candidates for result uses. Never join measurements from different test cases."""

from __future__ import annotations

import ast
from collections import defaultdict

from scripts.atlas.contracts import _possible_bindings, _resolve
from scripts.atlas.criteria import expectation, inputs
from scripts.atlas.test_catalog import _short_list


def operands(expr):
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1:
        return (expr.left, expr.comparators[0])
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        return (expr.operand,)
    return (expr,)


def target_call(expr, names, target):
    if isinstance(expr, ast.Await):
        expr = expr.value
    if isinstance(expr, ast.Call) and not any(isinstance(n, ast.Subscript) for n in ast.walk(expr.func)):
        if _resolve(expr.func, names, {}) == target:
            return expr.lineno
    return None


def _kind(test, expr):
    if not isinstance(test, ast.Compare):
        return "truth"
    other = test.left if test.left is not expr else test.comparators[0]
    if isinstance(other, ast.Constant) and other.value is None:
        if isinstance(test.ops[0], ast.Is):
            return "is_none"
        if isinstance(test.ops[0], ast.IsNot):
            return "not_none"
    return "value"


class _Flow:
    def __init__(self, sites, measured, file_lines):
        self.sites = sites
        self.measured = measured
        self.values = {}
        self.assigned = []
        self.links = []
        self.helpers = {k: v for k, v in sites.helpers.items() if set(v["lines"]).issubset(file_lines)}
        self.calls = {}
        self.forwarded = {}

    def mutations(self, node):
        """Stop following aliases at visible writes and potentially mutating calls."""
        if not self.values:
            return
        changed = set()

        def invalidate(base):
            while isinstance(base, (ast.Attribute, ast.Subscript)):
                base = base.value
            if isinstance(base, ast.Name) and base.id in self.values:
                changed.add(self.values[base.id][0])

        for child in ast.walk(node):
            if isinstance(child, (ast.Attribute, ast.Subscript)) and isinstance(child.ctx, (ast.Store, ast.Del)):
                invalidate(child.value)
            elif isinstance(child, ast.AugAssign):
                invalidate(child.target)
            elif isinstance(child, ast.Call):
                invalidate(child.func)
                for arg in [*child.args, *(kw.value for kw in child.keywords)]:
                    invalidate(arg)
        if changed:
            self.values = {k: v for k, v in self.values.items() if v[0] not in changed}

    def forget(self, node):
        self.mutations(node)
        for name in _possible_bindings(node):
            self.values.pop(name, None)

    def origin(self, expr):
        if isinstance(expr, ast.Name):
            return self.values.get(expr.id)
        call = target_call(expr, self.sites.names, self.sites.target)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in self.helpers:
            if expr.keywords and not self.sites.keyword_passthrough[expr.func.id]:
                return None
            call = expr.lineno
            self.forwarded[call] = self.helpers[expr.func.id]
        if call in self.measured and self.sites.call_counts[call] == 1:
            self.calls[call] = expr
            return call, ()
        return None

    def assign(self, node, name):
        source = self.origin(node.value)
        self.mutations(node)
        self.values.pop(name, None)
        if source:
            call, via = source
            if not via:
                self.assigned.append(call)
            self.values[name] = call, (*via, node.lineno)

    def uses(self, test, expr):
        if source := self.origin(expr):
            yield source, _kind(test, expr), None
        elif isinstance(expr, ast.Attribute):
            if source := self.origin(expr.value):
                yield source, "attribute", expr.attr
        elif isinstance(expr, ast.Subscript):
            if source := self.origin(expr.value):
                yield source, "item", "[" + ast.unparse(expr.slice) + "]"
        elif isinstance(expr, ast.Call):
            name = _resolve(expr.func, self.sites.names, {}) or ast.unparse(expr.func)
            for arg in [*expr.args, *(kw.value for kw in expr.keywords)]:
                if source := self.origin(arg):
                    yield source, "predicate", name

    def check(self, node):
        for expr in operands(node.test):
            for (call, via), kind, selector in self.uses(node.test, expr):
                link = dict(call=call, via=list(via), check=node.lineno, kind=kind)
                if call in self.forwarded:
                    link["helper"] = self.forwarded[call]
                if (args := inputs(self.calls[call])) is not None:
                    link["inputs"] = args
                    if kind != "predicate" and (expected := expectation(node.test, expr)):
                        link["expect"] = expected
                link["expression"] = _short_list([ast.unparse(node.test)])[0]
                if selector:
                    link["selector"] = _short_list([selector])[0]
                if not self.links or link != self.links[-1]:
                    self.links.append(link)

    def block(self, statements):
        for stmt in statements:
            if stmt.lineno not in self.measured or self.sites.starts[stmt.lineno] != 1:
                self.forget(stmt)
                continue
            if isinstance(stmt, ast.If):
                self.forget(stmt.test)
                branches = [b for b in (stmt.body, stmt.orelse) if any(s.lineno in self.measured for s in b)]
                if len(branches) == 1:
                    self.block(branches[0])
                else:
                    self.forget(stmt)
                continue
            if any(isinstance(n, ast.NamedExpr) for n in ast.walk(stmt)):
                self.forget(stmt)
                continue
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                self.assign(stmt, stmt.targets[0].id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                self.assign(stmt, stmt.target.id)
            elif isinstance(stmt, ast.Assert) and stmt.lineno in self.sites.checks:
                self.check(stmt)
                self.mutations(stmt.test)
            else:
                self.forget(stmt)


def result_links(sites, measured, file_lines):
    flow = _Flow(sites, measured, file_lines)
    flow.block(sites.node.body)
    return flow.assigned, flow.links


def review_results(assigned, links):
    """Reasons to inspect an individual call site, never a verdict on a requirement."""
    kinds = {n: set() for n in assigned}
    for link in links:
        kinds.setdefault(link["call"], set()).add(link["kind"])
    reasons = defaultdict(list)
    for call, uses in sorted(kinds.items()):
        if not uses:
            reasons["unlinked"].append(call)
        elif uses == {"not_none"}:
            reasons["presence_only"].append(call)
        elif uses <= {"attribute", "not_none"}:
            reasons["attributes_only"].append(call)
    return dict(reasons)
