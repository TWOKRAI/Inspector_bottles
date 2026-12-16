"""Интеграционные проверки контекста изменённых файлов рабочей копии."""

from __future__ import annotations

import json
from typing import Any

import pytest

from scripts.atlas.tests.conftest import GitRepo
from scripts.atlas.tests.test_plan_index import _MODULES

_APP = "src/service/app.py"
_OTHER = "src/worker/app.py"
_APP_TEST = "src/service/tests/test_app.py"
_OTHER_TEST = "src/worker/tests/test_app.py"
_LIVE_BRIEF = "plans/live/tasks/1.1.md"
_OLD_BRIEF = "plans/_archive/old/tasks/1.2.md"


def _context(atlas: Any, repo: GitRepo, *args: str) -> dict:
    result = atlas(repo, "context", "--changed", "--format", "json", *args)
    assert result.code == 0, result.err
    return json.loads(result.out)


@pytest.fixture
def changed_sources(repo: GitRepo) -> GitRepo:
    repo.write(".gitignore", "data/\n")
    repo.write("modules.yaml", _MODULES)
    repo.write(_APP, "def calculate():\n    return 1\n")
    repo.write(_OTHER, "def calculate():\n    return 10\n")
    repo.write(
        _APP_TEST,
        "from src.service.app import calculate\n\ndef test_calculate():\n    assert calculate() == 1\n",
    )
    repo.write(
        _OTHER_TEST,
        "from src.worker.app import calculate\n\ndef test_calculate():\n    assert calculate() == 10\n",
    )
    repo.write("plans/live/plan.md", "# Live\n\n## Порядок выполнения\n\n- Task 1.1: First [PENDING]\n")
    repo.write(_LIVE_BRIEF, f"# Task 1.1\n\nFILES (complete list):\n1. {_APP}\n")
    repo.write("plans/_archive/old/plan.md", "# Old\n\n## Порядок выполнения\n\n- Task 1.2: Past [PENDING]\n")
    repo.write(_OLD_BRIEF, f"# Task 1.2\n\nFILES (complete list):\n1. {_APP}\n")
    repo.commit("seed source modules, tests and plan briefs")
    repo.write(_APP, "def calculate():\n    return 2\n")
    repo.write(_OTHER, "def calculate():\n    return 20\n")
    return repo


def test_changed_context_links_direct_imports_and_plan_files(changed_sources: GitRepo, atlas: Any) -> None:
    report = _context(atlas, changed_sources)

    assert report["changed_count"] == report["selected_count"] == 2
    assert report["omitted"] == 0
    rows = report["shown"]
    assert {row["path"] for row in rows if row["kind"] == "change"} == {_APP, _OTHER}
    assert {(row["path"], row["name"]) for row in rows if row["kind"] == "symbol"} == {
        (_APP, "calculate"),
        (_OTHER, "calculate"),
    }
    assert {(row["path"], row["target"], row["basis"]) for row in rows if row["kind"] == "test?"} == {
        (_APP_TEST, _APP, "import"),
        (_OTHER_TEST, _OTHER, "import"),
    }
    plans = [row for row in rows if row["kind"] == "plan"]
    assert [(row["path"], row["task"]) for row in plans] == [(_APP, "1.1"), (_APP, "1.2")]
    assert plans[0]["group"] != "history"
    assert plans[1]["group"] == "history"
    assert plans[0]["source"].split(":", 1)[0] == _LIVE_BRIEF
    assert plans[1]["source"].split(":", 1)[0] == _OLD_BRIEF


def test_changed_context_filters_by_file_and_task(changed_sources: GitRepo, atlas: Any) -> None:
    changed_sources.write(
        _APP_TEST, "from src.service.app import calculate\n\ndef test_new(): assert calculate() == 2\n"
    )
    by_file = _context(atlas, changed_sources, "--file", _OTHER)
    by_task = _context(atlas, changed_sources, "--task", "live#1.1")

    assert by_file["changed_count"] == by_task["changed_count"] == 3
    assert by_file["selected_count"] == by_task["selected_count"] == 1
    assert [row["path"] for row in by_file["shown"] if row["kind"] == "change"] == [_OTHER]
    assert [row["path"] for row in by_task["shown"] if row["kind"] == "change"] == [_APP]
    assert not any(row["kind"] == "test_def?" for row in by_file["shown"])
    [lead] = [row for row in by_task["shown"] if row["kind"] == "test_def?"]
    assert lead["name"] == "test_new" and not lead["selected"]
    assert lead["read"].startswith(f"{_APP_TEST}:3@")
    assert atlas(changed_sources, "read", lead["read"]).code == 0


def test_changed_context_handles_deleted_sources_new_tests_and_budget(repo: GitRepo, atlas: Any) -> None:
    repo.write(".gitignore", "data/\n")
    repo.write("modules.yaml", _MODULES)
    repo.write(_APP, "def removed():\n    pass\n")
    repo.commit("seed source to delete")
    (repo.path / _APP).unlink()
    repo.write(_APP_TEST, "".join(f"def test_example_{i}():\n    pass\n\n" for i in range(20)))

    full = _context(atlas, repo, "--budget", "20000")
    assert full["changed_count"] == full["selected_count"] == 2
    assert full["omitted"] == 0
    rows = full["shown"]
    assert {row["path"] for row in rows if row["kind"] == "change"} == {_APP, _APP_TEST}
    assert all(row["path"] != _APP for row in rows if row["kind"] == "symbol")
    assert (_APP_TEST, _APP_TEST, "changed_test") in {
        (row["path"], row["target"], row["basis"]) for row in rows if row["kind"] == "test?"
    }

    limited = _context(atlas, repo, "--budget", "512")
    assert limited["changed_count"] == limited["selected_count"] == 2
    assert limited["omitted"] == len(rows) - len(limited["shown"]) > 0


def test_changed_context_is_empty_on_clean_repo_with_ignored_data(repo: GitRepo, atlas: Any) -> None:
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write(_APP, "def calculate():\n    return 1\n")
    repo.commit("seed clean repo")
    repo.write("data/test_generated.py", "def test_generated():\n    pass\n")

    report = _context(atlas, repo)

    assert report["changed_count"] == report["selected_count"] == report["omitted"] == 0
    assert report["shown"] == []


def test_changed_context_rejects_symbol_argument(repo: GitRepo, atlas: Any) -> None:
    result = atlas(repo, "context", "calculate", "--changed")

    assert result.code == 2
    assert "--changed" in result.err


def test_catalog_tracks_resolvable_modules_and_real_brief_locations(repo: GitRepo, atlas: Any) -> None:
    repo.write(".gitignore", "data/\n")
    repo.write("modules.yaml", _MODULES)
    repo.write(_APP_TEST, "from src.service.app import calculate\n\ndef test_call(): calculate()\n")
    repo.write(_OTHER_TEST, "def test_through_cli(): pass\n")
    repo.write("plans/live/plan.md", "# Live\n\n## Порядок выполнения\n\n- Task 1.1: First [PENDING]\n")
    repo.write(_LIVE_BRIEF, f"# 1.1\n\nFILES (complete list):\n1. {_APP}\n2. {_OTHER_TEST}\n")
    repo.commit("import before its target exists")
    assert _context(atlas, repo)["shown"] == []
    repo.write(_APP, "def calculate(): return 1\n")
    rows = _context(atlas, repo)["shown"]
    tests = {row["path"]: row for row in rows if row["kind"] == "test?"}
    assert tests[_APP_TEST]["basis"] == "import"
    assert tests[_OTHER_TEST]["basis"] == "files"
    assert tests[_OTHER_TEST]["read"].startswith(f"{_LIVE_BRIEF}:5@")
    assert atlas(repo, "read", tests[_OTHER_TEST]["read"]).code == 0
    repo.write(_LIVE_BRIEF, "# no test here\n")
    assert atlas(repo, "read", tests[_OTHER_TEST]["read"]).code == 2
    assert {row["path"] for row in _context(atlas, repo)["shown"] if row["kind"] == "test?"} == {_APP_TEST}


def test_changed_context_distinguishes_formatting_broken_and_removed(changed_sources: GitRepo, atlas: Any) -> None:
    repo = changed_sources
    repo.write(_APP, "# shifted\n\ndef calculate():\n    return 1\n")
    repo.write(_OTHER, "def broken(\n")
    rows = _context(atlas, repo)["shown"]
    assert {r["path"]: r["ast"] for r in rows if r["kind"] == "change"} == {_APP: "same", _OTHER: "parse_error"}
    assert not any(row["kind"] == "symbol" for row in rows)
    repo.write(_APP, "def replacement(): return 5\n")
    repo.git("add", _APP)
    rows = _context(atlas, repo, "--file", _APP)["shown"]
    assert rows[0]["removed_examples"] == ["calculate"]
    symbol = next(row for row in rows if row["kind"] == "symbol")
    assert symbol["name"] == "replacement" and symbol["read"].startswith(f"{_APP}:1@")
    assert atlas(repo, "context", "--changed", "--file", _APP_TEST).code == 2
    assert atlas(repo, "context", "--changed", "--hint", "calculate").code == 2


def test_changed_context_rejects_mixed_inputs(changed_sources: GitRepo, atlas: Any, monkeypatch) -> None:
    from scripts.atlas import changed_context

    original = changed_context._capture

    def change(root, head):
        changed_sources.write(_APP, "def calculate(): return 3\n")
        return original(root, head)

    monkeypatch.setattr(changed_context, "_capture", change)
    result = atlas(changed_sources, "context", "--changed")
    assert result.code == 2 and "worktree changed" in result.err and not result.out


_WRAPPER = "src/service/wrapper.py"
_WRAPPER_IMPORT = "from src.service.wrapper import calculate"
_APP_IMPORT = "from src.service.app import calculate"


def _seed_wrapped_import(repo: GitRepo, test_source: str, wrapper_source: str) -> None:
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write(_APP, "def calculate():\n    return 1\n")
    repo.write(_WRAPPER, wrapper_source)
    repo.write(_APP_TEST, test_source)
    repo.commit("seed source, wrapper and importing test")
    repo.write(_APP, "def calculate():\n    return 2\n")


def test_changed_context_opens_both_import_sites_and_drops_stale_chain(repo: GitRepo, atlas: Any) -> None:
    _seed_wrapped_import(
        repo,
        f"# Test imports the wrapper\n{_WRAPPER_IMPORT}\n\ndef test_call():\n    assert calculate() == 1\n",
        f"# Wrapper imports the implementation\n\n{_APP_IMPORT}\n",
    )

    report = _context(atlas, repo, "--file", _APP)
    [lead] = [row for row in report["shown"] if row["kind"] == "test?"]
    assert (lead["path"], lead["target"], lead["basis"]) == (_APP_TEST, _APP, "indirect_import")
    assert lead["source"] == f"{_APP_TEST}:2"
    assert lead["read"].startswith(f"{lead['source']}@")
    via = lead["via"]
    assert (via["path"], via["source"], via["import_kind"], via["guarded"]) == (
        _WRAPPER,
        f"{_WRAPPER}:3",
        "hard",
        False,
    )
    assert via["read"].startswith(f"{via['source']}@")
    test_import = atlas(repo, "read", lead["read"])
    assert test_import.code == 0 and _WRAPPER_IMPORT in test_import.out
    wrapper_import = atlas(repo, "read", via["read"])
    assert wrapper_import.code == 0 and _APP_IMPORT in wrapper_import.out

    repo.write(_WRAPPER, "def calculate():\n    return 0\n")
    updated = _context(atlas, repo, "--file", _APP)
    assert updated["changed_count"] == 2 and updated["selected_count"] == 1
    assert all(row["kind"] != "test?" for row in updated["shown"])
    assert atlas(repo, "read", via["read"]).code == 2


def test_changed_context_prefers_one_direct_import_and_skips_a_cycle_to_the_same_test(
    repo: GitRepo, atlas: Any
) -> None:
    test_source = (
        f"{_WRAPPER_IMPORT}\n{_APP_IMPORT} as direct\n\ndef test_call():\n    assert calculate() == direct()\n"
    )
    _seed_wrapped_import(
        repo,
        test_source,
        f"{_APP_IMPORT}\nfrom src.service.tests.test_app import test_call\n",
    )

    report = _context(atlas, repo, "--file", _APP)
    [lead] = [row for row in report["shown"] if row["kind"] == "test?"]
    assert (lead["path"], lead["target"], lead["basis"], lead["source"]) == (
        _APP_TEST,
        _APP,
        "import",
        f"{_APP_TEST}:2",
    )
    assert "via" not in lead

    repo.write(_APP_TEST, f"{test_source}\n\ndef test_added():\n    assert direct() == 2\n")
    report = _context(atlas, repo, "--file", _APP_TEST)
    [self_row] = [row for row in report["shown"] if row["kind"] == "test?" and row["path"] == _APP_TEST]
    assert (self_row["target"], self_row["basis"]) == (_APP_TEST, "changed_test")


def test_changed_context_skips_indirect_imports_through_type_checking(repo: GitRepo, atlas: Any) -> None:
    type_only = "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
    repo.write("src/worker/runtime.py", f"{_APP_IMPORT}\n")
    repo.write(
        _OTHER_TEST,
        f"{type_only}    from src.worker.runtime import calculate\n\ndef test_other():\n    pass\n",
    )
    _seed_wrapped_import(
        repo,
        f"{_WRAPPER_IMPORT}\n\ndef test_call():\n    pass\n",
        f"{type_only}    {_APP_IMPORT}\n",
    )

    report = _context(atlas, repo, "--file", _APP)
    assert all(row["kind"] != "test?" for row in report["shown"])


def test_changed_context_counts_gap_for_a_wrapper_with_invalid_syntax(repo: GitRepo, atlas: Any) -> None:
    _seed_wrapped_import(repo, f"{_WRAPPER_IMPORT}\n\ndef test_call():\n    pass\n", f"{_APP_IMPORT}\n")
    repo.write(_WRAPPER, f"{_APP_IMPORT}\n\ndef broken(\n")

    report = _context(atlas, repo, "--file", _APP)
    assert type(report["import_gaps"]) is int and report["import_gaps"] > 0
    assert all(row["kind"] != "test?" for row in report["shown"])


def test_context_before_edit_finds_distinct_paths_and_prefers_unguarded(repo: GitRepo, atlas: Any) -> None:
    repo.write(".gitignore", "data/\n")
    repo.write("modules.yaml", _MODULES)
    repo.write(_APP, "def calculate(): return 42\n")
    repo.write(_WRAPPER, "from .app import calculate\n")
    repo.write("src/service/optional.py", "try:\n    from .app import calculate\nexcept ImportError:\n    pass\n")
    repo.write(
        _APP_TEST,
        "from src.service.optional import calculate\n"
        "def test_number():\n"
        "    from src.service.wrapper import calculate\n"
        "    from src.service.wrapper import calculate as f\n"
        "    assert f() == 42\n",
    )
    repo.commit("two ways to reach unchanged app")
    args = ("context", "--file", _APP)
    result = atlas(repo, *args, "--format", "json")
    assert result.code == 0, result
    data = json.loads(result.out)
    assert data["scope"] == "file" and data["changed_count"] == 0 and data["selected_count"] == 1
    file, lead, alternate = data["shown"]
    assert file["kind"] == "file" and file["path"] == _APP
    assert lead["basis"] == "indirect_import" and lead["via_count"] == 2
    assert lead["source"] == f"{_APP_TEST}:3" and lead["import_kind"] == "lazy"
    assert lead["via"]["path"] == _WRAPPER
    assert alternate["kind"] == "also_via" and alternate["via_index"] == 2
    assert alternate["via"]["guarded"] and alternate["via"]["source"] == "src/service/optional.py:2"
    brief = atlas(repo, *args)
    assert lead["read"] in brief.out and lead["via"]["read"] in brief.out and "(1/2)" in brief.out
    assert atlas(repo, *args, "--changed").code == 2
    assert atlas(repo, "context", "--file", "missing.py").code == 2
    assert atlas(repo, "context").code == 2


def test_context_invalidates_only_matching_intermediate_sources(repo: GitRepo, atlas: Any, monkeypatch) -> None:
    from scripts.atlas import import_leads

    _seed_wrapped_import(repo, f"{_WRAPPER_IMPORT}\n", f"{_APP_IMPORT}\n")
    _context(atlas, repo)
    parsed = []
    original = import_leads.imports

    def remember(index, path, tree):
        parsed.append(path)
        return original(index, path, tree)

    monkeypatch.setattr(import_leads, "imports", remember)
    repo.write(_APP, "def calculate(): return 7\n")
    report = _context(atlas, repo)
    assert [row["basis"] for row in report["shown"] if row["kind"] == "test?"] == ["indirect_import"]
    assert parsed == []
    repo.write(_WRAPPER, f"\n{_APP_IMPORT}\n")
    report = _context(atlas, repo, "--file", _APP)
    assert parsed == [_WRAPPER]
    assert next(row for row in report["shown"] if row["kind"] == "test?")["via"]["source"] == f"{_WRAPPER}:2"
