"""Виды справочника: `ref <module>` и `index`, файл docs/atlas/INDEX.md (Task 1.6b, ADR-ATL-001 §1-3).

Purpose: `ref` — интерфейсы модуля с сигнатурами, фразами docstring и тестами (AST корневого interfaces.py
    ревизии сборки + SQLite по build_id); `index` — весь проект: «id — purpose», главные интерфейсы и строка `классы:`
    (публичные классы верхнего уровня юнита вне строки интерфейсов; слои framework, services, plugins, tools);
    `index_file` пишет и сверяет docs/atlas/INDEX.md. Вид возвращает список строк; соединение приходит от
    вызывающего, `store.connect` здесь не зовётся.
Public API: INDEX_PATH, index, index_file, ref.
Stability: lite
"""

from __future__ import annotations

import ast
import re
import sqlite3
import sys
from functools import reduce
from pathlib import Path
from typing import Any

from scripts.atlas.adapters.code import _read
from scripts.atlas.adapters.modules import modules_for
from scripts.atlas.adapters.parse import LAYERS
from scripts.atlas import store
from scripts.atlas.build import build, code_fingerprint, registry_key
from scripts.atlas.codemap import DUNDERS, USAGE_UNKNOWN, code_of, dotted, is_test
from scripts.atlas.modules import resolve as module_of
from scripts.atlas.rules import Scan, all_of
from scripts.atlas.scan import MAX_BLOB_BYTES
from scripts.atlas.tree import AtlasError, Tree, read_blobs, resolve
from scripts.atlas.views import purpose

__all__ = ["INDEX_PATH", "index", "index_file", "ref"]

INDEX_PATH = "docs/atlas/INDEX.md"
_HEADER = "# Индекс проекта — собран командой `python -m scripts.atlas index --write`, руками не править"
_NO_DOC = "нет описания"
_SENTENCE = re.compile(r"\.(?:\s|$)")
_MARKDOWN = (
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),
)
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
USAGE_HEADER = (
    "Кто использует (статика: импорты и вызовы по имени; getattr, реестры, patch по строке,"
    " методы объектов и каналы роутера не видны):"
)
CODE_PREFIX = "Код модуля (без tests/ и interfaces.py): "


def _flat(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flat(node.left) + _flat(node.right)
    return [node]


def _chain(parts: list[ast.expr]) -> ast.expr:
    return reduce(lambda a, b: ast.BinOp(a, ast.BitOr(), b), parts)


def _tag(node: ast.expr) -> str | None:
    if isinstance(node, ast.Subscript):
        node = node.value
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


class _Simplify(ast.NodeTransformer):
    """Типы для чтения: Union/Optional -> `A | B`, кавычки форвард-ссылок сняты."""

    def _union(self, node: ast.expr) -> list[ast.expr]:
        if isinstance(node, ast.Subscript) and _tag(node) == "Union":
            elts = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            return [m for e in elts for m in self._union(e)]
        if isinstance(node, ast.Subscript) and _tag(node) == "Optional":
            return [*self._union(node.slice), ast.Constant(None)]
        return _flat(self.visit(node))

    def visit_Subscript(self, node: ast.Subscript) -> ast.expr:
        if _tag(node) in ("Union", "Optional"):
            return _chain(self._union(node))
        return node if _tag(node) == "Literal" else self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> ast.expr:
        node = self.generic_visit(node)
        return _chain(_flat(node)) if isinstance(node.op, ast.BitOr) else node

    def visit_Constant(self, node: ast.Constant) -> ast.expr:
        if not isinstance(node.value, str):
            return node
        try:
            return self.visit(ast.parse(node.value.strip(), mode="eval").body)
        except SyntaxError:
            return ast.Name(id=node.value)


def _ann(node: ast.expr) -> str:
    return ast.unparse(_Simplify().visit(node))


def _param(arg: ast.arg, default: ast.expr | None) -> str:
    text = arg.arg if arg.annotation is None else f"{arg.arg}: {_ann(arg.annotation)}"
    if default is None:
        return text
    return f"{text}{'=' if arg.annotation is None else ' = '}{ast.unparse(default)}"


def _sig(fn: ast.FunctionDef | ast.AsyncFunctionDef, drop_first: bool) -> str:
    a = fn.args
    pos = [*a.posonlyargs, *a.args]
    items = list(zip(pos, [None] * (len(pos) - len(a.defaults)) + list(a.defaults)))
    fixed = len(a.posonlyargs)
    if drop_first and items:
        items, fixed = items[1:], max(fixed - 1, 0)
    parts = [_param(x, d) for x, d in items]
    if fixed:
        parts.insert(fixed, "/")
    if a.vararg:
        parts.append("*" + _param(a.vararg, None))
    elif a.kwonlyargs:
        parts.append("*")
    parts += [_param(x, d) for x, d in zip(a.kwonlyargs, a.kw_defaults)]
    if a.kwarg:
        parts.append("**" + _param(a.kwarg, None))
    marks = {_tag(d) for d in fn.decorator_list}
    ret = f" -> {_ann(fn.returns)}" if fn.returns is not None else ""
    if "property" in marks:
        return f"{fn.name}{ret}"
    return f"{'async ' if isinstance(fn, ast.AsyncFunctionDef) else ''}{fn.name}({', '.join(parts)}){ret}"


def _plain(text: str) -> str:
    for pattern, sub in _MARKDOWN:
        text = pattern.sub(sub, text)
    return text


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _phrase(node: ast.AST) -> str:
    """Первая фраза docstring (DESIGN п. 4)."""
    doc = ast.get_docstring(node)  # type: ignore[arg-type]
    if not doc:
        return _NO_DOC
    lines = [x.strip() for x in doc.split("\n")]
    para = " ".join(lines[: lines.index("")] if "" in lines else lines)
    cut = _SENTENCE.search(para)
    text = _plain(para[: cut.start()] if cut else para).strip()
    return _cut(text, 120) if text else _NO_DOC


def _pre_post(fn: ast.AST) -> str | None:
    """Строка `Pre: … / Post: …` по маркерам docstring (DESIGN п. 5); None — маркеров нет."""
    lines = [x.strip() for x in (ast.get_docstring(fn) or "").split("\n")]  # type: ignore[arg-type]
    found: list[str] = []
    for marker in ("Pre:", "Post:"):
        for i, line in enumerate(lines):
            if line.startswith(marker):
                text = line[len(marker) :].strip()
                nxt = next((x for x in lines[i + 1 :] if x), "")
                text = text or ("" if nxt.startswith(("Pre:", "Post:")) else nxt)
                text = _cut(_plain(re.sub(r"^[-*]\s+", "", text)).strip(), 100)
                if text:
                    found.append(f"{marker} {text}")
                break
    return " / ".join(found) or None


def _scan(raw: bytes | None) -> tuple[dict[str, tuple[str, ast.AST]], dict[str, int]]:
    """Имя верхнего уровня interfaces.py -> (вид, оператор); строка элемента `__all__` у имени."""
    text = (raw or b"").decode("utf-8", "replace").removeprefix("\ufeff")
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError):
        raise AtlasError("atlas: interfaces.py is not valid Python") from None
    defs: dict[str, tuple[str, ast.AST]] = {}
    listed: dict[str, int] = {}
    for node in body:
        if isinstance(node, ast.ClassDef):
            defs[node.name] = ("class", node)
        elif isinstance(node, _FUNCS):
            defs[node.name] = ("func", node)
        elif isinstance(node, ast.ImportFrom):
            defs.update({a.asname or a.name: ("from", node) for a in node.names})
        elif isinstance(node, ast.Import):
            defs.update({a.asname or a.name.partition(".")[0]: ("other", node) for a in node.names})
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id == "__all__" and isinstance(node.value, ast.List | ast.Tuple):
                    listed = {e.value: e.lineno for e in reversed(node.value.elts) if isinstance(e, ast.Constant)}
                elif isinstance(t, ast.Name):
                    defs[t.id] = ("other", node)
    return defs, listed


def _methods(cls: ast.AST, dunders: bool = True) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Публичные методы и значимые dunder (DESIGN п. 4) в порядке исходника."""
    body = cls.body  # type: ignore[attr-defined]
    return [
        m for m in body if isinstance(m, _FUNCS) and (not m.name.startswith("_") or (dunders and m.name in DUNDERS))
    ]


def _member_lines(cls: ast.AST, indent: str, cap: int | None = None) -> list[str]:
    lines: list[str] = []
    methods = _methods(cls)
    for m in methods[:cap]:
        static = "staticmethod" in {_tag(d) for d in m.decorator_list}
        lines += [f"{indent}{_sig(m, not static)}  :{m.lineno}", f"{indent}  {_phrase(m)}"]
        if (extra := _pre_post(m)) is not None:
            lines.append(f"{indent}  {extra}")
    return lines + ([f"{indent}… ещё {len(methods) - cap}"] if cap is not None and len(methods) > cap else [])


def _code_symbols(root: Path, sha: str, paths: list[str]) -> list[tuple[str, list[ast.AST]]]:
    """Файлы с публичными классами и функциями (при `__all__` — перечисленные); битые файлы пропускаются."""
    found = []
    for path, raw in _read(root, sha, paths).items():
        try:
            tree = ast.parse((raw or b"").decode("utf-8", "replace").removeprefix("\ufeff"))
        except (SyntaxError, ValueError):
            continue
        listed = all_of(tree)
        nodes = [
            n
            for n in tree.body
            if isinstance(n, (ast.ClassDef, *_FUNCS))
            and not n.name.startswith("_")
            and (listed is None or n.name in listed)
        ]
        if nodes:
            found.append((path, nodes))
    return found


def _code_node(node: ast.AST) -> list[str]:
    """Класс (с базами и методами на отступе 4, не более 12) или функция «Кода модуля»."""
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        head = f"  {node.name}{f'({bases})' if bases else ''} — {_phrase(node)} — :{node.lineno}"
        return [head, *_member_lines(node, "    ", 12)]
    return [f"  {_sig(node, False)} — {_phrase(node)} — :{node.lineno}"]  # type: ignore[arg-type]


def _cap(lines: list[str], limit: int, module: str) -> list[str]:
    if len(lines) <= limit:
        return lines
    return [*lines[: limit - 1], f"… ещё {len(lines) - limit + 1} строк, сузить: ref {module} --symbol ИМЯ"]


def _usage_lines(module: str, use: dict[str, dict] | None, names: list[str]) -> list[str]:
    """Раздел «Кто использует» по символам `names` (по возрастанию имени); None — исходники не разбираются."""
    if use is None:
        return [USAGE_UNKNOWN]
    lines, unused = [USAGE_HEADER], []
    for name in names:
        item = use.get(name)
        if item is None:
            unused.append(name)
            continue
        rows, tests = item["rows"], item["tests"]
        lines.append(
            f"{name} — вне модуля {len(rows)}, тестов {sum(c for *_, c in tests)}, файлов {len({r[0] for r in rows})}"
        )
        lines += [f"  {p}:{n}  {kind}" for p, n, kind in rows[:5]] + (
            [f"  … ещё {len(rows) - 5}"] if len(rows) > 5 else []
        )
        if tests:
            lines += ["  тесты:", *(f"    {p}:{n}  импорт, тестов {c}" for p, n, c in tests[:3])]
            lines += [f"    … ещё {len(tests) - 3}"] if len(tests) > 3 else []
    if unused:
        lines.append(
            "без использований вне модуля: "
            + ", ".join(unused[:20])
            + (f", … ещё {len(unused) - 20}" if len(unused) > 20 else "")
        )
    return _cap(lines, 120, module)


def ref(
    con: sqlite3.Connection, root: Path, ref: str, main_ref: str, module: str, symbol: str | None = None
) -> list[str]:
    """Справочник модуля: интерфейсы (вид, члены, реализации), «Код модуля», «Кто использует»; `symbol` сужает всё."""
    sha = resolve(root, ref)
    key = (
        sha,
        main_ref,
        registry_key(root, main_ref, sha),
        code_fingerprint(),
        "ref",
        f"{module}\0{'' if symbol is None else '=' + symbol}",
    )
    if (hit := store.get_view(con, *key)) is not None:
        return hit
    tree = Tree(root, sha)
    rows = modules_for(tree)
    if all(r["id"] != module for r in rows):
        raise AtlasError("atlas: module not found")
    bid = build(con, root, sha, main_ref)
    prefix = f"{module}:"
    found = con.execute(
        "SELECT id, path FROM nodes WHERE build_id = ? AND kind = 'interface' AND substr(id, 1, ?) = ?",
        (bid, len(prefix), prefix),
    ).fetchall()
    path = min((p for _, p in found), default=None)
    names = sorted(i[len(prefix) :] for i, _ in found)
    defs, listed = _scan(_read(root, sha, [path])[path]) if path else ({}, {})
    own = [
        f for f in tree.files() if f.endswith(".py") and not is_test(f) and module_of(f, rows) == module and f != path
    ]
    code_files = _code_symbols(root, sha, own)
    code: dict[str, tuple[str, ast.AST]] = {}
    for p, nodes in code_files:
        for n in nodes:
            code.setdefault(n.name, (p, n))  # type: ignore[attr-defined]  # первое по пути определение побеждает
    if symbol is not None and symbol not in {*names, *code}:
        raise AtlasError("atlas: symbol not found")
    shown = [symbol] if symbol else sorted({*names, *code})
    cm = code_of(tree, rows)
    iface = dotted(path) if path else ""
    where: dict[str, Any] = {n: dotted(p) for n, (p, _) in code.items() if n not in names}
    for n in names:  # цепочка реэкспорта идёт от модуля определения; interfaces.py входит в неё как реэкспортёр
        where[n] = (cm.defined_in(iface, n), iface)
    use = cm.usage(module, {n: where[n] for n in shown})
    wide = bool(names) and symbol in (None, *names)  # реализации нужны только интерфейсам
    users = cm.module_users(module) if wide else []
    scan = Scan.of_module(cm, module, users) if wide else None
    impls = scan.implementations(module) if scan else {}
    lines = (
        [f"Справочник модуля {module} — символ {symbol}"]
        if symbol
        else [
            f"Справочник модуля {module} — {path}, интерфейсов {len(names)}"
            if path
            else f"Справочник модуля {module} — интерфейсов 0"
        ]
    )
    for name in [n for n in names if symbol in (None, n)]:
        kind, node = defs.get(name, ("none", None))
        label, text, line = name, _NO_DOC, listed.get(name, 1)
        if node is not None:
            line = node.lineno  # type: ignore[attr-defined]
        if kind == "func":
            label, text = _sig(node, False), _phrase(node)  # type: ignore[arg-type]
        elif kind == "class":
            text = _phrase(node)  # type: ignore[arg-type]
        elif kind == "from":
            text = f"реэкспорт из {'.' * node.level}{node.module or ''}"  # type: ignore[attr-defined]
        tests = (use or {}).get(name, {"tests": []})["tests"]
        total = sum(c for *_, c in tests)
        example = min((p for p, _, c in tests if c), default=None)
        lines.append(f"{label} — {text} — {path}:{line} — тестов {total}" + (f", пример {example}" if total else ""))
        if kind != "class":
            continue
        desc = cm.describe(path, name)
        lines += ["  вид: " + (desc[0] if desc else "не определён"), *_member_lines(node, "  ")]  # type: ignore[arg-type]
        lines += [
            f"  унаследованные абстрактные от {b} ({len(ns)}): {', '.join(ns)}" for b, ns in (desc[1] if desc else [])
        ]
        items = impls.get(name, [])
        lines.append(f"  реализации ({len(items)}):" if items else "  реализации (0): нет")
        lines += [f"    {c} — {k} — {p}:{n}" for c, p, n, k in items[:8]]
        lines += [f"    … ещё {len(items) - 8}"] if len(items) > 8 else []
    if symbol is None:
        block = [line for p, nodes in code_files for line in [p, *(x for n in nodes for x in _code_node(n))]]
        classes = sum(isinstance(n, ast.ClassDef) for _, nodes in code_files for n in nodes)
        total = sum(len(nodes) for _, nodes in code_files)
        head = f"{CODE_PREFIX}файлов {len(code_files)}, классов {classes}, функций {total - classes}"
        lines += _cap([head, *block], 150, module)
    elif symbol not in names:
        lines += [code[symbol][0], *_code_node(code[symbol][1])]
    lines += _usage_lines(module, use, shown)
    if USAGE_UNKNOWN not in lines:  # «не определено» — сбой разбора, не результат: не кэшируем
        if key[2] == registry_key(root, main_ref, sha):
            store.put_view(con, *key, lines)
    return lines


_CLASS_LAYERS = LAYERS | {"tools"}  # белый список слоёв строки `классы:`; `tools` без FILE_NOT_PARSED


def _public_classes(tree: Tree, modules: list[dict[str, Any]]) -> dict[str, set[str]]:
    """{id юнита: имена публичных классов верхнего уровня} нетестовых .py слоёв `_CLASS_LAYERS`.

    Файл принадлежит самому длинному `paths` (`module_of`). Нечитаемый, не utf-8, больше MAX_BLOB_BYTES или не
    разбираемый файл молча пропускается (образец — adapters/parse.py): `index` из-за него не падает.
    """
    layer_of = {r["id"]: r["layer"] for r in modules}
    near = tuple(e for r in modules if r["layer"] in _CLASS_LAYERS for e in r["paths"])
    owner: dict[str, str] = {}
    for path in sorted(tree.oids()):
        if path.endswith(".py") and "\n" not in path and path.startswith(near) and not is_test(path):
            unit = module_of(path, modules)
            if layer_of.get(unit) in _CLASS_LAYERS:
                owner[path] = unit
    found: dict[str, set[str]] = {}
    for path, blob in read_blobs(tree.root, tree.ref, list(owner), strict=False).items():
        if blob is None or len(blob) > MAX_BLOB_BYTES:
            continue
        try:
            body = ast.parse(blob.decode("utf-8").removeprefix("\ufeff")).body
        except Exception:  # noqa: BLE001 — один сбойный файл не роняет index
            continue
        names = {n.name for n in body if isinstance(n, ast.ClassDef) and not n.name.startswith("_")}
        if names:
            found.setdefault(owner[path], set()).update(names)
    return found


def index(con: sqlite3.Connection, root: Path, ref: str, main_ref: str) -> list[str]:
    """Весь проект: «id — purpose» в порядке modules.yaml, до 5 главных интерфейсов и строка `классы:` юнита."""
    sha = resolve(root, ref)
    tree = Tree(root, sha)
    modules = modules_for(tree)
    classes = _public_classes(tree, modules)
    bid = build(con, root, sha, main_ref)
    found: dict[str, list[str]] = {}
    paths: dict[str, str] = {}
    for node_id, path in con.execute("SELECT id, path FROM nodes WHERE build_id = ? AND kind = 'interface'", (bid,)):
        module, _, name = node_id.rpartition(":")
        found.setdefault(module, []).append(name)
        paths[module] = path
    blobs = _read(root, sha, sorted(set(paths.values())))
    scanned = {p: _scan(raw)[0] for p, raw in blobs.items()}
    lines = [_HEADER]
    for row in modules:
        lines.append(f"{row['id']} — {purpose(row)}")
        names = found.get(row["id"])
        printed: set[str] = set()
        if names:
            defs = scanned[paths[row["id"]]]
            sized = sorted(
                ((len(_methods(defs[n][1], False)) if defs.get(n, ("",))[0] == "class" else 0, n) for n in names),
                key=lambda t: (-t[0], t[1]),
            )
            shown = [f"{n} ({k})" if defs.get(n, ("",))[0] == "class" else n for k, n in sized[:5]]
            more = f", … ещё {len(sized) - 5}" if len(sized) > 5 else ""
            lines.append("  " + ", ".join(shown) + more)
            printed = {n for _, n in sized[:5]}
        rest = sorted(classes.get(row["id"], set()) - printed)
        if rest:
            lines.append("  классы: " + ", ".join(rest))
    return lines


def index_file(root: Path, lines: list[str], write: bool) -> int:
    """`index --write` пишет файл от корня репозитория; `--check` сверяет байты, файл не трогает. Код выхода."""
    data = ("\n".join(lines) + "\n").encode("utf-8")
    file = root / INDEX_PATH
    if write:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        print(f"atlas index: {INDEX_PATH}, {len(lines)} строк")
        return 0
    try:
        fresh = file.read_bytes() == data
    except OSError:
        fresh = False
    if not fresh:
        print("atlas index: INDEX.md отстал — запусти atlas index --write", file=sys.stderr)
        return 1
    print(f"atlas index: {INDEX_PATH} свежий, {len(lines)} строк")
    return 0
