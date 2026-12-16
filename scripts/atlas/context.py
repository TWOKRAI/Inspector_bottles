"""A change-oriented view over the same worktree evidence as focus, pack and read."""

from __future__ import annotations

import ast
import json
from collections import Counter, defaultdict
from itertools import zip_longest

from scripts.atlas.criteria import compare, examples
from scripts.atlas.line_evidence import assess, line_roles, linked_checks
from scripts.atlas.reading import _escaped
from scripts.atlas.scan import ImportIndex, collect_imports
from scripts.atlas.task_context import workspace_task
from scripts.atlas.tree import AtlasError, git
from scripts.atlas.workspace import _file_hints, _preview, _related_issues, _test_evidence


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
    pack = workspace_task(files.root, args.task, args.workspace_data)
    if pack["snapshot"]["inputs"] != stamp:
        raise AtlasError("atlas context: task snapshot changed")
    task = dict(
        pack["task"],
        gaps=pack["gaps"],
        declared_count=len(pack["declared"]),
        definition_listed=None if path is None else path in {r["path"] for r in pack["declared"]},
    )
    items = []
    for field in pack["fields"]:
        if field["field"] in ("CONTRACT", "ACCEPTANCE", "TESTS", "REDS", "OUT OF SCOPE"):
            files.text(field["path"])
            source = f"{field['path']}:{field['line']}"
            if args.runs and field["field"] == "ACCEPTANCE":
                for number, line in enumerate(field["lines"], field["line"]):
                    for example in examples(line, files.definition_name):
                        address = f"{field['path']}:{number}"
                        files.criteria.append(
                            dict(
                                kind="criterion?",
                                origin="ACCEPTANCE",
                                source=address,
                                read=files.address(address),
                                **example,
                            )
                        )
            items.append(
                dict(
                    kind="brief",
                    source=source,
                    read=files.address(source),
                    label=field["field"] + " · " + _preview(field["text"], size=260),
                )
            )
    return task, items


def _doc_hints(args, module, files, search):
    """Include terms from the user's question even when Markdown omits the symbol."""
    from scripts.atlas.doc_search import search_docs

    documents = [d for d in args.workspace_data["documents"] if d["path"] in search.paths]
    hits, _ = search_docs(files.root, documents, module, args.hint, None)
    sources = {}
    for hit in hits:
        path = hit["path"]
        if path not in sources:
            sources[path] = files.hint_lines(path, set())
        lines = sources[path]
        if not lines:
            continue
        line = hit["match_line"]
        source = f"{path}:{line}"
        yield dict(
            kind="doc?",
            module=module,
            source=source,
            read=files.address(source),
            label=hit["excerpt"],
            section=hit["section"],
            match=hit["match"],
            terms=hit["terms"],
            forms=hit["forms"],
            end_line=hit["end_line"],
        )


def _line_sources(kind, path, version, lines, first, counts):
    """Share source once across parameters. Each range also opens the intervening code in read."""
    numbers = sorted(counts)
    start = 0
    while start < len(numbers):
        batch = [n for n in numbers[start : start + 8] if n - numbers[start] <= 80]
        source = f"{path}:{batch[0]}-{batch[-1]}"
        yield dict(
            kind=kind,
            source=source,
            read=f"{source}@{version}",
            label="reported lines · linked cases per line",
            rows=[dict(line=n, cases=counts[n], text=_clip_line(lines[n - first])) for n in batch],
        )
        start += len(batch)


def _clip_line(text):
    return text if len(text) <= 240 else text[:239] + "…"


def _measured(args, files, target):
    path = target[0]
    lines = files.text(path)
    roles = line_roles(files.definition, lines)
    summary, links = _test_evidence(files.root, args.project, args.runs, args.test_catalog, target=target, roles=roles)
    checks = linked_checks(files, path, links.values())
    rows = []
    target_counts = Counter()
    tests = {}
    for card in links.values():
        source = f"{card['path']}:{card['line']}"
        code = card["code"].removesuffix("\n").split("\n")
        first = card["first"]
        counts = Counter()
        for case in card["cases"]:
            file_lines = case["test_lines"]
            case["test_lines"] = [n for n in file_lines if first <= n < first + len(code)]
            counts.update(case["test_lines"])
            target_counts.update(case["lines"])
            rows.append(
                dict(
                    kind="line_hit",
                    label="pytest call",
                    source=source,
                    read=f"{source}@{card['version']}",
                    target_read=files.address(f"{target[0]}:{case['lines'][0]}"),
                    module=card["module"],
                    expected=card["expected"],
                    **assess(roles, case, checks[card["path"]].get(card["line"]), file_lines=file_lines),
                    **case,
                )
            )
        tests[source] = _line_sources("test_code", card["path"], card["version"], code, first, counts)
    summary["unlinked_cases"] = sum(s.get("intersections", 0) for s in summary["sessions"]) - len(rows)
    summary["linked_results"] = Counter(row["result"] for row in rows)
    summary["signals"] = Counter(row["signal"] for row in rows)
    summary["result_review"] = Counter(reason for row in rows for reason in row["result_review"])
    if len(summary["sessions"]) > 1:
        repeats = [r["repeat"] for r in rows if "repeat" in r]
        summary["repeated_hits"] = len(repeats)
        summary["varying_hits"] = sum("different_run" in r for r in repeats)
        summary["varying_body_hits"] = sum(r["same_body"] < r["measured"] for r in repeats)
    priority = {"assert_call": 0, "body_with_check": 1, "body_only": 2, "checks_unknown": 2}
    rows.sort(key=lambda r: (r["result"] != "failed", r["result"] == "passed", priority.get(r["signal"], 3)))
    implementation = []
    if target_counts:
        implementation = list(_line_sources("target_code", path, files.versions[path], lines, 1, target_counts))
    ordered = dict.fromkeys(row["source"] for row in rows)
    examples = [item for batch in zip_longest(*(tests[key] for key in ordered)) for item in batch if item]
    return summary, rows, implementation, examples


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
    if args.runs and meta["status"] != "located":
        raise AtlasError("atlas context: --runs needs one definition, refine --file or Class.method")
    if meta["status"] == "located":
        path = groups["definition"][0]["source"].rsplit(":", 1)[0]
        unit = meta["module"]
        if args.runs:
            first, last = meta["body_span"]
            if args.line is not None:
                if not first <= args.line <= last:
                    raise AtlasError("atlas context: --line outside the selected body")
                first = last = args.line
            result["runs"], groups["line_hit"], groups["target_code"], groups["test_code"] = _measured(
                args, files, (path, first, last)
            )
            result["runs"]["span"] = [first, last]
            result["evidence"] = "worktree_static_and_reported_lines"
        if args.hint and args.hint.strip():
            owners = dict.fromkeys([unit, *(hit["module"] for hit in groups["line_hit"])])
            hints = [_doc_hints(args, owner, files, search) for owner in owners]
            by_source = {}
            for batch in zip_longest(*hints):
                for hit in batch:
                    if hit:
                        by_source.setdefault(hit["source"], hit)
            for hit in groups["doc?"]:
                by_source.setdefault(hit["source"], hit)
            groups["doc?"] = list(by_source.values())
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
        for hint in _file_hints(data, path):
            source = hint["source"]
            files.text(source.rsplit(":", 1)[0])
            label = f"{hint['plan']}#{hint['task']} [{hint['group']}] · verify brief"
            groups["files?"].append(dict(kind="files?", source=source, read=files.address(source), label=label))
        for issue in _related_issues(data, path=path, module=unit):
            label = issue["code"]
            if issue.get("brief_status"):
                label += f" · {issue['task']} {issue['task_status']} vs {issue['brief_status']} · {issue['target']}"
            groups["issue"].append(dict(kind="issue", source=issue["source"], label=label, issue=issue))
    from scripts.atlas.journal import PORT, selection

    if any(item.get("contract") == PORT for item in groups["contract"]):
        result["dynamic"] = selection(args, files, search, groups)
    elif args.journal_config or args.observation or args.journal_resolution:
        raise AtlasError("atlas context: journal selection requires an unambiguous IJournalStorage source")
    if args.task:
        result["task"], groups["brief"] = _task(args, files, meta["inputs"], path)
    if args.runs and files.criteria:
        pairs = groups["criterion?"] = list(compare(files.criteria, groups["line_hit"], files))
        result["runs"]["criteria"] = Counter(item["status"] for item in pairs)
    result["counts"] = dict(Counter({k: len(v) for k, v in groups.items() if v}))
    total = sum(result["counts"].values())
    result["limits"] = [
        "Static, partial. Verify runtime wiring and the behaviour of each implementation.",
        "Mentions and test candidates do not prove calls, coverage or a passing run.",
    ]
    if not groups.get("test?") and not groups["line_hit"]:
        result["limits"].append("No matching test identified. Check inherited suites and integration tests.")
    if args.runs:
        result["limits"].append(
            "line_hit: pytest call. Declarations can run at import. assert_call: static import match. "
            "Result paths are static leads per case. Counts before budget. No proof of a call, "
            "assertion execution or correctness. Missing hits are inconclusive."
        )
    if not groups.get("contract"):
        result["limits"].append("No contract identified. Inspect factories, configuration and structural peers.")
    if groups["criterion?"]:
        result["limits"].append(
            "criterion? compares example syntax only. Verify symbol, scope, outcome and code. "
            "Different expectations or missing evidence do not establish contradictions or gaps."
        )
    if isinstance(result["dynamic"], dict):
        if result["dynamic"].get("resolution"):
            result["limits"].append(
                "Journal: supplied resolution report only. Check opening failures and actual fallback."
            )
        else:
            result["limits"].append(
                "Journal: supplied layer only. Check recipe overrides, fallback and opening failures."
            )
    result["next"] = "read path:line@version · pack PLAN#ID --worktree · trace/impact use Git revisions"

    def display():
        result["omitted"] = total - len(result["shown"])
        if args.runs:
            visible = Counter(row["result"] for row in result["shown"] if row["kind"] == "line_hit")
            result["runs"]["hidden_results"] = result["runs"]["linked_results"] - visible
        if args.format == "json":
            return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        mode = "static + supplied reports · tests not run by context" if args.runs else "static · tests not run"
        lines = [f"worktree {result['branch']} {meta['head'][:12]} · {meta['status']} · {mode}"]
        if args.runs:
            lines.append("pytest · " + json.dumps(result["runs"], ensure_ascii=False, separators=(",", ":")))
        if path:
            lines.append(f"{meta['module']} · {result['purpose']} · modules.yaml / roots")
            lines.append(
                f"FILES {meta['plans']} · open={meta['open_links']} conflicts={meta['conflicts']} "
                f"issues={len(groups['issue'])} "
                f"index_gaps={meta['index_gaps']} · module tests={result['module_tests']} "
                f"test_gaps={result['module_test_gaps']} import_gaps={result['import_gaps']}"
            )
        if args.task:
            task = result["task"]
            lines.append(
                f"{task['plan']}#{task['id']} [{task['status']}/{task['group']}] "
                f"definition_listed={task['definition_listed']} · {task['title']} · gaps={task['gaps']}"
            )
        dynamic = result["dynamic"]
        if isinstance(dynamic, dict):
            lines.append(
                f"journal={dynamic['status']} {dynamic.get('reason', '')} · default={dynamic.get('default_storage')} "
                f"· dispatch={dynamic['dispatch_found']} · observation={dynamic['observation']['status']}"
            )
            if resolution := dynamic.get("resolution"):
                lines.append(
                    f"resolution={resolution['status']} · rejected={resolution.get('rejected_count')} "
                    f"· fallback={resolution.get('fallback')} "
                    f"· fallback_default={resolution.get('fallback_default_storage')}"
                )
            obs = dynamic["observation"]
            if "run_id" in obs:
                lines.append(
                    f"Reported run only · {obs['instance']} / {obs['run_id']} · {obs.get('branch', 'layer')} "
                    f"· {obs['storage']} "
                    f"→ {obs['implementation']} · {obs['protocol']}"
                )
        lines.extend(result["limits"])
        for item in result["shown"]:
            line = f"{item['kind']} {item.get('read', item['source'])} {item['label']}"
            if item.get("forms"):
                line += " · forms? " + ", ".join(item["forms"])
            if item["kind"] == "criterion?":
                line += f" · {item['origin']} {item['status']}"
                if "check_read" in item:
                    line += f" · {item['nodeid']} {item['result']} {item['run']} · {item['expression']}"
                    line += f" · {item['call_read']} → {item['check_read']} · {item['target_read']}"
                    if helper := item.get("helper"):
                        line += f" helper={helper['name']}:{helper['lines']}"
            if item["kind"] == "line_hit":
                line += f" {item['nodeid']} · {item['result']} · {item['run']} · {item['target_read']}"
                line += f" · lines={item['lines']} test_lines={item['test_lines']}"
                line += f" · {item['signal']} roles={item['roles']}"
                line += f" checks={item['check_lines']} assert_calls={item['assert_calls']}"
                if item["result_review"]:
                    line += f" · review={item['result_review']}"
                for link in item["result_checks"]:
                    line += f" · result? call={link['call']} via={link['via']} check={link['check']}"
                    line += f" {link['kind']} {link.get('selector', '')} {link['expression']}"
                    if helper := link.get("helper"):
                        line += f" helper={helper['name']}:{helper['lines']}"
                if "repeat" in item:
                    line += f" repeat={item['repeat']}"
                if item["expected"]:
                    line += " · static · " + " / ".join(item["expected"][:2])
            if item["kind"] in ("target_code", "test_code"):
                lines.append(line)
                lines.extend(f"  {r['line']} ×{r['cases']} | {r['text']}" for r in item["rows"])
                continue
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
        "criterion?",
        "line_hit",
        "doc?",
        "target_code",
        "test_code",
        "conflict",
        "contract",
        "dispatch",
        "resolver",
        "storage",
        "wiring?",
        "implementation",
        "implementation?",
        "branch?",
        "issue",
        "files?",
        "brief",
        "test?",
        "suite?",
        "plan",
        "factory?",
        "hint?",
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
