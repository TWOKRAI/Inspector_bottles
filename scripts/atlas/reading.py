"""Bounded excerpts from a named worktree file. Never import or execute the target."""

from __future__ import annotations

import ast
import json
import os
import re
from hashlib import sha256
from pathlib import Path

from scripts.atlas.modules import norm_path
from scripts.atlas.tree import AtlasError, git_z, resolve

_DEFS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_TYPES = {".py", ".pyi", ".md", ".yaml", ".yml", ".toml", ".json", ".js", ".css"}


def _source(root: Path, rel: str) -> bytes:
    path = root / rel
    if path.suffix.lower() not in _TYPES or ":" in rel or not rel.isprintable():
        raise AtlasError("atlas read: expected a project source file")
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 4_000_000:
        raise AtlasError("atlas read: missing, linked or oversized source")
    paths = git_z(
        root, "--literal-pathspecs", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", rel
    )
    if rel not in paths:
        raise AtlasError("atlas read: file outside the Git worktree inputs, check spelling and case")
    return path.read_bytes()


def _definitions(tree):
    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            name = prefix
            if isinstance(child, _DEFS):
                name = prefix + child.name
                yield name, child
                name += "."
            yield from walk(child, name)

    return list(walk(tree, ""))


def _locate(lines, defs, selector, find):
    if find is not None:
        if not find.strip() or "\n" in find or "\r" in find:
            raise AtlasError("atlas read: expected a nonempty single-line literal")
        return [i for i, line in enumerate(lines, 1) if find in line]
    if selector.isdecimal():
        if len(selector) > 9 or not 1 <= int(selector) <= len(lines):
            raise AtlasError("atlas read: line outside the file")
        return [int(selector)]
    if not selector or not all(part.isidentifier() for part in selector.split(".")):
        raise AtlasError("atlas read: expected path:line or path.py:Class.method")
    return [node.lineno for name, node in defs if name == selector or ("." not in selector and node.name == selector)]


def _bounds(lines, tree, defs, anchor):
    owners = [(name, node) for name, node in defs if node.lineno <= anchor <= node.end_lineno]
    owner, scope = owners[-1] if owners else (None, tree)
    start, end = (scope.lineno, scope.end_lineno) if owner else (1, len(lines))
    guards = []
    if tree:
        for node in ast.walk(scope):
            if isinstance(node, ast.If) and node.lineno < anchor <= node.end_lineno:
                guards.append(node.lineno)
        # Keep a module, class or function docstring separate from executable statements.
        if scope.body and ast.get_docstring(scope, clean=False) is not None:
            doc = scope.body[0]
            if doc.lineno <= anchor <= doc.end_lineno:
                start, end = doc.lineno, doc.end_lineno
    return owner, start, end, sorted(guards)


def _encode(data, fmt):
    if fmt == "json":
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    header = f"worktree {data['project']} {data['head'][:12]} · {data['version']} · static"
    if data["syntax"] == "unavailable":
        header += " · AST unavailable"
    if data["status"] != "excerpt":
        return f"{header}\n{data['path']} · {data['status']} ({data['count']}) · lines {data['candidates']}"
    title = data["source"] + (" · " + data["owner"] if data["owner"] else "")
    if data["guards"]:
        title += f" · if lines {data['guards']}"
    if data["previous"] or data["next"]:
        title += f" · more {data['previous'] or '-'} / {data['next'] or '-'}"
    rows = [
        f"{i}{'>' if i == data['anchor'] else '|'} {_escaped(line)}"
        for i, line in enumerate(data["lines"], data["line"])
    ]
    return "\n".join([header, title, *rows])


def _escaped(line):
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in line)


def _excerpt(data, lines, tree, defs, anchor, args, around):
    owner, start, end, guards = _bounds(lines, tree, defs, anchor)
    lo, hi = max(start, anchor - around), min(end, anchor + around)
    while True:
        row = dict(
            data,
            status="excerpt",
            source=f"{data['path']}:{lo}-{hi}",
            owner=owner,
            anchor=anchor,
            line=lo,
            end_line=hi,
            lines=lines[lo - 1 : hi],
            guards=[n for n in guards if n < lo],
            previous=lo - 1 if lo > start else None,
            next=hi + 1 if hi < end else None,
        )
        if sum(map(len, row["lines"])) <= args.budget:
            out = _encode(row, args.format)
            if len(out.encode()) + 1 <= args.budget:
                return out
        if lo == hi:
            raise AtlasError("atlas read: budget too small for the anchor, raise --budget")
        if hi - anchor >= anchor - lo:
            hi -= 1
        else:
            lo += 1


def _range(data, lines, first, last, args):
    """An explicit source range is indivisible and may span multiple Python owners."""
    if args.around is not None or not 1 <= first <= last <= len(lines) or last - first > 80:
        raise AtlasError(f"atlas read: expected 1..81 existing lines without --around, file ends at {len(lines)}")
    row = dict(
        data,
        status="excerpt",
        source=f"{data['path']}:{first}-{last}",
        owner=None,
        anchor=None,
        line=first,
        end_line=last,
        lines=lines[first - 1 : last],
        guards=[],
        previous=first - 1 if first > 1 else None,
        next=last + 1 if last < len(lines) else None,
    )
    out = _encode(row, args.format)
    if len(out.encode()) + 1 > args.budget:
        raise AtlasError(
            f"atlas read: range exceeds --budget, requires {len(out.encode()) + 1} bytes, request fewer lines"
        )
    return out


def verify_root(root: Path, requested: Path | None) -> None:
    if requested is not None and requested.resolve() != root:
        raise AtlasError("atlas read: --root must be the Git repository root")
    if any(key in os.environ for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")):
        raise AtlasError("atlas read: unexpected Git environment, use the project checkout")
    if not str(root).isprintable():
        raise AtlasError("atlas read: invalid project path")


def version_for(root: Path, head: str, rel: str, digest: str) -> str:
    return sha256(json.dumps([str(root), head, rel, digest]).encode()).hexdigest()[:24]


def render(root: Path, args) -> str:
    """Resolve a local address against one version, then check it again before returning text."""
    around = 4 if args.around is None else args.around
    if not 0 <= around <= 40 or not 256 <= args.budget <= 32000:
        raise AtlasError("atlas read: --around 0..40, --budget 256..32000 bytes")
    root = root.resolve()
    verify_root(root, args.root)
    target, _, selector = args.target.rpartition(":") if args.find is None else (args.target, "", "")
    expected = args.expect
    if "@" in selector:
        selector, token = selector.split("@", 1)
        if not re.fullmatch(r"[0-9a-f]{24}", token) or expected is not None and expected != token:
            raise AtlasError("atlas read: invalid or conflicting version")
        expected = token
    rel = norm_path(target, root)
    head = resolve(root, "HEAD")
    try:
        raw = _source(root, rel)
        digest = sha256(raw).hexdigest()
        version = version_for(root, head, rel, digest)
        if expected is not None and expected != version:
            raise AtlasError("atlas read: version mismatch, locate the source again")
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        if "\x00" in text:
            raise AtlasError("atlas read: binary input")
        lines = text.removesuffix("\n").split("\n") if text else []
        syntax, tree = "text", None
        span = re.fullmatch(r"([0-9]{1,9})-([0-9]{1,9})", selector)
        if span:
            syntax = "range"
        elif rel.lower().endswith((".py", ".pyi")):
            try:
                tree = ast.parse(text)
                syntax = "python"
            except (SyntaxError, RecursionError) as exc:
                if args.find is None and not selector.isdecimal():
                    raise AtlasError("atlas read: AST unavailable, use path:line or --find") from exc
                syntax = "unavailable"
        defs = _definitions(tree) if tree else []
        hits = [] if span else _locate(lines, defs, selector, args.find)
        data = dict(
            project=root.name,
            root=str(root),
            head=head,
            path=rel,
            sha256=digest,
            version=version,
            evidence="worktree_static",
            syntax=syntax,
        )
        if span:
            out = _range(data, lines, int(span[1]), int(span[2]), args)
        elif len(hits) == 1:
            out = _excerpt(data, lines, tree, defs, hits[0], args, around)
        else:
            status = "ambiguous" if hits else "not_found_in_file"
            out = _encode(dict(data, status=status, count=len(hits), candidates=hits[:8]), args.format)
            if len(out.encode()) + 1 > args.budget:
                raise AtlasError("atlas read: increase --budget for locations")
        if raw != _source(root, rel) or head != resolve(root, "HEAD"):
            raise AtlasError("atlas read: file or HEAD changed during lookup")
        return out
    except (OSError, UnicodeError, SyntaxError, RecursionError, RuntimeError) as exc:
        raise AtlasError(f"atlas read: unreadable source ({type(exc).__name__})") from exc
