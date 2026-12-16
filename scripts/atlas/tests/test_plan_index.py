"""Связи из объявлений FILES в живых брифах, роли и границы плана."""

from __future__ import annotations

import json

from scripts.atlas.plan_index import build_plan_index
from scripts.atlas.tests.conftest import GitRepo
from scripts.plans_progress.plans_progress import assign_anchors, discover, to_json

_MODULES = """version: 1
modules:
  - id: service
    layer: app
    tier: feature
    docs: []
    parent: null
    purpose: Обработка сообщений
    paths: [src/service/]
  - id: worker
    layer: app
    tier: feature
    docs: []
    parent: null
    purpose: Выполнение работы
    paths: [src/worker/]
  - id: spare
    layer: app
    tier: feature
    docs: []
    parent: null
    purpose: Резерв
    paths: [src/spare/]
"""


def _plans(repo: GitRepo) -> list[dict]:
    plans = discover(repo.path)
    return json.loads(to_json(plans, assign_anchors(plans)))


def test_plan_index_uses_working_tree_files_and_separate_briefs(repo: GitRepo) -> None:
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "ignored/\n")
    repo.write("src/service/app.py", "")
    repo.write("src/service/common.py", "")
    repo.write("src/worker/common.py", "")
    repo.commit("module map and tracked sources")
    repo.write("src/worker/consumer.py", "")
    repo.write("ignored/consumer.py", "")
    repo.write(
        "plans/live/plan.md",
        "# Live\n\n## Зачем — описание\n\nРазнести обработку.\n\n## Порядок выполнения\n\n"
        "- Task 1.1: Доставка [PENDING]\n"
        "- Task 1.2: Упоминание src/service/app.py [PENDING]\n"
        "- Task 1.3: Неоднозначное имя [PENDING]\n",
    )
    repo.write(
        "plans/live/tasks/1.1.md",
        "# Task 1.1 — Доставка\n\nFILES (complete list):\n1. src/service/app.py\n2. src/service/new.py\n",
    )
    repo.write("plans/live/tasks/1.1.tester.md", "# Бриф тестировщика\n\nFILES (complete list):\n1. consumer.py\n")
    repo.write(
        "plans/live/tasks/1.3.md", "# Task 1.3 — Файл\n\nFILES (complete list):\n1. common.py\n2. new/absent.py\n"
    )
    repo.write("plans/live/tasks/1.2.result.md", "# Отчёт\n\nFILES (complete list):\n1. src/service/app.py\n")
    repo.write("plans/_archive/old/plan.md", "# Old\n\n## Порядок выполнения\n\n- Task 1.1: Архив [PENDING]\n")
    repo.write(
        "plans/_archive/old/tasks/1.1.md", "# Task 1.1 — Архив\n\nFILES (complete list):\n1. src/service/app.py\n"
    )
    plans = _plans(repo)
    data = build_plan_index(repo.path, plans)

    assert [row["id"] for row in data["modules"]] == ["service", "spare", "worker"]
    assert data["modules"][0] == {"id": "service", "purpose": "Обработка сообщений", "paths": ["src/service/"]}
    live = next(plan for plan in plans if plan["path"] == "plans/live/plan.md")
    links = [row for row in data["links"] if row["task"] == "1.1" and row["group"] != "history"]
    assert [row["module"] for row in links] == ["service", "worker"]
    assert [row["brief"] for row in links] == ["plans/live/tasks/1.1.md", "plans/live/tasks/1.1.tester.md"]
    assert [row["files"] for row in links] == [["src/service/app.py", "src/service/new.py"], ["src/worker/consumer.py"]]
    assert all(row["anchor"] == live["anchor"] and row["title"] == "Доставка" for row in links)
    assert all(row["goal"] == "Разнести обработку." and row["status"] == "pending" for row in links)
    history = [row for row in data["links"] if row["group"] == "history"]
    assert [(row["plan"], row["task"], row["goal"]) for row in history] == [("old", "1.1", "")]
    assert [(row["task"], row["reason"]) for row in data["gaps"]] == [
        ("1.2", "missing_brief"),
        ("1.3", "no_module_files"),
    ]


def test_plan_index_assigns_companion_brief_to_its_declared_card(repo: GitRepo) -> None:
    repo.write("modules.yaml", _MODULES)
    rows = "\n## Порядок выполнения\n\n- Task 1.1: Первая [PENDING]\n- Task 1.2: Вторая [PENDING]\n"
    repo.write("plans/name.md", "# Flat\n\n## Цель\n\n" + "А" * 330 + "\n" + rows)
    repo.write("plans/name/plan.md", "# Directory\n" + rows)
    repo.write(
        "plans/name/tasks/1.1.md",
        "# Task 1.1 — Первая\n\nPLAN: plans/name.md\n\nFILES (complete list):\n1. src/service/first.py\n",
    )
    repo.write(
        "plans/name/tasks/1.2.md",
        "# Task 1.2 — Вторая\n\nFILES (complete list):\n1. src/worker/second.py\n",
    )
    plans = _plans(repo)
    data = build_plan_index(repo.path, plans)
    anchors = {row["path"]: row["anchor"] for row in plans}
    expected = {"1.1": (anchors["plans/name.md"], "А" * 300), "1.2": (anchors["plans/name/plan.md"], "")}
    assert {row["task"]: (row["anchor"], row["goal"]) for row in data["links"]} == expected
    assert len(data["links"]) == 2
    assert {(row["anchor"], row["task"]) for row in data["gaps"]} == {
        (anchors["plans/name.md"], "1.2"),
        (anchors["plans/name/plan.md"], "1.1"),
    }


def test_gap_explains_the_brief_without_guessing_paths_or_owners(repo: GitRepo) -> None:
    repo.write("modules.yaml", _MODULES)
    repo.write("src/service/main.py", "")
    repo.write("src/worker/main.py", "")
    repo.write("notes/misc.md", "")
    repo.write(
        "plans/now/plan.md",
        "# Now\n\n## Порядок выполнения\n\n" + "".join(f"- Task 1.{i}: A [PENDING]\n" for i in range(1, 8)),
    )
    bodies = [
        "~~~\nFiles: `src/worker/main.py`\n~~~\n"
        "Файлы: `src/service/main.py`, `main.py`, `notes/misc.md`, `src/worker/not_here.py`\n"
        "ACCEPTANCE: `src/worker/main.py`",
        "FILES (complete list):\n1. notes/misc.md",
        "FILES (complete list):\n1. main.py",
        "PLAN: plans/other/plan.md\nFiles: `src/worker/main.py`",
        "Текст `src/service/main.py`",
        "```\nTASK: 1.6 PLAN: plans/other/plan.md\nFiles: `src/worker/main.py`\n```",
        "TASK: 1.7 PLAN: plans/other/plan.md\nFiles: `src/worker/main.py`",
    ]
    for i, body in enumerate(bodies, 1):
        repo.write(f"plans/now/tasks/1.{i}.md", f"# Task 1.{i}\n{body}\n")
    data = build_plan_index(repo.path, _plans(repo))
    assert not data["links"]
    gaps = {row["task"]: row for row in data["gaps"]}
    for tid in ("1.4", "1.6", "1.7"):
        assert gaps[tid]["briefs"] == []
        assert gaps[tid]["reason"] == "missing_brief"
    details = [brief for row in gaps.values() for brief in row["briefs"]]
    assert [b["detail"] for b in details] == ["freeform_files", "outside_modules", "unresolved_files", "no_files_label"]
    assert [b["hints"] for b in details] == [{"src/service/main.py": 5}, {}, {}, {}]
