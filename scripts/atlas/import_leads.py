"""Static import sites reachable from test files, limited to two steps."""

from __future__ import annotations

import ast
from collections import defaultdict
from hashlib import sha256

from scripts.atlas.scan import ImportIndex, collect_imports
from scripts.atlas.tree import AtlasError


def imports(index, path, tree):
    """Keep one site per destination, preferring unconditional top-level imports."""
    sites = {}
    for record in collect_imports(tree):
        if record.kind == "tc":
            continue
        for target, _ in index.resolve(path, record).targets:
            if target == path:
                continue
            rank = (record.guarded, record.kind != "hard", record.line)
            if target not in sites or rank < sites[target][0]:
                sites[target] = rank, [target, record.line, record.kind, record.guarded]
    return [site for _, site in sites.values()]


def intermediate_imports(root, search, test_imports, previous):
    """Reuse only when the importer bytes and the complete import namespace still match."""
    index = None
    entries = {}
    gaps = []
    for path in sorted(test_imports):
        stamp = search.changes[path]
        old = previous.get(path)
        if old is not None and old["digest"] == stamp:
            entries[path] = old
            continue
        file = root / path
        if not path.isprintable() or ":" in path or file.resolve() != file or file.stat().st_size > 4_000_000:
            gaps.append(dict(path=path, reason="unavailable"))
            continue
        raw = file.read_bytes()
        if sha256(raw).hexdigest() != stamp:
            raise AtlasError("atlas: input changed while indexing imports, rebuild workspace")
        if index is None:
            index = ImportIndex(search.import_paths)
        try:
            tree = ast.parse(raw.decode("utf-8-sig"), filename=path)
            edges = imports(index, path, tree)
        except (UnicodeError, SyntaxError, ValueError, RecursionError) as exc:
            gaps.append(dict(path=path, reason=type(exc).__name__))
            continue
        entries[path] = dict(digest=stamp, edges=edges)
    return entries, gaps


def indirect_tests(catalog, selected, direct):
    """Prefer a direct import. Otherwise preserve one witness per distinct intermediate."""
    routes = defaultdict(list)
    for wrapper, entry in catalog["intermediate_imports"].items():
        for target, line, kind, guarded in entry["edges"]:
            if target not in selected:
                continue
            for test, first_line, first_kind, first_guarded in catalog["test_imports"][wrapper]:
                if test == target or (target, test) in direct:
                    continue
                routes[target, test].append(
                    dict(
                        basis="indirect_import",
                        target=target,
                        path=test,
                        source=f"{test}:{first_line}",
                        import_kind=first_kind,
                        guarded=first_guarded,
                        via=dict(path=wrapper, source=f"{wrapper}:{line}", import_kind=kind, guarded=guarded),
                    )
                )

    def priority(row):
        via = row["via"]
        return row["guarded"] or via["guarded"], "lazy" in (row["import_kind"], via["import_kind"]), via["path"]

    for pair in sorted(routes):
        paths = sorted(routes[pair], key=priority)
        for i, row in enumerate(paths, 1):
            yield dict(row, kind="test?" if i == 1 else "also_via", via_count=len(paths), via_index=i)
