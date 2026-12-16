"""Development leads for a worktree file or Git-visible delta. Never execute project code."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import zip_longest

from scripts.atlas.adapters.plans import plan_slug
from scripts.atlas.impact import _structure, _test_file, changed_definitions
from scripts.atlas.import_leads import indirect_tests
from scripts.atlas.modules import norm_path, resolve as module_of
from scripts.atlas.reading import _escaped, version_for
from scripts.atlas.task_context import workspace_task
from scripts.atlas.tree import AtlasError, Tree, resolve
from scripts.atlas.workspace import _capture, _file_hints, verified_inputs


def _symbols(root, path, stamp, original, change):
    """Only attach current addresses. Never interpret a failed comparison as an addition."""
    file = root / path
    if stamp in (None, "linked", "absent"):
        change["ast"] = stamp or "absent"
        return
    if not path.isprintable() or ":" in path or file.resolve() != file or file.stat().st_size > 4_000_000:
        change["ast"] = "unavailable"
        return
    raw = file.read_bytes()
    if sha256(raw).hexdigest() != stamp:
        raise AtlasError("atlas context: input changed during comparison, retry")
    try:
        old, before = _structure(original) if original is not None else (None, {})
        new, after = _structure(raw)
    except (SyntaxError, ValueError, UnicodeError, LookupError, RecursionError):
        change["ast"] = "parse_error"
        return
    change["ast"] = "same" if old == new else "changed"
    removed = sorted(before.keys() - after.keys())
    if removed:
        change["removed_count"] = len(removed)
        change["removed_examples"] = removed[:3]
    for name, items in changed_definitions(after, before):
        for line, _ in items:
            yield dict(kind="symbol", path=path, name=name, source=f"{path}:{line}", ambiguous=len(items) > 1)


def _plans(data, selected):
    for link in data["links"]:
        for path in sorted(selected.intersection(link["files"])):
            yield dict(
                kind="plan",
                path=path,
                source=f"{link['brief']}:{link['file_lines'][path]}",
                plan=plan_slug(link["plan_path"]),
                task=link["task"],
                group=link["group"],
                status=link["status"],
                title=link["title"],
            )
    for path in sorted(selected):
        for hit in _file_hints(data, path):
            yield dict(kind="files?", path=path, **hit)


def _listed_tests(data, selected, search, briefs):
    """The same numbered FILES is weaker evidence than an import. Keep its exact location."""
    by_brief = defaultdict(dict)
    for link in data["links"]:
        by_brief[link["brief"]].update(link["file_lines"])

    def priority(item):
        return item["brief"] not in briefs, item["group"] == "history"

    for link in sorted(data["links"], key=priority):
        brief = link["brief"]
        for target in sorted(selected.intersection(link["files"])):
            if _test_file(target):
                continue
            for path, line in by_brief[brief].items():
                if _test_file(path) and path in search.import_paths:
                    yield dict(
                        kind="test?",
                        path=path,
                        target=target,
                        basis="files",
                        source=f"{brief}:{line}",
                        group=link["group"],
                        plan=plan_slug(link["plan_path"]),
                        task=link["task"],
                    )


def _test_leads(data, catalog, search, selected, briefs, groups):
    pairs = set()
    for path in sorted(selected & search.import_paths):
        if _test_file(path) and path in search.changed_paths:
            groups["test"].append(dict(kind="test?", path=path, target=path, basis="changed_test", source=f"{path}:1"))
        for candidate, line, kind, guarded in catalog["test_imports"].get(path, ()):
            if candidate == path or (path, candidate) in pairs:
                continue
            pairs.add((path, candidate))
            groups["import"].append(
                dict(
                    kind="test?",
                    path=candidate,
                    target=path,
                    basis="import",
                    source=f"{candidate}:{line}",
                    import_kind=kind,
                    guarded=guarded,
                )
            )
    for row in indirect_tests(catalog, selected, pairs):
        groups["indirect" if row["kind"] == "test?" else "also_via"].append(row)
    pairs.update((row["target"], row["path"]) for row in groups["indirect"])
    for row in _listed_tests(data, selected, search, briefs):
        pair = row["target"], row["path"]
        if pair not in pairs:
            pairs.add(pair)
            groups["listed"].append(row)
    return {path for _, path in pairs} & search.changed_paths


def _changes(root, data, search, selected, related, groups):
    tree = Tree(root, data["snapshot"]["head"])
    changed = (selected | related) & search.changed_paths
    paths = {p for p in changed & search.import_paths if p.isprintable() and ":" not in p}
    originals = tree.read_many(sorted(paths.intersection(tree.oids()))) if paths else {}
    for path in sorted(selected | related, key=lambda p: (not p.endswith(".py"), _test_file(p), p)):
        change = dict(kind="change", path=path, module=module_of(path, data["modules"]))
        if path not in changed:
            groups["change"].append(dict(change, kind="file", source=f"{path}:1"))
            continue
        if path in selected:
            groups["change"].append(change)
        if not path.endswith(".py"):
            continue
        for row in _symbols(root, path, search.changes.get(path), originals.get(path), change):
            if _test_file(path) and row["name"].split(".")[-1].startswith("test_"):
                groups["test_def"].append(dict(row, kind="test_def?", selected=path in selected))
            elif path in selected:
                groups["symbol"].append(row)


def _rows(root, data, catalog, search, selected, pack, args, result):
    groups = defaultdict(list)
    head = data["snapshot"]["head"]
    if pack:
        for field in pack["fields"]:
            if field["field"] in ("ACCEPTANCE", "TESTS", "CONTRACT", "REDS", "OUT OF SCOPE"):
                groups["brief"].append(
                    dict(
                        kind="brief",
                        source=f"{field['path']}:{field['line']}",
                        field=field["field"],
                        text=field["text"][:300],
                    )
                )
    for row in _plans(data, selected):
        groups["history" if row["group"] == "history" else row["kind"]].append(row)
    groups["plan"].sort(key=lambda row: row["group"] != "conflict")
    related = _test_leads(data, catalog, search, selected, pack["briefs"] if pack else (), groups)
    _changes(root, data, search, selected, related, groups)
    if args.runs:
        from scripts.atlas.test_selection import select_cases

        result["runs"] = select_cases(root, args, catalog, search, selected, groups, head)
        result["limits"] += " · rerun? one reported location per case, not proof of impact or a complete suite"

    def bind(row):
        if source := row.get("source"):
            path = source.rsplit(":", 1)[0]
            stamp = search.changes.get(path)
            if stamp and stamp not in ("absent", "linked") and path.isprintable() and ":" not in path:
                row["read"] = f"{source}@{version_for(root, head, path, stamp)}"

    for batch in groups.values():
        for row in batch:
            bind(row)
            if "via" in row:
                bind(row["via"])
    primary = (
        "change",
        "rerun",
        "plan",
        "test",
        "import",
        "symbol",
        "brief",
        "indirect",
        "files?",
        "listed",
        "test_def",
    )
    for batch in zip_longest(*(groups[key] for key in primary)):
        yield from filter(None, batch)
    yield from groups["also_via"]
    yield from groups["history"]


def _brief(row):
    kind = row["kind"]
    addr = row.get("read", row.get("source"))
    if kind == "file":
        return f"file {addr} · {row['module']}"
    if kind == "rerun?":
        return (
            f"rerun? {row['nodeid']} · {row['result']} · {row['run']} · {addr} → "
            f"{row['target_read'] or row['target_source']} · {row['basis']} {row['name'] or ''}"
            f" · files={row['files_hit']} bodies={row['bodies_hit']}"
        )
    if kind == "change":
        removed = ", ".join(row.get("removed_examples", ()))
        return f"{kind} {row['path']} · {row['module']} {row.get('ast', '')}" + (
            f" · removed {removed}" if removed else ""
        )
    if kind in ("test?", "also_via"):
        if row["basis"] == "files":
            return f"{kind} {row['path']} · FILES [{row['group']}] {addr} → {row['target']}"
        details = row.get("import_kind", "") + (" guarded" if row.get("guarded") else "")
        if via := row.get("via"):
            details += f" → {via.get('read', via['source'])} {via['import_kind']}"
            if via["guarded"]:
                details += " guarded"
            if row["via_count"] > 1:
                details += f" ({row['via_index']}/{row['via_count']})"
        return f"{kind} {addr} · {row['basis']} {details} → {row['target']}"
    if kind in ("symbol", "test_def?"):
        return f"{kind} {addr} {row['name']}" + (" · ambiguous" if row["ambiguous"] else "")
    if kind == "brief":
        return f"{row['field']} {addr} {row['text']}"
    return f"{kind} {row['plan']}#{row['task']} [{row['group']}] {addr} → {row['path']} · {row['title']}"


def _display(result, rows, args):
    def render():
        if args.format == "json":
            return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        scope = f"{result['selected_count']}/{result['changed_count']} changed" if args.changed else "file"
        lines = [
            f"worktree {result['branch']} {result['head'][:12]} · {scope}",
            f"{result['limits']} · test gaps={result['test_gaps']} · import gaps={result['import_gaps']} "
            f"· unchecked={result['unchecked']}",
        ]
        if task := result.get("task"):
            lines.append(
                f"{task['plan']}#{task['id']} [{task['group']}] · {task['title']} · gaps={result['task_gaps']}"
            )
        if "runs" in result:
            lines.append("pytest · " + json.dumps(result["runs"], ensure_ascii=False, separators=(",", ":")))
        lines.extend(_brief(row) for row in result["shown"])
        lines.append(f"omitted={result['omitted']} · context --changed --file PATH · context SYMBOL --file PATH")
        return "\n".join(map(_escaped, lines))

    result.update(shown=[], omitted=len(rows))
    for row in rows:
        result["shown"].append(row)
        result["omitted"] -= 1
        if len(render().encode()) + 1 > args.budget:
            result["shown"].pop()
            result["omitted"] += 1
            break
    output = render()
    if len(output.encode()) + 1 > args.budget:
        raise AtlasError("atlas context: increase --budget")
    return output


def render_changed(root, args):
    if not args.changed and not args.file:
        raise AtlasError("atlas context: specify SYMBOL, --file PATH or --changed")
    if not args.changed and args.task is not None:
        raise AtlasError("atlas context: --task requires SYMBOL or --changed")
    if not 512 <= args.budget <= 32000:
        raise AtlasError("atlas context: --budget 512..32000 bytes")
    options = (
        args.hint,
        args.line,
        args.observation,
        args.journal_config,
        args.journal_resolution,
    )
    if any(v is not None for v in options) or args.engine != "auto":
        raise AtlasError("atlas context: hints, engine selection and observations require SYMBOL")
    target = norm_path(args.file, root) if args.file is not None else None
    data, catalog, _, _, search = verified_inputs(root)
    snapshot = data["snapshot"]
    selected = search.changed_paths.copy()
    result = dict(
        head=snapshot["head"],
        inputs=snapshot["inputs"],
        branch=search.branch,
        scope="changes" if args.changed else "file",
        changed_count=len(selected),
        test_gaps=len(data["test_gaps"]),
        import_gaps=len(data["import_gaps"]),
        unchecked=len(search.unchecked),
        limits=("Git diff + untracked · " if args.changed else "") + "partial static candidates · tests not run",
    )
    pack = None
    if args.task is not None:
        pack = workspace_task(root, args.task, data)
        selected.intersection_update(row["path"] for row in pack["declared"])
        result.update(task=pack["task"], task_gaps=pack["gaps"])
    if not args.changed:
        if target not in search.import_paths:
            raise AtlasError("atlas context: --file requires a Git-visible Python source")
        selected = {target}
    elif target is not None:
        selected.intersection_update({target})
        if not selected:
            raise AtlasError("atlas context: --file outside the selected Git changes")
    rows = list(_rows(root, data, catalog, search, selected, pack, args, result))
    result.update(selected_count=len(selected), counts=Counter(row["kind"] for row in rows))
    stamp, current = _capture(root, resolve(root, "HEAD"))
    if stamp != snapshot["inputs"] or current.changed_paths != search.changed_paths:
        raise AtlasError("atlas context: worktree changed, repeat lookup")
    return _display(result, rows, args)
