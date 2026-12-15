"""Bounded static neighbourhoods for agents. Endpoints inherit the snapshot, never the worktree.

Purpose: present the same evidence in both traversal directions, with explicit gaps.
Public API: trace.
Stability: lite
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

from scripts.atlas.links import _scope, filter_trace_calls
from scripts.atlas.modules import norm_path, resolve as module_of
from scripts.atlas.passport import _Ctx
from scripts.atlas.scan import SCANNER, ImportIndex
from scripts.atlas.tree import AtlasError, Tree, git_z, resolve

__all__ = ["trace", "render_brief"]

_ORDER = {"call": 0, "wire": 1, "import": 2, "reexport": 3}
_YAML = (".yaml", ".yml")


@dataclass
class _Selection:
    """Only expand containers at the first step. Later hops require the exact same endpoint."""

    ids: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)
    candidates: list[dict] = field(default_factory=list)
    gaps: list[dict] = field(default_factory=list)

    def matches(self, ident: str) -> bool:
        return ident in self.ids or (bool(self.files) and ident.partition("::")[0] in self.files)

    def python(self, ctx: _Ctx, target: str) -> None:
        path, sep, qualname = target.partition("::")
        if not sep and path in ctx.facts:
            self.files.add(path)
            self.paths.add(path)
            return
        if not sep and (row := next((r for r in ctx.rows() if r["id"] == target), None)):
            prefixes = tuple(p for p in row["paths"] if p.endswith("/"))
            own = {
                p
                for p in ctx.facts
                if (p in row["paths"] or p.startswith(prefixes)) and module_of(p, ctx.rows()) == target
            }
            self.files.update(own)
            self.paths.update(own)
            self.paths.add("modules.yaml")
            if not own:
                self.gaps.append({"reason": "no_python_files", "module": target})
            return
        matches = [
            {"id": f"{p}::{d.qualname}", "path": p, "line": d.line}
            for p in ([path] if sep else ctx.facts)
            for d in ctx.defs(p)
            if (d.qualname == qualname if sep else d.qualname == target or d.qualname.rsplit(".", 1)[-1] == target)
        ]
        if not matches:
            if path in ctx.facts and (ctx.facts[path].error or ctx.facts[path].v2_error):
                self.paths.add(path)
                return
            raise AtlasError(f"atlas: target not found: {target}")
        if len(matches) > 1:
            self.candidates.extend(matches)
            return
        self.ids.add(matches[0]["id"])
        self.paths.add(matches[0]["path"])


def _node(ctx: _Ctx, ident: str) -> dict:
    path, sep, name = ident.partition("::")
    if not sep:
        return {"path": path, "line": 1, "kind": "file"}
    defs = [d for d in ctx.defs(path) if d.qualname == name]
    if len(defs) != 1:
        return {"path": path, "line": None, "kind": "unresolved"}
    d = defs[0]
    node = {"path": path, "line": d.line, "kind": d.kind}
    if d.kind != "class":
        # Signature belongs to the definition. It says nothing about a particular call's actual values.
        node["signature"] = d.signature[:400]
        if len(d.signature) > 400:
            node["signature_truncated"] = True
    return node


def _walk(
    stream: Iterable[dict],
    selection: _Selection,
    tree: Tree,
    *,
    direction: str,
    depth: int,
    kinds: set[str],
    within: bool,
) -> list[dict]:
    outgoing, incoming = direction != "in", direction != "out"
    pending: list[dict] = []
    by_id = defaultdict(list)
    # Keep one-hop lookups streaming. For deeper walks, index records once; never scan Git for each neighbour.
    for e in stream:
        gap = e["kind"] == "gap"
        if gap and kinds and e.get("relation") not in kinds:
            continue
        if not gap and kinds and e["kind"] not in kinds:
            continue
        a = e["source"]
        destinations = e.get("candidates") or (e.get("target", e.get("candidate", "")),)
        left = selection.matches(a)
        right = any(selection.matches(b) for b in destinations)
        if within:
            if left and right:
                pending.append(e)
        elif (outgoing and left) or (incoming and right):
            pending.append(e)
        elif depth > 1:
            if outgoing:
                by_id[a].append(e)
            if incoming:
                for b in destinations:
                    if b:
                        by_id[b].append(e)

    result: list[dict] = []
    seen = set()
    seen_gaps = set()
    cache = {}
    for step in range(1, depth + 1):
        if not pending:
            break
        frontier = set()
        if any(e["kind"] in ("import", "reexport", "call") for e in pending):
            pending = filter_trace_calls(pending, tree, cache=cache)
        for e in pending:
            if e["kind"] == "gap":
                gap_key = (e["source"], e["site"]["line"], e.get("name"), e["reason"], e.get("relation"))
                if gap_key not in seen_gaps:
                    seen_gaps.add(gap_key)
                    selection.gaps.append(e)
                continue
            key = (e["source"], e["target"], e["kind"], e["site"]["path"], e["site"]["line"])
            if key in seen:
                continue
            seen.add(key)
            public = {k: v for k, v in e.items() if k != "import_syntax" and not k.startswith("_")}
            if e.get("_package_binding"):
                public["package_init"] = e["_package_binding"][0]
            result.append({**public, "depth": step})
            if outgoing:
                frontier.add(e["target"])
            if incoming:
                frontier.add(e["source"])
        # A site can be reached from both ends, including two candidates of a single unresolved call.
        pending = list({id(e): e for ident in sorted(frontier) for e in by_id.pop(ident, ())}.values())
    return sorted(
        result,
        key=lambda e: (
            e["depth"],
            _scope(e["site"]["path"]) == "test",
            _ORDER[e["kind"]],
            e["source"],
            e["target"],
            e["site"]["path"],
            e["site"]["line"],
        ),
    )


def _page(items: list[dict], query: dict, cursor: str | None) -> tuple[list[dict], dict]:
    """Bind the continuation to the ordered facts as well as parameters, including the resolved SHA."""
    limit = query["limit"]
    offset = 0
    digest = hashlib.sha256()
    if cursor is not None or len(items) > limit:
        for record in chain((query,), items):
            digest.update(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())
    prefix = digest.hexdigest()[:24] + "."
    if cursor is not None:
        tail = cursor.removeprefix(prefix)
        if not cursor.startswith(prefix) or not tail.isascii() or not tail.isdigit() or len(tail) > 12:
            raise AtlasError("atlas: invalid cursor or changed trace query/snapshot")
        offset = int(tail)
        if not 0 < offset < len(items) or offset % limit:
            raise AtlasError("atlas: invalid cursor offset")
    end = offset + limit
    return items[offset:end], {
        "total": len(items),
        "offset": offset,
        "next_cursor": prefix + str(end) if end < len(items) else None,
    }


def _worktree(root: Path, sha: str, paths: set[str]) -> tuple[list[str] | None, dict]:
    """Report differences, never inject them into the Git graph or its pagination."""
    try:
        if resolve(root, "HEAD") != sha:
            return None, {"status": "historical"}
        changed = set(git_z(root, "--no-optional-locks", "diff", "-z", "--name-only", "--no-renames", sha, "--"))
        new = git_z(root, "ls-files", "-z", "--others", "--exclude-standard")
        return sorted(changed & paths), {
            "status": "compared",
            "tracked_changes": len(changed),
            "untracked_sources": sum(p.endswith((".py", *_YAML)) for p in new),
        }
    except (AtlasError, OSError, UnicodeDecodeError):
        return None, {"status": "unavailable"}


def trace(
    root: Path,
    ref: str,
    targets: list[str],
    *,
    direction: str = "both",
    depth: int = 1,
    limit: int = 10,
    cursor: str | None = None,
    within: bool = False,
    kinds: Iterable[str] = (),
    import_roots: tuple[str, ...] = (".",),
) -> dict:
    """A page of static relations or ambiguous candidates for one immutable Git snapshot.

    targets: module id, Python file, exact/bare definition, recipe or recipe::in/out:process.plugin.port.
    'in' walks towards consumers while keeping source and target in the original order.
    """
    root = Path(root).resolve()
    kinds = set(kinds)
    if direction not in ("in", "out", "both") or kinds.difference(_ORDER):
        raise AtlasError("atlas: invalid trace direction or kind")
    if not 1 <= depth <= 5 or not 1 <= limit <= 100:
        raise AtlasError("atlas: trace --depth 1..5, --limit 1..100")
    canonical = []
    for value in targets:
        path, sep, suffix = value.partition("::")
        canonical.append(norm_path(path, root) + sep + suffix)
    canonical = sorted(set(canonical))
    if not canonical or (within and len(canonical) < 2):
        raise AtlasError("atlas: trace needs a target, --within needs at least two distinct targets")
    roots = tuple(dict.fromkeys(norm_path(p, root) for p in import_roots))
    if not roots:
        raise AtlasError("atlas: trace needs at least one import root")
    sha = resolve(root, ref)
    snapshot = {"project": root.name, "sha": sha, "scanner": SCANNER, "import_roots": list(roots)}
    query = {
        "schema": 1,
        "snapshot": snapshot,
        "targets": canonical,
        "direction": direction,
        "kinds": sorted(kinds),
        "within": within,
        "depth": depth,
        "limit": limit,
    }
    selection = _Selection()
    recipes = sorted({t.partition("::")[0] for t in canonical if t.partition("::")[0].endswith(_YAML)})
    code = [t for t in canonical if t.partition("::")[0] not in recipes]
    if "wire" in kinds and not recipes:
        raise AtlasError("atlas: --kind wire requires an explicit recipe.yaml or port address")
    if recipes and kinds and "wire" not in kinds:
        raise AtlasError("atlas: include --kind wire for recipe targets")
    if code and kinds == {"wire"}:
        raise AtlasError("atlas: include a Python --kind for Python targets")
    ctx = None
    if code:
        ctx = _Ctx.open(root, sha, (), import_roots=roots)
        tree, index = ctx.tree, ctx.import_index
        for t in code:
            selection.python(ctx, t)
    else:
        tree = Tree(root, sha)
        tracked = tree.oids()
        for prefix in roots:
            if prefix != "." and not any(p.startswith(prefix + "/") for p in tracked):
                raise AtlasError("atlas: --import-root not found in snapshot")
        index = ImportIndex(tracked, roots)

    ports = {}
    port_gaps = []
    wires = []
    if recipes:
        from scripts.atlas.adapters.recipes import recipe_graph

        for path in recipes:
            if path not in tree.oids() or "\n" in path:
                raise AtlasError(f"atlas: target not found: {path}")
            edges, nodes, gaps = recipe_graph(tree, path, index)
            selection.paths.add(path)
            if path in canonical:
                selection.files.add(path)
            for t in canonical:
                if t.startswith(path + "::"):
                    if t not in nodes:
                        raise AtlasError(f"atlas: target not found: {t}")
                    selection.ids.add(t)
            port_gaps.extend(gaps)
            ports.update(nodes)
            wires.extend(edges)

    def records() -> Iterable[dict]:
        yield from wires
        if ctx and kinds != {"wire"}:
            sources = selection.paths if within or (depth == 1 and direction == "out") else None
            yield from ctx.links.trace_edges(index, sources=sources)

    ambiguous = bool(selection.candidates)
    if ambiguous:
        selection.gaps.append({"reason": "ambiguous_target"})
        unique = {(c["id"], c["line"]): c for c in selection.candidates}
        items = [unique[key] for key in sorted(unique)]
    else:
        items = _walk(records(), selection, tree, direction=direction, depth=depth, kinds=kinds, within=within)
    rows, page = _page(items, query, cursor)
    edges = [] if ambiguous else rows
    candidates = rows if ambiguous else []
    ids = selection.ids.union(e[k] for e in edges for k in ("source", "target"))
    selection.gaps.extend(g for g in port_gaps if not g.get("node") or g["node"] in ids or selection.matches(g["node"]))
    nodes = {}
    for ident in sorted(ids):
        if ident in ports:
            nodes[ident] = ports[ident]
        elif ctx:
            nodes[ident] = _node(ctx, ident)
    paths = selection.paths.union(n["path"] for n in nodes.values() if n.get("path"))
    paths.update(c["path"] for c in candidates)
    paths.update(e["via"] for e in edges if e.get("via"))
    paths.update(e["package_init"] for e in edges if e.get("package_init"))
    paths.update(path for e in edges for path in e.get("via_chain", ()))
    paths.update(g["checked_path"] for g in selection.gaps if g.get("checked_path"))
    if ctx:
        for path in sorted(paths):
            facts = ctx.facts.get(path)
            if facts and (facts.error or facts.v2_error):
                selection.gaps.append({"reason": "parse_error", "path": path, "error": facts.error or facts.v2_error})
        if ctx._namespace_limits:
            selection.gaps.append({"reason": "namespace_limits", "count": len(ctx._namespace_limits)})
    counts = Counter(g["reason"] for g in selection.gaps)
    # Show distinct reasons first. Thousands of unknown method calls must not bury an ambiguous import.
    examples = {}
    for gap in selection.gaps:
        examples.setdefault(gap["reason"], gap)
    sample = sorted(examples, key=lambda r: (r == "unknown_receiver", r))[: min(5, limit)]
    for reason in sample:
        gap = examples[reason]
        if gap.get("site"):
            paths.add(gap["site"]["path"])
        if gap.get("candidate"):
            paths.add(gap["candidate"].partition("::")[0])
        paths.update(gap[key] for key in ("via", "package_init") if gap.get(key))
        paths.update(gap.get("via_chain", ()))
        paths.update(c.partition("::")[0] for c in gap.get("candidates", ()))
    stale, worktree = _worktree(root, sha, paths)
    return {
        **query,
        "edges": edges,
        "nodes": nodes,
        "page": page,
        "candidates": candidates,
        "gaps": [examples[r] for r in sample],
        "gap_counts": dict(sorted(counts.items())),
        "stale": stale,
        "worktree": worktree,
        "evidence": "static_only",
        "coverage": {
            "python_files": len(ctx.facts) if ctx else 0,
            "parse_failures": sum(bool(f.error or f.v2_error) for f in ctx.facts.values()) if ctx else 0,
            "recipes": recipes,
            "dynamic_dispatch": "not_resolved",
        },
    }


def render_brief(answer: dict) -> str:
    """Same page as JSON, with numbered endpoints so long paths appear once."""
    snapshot, page = answer["snapshot"], answer["page"]
    lines = [f"{snapshot['project']}@{snapshot['sha']} static only | dynamic dispatch unknown"]
    if answer["candidates"]:
        lines.append("ambiguous: use an exact id (duplicate definitions require source inspection)")
        lines.extend(f"{c['id']} line {c['line']}" for c in answer["candidates"])
    refs = {}
    for i, (ident, node) in enumerate(answer["nodes"].items(), 1):
        refs[ident] = i
        location = str(node["line"] or "?")
        if "declared" in node:
            location = f"{node['path'] or '?'}:{location} {node['dtype'] or '?'} {node['shape'] or '?'}"
        elif "signature" in node:
            location += " " + node["signature"] + ("…" if node.get("signature_truncated") else "")
        lines.append(f"[{i}] {ident} @ {location.rstrip()}")
    for edge in answer["edges"]:
        site = edge["site"]
        detail = f"line {site['line']}"
        if edge["kind"] == "wire":
            detail += (
                f"/{site['target_line']} declared={edge['declared']} "
                f"{edge['compatibility']} delivery={edge['delivery']}"
            )
        elif "import_kind" in edge:
            detail += f" {edge['import_kind']}"
            if "import_line" in edge:
                detail += f" import@{edge['import_line']}"
        if "via_chain" in edge:
            detail += " via " + " -> ".join(edge["via_chain"])
        elif "via" in edge:
            detail += " via " + edge["via"]
        if edge.get("guarded"):
            detail += " guarded"
        lines.append(f"{edge['depth']}. [{refs[edge['source']]}] {edge['kind']} -> [{refs[edge['target']]}] {detail}")
    lines.append(f"offset={page['offset']} total={page['total']}")
    if page["next_cursor"]:
        lines.append("--cursor " + page["next_cursor"])
    if answer["gap_counts"]:
        lines.append("gaps " + " ".join(f"{key}={n}" for key, n in answer["gap_counts"].items()))
        for gap in answer["gaps"]:
            if gap.get("candidates"):
                site = gap.get("site", gap)
                lines.append(f"{site['path']}:{site['line']} candidates " + ", ".join(gap["candidates"]))
    if answer["coverage"]["parse_failures"]:
        lines.append(f"parse failures in snapshot: {answer['coverage']['parse_failures']}")
    if answer["stale"]:
        lines.append("stale " + ", ".join(answer["stale"]))
    work = answer["worktree"]
    if work["status"] != "compared":
        lines.append("worktree " + work["status"])
    elif work["tracked_changes"] or work["untracked_sources"]:
        lines.append(
            f"outside snapshot: {work['tracked_changes']} tracked changes, "
            f"{work['untracked_sources']} untracked sources"
        )
    return "\n".join(lines)
