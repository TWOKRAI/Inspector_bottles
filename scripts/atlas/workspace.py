"""Общий локальный справочник модулей, документов и намерений из брифов.

Purpose: одна выборка plans_progress с готовыми якорями и отдельной пометкой рабочей копии.
Public API: build_workspace, main.
Stability: lite
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from scripts.atlas import freshness as snapshots
from scripts.atlas.adapters.plans import PLANS_PROGRESS, PLANS_TIMEOUT
from scripts.atlas.modules import load_modules, norm_path
from scripts.atlas.tree import AtlasError, git_z, resolve

__all__ = ["build_workspace", "configure", "main", "run"]


class SearchInputs:
    """Names and changed contents captured by the same Git calls used for freshness."""

    def __init__(self):
        self.changes = {}
        self.changed_paths = set()
        self.paths = set()
        self.untracked = set()
        self.unchecked = set()
        self.cache_tracked = False


def _git_inputs(root: Path, head: str, include_tracked: bool) -> tuple[list[str], list[str]]:
    """Read both lists independently. Do not refresh the user's index during a lookup."""
    flags = ("-v", "--cached") if include_tracked else ()
    with ThreadPoolExecutor(max_workers=1) as pool:
        diff = pool.submit(git_z, root, "--no-optional-locks", "diff", "--no-renames", "--name-only", "-z", head)
        entries = git_z(root, "--no-optional-locks", "ls-files", *flags, "--others", "--exclude-standard", "-z")
        return diff.result(), entries


def _fingerprint(root: Path, head: str, search: SearchInputs | None = None) -> str:
    """Track local inputs that can change without moving HEAD, including new files."""
    tracked, entries = _git_inputs(root, head, True)
    return snapshots.inputs(root, head, tracked, entries, search or SearchInputs())


def _capture(root, head):
    search = SearchInputs()
    return _fingerprint(root, head, search), search


def ensure_workspace(root, *, refresh=True):
    """Return only verified bytes, automatically recovering stale or incomplete publications."""
    return verified_inputs(root, refresh=refresh)[:4]


def verified_inputs(root, *, refresh=True):
    """Keep the live path inventory paired with the exact snapshot it verified."""
    inspection = snapshots.inspect(root, _capture)
    info, data, catalog, search = inspection
    reason = info["status"]
    if reason != "current" and refresh:
        _build_from_inputs(root, inspection)
        info, data, catalog, search = snapshots.inspect(root, _capture)
        if info["status"] != "current":
            raise AtlasError("atlas: inputs changed during refresh, repeat query")
    if data is None:
        raise AtlasError(f"atlas: {reason} snapshot, run doctor --repair")
    return data, catalog, info, reason, search


def doctor(root, args):
    from scripts.atlas.focus_index import health

    inspection = snapshots.inspect(root, _capture)
    info, data, _, search = inspection
    focus = health(root, info["current_head"], search)
    previous = info["status"]
    if args.repair:
        if previous != "current":
            _build_from_inputs(root, inspection)
            info, data, _, search = snapshots.inspect(root, _capture)
        if focus["status"] == "unavailable":
            from scripts.atlas.focus_index import build

            build(root)
            focus = health(root, info["current_head"], search)
    if resolve(root, "HEAD") != info["current_head"] or _fingerprint(root, info["current_head"]) != info["inputs"]:
        raise AtlasError("atlas doctor: inputs changed, repeat query")
    info.update(
        root=str(root),
        previous=previous,
        focus=focus,
        external_signals="at_build_time",
        runs="not_observed",
        checked_at=datetime.now().astimezone().isoformat(timespec="seconds"),
    )
    if data is not None:
        info["issues"] = data["issues"]
        info["coverage"] = dict(
            issues=len(data["issues"]),
            plan_gaps=len(data["gaps"]),
            test_gaps=len(data["test_gaps"]),
            import_gaps=len(data.get("import_gaps", ())),
        )
        gaps = data["gaps"]
        info["plan_gaps"] = {
            "by_reason": Counter(g["reason"] for g in gaps),
            "by_group": Counter(g.get("group", "unknown") for g in gaps),
            "by_brief": Counter(b["detail"] for g in gaps for b in g.get("briefs", [])),
            "with_file_hints": sum(any(b["hints"] for b in g.get("briefs", [])) for g in gaps),
        }
    ok = info["status"] == "current" and focus["status"] != "unavailable"
    if args.format == "json":
        print(_json(info))
    else:
        print(f"workspace {info['status']} · {info['branch']} {info['current_head'][:12]} · {root}")
        print(f"focus {focus} · external signals at build time · tests not run")
        if data:
            print(f"built {info['snapshot']['built_at']} · {info['coverage']}")
            print(f"plan gaps · {_json(info['plan_gaps'])}")
        if info["changed"]:
            print("changed " + ", ".join(info["changed"]))
        if not ok:
            print("atlas doctor --repair")
    return 0 if ok else 1


def _overlaps(links: list[dict]) -> list[dict]:
    owners = defaultdict(set)
    for link in links:
        if link["group"] not in ("history", "conflict"):
            for name in link["files"]:
                owners[link["module"], name].add(link["anchor"])
    return [
        {"module": module, "file": path, "anchors": sorted(keys)}
        for (module, path), keys in sorted(owners.items())
        if len(keys) > 1
    ]


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")


def _page(original: str, data: dict, pages: dict[str, str], test_blocks: dict[str, str]) -> str:
    """Only add a view if the source HTML still provides its expected navigation."""
    js = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")
    css = Path(__file__).with_suffix(".css").read_text(encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
    policy = (
        f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; "
        "base-uri 'none'; form-action 'none'"
    )
    tab = (
        '<input type="radio" name="tab" id="tab-atlas" checked>'
        f'<label for="tab-atlas">Модули · {len(data["modules"])}</label>'
    )
    pane = (
        '<section id="atlas"><aside id="rail"><input type="search" id="lookup" autocomplete="off" '
        'aria-label="Найти модуль, план, задачу или документ" placeholder="Поиск по Атласу">'
        '<div id="shortcuts"></div><div id="directory"></div></aside>'
        '<div id="detail"></div></section>'
    )
    inserts = [
        (
            '<meta charset="utf-8">',
            f'<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{policy}">',
        ),
        ("</style>", css + "</style>"),
        ('id="tab-queue" checked', 'id="tab-queue"'),
        ('<nav class="tabs">', '<nav class="tabs">' + tab),
        ("</header>", "</header>" + pane),
        (
            "</body>",
            f'<script type="application/json" id="atlas-data">{_json(data)}</script>'
            f'<script type="application/json" id="atlas-tests">{_json(test_blocks)}</script>'
            f'<script type="application/json" id="atlas-docs">{_json(pages)}</script><script>{js}</script></body>',
        ),
    ]
    for token, value in inserts:
        if original.count(token) != 1:
            raise AtlasError(f"atlas: unexpected plans_progress template: {token}")
        original = original.replace(token, value, 1)
    return original.replace("<title>Прогресс планов</title>", "<title>Атлас · Система и планы</title>").replace(
        "<h1>Прогресс планов</h1>", "<h1>Атлас <span>Система и планы</span></h1>"
    )


def _test_blocks(tests: list[dict], sources: dict) -> tuple[dict, dict]:
    grouped = defaultdict(list)
    for test in tests:
        grouped[test["module"]].append({**test, "code": sources[test["id"]]})
    blocks = {
        key: base64.b64encode(gzip.compress(_json(rows).encode(), compresslevel=4, mtime=0)).decode()
        for key, rows in grouped.items()
    }
    return blocks, {key: len(rows) for key, rows in grouped.items()}


def _unpack(packed):
    return json.loads(gzip.decompress(base64.b64decode(packed))) if packed else []


def _report_cards(catalog, cases):
    """The definition path, unlike the pytest nodeid, also works for inherited suites."""
    owners = catalog.get("test_owners")
    needed = None
    if owners is not None:
        paths = {test.rpartition("::")[0] for test, _ in cases if test}
        if paths <= owners.keys():
            needed = {owners[path] for path in paths}
    for key, packed in catalog["blocks"].items():
        if needed is None or key in needed:
            yield from _unpack(packed)


def _test_evidence(root, project, reports, catalog, *, target=None, roles=None, select=None):
    """Keep local observations separate from reusable static blocks."""
    from scripts.atlas.pytest_runs import load_runs
    from scripts.atlas.requirements import worktree_observations

    runs = tuple(run for path in reports for run in load_runs(path))
    report = worktree_observations(root, project, runs)
    cases = defaultdict(list)
    repeats = defaultdict(list)
    sessions = []
    for run in report["runs"]:
        summary = {"status": run["status"], "cases": len(run["tests"])}
        if run["differences"]:
            summary["differences"] = run["differences"]
        if run["status"] == "unstable_run":
            summary["changed"] = run["changed"]
        if isinstance(run.get("id"), str):
            summary["id"] = run["id"]
        sessions.append(summary)
        if run["status"] != "matched":
            continue
        if isinstance(run.get("started"), str):
            summary["started"] = run["started"]
        summary["exitcode"] = run["exitcode"]
        summary["results"] = Counter(c["result"] for c in run["tests"] if c["phases"])
        summary["not_started"] = len(run["tests"]) - sum(summary["results"].values())
        if target or select:
            summary["trace"] = run.get("line_trace")
            summary["measured_calls"] = sum("lines" in case for case in run["tests"])
            summary["intersections"] = 0
        for case in run["tests"]:
            if not case["phases"]:
                continue
            hit = {"run": run["id"], **{k: case.get(k) for k in ("nodeid", "parameter_id", "result")}}
            if select:
                details = select(case)
                if not details:
                    continue
                hit.update(details)
                summary["intersections"] += 1
            if target:
                path, first, last = target
                lines = [n for n in case.get("lines", {}).get(path, ()) if first <= n <= last]
                if len(runs) > 1 and "lines" in case:
                    key = (case["nodeid"], case.get("test"), case.get("line"), case.get("parameter_id"))
                    repeats[key, summary["trace"]["version"]].append((hit, tuple(lines)))
                if not lines:
                    continue
                hit["lines"] = lines
                # The pytest collector may live elsewhere. Keep the defining file until
                # the catalog supplies the actual boundaries of this test.
                hit["test_lines"] = case["lines"].get((case.get("test") or "").partition("::")[0], ())
                summary["intersections"] += 1
            cases[case.get("test"), case.get("line")].append(hit)
    if repeats:
        from scripts.atlas.line_evidence import compare_measurements

        for observations in repeats.values():
            compare_measurements(observations, roles)
    links = {}
    if cases:
        for card in _report_cards(catalog, cases):
            address = f"{card['path']}::{card['name']}", card.get("definition_line", card["line"])
            if address in cases:
                links[card["id"]] = {"module": card["module"], "cases": cases[address]}
                if select:
                    links[card["id"]].update(path=card["path"], line=card["line"])
                if target:
                    links[card["id"]].update({k: card[k] for k in ("path", "line", "expected", "version", "code")})
                    links[card["id"]]["first"] = address[1]
    return {
        "project": project,
        "reported": report["reported"],
        "sessions": sessions,
        "linked_cases": sum(len(link["cases"]) for link in links.values()),
    }, links


def build_workspace(root: Path, *, project=None, reports=()) -> dict:
    root = root.resolve()
    return _build_from_inputs(root, snapshots.inspect(root, _capture), project=project, reports=reports)


def _build_from_inputs(root, inspection, *, project=None, reports=()):
    """Use the initial inspection as the build's starting point. Verify again before publication."""
    from scripts.atlas.consistency import findings
    from scripts.atlas.import_leads import imports, intermediate_imports
    from scripts.atlas.manual import build_manual
    from scripts.atlas.plan_index import build_plan_index
    from scripts.atlas.test_catalog import build_tests

    info, previous, catalog, search = inspection
    head, stamp = info["current_head"], info["inputs"]
    with tempfile.TemporaryDirectory(prefix="atlas-plans-") as directory:
        path = Path(directory) / "plans.html"
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(PLANS_PROGRESS),
                "--root",
                str(root),
                "--json",
                "--html",
                str(path),
            ],
            capture_output=True,
            timeout=PLANS_TIMEOUT,
        )
        if proc.returncode:
            raise AtlasError(proc.stderr.decode("utf-8", "replace"))
        original = path.read_text(encoding="utf-8")
        plans = json.loads(proc.stdout)
    data = build_plan_index(root, plans)
    rows = load_modules(root / "modules.yaml")
    documents, pages = build_manual(root, rows, visible=search.paths)
    prior = previous["snapshot"]["parts"] if previous else {}
    same_index = all(prior.get(k) == search.parts[k] for k in ("checkout", "generator", "import_paths"))
    reuse = same_index and all(prior.get(k) == search.parts[k] for k in ("tests", "modules"))
    if reuse:
        blocks, counts, test_gaps = catalog["blocks"], previous["test_counts"], previous["test_gaps"]
        test_imports = catalog["test_imports"]
        test_owners = catalog.get("test_owners")
    else:
        from scripts.atlas.reading import version_for
        from scripts.atlas.scan import ImportIndex

        index = ImportIndex(search.import_paths)
        test_imports = defaultdict(list)

        def remember_imports(path, tree):
            if path not in search.import_paths:
                raise AtlasError("atlas: inputs changed during build, rebuild workspace")
            for target, line, kind, guarded in imports(index, path, tree):
                test_imports[target].append([path, line, kind, guarded])

        tests, sources, test_gaps = build_tests(root, rows, on_test_file=remember_imports)
        for test in tests:
            path = test["path"]
            stamp_at_capture = search.changes.get(path)
            if not stamp_at_capture or stamp_at_capture in ("absent", "linked"):
                raise AtlasError("atlas: inputs changed during build, rebuild workspace")
            test["version"] = version_for(root, head, path, stamp_at_capture)
        blocks, counts = _test_blocks(tests, sources)
        # Ownership is resolved once per defining file, including shared suites.
        test_owners = {}
        for test in tests:
            if test_owners.setdefault(test["path"], test["module"]) != test["module"]:
                raise AtlasError("atlas: inconsistent test file ownership")
    intermediates, data["import_gaps"] = intermediate_imports(
        root, search, test_imports, catalog["intermediate_imports"] if same_index else {}
    )
    changes = git_z(root, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all", "--no-renames", "-z")
    data["issues"].extend(findings(root, data["links"], documents, test_gaps))
    disputed = {(row["source"], row.get("task")) for row in data["issues"] if "task" in row}
    for gap in data["gaps"]:
        if (gap["plan_path"], gap["task"]) in disputed:
            gap["group"] = "conflict"
    for declaration in data["declarations"]:
        if (declaration["source"].rsplit(":", 1)[0], declaration["task"]) in disputed:
            declaration["group"] = "conflict"
            declaration["status"] = None
    data.update(
        schema=2,
        snapshot={
            "source": "worktree",
            "root": str(root),
            "branch": search.branch,
            "parts": search.parts,
            "tests_reused": reuse,
            "external_signals": "at_build_time",
            "head": head,
            "inputs": stamp,
            "local_changes": len(changes),
            "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        },
        overlaps=_overlaps(data["links"]),
        documents=documents,
        test_counts=counts,
        test_gaps=test_gaps,
        plans=[{k: p[k] for k in ("path", "plan", "anchor", "tier", "header_status", "archived")} for p in plans],
    )
    view = data
    if reports:
        summary, links = _test_evidence(root, project, reports, dict(blocks=blocks, test_owners=test_owners))
        view = dict(data, pytest={**summary, "cards": links})
    html = _page(original, view, pages, blocks)
    if resolve(root, "HEAD") != head or stamp != _fingerprint(root, head):
        raise AtlasError("atlas: inputs changed during build, rebuild workspace")
    snapshots.publish(
        root,
        data["snapshot"],
        {
            "atlas.html": html.encode(),
            "atlas-plans.json": _json(data).encode(),
            "atlas-tests.json": _json(
                {
                    "snapshot": data["snapshot"],
                    "blocks": blocks,
                    "test_owners": test_owners,
                    "test_imports": test_imports,
                    "intermediate_imports": intermediates,
                }
            ).encode(),
        },
    )
    return data


def configure(parser: argparse.ArgumentParser) -> None:
    from scripts.atlas.doc_search import MODELS

    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--no-refresh", action="store_true", help="прочитать проверенный снимок без пересборки, возможен stale"
    )
    query = parser.add_mutually_exclusive_group()
    query.add_argument("--focus-index", action="store_true", help="собрать только локальный индекс focus (SQLite FTS5)")
    query.add_argument("--module", help="проверить индекс и открыть модуль по ID")
    query.add_argument("--plan", help="открыть план по якорю или имени")
    query.add_argument("--file", help="найти задачи по FILES и отдельно подсказки из поля Files")
    parser.add_argument("--history", action="store_true", help="включить прошлые задачи")
    parser.add_argument("--tests", action="store_true", help="карточки по --module, --find или --observed")
    parser.add_argument("--observed", action="store_true", help="только карточки с фазами pytest из совпавших --runs")
    parser.add_argument("--project", help="ожидаемое имя проекта для --runs")
    parser.add_argument("--runs", action="append", help="отчёт record-pytest для HTML или --tests (повторяемый)")
    parser.add_argument("--docs", action="store_true", help="поиск в тексте документации выбранного модуля")
    parser.add_argument(
        "--semantic",
        nargs="?",
        const=MODELS[0],
        choices=MODELS,
        help="добавить локальные эмбеддинги Ollama к --docs",
    )
    parser.add_argument("--find", help="ID задачи, путь, название, цель, описание или фрагмент теста")
    parser.add_argument("--format", choices=("brief", "json"), help="короткие выдержки или JSON")
    parser.add_argument("--limit", type=int, help="1–20 совпадений, по умолчанию 5 для поиска")
    parser.add_argument("--offset", type=int, default=0, help="пропустить первые N совпадений")


def _preview(value: str, query: str = "", size: int = 132) -> str:
    value = " ".join(value.split())
    at = max(0, value.casefold().find(query) - 30)
    snippet = value[at : at + size]
    return ("…" if at else "") + snippet + ("…" if len(value) > at + size else "")


def _test_match(card, needle):
    """Prefer a direct address, then expectations. Preserve the source line for raw text hits."""
    for case in card.get("observations", ()):
        if needle in case["nodeid"].casefold():
            return 0, {"field": "nodeid", "excerpt": _preview(case["nodeid"], needle)}
    if needle in card["id"].casefold():
        return 1, {"field": "id", "excerpt": _preview(card["id"], needle)}
    for rank, (field, values) in enumerate(
        [
            ("description", [card["description"], card.get("comment", "")]),
            ("expected", card["expected"]),
            ("inputs", card["inputs"]),
            ("actions", card["actions"]),
            ("marks", card.get("marks", ())),
        ],
        start=2,
    ):
        for value in values:
            if needle in value.casefold():
                return rank, {"field": field, "excerpt": _preview(value, needle)}
    first = card.get("definition_line", card["line"])
    for line, text in enumerate(card["code"].split("\n"), first):
        if needle in text.casefold():
            return 7, {"field": "code", "line": line, "excerpt": _preview(text, needle)}
    return None


def _test_results(catalog, data, args, freshness, root):
    blocks = catalog["blocks"]

    def rows():
        for key in [args.module] if args.module else sorted(blocks):
            yield from _unpack(blocks.get(key))

    summary = None
    if args.runs:
        if freshness["worktree_freshness"] != "matched_inputs":
            raise AtlasError("cannot match reports against a stale catalog")
        scope = catalog
        if args.module:
            scope = dict(catalog, blocks={args.module: blocks.get(args.module)})
        summary, links = _test_evidence(root, args.project, args.runs, scope)
    matches = []
    hidden = 0
    needle = (args.find or "").strip().casefold()
    for row in rows():
        if summary:
            row["observations"] = links[row["id"]]["cases"] if row["id"] in links else []
        rank = 0
        if needle:
            hit = _test_match(row, needle)
            if not hit:
                continue
            rank, row["match"] = hit
        if args.observed and not row["observations"]:
            hidden += 1
            continue
        row.pop("code")
        version = row.pop("version", None)
        if version and freshness["worktree_freshness"] == "matched_inputs":
            line = row.get("match", {}).get("line", row["line"])
            row["read"] = f"{row['path']}:{line}@{version}"
        matches.append((rank, row))
    if summary:
        head = freshness["current_head"]
        if resolve(root, "HEAD") != head or _fingerprint(root, head) != freshness["snapshot"]["inputs"]:
            raise AtlasError("workspace changed during pytest lookup, repeat query")
    results = [r for _, r in sorted(matches, key=lambda hit: hit[0])]
    if args.format == "brief":
        print("pytest · " + _json(summary) if summary else "Тесты · результаты запуска неизвестны")
        if args.observed:
            print(f"Скрыто совпадений без наблюдений pytest · {hidden}")
        short = []
        for r in results:
            hit = r.get("match", {})
            text = hit.get("excerpt", "") if hit and hit["field"] != "id" else _preview(r["description"] or r["name"])
            if summary:
                if r["description"] and hit.get("field", "id") == "id":
                    text = "описание · " + text
                checks = r["expected"]
                if checks:
                    text += " · статически · " + " / ".join(_preview(check) for check in checks[:2])
                    if len(checks) > 2:
                        text += " / …"
                else:
                    text += " · явная проверка не найдена в карточке"
                text += " · " + _json(Counter(c["result"] for c in r["observations"]))
            source = r["id"] + " · " + r.get("read", r["path"] + ":" + str(hit.get("line", r["line"])))
            short.append({"kind": "test/" + hit.get("field", "id"), "source": source, "excerpt": text})
        _page_results(args, freshness, short)
        return
    page = results[args.offset : args.offset + (args.limit or 10)]
    end = args.offset + len(page)
    print(
        _json(
            {
                **freshness,
                "runs": summary or "not_observed",
                "hidden_unobserved": hidden,
                "total": len(results),
                "tests": page,
                "next_offset": end if end < len(results) else None,
                "gaps": [g for g in data["test_gaps"] if not args.module or g["module"] == args.module],
            }
        )
    )


def _file_hints(data, path):
    for gap in data["gaps"]:
        for brief in gap.get("briefs", []):
            if line := brief["hints"].get(path):
                yield {
                    **{k: gap[k] for k in ("plan", "anchor", "task", "title", "group")},
                    "source": f"{brief['path']}:{line}",
                }


def _related_issues(data, *, path=None, module=None, plan=None):
    briefs = {
        row["brief"]
        for row in data["links"]
        if (not path and module and row["module"] == module) or (path and path in row["files"])
    }
    if path:
        briefs.update(hit["source"].rsplit(":", 1)[0] for hit in _file_hints(data, path))
    return [
        row
        for row in data["issues"]
        if (module and row.get("module") == module)
        or (plan and row.get("source") == plan)
        or (path and row.get("target", "").split("#")[0] == path)
        or briefs.intersection(row.get("briefs", []))
    ]


def _search(data: dict, args: argparse.Namespace, selected: dict) -> list[dict]:
    """Один адрес на совпадение. Не загружает страницы документации и тела тестов."""
    needle = (args.find or "").strip().casefold()
    hits = {}

    def add(kind, source, label, *values):
        for value in (label, *values, source):
            if not value or needle not in value.casefold():
                continue
            rank = 0 if needle == value.casefold() else 1 if value == label else 2
            key = (kind, source)
            if key not in hits or rank < hits[key][0]:
                excerpt = _preview(value, needle)
                if value != label:
                    excerpt = _preview(label, size=70) + " · " + excerpt
                hits[key] = (rank, {"kind": kind, "source": source, "excerpt": excerpt})
            break

    path = selected.get("file")
    plans = {p["anchor"]: p["path"] for p in data["plans"]}
    exact = set()
    if needle and not args.module and not path:
        for declaration in data.get("declarations", ()):
            if declaration["task"].casefold() != needle or args.plan and declaration["anchor"] != selected["anchor"]:
                continue
            group = declaration["group"]
            status = declaration["status"] or "?"
            archived = "archive · " if declaration["archived"] else ""
            label = f"{archived}{declaration['plan']} [{status}/{group}] {declaration['text']}"
            kind = "task" if declaration["status"] else "task?"
            exact.add((declaration["anchor"], declaration["task"]))
            hits[kind, declaration["source"]] = (-1, dict(declaration, kind=kind, excerpt=_preview(label, needle, 220)))
    for row in data["links"]:
        if (row["anchor"], row["task"]) in exact:
            continue
        if args.module and row["module"] != args.module or args.plan and row["anchor"] != selected["anchor"]:
            continue
        if row["group"] == "history" and not args.history:
            continue
        if path and path not in row["files"]:
            continue
        match = path or next((p for p in row["files"] if needle and needle in p.casefold()), None)
        line = row.get("file_lines", {}).get(match)
        address = row["brief"] + (f":{line}" if line else "")
        note = row.get("file_notes", {}).get(match)
        label = f"{row['plan']}#{row['task']} [{row['status']}/{row['group']}] {row['title']}"
        if needle and not match and needle in label.casefold():
            add("task", plans[row["anchor"]] + "#" + row["task"], label)
        else:
            if note:
                label = _preview(label, size=82) + " · " + note
            add("task", address, label, match, row["module"], row["task_goal"])
        if needle and row["goal"] and needle in row["goal"].casefold():
            add("plan", plans[row["anchor"]], row["plan"], row["goal"])
    if path:
        for hit in _file_hints(data, path):
            add("files?", hit["source"], f"{hit['plan']}#{hit['task']} [{hit['group']}] {hit['title']}")
        return [v for _, v in hits.values()]
    if not args.module:
        for gap in data["gaps"]:
            if (gap["anchor"], gap["task"]) in exact:
                continue
            if not args.plan or gap["anchor"] == selected["anchor"]:
                add("gap", plans[gap["anchor"]] + "#" + gap["task"], gap["title"], gap["reason"])
    if not args.module and not args.plan:
        for plan in data["plans"]:
            if args.history or not plan["archived"] and plan["tier"] != "closed":
                add("plan", plan["path"], plan["plan"], plan["path"])
        for module in data["modules"]:
            add("module", "modules.yaml#" + module["id"], module["id"], module["purpose"], *module["paths"])
    if not args.plan:
        for doc in data["documents"]:
            if args.module and doc["module"] != args.module:
                continue
            if needle and needle not in (doc["path"] + " " + doc["title"]).casefold():
                for h in doc["headings"]:
                    if needle in h["title"].casefold():
                        add("doc", doc["path"] + "#" + h["id"], h["title"])
                        break
            else:
                add("doc", doc["path"], doc["title"] or doc["path"])
    return [v for _, v in sorted(hits.values(), key=lambda entry: entry[0])]


def _page_results(args, freshness, results, default_limit=5):
    limit = args.limit or default_limit
    page = results[args.offset : args.offset + limit]
    end = args.offset + len(page)
    more = end if end < len(results) else None
    if args.format == "json":
        print(_json({**freshness, "results": page, "total": len(results), "next_offset": more}))
        return
    print(f"workspace · {freshness['worktree_freshness']} · {freshness['snapshot']['head'][:12]}")
    if freshness["issues"]:
        print(f"Сверить расхождения · {len(freshness['issues'])} · --format json")
    if "retrieval" in freshness:
        info = freshness["retrieval"]
        print(f"{info['module']} · {info['mode']} · {info.get('model') or info['fallback'] or 'Markdown'} · кандидаты")
        if info["mode"] == "hybrid" and not info["lexical_hits"]:
            print("Нет совпадений по словам. Ни один ответ не подтверждён.")
    for result in page:
        detail = f" · L{result['match_line']}" if "match_line" in result else ""
        if result.get("forms"):
            detail += " · forms? " + _json(result["forms"])
        print(f"{result['kind']}  {_json(result['excerpt'])}  {_json(result['source'])}{detail}")
    tail = f" · --offset {more}" if more is not None else ""
    print(f"Показано {len(page)} из {len(results)}{tail}")


def run(args: argparse.Namespace) -> int:
    root = args.root.resolve()
    search = args.find is not None
    scope = any(value is not None for value in (args.file, args.module, args.plan))
    lookup = scope or search or args.observed
    if (
        (args.no_refresh and not lookup)
        or (args.observed and not (args.tests and args.runs))
        or (bool(args.runs) != bool(args.project and args.project.strip()))
        or (args.runs and (args.focus_index or ((scope or search) and not args.tests)))
        or (args.tests and not args.module and (not (search or args.observed) or scope))
        or (args.focus_index and search)
        or (args.docs and (not args.module or not search or args.tests or args.history))
        or (args.semantic and not args.docs)
        or (search and (not args.find.strip() or args.file is not None))
        or args.offset < 0
        or (args.limit is not None and not 1 <= args.limit <= 20)
        or (not lookup and (args.format or args.history or args.limit or args.offset))
    ):
        print(
            "atlas: nonempty --find, --limit 1..20, --offset >= 0, --tests with --module/--find/--observed,"
            " --docs with --module,"
            " --semantic requires --docs and --find, --project and --runs together for HTML or --tests,"
            " --observed requires --tests and --runs",
            file=sys.stderr,
        )
        return 2
    try:
        if args.focus_index:
            from scripts.atlas.focus_index import build

            print(build(root))
            return 0
        if not lookup:
            data = build_workspace(root, project=args.project, reports=args.runs)
            print(root / "data" / "atlas.html")
            print({k: len(data[k]) for k in ("modules", "plans", "documents", "links", "overlaps", "gaps")})
            print(f"tests: {sum(data['test_counts'].values())}, gaps: {len(data['test_gaps'])}")
            return 0
        data, catalog, info, reason = ensure_workspace(root, refresh=not args.no_refresh)
        if args.file is not None:
            choices = [{"file": norm_path(args.file, root)}]
        elif args.module is not None:
            choices = [m for m in data["modules"] if m["id"] == args.module]
        elif args.plan is not None:
            choices = [p for p in data["plans"] if args.plan in (p["plan"], p["anchor"], p["path"])]
        else:
            choices = [{}]
        if len(choices) != 1:
            raise AtlasError(f"atlas: expected one match in saved index, got {len(choices)}")
        selected = choices[0]
        head = info["current_head"]
        if resolve(root, "HEAD") != head or _fingerprint(root, head) != info["inputs"]:
            raise AtlasError("atlas: inputs changed during lookup, repeat query")
        freshness = {
            "snapshot": data["snapshot"],
            "source": "saved_index",
            "current_head": head,
            "refresh": reason if not args.no_refresh else "disabled",
            "worktree_freshness": "matched_inputs" if info["status"] == "current" else "stale",
        }
        freshness["issues"] = _related_issues(
            data, path=selected.get("file"), module=args.module, plan=selected.get("path") if args.plan else None
        )
        if args.docs:
            from scripts.atlas.doc_search import search_docs
            from scripts.atlas.manual import verified_documents

            if freshness["worktree_freshness"] != "matched_inputs":
                raise AtlasError("saved index is stale, rebuild with atlas workspace")
            modules = load_modules(root / "modules.yaml")
            documents = verified_documents(root, modules, data["documents"], args.module)
            results, info = search_docs(root, documents, args.module, args.find, args.semantic)
            verified_documents(root, modules, data["documents"], args.module)
            if resolve(root, "HEAD") != head or _fingerprint(root, head) != data["snapshot"]["inputs"]:
                raise AtlasError("workspace changed during search, rebuild with atlas workspace")
            _page_results(args, {**freshness, "retrieval": info}, results, default_limit=3)
            return 0
        if not args.tests and (search or args.format == "brief" or args.limit or args.offset):
            _page_results(args, freshness, _search(data, args, selected))
            return 0
        if args.file is not None:
            path = selected["file"]
            declared = [r for r in data["links"] if path in r["files"]]
            visible = [r for r in declared if args.history or r["group"] != "history"]
            fields = ("module", "plan", "anchor", "task", "title", "status", "group", "brief")
            print(
                _json(
                    {
                        **freshness,
                        "file": path,
                        "file_hints": list(_file_hints(data, path)),
                        "links": [
                            {
                                **{k: row[k] for k in fields},
                                "line": row.get("file_lines", {}).get(path),
                                "goal": row["task_goal"] or row["goal"],
                            }
                            for row in visible
                        ],
                        "history_omitted": len(declared) - len(visible),
                        "gaps_total": len(data["gaps"]),
                        "coverage": "explicit_module_files_only",
                    }
                )
            )
            return 0
        if args.tests:
            _test_results(catalog, data, args, freshness, root)
            return 0
        key = "module" if args.module is not None else "anchor"
        ident = selected["id"] if args.module is not None else selected["anchor"]
        links = [r for r in data["links"] if r[key] == ident and (args.history or r["group"] != "history")]
        print(
            _json(
                {
                    **freshness,
                    "test_count": data["test_counts"].get(args.module, 0) if args.module else None,
                    "selected": selected,
                    "links": links,
                    "overlaps": [
                        o
                        for o in data["overlaps"]
                        if o["module"] == args.module or ident in o["anchors"] and key == "anchor"
                    ],
                    "documents": [d["path"] for d in data["documents"] if d["module"] == args.module],
                    "gaps_total": len(data["gaps"]),
                    "plan_gaps": [g for g in data["gaps"] if g["anchor"] == ident and key == "anchor"],
                }
            )
        )
        return 0
    except (OSError, ValueError, AtlasError, subprocess.TimeoutExpired, ImportError, yaml.YAMLError) as exc:
        print(f"atlas workspace: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Атлас рабочей копии. Без фильтра пересобирает HTML и индекс JSON.")
    configure(parser)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
