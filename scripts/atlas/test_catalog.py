"""Статические карточки pytest из текущего рабочего дерева."""

from __future__ import annotations

import ast
import tokenize
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from io import StringIO
from pathlib import Path

from scripts.atlas.codemap import dotted, is_test
from scripts.atlas.contracts import _bindings, _resolve
from scripts.atlas.modules import OTHER, resolve
from scripts.atlas.tree import git_z

__all__ = ["build_tests"]
__test__ = False

_Function = ast.FunctionDef | ast.AsyncFunctionDef
_MAX_ITEMS = 5
_MAX_LENGTH = 160
_COMPARISONS = {ast.Eq: "==", ast.NotEq: "!=", ast.Is: "is", ast.IsNot: "is not"}


def _short_list(expressions: list[str]) -> list[str]:
    unique = list(dict.fromkeys(expressions))
    result = [value if len(value) <= _MAX_LENGTH else value[: _MAX_LENGTH - 1] + "…" for value in unique[:_MAX_ITEMS]]
    if len(unique) > _MAX_ITEMS:
        result.append(f"… ещё {len(unique) - _MAX_ITEMS}")
    return result


def _call_name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


class _Expressions(ast.NodeVisitor):
    def __init__(self) -> None:
        self.loops: list[str] = []
        self.actions: list[str] = []
        self.expected: list[str] = []
        self.facts: list[dict[str, str]] = []
        self.conditions: list[str] = []

    def _expression(self, node: ast.AST) -> str:
        value = ast.unparse(node)
        if self.conditions:
            return f"[{' / '.join(self.conditions)}] {value}"
        return value

    def _branch(self, condition: str, body: list[ast.stmt]) -> None:
        self.conditions.append(condition)
        for item in body:
            self.visit(item)
        self.conditions.pop()

    def visit_If(self, node: ast.If) -> None:  # noqa: N802
        condition = ast.unparse(node.test)
        self.visit(node.test)
        self._branch("if " + condition, node.body)
        self._branch("if not (" + condition + ")", node.orelse)

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:  # noqa: N802
        prefix = "async for" if isinstance(node, ast.AsyncFor) else "for"
        label = f"{prefix}@{node.lineno} {ast.unparse(node.target)}"
        heading = f"{label} in {ast.unparse(node.iter)}"
        if self.conditions:
            heading = f"[{' / '.join(self.conditions)}] {heading}"
        self.loops.append(heading)
        self.visit(node.iter)
        self._branch(label, node.body)
        self._branch(label + " / else", node.orelse)

    visit_AsyncFor = visit_For

    def visit_Match(self, node: ast.Match) -> None:  # noqa: N802
        for case in node.cases:
            guard = " if " + ast.unparse(case.guard) if case.guard else ""
            self._branch(f"match {ast.unparse(node.subject)} / case {ast.unparse(case.pattern)}{guard}", case.body)

    def visit_Try(self, node: ast.Try) -> None:  # noqa: N802
        self._branch("try", node.body)
        for handler in node.handlers:
            self._branch("except " + (ast.unparse(handler.type) if handler.type else "*"), handler.body)
        self._branch("try / else", node.orelse)
        self._branch("finally", node.finalbody)

    visit_TryStar = visit_Try

    def _fact(self, actual: ast.expr, operator: str, expected: ast.expr) -> None:
        fact = {"actual": ast.unparse(actual), "operator": operator, "expected": ast.unparse(expected)}
        if self.conditions:
            fact["condition"] = " / ".join(self.conditions)
        if all(len(value) <= _MAX_LENGTH for value in fact.values()) and fact not in self.facts:
            self.facts.append(fact)

    def _expect(self, node: ast.Assert | ast.Call) -> None:
        self.expected.append(self._expression(node))

    def visit_Assert(self, node: ast.Assert) -> None:  # noqa: N802 - ast.NodeVisitor API
        self._expect(node)
        test = node.test
        if isinstance(test, ast.Compare) and len(test.ops) == 1:
            if operator := _COMPARISONS.get(type(test.ops[0])):
                self._fact(test.left, operator, test.comparators[0])
        self.visit(node.test)

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802 - ast.NodeVisitor API
        name = _call_name(node.func)
        assertion = name.startswith("assert_") or (name.startswith("assert") and name[6:7].isupper())
        if assertion or name in ("raises", "warns", "does_not_raise"):
            self._expect(node)
            if name in ("assertEqual", "assertIs") and len(node.args) >= 2:
                self._fact(node.args[0], "==" if name == "assertEqual" else "is", node.args[1])
            if name == "raises" and len(node.args) >= 2:
                self._fact(node.args[1], "raises", node.args[0])
            for argument in node.args:
                self.visit(argument)
            for keyword in node.keywords:
                self.visit(keyword.value)
        else:
            self.actions.append(self._expression(node))

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:  # noqa: N802 - ast.NodeVisitor API
        if len(node.items) == len(node.body) == 1:
            context = node.items[0].context_expr
            statement = node.body[0]
            if isinstance(context, ast.Call) and _call_name(context.func) == "raises" and len(context.args) == 1:
                if isinstance(statement, (ast.Expr, ast.Assign, ast.AnnAssign)) and statement.value is not None:
                    self._fact(statement.value, "raises", context.args[0])
        self.generic_visit(node)

    visit_AsyncWith = visit_With

    def visit_FunctionDef(self, node: _Function | ast.ClassDef | ast.Lambda) -> None:  # noqa: N802 - ast.NodeVisitor API
        # Вложенные объявления могут никогда не исполняться.
        pass

    visit_AsyncFunctionDef = visit_ClassDef = visit_Lambda = visit_FunctionDef


def _marks(items: list[ast.expr]) -> list[str]:
    return [
        ast.unparse(item)
        for item in items
        if _call_name(item.func if isinstance(item, ast.Call) else item)
        in {"skip", "skipif", "skipIf", "skipUnless", "xfail", "expectedFailure"}
    ]


def _test_class(node: ast.ClassDef) -> bool:
    return node.name.startswith("Test") or any(
        _call_name(base) in ("TestCase", "IsolatedAsyncioTestCase") for base in node.bases
    )


def _direct_bases(tree: ast.Module, path: str) -> Iterator[tuple[str, str]]:
    """Имена баз в точке объявления подкласса. Без обхода фасадов и запуска pytest."""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.bases and _test_class(node):
            names = _bindings(tree, dotted(path), False, before=node)
            for base in node.bases:
                module, _, name = _resolve(base, names, {}).rpartition(".")
                if module:
                    yield module, name


def _tests(
    tree: ast.Module | ast.ClassDef,
    parents: tuple[str, ...] = (),
    inherited: tuple[str, ...] = (),
    suites: set[str] | None = None,
) -> Iterator[tuple[str, _Function, list[str]]]:
    marks = list(inherited)
    if isinstance(tree, ast.ClassDef):
        marks.extend(_marks(tree.decorator_list))
    for item in tree.body:
        if isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in item.targets):
            marks.extend(_marks(item.value.elts if isinstance(item.value, (ast.List, ast.Tuple)) else [item.value]))
    for node in tree.body:
        if suites is not None and not parents:
            if isinstance(node, ast.ClassDef) and node.name in suites:
                yield from _tests(node, (node.name,), tuple(marks), suites)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            yield ".".join((*parents, node.name)), node, marks + _marks(node.decorator_list)
        elif suites is None and isinstance(node, ast.ClassDef) and _test_class(node):
            yield from _tests(node, (*parents, node.name), tuple(marks))


def _input_arguments(node: _Function, is_method: bool) -> list[str]:
    args = node.args
    positional = (*args.posonlyargs, *args.args)
    defaults = [None] * (len(positional) - len(args.defaults)) + args.defaults
    values = [_argument(arg, default) for arg, default in zip(positional, defaults, strict=True)]
    if is_method and positional and positional[0].arg in ("self", "cls"):
        del values[0]
    if args.vararg:
        values.append("*" + ast.unparse(args.vararg))
    values.extend(_argument(arg, default) for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True))
    if args.kwarg:
        values.append("**" + ast.unparse(args.kwarg))
    return values


def _argument(arg: ast.arg, default: ast.expr | None) -> str:
    value = ast.unparse(arg)
    return value if default is None else f"{value}={ast.unparse(default)}"


def _initial_assignments(node: _Function) -> Iterator[str]:
    body = node.body[1:] if ast.get_docstring(node) is not None else node.body
    for statement in body:
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            break
        yield ast.unparse(statement)


def _card(node: _Function, name: str, path: str, module: str) -> dict:
    expressions = _Expressions()
    for statement in node.body:
        expressions.visit(statement)
    params = [
        ast.unparse(item)
        for item in node.decorator_list
        if isinstance(item, ast.Call) and ast.unparse(item.func) == "pytest.mark.parametrize"
    ]
    test_id = f"{path}::{name.replace('.', '::')}"
    return {
        "id": test_id,
        "path": path,
        "module": module,
        "line": node.lineno,
        "name": name,
        "description": ast.get_docstring(node) or "",
        "inputs": _short_list(
            params + _input_arguments(node, "." in name) + list(_initial_assignments(node)) + expressions.loops
        ),
        "actions": _short_list(expressions.actions),
        "expected": _short_list(expressions.expected),
        "facts": expressions.facts[:_MAX_ITEMS],
    }


def _test_file(root: Path, path: str) -> Path | None:
    relative = Path(path)
    if relative.anchor or ".." in relative.parts:
        return None
    file = root.joinpath(relative)
    if file.resolve() != file:
        return None
    if file.is_symlink() or any(parent.is_symlink() for parent in file.parents if parent.is_relative_to(root)):
        return None
    return file if file.is_file() else None


def build_tests(
    root: Path, modules: list[dict], *, on_test_file: Callable[[str, ast.Module], None] | None = None
) -> tuple[list[dict], dict[str, str], list[dict]]:
    """Вернуть карточки, код тестов по id и пробелы статического разбора."""
    root = root.resolve()
    paths = git_z(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", skip_undecodable=True)
    index = git_z(root, "ls-files", "--stage", "-z", skip_undecodable=True)
    symlinks = {entry.split("\t", 1)[1] for entry in index if entry.startswith("120000 ")}
    cards: dict[str, dict] = {}
    sources: dict[str, str] = {}
    gaps: list[dict] = []
    bases: dict[str, set[str]] = defaultdict(set)

    def collect(path: str, suites: set[str] | None = None) -> None:
        module = resolve(path, modules)
        if module == OTHER:
            return
        try:
            file = _test_file(root, path)
            if file is None:
                return
            with tokenize.open(file) as handle:
                text = handle.read()
            tree = ast.parse(text, filename=path)
            if suites is None:
                if on_test_file:
                    on_test_file(path, tree)
                for origin, base in _direct_bases(tree, path):
                    bases[origin].add(base)
            else:
                origin = dotted(path)
                bindings = _bindings(tree, origin, path.endswith("/__init__.py"))
                classes = Counter(node.name for node in tree.body if isinstance(node, ast.ClassDef))
                suites = {name for name in suites if classes[name] == 1 and bindings.get(name) == f"{origin}.{name}"}
        except (OSError, UnicodeError, LookupError, SyntaxError, ValueError, RecursionError, RuntimeError) as exc:
            gaps.append({"path": path, "module": module, "reason": type(exc).__name__})
            return
        lines = StringIO(text).readlines()
        for name, node, marks in _tests(tree, suites=suites):
            try:
                card = _card(node, name, path, module)
                if suites is not None:
                    card["shared"] = True
                if marks:
                    card["marks"] = marks
                if not card["description"]:
                    comments = []
                    for line in lines[node.lineno : node.body[0].lineno - 1]:
                        if line.strip().startswith("#"):
                            comments.append(line.strip()[1:].strip())
                    if comments:
                        card["comment"] = " ".join(comments)[:500]
            except RecursionError:
                gaps.append({"path": path, "module": module, "reason": "RecursionError"})
                continue
            if card["id"] in cards:
                # Второй проход может встретить уже разобранный Test* из test_*.py.
                if suites is not None and cards[card["id"]]["line"] >= node.lineno:
                    cards[card["id"]]["shared"] = True
                    continue
                gaps.append({"path": path, "module": module, "reason": "duplicate_test_id"})
            first = min((item.lineno for item in node.decorator_list), default=node.lineno)
            if node.decorator_list:
                card["definition_line"] = first
            cards[card["id"]] = card
            sources[card["id"]] = "".join(lines[first - 1 : node.end_lineno])

    # Пути для обоих проходов берём из Git. Имя из импорта никогда не открывается как путь.
    by_module: dict[str, list[str]] = defaultdict(list)
    for path in sorted(set(paths) - symlinks):
        if path.endswith(".py") and is_test(path):
            by_module[dotted(path)].append(path)
            if is_test(path.rsplit("/", 1)[-1]):
                collect(path)
    for origin, files in by_module.items():
        if origin in bases and len(files) == 1:
            collect(files[0], bases[origin])
    return list(cards.values()), sources, gaps
