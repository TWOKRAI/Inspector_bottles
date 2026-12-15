"""Адаптер `plans`: узлы plan/task и рёбра in_plan из `plans_progress --json` (Task 1.3a, 1.3b).

Purpose: распаковывает только `plans/` ревизии сборки и зовёт plans_progress подпроцессом (`--json --root`);
    `plans_for` отдаёт один разбор адаптерам `plans` и `commits` (lru_cache); `live_plans` — тот же вызов
    на корне checkout для значения `plans` в `--json`. Находка RESULT_FORM (Task 1.9a) считается там же по
    распакованным `plans/**/tasks/*.result.md` и уходит только в `plans`; версия адаптера хеширует и result_form.py.
Public API: PLANS_PROGRESS, PLANS_TIMEOUT, PlansAdapter, RESULT_FORM_PY, adapter_version, live_plans, plans_for,
    plan_sources, prose_lines, requirements_for.
Stability: lite
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import subprocess
import sys
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from scripts.atlas import result_form
from scripts.atlas.schema import AdapterOutput, BuildContext, Edge, Finding, Node
from scripts.atlas.tree import AtlasError, Tree

__all__ = [
    "PLANS_PROGRESS",
    "PLANS_TIMEOUT",
    "RESULT_FORM_PY",
    "PlansAdapter",
    "adapter_version",
    "live_plans",
    "plan_slug",
    "plan_sources",
    "prose_lines",
    "task_briefs",
    "plans_for",
    "requirements_for",
]

PLANS_PROGRESS = Path(__file__).resolve().parents[2] / "plans_progress" / "plans_progress.py"
PLANS_TIMEOUT = 120
RESULT_FORM_PY = Path(result_form.__file__).resolve()
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}_")
_LINK = re.compile(r"\]\(([^\s)#]+)(?:#[^\s)]*)?\)")
_PLAN_PATH = re.compile(r"(?<![\w/.-])plans/[\w./-]+\.md(?![\w/.-])")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_REQ_ID = r"[A-Z][A-Z0-9_-]*"
_REQ_DEFINITION = re.compile(rf"Req:[ \t]+({_REQ_ID})[ \t]+—[ \t]+(\S.*)")
_REQ_LINK = re.compile(rf"Req:[ \t]+({_REQ_ID})")
_INVALID_UTF8 = re.compile(r"[\udc80-\udcff]")


def adapter_version(base: int, path: Path | None = None, *more: Path) -> int:
    """Версия адаптера: `base` (руками) × 2**48 + 12 hex sha256 байт файлов `path` (None = plans_progress) и `more`.

    Нет любого из файлов -> 0 вместо хеша.
    """
    digest = hashlib.sha256()
    try:
        for file in (PLANS_PROGRESS if path is None else path, *more):
            digest.update(file.read_bytes())
        stamp = int(digest.hexdigest()[:12], 16)
    except OSError:
        stamp = 0
    return base * 2**48 + stamp


def _run(root: Path) -> list[dict[str, Any]]:
    """`plans_progress --json --root <root>`; сбой, таймаут или не-JSON на stdout -> AtlasError."""
    try:
        proc = subprocess.run(
            [sys.executable, str(PLANS_PROGRESS), "--json", "--root", str(root)],
            capture_output=True,
            check=False,
            timeout=PLANS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise AtlasError("atlas: plans_progress --json timed out") from None
    data: Any = None
    if proc.returncode == 0:
        try:
            data = json.loads(proc.stdout.decode("utf-8"))
        except ValueError:  # UnicodeDecodeError и JSONDecodeError — потомки ValueError
            data = None
    if not isinstance(data, list):
        if proc.stderr:  # диагностика самого инструмента — отдельный поток, не текст ошибки
            sys.stderr.write(proc.stderr.decode("utf-8", "replace"))
        raise AtlasError(f"atlas: plans_progress --json failed (exit {proc.returncode})")
    return data


def live_plans(root: Path) -> list[dict[str, Any]]:
    """Живой вывод plans_progress для корня checkout без изменений."""
    return _run(Path(root))


def plan_slug(path: str) -> str:
    """Историческое короткое имя основного документа или каталога плана."""
    source = PurePosixPath(path)
    is_main = source.name == "plan.md" and source.parent.name not in {"plans", "_archive"}
    name = source.parent.name if is_main else source.name.removesuffix(".md")
    return _DATE_PREFIX.sub("", name)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _references(target: Path, doc: Path, text: str) -> set[str]:
    parent = doc.parent.relative_to(target).as_posix()
    return {posixpath.normpath(posixpath.join(parent, link)) for link in _LINK.findall(text)} | set(
        _PLAN_PATH.findall(text)
    )


def _companions(target: Path, sources: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Распознаёт соседний каталог с брифами или фазами по ссылкам на основной .md."""
    companions: dict[str, str] = {}
    for path, plan in sources.items():
        main = f"{path}.md"
        folder = target / path
        if main not in sources or not folder.is_dir():
            continue
        phases = sorted(folder.glob("*.md"))
        documents = phases + [folder / "tasks" / f"{task['id']}.md" for task in plan["tasks"]]
        main_doc = target / main
        forward = _references(target, main_doc, _read(main_doc))
        if phases:
            main_ids = {t["id"] for t in sources[main]["tasks"]}
            if any(t["id"] not in main_ids for t in plan["tasks"]):
                continue
        linked_from_main = any(doc.relative_to(target).as_posix() in forward for doc in documents)
        for doc in documents:
            if not doc.is_file():
                continue
            text = _read(doc)
            declares_owner = not phases and any(
                line.startswith("PLAN:") and main in _references(target, doc, line) for line in text.splitlines()
            )
            if declares_owner or (linked_from_main and main in _references(target, doc, text)):
                companions[path] = main
                break
    return companions


def _merge_companion(target: Path, main: dict[str, Any], companion: dict[str, Any]) -> None:
    tasks = {task["id"]: task for task in main["tasks"]}
    folder = companion["path"]
    for task in companion["tasks"]:
        tid = task["id"]
        bare = tid.removeprefix("T")
        # У старых брифов T1.9a — имя файла, а заголовок объявляет Task 1.9a.
        if bare != tid and tid not in tasks and bare in tasks:
            brief = target / folder / "tasks" / f"{tid}.md"
            heading = rf"^# Task {re.escape(bare)}(?:[ \t:—-]|$)"
            if brief.is_file() and re.search(heading, _read(brief), re.M):
                main["task_aliases"][tid] = (bare, brief.relative_to(target).as_posix())
                continue
        if tid not in tasks:
            rel = f"{folder}/tasks/{tid}.md"
            source = rel if (target / rel).is_file() else folder
            tasks[tid] = {**task, "source": source}
    main["tasks"] = list(tasks.values())
    main["companion"] = folder


def _result_findings(target: Path, plan_ids: dict[str, str]) -> list[Finding]:
    """RESULT_FORM по `plans/**/tasks/*.result.md` распакованного `plans/`; узел `result:<slug>#<id>` (ADR-ATL-001)."""
    out: list[Finding] = []
    for file in sorted((target / "plans").rglob("tasks/*.result.md")):
        rel = file.relative_to(target)
        if rel.parent.parent == Path("plans"):  # `plans/tasks/` — каталога плана над tasks/ нет
            continue
        found = result_form.violations(file.read_bytes().decode("utf-8-sig", "replace"))
        if found:
            slug = plan_ids.get(rel.parent.parent.as_posix(), _DATE_PREFIX.sub("", rel.parent.parent.name))
            node = f"result:{slug}#{file.name.removesuffix('.result.md')}"
            message = "Итог не по форме 0.7: " + "; ".join(text for _, text in found)
            out.append(Finding("RESULT_FORM", "warning", node, ",".join(t for t, _ in found), message, rel.as_posix()))
    return out


def plan_sources(target: Path) -> dict[str, dict[str, Any]]:
    """Общий разбор планов и каталогов брифов в выгрузке Git или в рабочей копии."""
    plans = _run(target)
    sources = {plan["path"]: {**plan, "task_aliases": {}} for plan in sorted(plans, key=lambda p: p["path"])}
    for source in sources.values():
        ids = [task["id"] for task in source["tasks"]]
        if len(set(ids)) != len(ids):
            raise AtlasError("atlas: duplicate task id in one plan")
    for folder, main in _companions(target, sources).items():
        _merge_companion(target, sources[main], sources.pop(folder))
    return sources


@lru_cache(maxsize=8)
def _load(script: str, root: str, ref: str) -> tuple[tuple[tuple[str, dict[str, Any]], ...], tuple[Finding, ...]]:
    tree = Tree(root, ref)
    if not any(f.startswith("plans/") for f in tree.files()):
        return (), ()
    with tree.materialize("plans") as target:
        sources = plan_sources(target)

        by_slug: dict[str, list[str]] = {}
        for path in sources:
            by_slug.setdefault(plan_slug(path), []).append(path)
        plans_by_id = []
        findings = []
        folder_ids = {}
        for path, plan in sources.items():
            slug = plan_slug(path)
            candidates = by_slug[slug]
            plan_id = slug if len(candidates) == 1 else path
            if plan_id == path:
                message = f"Slug «{slug}» неоднозначен: {', '.join(candidates)}"
                findings.append(Finding("PLAN_SLUG_COLLISION", "warning", f"plan:{plan_id}", slug, message, path))
            plans_by_id.append((plan_id, plan))
            if path.endswith("/plan.md"):
                folder_ids[path.removesuffix("/plan.md")] = plan_id
            elif not path.endswith(".md"):
                folder_ids[path] = plan_id
            if companion := plan.get("companion"):
                folder_ids[companion] = plan_id
        findings.extend(_result_findings(target, folder_ids))
    return tuple(plans_by_id), tuple(findings)


def plans_for(tree: Tree) -> tuple[tuple[tuple[str, dict[str, Any]], ...], tuple[Finding, ...]]:
    """Планы с ID реестра, путями и псевдонимами; один запуск plans_progress на ключ кэша."""
    return _load(str(PLANS_PROGRESS), str(tree.root), tree.ref)


def task_briefs(plan: dict[str, Any], present: set[str]) -> dict[str, str]:
    """Адреса брифов с учётом соседнего каталога и старых имён задач."""
    path = plan["path"]
    folder = plan.get("companion") or path.removesuffix("/plan.md")
    briefs = {}
    for task in plan["tasks"]:
        tid = task["id"]
        candidate = task.get("source") or f"{folder}/tasks/{tid}.md"
        if candidate in present:
            briefs[tid] = candidate
    for tid, alias_path in plan["task_aliases"].values():
        briefs.setdefault(tid, alias_path)
    return briefs


def prose_lines(text: str, *, legacy_tasks: bool = False) -> Iterator[str]:
    """Маскирует примеры. Старые брифы по ролям целиком обёрнуты в три обратные кавычки."""
    fence = ""
    role_block = False
    lines = text.split("\n")
    for i, line in enumerate(lines):
        line = line.rstrip()
        if marker := _FENCE.fullmatch(line):
            delimiter, tail = marker.groups()
            if fence:
                if delimiter.startswith(fence) and not tail:
                    fence = ""
                    role_block = False
            elif delimiter[0] == "~" or "`" not in tail:
                fence = delimiter
                role_block = (
                    legacy_tasks
                    and line == "```"
                    and i + 1 < len(lines)
                    and re.match(r"^TASK: .+\sPLAN: plans/\S+\.md\s*$", lines[i + 1]) is not None
                )
            yield ""
        else:
            yield "" if fence and not role_block else line


def _requirement_rows(blob: bytes, form: re.Pattern[str]) -> Iterator[tuple[int, str, re.Match[str] | None]]:
    for number, line in enumerate(prose_lines(blob.decode("utf-8-sig", "surrogateescape")), 1):
        if line.startswith("Req:"):
            if _INVALID_UTF8.search(line):
                escaped = line.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
                yield number, f"UTF-8: {escaped}", None
            else:
                yield number, line, form.fullmatch(line)


def requirements_for(tree: Tree, documents: tuple[str, ...]) -> tuple[list[dict], list[dict], list[Finding]]:
    """Критерии в порядке путей и ссылки в порядке задач, внутри файла по строкам."""
    if not documents:
        return [], [], []

    present = set(tree.oids())
    plans, _ = plans_for(tree)
    briefs = sorted(
        (f"{plan_id}#{tid}", path)
        for plan_id, plan in plans
        for tid, path in task_briefs(plan, present).items()
        if path in present
    )
    blobs = tree.read_many(sorted((set(documents) | {path for _, path in briefs}) & present))
    definitions = []
    links = []
    findings = []
    by_id: dict[str, list[dict]] = {}
    for path in sorted(set(documents)):
        blob = blobs.get(path)
        if blob is None:
            findings.append(Finding("REQ_DOC_MISSING", "blocking", f"doc:{path}", "", "Документ отсутствует", path))
            continue
        for line, row, match in _requirement_rows(blob, _REQ_DEFINITION):
            if match is None:
                message = f"Строка {line}: неверный формат критерия"
                findings.append(Finding("REQ_MALFORMED", "blocking", f"doc:{path}", row, message, path))
                continue
            ident, text = match.groups()
            definition = {
                "id": ident,
                "path": path,
                "line": line,
                "text": text,
                "digest": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            }
            definitions.append(definition)
            matches = by_id.setdefault(ident, [])
            matches.append(definition)
            count = len(matches)
            if count > 1:
                first = matches[0]
                message = f"Строка {line}: {ident} уже определено в {first['path']}:{first['line']}"
                findings.append(Finding("REQ_DUPLICATE", "blocking", f"requirement:{ident}", str(count), message, path))

    for task, path in briefs:
        for line, row, match in _requirement_rows(blobs[path] or b"", _REQ_LINK):
            if match is None:
                message = f"Строка {line}: неверный формат ссылки"
                findings.append(Finding("REQ_MALFORMED", "blocking", f"task:{task}", row, message, path))
                continue
            ident = match[1]
            links.append({"id": ident, "task": task, "path": path, "line": line})
            if ident not in by_id:
                message = f"Строка {line}: неизвестное требование {ident}"
                findings.append(Finding("REQ_UNKNOWN", "blocking", f"task:{task}", ident, message, path))

    linked = {link["id"] for link in links}
    for ident, matches in by_id.items():
        if ident not in linked:
            path = matches[0]["path"]
            findings.append(
                Finding("REQ_UNLINKED", "warning", f"requirement:{ident}", "", "Требование без задачи", path)
            )
    return definitions, links, findings


class PlansAdapter:
    name = "plans"
    _BASE = 3

    @property
    def version(self) -> int:
        return adapter_version(self._BASE, PLANS_PROGRESS, RESULT_FORM_PY)

    def collect(self, ctx: BuildContext) -> AdapterOutput:
        plans, findings = plans_for(ctx.tree)
        out = AdapterOutput(findings=list(findings))
        for plan_id, plan in plans:
            out.nodes.append(Node("plan", plan_id, plan["path"], plan["header_status"]))
            if companion := plan.get("companion"):
                out.nodes.append(Node("plan_source", companion, companion))
                out.edges.append(Edge("source_of", f"plan_source:{companion}", f"plan:{plan_id}", "companion"))
            for task in plan["tasks"]:
                task_id = f"{plan_id}#{task['id']}"
                source = task.get("source")
                out.nodes.append(Node("task", task_id, source or plan["path"], task["status"]))
                via = "companion-task" if source else "plan-line"
                out.edges.append(Edge("in_plan", f"task:{task_id}", f"plan:{plan_id}", via))
            for alias, (tid, path) in plan["task_aliases"].items():
                alias_id = f"{plan_id}#{alias}"
                out.nodes.append(Node("task_alias", alias_id, path))
                out.edges.append(Edge("alias_of", f"task_alias:{alias_id}", f"task:{plan_id}#{tid}", "brief-heading"))
        return out
