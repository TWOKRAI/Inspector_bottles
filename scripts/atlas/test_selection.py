"""Rank reported pytest cases for current files. No tests run during selection."""

from __future__ import annotations

import ast
from collections import Counter

from scripts.atlas.focus import _Sources
from scripts.atlas.line_evidence import line_roles
from scripts.atlas.reading import _definitions, version_for
from scripts.atlas.tree import AtlasError
from scripts.atlas.workspace import _test_evidence

__test__ = False
_ORDER = ("changed_body", "body", "file_lines")


def _bodies(files, path, stamp):
    """Reuse the same line roles as symbol context, including ambiguous headers."""
    try:
        lines = files.text(path)
        if files.versions[path] != version_for(files.root, files.head, path, stamp):
            raise AtlasError("atlas context: input changed during test selection")
        bodies = {}
        for name, node in _definitions(ast.parse("\n".join(lines))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for number, role in line_roles(node, lines).items():
                    if role == "function_body":
                        bodies[number] = (name, node.lineno)
        return bodies
    except (UnicodeError, SyntaxError, RecursionError, ValueError):
        return None


def select_cases(root, args, catalog, search, selected, groups, head):
    paths = {p for p in selected & search.import_paths if p.isprintable() and ":" not in p}
    changed = {
        (r["path"], r["name"], int(r["source"].rsplit(":", 1)[1]))
        for r in groups["symbol"]
        if args.changed and not r["ambiguous"]
    }
    sources = {}
    files = _Sources(root, head)

    def best(case):
        locations = case.get("lines", {})
        choice = None
        touched = 0
        definitions = set()
        for path in sorted(paths.intersection(locations)):
            if not locations[path]:
                continue
            touched += 1
            if path not in sources:
                sources[path] = _bodies(files, path, search.changes[path])
            bodies = sources[path] or {}
            for n in locations[path]:
                name, first = bodies.get(n, (None, None))
                if name:
                    definitions.add((path, name, first))
                rank = 0 if (path, name, first) in changed else 1 if name else 2
                if choice is None or rank < choice[0]:
                    choice = rank, path, n, name
        if choice:
            rank, path, n, name = choice
            address = f"{path}:{n}"
            return dict(
                basis=_ORDER[rank],
                target=path,
                name=name,
                target_source=address,
                target_read=files.address(address) if path in files.versions else None,
                files_hit=touched,
                bodies_hit=len(definitions),
            )
        return None

    summary, links = _test_evidence(root, args.project, args.runs, catalog, select=best)
    rows = groups["rerun"]
    for link in links.values():
        for hit in link["cases"]:
            rows.append(dict(kind="rerun?", path=link["path"], source=f"{link['path']}:{link['line']}", **hit))
    rows.sort(key=lambda r: (_ORDER.index(r["basis"]), r["result"] != "failed", r["nodeid"], r["run"]))
    summary["selection"] = Counter(r["basis"] for r in rows)
    summary["unique_nodeids"] = len({r["nodeid"] for r in rows})
    summary["unlinked_cases"] = sum(s.get("intersections", 0) for s in summary["sessions"]) - len(rows)
    summary["unparsed_targets"] = sum(value is None for value in sources.values())
    return summary
