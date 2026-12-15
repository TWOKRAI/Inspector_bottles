"""A change-oriented view over the same worktree evidence as focus, pack and read."""

from __future__ import annotations

import ast
import json
from collections import Counter, defaultdict
from itertools import zip_longest

from scripts.atlas.reading import _escaped
from scripts.atlas.scan import ImportIndex, collect_imports
from scripts.atlas.task_context import task_context
from scripts.atlas.tree import AtlasError, git
from scripts.atlas.workspace import _preview


def _imports(path, rows, files, search):
    """Distinguish a resolved module import from a textual mention or a runtime call."""
    missing = {p for p, stamp in search.changes.items() if stamp in ("absent", "linked")}
    index = ImportIndex(search.paths - missing)
    original = ImportIndex(search.paths) if missing else None
    paths = {addr.rsplit(":", 1)[0] for kind, addr, _ in rows if kind in ("mention?", "test?")}
    gaps = []
    items = []
    for rel in [path, *sorted(paths - {path})]:
        lines = files.text(rel)
        try:
            records = collect_imports(ast.parse("\n".join(lines)))
        except (SyntaxError, RecursionError, ValueError):
            gaps.append(rel)
            continue
        for record in records:
            hit = index.resolve(rel, record)
            if rel == path and original and any(p in missing for p, _ in original.resolve(rel, record).targets):
                gaps.append(f"{rel}:{record.line}")
                continue
            if hit.status in ("ambiguous", "unresolved") and rel == path:
                gaps.append(f"{rel}:{record.line}")
            for target, names in hit.targets:
                if rel != path and target != path:
                    continue
                addr = f"{rel}:{record.line}"
                kind = "imports" if rel == path else "imported_by"
                items.append(
                    dict(
                        kind=kind,
                        source=addr,
                        read=files.address(addr),
                        target=target,
                        label=_preview(lines[record.line - 1].strip()),
                        basis=record.kind,
                        guarded=record.guarded,
                        names=names,
                    )
                )
    return items, gaps


def _task(args, files, stamp, path):
    pack = task_context(files.root, args.task, worktree=True)
    if pack["snapshot"]["inputs"] != stamp:
        raise AtlasError("atlas context: task snapshot changed")
    task = dict(
        pack["task"],
        gaps=pack["gaps"],
        declared_count=len(pack["declared"]),
        definition_listed=None if path is None else path in {r["path"] for r in pack["declared"]},
    )
    for issue in args.workspace_data["issues"]:
        if issue["source"] == task["plan"] and issue.get("task") == task["id"]:
            task["group"] = "conflict"
    items = []
    for field in pack["fields"]:
        if field["field"] in ("CONTRACT", "ACCEPTANCE", "TESTS", "REDS", "OUT OF SCOPE"):
            files.text(field["path"])
            source = f"{field['path']}:{field['line']}"
            items.append(
                dict(
                    kind="brief",
                    source=source,
                    read=files.address(source),
                    label=field["field"] + " · " + _preview(field["text"], size=260),
                )
            )
    return task, items


def render_context(meta, rows, args, files, search):
    data = args.workspace_data
    result = dict(
        meta,
        branch=data["snapshot"]["branch"],
        built_at=data["snapshot"]["built_at"],
        runs="not_observed",
        dynamic="not_evaluated",
        shown=[],
    )
    groups = defaultdict(list)
    for kind, source, label in rows:
        item = dict(kind=kind, source=source, read=files.address(source), label=label)
        item.update(files.relations.get((source, label), {}))
        if (source, label) in files.checks:
            addr, text = files.checks[source, label]
            item.update(check=files.address(addr), task_line=_preview(text, size=240))
        groups[kind].append(item)
    path = None
    if meta["status"] == "located":
        path = groups["definition"][0]["source"].rsplit(":", 1)[0]
        unit = meta["module"]
        module = next((r for r in data["modules"] if r["id"] == unit), None)
        result["purpose"] = module["purpose"] if module else None
        result["purpose_source"] = "modules.yaml / roots" if module else None
        result["module_tests"] = data["test_counts"].get(unit, 0)
        result["module_test_gaps"] = sum(r["module"] == unit for r in data["test_gaps"])
        result["import_scope"] = "definition file and matching Python mentions, partial"
        imports, gaps = _imports(path, rows, files, search)
        result["import_gaps"] = len(gaps)
        for item in imports:
            groups[item["kind"]].append(item)
        for doc in data["documents"]:
            if doc["module"] == unit and doc["path"].split("/")[-1] in ("DECISIONS.md", "README.md", "STATUS.md"):
                rel = doc["path"]
                if rel in search.paths and files.hint_lines(rel, set()):
                    addr = rel + ":1"
                    groups["guide?"].append(
                        dict(kind="guide?", source=addr, read=files.address(addr), label=doc["title"])
                    )
        history = git(files.root, "--literal-pathspecs", "log", "-3", "--format=%H %s", meta["head"], "--", path)
        for line in history.splitlines():
            sha, _, title = line.partition(" ")
            groups["commit"].append(dict(kind="commit", source=sha, label=_preview(title)))
        for issue in data["issues"]:
            if issue.get("module") == unit or issue.get("target", "").startswith(path + "#"):
                groups["issue"].append(dict(kind="issue", source=issue["source"], label=issue["code"], issue=issue))
    if args.task:
        result["task"], groups["brief"] = _task(args, files, meta["inputs"], path)
    result["counts"] = dict(Counter({k: len(v) for k, v in groups.items() if v}))
    total = sum(result["counts"].values())
    result["limits"] = [
        "Static, partial. Verify runtime wiring and the behaviour of each implementation.",
        "Mentions and test candidates do not prove calls, coverage or a passing run.",
    ]
    if not groups.get("test?"):
        result["limits"].append("No matching test identified. Check inherited suites and integration tests.")
    if not groups.get("contract"):
        result["limits"].append("No contract identified. Inspect factories, configuration and structural peers.")
    result["next"] = "read path:line@version · pack PLAN#ID --worktree · trace/impact use Git revisions"

    def display():
        result["omitted"] = total - len(result["shown"])
        if args.format == "json":
            return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        lines = [f"worktree {result['branch']} {meta['head'][:12]} · {meta['status']} · static · tests not run"]
        if path:
            lines.append(f"{meta['module']} · {result['purpose']} · modules.yaml / roots")
            lines.append(
                f"FILES {meta['plans']} · open={meta['open_links']} conflicts={meta['conflicts']} "
                f"index_gaps={meta['index_gaps']} · module tests={result['module_tests']} "
                f"test_gaps={result['module_test_gaps']} import_gaps={result['import_gaps']}"
            )
        if args.task:
            task = result["task"]
            lines.append(
                f"{task['plan']}#{task['id']} [{task['status']}/{task['group']}] "
                f"definition_listed={task['definition_listed']} · {task['title']} · gaps={task['gaps']}"
            )
        lines.extend(result["limits"])
        for item in result["shown"]:
            line = f"{item['kind']} {item.get('read', item['source'])} {item['label']}"
            if "target" in item:
                line += f" → {item['target']} ({item['basis']})"
            if "check" in item:
                line += f" · {item['check']} {item['task_line']}"
            lines.append(line)
        lines.append(
            f"omitted={result['omitted']} · skipped={meta['skipped']} hints={meta['skipped_hints']} "
            f"contract_scan={meta.get('contracts', {}).get('skipped', 0)} · {result['next']}"
        )
        return "\n".join(map(_escaped, lines))

    order = (
        "definition",
        "candidate",
        "conflict",
        "contract",
        "implementation",
        "implementation?",
        "branch?",
        "issue",
        "brief",
        "test?",
        "suite?",
        "plan",
        "factory?",
        "hint?",
        "doc?",
        "imported_by",
        "imports",
        "plan?",
        "history",
        "mention?",
        "guide?",
        "commit",
    )
    for batch in zip_longest(*(groups[k] for k in order)):
        for item in batch:
            if not item:
                continue
            result["shown"].append(item)
            if len(display().encode()) + 1 > args.budget:
                result["shown"].pop()
                if item["kind"] == "definition":
                    raise AtlasError("atlas context: increase --budget for definition")
    output = display()
    if len(output.encode()) + 1 > args.budget or total and not result["shown"]:
        raise AtlasError("atlas context: increase --budget")
    return output
