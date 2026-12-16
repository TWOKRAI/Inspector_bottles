"""Static impact of a pair of immutable trees. Never replaces the full test suite.

Purpose: explain why a test file is worth checking, including callers of removed APIs.
Public API: impact, render_brief.
Stability: lite
"""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
from pathlib import Path

from scripts.atlas.adapters.modules import modules_for
from scripts.atlas.links import _scope, filter_trace_calls
from scripts.atlas.modules import norm_path, resolve as module_of
from scripts.atlas.passport import _Ctx
from scripts.atlas.trace import _worktree
from scripts.atlas.tree import AtlasError, Tree, git_z, resolve

__all__ = ["impact", "render_brief"]


def _diff(before: Tree, after: Tree) -> list[dict]:
    tokens = iter(git_z(before.root, "diff", "-M", "--no-ext-diff", "--name-status", "-z", before.ref, after.ref, "--"))
    changes = []
    for code in tokens:
        path = next(tokens)
        new = next(tokens) if code.startswith("R") else path
        changes.append({"status": code, "before": None if code == "A" else path, "after": None if code == "D" else new})
    return changes


def _test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _structure(blob: bytes) -> tuple[str, dict[str, list]]:
    tree = ast.parse(blob)
    defs = defaultdict(list)

    def visit(node: ast.AST, prefix: str = "") -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + node.name
            defs[name].append((node.lineno, ast.dump(node)))
            prefix = name + "."
        for child in ast.iter_child_nodes(node):
            visit(child, prefix)

    visit(tree)
    return ast.dump(tree), defs


def changed_definitions(defs, other):
    """Compare bodies by qualified name, ignoring line shifts and formatting."""
    for name, items in sorted(defs.items()):
        if [d for _, d in items] != [d for _, d in other.get(name, ())]:
            yield name, items


def _targets(changes: list[dict], trees: dict[str, Tree], gaps: Counter) -> tuple[dict[str, set[str]], list[dict]]:
    targets = {side: set() for side in trees}
    blobs = {}
    module_rows = {}
    for side, tree in trees.items():
        paths = {c[side] for c in changes if c[side] and c[side].endswith(".py")}
        blobs[side] = tree.read_many(sorted(paths.intersection(tree.oids())))
        try:
            module_rows[side] = modules_for(tree)
        except AtlasError:
            gaps["module_registry_unavailable"] += 1
            module_rows[side] = []
    for change in changes:
        symbols, parsed, modules = {}, {}, {}
        change.update(symbols=symbols, modules=modules)
        for side in trees:
            path = change[side]
            if not path:
                continue
            if not path.endswith(".py"):
                gaps["non_python_change"] += 1
                if path.endswith((".yaml", ".yml", ".ini", ".toml", ".cfg", ".json")):
                    gaps["configuration_change"] += 1
                continue
            modules[side] = module_of(path, module_rows[side])
            targets[side].add(path)
            if path.rsplit("/", 1)[-1] == "conftest.py":
                gaps["shared_test_fixture"] += 1
            blob = blobs[side].get(path)
            if blob is None:
                gaps["not_regular_python"] += 1
                continue
            try:
                parsed[side] = _structure(blob)
            except (SyntaxError, ValueError, UnicodeError, RecursionError):
                gaps["parse_error"] += 1
        if len(parsed) == 2 and change["before"] == change["after"] and parsed["before"][0] == parsed["after"][0]:
            change["ast_equal"] = True
            for side in trees:
                targets[side].discard(change[side])
            gaps["same_ast"] += 1
            continue
        for side, (_, defs) in parsed.items():
            other = parsed.get("before" if side == "after" else "after", (None, {}))[1]
            symbols[side] = []
            for name, items in changed_definitions(defs, other if change["before"] == change["after"] else {}):
                if len(items) > 1:
                    gaps["ambiguous_definition"] += 1
                symbols[side].extend({"name": name, "line": line} for line, _ in items)
    return targets, module_rows["after"]


def _edges(tree: Tree, paths: set[str], roots: tuple[str, ...], exclude: bool, gaps: Counter):
    """Filter the same records as trace before exposing any static relationship."""
    if not paths:
        return
    existing = tuple(p for p in roots if p == "." or any(f.startswith(p + "/") for f in tree.oids()))
    if existing != roots:
        gaps["import_root_absent"] += 1
    if not existing:
        return
    ctx = _Ctx.open(tree.root, tree.ref, (), import_roots=existing)
    if ctx._namespace_limits:
        gaps["namespace_limits"] += len(ctx._namespace_limits)
    sources = {p for p in ctx.facts if _scope(p) != "test"} if exclude else None
    gaps["unparsed_sources"] += sum(bool(f.error or f.v2_error) for f in ctx.facts.values())
    pending = []
    test_edges = []
    for edge in ctx.links.trace_edges(ctx.import_index, sources=sources):
        if edge["kind"] == "gap":
            candidates = edge.get("candidates") or (edge.get("candidate", ""),)
            if edge["site"]["path"] in paths or any(c.partition("::")[0] in paths for c in candidates):
                gaps[edge["reason"]] += 1
            continue
        through = [edge.get("via"), *edge.get("via_chain", ())]
        if package := edge.get("_package_binding"):
            through.append(package[0])
        target = edge["target"].partition("::")[0]
        if target in paths or paths.intersection(through):
            pending.append(edge)
        elif _test_file(edge["site"]["path"]):
            test_edges.append(edge)
    cache = {}
    consumers = {}
    for edge in filter_trace_calls(pending, tree, cache=cache):
        if edge["kind"] == "gap":
            gaps[edge["reason"]] += 1
            continue
        site = edge["site"]
        path = site["path"]
        via = edge.get("via_chain") or ([edge["via"]] if edge.get("via") else [])
        if package := edge.get("_package_binding"):
            via = [*via, package[0]]
        target = edge["target"].partition("::")[0]
        for changed in sorted(paths.intersection([target, *via])):
            if path == changed:
                continue
            reason = {
                "sha": tree.ref,
                "changed": changed,
                "source": edge["source"],
                "site": site,
                "target": edge["target"],
                "kind": edge["kind"],
                "via": via,
                "guarded": bool(edge.get("guarded")),
                "scope": "file" if changed == target else "facade",
            }
            consumers.setdefault(path, reason)
            yield reason
    # A test may import a wrapper or even a stand from another test file.
    # Preserve both file-level steps without claiming an observed runtime call.
    related = [e for e in test_edges if e["target"].partition("::")[0] in consumers]
    for edge in filter_trace_calls(related, tree, cache=cache):
        if edge["kind"] == "gap":
            gaps[edge["reason"]] += 1
            continue
        step = consumers[edge["target"].partition("::")[0]]
        if edge["site"]["path"] == step["changed"]:
            continue
        yield {
            "sha": tree.ref,
            "changed": step["changed"],
            "source": edge["source"],
            "site": edge["site"],
            "target": edge["target"],
            "kind": edge["kind"],
            "via": edge.get("via_chain") or ([edge["via"]] if edge.get("via") else []),
            "guarded": bool(edge.get("guarded")),
            "scope": "indirect_file",
            "through": step,
        }


def impact(
    root: Path, base: str, ref: str, *, import_roots: tuple[str, ...] = (".",), exclude_tests: bool = False
) -> dict:
    """Candidate tests, direct consumers and gaps. All addresses belong to an explicit side of the diff."""
    root = Path(root).resolve()
    if not base or not ref or not import_roots:
        raise AtlasError("atlas impact: two refs and at least one import root are required")
    roots = tuple(dict.fromkeys(norm_path(p, root) for p in import_roots))
    before = Tree(root, resolve(root, base))
    after = Tree(root, resolve(root, ref))
    trees = {"before": before, "after": after}
    changes = _diff(before, after)
    gaps = Counter()
    targets, rows = _targets(changes, trees, gaps)
    current = after.oids()
    renames = {c["before"]: c["after"] for c in changes if c["status"].startswith("R")}
    tests = defaultdict(list)
    consumers = []
    retired = set()
    if exclude_tests:
        gaps["tests_excluded"] += 1
        targets = {side: {p for p in paths if _scope(p) != "test"} for side, paths in targets.items()}
    for side, tree in trees.items():
        for path in sorted(targets[side]):
            if _test_file(path):
                if side == "after" and path in current:
                    tests[path].append({"kind": "changed_test", "changed": path, "sha": tree.ref})
                elif side == "before" and renames.get(path, path) not in current:
                    retired.add(path)
        # One representative per file, changed path and kind on each revision.
        seen = set()
        for edge in _edges(tree, targets[side], roots, exclude_tests, gaps):
            path = edge["site"]["path"]
            key = path, edge["changed"], edge["kind"], edge["scope"]
            if key in seen:
                continue
            seen.add(key)
            if _test_file(path):
                new = renames.get(path, path) if side == "before" else path
                if new in current and _test_file(new):
                    tests[new].append(edge)
                else:
                    retired.add(path)
            else:
                consumers.append(edge)
    if retired:
        gaps["retired_tests"] += len(retired)
    if any(targets.values()):
        gaps["dynamic_dispatch_not_covered"] += 1
    modules = {m for c in changes for m in c["modules"].values() if m != "other"}
    candidates = []
    for path, reasons in tests.items():
        module = module_of(path, rows)
        priority = 0 if any(r["kind"] == "changed_test" for r in reasons) else 1
        indirect = all("through" in r for r in reasons)
        candidates.append((priority, module not in modules, indirect, path, module))
    relevant = {c[side] for c in changes for side in trees if c[side]}
    relevant.update(edge["site"]["path"] for edge in consumers)
    stale, worktree = _worktree(root, after.ref, relevant.union(tests))
    return {
        "schema": 1,
        "base": before.ref,
        "ref": after.ref,
        "import_roots": list(roots),
        "changes": changes,
        "consumers": consumers,
        "tests": [{"path": p, "module": m, "reasons": tests[p]} for _, _, _, p, m in sorted(candidates)],
        "retired_tests": sorted(retired),
        "coverage": {
            "static": "direct_files_and_one_intermediate",
            "runs": "no_data",
            "boundary_rules": "not_evaluated",
            "tests_excluded": exclude_tests,
            "complete": False,
        },
        "gaps": dict(sorted((+gaps).items())),
        "fallback": "full_ci",
        "stale": stale,
        "worktree": worktree,
    }


def render_brief(answer: dict) -> str:
    lines = [f"{answer['base'][:12]} → {answer['ref'][:12]} · {len(answer['changes'])} changes"]
    for change in answer["changes"][:10]:
        path = change["after"] or change["before"]
        note = " (same AST)" if change.get("ast_equal") else ""
        lines.append(f"{change['status']} {path}{note}")
    for test in answer["tests"][:15]:
        reason = test["reasons"][0]
        site = reason.get("site")
        via = f" at {site['path']}:{site['line']}" if site else ""
        if step := reason.get("through"):
            via += f" via {step['site']['path']}:{step['site']['line']}"
        lines.append(f"{test['path']} ← {reason['kind']} {reason['changed']}{via} @{reason['sha'][:12]}")
    count = len({c["site"]["path"] for c in answer["consumers"]})
    lines.append(f"{len(answer['tests'])} candidates · {count} direct consumer files · full list in JSON")
    lines.append("gaps: " + (", ".join(answer["gaps"]) or "none detected"))
    lines.append("partial static evidence · runs: no data · boundary rules: not evaluated · keep full CI")
    if answer["stale"]:
        lines.append("stale: " + ", ".join(answer["stale"][:5]))
    return "\n".join(lines)
