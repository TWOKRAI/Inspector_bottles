"""Виды для агента: `card`, `pack`, `log` (Task 1.6, ADR-ATL-001 §1-3).

Purpose: `card` и `pack` читают SQLite реестра по build_id (ленивая сборка через build) и git ревизии;
    `log` реестра не строит: modules.yaml ревизии main-ref и `git log`. Вид возвращает список строк;
    соединение приходит от вызывающего, `store.connect` здесь не зовётся. `purpose` — назначение
    модуля из поля `purpose` строки modules.yaml, общее для `card` и `index` (README не читается).
Public API: TASK_ID_PATTERN, card, connection_context, connections, log, pack, purpose.
Stability: lite
FREEZE 2026-11-08: card, pack: помощники brief.py (CLI — 6.2a); log, purpose живые; plans/2026-11-06_atlas-passport.
"""

from __future__ import annotations

import ast
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from scripts.atlas.adapters.commits import commit_details, decision_sources, read_objects
from scripts.atlas.adapters.modules import modules_for
from scripts.atlas.adapters.plans import plan_slug, plans_for, prose_lines, task_briefs
from scripts.atlas import store
from scripts.atlas.build import build, code_fingerprint, registry_key
from scripts.atlas.codemap import USAGE_UNKNOWN, code_of, is_test
from scripts.atlas.modules import OTHER, norm_path, resolve as module_of
from scripts.atlas.result_form import TAILS, is_none, section
from scripts.atlas.rules import Scan
from scripts.atlas.scan import SCANNER
from scripts.atlas.tree import AtlasError, Tree, git_z, resolve, run_git
from scripts.validate_commit.validate_commit import TASK_ID_PATTERN

__all__ = ["TASK_ID_PATTERN", "card", "connection_context", "connections", "log", "pack", "purpose"]

_OPEN = ("pending", "in_progress", "blocked")
_SEVERITY = {"blocking": 0, "warning": 1, "info": 2}
_RULES_HEAD = {
    True: "Правила ADR-175 (храповик; framework — находки, services/plugins — рекомендация):",
    False: "Правила ADR-175 (рекомендация; находки не поднимаются):",
}
_RULES_NAMES = (
    "реализации с явным наследованием",
    "docstring Google у публичного API",
    "__all__ у interfaces.py и __init__.py",
    "записи файла в функции с атомарным вызовом (форма записи, не назначение файла)",
)
_NO_PURPOSE = "нет purpose в modules.yaml"
_TASK_LINE = re.compile(r"Task:[ \t]*([a-z0-9][a-z0-9-]*#(?:" + TASK_ID_PATTERN + r"))[ \t]*", re.ASCII)


def _natural(text: str) -> list[tuple[int, int, str]]:
    """Ключ натурального порядка: числа < слова, числа по значению, остальное как строки."""
    return [(0, int(c), c) if c.isdecimal() else (1, 0, c) for c in re.findall(r"\d+|[A-Za-z]+|[^\dA-Za-z]+", text)]


def _git(root: Path, *args: str, input: bytes | None = None) -> bytes:
    proc = run_git(root, *args, input=input)
    if proc.returncode != 0:
        raise AtlasError(f"atlas: git {args[0]} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def _by_sha(root: Path, shas: list[str], *flags: str) -> bytes:
    """`git log --no-walk=unsorted` по списку SHA (порядок входа сохраняется)."""
    return _git(root, "log", "--no-walk=unsorted", "--stdin", *flags, input="".join(f"{s}\n" for s in shas).encode())


def _short(subject: str) -> str:
    return subject if len(subject) <= 90 else subject[:89] + "…"


def _date(seconds: int | None) -> str:
    return datetime.fromtimestamp(seconds or 0, timezone.utc).strftime("%Y-%m-%d")


def _module_row(rows: list[dict], module: str) -> dict:
    for row in rows:
        if row["id"] == module:
            return row
    raise AtlasError("atlas: module not found")


def purpose(row: dict) -> str:
    """Назначение строки modules.yaml как есть; нет ключа, не строка или пусто -> `нет purpose в modules.yaml`."""
    value = row.get("purpose")
    return value if isinstance(value, str) and value.strip() else _NO_PURPOSE


_WORK_LABELS = {
    "active": "Открытые задачи",
    "waiting": "Ожидание",
    "blocked": "Заблокировано",
    "unlisted": "Вне очереди",
    "related": "Связанные планы",
    "history": "История",
    "conflict": "Расхождения статусов",
}


def _closed_plan(plan: dict) -> bool:
    if plan["archived"] or plan["tier"] == "closed" or plan["header_status"] in ("done", "superseded"):
        return True
    return bool(plan["tasks"]) and all(task["status"] in ("done", "deferred", "superseded") for task in plan["tasks"])


def _task_group(plan: dict, task: dict) -> str:
    status = task["status"]
    if status == "unknown" or (status in _OPEN and _closed_plan(plan) and not plan["archived"]):
        return "conflict"
    if _closed_plan(plan) or status not in _OPEN:
        return "history"
    if status == "blocked":
        return "blocked"
    if plan["tier"] == "waiting" or not plan["ready"] or (status == "pending" and not task["ready"]):
        return "waiting"
    return "active" if plan["tier"] == "queue" else "unlisted"


def _progress(plan: dict) -> str:
    excluded = plan["dropped"] + plan["unknown"]
    tail = f", исключено {excluded}" if excluded else ""
    if plan["unknown"]:
        tail += f", ⚠ неизвестный статус: {plan['unknown']}"
    return f"{plan['done']}/{plan['total']}{tail}"


def _module_work(
    con: sqlite3.Connection, bid: int, tree: Tree, module: str, *, exclude_plan: str = ""
) -> dict[str, list[str]]:
    """Доказательства по задачам отдельно от ссылок на планы и старых записей закрытых планов."""
    groups: dict[str, list[str]] = defaultdict(list)
    declared = _declared_task_files(tree.root, tree.ref).get(module, {})
    committed = _module_task_commits(tree.root, tree.ref, _single_task_commits(con, bid)).get(module, {})
    related = dict(
        con.execute(
            "SELECT substr(CASE WHEN link.kind = 'refs' THEN link.dst ELSE membership.dst END, 6), "
            "min((CASE WHEN link.kind = 'refs' THEN 'Refs: ' ELSE 'Task: ' END) || substr(touch.src, 8, 7)) "
            "FROM edges touch JOIN edges link ON link.build_id = touch.build_id AND link.src = touch.src "
            "AND link.kind IN ('refs', 'implements') LEFT JOIN edges membership ON membership.build_id = link.build_id "
            "AND membership.kind = 'in_plan' AND membership.src = link.dst "
            "WHERE touch.build_id = ? AND touch.kind = 'touches' AND touch.dst = ? GROUP BY 1",
            (bid, f"module:{module}"),
        )
    )
    for plan_id, plan in plans_for(tree)[0]:
        if plan_id == exclude_plan:
            continue
        ref_commit = related.get(plan_id)
        if ref_commit and not _closed_plan(plan):
            groups["related"].append(f"{plan_id} ({_progress(plan)}, {ref_commit})")
        for task in plan["tasks"]:
            key = f"{plan_id}#{task['id']}"
            evidence = [*declared.get(key, ()), *committed.get(key, ())]
            if not evidence and ref_commit and _closed_plan(plan) and task["status"] in _OPEN:
                evidence = [f"{ref_commit}, связь с планом"]
            if evidence:
                group = _task_group(plan, task)
                if _closed_plan(plan):
                    evidence.append("архив" if plan["archived"] else "план закрыт")
                groups[group].append(f"{key} [{task['status']}, {', '.join(evidence)}]")
    return groups


def _work_lines(groups: dict[str, list[str]]) -> list[str]:
    lines = []
    for group, label in _WORK_LABELS.items():
        if entries := groups.get(group):
            lines.append(f"{label} ({len(entries)}): " + " · ".join(sorted(entries, key=_natural)))
        elif group == "active":
            lines.append(f"{label}: нет")
    return lines


def _findings_of(con: sqlite3.Connection, bid: int, module: str) -> list[tuple[str, str, str, str]]:
    found = con.execute(
        "SELECT severity, code, node, detail FROM findings WHERE build_id = ? AND (node = ? OR substr(node, 1, ?) = ?)",
        (bid, f"module:{module}", len(module) + 11, f"interface:{module}:"),
    ).fetchall()
    return sorted(found, key=lambda f: (_SEVERITY.get(f[0], 3), f[1], f[2], f[3]))


def _module_blocks(tree: Tree, rows: list[dict], row: dict) -> list[str]:
    """«Кто использует модуль» и доли правил ADR-175 (по выгрузке ревизии; общая AST-функция с адаптером `rules`)."""
    module, layer = row["id"], row["layer"]
    code = code_of(tree, rows)
    users = code.module_users(module)
    shares = None
    if layer in ("framework", "services", "plugins"):
        scan = Scan.of_module(code, module, users)
        shares = scan.check(module)[1]
    if users is None:
        lines = [USAGE_UNKNOWN]
    else:
        tests = [p for p, _ in users if is_test(p)]
        plain = [f"  {p}:{n}" for p, n in users if not is_test(p)]
        lines = [
            "Кто использует модуль (статика: импорты модуля целиком вне модуля; getattr, реестры, patch по строке и"
            f" каналы роутера не видны): файлов {len(users)}, из них тестов {len(tests)}",
            *plain[:10],
            *([f"  … ещё {len(plain) - 10}"] if len(plain) > 10 else []),
            f"  тесты: {len(tests)} файлов, первые 3: {', '.join(tests[:3])}" if tests else "  тесты: 0 файлов",
        ]
    if shares is None:
        return [*lines, f"Правила ADR-175: вне охвата (слой {layer})"]
    head = _RULES_HEAD[layer == "framework"]
    names = dict(zip(("П1", "П2", "П3", "П4"), _RULES_NAMES))
    return [*lines, head, *(f"  {k} {names[k]}: {a} из {b}" for k, (a, b) in shares.items())]


def card(con: sqlite3.Connection, root: Path, ref: str, main_ref: str, module: str) -> list[str]:
    """Карточка модуля: назначение, API, открытые задачи, последние коммиты, находки (без доказанности)."""
    sha = resolve(root, ref)
    key = (sha, main_ref, registry_key(root, main_ref, sha), code_fingerprint(), "card", module)
    if (hit := store.get_view(con, *key)) is not None:
        return hit
    tree = Tree(root, sha)
    rows = modules_for(tree)
    row = _module_row(rows, module)
    bid = build(con, root, sha, main_ref)
    prefix = f"{module}:"
    names = sorted(
        i[len(prefix) :]
        for (i,) in con.execute(
            "SELECT id FROM nodes WHERE build_id = ? AND kind = 'interface' AND substr(id, 1, ?) = ?",
            (bid, len(prefix), prefix),
        )
    )
    api = ", ".join(names[:20]) + (f", … ещё {len(names) - 20}" if len(names) > 20 else "") if names else "—"
    commits = con.execute(
        "SELECT DISTINCT n.id, n.time FROM edges e JOIN nodes n ON n.build_id = e.build_id AND n.kind = 'commit' "
        "AND n.id = substr(e.src, 8) WHERE e.build_id = ? AND e.kind = 'touches' AND e.dst = ? "
        "ORDER BY n.time DESC, n.id",
        (bid, f"module:{module}"),
    ).fetchall()
    last = commits[:5]
    subjects = _by_sha(root, [s for s, _ in last], "-z", "--format=%s") if last else b""
    topics = [t.decode("utf-8", "replace") for t in subjects.split(b"\0")]
    found = _findings_of(con, bid, module)
    tier = row["tier"] if row["tier"] is not None else "—"
    lines = [
        f"Модуль {module} — {row['layer']}, ярус {tier}",
        f"Назначение: {purpose(row)}",
        f"API ({len(names)}): {api}",
        *_work_lines(_module_work(con, bid, tree, module)),
        f"Коммиты ({len(commits)} всего, последние {len(last)}):",
        *(f"  {s[:7]} {_date(t)} {_short(topics[i])}" for i, (s, t) in enumerate(last)),
        f"Находки ({len(found)}):",
        *(f"  {sev} {code} {node} {detail or '-'}" for sev, code, node, detail in found[:10]),
    ]
    lines += ([f"  … ещё {len(found) - 10}"] if len(found) > 10 else []) + _module_blocks(tree, rows, row)
    if USAGE_UNKNOWN not in lines:  # «не определено» — сбой разбора, не результат: не кэшируем
        if key[2] == registry_key(root, main_ref, sha):
            store.put_view(con, *key, lines)
    return lines


def _plan_commits(root: Path, sha: str, slug: str) -> tuple[dict[str, list[str]], dict[str, int], dict[str, list[str]]]:
    """Исторические значения трейлеров для метрик, включая задачи вне текущего реестра."""
    grep = "^Task: " + re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", slug) + "#"
    raw = _git(root, "log", sha, "--no-merges", "-E", "--grep", grep, "--format=%H%x00%ct%x00%B%x02")
    tasks: dict[str, list[str]] = {}
    times: dict[str, int] = {}
    for entry in raw.decode("utf-8", "replace").split("\x02"):
        head = entry.lstrip("\n").split("\0", 2)
        if len(head) < 3:
            continue
        ids = [
            match.group(1).partition("#")[2]
            for match in map(_TASK_LINE.fullmatch, head[2].split("\n"))
            if match and match.group(1).startswith(f"{slug}#")
        ]
        if ids:
            tasks[head[0]], times[head[0]] = ids, int(head[1])
    return tasks, times, _commit_paths(root, list(tasks))


def _resolved_plan_commits(
    con: sqlite3.Connection, bid: int, root: Path, plan_id: str
) -> tuple[dict[str, list[str]], dict[str, int], dict[str, list[str]]]:
    """Коммиты из разрешённых Task: и пути из диффа против первого родителя."""
    prefix = f"task:{plan_id}#"
    single = dict(_single_task_commits(con, bid))
    tasks: dict[str, list[str]] = {}
    times: dict[str, int] = {}
    for sha, ts, dst in con.execute(
        "SELECT n.id, n.time, e.dst FROM edges e JOIN nodes n "
        "ON n.build_id = e.build_id AND n.kind = 'commit' AND n.id = substr(e.src, 8) "
        "WHERE e.build_id = ? AND e.kind = 'implements' AND substr(e.dst, 1, ?) = ?",
        (bid, len(prefix), prefix),
    ):
        tid = dst[len(prefix) :]
        if single.get(sha) == dst[5:] and re.fullmatch(TASK_ID_PATTERN, tid, re.ASCII):
            tasks.setdefault(sha, []).append(tid)
            times[sha] = ts
    return tasks, times, _commit_paths(root, list(tasks))


def _single_task_commits(con: sqlite3.Connection, bid: int) -> tuple[tuple[str, str], ...]:
    """Коммиты, у которых все разрешённые Task: указывают на одну задачу."""
    return tuple(
        con.execute(
            "SELECT substr(src, 8), substr(min(dst), 6) FROM edges "
            "WHERE build_id = ? AND kind = 'implements' "
            "AND src NOT IN (SELECT node FROM findings WHERE build_id = ? AND code = 'REF_AMBIGUOUS' "
            "AND instr(detail, '#') > 0) GROUP BY src HAVING count(DISTINCT dst) = 1 ORDER BY src",
            (bid, bid),
        )
    )


@lru_cache(maxsize=8)
def _module_task_commits(root: Path, sha: str, links: tuple[tuple[str, str], ...]) -> dict[str, dict[str, list[str]]]:
    rows = modules_for(Tree(root, sha))
    result: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    task_of = dict(links)
    for commit, paths in _commit_paths(root, [commit for commit, _ in links]).items():
        task = task_of[commit]
        for module in {module_of(path, rows) for path in paths} - {OTHER}:
            result[module][task].append(f"Task: {commit[:7]}")
    return result


def _commit_paths(root: Path, shas: list[str]) -> dict[str, list[str]]:
    paths: dict[str, list[str]] = defaultdict(list)
    if shas:
        current, fresh = "", False
        for token in _by_sha(
            root, shas, "-m", "--first-parent", "--no-renames", "--name-only", "-z", "--format=%x01%H"
        ).split(b"\0"):
            text = token.decode("utf-8", "replace")
            if text.startswith("\x01"):
                current, fresh = text[1:], True
                continue
            text, fresh = (text.lstrip("\n") if fresh else text), False
            if text:
                paths[current].append(text)
    return paths


# 6.1b. Один запрос читает историю файла или коммиты задачи. Пары raw/patch идут
# в одном порядке. Имена берём из raw -z, не из экранированных заголовков patch.
_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)
_DIFF_FLAGS = (
    "--no-merges",
    "--no-renames",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--inter-hunk-context=0",
    "--format=%x00%x00atlas:%H %P%x00",
    "--no-abbrev",
    "--raw",
    "-z",
    "--patch",
    "-U0",
)


def _patches(raw: bytes):
    for group in raw.split(b"\0\0atlas:")[1:]:
        head, _, body = group.partition(b"\0")
        sha, _, parent = head.decode("ascii").partition(" ")
        names, sep, patch = body.partition(b"\0\0diff --git ")
        if not sep:
            if body.strip(b"\0\n"):
                raise AtlasError("atlas: malformed Git diff")
            continue
        tokens = names.lstrip(b"\0\n").split(b"\0")
        parts = patch.split(b"\ndiff --git ")
        if len(tokens) != 2 * len(parts):
            raise AtlasError("atlas: Git raw/patch mismatch")
        for meta, name, part in zip(tokens[::2], tokens[1::2], parts):
            old_mode, new_mode, old, new, _ = meta.decode("ascii").split()
            path = name.decode("utf-8", "replace")
            sides = [
                (parent, old if old_mode.startswith(":100") else None),
                (sha, new if new_mode.startswith("100") else None),
            ]
            ranges: tuple[list, list] = ([], [])
            for hunk in _HUNK.finditer(part):
                for i, (start, count) in enumerate(zip(hunk.groups()[::2], hunk.groups()[1::2])):
                    size = int(count or 1)
                    if size:
                        ranges[i].append((int(start), int(start) + size - 1))
            yield sha, path, sides, ranges


def _spans(blob: bytes) -> dict[str, list[tuple[int, int, int, str]]] | None:
    """Как scan, qualname растёт на def/class. Для diff нужны ещё декораторы и последняя строка."""
    spans = defaultdict(list)

    def visit(node: ast.AST, prefix: str, in_class: bool = False) -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + node.name
            start = min((d.lineno for d in node.decorator_list), default=node.lineno)
            kind = "class" if isinstance(node, ast.ClassDef) else "method" if in_class else "function"
            spans[name].append((node.lineno, start, node.end_lineno or node.lineno, kind))
            in_class = kind == "class"
            prefix = name + "."
        for child in ast.iter_child_nodes(node):
            visit(child, prefix, in_class)

    try:
        visit(ast.parse(blob.decode("utf-8-sig")), "")
    except (UnicodeError, SyntaxError, ValueError, RecursionError):
        return None
    return spans


def _lineage(tree: Tree, record: dict, wanted: str, patches: list, spans: dict) -> set[str]:
    """История адреса до создания/смены определения, отдельно по каждому родителю слияния."""
    if record["kind"] == "binding" or record["status"].get("definition_ambiguous"):
        return set()

    def same(oid: str | None) -> bool:
        entries = (spans.get(oid) or {}).get(wanted, [])
        return len(entries) == 1 and entries[0][3] == record["kind"]

    # rev-list с путём даёт ближайших родителей по этому файлу. В доказательстве
    # before оставляем настоящий SHA родителя из log, иначе сдвинется адрес.
    parents = _git(tree.root, "rev-list", "--topo-order", "--parents", tree.ref, "--", ":(literal)" + record["path"])
    sides = {sha: pair for sha, _, pair, _ in patches}
    reachable: set[str] = set()
    matched = set()
    for i, row in enumerate(parents.decode("ascii").splitlines()):
        sha, *prev = row.split()
        if i and sha not in reachable:
            continue
        if sha in sides:
            old, new = sides[sha]
            if not same(new[1]):
                continue
            matched.add(sha)
            if not same(old[1]):
                continue
        elif len(prev) < 2:
            continue
        reachable.update(prev)
    return matched


def _changed_symbols(
    tree: Tree,
    shas: list[str],
    record: dict | None,
    gaps: list[str],
) -> dict[str, list[dict]]:
    """Доказательства на старой и новой стороне каждого hunk. Нулевая длина не задевает соседа."""
    if record:
        path = record["path"]
        raw = _git(tree.root, "log", *_DIFF_FLAGS, "--topo-order", tree.ref, "--", f":(literal){path}")
    elif shas:
        raw = _by_sha(tree.root, shas, *_DIFF_FLAGS, "--", "*.py")
    else:
        return {}
    patches = list(_patches(raw))
    objects = sorted({oid for _, _, sides, _ in patches for _, oid in sides if oid})
    spans = {oid: _spans(data) for oid, data in read_objects(tree.root, objects, "blob").items()}
    wanted = record["id"].partition("::")[2] if record else ""
    lineage = _lineage(tree, record, wanted, patches, spans) if record and wanted else set()
    changes: dict[str, list[dict]] = defaultdict(list)
    for sha, path, sides, ranges in patches:
        target = changes[sha]
        before, after = [spans.get(oid) if oid else {} for _, oid in sides]
        if before is None or after is None:
            gaps.append(f"diff_unavailable:{sha}:{path}")
            continue
        if not any(ranges) and sides[0][1] != sides[1][1]:
            gaps.append(f"diff_unavailable:{sha}:{path}")
        for side, definitions in enumerate((before, after)):
            revision = sides[side][0]
            for name, entries in definitions.items():
                if wanted and name != wanted:
                    continue
                for line, first, last, kind in entries:
                    changed = [[max(first, a), min(last, b)] for a, b in ranges[side] if a <= last and first <= b]
                    if not changed:
                        continue
                    target.append(
                        {
                            "path": path,
                            "qualname": name,
                            "line": line,
                            "kind": kind,
                            "sha": revision,
                            "side": "after" if side else "before",
                            "ranges": changed,
                            "unique": len(entries) == 1,
                            "matches_target": bool(record and sha in lineage and kind == record["kind"]),
                        }
                    )
    return changes


def _history_index(con: sqlite3.Connection, bid: int):
    links = defaultdict(lambda: {"tasks": [], "plans": [], "unresolved": [], "issues": []})
    by_task = defaultdict(list)
    for src, kind, dst, resolved in con.execute(
        "SELECT e.src,e.kind,e.dst,n.id FROM edges e LEFT JOIN nodes n ON n.build_id=e.build_id "
        "AND n.kind=substr(e.dst,1,4) AND n.id=substr(e.dst,6) "
        "WHERE e.build_id=? AND e.kind IN ('implements','refs') ORDER BY e.src,e.dst",
        (bid,),
    ):
        sha, key = src[7:], dst[5:]
        if resolved is None:
            links[sha]["unresolved"].append(dst)
        else:
            links[sha]["tasks" if kind == "implements" else "plans"].append(key)
        if kind == "implements":
            by_task[key].append(sha)
    for node, code, detail in con.execute(
        "SELECT node,code,detail FROM findings WHERE build_id=? AND code LIKE 'REF_%' ORDER BY node,code,detail", (bid,)
    ):
        if node.startswith("commit:"):
            links[node[7:]]["issues"].append({"code": code, "value": detail})
    return links, by_task, dict(_single_task_commits(con, bid))


def _task_info(tree: Tree, plan: dict, key: str, paths: dict, commits: list[str], single: dict) -> dict:
    tid = key.rpartition("#")[2]
    item = next((t for t in plan["tasks"] if t["id"] == tid), None)
    if not item:
        raise AtlasError("atlas: task not found")
    present = set(tree.files())
    brief = task_briefs(plan, present).get(tid)
    body = _text(tree, brief) if brief else ""
    listed = sorted(_listed_paths(body, _paths_by_name(tree.files())))
    # Сохраняем адрес свободной записи FILES, даже если у неё нет нумерованного списка.
    file_lines = [i for i, line in enumerate(body.splitlines(), 1) if line.lstrip().startswith("FILES")]
    tests = [
        {"sha": sha, "path": path, "present": path in present, "via": "same_task"}
        for sha in commits
        if single.get(sha) == key
        for path in paths.get(sha, [])
        if path.endswith(".py") and is_test(path)
    ]
    return {
        "id": key,
        "path": item.get("source") or plan["path"],
        "plan": plan["path"],
        "anchor": plan.get("anchor"),
        "title": item["title"],
        "status": item["status"],
        "ready": item["ready"],
        "tier": plan["tier"],
        "group": _task_group(plan, item),
        "brief": brief,
        "declared": listed,
        "declared_absent": [p for p in listed if p not in present],
        "files_lines": file_lines,
        "commits": commits,
        "tests": tests,
    }


def _decision(key: str, sources: list[dict]) -> dict:
    status = "not_found" if not sources else "resolved" if len(sources) == 1 else "ambiguous"
    return {"id": key, "sources": sources, "status": status, "via": "Decision"}


def _history(con: sqlite3.Connection, bid: int, tree: Tree, answer: dict, task: str | None) -> None:
    gaps = answer["gaps"]
    links, by_task, single = _history_index(con, bid)
    keys = set()
    plans = dict(plans_for(tree)[0])
    if task:
        address, _, tid = task.rpartition("#")
        if not address or not re.fullmatch(TASK_ID_PATTERN, tid, re.ASCII):
            raise AtlasError("atlas: task must be <slug>#<id>")
        pid, _, _, tid, brief = _task_address(con, bid, tree, address, tid)
        key = f"{pid}#{tid}"
        if not any(t["id"] == tid for t in plans[pid]["tasks"]):
            if brief and brief in tree.files():
                answer["brief_only"] = brief
                gaps.append("no_status_row")
            else:
                raise AtlasError("atlas: task not found")
        else:
            keys.add(key)
        shas = by_task[key]
        changes = _changed_symbols(tree, shas, None, gaps)
    else:
        record = answer["record"]
        changes = _changed_symbols(tree, [], record, gaps)
        shas = sorted(links.keys() & changes.keys())
        answer["unlinked"] = sorted(changes.keys() - links.keys())
        if record["kind"] != "file" and not record["status"].get("definition_ambiguous"):
            for sha in shas:
                if sha in single and any(s["unique"] and s["matches_target"] for s in changes[sha]):
                    pid, _, tid = single[sha].rpartition("#")
                    if pid in plans and any(t["id"] == tid for t in plans[pid]["tasks"]):
                        keys.add(single[sha])
    paths = _commit_paths(tree.root, sorted(set(shas).union(*(by_task[key] for key in keys))))
    present = set(tree.files())
    for key in sorted(keys):
        info = _task_info(tree, plans[key.rpartition("#")[0]], key, paths, by_task[key], single)
        info["done_by"] = [
            row[0][7:]
            for row in con.execute(
                "SELECT dst FROM edges WHERE build_id=? AND kind='done_by' AND src=?", (bid, "task:" + key)
            )
        ]
        info["issues"] = [
            row[0]
            for row in con.execute(
                "SELECT code FROM findings WHERE build_id=? AND node=? ORDER BY code", (bid, "task:" + key)
            )
        ]
        answer["tasks"].append(info)
    details = commit_details(tree.root, shas)
    decisions = decision_sources(tree, [key for d in details.values() for key in d["decisions"]])
    for sha in shas:
        detail = details[sha]
        files = paths.get(sha, [])
        answer["commits"].append(
            {
                "sha": sha,
                **links[sha],
                **detail,
                "tested_via": "author" if detail["tested"] else None,
                "decisions": [_decision(key, decisions[key]) for key in detail["decisions"]],
                "paths": files,
                "absent": [p for p in files if p not in present],
                "symbols": changes.get(sha, []),
                "via": "git_diff",
                "task_scope": "single"
                if sha in single and links[sha]["tasks"]
                else ("ambiguous" if links[sha]["tasks"] else "unresolved" if detail["task_trailers"] else "none"),
            }
        )
    if not shas:
        gaps.append("no_linked_commits")
    if not keys and (not answer["record"] or answer["record"]["kind"] != "file"):
        gaps.append("no_proven_task")


def _observations(snapshot: dict, record: dict | None, mcp: list[dict] | None, node_id: str | None) -> dict:
    """Сверка переданных результатов, без вызова сервера и без записи в основной граф."""
    if mcp is None:
        return {"status": "not_requested", "items": []}
    items = []
    for hit in mcp:
        if hit.get("unavailable"):
            state = "unavailable"
        elif hit.get("kind") != "code":
            state = "document"
        elif node_id is not None and hit.get("id") != node_id:
            state = "other_id"
        elif hit.get("label") in ("AMBIGUOUS", "INFERRED"):
            state = "ambiguous" if hit["label"] == "AMBIGUOUS" else "hypothesis"
        elif not hit.get("sha") or not hit.get("project") or not record:
            state = "unverified"
        elif hit["project"] != snapshot["project"]:
            state = "conflict"
        elif hit["sha"] != snapshot["sha"]:
            state = "stale"
        elif (hit.get("path"), hit.get("line"), hit.get("qualname")) != (
            record["path"],
            record["line"],
            record["id"].partition("::")[2],
        ):
            state = "conflict"
        else:
            state = "matched"
        items.append({**hit, "status": state})
    matches = [hit for hit in items if hit["status"] == "matched"]
    status = "ambiguous" if len(matches) > 1 else "matched" if matches else "no_match"
    return {"status": status, "items": items}


def _runs(snapshot: dict, runs: tuple[dict, ...]) -> dict:
    items = []
    for run in runs:
        if not all(run.get(k) for k in ("project", "sha", "id", "command", "environment", "result")):
            state = "incomplete"
        elif run["project"] != snapshot["project"]:
            state = "conflict"
        elif run["sha"] != snapshot["sha"]:
            state = "stale"
        else:
            state = "current"
        items.append({**run, "status": state})
    return {"status": "current" if any(r["status"] == "current" for r in items) else "no_data", "runs": items}


def connections(
    con: sqlite3.Connection,
    root: Path,
    ref: str,
    main_ref: str,
    *,
    project: str,
    task: str | None = None,
    symbol: str | None = None,
    line: int | None = None,
    import_roots: tuple[str, ...] = (".",),
    mcp: list[dict] | None = None,
    node_id: str | None = None,
    runs: tuple[dict, ...] = (),
) -> dict:
    """Схема 1. Один вход: task=план#ID либо symbol=модуль, файл, имя, путь::имя.

    Адреса наследуют project и sha снимка, кроме явно исторических sha (в том числе before).
    commits — исходные Task/Refs и diff. tasks от символа — только однозначные Task при пересечении
    определения. tests по общей задаче не доказывают покрытие. runs относятся к проекту в целом.
    worktree и record.status.stale зависят от рабочей копии. Опциональные mcp и runs не меняют Git-факты.
    """
    from scripts.atlas.passport import inspect_target

    if not project.strip() or bool(task) == bool(symbol) or (task and line is not None):
        raise AtlasError("atlas: specify project and exactly one task or symbol")
    root = Path(root)
    sha = resolve(root, ref)
    tree = Tree(root, sha)
    roots = tuple(dict.fromkeys(norm_path(p, root) for p in import_roots))
    snapshot = {"project": project, "sha": sha, "import_roots": list(roots), "scanner": SCANNER}
    answer = {
        "schema": 1,
        "snapshot": snapshot,
        "tasks": [],
        "commits": [],
        "gaps": [],
        "record": None,
        "module": None,
        "candidates": [],
        "checks": _runs(snapshot, runs),
    }
    bid = build(con, root, sha, main_ref)
    if symbol:
        answer.update(inspect_target(con, root, sha, symbol, line=line, import_roots=roots))
    record = answer["record"]
    if task or (record and record["kind"] != "unit"):
        _history(con, bid, tree, answer, task)
    elif record:
        answer["work"] = dict(_module_work(con, bid, tree, record["id"]))
    else:
        answer["gaps"].append("ambiguous_symbol")
    answer["mcp"] = _observations(snapshot, record, mcp, node_id)
    at_snapshot = resolve(root, "HEAD") == sha
    dirty = None
    if at_snapshot:
        relevant = {p for t in answer["tasks"] for p in [t["path"], t["plan"], t["brief"], *t["declared"]]}
        relevant.update(p for c in answer["commits"] for p in c["paths"])
        relevant.update(s["path"] for c in answer["commits"] for d in c["decisions"] for s in d["sources"])
        if record:
            relevant.update(record["status"]["stale"] or [])
        try:
            dirty = sorted(relevant.intersection(git_z(root, "diff", "-z", "--name-only", "--no-renames", sha)))
        except AtlasError:
            pass
    answer["worktree"] = {"at_snapshot": at_snapshot, "changed": dirty}
    return answer


def connection_context(answer: dict) -> dict:
    """Короткий ответ агенту из готовой карточки. История только файла доступна в полном ответе."""
    record = answer["record"]
    target = {k: record[k] for k in ("kind", "id", "path", "line")} if record else None
    changes = []
    for commit in answer["commits"]:
        symbols = [s for s in commit["symbols"] if not record or s["matches_target"]]
        if record and not symbols:
            continue
        changes.append(
            {
                "sha": commit["sha"],
                "via": commit["via"],
                "symbols": symbols,
                "tasks": commit["tasks"],
                "task_scope": commit["task_scope"],
                "decisions": commit["decisions"],
                "plans": commit["plans"],
                "unresolved": commit["unresolved"],
                "task_trailers": commit["task_trailers"],
                "ref_trailers": commit["ref_trailers"],
                "issues": commit["issues"],
            }
        )
    return {
        "schema": answer["schema"],
        "snapshot": answer["snapshot"],
        "target": target,
        "module": answer["module"],
        "candidates": answer["candidates"],
        "commits": changes,
        "tasks": [{k: t[k] for k in ("id", "path", "brief", "tests")} for t in answer["tasks"]],
        "brief_only": answer.get("brief_only"),
        "gaps": answer["gaps"],
        "mcp": answer["mcp"],
        "worktree": answer["worktree"],
        "omitted_commits": len(answer["commits"]) - len(changes),
    }


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _text(tree: Tree, path: str) -> str:
    return tree.read(path).decode("utf-8", "replace")


def _result_parts(path: str, text: str) -> list[str]:
    lines = text.split("\n")
    parts: list[str] = []
    sections = {title: section(lines, title) for title in TAILS}
    if all(found is None for found in sections.values()):
        parts.append(f"    итог без разделов формы 0.7: {path}")
    for title, found in sections.items():
        if found and found[1] and not is_none(found[1]):
            parts += [f"    {title}:", *(f"      {b}" for b in found[1])]
    rows: list[str] = []
    in_table = False
    for line in lines:
        if not line.strip().startswith("|"):
            in_table = False
            continue
        cells = _cells(line)
        if cells[:1] == ["инъекция"] and [c[:11] for c in cells[1:3]] == ["предсказано", "наблюдалось"]:  # 11 знаков
            in_table = True
        elif in_table and len(cells) >= 3 and all(c.isdecimal() for c in cells[1:3]) and int(cells[1]) != int(cells[2]):
            rows.append(f"      {cells[0]} — предсказано {cells[1]}, наблюдалось {cells[2]}")
    if rows:
        parts += [f"    Инъекции, где предсказано ≠ наблюдалось ({len(rows)}):", *rows]
    return parts


def _lead_parts(text: str) -> list[str]:
    rows: list[str] = []
    inside = False
    for line in text.split("\n"):
        if line.startswith("## "):
            inside = line.startswith("## Открыто для лида")
        elif inside and line.strip().startswith("|"):
            cells = _cells(line)
            if len(cells) >= 2 and re.fullmatch(r"О[0-9]+", cells[0]):
                rows.append(f"      {cells[0]}: {cells[1]}")
    return [f"    Открыто для лида ({len(rows)}):", *rows] if rows else []


def _tails(
    tree: Tree,
    slug: str,
    folder: str,
    own: str,
    status_of: dict[str, str],
    mods: dict[str, set[str]],
    wanted: list[str],
) -> list[str]:
    if not folder:
        return ["Хвосты прошлых задач плана: у плана нет каталога tasks/"]
    names = {p[len(folder) :] for p in tree.files() if p.startswith(folder) and "/" not in p[len(folder) :]}
    ids = {n.removesuffix(".result.md").removesuffix(".md") for n in names if n.endswith(".md")}
    blocks: list[tuple[str, str | None, list[str]]] = []
    for tid in sorted(ids, key=_natural):
        if tid == own or not re.fullmatch(TASK_ID_PATTERN, tid, re.ASCII):
            continue
        if wanted and mods.get(tid) and not mods[tid] & set(wanted):
            continue
        status = status_of.get(tid)
        parts: list[str] = []
        if f"{tid}.result.md" in names:
            parts += _result_parts(f"{folder}{tid}.result.md", _text(tree, f"{folder}{tid}.result.md"))
        if f"{tid}.md" in names and status != "done":
            parts += _lead_parts(_text(tree, f"{folder}{tid}.md"))
        if parts:
            blocks.append((tid, status, parts))
    return [f"Хвосты прошлых задач плана ({len(blocks)} задач):"] + [
        line for tid, status, parts in blocks for line in (f"  {slug}#{tid} ({status or '—'}):", *parts)
    ]


def _text_sources(
    tree: Tree, plan_path: str, tid: str, rows: list[dict], skip_ambiguous_bare: bool = False
) -> tuple[list[str], list[str]]:
    """(модули, пути) из строки задачи `- Task {id}:` плана: токены — id модуля либо путь (точный или суффикс)."""
    if plan_path not in tree.files():
        return [], []
    lines = _text(tree, plan_path).split("\n")
    start = next((i for i, line in enumerate(lines) if line.startswith(f"- Task {tid}:")), None)
    text = []
    for line in lines[start:] if start is not None else []:
        if text and (line.startswith(("- Task", "## "))):
            break
        text.append(line)
    files = tree.files()
    ids = {r["id"] for r in rows}
    found: set[str] = set()
    paths: set[str] = set()
    for token in re.findall(r"[A-Za-z0-9_./-]+", "\n".join(text)):
        token = token.strip("./-")
        if token in ids:
            found.add(token)
        if "/" in token or token.endswith(".py"):
            matches = [f for f in files if f == token or f.endswith("/" + token)]
            if skip_ambiguous_bare and "/" not in token and len(matches) > 1:
                continue  # голое имя с несколькими совпадениями (controller.py) при блоке FILES не берётся
            for path in matches:
                if module_of(path, rows) != OTHER:
                    found.add(module_of(path, rows))
                    paths.add(path)
    return sorted(found), sorted(paths)


_FILES_LABEL = re.compile(r"^[ \t]*FILES \(complete list")
_NEXT_LABEL = re.compile(
    r"^[ \t]*[A-Z][A-Z \-/]{2,}(?:[ \t]*\(.*)?:"
)  # метка раздела брифа (REDS, DESIGN…), как plans_ledger
_FILES_ENTRY = re.compile(r"^[ \t]*\d+\.[ \t]+(.+)$")
_DASH = re.compile(r"[ \t][—–][ \t]")
_LINE_SUFFIX = re.compile(r":\d+(?:[-–]\d+)?$")
_FILE_NAME = re.compile(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]+")


def _entry_paths(item: str) -> list[str]:
    """Имена файлов одного пункта FILES: список через запятую до « — », у каждого первое слово, без `:N`.

    Берётся только то, что выглядит файлом (есть расширение); слово без расширения, путь с пробелом (первое слово
    `scripts/atlas/my` от `my file.py`), каталог на «/» — мусор и отбрасываются, а не печатаются как кандидат.
    """
    names: list[str] = []
    for piece in _DASH.split(item, maxsplit=1)[0].split(","):
        words = piece.split()
        word = _LINE_SUFFIX.sub("", words[0].strip("`*")) if words else ""
        if _FILE_NAME.fullmatch(word):
            names.append(word)
    return names


def _canonical(path: str) -> bool:
    try:
        return norm_path(path) == path
    except AtlasError:
        return False


def _files_block(tree: Tree, path: str, rows: list[dict]) -> tuple[list[str], list[str]]:
    """(модули, пути) из блока `FILES (complete list …)` файла `tasks/<id>.md` плана; пусто, если блока нет.

    Пути берутся как написаны в нумерованных пунктах (файла может не быть в дереве — новый), если они канонические
    (`norm_path(p) == p`: без `./`, `..`) и лежат в модуле `modules.yaml`. Голое имя без «/» (`close.py`) берётся по
    правилу голых имён: один файл с таким именем в дереве — он, иначе (несколько или ни одного) не берётся.
    Блок кончается пустой строкой, заголовком `#` или меткой следующего раздела (`REDS:`); блоков в файле может быть
    несколько (по ролям) — берутся все; «Только читать» и продолжения пунктов не нумерованы и в счёт не идут.
    """
    if path not in tree.files():
        return [], []
    paths = _listed_paths(_text(tree, path), _paths_by_name(tree.files()))
    modules = {p: module_of(p, rows) for p in paths}
    return sorted(set(modules.values()) - {OTHER}), sorted(p for p in modules if modules[p] != OTHER)


def _paths_by_name(paths: list[str]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = defaultdict(list)
    for path in paths:
        result[path.rsplit("/", 1)[-1]].append(path)
    return result


def _listed_paths(text: str, by_name: dict[str, list[str]]) -> set[str]:
    return set(_file_locations(text, by_name))


def _file_locations(text: str, by_name: dict[str, list[str]]) -> dict[str, int]:
    """Первое подтверждение каждого однозначного пути в нумерованном FILES."""
    paths: dict[str, int] = {}
    inside = False
    for number, line in enumerate(prose_lines(text, legacy_tasks=True), 1):
        if _FILES_LABEL.match(line):
            inside = True
        elif not inside:
            continue
        elif not line.strip() or line.startswith("#") or _NEXT_LABEL.match(line):
            inside = False  # блоков может быть несколько (по ролям): берутся все
        elif m := _FILES_ENTRY.match(line):
            for name in _entry_paths(m[1]):
                candidates = [name] if "/" in name else by_name.get(name, [])
                if len(candidates) == 1 and _canonical(candidates[0]):
                    paths.setdefault(candidates[0], number)
    return paths


@lru_cache(maxsize=8)
def _declared_task_files(root: Path, sha: str) -> dict[str, dict[str, list[str]]]:
    tree = Tree(root, sha)
    rows = modules_for(tree)
    present = set(tree.files())
    paths = _paths_by_name(tree.files())
    briefs = {
        f"{plan_id}#{tid}": brief
        for plan_id, plan in plans_for(tree)[0]
        for tid, brief in task_briefs(plan, present).items()
    }
    data = tree.read_many(sorted(set(briefs.values())))
    result: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for task, brief in briefs.items():
        text = (data[brief] or b"").decode("utf-8-sig", "replace")
        for path in sorted(_listed_paths(text, paths)):
            if (module := module_of(path, rows)) != OTHER:
                result[module][task].append(f"FILES: {path}")
    return result


def _text_files(tree: Tree, plan_path: str, brief_path: str, tid: str, rows: list[dict]) -> tuple[list[str], list[str]]:
    """(модули, пути) «из текста задачи»: блок FILES файла `tasks/<id>.md` плюс однозначные пути строки плана.

    Блок FILES — главный (точные пути); из строки плана к нему добавляются пути, названные однозначно: с «/» или
    голое имя с одним совпадением (блок бывает по ролям и называет не все файлы задачи, как `watcher.py` на пине
    K0 1.2). Голое имя с несколькими совпадениями (`controller.py` в строке T5.3e.6) при блоке FILES не берётся.
    Нет блока или его пути вне модулей — прежний разбор строки плана целиком (контракт 1.6c: неоднозначное имя —
    все совпадения). Один выбор для `pack` и `brief` (объект задачи).
    """
    listed = _files_block(tree, brief_path, rows)
    if not listed[0]:
        return _text_sources(tree, plan_path, tid, rows)
    paths = sorted(set(listed[1]) | set(_text_sources(tree, plan_path, tid, rows, True)[1]))
    return sorted({module_of(p, rows) for p in paths}), paths


def _text_blocks(con: sqlite3.Connection, bid: int, tree: Tree, chosen: list[str], own_slug: str) -> list[str]:
    """«Находки по модулям» и «Другие планы по модулям» (ветка «из текста задачи»)."""
    per = {m: _findings_of(con, bid, m) for m in chosen}
    lines = [f"Находки по модулям ({sum(map(len, per.values()))}):"]
    for found in per.values():
        lines += [f"  {sev} {code} {node} {detail or '-'}" for sev, code, node, detail in found[:5]]
        lines += [f"  … ещё {len(found) - 5}"] if len(found) > 5 else []
    lines.append("Другие планы по модулям:")
    for module in chosen:
        groups = _module_work(con, bid, tree, module, exclude_plan=own_slug)
        if groups:
            lines.extend(f"  {module} · {line}" for line in _work_lines(groups))
        else:
            lines.append(f"  {module}: —")
    return lines


def _plan_address(con: sqlite3.Connection, bid: int, address: str) -> tuple[str, str, str]:
    row = con.execute(
        "SELECT p.id, p.path, substr(e.src, 13) FROM nodes p "
        "LEFT JOIN edges e ON e.build_id = p.build_id AND e.kind = 'source_of' AND e.dst = 'plan:' || p.id "
        "WHERE p.build_id = ? AND p.kind = 'plan' AND (p.id = ? OR p.path = ? OR e.src = 'plan_source:' || ?)",
        (bid, address, address, address),
    ).fetchone()
    if row is None:
        candidates = [
            path
            for (path,) in con.execute(
                "SELECT path FROM nodes WHERE build_id = ? AND kind = 'plan' ORDER BY path", (bid,)
            )
            if plan_slug(path) == address
        ]
        if len(candidates) > 1:
            raise AtlasError(f"atlas: ambiguous plan {address}: {', '.join(candidates)}")
        raise AtlasError("atlas: task not found")
    plan_id, path, companion = row
    directory = companion or path.removesuffix("/plan.md")
    folder = "" if directory.endswith(".md") else f"{directory}/tasks/"
    return plan_id, path, folder


def _task_address(
    con: sqlite3.Connection, bid: int, tree: Tree, address: str, tid: str
) -> tuple[str, str, str, str, str]:
    plan_id, plan_path, folder = _plan_address(con, bid, address)
    alias = con.execute(
        "SELECT e.dst, a.path FROM edges e JOIN nodes a "
        "ON a.build_id = e.build_id AND a.kind = 'task_alias' AND e.src = 'task_alias:' || a.id "
        "WHERE e.build_id = ? AND e.kind = 'alias_of' AND (e.src = ? OR e.dst = ?) ORDER BY a.path",
        (bid, f"task_alias:{plan_id}#{tid}", f"task:{plan_id}#{tid}"),
    ).fetchone()
    brief_path = f"{folder}{tid}.md" if folder else ""
    if alias:
        tid = alias[0].rpartition("#")[2]
        if brief_path not in tree.files():
            brief_path = alias[1]
    return plan_id, plan_path, folder, tid, brief_path


def pack(con: sqlite3.Connection, root: Path, ref: str, main_ref: str, task: str, modules: list[str]) -> list[str]:
    """Бриф задачи: модули, файлы-кандидаты в FILES (из git), хвосты прошлых задач плана."""
    slug, sep, tid = task.partition("#")
    if not (sep and slug and tid and re.fullmatch(TASK_ID_PATTERN, tid, re.ASCII)):
        raise AtlasError("atlas: task must be <slug>#<id>")
    sha = resolve(root, ref)
    tree = Tree(root, sha)
    rows = modules_for(tree)
    for module in modules:
        _module_row(rows, module)
    bid = build(con, root, sha, main_ref)
    slug, plan_path, folder, tid, brief_path = _task_address(con, bid, tree, slug, tid)
    node = con.execute(
        "SELECT status FROM nodes WHERE build_id = ? AND kind = 'task' AND id = ?", (bid, f"{slug}#{tid}")
    ).fetchone()
    if node is None:
        raise AtlasError("atlas: task not found")
    plan = dict(plans_for(tree)[0])[slug]
    listed_modules, listed_paths = _files_block(tree, brief_path, rows)
    tasks, times, paths = _resolved_plan_commits(con, bid, root, slug)
    mods: dict[str, set[str]] = defaultdict(set)  # id задачи -> модули её коммитов (без other)
    latest: dict[str, int] = {}  # id задачи -> время самого позднего коммита, тронувшего модуль
    owners: dict[str, set[str]] = defaultdict(set)  # путь -> id задач плана
    for s, ids in tasks.items():
        found = {module_of(p, rows) for p in paths.get(s, [])} - {OTHER}
        for t in ids:
            mods[t] |= found
            if found:
                latest[t] = max(latest.get(t, 0), times[s])
            for p in paths.get(s, []):
                owners[p].add(t)
    if modules:
        chosen, source = sorted(set(modules)), "--module"
    elif mods.get(tid):
        chosen = sorted(mods[tid] | set(listed_modules))
        source = "коммиты задачи и FILES" if listed_modules else "коммиты задачи"
    elif (text := _text_files(tree, plan_path, brief_path, tid, rows)) and text[0]:
        (chosen, text_paths), source = text, "из текста задачи"
    elif latest:
        newest = max(latest, key=lambda t: (latest[t], _natural(t)))
        chosen, source = sorted(mods[newest]), f"последняя задача плана с модулями — {newest}"
    else:
        chosen, source = [], ""
    present = set(tree.files())
    from_text = source == "из текста задачи"
    candidates = set(text_paths) if from_text else {p for p in owners if p in present}
    files = sorted(p for p in candidates | set(listed_paths) if module_of(p, rows) in chosen)
    head = f"{slug}#"
    status_of = {
        i[len(head) :]: st
        for i, st in con.execute(
            "SELECT id, status FROM nodes WHERE build_id = ? AND kind = 'task' AND substr(id, 1, ?) = ?",
            (bid, len(head), head),
        )
    }
    file_sources = [
        "из текста задачи"
        if from_text or (path in listed_paths and tid not in owners[path])
        else ", ".join(sorted(owners[path], key=_natural))
        for path in files
    ]
    return [
        f"Задача {task} — статус {node[0]}, план {plan_path}",
        f"Модули: {', '.join(chosen)} ({source})" if chosen else "Модули: — (у плана нет коммитов с модулями)",
        *([f"Прогресс плана: {_progress(plan)}"] if plan["dropped"] or plan["unknown"] else []),
        f"Файлы-кандидаты в FILES ({len(files)}):",
        *(f"  {path} — {source}" for path, source in zip(files, file_sources, strict=True)),
        *_tails(tree, slug, folder, tid, status_of, mods, chosen),
        *(_text_blocks(con, bid, tree, chosen, slug) if from_text else []),
    ]


def log(root: Path, main_ref: str, module: str, limit: int) -> list[str]:
    """Лог модуля: first-parent `main-ref` по путям модуля, группы по `Task:` (с боковой веткой слияния)."""
    sha = resolve(root, main_ref)
    rows = modules_for(Tree(root, sha))
    row = _module_row(rows, module)
    own = row["paths"]
    inner = [
        e
        for r in rows
        if r is not row
        for e in r["paths"]
        if any(o.endswith("/") and e.startswith(o) and len(e) > len(o) for o in own)
    ]
    spec = ["--", *(f":(literal){e}" for e in own), *(f":(exclude,literal){e}" for e in inner)]
    entries: list[tuple[str, int, str, list[str]]] = []
    raw = (
        _git(root, "log", "--first-parent", "-n", str(limit), sha, "--format=%H%x00%P%x00%ct%x00%B%x02", *spec)
        if own
        else b""
    )
    for entry in raw.decode("utf-8", "replace").split("\x02"):
        head = entry.lstrip("\n").split("\0", 3)
        if len(head) < 4:
            continue
        body = [head[3]]
        parents = head[1].split()
        if len(parents) > 1:
            side = _git(root, "log", *parents[1:], f"^{parents[0]}", "--format=%B%x02", *spec)
            body.append(side.decode("utf-8", "replace"))
        keys = dict.fromkeys(m.group(1) for m in map(_TASK_LINE.fullmatch, "\n".join(body).split("\n")) if m)
        entries.append((head[0], int(head[2]), head[3].split("\n", 1)[0].strip(), list(keys)))
    groups: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
    for s, t, subject, keys in entries:
        for key in keys or ["(без Task)"]:
            groups[key].append((s, t, subject))
    order = sorted(
        (k for k in groups if k != "(без Task)"), key=lambda k: (-max(t for _, t, _ in groups[k]), _natural(k))
    )
    lines = [f"Лог модуля {module} — first-parent {main_ref}, записей {len(entries)}"]
    for key in [*order, *(["(без Task)"] if "(без Task)" in groups else [])]:
        label = key if key == "(без Task)" else f"Task {key}"
        lines += [
            f"{label} ({len(groups[key])}):",
            *(f"  {s[:7]} {_date(t)} {_short(subj)}" for s, t, subj in groups[key]),
        ]
    return lines
