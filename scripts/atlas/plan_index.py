"""Связи модулей с брифами рабочей копии по объявленным спискам FILES."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

from scripts.atlas.adapters.plans import _references, prose_lines
from scripts.atlas.consistency import brief_conflict
from scripts.atlas.modules import OTHER, load_modules, resolve
from scripts.atlas.tree import AtlasError, git_z
from scripts.atlas.views import _FILES_LABEL, _OPEN, _file_locations, _paths_by_name, _task_group
from scripts.plans_ledger import _BACKTICK_SPAN_RE, _FIELD_PATTERNS, _unfenced_lines
from scripts.plans_progress.plans_progress import ID_PATTERN, find_status

__all__ = ["build_plan_index"]

_ROLES = ("", ".debugger", ".developer", ".junior", ".lead", ".teamlead", ".tester")
_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*#*\s*$")
_GOAL = re.compile(r"^(?:Цел[ьи]|Зачем|Коротко для владельца)(?:\s*\([^)]*\))?(?:\s*[:—–-]\s*(.*))?$", re.IGNORECASE)


def _read_text(root: Path, path: Path) -> str | None:
    try:
        target = path.resolve()
        if target.is_relative_to(root) and target.is_file():
            return target.read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, RuntimeError):
        pass
    return None


def _goal(text: str) -> str:
    section = False
    fallback = ""
    lines = []
    for line, fenced in _unfenced_lines(text):
        if fenced:
            continue
        if heading := _HEADING.fullmatch(line):
            if section:
                break
            goal = _GOAL.fullmatch(heading[1])
            if goal is not None:
                section = True
                fallback = goal[1] or ""
        elif section and line.strip():
            lines.append(line)
    return " ".join((" ".join(lines) or fallback).split())[:300].rstrip()


def _plan_folder(path: Path) -> Path:
    if path.name == "plan.md":
        return path.parent
    return path.with_suffix("") if path.suffix == ".md" else path


def _file_note(line: str) -> str:
    parts = re.split(r"\s+[—–]\s+", line, maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else ""


def _brief_owner(root: Path, path: Path, text: str, plans: dict[str, set[str]], task: str, read=None) -> set[str]:
    owners = set()
    for line in prose_lines(text, legacy_tasks=True):
        if line.startswith("TASK:"):
            # Legacy role briefs put PLAN on the same line, after the task title.
            line = re.sub(r"^TASK:.*?\s+PLAN:", "PLAN:", line)
        if line.startswith("PLAN:"):
            owners.update(_references(root, path, line))
    if owners:
        return owners & plans.keys()

    # При совпадении имён берём собственный каталог плана. Взаимные явные ссылки
    # связывают бриф с отдельным одноимённым Markdown-планом.
    folder_name = path.parent.parent.relative_to(root).as_posix()
    flat = f"{folder_name}.md"
    if task in plans.get(flat, ()) and flat in _references(root, path, text):
        flat_text = (read(flat) if read else _read_text(root, root / flat)) or ""
        if path.relative_to(root).as_posix() in _references(root, root / flat, flat_text):
            return {flat}
    for direct in (f"{folder_name}/plan.md", folder_name):
        if task in plans.get(direct, ()):
            return {direct}
    return {flat} if task in plans.get(flat, ()) else set()


_TASK_LINE = re.compile(rf"^ {{0,3}}[-*]\s+Task\s+({ID_PATTERN})\s*(:|—|–|-)\s+")


def _declarations(plan, text):
    """Literal task lines can survive a transfer even outside the canonical task section."""
    parsed = {task["id"]: task for task in plan["tasks"]}
    matches = [(n, line, hit) for n, line in enumerate(prose_lines(text), 1) if (hit := _TASK_LINE.match(line))]
    counts = Counter(hit[1] for _, _, hit in matches)
    for n, line, hit in matches:
        tid = hit[1]
        task = parsed.get(tid)
        marker = find_status(line)
        status = marker[0] if marker else None
        # A note, a duplicate or an unsupported syntax cannot establish canonical status.
        confirmed = task and counts[tid] == 1 and hit[2] == ":" and status == task["status"]
        yield dict(
            task=tid,
            source=f"{plan['path']}:{n}",
            anchor=plan["anchor"],
            plan=plan["plan"],
            status=status if confirmed else None,
            line_status=status,
            text=line[:500],
            group=_task_group(plan, task) if confirmed else "text_only",
            archived=plan["archived"],
        )


def _brief_gap(root, brief, text, locations, existing, rows):
    """Keep Files mentions separate from the numbered scope used by pack and focus."""
    detail = "outside_modules" if locations else "no_files_label"
    hints = {}
    for n, line in enumerate(prose_lines(text, legacy_tasks=True), 1):
        if _FILES_LABEL.match(line):
            if not locations:
                detail = "unresolved_files"
        elif _FIELD_PATTERNS["Files"].match(line):
            if detail == "no_files_label":
                detail = "freeform_files"
            for path in _BACKTICK_SPAN_RE.findall(line):
                if "/" not in path or path not in existing or resolve(path, rows) == OTHER:
                    continue
                file = root / path
                try:
                    if file.resolve() == file and file.is_file():
                        hints.setdefault(path, n)
                except (OSError, RuntimeError):
                    continue
    return dict(path=brief.relative_to(root).as_posix(), detail=detail, hints=hints)


def build_plan_index(root: Path, plans: list[dict]) -> dict:
    """Индекс заявленных файлов из плана и его брифов в рабочей копии Git."""
    root = root.resolve()
    config = root / "modules.yaml"
    if not config.resolve().is_relative_to(root):
        raise AtlasError("atlas: modules.yaml указывает за пределы корня")
    rows = load_modules(config)
    modules = [{key: row[key] for key in ("id", "purpose", "paths")} for row in sorted(rows, key=lambda row: row["id"])]
    existing = set(git_z(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", skip_undecodable=True))
    by_name = _paths_by_name(sorted(existing))
    plan_tasks = {plan["path"]: {task["id"] for task in plan["tasks"]} for plan in plans}
    links = []
    gaps = []
    issues = []
    declarations = []
    for plan in plans:
        path = Path(plan["path"])
        folder = _plan_folder(path)
        local = path.is_relative_to("plans") and ".." not in path.parts
        text = (_read_text(root, root / path) or "") if local else ""
        goal = _goal(text)
        declarations.extend(_declarations(plan, text))
        for task in plan["tasks"]:
            tid = task["id"]
            group = _task_group(plan, task)
            label = {"plan": plan["plan"], "anchor": plan["anchor"], "task": tid, "title": task["title"]}
            ambiguous = linked = False
            briefs = []
            if local and tid == Path(tid).name:
                for role in _ROLES:
                    brief = root / folder / "tasks" / f"{tid}{role}.md"
                    text = _read_text(root, brief)
                    if text is None:
                        continue
                    owners = _brief_owner(root, brief, text, plan_tasks, tid)
                    if len(owners) > 1:
                        ambiguous |= plan["path"] in owners
                        continue
                    if plan["path"] not in owners:
                        continue
                    if not role and group != "history" and task["status"] in _OPEN:
                        if issue := brief_conflict(plan, task, brief.relative_to(root).as_posix(), text):
                            issues.append(issue)
                            group = "conflict"
                    by_module = defaultdict(list)
                    locations = _file_locations(text, by_name)
                    lines = text.split("\n")
                    for listed in sorted(locations):
                        if (module := resolve(listed, rows)) != OTHER:
                            by_module[module].append(listed)
                    if not by_module and group != "history" and task["status"] in _OPEN:
                        briefs.append(_brief_gap(root, brief, text, locations, existing, rows))
                    for module, files in sorted(by_module.items()):
                        links.append(
                            {
                                **label,
                                "module": module,
                                "plan_path": plan["path"],
                                "goal": goal,
                                "task_goal": _goal(text),
                                "status": task["status"],
                                "group": group,
                                "brief": brief.relative_to(root).as_posix(),
                                "files": files,
                                "file_lines": {p: locations[p] for p in files},
                                "file_notes": {
                                    p: note[:180] for p in files if (note := _file_note(lines[locations[p] - 1]))
                                },
                            }
                        )
                        linked = True
            if not linked and group != "history" and task["status"] in _OPEN:
                reason = "ambiguous_brief" if ambiguous else "no_module_files" if briefs else "missing_brief"
                gaps.append(dict(**label, reason=reason, group=group, plan_path=plan["path"], briefs=briefs))
    return {"modules": modules, "links": links, "gaps": gaps, "declarations": declarations, "issues": issues}
