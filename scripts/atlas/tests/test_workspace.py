"""One plan dataset powers the HTML, JSON and the agent's filtered lookup."""

import json
import re

import pytest

from scripts.atlas.tests.test_plan_index import _MODULES
from scripts.atlas.workspace import build_workspace, main


def test_file_hint_is_not_a_declared_link_or_a_resolution_of_header_conflict(workspace, capsys):
    from scripts.atlas.__main__ import main as cli

    repo, _ = workspace
    repo.write(
        "plans/old/plan.md",
        "# Old\n\n- **Статус:** DONE\n\n## Порядок выполнения\n\n"
        "- Task 4.1: Сверка [IN PROGRESS]\n- Task 4.2: На потом [DEFERRED]\n",
    )
    brief = "plans/old/tasks/4.1.md"
    repo.write(brief, "# 4.1\n\n- **Files:** `src/service/app.py`\nFILES: путь выше\n")
    args = ["--root", str(repo.path)]
    target = ["--file", "src/service/app.py"]
    assert main(args + target) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["links"]) == 2
    [hit] = data["file_hints"]
    assert (hit["source"], hit["task"], hit["group"]) == (brief + ":3", "4.1", "conflict")
    assert main(args + target + ["--format", "brief"]) == 0
    text = capsys.readouterr().out
    assert "files?" in text and brief + ":3" in text and "conflict" in text
    assert cli(["doctor", *args, "--format", "json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["coverage"]["plan_gaps"] == 1
    assert info["plan_gaps"]["by_reason"] == {"no_module_files": 1}
    assert info["plan_gaps"]["by_group"] == {"conflict": 1}
    assert info["plan_gaps"]["with_file_hints"] == 1
    [issue] = info["issues"]
    assert issue["code"] == "HEADER_STATUS_CONFLICT"
    assert issue["open_tasks"] == [{"task": "4.1", "status": "in_progress"}]


@pytest.fixture
def workspace(repo):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("src/service/app.py", "def send(n): return n\n")
    repo.commit("initial")
    for plan in ("one", "two", "past"):
        state = "DONE" if plan == "past" else "PENDING"
        repo.write(
            f"plans/{plan}/plan.md",
            f"# {plan}\n\n## Цели (измеримые)\n\nДоставка\n\n## Порядок выполнения\n\n- Task 1.1: Пакет [{state}]\n",
        )
        repo.write(f"plans/{plan}/tasks/1.1.md", "# 1.1\n\nFILES (complete list):\n1. src/service/app.py\n")
    repo.write(
        "src/service/README.md",
        "# Модуль\n\n</script><script>window.pwned=1</script>\n\n## Обработка\n\nМодуль разбирает маркер Зажим.\n",
    )
    repo.write("src/worker/README.md", "# Модуль\n\nМаркер Зажим для другого модуля.\n")
    repo.write(
        "src/service/test_app.py",
        "raise RuntimeError('must never import')\n\ndef test_send():\n"
        "    '''Сохранить значение'''\n    assert send(3) == 3\n",
    )
    repo.write("data/plans_progress.html", "keep")
    data = build_workspace(repo.path)
    return repo, data


def test_find_tests_from_an_example_without_module_or_symbol(workspace, capsys, atlas):
    repo, _ = workspace
    repo.write(
        "src/worker/test_filter.py",
        "@pytest.mark.parametrize('v', ['Сигнал'])\n"
        "def test_check(v):\n"
        "    if v:\n"
        "        assert match(v) == 'Ожидание'\n"
        "    # Пример ниже пропущен в кратком описании\f\n"
        "    assert match('a.b.c')\n",
    )
    repo.write("src/service/test_http.py", "def test_http():\n    send('Ожидание')\n")
    args = ["--root", str(repo.path), "--tests", "--find"]

    def find(*query):
        assert main(args + list(query)) == 0
        return json.loads(capsys.readouterr().out)

    first = find("ожидание", "--limit", "1")
    assert first["total"] == 2 and first["next_offset"] == 1
    [hit] = first["tests"]
    assert hit["match"]["field"] == "expected" and hit["module"] == "worker"
    assert "Ожидание" in hit["match"]["excerpt"] and "code" not in hit
    second = find("Ожидание", "--offset", "1")
    assert second["next_offset"] is None and second["tests"][0]["match"]["field"] == "actions"
    assert find("сигнал")["tests"][0]["match"]["field"] == "inputs"
    assert find("a.b.c", "--module", "service")["total"] == 0
    assert find("ПРИМЕР НИЖЕ")["tests"][0]["match"]["line"] == 5
    assert find("assert match('a.b.c')", "--module", "worker")["tests"][0]["match"]["field"] == "expected"
    assert main(args + ["a.b.c", "--format", "brief"]) == 0
    text = capsys.readouterr().out
    assert "test/expected" in text and "a.b.c" in text and "src/worker/test_filter.py:2" in text
    assert main(args + ["сигнал", "--plan", "one"]) == 2
    assert main(args[:-1]) == 2
    capsys.readouterr()
    [hit] = find("Пример ниже")["tests"]
    address = hit["read"]
    assert address.startswith("src/worker/test_filter.py:5@")
    assert atlas(repo, "read", address).code == 0
    repo.write("src/worker/test_filter.py", "# changed\n")
    assert atlas(repo, "read", address).code == 2
    assert "read" not in find("Пример ниже", "--no-refresh")["tests"][0]


def test_new_test_during_build_does_not_publish_an_unversioned_card(repo, monkeypatch):
    from scripts.atlas import test_catalog
    from scripts.atlas.tree import AtlasError

    repo.write("modules.yaml", _MODULES)
    repo.commit("initial")
    collect = test_catalog.build_tests

    def race(root, modules, **kwargs):
        repo.write("src/service/test_new.py", "def test_new(): pass\n")
        return collect(root, modules, **kwargs)

    monkeypatch.setattr(test_catalog, "build_tests", race)
    with pytest.raises(AtlasError, match="inputs changed"):
        build_workspace(repo.path)
    assert not (repo.path / "data/atlas.html").exists()


def test_closed_main_brief_flags_a_dispute_but_never_closes_a_plan_task(workspace, capsys):
    repo, _ = workspace
    address = "plans/one/tasks/1.1.md"
    repo.write(address, "# Test\n\n**Статус** DONE 14.12.2026\nFiles: `src/service/app.py`\n")
    repo.write(
        "plans/two/tasks/1.1.md",
        "# Test\n\n~~~\nСтатус: DONE\n~~~\n## Пример\nСтатус: DONE\nFILES (complete list):\n1. src/service/app.py\n",
    )
    args = ["--root", str(repo.path)]
    assert main(args + ["--file", "src/service/app.py"]) == 0
    report = json.loads(capsys.readouterr().out)
    [issue] = report["issues"]
    assert (issue["code"], issue["source"], issue["target"]) == (
        "BRIEF_STATUS_CONFLICT",
        "plans/one/plan.md",
        address + ":3",
    )
    assert (issue["task_status"], issue["brief_status"]) == ("pending", "done")
    assert report["file_hints"][0]["group"] == "conflict"
    assert report["links"][0]["group"] != "conflict"
    from scripts.atlas.__main__ import main as cli

    assert cli(["context", "send", *args, "--format", "json"]) == 0
    shown = json.loads(capsys.readouterr().out)["shown"]
    assert any(r.get("issue") == issue for r in shown)
    assert any(r["kind"] == "files?" and r["read"].startswith(address + ":4@") for r in shown)
    assert main(args + ["--plan", "one", "--find", "1.1", "--format", "json"]) == 0
    [declaration] = json.loads(capsys.readouterr().out)["results"]
    assert declaration["group"] == "conflict" and declaration["status"] is None
    assert declaration["line_status"] == "pending"


def test_links_docs_and_test_catalog_share_one_saved_snapshot(workspace, capsys):
    repo, data = workspace
    assert (repo.path / "data/plans_progress.html").read_text() == "keep"
    assert data["snapshot"]["source"] == "worktree" and data["snapshot"]["head"] == repo.head
    assert {r["goal"] for r in data["links"]} == {"Доставка"}
    assert len(data["overlaps"]) == 1
    assert set(data["overlaps"][0]["anchors"]) == {"plan-one", "plan-two"}
    page = (repo.path / "data/atlas.html").read_text(encoding="utf-8")
    assert "</script><script>window.pwned" not in page
    assert 'id="tab-atlas"' in page and 'id="plan-one"' in page
    args = ["--root", str(repo.path)]
    assert main(args + ["--module", "service"]) == 0
    by_module = json.loads(capsys.readouterr().out)
    assert len(by_module["links"]) == 2 and by_module["test_count"] == 1
    assert all(r["file_lines"] == {"src/service/app.py": 4} for r in by_module["links"])
    assert by_module["documents"] == ["src/service/README.md"]
    assert by_module["worktree_freshness"] == "matched_inputs"

    app = "src/service/app.py"
    assert main(args + ["--file", r".\src\service\..\service\app.py"]) == 0
    by_file = json.loads(capsys.readouterr().out)
    assert by_file["file"] == app
    assert by_file["source"] == "saved_index"
    assert by_file["coverage"] == "explicit_module_files_only"
    assert by_file["worktree_freshness"] == "matched_inputs"
    assert {(link["anchor"], link["task"]) for link in by_file["links"]} == {
        ("plan-one", "1.1"),
        ("plan-two", "1.1"),
    }
    assert by_file["history_omitted"] == 1
    assert all(link["group"] != "history" for link in by_file["links"])

    assert main(args + ["--file", str(repo.path / app), "--history"]) == 0
    all_file = json.loads(capsys.readouterr().out)
    assert all_file["file"] == app
    assert all_file["history_omitted"] == 0
    assert [link for link in all_file["links"] if link["group"] != "history"] == by_file["links"]
    [archived] = [link for link in all_file["links"] if link["group"] == "history"]
    assert (archived["anchor"], archived["task"]) == ("plan-past", "1.1")

    for path in ("src/service/README.md", "src/service/missing.py"):
        assert main(args + ["--file", path]) == 0
        absent = json.loads(capsys.readouterr().out)
        assert absent["file"] == path
        assert absent["links"] == [] and absent["history_omitted"] == 0

    outside = repo.path.with_name(repo.path.name + "-outside") / app
    for path in ("../" + app, str(outside)):
        assert main(args + ["--file", path]) == 2
        rejected = capsys.readouterr()
        assert rejected.out == ""
        assert "корня репозитория" in rejected.err

    repo.write("plans/one/tasks/1.1.md", "# moved\n")
    args.append("--no-refresh")
    assert main(args + ["--file", app]) == 0
    stale_file = json.loads(capsys.readouterr().out)
    assert stale_file["worktree_freshness"] == "stale"
    assert stale_file["links"] == by_file["links"]
    assert stale_file["snapshot"] == by_file["snapshot"]
    assert main(args + ["--plan", "plan-one"]) == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["links"][0]["module"] == "service"
    assert saved["worktree_freshness"] == "stale"
    assert main(args + ["--module", "service", "--tests", "--find", "сохранить"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["runs"] == "not_observed" and report["total"] == 1
    assert report["tests"][0]["facts"] == [{"actual": "send(3)", "operator": "==", "expected": "3"}]
    assert "code" not in report["tests"][0]
    assert main(args + ["--module", "unknown"]) == 2


@pytest.mark.parametrize("freshness", ["matched_inputs", "stale"])
def test_file_brief_has_task_addresses_and_count(workspace, capsys, freshness):
    repo, _ = workspace
    if freshness == "stale":
        repo.write("plans/one/tasks/1.1.md", "# moved\n")

    assert main(["--root", str(repo.path), "--no-refresh", "--file", "src/service/app.py", "--format", "brief"]) == 0
    output = capsys.readouterr()
    lines = [line for line in output.out.splitlines() if line.strip()]
    assert output.err == ""
    assert freshness in lines[0]
    assert output.out.count("#1.1") == 2
    assert {path for path in re.findall(r"plans/\S+/tasks/1\.1\.md:4", output.out)} == {
        "plans/one/tasks/1.1.md:4",
        "plans/two/tasks/1.1.md:4",
    }
    assert re.search(r"\b2\b", lines[-1])
    assert "README.md" not in output.out
    assert "test_app.py" not in output.out
    assert "plans/past" not in output.out
    assert str(repo.path) not in output.out


def test_find_defaults_to_brief_and_pages_json(workspace, capsys):
    repo, _ = workspace
    query = ["--root", str(repo.path), "--find", "Доставка"]

    assert main(query) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert "matched_inputs" in output.out.splitlines()[0]
    assert "доставка" in output.out.casefold()
    assert not output.out.lstrip().startswith("{")

    results = []
    for offset in (0, 1):
        assert main(query + ["--limit", "1", "--offset", str(offset), "--format", "json"]) == 0
        output = capsys.readouterr()
        assert output.err == ""
        page = json.loads(output.out)
        assert page["worktree_freshness"] == "matched_inputs"
        assert page["total"] >= 2
        [result] = page["results"]
        assert result["kind"] and result["source"] and result["excerpt"]
        assert result["kind"] == "plan" and result["source"].endswith("/plan.md")
        results.append(result)
    assert results[0] != results[1]


@pytest.mark.parametrize("query", [["--find", ""], ["--find", "Доставка", "--limit", "0"]])
def test_invalid_find_leaves_index_unchanged(workspace, capsys, query):
    repo, _ = workspace
    paths = [repo.path / "data" / file for file in ("atlas-plans.json", "atlas-tests.json", "atlas.html")]
    saved = [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths]
    repo.write("plans/one/tasks/1.1.md", "# moved\n")

    assert main(["--root", str(repo.path), *query]) == 2
    output = capsys.readouterr()
    assert output.out == "" and output.err
    assert [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths] == saved


def test_docs_search_pages_only_the_selected_module_and_indexes_the_body(workspace, capsys):
    repo, _ = workspace
    args = ["--root", str(repo.path), "--module", "service", "--docs", "--format", "json"]
    query = [*args, "--find", "Модуль", "--limit", "1"]

    assert main(query) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["total"] == 2 and first["next_offset"] == 1
    assert first["retrieval"]["mode"] == "text"
    assert first["retrieval"]["fallback"] is None
    assert main([*query, "--offset", str(first["next_offset"])]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["total"] == 2 and second["next_offset"] is None
    [a] = first["results"]
    [b] = second["results"]
    assert a["section"] != b["section"]
    for result in (a, b):
        assert result["path"] == "src/service/README.md"
        assert result["section"] and result["excerpt"]
        assert 1 <= result["line"] <= result["end_line"] <= 7

    assert main([*args, "--find", "Зажим"]) == 0
    body = json.loads(capsys.readouterr().out)
    [result] = body["results"]
    assert body["total"] == 1
    assert result["path"] == "src/service/README.md"
    assert result["line"] <= 7 <= result["end_line"]
    assert "Зажим" in result["excerpt"]


def test_semantic_docs_search_falls_back_to_text_on_unavailable_ollama(workspace, capsys, monkeypatch):
    from scripts.atlas import doc_search

    repo, _ = workspace
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(True)
        raise OSError("Ollama unavailable in test")

    monkeypatch.setattr(doc_search, "_vectors", unavailable)
    args = ["--root", str(repo.path), "--module", "service", "--docs", "--find", "Модуль", "--format", "json"]
    assert main(args) == 0
    text = json.loads(capsys.readouterr().out)
    assert calls == []
    assert main([*args, "--semantic"]) == 0
    fallback = json.loads(capsys.readouterr().out)
    assert calls
    assert fallback["retrieval"]["mode"] == "text"
    assert isinstance(fallback["retrieval"]["fallback"], str) and fallback["retrieval"]["fallback"]
    assert fallback["results"] == text["results"]
    assert fallback["total"] == text["total"]


def test_docs_search_requires_compatible_filters_and_a_fresh_index(workspace, capsys):
    repo, _ = workspace
    args = ["--root", str(repo.path)]
    for flags, option in (
        (["--docs", "--find", "Модуль"], "--docs"),
        (["--module", "service", "--docs"], "--docs"),
        (["--module", "service", "--docs", "--tests", "--find", "Модуль"], "--docs"),
        (["--module", "service", "--find", "Модуль", "--semantic"], "--semantic"),
    ):
        assert main([*args, *flags]) == 2
        rejected = capsys.readouterr()
        assert rejected.out == "" and option in rejected.err

    repo.write("src/service/README.md", "# Модуль\n\nДокумент изменён после сборки индекса.\n")
    assert main([*args, "--no-refresh", "--module", "service", "--docs", "--find", "Модуль", "--format", "json"]) == 2
    rejected = capsys.readouterr()
    assert rejected.out == ""
    assert re.search(r"stale|rebuild|устар", rejected.err, re.IGNORECASE)


@pytest.mark.parametrize("include_tracked", [False, True])
def test_parallel_git_inputs_match_serial_lists_without_rewriting_index(repo, include_tracked):
    from scripts.atlas.tree import git_z
    from scripts.atlas.workspace import _git_inputs

    repo.write("src/old.py", "x = 0\n")
    repo.write("src/gone.py", "y = 0\n")
    head = repo.commit("initial")
    repo.write("src/old.py", "x = 1\n")
    repo.git("add", "src/old.py")
    repo.write("src/old.py", "x = 2\n")
    (repo.path / "src/gone.py").unlink()
    repo.write("src/ещё файл.md", "новый\n")
    index = repo.path / ".git/index"
    original = index.read_bytes()
    actual = _git_inputs(repo.path, head, include_tracked)
    assert index.read_bytes() == original
    flags = ("-v", "--cached") if include_tracked else ()
    assert actual == (
        git_z(repo.path, "diff", "--no-renames", "--name-only", "-z", head),
        git_z(repo.path, "ls-files", *flags, "--others", "--exclude-standard", "-z"),
    )


@pytest.mark.parametrize("failure", ["diff", "ls-files"])
def test_incomplete_git_inputs_do_not_produce_fingerprint(monkeypatch, tmp_path, failure):
    from scripts.atlas import workspace as module
    from scripts.atlas.tree import AtlasError

    def stub(root, flag, command, *args):
        assert flag == "--no-optional-locks"
        if command == failure:
            raise AtlasError(failure)
        return []

    monkeypatch.setattr(module, "git_z", stub)
    with pytest.raises(AtlasError, match=failure):
        module._fingerprint(tmp_path, "HEAD")


def test_exact_task_search_keeps_unlinked_history_and_textual_status_separate(repo, capsys):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("plans/old/plan.md", "# Old\n\n## Порядок выполнения\n\n- Task W2-c3: A [DEFERRED]\n")
    repo.write(
        "plans/next/plan.md",
        "# Next\n\n## Контекст\n\n- Task W2-c3 — B [PENDING]\n"
        "\n~~~md\n- Task W2-c3: Test [DONE]\n~~~\n\n## Порядок выполнения\n\n- Task 1.1: C [PENDING]\n",
    )
    repo.commit("two plans")
    args = ["--root", str(repo.path), "--find", "W2-c3", "--format", "json"]
    assert main(args) == 0
    results = json.loads(capsys.readouterr().out)["results"]
    assert {row["source"] for row in results} == {"plans/old/plan.md:5", "plans/next/plan.md:5"}
    actual = {row["kind"]: row for row in results}
    assert actual["task"]["status"] == "deferred" and actual["task"]["group"] == "history"
    assert actual["task?"]["status"] is None and actual["task?"]["line_status"] == "pending"
    assert main([*args, "--plan", "plan-next"]) == 0
    assert json.loads(capsys.readouterr().out)["results"] == [actual["task?"]]
