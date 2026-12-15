"""Контекст задачи привязан к одному снимку и не исполняет текст брифа."""

from __future__ import annotations

import json
from typing import Any

import pytest

from scripts.atlas.brief import context_fields
from scripts.atlas.task_context import task_context
from scripts.atlas.tests.conftest import GitRepo
from scripts.atlas.tests.test_plan_index import _MODULES

_PLAN = "plans/2026-10-01_alpha/plan.md"
_BRIEF = "plans/2026-10-01_alpha/tasks/1.1.md"
_APP = "src/service/app.py"
_TEST = "src/service/tests/test_contract.py"
_OTHER = "src/worker/other.py"
_PLAN_TEXT = "# Alpha\n\n## Порядок выполнения\n\n- Task 1.1: Доставка [PENDING]\n- Task 1.2: Без брифа [PENDING]\n"


def _seed(repo: GitRepo, brief: str) -> str:
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "ignored/\n")
    repo.write(_PLAN, _PLAN_TEXT)
    repo.write(_BRIEF, brief)
    repo.write(_APP, "raise RuntimeError('source must not be imported')\n")
    repo.write(_TEST, "raise RuntimeError('tests must not be imported')\n")
    repo.write(_OTHER, "value = 1\n")
    return repo.commit("initial task, modules, and sources")


def test_context_fields_extracts_labels_with_source_lines_outside_fences() -> None:
    assert context_fields("TESTS (команда): python -m pytest a.py::test_it\nACCEPTANCE (а): foo: bar") == [
        {"field": "TESTS", "line": 1, "text": "python -m pytest a.py::test_it"},
        {"field": "ACCEPTANCE", "line": 2, "text": "foo: bar"},
    ]
    body = (
        "# Task 1.1\n"
        "TASK: 1.1 — Доставка\n"
        "\n"
        "~~~~sh\n"
        "```\n"
        "FILES (complete list):\n"
        "1. src/worker/example.py\n"
        "~~~\n"
        "TESTS: python -m example\n"
        "~~~~~\n"
        "\n"
        "FILES (complete list):\n"
        "1. src/service/app.py\n"
        "\n"
        "ACCEPTANCE: Сохранить результат\n"
        "  при повторном пуске.\n"
        "\n"
        "- **Module contract:** Первая отправка одна.\n"
        "\n"
        "REDS:\n"
    )
    assert context_fields(body) == [
        {"field": "TASK", "line": 2, "text": "1.1 — Доставка"},
        {"field": "FILES", "line": 12, "text": "1. src/service/app.py"},
        {"field": "ACCEPTANCE", "line": 15, "text": "Сохранить результат при повторном пуске."},
        {"field": "CONTRACT", "line": 18, "text": "Первая отправка одна."},
    ]


def test_pack_worktree_reports_tracked_and_untracked_paths_without_running_commands(repo: GitRepo, atlas: Any) -> None:
    marker = repo.path / "ran.txt"
    create_marker = f'python -c "from pathlib import Path; Path({str(marker)!r}).touch()"'
    body = (
        f"# Task 1.1\n\n````sh\n```\nFILES (complete list):\n1. {_OTHER}\nTESTS: {create_marker}\n`````\n\n"
        f"FILES (complete list):\n1. {_APP}\n2. {_TEST}\n3. draft.py\n4. src/service/future.py\n\n"
        f"ACCEPTANCE: Доставить.\n\nTESTS: {create_marker}\n"
    )
    head = _seed(repo, body)
    repo.write(_APP, "raise RuntimeError('changed source must not be imported')\n")
    repo.write(_OTHER, "value = 2\n")
    repo.write("src/service/draft.py", "")
    repo.write("notes.md", "вне списка\n")
    repo.write("ignored/sample.md", "игнорируется\n")

    output = atlas(repo, "pack", "alpha#1.1", "--format", "json", "--worktree")
    assert output.code == 0, output.err
    result = json.loads(output.out)
    assert result["snapshot"]["source"] == "worktree"
    assert result["snapshot"]["sha"] == head
    assert len(result["snapshot"]["inputs"]) == 64
    assert result["briefs"] == [_BRIEF]
    assert result["declared"] == [
        {"path": _APP, "present": True, "module": "service", "test": False},
        {"path": "src/service/draft.py", "present": True, "module": "service", "test": False},
        {"path": "src/service/future.py", "present": False, "module": "service", "test": False},
        {"path": _TEST, "present": True, "module": "service", "test": True},
    ]
    assert result["diff"] == {
        "base": head,
        "state": "compared",
        "changed_count": 4,
        "inside": [_APP, "src/service/draft.py"],
        "outside": ["notes.md", _OTHER],
    }
    assert result["gaps"] == ["no_contract_field", "changes_outside_resolved_files"]
    assert [field["text"] for field in result["fields"] if field["field"] == "TESTS"] == [create_marker]
    assert all(field["path"] == _BRIEF for field in result["fields"])
    assert result["runs"] == "not_observed"
    assert result["dynamic"] == "not_evaluated"
    assert not marker.exists()


def test_pack_git_snapshot_and_base_exclude_worktree_changes_and_brief_limits_text(repo: GitRepo, atlas: Any) -> None:
    files = f"FILES (complete list):\n1. {_APP}\n\n"
    base = _seed(repo, files + "ACCEPTANCE: До правки.\n")
    long_criterion = "Новый критерий " + "а" * 220 + " хвост-из-второго-снимка"
    repo.write(_BRIEF, files + "ACCEPTANCE: " + long_criterion + "\n")
    repo.write(_APP, "corrected = True\n")
    right = repo.commit("update acceptance and implementation")
    repo.write(_BRIEF, files + "ACCEPTANCE: Только в рабочей копии.\n")
    repo.write(_OTHER, "value = 3\n")

    old = task_context(repo.path, "alpha#1.1", ref=base)
    assert old["snapshot"] == {"source": "git", "sha": base, "inputs": None}
    assert old["diff"] == {"state": "not_requested"}
    assert [field["text"] for field in old["fields"] if field["field"] == "ACCEPTANCE"] == ["До правки."]

    args = ("pack", "alpha#1.1", "--ref", right, "--base", base, "--format")
    json_result = atlas(repo, *args, "json")
    assert json_result.code == 0, json_result.err
    saved = json.loads(json_result.out)
    assert saved["snapshot"] == {"source": "git", "sha": right, "inputs": None}
    assert [field["text"] for field in saved["fields"] if field["field"] == "ACCEPTANCE"] == [long_criterion]
    assert saved["diff"] == {
        "state": "compared",
        "base": base,
        "changed_count": 2,
        "inside": [_APP],
        "outside": [_BRIEF],
    }

    brief_result = atlas(repo, *args, "brief")
    assert brief_result.code == 0, brief_result.err
    excerpt = next(line for line in brief_result.out.splitlines() if "ACCEPTANCE" in line)
    label, _, payload = excerpt.partition(" ACCEPTANCE ")
    assert label == "[1]:4"
    assert json.loads(payload) == long_criterion[:170] + "…"
    assert "Только в рабочей копии" not in brief_result.out
    assert _OTHER not in brief_result.out


def test_legacy_role_brief_is_distinct_from_a_fenced_example(repo: GitRepo) -> None:
    _seed(
        repo,
        f"```\nTASK: alpha 1.1 — tester   PLAN: {_PLAN}\nFILES (complete list):\n1. {_TEST}\n```\n"
        f"```\nFILES (complete list):\n1. {_OTHER}\n```\n",
    )
    result = task_context(repo.path, "alpha#1.1")
    assert [row["path"] for row in result["declared"]] == [_TEST]
    assert result["fields"][1]["line"] == 3


def test_pack_one_section_and_marker(repo: GitRepo, atlas: Any) -> None:
    _seed(repo, "TESTS: pytest a.py::test_it\nREDS: unrelated\n\n<!-- atlas:facts 0000000 -->\n<!-- /atlas:facts -->")
    output = atlas(repo, "pack", "alpha#1.1", "--section", "tests")
    assert output.code == 0, output.err
    assert "pytest a.py::test_it" in output.out and "unrelated" not in output.out
    assert "facts_different_revision" in output.out
    missing = atlas(repo, "pack", "alpha#1.1", "--section", "contract", "--format", "json")
    assert missing.code == 0 and "section_not_found" in json.loads(missing.out)["gaps"]
    assert "unrelated" not in missing.out and "pytest" not in missing.out


def test_pack_keeps_explicit_owner_on_selected_snapshot(repo: GitRepo) -> None:
    repo.write("plans/name.md", _PLAN_TEXT)
    repo.write("plans/name/plan.md", _PLAN_TEXT)
    path = "plans/name/tasks/1.1.md"
    repo.write(path, "PLAN: plans/name.md\n\nFILES (complete list):\n1. src/service/first.py\n")
    ref = repo.commit("overlapping names")
    repo.write(path, "PLAN: plans/name/plan.md\n")
    assert task_context(repo.path, "plans/name.md#1.1", ref)["briefs"] == [path]
    other = task_context(repo.path, "plans/name/plan.md#1.1", ref)
    assert not other["declared"] and "unconfirmed_brief_owner" in other["gaps"]
    assert task_context(repo.path, "plans/name/plan.md#1.1", worktree=True)["briefs"] == [path]


def test_pack_requires_unambiguous_plan_and_existing_task(repo: GitRepo, atlas: Any) -> None:
    _seed(repo, "# Task 1.1\n")
    repo.write("plans/alpha.md", _PLAN_TEXT)
    ref = repo.commit("two plans with one slug")
    args = ("--format", "json", "--ref", ref)

    ambiguous = atlas(repo, "pack", "alpha#1.1", *args)
    assert ambiguous.code == 2
    assert "ambiguous plan alpha" in ambiguous.err
    assert _PLAN in ambiguous.err and "plans/alpha.md" in ambiguous.err
    missing = atlas(repo, "pack", f"{_PLAN}#9.9", *args)
    assert missing.code == 2
    assert "task not found" in missing.err
    malformed = atlas(repo, "pack", "alpha", *args)
    assert malformed.code == 2
    assert "task must be <slug>#<id>" in malformed.err

    selected = atlas(repo, "pack", f"{_PLAN}#1.2", *args)
    assert selected.code == 0, selected.err
    data = json.loads(selected.out)
    assert data["task"]["plan"] == _PLAN
    assert data["task"]["id"] == "1.2"
    assert data["briefs"] == data["fields"] == data["declared"] == []
    assert set(data["gaps"]) == {
        "missing_brief",
        "no_resolved_files",
        "no_acceptance_field",
        "no_contract_field",
        "no_tests_field",
    }


@pytest.mark.parametrize("options", [("--worktree", "--ref", "HEAD"), ("--module", "service"), ("--main-ref", "main")])
def test_pack_rejects_conflicting_options(repo: GitRepo, atlas: Any, options: tuple[str, ...]) -> None:
    _seed(repo, "# Task 1.1\n")
    output = atlas(repo, "pack", "alpha#1.1", "--format", "brief", *options)
    assert output.code == 2
    assert "omit --module and --main-ref, use --worktree or --ref separately" in output.err
    assert not output.out
