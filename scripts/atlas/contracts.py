"""Static contract leads for focus, from the same versioned worktree as the definition.

Look up class identities through ordinary imports. A Protocol shape is a candidate
even when every parameter matches. Neither a subclass nor a shared test proves
runtime selection, type compatibility or equivalent behaviour.
"""

from __future__ import annotations

import ast
from collections import Counter, defaultdict, deque
from dataclasses import dataclass

from scripts.atlas.links import _scope
from scripts.atlas.scan import ImportIndex, resolve_relative
from scripts.atlas.tree import AtlasError

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_PROTOCOL = {"typing.Protocol", "typing_extensions.Protocol"}


def _dotted(expr):
    if isinstance(expr, ast.Subscript):
        return _dotted(expr.value)
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        base = _dotted(expr.value)
        if base:
            return f"{base}.{expr.attr}"
    return ""


def _possible_bindings(node):
    """Names that a compound statement or destructuring assignment can rebind here."""
    if isinstance(node, (*_FUNCTION, ast.ClassDef)):
        yield node.name
        return  # Do not let assignments inside another scope hide a module import.
    if isinstance(node, ast.Lambda):
        return
    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        yield node.id
    elif isinstance(node, ast.alias):
        yield node.asname or node.name.split(".")[0]
    elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        yield node.name
    elif isinstance(node, ast.MatchMapping) and node.rest:
        yield node.rest
    for child in ast.iter_child_nodes(node):
        yield from _possible_bindings(child)


def _bindings(tree, module, is_init, *, before=None):
    """Only direct top-level imports. Do not equate unrelated classes by leaf name."""
    names = {}
    for node in tree.body:
        if node is before:
            break
        if isinstance(node, ast.ImportFrom) and all(alias.name != "*" for alias in node.names):
            base = node.module if not node.level else resolve_relative(node.level, node.module, module, is_init)
            for alias in node.names:
                names[alias.asname or alias.name] = f"{base}.{alias.name}" if base else ""
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                names[alias.asname or root] = alias.name if alias.asname else root
        elif isinstance(node, ast.ClassDef):
            names[node.name] = f"{module}.{node.name}"
        elif isinstance(node, _FUNCTION):
            names[node.name] = ""
        else:
            for name in _possible_bindings(node):
                if name == "*":
                    names = dict.fromkeys(names)
                else:
                    names[name] = None
    return names


def _resolve(expr, names, exports):
    root, _, rest = _dotted(expr).partition(".")
    name = names.get(root)
    if not name:
        return ""
    if rest:
        name += "." + rest
    for _ in range(5):  # Same facade depth as links.py
        if name not in exports:
            return name
        name = exports[name]
    return name if name not in exports else ""


def _shape(node):
    """Conservative equality of callable shapes. Type annotations are deliberately separate."""
    args = node.args
    decorators = {_dotted(x).split(".")[-1] for x in node.decorator_list}
    kind = decorators & {"staticmethod", "classmethod", "property"}
    pos = args.posonlyargs + args.args
    start = int("staticmethod" not in kind)
    return (
        isinstance(node, ast.AsyncFunctionDef),
        kind,
        len(pos) >= start,
        tuple(None if i < len(args.posonlyargs) else p.arg for i, p in enumerate(pos) if i >= start),
        len(args.defaults),
        bool(args.vararg),
        bool(args.kwarg),
        {a.arg: d is None for a, d in zip(args.kwonlyargs, args.kw_defaults)},
    )


@dataclass
class _Method:
    line: int
    shape: tuple
    abstract: bool


@dataclass
class _Class:
    path: str
    name: str
    line: int
    bases: tuple[str, ...]
    methods: dict[str, _Method]
    kind: str
    fields: bool

    @property
    def key(self):
        return f"{self.path}::{self.name}"


def _describe(path, node, names):
    bases = tuple(_resolve(b, names, {}) for b in node.bases)
    meta = {_resolve(k.value, names, {}) for k in node.keywords if k.arg == "metaclass"}
    methods = {}
    for fn in node.body:
        if isinstance(fn, _FUNCTION):
            abstract = any(_resolve(d, names, {}) == "abc.abstractmethod" for d in fn.decorator_list)
            methods[fn.name] = _Method(fn.lineno, _shape(fn), abstract)
    kind = ""
    if _PROTOCOL.intersection(bases):
        kind = "Protocol"
    elif "abc.ABC" in bases or "abc.ABCMeta" in meta or any(m.abstract for m in methods.values()):
        kind = "ABC"
    return _Class(
        path, node.name, node.lineno, bases, methods, kind, any(isinstance(n, ast.AnnAssign) for n in node.body)
    )


def _walk_body(fn):
    stack = list(reversed(fn.body))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (*_FUNCTION, ast.ClassDef, ast.Lambda)):
            stack.extend(reversed(list(ast.iter_child_nodes(node))))


class _Local:
    """Trace simple calls within one file in either direction, never arbitrary obj.method()."""

    def __init__(self, tree):
        self.out = defaultdict(dict)
        self.back = defaultdict(dict)
        self.guards = defaultdict(list)
        # A call uses the current module binding, which may no longer be the def.
        bindings = Counter(name for stmt in tree.body for name in _possible_bindings(stmt))
        funcs = {
            n.name: n for n in tree.body if isinstance(n, _FUNCTION) and bindings[n.name] == 1 and "*" not in bindings
        }
        self.classes = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef):
                funcs.update({f"{cls.name}.{n.name}": n for n in cls.body if isinstance(n, _FUNCTION)})
        for name, fn in funcs.items():
            owner, _, _ = name.rpartition(".")
            body = list(_walk_body(fn))
            blocked = {n.id for n in body if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            blocked.update(n.arg for n in ast.walk(fn.args) if isinstance(n, ast.arg))
            blocked.update(n.name for n in body if isinstance(n, (*_FUNCTION, ast.ClassDef)))
            blocked.update(n.asname or n.name.split(".")[0] for n in body if isinstance(n, ast.alias))
            for node in body:
                if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
                    test = node.test
                    if len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq):
                        value = test.comparators[0]
                        if (
                            isinstance(value, ast.Constant)
                            and isinstance(value.value, str)
                            and value.value.isidentifier()
                        ):
                            self.guards[name].append((value.value, node.lineno, node.body[-1].end_lineno))
                if not isinstance(node, ast.Call) or not isinstance(node.func, (ast.Name, ast.Attribute)):
                    continue
                callee = _dotted(node.func)
                if owner and callee.startswith("self."):
                    callee = owner + callee[4:]
                elif "." in callee or callee in blocked:
                    continue
                if callee in funcs:
                    self.out[name].setdefault(callee, node.lineno)
                    self.back[callee].setdefault(name, node.lineno)

    @staticmethod
    def reach(start, graph):
        queue = deque([(start, ())])
        seen = {start}
        while queue:
            name, via = queue.popleft()
            yield name, via
            for other, line in graph[name].items():
                if other not in seen:
                    seen.add(other)
                    queue.append((other, (*via, line)))

    def owners(self, symbol):
        if symbol in self.classes:
            yield symbol, "", ()
            return
        for name, via in self.reach(symbol, self.back):
            cls, _, method = name.partition(".")
            if cls in self.classes and method:
                yield cls, method, via[::-1]

    def branches(self, start, terms, hint):
        for name, via in self.reach(start, self.out):
            for value, first, last in self.guards[name]:
                if value in terms or value.casefold() == hint:
                    yield name, via, value, first, last


class _Catalog:
    def __init__(self, files, paths):
        self.files = files
        self.index = ImportIndex(paths)
        self.skipped = set()
        self.exports = {}
        self.uncertain = {}
        self.classes = {}
        self.locals = {}
        for path in sorted(paths):
            if not path.endswith(".py") or _scope(path) != "prod":
                continue
            # A facade can consist solely of imports, even outside __init__.py.
            tree = self.parse(path)
            if tree is None:
                continue
            module = self.index.module_name(path) or ""
            names = _bindings(tree, module, path.endswith("/__init__.py"))
            for name, target in names.items():
                key = f"{module}.{name}"
                if target and target != key:
                    self.exports[key] = target
                elif target is None:
                    self.uncertain[key] = path
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    key = f"{module}.{node.name}"
                    if key in self.classes or names.get(node.name) != key:
                        self.skipped.add(path)
                        self.classes[key] = None
                    else:
                        # A later import can rebind the name after the base was evaluated.
                        active = _bindings(tree, module, path.endswith("/__init__.py"), before=node)
                        if any(active.get(_dotted(b).split(".")[0], "") is None for b in node.bases):
                            self.skipped.add(path)
                        self.classes[key] = _describe(path, node, active)
        self.classes = {key: cls for key, cls in self.classes.items() if cls}
        self.parents = {}
        self.members = {}
        self.unknown_bases = set()
        for key in self.classes:
            self._inherit(key, set())

    def parse(self, path):
        try:
            text = "\n".join(self.files.text(path))
            return ast.parse(text)
        except (OSError, UnicodeError, SyntaxError, RecursionError, AtlasError):
            self.skipped.add(path)
            return None

    def local(self, path):
        if path not in self.locals:
            self.locals[path] = _Local(self.parse(path) or ast.Module(body=[], type_ignores=[]))
        return self.locals[path]

    def _inherit(self, key, seen):
        if key in self.parents:
            return
        cls = self.classes[key]
        parents, methods = set(), {}
        for parent in cls.bases:
            for _ in range(5):
                if parent not in self.exports:
                    break
                parent = self.exports[parent]
            if parent not in self.classes:
                if parent in self.uncertain:
                    self.skipped.add(self.uncertain[parent])
                if parent not in _PROTOCOL | {"typing.Generic", "abc.ABC"}:
                    self.unknown_bases.add(key)
                continue
            if parent in seen or parent == key:
                self.skipped.add(cls.path)
                continue
            self._inherit(parent, seen | {key})
            parents.update({parent}, self.parents[parent])
            for name, member in self.members[parent].items():
                methods.setdefault(name, member)
        methods.update({name: (key, method) for name, method in cls.methods.items()})
        self.parents[key], self.members[key] = parents, methods

    def required(self, key):
        kind = self.classes[key].kind
        return {
            name: m
            for name, (_, m) in self.members[key].items()
            if (kind == "Protocol" and not name.startswith("_")) or m.abstract
        }

    def match(self, key, contract, required):
        cls, port = self.classes[key], self.classes[contract]
        if cls.kind or any(m.abstract for _, m in self.members[key].values()):
            return None
        declared = contract in self.parents[key]
        if not declared:
            if port.kind != "Protocol" or len(required) < 2:
                return None
            if any(self.classes[p].fields or p in self.unknown_bases for p in {contract, *self.parents[contract]}):
                return None
        differs = False
        for name, method in required.items():
            member = self.members[key].get(name)
            if member is None or self.classes[member[0]].kind == "Protocol":
                if declared:
                    self.skipped.add(cls.path)
                return None
            if member[1].shape != method.shape:
                if not declared:
                    return None
                differs = True
        if differs:
            # A different signature can still accept the contract (e.g. an extra optional argument).
            return "subclass_signature_mismatch"
        return "subclass" if declared else "shape"


def _location(path, first, last):
    return f"{path}:{first}-{last}" if last - first < 81 else f"{path}:{first}"


def _related(catalog, lookup, contract, matched, terms):
    """Return annotations and test definitions with an exact import of the selected contract."""
    port = catalog.classes[contract]
    tests, factories = [], []

    def hit(node):
        return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.casefold() in terms

    for path in lookup(port.name):
        if not path.endswith(".py"):
            continue
        tree = catalog.parse(path)
        if not tree:
            continue
        module = catalog.index.module_name(path) or ""
        names = _bindings(tree, module, path.endswith("/__init__.py"))
        if _scope(path) == "prod":
            for fn in tree.body:
                if isinstance(fn, _FUNCTION):
                    target = _resolve(fn.returns, names, catalog.exports)
                    if target in matched or target == contract:
                        label = f"{fn.name} -> {catalog.classes[target].name} · annotation"
                        details = {"factory": f"{module}:{fn.name}", "returns": target}
                        factories.append(("factory?", f"{path}:{fn.lineno}", label, "return_annotation", details))
            continue
        if not terms or not any(_resolve(ast.Name(id=n), names, catalog.exports) == contract for n in names):
            continue
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef):
                continue
            for fn in cls.body:
                if not isinstance(fn, _FUNCTION) or not fn.name.startswith("test_"):
                    continue
                hits = sum(map(hit, _walk_body(fn)))
                if hits:
                    label = f"{cls.name}.{fn.name} · imports {port.name}"
                    checks = sum(any(map(hit, ast.walk(n.test))) for n in _walk_body(fn) if isinstance(n, ast.Assert))
                    rank = (-bool(set(fn.name.casefold().split("_")) & terms), -checks, -hits, path, fn.lineno)
                    tests.append((rank, cls.name, module, _location(path, fn.lineno, fn.end_lineno), label))
    if tests:
        _, suite, origin, addr, label = min(tests)
        yield "test?", addr, label, "contract_import_literal", {}
        for path in lookup(suite):
            if not path.endswith(".py") or _scope(path) != "test":
                continue
            tree = catalog.parse(path)
            if not tree:
                continue
            names = _bindings(tree, catalog.index.module_name(path) or "", path.endswith("/__init__.py"))
            for cls in tree.body:
                if isinstance(cls, ast.ClassDef) and any(
                    _resolve(b, names, catalog.exports) == f"{origin}.{suite}" for b in cls.bases
                ):
                    yield "suite?", f"{path}:{cls.lineno}", f"{cls.name} inherits {suite}", "test_subclass", {}
    yield from factories


def find_contracts(path, symbol, hint, files, paths, lookup):
    """Return the same row triples as focus, with separate machine-readable evidence."""
    scope = dict(scope="static, partial", skipped=0)
    if _scope(path) != "prod":
        return scope, []
    tree = ast.parse("\n".join(files.text(path)))
    local = _Local(tree)
    owners = list(local.owners(symbol))
    # A standalone factory has no owning class. Follow its declared return
    # type through the same import index as a method, without calling it.
    factories = [
        fn
        for fn in tree.body
        if isinstance(fn, _FUNCTION)
        and fn.name == symbol
        and fn.returns
        and any(isinstance(n, ast.Call) and _dotted(n.func) == "resolve_factory" for n in _walk_body(fn))
    ]
    if not owners and not factories:
        return scope, []
    catalog = _Catalog(files, paths)
    catalog.locals[path] = local
    selected = {}
    if len(factories) == 1:
        names = _bindings(tree, catalog.index.module_name(path) or "", path.endswith("/__init__.py"))
        key = _resolve(factories[0].returns, names, catalog.exports)
        if key in catalog.classes and catalog.classes[key].kind:
            selected[key, ""] = (key, (), catalog.required(key))
    for owner, method, via in owners:
        key = f"{catalog.index.module_name(path)}.{owner}"
        if key not in catalog.classes or catalog.classes[key].path != path:
            continue
        for contract, port in catalog.classes.items():
            if not port.kind:
                continue
            required = catalog.required(contract)
            if method and method not in required:
                continue
            if contract == key or catalog.match(key, contract, required):
                selected.setdefault((contract, method), (key, via, required))

    rows = []
    for (contract, method), (owner, via, required) in selected.items():
        port = catalog.classes[contract]
        suffix = "." + method if method else ""
        line = port.methods[method].line if method in port.methods else port.line

        def append(kind, addr, label, basis, **details):
            if (addr, label) in files.relations:
                label += f" · {port.key}"
            files.relations[addr, label] = {"contract": port.key, "basis": basis, **details}
            rows.append((kind, addr, label))

        append("contract", f"{port.path}:{line}", f"{port.kind} {port.name}{suffix}", "declaration")
        matched = {key: basis for key in catalog.classes if (basis := catalog.match(key, contract, required))}
        terms = set()
        # A helper under an operation guard may have a completely different name in a peer.
        start = catalog.classes[owner].name + suffix
        for name, calls in local.reach(start, local.out):
            for value, first, last in local.guards[name]:
                if len(calls) < len(via) and calls == via[: len(calls)] and first <= via[len(calls)] <= last:
                    terms.add(value)
        branches = []
        for key in sorted(matched, key=lambda k: (k != owner, k)):
            cls, basis = catalog.classes[key], matched[key]
            where = f"{cls.path}:{cls.line}"
            label = f"{cls.name}{suffix} · {port.name} · {basis} ({len(required)} methods)"
            details = {}
            if basis == "subclass_signature_mismatch":
                changed = sorted(n for n, m in required.items() if catalog.members[key][n][1].shape != m.shape)
                details["different_methods"] = changed
                label += " · check " + ", ".join(changed)
            if method and method in cls.methods:
                where = f"{cls.path}:{cls.methods[method].line}"
            if key == owner and via:
                label += " · calls@" + ",".join(map(str, via))
            append("implementation" if basis == "subclass" else "implementation?", where, label, basis, **details)
            if method and (terms or hint) and method in cls.methods:
                peer = catalog.local(cls.path)
                for name, calls, value, first, last in peer.branches(cls.name + suffix, terms, hint):
                    addr = _location(cls.path, first, last)
                    label = f"{name} · {value!r} · {cls.name}{suffix}"
                    if calls:
                        label += " · calls@" + ",".join(map(str, calls))
                    branches.append((key == owner, addr, label, "same_literal" if value in terms else "hint_literal"))
        for _, addr, label, basis in sorted(branches):
            append("branch?", addr, label, basis)
        test_terms = {t.casefold() for t in terms} | ({hint} if hint else set())
        for kind, addr, label, basis, details in _related(catalog, lookup, contract, matched, test_terms):
            append(kind, addr, label, basis, **details)
    scope["skipped"] = len(catalog.skipped)
    return scope, rows
