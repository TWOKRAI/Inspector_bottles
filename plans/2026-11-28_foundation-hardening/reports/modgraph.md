# Скрипт графа импортов между модулями фреймворка

Этим скриптом получены числа раздела «Граф импортов по AST» вердикта
`docs/reports/2026-11-28_framework-architecture-verdict.md` (`main` @ `5764e2a7a`): 279 импортов верхнего уровня,
151 отложенный, 18 под `TYPE_CHECKING`; два цикла с учётом отложенных импортов; два ребра core → optional.

Запуск из корня репозитория: сохранить блок ниже в файл `modgraph.py` и выполнить
`PYTHONUTF8=1 python -I modgraph.py .`. Скрипт только читает файлы. Идея В2 в `../ideas.md` — перенести его в
`scripts/` и сделать сторожем в `scripts/validate.py`.

```python
"""Граф импортов между модулями фреймворка по AST (не тесты).

Различает импорт верхнего уровня, отложенный (внутри функции) и под TYPE_CHECKING.
Печатает: fan-in / fan-out, циклы (SCC) по рантайм-рёбрам, рёбра core -> optional.
"""

import ast
import re
import sys
from collections import defaultdict
from pathlib import Path

root = Path(sys.argv[1])
mods_dir = root / "multiprocess_framework" / "modules"
modules = sorted(
    p.name for p in mods_dir.iterdir() if p.is_dir() and (p / "__init__.py").exists() and p.name != "tests"
)
mset = set(modules)

tiers = {}
for line in (root / "multiprocess_framework/docs/MODULE_TIERS.md").read_text(encoding="utf-8").splitlines():
    m = re.match(r"\|\s*`([a-z_]+)`\s*\|\s*(core|optional|frozen)\s*\|", line)
    if m and m.group(1) in mset:
        tiers.setdefault(m.group(1), m.group(2))

edges = defaultdict(lambda: defaultdict(lambda: {"top": 0, "lazy": 0, "tc": 0, "where": []}))


def target(node, pkg_parts):
    """Имя модуля фреймворка, на который указывает импорт, или None."""
    names = []
    if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
    else:
        if node.level:
            base = pkg_parts[: len(pkg_parts) - node.level + 1] if node.level <= len(pkg_parts) else []
            full = ".".join(base + ([node.module] if node.module else []))
            names = [full]
            if not node.module:
                names = [".".join(base + [a.name]) for a in node.names]
        else:
            names = [node.module or ""]
    out = set()
    for n in names:
        m = re.search(r"multiprocess_framework\.modules\.([a-z_]+)", n)
        if m and m.group(1) in mset:
            out.add(m.group(1))
    return out


def walk(tree, src_mod, pkg_parts, rel):
    def visit(node, in_func, in_tc):
        for child in ast.iter_child_nodes(node):
            f, t = in_func, in_tc
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                f = True
            if isinstance(child, ast.If):
                test = ast.unparse(child.test)
                if "TYPE_CHECKING" in test:
                    for sub in child.body:
                        visit_stmt(sub, f, True)
                    for sub in child.orelse:
                        visit_stmt(sub, f, t)
                    continue
            visit_stmt(child, f, t)

    def visit_stmt(child, f, t):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            for dst in target(child, pkg_parts):
                if dst != src_mod:
                    e = edges[src_mod][dst]
                    kind = "tc" if t else ("lazy" if f else "top")
                    e[kind] += 1
                    if len(e["where"]) < 2:
                        e["where"].append(f"{rel}:{child.lineno}:{kind}")
        else:
            visit(child, f or isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)), t)

    visit(tree, False, False)


files = 0
for mod in modules:
    for py in (mods_dir / mod).rglob("*.py"):
        parts = py.relative_to(root).parts
        if "tests" in parts or "__pycache__" in parts:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        files += 1
        pkg = list(parts[:-1])
        walk(tree, mod, pkg, "/".join(parts))

print(f"модулей {len(modules)}, файлов {files}")
tot = {"top": 0, "lazy": 0, "tc": 0}
for s in edges:
    for d in edges[s]:
        for k in tot:
            tot[k] += edges[s][d][k]
print("импортов между модулями:", tot)

runtime = {s: {d for d, e in ds.items() if e["top"] or e["lazy"]} for s, ds in edges.items()}
toponly = {s: {d for d, e in ds.items() if e["top"]} for s, ds in edges.items()}
fan_in = defaultdict(set)
for s, ds in runtime.items():
    for d in ds:
        fan_in[d].add(s)
print("\nмодуль | ярус | входящих | исходящих | нестабильность I=out/(in+out)")
for m in sorted(modules, key=lambda x: -len(fan_in[x])):
    i, o = len(fan_in[m]), len(runtime.get(m, ()))
    inst = o / (i + o) if i + o else 0
    print(f"{m} | {tiers.get(m, '?')} | {i} | {o} | {inst:.2f}")


def sccs(graph):
    index, low, stack, on, res, counter = {}, {}, [], set(), [], [0]

    def strong(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        for w in graph.get(v, ()):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                res.append(sorted(comp))

    for v in modules:
        if v not in index:
            strong(v)
    return res


print("\nциклы по импортам верхнего уровня:", sccs(toponly))
cyc = sccs(runtime)
print("циклы с учётом отложенных импортов:", cyc)
for comp in cyc:
    cs = set(comp)
    for s in comp:
        for d in sorted(runtime.get(s, set()) & cs):
            e = edges[s][d]
            print(f"  {s} -> {d}: top={e['top']} lazy={e['lazy']} {e['where']}")

print("\nрёбра core -> optional (рантайм):")
for s in modules:
    for d in sorted(runtime.get(s, ())):
        if tiers.get(s) == "core" and tiers.get(d) == "optional":
            e = edges[s][d]
            print(f"  {s} -> {d}: top={e['top']} lazy={e['lazy']} {e['where']}")
print("\nрёбра только под TYPE_CHECKING, core -> optional:")
for s in modules:
    for d, e in sorted(edges.get(s, {}).items()):
        if not (e["top"] or e["lazy"]) and e["tc"] and tiers.get(s) == "core" and tiers.get(d) == "optional":
            print(f"  {s} -> {d}: tc={e['tc']} {e['where']}")
```
