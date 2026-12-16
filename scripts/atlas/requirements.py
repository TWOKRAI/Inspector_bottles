"""Пилот проверки одного критерия в заданном наборе документов.

Purpose: связать Req и Task с точными изменениями Python и отдельными сообщениями о запуске.
Public API: requirement.
Stability: lite
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from scripts.atlas import views
from scripts.atlas.adapters.plans import requirements_for
from scripts.atlas.build import build
from scripts.atlas.codemap import is_test
from scripts.atlas.trace import _worktree
from scripts.atlas.tree import AtlasError, Tree, resolve

__all__ = ["requirement", "worktree_observations"]

_RUN_FIELDS = (
    "id",
    "project",
    "sha",
    "requirement",
    "digest",
    "task",
    "test",
    "command",
    "environment",
    "result",
    "protocol",
)


def _identity(run, project, counts):
    if not all(isinstance(run.get(key), str) and run[key].strip() for key in ("project", "sha", "id")):
        return "incomplete"
    if run["project"] != project:
        return "other_project"
    if counts[run["id"]] != 1:
        return "duplicate_run"
    return None


def worktree_observations(root: Path, project: str, runs: tuple[dict, ...], test: str | None = None) -> dict:
    """Без связи с Req наблюдение ограничивается конкретным случаем pytest."""
    from scripts.atlas.pytest_runs import differences, snapshot, status

    paths = {}
    limits = {} if any("line_trace" in r for r in runs) else None
    current = snapshot(root, paths, limits=limits)
    counts = Counter(r["id"] for r in runs if isinstance(r.get("id"), str))
    observations = []
    results = Counter()
    for run in runs:
        state = _identity(run, project, counts) or status(run, current, limits=limits)
        cases = run.get("tests")
        if not isinstance(cases, list) or not all(isinstance(case, dict) for case in cases):
            raise AtlasError("atlas requirement: expected record-pytest sessions for --worktree")
        selected = [c for c in cases if test is None or test in (c.get("nodeid"), c.get("test"))]
        if state == "matched":
            results.update(c["result"] for c in selected if c["phases"])
        diff = {}
        if state in ("stale", "configuration_changed", "environment_changed", "unstable_run"):
            diff = differences(run, current, paths)
        compact = {key: value for key, value in run.items() if key != "source_files"}
        observations.append({**compact, "status": state, "tests": selected, "differences": diff})
    return {
        "schema": 1,
        "evidence": "pytest_worktree",
        "snapshot": {"project": project, **current},
        "runs": observations,
        "matched_results": dict(results),
        "reported": "unverified",
        "gaps": ["no_requirement_link"] + ([] if results else ["no_matching_run"]),
    }


def _observations(runs: tuple[dict, ...], project: str, sha: str, chains: list[dict]) -> list[dict]:
    """Данные передаёт вызывающий. Не исполняем команды и не открываем адреса протоколов."""
    indexed = {chain["id"]: chain for chain in chains}
    counts = Counter(r["id"] for r in runs if isinstance(r.get("id"), str))
    observations = []
    for run in runs:
        fields = {key: run.get(key) for key in _RUN_FIELDS}
        if not all(isinstance(v, str) and v.strip() for v in fields.values()) or type(run.get("clean")) is not bool:
            state = "incomplete"
        elif identity := _identity(run, project, counts):
            state = identity
        elif run["requirement"] not in indexed:
            state = "other_requirement"
        elif not (criterion := indexed[run["requirement"]]["criterion"]):
            state = "unresolved_requirement"
        elif run["digest"] != criterion["digest"]:
            state = "criterion_changed"
        elif run["sha"] != sha:
            state = "stale"
        elif not run["clean"]:
            state = "dirty_run"
        elif not any(
            t["id"] == run["task"] and any(test["symbol"] == run["test"] for test in t["tests"])
            for t in indexed[run["requirement"]]["tasks"]
        ):
            state = "unlinked_test"
        elif run["result"] not in ("passed", "failed"):
            state = "unknown_result"
        else:
            state = "matched"
        observations.append({**fields, "clean": run.get("clean"), "status": state})
    return observations


def _category(path: str, name: str, kind: str) -> str | None:
    if not is_test(path):
        return "changes"
    if name.rpartition(".")[2].startswith("test_") and kind in ("method", "function"):
        return "tests"
    return None


def _changes(tree: Tree, by_commit: dict[str, str], gaps: list[str]) -> dict[str, dict]:
    """Только однозначные Task и определения с непрерывной историей до выбранного снимка."""
    tasks = defaultdict(lambda: {"changes": [], "tests": []})
    history = views._changed_symbols(tree, sorted(by_commit), None, gaps)
    paths = {s["path"] for group in history.values() for s in group}
    blobs = tree.read_many(sorted(paths.intersection(tree.oids())))
    spans = {path: views._spans(blob) or {} for path, blob in blobs.items() if blob is not None}
    lineage = {}
    for sha, group in sorted(history.items()):
        for s in group:
            path, name = s["path"], s["qualname"]
            current = spans.get(path, {}).get(name, [])
            if s["side"] != "after" or not s["unique"] or len(current) != 1 or current[0][3] != s["kind"]:
                continue
            key = _category(path, name, s["kind"])
            if not key:
                continue
            symbol = f"{path}::{name}"
            if symbol not in lineage:
                record = {"path": path, "id": symbol, "kind": s["kind"], "status": {}}
                matches = views._changed_symbols(tree, [], record, gaps)
                lineage[symbol] = {
                    commit for commit, facts in matches.items() if any(f["matches_target"] for f in facts)
                }
            if sha in lineage[symbol]:
                tasks[by_commit[sha]][key].append(
                    {"symbol": symbol, "line": current[0][0], "commit": sha, "ranges_at_commit": s["ranges"]}
                )
    return tasks


def requirement(
    con: sqlite3.Connection,
    root: Path,
    ref: str,
    main_ref: str,
    *,
    project: str,
    documents: tuple[str, ...],
    req_id: str | None = None,
    symbol: str | None = None,
    runs: tuple[dict, ...] = (),
) -> dict:
    """Схема 1. В обоих направлениях читаем один Git SHA. Ни один запуск не закрывает задачу."""
    if not project.strip() or not documents or (req_id is None) == (symbol is None):
        raise AtlasError("atlas requirement: specify project, documents and exactly one id or symbol")
    if req_id is not None and not re.fullmatch(r"[A-Z][A-Z0-9_-]*", req_id):
        raise AtlasError("atlas requirement: invalid id")
    if symbol is not None and not re.fullmatch(r".+\.py::[^:]+", symbol):
        raise AtlasError("atlas requirement: expected path.py::qualname")
    sha = resolve(root, ref)
    tree = Tree(root, sha)
    definitions, refs, findings = requirements_for(tree, documents)
    gaps: list[str] = []
    incomplete = any(f.code in ("REQ_DOC_MISSING", "REQ_MALFORMED") and f.node.startswith("doc:") for f in findings)
    if incomplete:
        gaps.append("incomplete_documents")
    affected = {r["task"] for r in refs if req_id is None or r["id"] == req_id}
    single = {}
    if affected:
        bid = build(con, root, sha, main_ref)
        single = {c: task for c, task in views._single_task_commits(con, bid) if task in affected}
    # Символ выбирает ID требований. Для каждого ID нужны ВСЕ задачи, включая
    # независимую проверку из другого коммита с противоположным результатом.
    matched_tasks = set()
    if symbol is not None:
        path, _, name = symbol.partition("::")
        if path not in tree.oids():
            raise AtlasError(f"atlas requirement: file not found: {path}")
        entries = (views._spans(tree.read(path)) or {}).get(name, [])
        if len(entries) != 1:
            raise AtlasError(f"atlas requirement: missing or ambiguous symbol: {symbol}")
        record = {"path": path, "id": symbol, "kind": entries[0][3], "status": {}}
        history = views._changed_symbols(tree, [], record, gaps)
        if _category(path, name, entries[0][3]):
            matched_tasks = {
                single[c]
                for c, facts in history.items()
                if c in single and any(f["matches_target"] and f["unique"] and f["side"] == "after" for f in facts)
            }
        ids = sorted({r["id"] for r in refs if r["task"] in matched_tasks})
        affected = {r["task"] for r in refs if r["id"] in ids}
        single = {c: task for c, task in single.items() if task in affected}
    else:
        ids = [req_id]
    evidence = _changes(tree, single, gaps)
    if not ids:
        gaps.append("no_requirement_for_symbol")
    paths = set(documents)
    if symbol:
        paths.add(symbol.partition("::")[0])
    chains = []
    for ident in ids:
        matches = [d for d in definitions if d["id"] == ident]
        criterion = matches[0] if len(matches) == 1 and not incomplete else None
        if len(matches) != 1:
            gaps.append(("duplicate_id:" if matches else "unknown_id:") + ident)
        tasks = []
        linked = [r for r in refs if r["id"] == ident and r["task"] in affected]
        for task in sorted({r["task"] for r in linked}):
            addresses = [r for r in linked if r["task"] == task]
            paths.update(r["path"] for r in addresses)
            data = evidence[task]
            for key in ("changes", "tests"):
                paths.update(item["symbol"].partition("::")[0] for item in data[key])
                if not data[key]:
                    gaps.append(f"no_{key}:{task}")
            tasks.append({"id": task, "refs": addresses, **data})
        if not tasks:
            gaps.append("no_task:" + ident)
        chains.append(
            {
                "id": ident,
                "criterion": criterion,
                "tasks": tasks,
                "implementation_found": any(t["changes"] for t in tasks),
            }
        )
        if not criterion:
            chains[-1]["candidates"] = matches
    observations = _observations(runs, project, sha, chains)
    for chain in chains:
        results = {r["result"] for r in observations if r["status"] == "matched" and r["requirement"] == chain["id"]}
        chain["reported"] = "conflicting" if len(results) > 1 else next(iter(results), "unverified")
    stale, worktree = _worktree(root, sha, paths)
    return {
        "schema": 1,
        "evidence": "external_report",
        "snapshot": {"project": project, "sha": sha, "documents": list(documents)},
        "symbol": symbol,
        "matched_tasks": sorted(matched_tasks),
        "chains": chains,
        "runs": observations,
        "findings": [vars(f) for f in findings],
        "gaps": sorted(set(gaps)),
        "worktree": worktree,
        "stale": stale,
    }
