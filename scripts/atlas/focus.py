"""One worktree lookup for a Python definition and bounded, explicitly static leads."""

from __future__ import annotations

import ast
import json
import re
import sqlite3
from collections import Counter
from hashlib import sha256
from pathlib import Path

from scripts.atlas.adapters.plans import prose_lines
from scripts.atlas.contracts import find_contracts
from scripts.atlas.criteria import examples
from scripts.atlas.focus_index import _raw, lookup
from scripts.atlas.modules import OTHER, load_modules, norm_path
from scripts.atlas.modules import resolve as module_for
from scripts.atlas.reading import _definitions, _escaped, verify_root, version_for
from scripts.atlas.tree import AtlasError, git_z, resolve, run_git
from scripts.atlas.views import _file_locations, _paths_by_name
from scripts.atlas.workspace import SearchInputs, _fingerprint, _preview, verified_inputs
from scripts.plans_progress.plans_progress import find_status


def _files(root, term, search):
    proc = run_git(root, "grep", "--no-textconv", "-I", "-l", "-z", "-F", "-w", "-e", term, "--", "*.py", "*.md")
    if proc.returncode not in (0, 1):
        raise AtlasError("atlas focus: worktree search failed")
    exact = re.compile(rb"(?<!\w)" + re.escape(term.encode()) + rb"(?!\w)")
    matches = set(proc.stdout.decode().split("\0")) & search.paths
    matches.difference_update(search.unchecked)
    matches.update(p for p in search.untracked | search.unchecked if exact.search(_raw(root, p)))
    return sorted(matches)


class _Sources:
    """Bind each address to the bytes actually used for its evidence."""

    def __init__(self, root, head):
        self.root = root
        self.head = head
        self.versions = {}
        self.checks = {}
        self.relations = {}
        self.criteria = []

    def address(self, source):
        path = source.rsplit(":", 1)[0]
        return f"{source}@{self.versions[path]}"

    def text(self, path):
        file = self.root / path
        if not path.isprintable() or file.resolve() != file or not file.is_file() or file.stat().st_size > 4_000_000:
            raise AtlasError("atlas focus: invalid, linked or oversized source")
        raw = file.read_bytes()
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        version = version_for(self.root, self.head, path, sha256(raw).hexdigest())
        if self.versions.setdefault(path, version) != version:
            raise AtlasError("atlas focus: source changed, repeat lookup")
        return text.split("\n")

    def hint_lines(self, path, skipped):
        if not path.endswith(".md") or Path(path).anchor or ".." in Path(path).parts or ":" in path:
            skipped.add(path)
            return []
        try:
            return self.text(path)
        except (OSError, UnicodeError, AtlasError):
            skipped.add(path)
            return []


def _plans(root, head, inputs, path, skipped, files, data=None):
    if data is None:
        from scripts.atlas.freshness import saved

        state, data, _ = saved(root)
        if data is None:
            return state, [], None
    stamp = data["snapshot"]
    if stamp["head"] != head or stamp["inputs"] != inputs:
        return "stale", [], None
    rows = []
    sources = {p["anchor"]: p["path"] for p in data["plans"]}
    texts = {}
    names = None
    for item in data["links"]:
        if path in item["files"]:
            brief = item["brief"]
            if brief not in texts:
                texts[brief] = files.hint_lines(brief, skipped)
            line = item["file_lines"][path]
            if not 1 <= line <= len(texts[brief]):
                skipped.add(brief)
                continue
            source = f"{brief}:{line}"
            text = "\n".join(texts[brief])
            if _file_locations(text, {}).get(path) != line:
                # A bare filename requires a unique match in this checkout.
                if names is None:
                    paths = git_z(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
                    names = _paths_by_name(sorted(set(paths)))
                if _file_locations(text, names).get(path) != line:
                    rows.append(("conflict", source, "FILES mismatch · check index"))
                    continue
            group = item["group"]
            value = f"{item['plan']}#{item['task']} [{item['status']}/{item['group']}]"
            plan = sources.get(item["anchor"], "")
            if plan.startswith("plans/"):
                if plan not in texts:
                    texts[plan] = files.hint_lines(plan, skipped)
                pat = re.compile(r"^\s*[-*]\s+Task\s+" + re.escape(item["task"]) + r"\s*:")
                hits = [i for i, s in enumerate(prose_lines("\n".join(texts[plan])), 1) if pat.match(s)]
                if len(hits) == 1:
                    status = find_status(texts[plan][hits[0] - 1])
                    if status and status[0] != item["status"]:
                        group = "conflict"
                        value = f"{item['plan']}#{item['task']} · status mismatch"
                    value += f" · check {plan}:{hits[0]}"
                    files.checks[source, value] = (f"{plan}:{hits[0]}", texts[plan][hits[0] - 1])
            rows.append((group, source, value))
    return "matched_inputs", sorted(rows), len(data["gaps"])


def _plan_mentions(root, path, linked, skipped, files, index, search):
    """Literal paths also occur in old phase notes outside the structured FILES index."""
    candidates = index.plans(path) if index else None
    if candidates is None:
        proc = run_git(root, "grep", "--no-textconv", "-I", "-l", "-z", "-F", "-e", path, "--", "plans/*.md")
        if proc.returncode not in (0, 1):
            raise AtlasError("atlas focus: could not check plan mentions")
        candidates = set(proc.stdout.decode().split("\0")) & search.paths
        candidates.difference_update(search.unchecked)
        candidates.update(
            p for p in search.untracked | search.unchecked if p.startswith("plans/") and path.encode() in _raw(root, p)
        )
    for p in sorted(set(candidates) - {"", *linked}):
        if not p.startswith("plans/") or any(k in Path(p).parts for k in ("reports", "research")):
            continue
        lines = files.hint_lines(p, skipped)
        for i, line in enumerate(lines, 1):
            if path in line:
                yield "plan?", f"{p}:{i}", _preview(line.strip(), path, size=124)
                break


def _scan(root, args, head, inputs, files, index, search):
    parts = args.symbol.split(".")
    if not all(s.isidentifier() for s in parts) or len(args.symbol) > 160:
        raise AtlasError("atlas focus: expected a Python identifier or Class.method")
    hint = (args.hint or "").strip().casefold()
    target = norm_path(args.file, root) if args.file else None
    paths = index.symbol(parts[0]) if index else _files(root, parts[0], search)
    if target and (not target.endswith(".py") or target not in paths):
        raise AtlasError("atlas focus: no matching Python input at --file")
    py = [p for p in paths if p.endswith(".py")]
    broad = len(py) > 400
    if broad and not target:
        raise AtlasError("atlas focus: too many matching files, specify --file or Class.method")
    symbol = re.compile(r"(?<!\w)" + re.escape(parts[-1]) + r"(?!\w)")
    token = re.compile(r"(?<!\w)" + re.escape(parts[0]) + r"(?!\w)")
    decl = re.compile(r"^\s*(?:async\s+def|def|class)\s+" + re.escape(parts[-1]) + r"\b")
    definitions, tests, mentions, skipped = [], [], [], []
    skipped_hints = set()
    for path in [target] if broad else py:
        try:
            lines = files.text(path)
        except (OSError, UnicodeError, AtlasError):
            if target and target != path:
                skipped_hints.add(path)
            else:
                skipped.append(path)
            continue
        file = Path(path)
        is_test = file.name.startswith("test_") or file.name.endswith("_test.py")
        possible = (not target or target == path) and any(decl.match(line) for line in lines)
        if possible or is_test:
            try:
                nodes = _definitions(ast.parse("\n".join(lines)))
            except (SyntaxError, RecursionError):
                if possible:
                    skipped.append(path)
                else:
                    skipped_hints.add(path)
                continue
        if is_test:
            for name, node in nodes:
                if not node.name.startswith("test_") or isinstance(node, ast.ClassDef):
                    continue
                start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                section = lines[start - 1 : node.end_lineno]
                body = "\n".join(section)
                direct = bool(symbol.search(body))
                if not direct and not (hint and hint in body.casefold()):
                    continue
                score = (bool(hint and hint in body.casefold()), direct, bool(token.search(body)))
                at = next((i for i, line in enumerate(section, start) if line.lstrip().startswith("assert ")), None)
                label = name + (f" · {at} " + _preview(lines[at - 1].strip(), size=90) if at else "")
                location = f"{start}-{node.end_lineno}" if node.end_lineno - start < 81 else str(node.lineno)
                tests.append((score, path, location, label))
        if possible:
            for name, node in nodes:
                if name != args.symbol and (len(parts) > 1 or node.name != parts[0]):
                    continue
                doc = ast.get_docstring(node) or ""
                title = _preview(lines[node.lineno - 1].strip(), size=120)
                if doc:
                    title += f" · docstring@{node.body[0].lineno} " + _preview(" ".join(doc.split()), hint, size=145)
                location = (
                    f"{node.lineno}-{node.end_lineno}" if node.end_lineno - node.lineno < 81 else str(node.lineno)
                )
                match = next(
                    (
                        (i, s)
                        for i, s in enumerate(lines[node.lineno - 1 : node.end_lineno], node.lineno)
                        if hint and hint in s.casefold()
                    ),
                    None,
                )
                if not definitions and getattr(args, "runs", None):
                    files.definition = node
                    files.definition_name = name
                definitions.append((path, location, name, title, files.versions[path], match))
        if is_test:
            continue
        for number, line in enumerate(lines, 1):
            if symbol.search(line) and not decl.match(line) and not line.lstrip().startswith("#"):
                mentions.append(
                    (bool(hint and hint in line.casefold()), path, number, _preview(line.strip(), parts[-1]))
                )
                if not hint or mentions[-1][0]:
                    break
    meta = dict(
        project=root.name,
        root=str(root),
        head=head,
        inputs=inputs,
        symbol=args.symbol,
        evidence="worktree_static",
        engine="fts" if index else "git",
        skipped=len(skipped),
        skipped_hints=len(skipped_hints),
        scope="file" if target else "python",
        broad=broad,
    )
    rows = []
    if len(definitions) != 1 or skipped:
        meta["status"] = "incomplete" if skipped else "ambiguous" if definitions else "not_found"
        for path, number, name, *_ in definitions:
            rows.append(("candidate", f"{path}:{number}", name))
        return meta, rows
    path, number, name, title, version, match = definitions[0]
    meta.update(status="located", version=version)
    if getattr(args, "runs", None):
        from scripts.atlas.line_evidence import first_line

        node = files.definition
        meta["body_span"] = [first_line(node.body[0]), node.end_lineno]
    rows.append(("definition", f"{path}:{number}", f"{name} · {title}"))
    if match:
        rows.append(("hint?", f"{path}:{match[0]}", _preview(match[1].strip(), hint)))

    def matching_files(term):
        return index.symbol(term) if index and term.isascii() else _files(root, term, search)

    meta["contracts"], leads = find_contracts(path, name, hint, files, search.paths, matching_files)
    rows.extend(leads)
    modules = load_modules(root / "modules.yaml")
    unit = module_for(path, modules)
    meta["module"] = unit
    freshness, plans, gaps = _plans(
        root, head, inputs, path, skipped_hints, files, getattr(args, "workspace_data", None)
    )
    meta.update(
        plans=freshness,
        index_gaps=gaps,
        open_links=sum(r[0] not in ("history", "conflict") for r in plans) if gaps is not None else None,
        conflicts=sum(r[0] == "conflict" for r in plans) if gaps is not None else None,
    )
    for group, addr, label in plans:
        rows.append((group if group in ("history", "conflict") else "plan", addr, label))
    rows.extend(
        _plan_mentions(
            root, path, {addr.rsplit(":", 1)[0] for _, addr, _ in plans}, skipped_hints, files, index, search
        )
    )
    docs = []
    if unit != OTHER:
        for p in paths:
            if not p.endswith(".md"):
                continue
            same_module = module_for(p, modules) == unit
            inspect_examples = (
                getattr(args, "runs", None)
                and Path(p).name in ("README.md", "DECISIONS.md")
                and (same_module or Path(p).parent in Path(path).parents)
            )
            if not same_module and not inspect_examples:
                continue
            text = files.hint_lines(p, skipped_hints)
            if inspect_examples and any(name + "(" in line for line in text):
                for i, line in enumerate(prose_lines("\n".join(text)), 1):
                    for example in examples(line, name):
                        source = f"{p}:{i}"
                        files.criteria.append(
                            dict(kind="criterion?", origin="doc", source=source, read=files.address(source), **example)
                        )
            if not same_module:
                continue
            for i, line in enumerate(text, 1):
                if not token.search(line):
                    continue
                score = (bool(hint and hint in line.casefold()), bool(symbol.search(line)), p.endswith("DECISIONS.md"))
                docs.append((score, p, i, _preview(line.strip(), parts[0])))
    for kind, choices in (("doc?", docs), ("test?", tests), ("mention?", mentions)):
        seen = set()
        for _, p, i, label in sorted(choices, key=lambda x: x[0], reverse=True):
            if kind == "mention?" and p == path or kind == "doc?" and p in seen:
                continue
            seen.add(p)
            rows.append((kind, f"{p}:{i}", label))
    meta["skipped_hints"] = len(skipped_hints)
    return meta, rows


def _page(meta, rows, args, files):
    counts = Counter(k for k, _, _ in rows)
    # Share the first page across kinds. Repeated matches must not crowd out the test or contract.
    priority = [
        "definition",
        "candidate",
        "contract",
        "implementation",
        "implementation?",
        "branch?",
        "conflict",
        "test?",
        "plan",
        "hint?",
        "suite?",
        "factory?",
        "plan?",
        "doc?",
        "mention?",
        "history",
    ]
    groups = {k: [r for r in rows if r[0] == k] for k in priority}
    output = []

    def display(row):
        label = row["label"]
        if "check" in row:
            label = label.rsplit(" · check ", 1)[0] + " · check " + row["check"]
        text = f"{row['kind']} {row['read']} {label}"
        if "task_line" in row:
            text += " · " + row["task_line"]
        return _escaped(text)

    def fmt():
        if args.format == "json":
            return json.dumps(
                dict(meta, counts=counts, shown=output, omitted=len(rows) - len(output)),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        first = (
            f"worktree {meta['project']} {meta['head'][:12]} · {meta['status']} · static · ?=candidate · tests not run"
        )
        if meta["status"] == "located":
            first += f"\n{meta['module']} · --expect {meta['version']} · FILES {meta['plans']}"
            if meta["index_gaps"] is not None:
                first += (
                    f" open_links={meta['open_links']} conflicts={meta['conflicts']} index_gaps={meta['index_gaps']}"
                )
            if meta["skipped_hints"]:
                first += f" skipped_hints={meta['skipped_hints']}"
            if counts["contract"] or meta["contracts"]["skipped"]:
                first += (
                    f"\ncontracts={counts['contract']} · subclasses={counts['implementation']}"
                    f" implementation_candidates={counts['implementation?']}"
                    f" · partial, skipped={meta['contracts']['skipped']}"
                )
            else:
                first += " · contracts=0 (partial)"
        else:
            first += f" · definitions={len(rows)} skipped={meta['skipped']} · refine --file"
        if meta["broad"]:
            first += " · file only"
        return "\n".join(
            [
                _escaped(first.split("\n")[0]),
                *[_escaped(x) for x in first.split("\n")[1:]],
                *[display(r) for r in output],
                f"omitted={len(rows) - len(output)}",
            ]
        )

    def ordered():
        # Reserve the second slot before unrelated mentions can hide a peer implementation.
        expandable = {"contract", "implementation", "implementation?", "branch?", "suite?", "factory?"}
        for i in range(max(6, *(counts[k] for k in expandable))):
            for kind in priority:
                if i >= (6 if kind == "candidate" else 2) and kind not in expandable:
                    continue
                size = 2 if kind in {"implementation", "implementation?"} else 1
                yield from groups[kind][i * size : (i + 1) * size]

    for kind, source, label in ordered():
        row = dict(kind=kind, source=source, label=label, read=files.address(source))
        row.update(files.relations.get((source, label), {}))
        if (source, label) in files.checks:
            check, line = files.checks[source, label]
            row["check"] = files.address(check)
            if len(line.encode()) <= 320:
                row["task_line"] = line
        output.append(row)
        if "task_line" in row and len(fmt().encode()) + 1 > args.budget:
            del row["task_line"]
        if len(fmt().encode()) + 1 > args.budget:
            output.pop()
            if kind == "definition":
                raise AtlasError("atlas focus: increase --budget for definition")
    result = fmt()
    if len(result.encode()) + 1 > args.budget or rows and not output:
        raise AtlasError("atlas focus: increase --budget")
    return result


def render(root, args):
    root = root.resolve()
    verify_root(root, args.root)
    if not 512 <= args.budget <= 32000:
        raise AtlasError("atlas focus: --budget 512..32000 bytes")
    if getattr(args, "no_refresh", False):
        head = resolve(root, "HEAD")
        search = SearchInputs()
        inputs = _fingerprint(root, head, search)
    else:
        args.workspace_data, args.test_catalog, info, _, search = verified_inputs(root)
        head, inputs = info["current_head"], info["inputs"]
    try:
        try:
            files = _Sources(root, head)
            with lookup(root, head, search, args.engine, args.symbol) as index:
                meta, rows = _scan(root, args, head, inputs, files, index, search)
        except sqlite3.Error as exc:
            if args.engine != "auto":
                raise AtlasError("atlas focus: rebuild with workspace --focus-index or use --engine git") from exc
            files = _Sources(root, head)
            meta, rows = _scan(root, args, head, inputs, files, None, search)
        if getattr(args, "command", None) == "context":
            from scripts.atlas.context import render_context

            result = render_context(meta, rows, args, files, search)
        else:
            result = _page(meta, rows, args, files)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise AtlasError(f"atlas focus: check source files and workspace ({type(exc).__name__})") from exc
    current = SearchInputs()
    if resolve(root, "HEAD") != head or inputs != _fingerprint(root, head, current) or current.paths != search.paths:
        raise AtlasError("atlas focus: worktree changed, repeat lookup")
    return result
