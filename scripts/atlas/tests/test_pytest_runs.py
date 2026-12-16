"""Исполнение на тестах временного проекта, чтение через CLI requirement."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts.atlas.freshness import _digest
from scripts.atlas.pytest_runs import _result
from scripts.atlas.tests.test_plan_index import _MODULES

_RUN = ("requirement", "--project", "pilot", "--worktree", "--runs", "runs.json")
_CLASS = "from suite import Common\nclass TestOne(Common): pass\nclass TestTwo(Common): pass\n"
_SUITE = """
import pytest
from app import identity

class Common:
    @pytest.mark.parametrize("value", [1, 2], ids=["one", "two"])
    def test_return(self, value):
        assert identity(value) == value
"""


def _record(repo, monkeypatch, code=0, options=(), *, trace=False, ini=""):
    repo.write("pytest.ini", "[pytest]\n" + ini)
    repo.commit("initial fixture")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[3]))
    return _run_fixture(repo, "runs.json", ["test_example.py", "-q", *options], trace, code)


def _run_fixture(repo, name, selection, trace=True, code=0):
    args = ["record-pytest", "--project", "pilot", "--output", name, "--", *selection]
    if trace:
        args.insert(1, "--trace-lines")
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-m", "scripts.atlas", *args],
        capture_output=True,
        timeout=60,
        cwd=repo.path,
        env=os.environ.copy(),
    )
    assert result.returncode == code, result
    return json.loads((repo.path / name).read_text(encoding="utf-8"))[0]


def _read(repo, atlas, *args):
    result = atlas(repo, *_RUN, *args)
    assert result.code == 0, result
    return json.loads(result.out)


def test_line_trace_is_per_call_and_checked(repo, atlas, monkeypatch):
    repo.write(".coverage", "keep")
    repo.write("app.py", "def work(v):\n    if v:\n        return 1\n    return 0\ndef other():\n    return 9\n")
    repo.write(
        "test_example.py",
        """import pytest
from app import work, other
@pytest.fixture(autouse=True)
def setup():
    other()
    yield
    other()
@pytest.mark.parametrize("v", [0, 1])
def test_value(v):
    assert work(v) == v
@pytest.mark.skip
def test_skip(): pass
def test_error(): assert work(0)
""",
    )
    run = _record(repo, monkeypatch, code=1, trace=True)
    assert (repo.path / ".coverage").read_bytes() == b"keep"
    first, second, skipped, failed = run["tests"]
    assert first["lines"]["app.py"] == [2, 4]
    assert second["lines"]["app.py"] == [2, 3]
    assert failed["lines"]["app.py"] == [2, 4] and failed["result"] == "failed"
    assert "lines" not in skipped
    assert _read(repo, atlas)["runs"][0]["status"] == "matched"
    run.pop("checksum")
    del first["lines"]
    repo.write("runs.json", json.dumps([{**run, "checksum": _digest(run)}]))
    assert _read(repo, atlas)["runs"][0]["status"] == "invalid_report"
    for bad in ({"app.py": [True]}, {"../app.py": [2]}, {"app.py": [0]}, {"app.py": [4, 2]}, {"app.py": [7]}, []):
        first["lines"] = bad
        repo.write("runs.json", json.dumps([{**run, "checksum": _digest(run)}]))
        assert _read(repo, atlas)["runs"][0]["status"] == "invalid_report"


def test_line_trace_refuses_pytest_cov_before_reset(repo, monkeypatch):
    repo.write(".coverage", "untouched")
    repo.write("test_example.py", "def test_skip(): open('unexpected', 'w').close()\n")
    run = _record(repo, monkeypatch, code=4, trace=True, ini="addopts=-p pytest_cov.plugin --cov=.\n")
    assert not run["tests"] and not (repo.path / "unexpected").exists()
    assert (repo.path / ".coverage").read_bytes() == b"untouched"


def test_nested_pytest_config_keeps_local_options_and_repository_addresses(repo, monkeypatch):
    path = "src/service/test_nested.py"
    repo.write("src/pytest.ini", "[pytest]\naddopts = -k allowed\n")
    repo.write(path, "def test_allowed(): assert True\ndef test_forbidden(): assert False\n")
    repo.commit("nested pytest settings")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[3]))
    run = _run_fixture(repo, "nested.json", [path])
    assert run["config_file"] == "src/pytest.ini" and run["command"] == ["pytest", "--rootdir=.", path]
    [case] = run["tests"]
    assert case["nodeid"] == path + "::test_allowed" and case["result"] == "passed"
    assert case["test"] == case["nodeid"] and path in case["lines"]
    wrong = _run_fixture(repo, "wrong.json", [path, "--rootdir=src"], code=4)
    assert not wrong["tests"]


def test_measured_context_joins_external_test_without_symbol_and_ignores_stale(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    app = "src/service/app.py"
    code = "def decide(v):\n    if v:\n        return 1\n" + "\n" * 85 + "    return 0\n"
    repo.write(app, code)
    repo.write("src/service/README.md", "# Правило\n\nРазрешение для непустого значения, decide.\n")
    repo.write("src/worker/README.md", "# Внешние проверки\n\nРазрешение по входным данным.\n\nЦвет и суффикс.\n")
    repo.write("src/worker/other.py", "def decide(v):\n    return 42\n")
    repo.write(
        "src/worker/test_use.py",
        "from src.service.app import decide as call\n"
        "import pytest\n@pytest.mark.parametrize('value', [0,1])\n"
        "def test_rule(value):\n    assert call(value) == 0\n"
        "def test_mention():\n    assert 'decide'\n",
    )
    repo.write("test_example.py", "from src.worker.test_use import test_rule, test_mention\n")
    run = _record(repo, monkeypatch, code=1, trace=True)
    args = ("context", "decide", "--hint", "разрешение", "--runs", "runs.json", "--project", "pilot")

    def ask(path):
        response = atlas(repo, *args, "--file", path, "--format", "json")
        assert response.code == 0, response
        return json.loads(response.out)

    data = ask(app)
    assert data["runs"]["linked_cases"] == 2
    assert data["runs"]["sessions"][0]["measured_calls"] == 3
    hits = [r for r in data["shown"] if r["kind"] == "line_hit"]
    assert {r["parameter_id"]: r["lines"] for r in hits} == {"0": [2, 89], "1": [2, 3]}
    assert all(r["run"] == run["id"] and r["module"] == "worker" for r in hits)
    assert all(r["expected"] == ["assert call(value) == 0"] for r in hits)
    assert all(r["signal"] == "assert_call" and r["assert_calls"] == r["check_lines"] == [5] for r in hits)
    assert data["runs"]["signals"] == {"assert_call": 2}
    assert all("test_rule" in r["nodeid"] for r in hits)
    assert hits[0]["result"] == "failed" and data["runs"]["linked_results"] == {"failed": 1, "passed": 1}
    assert data["runs"]["hidden_results"] == {}
    compact = atlas(repo, *args, "--file", app, "--format", "json", "--budget", "2600")
    assert compact.code == 0 and len(compact.out.encode()) <= 2600
    assert json.loads(compact.out)["runs"]["hidden_results"] == {"failed": 1, "passed": 1}
    assert json.loads(compact.out)["runs"]["signals"] == {"assert_call": 2}
    for key in ("read", "target_read"):
        assert atlas(repo, "read", hits[0][key]).code == 0
    docs = [r for r in data["shown"] if r["kind"] == "doc?" and "Разрешение" in r["label"]]
    assert {r["module"] for r in docs} == {"service", "worker"}
    assert len(docs) == 2 and all(r["source"].endswith(":3") for r in docs)
    forms = atlas(repo, *args, "--hint", "цветом и суффиксом", "--file", app, "--format", "json")
    [hit] = [r for r in json.loads(forms.out)["shown"] if r.get("forms")]
    assert hit["read"].startswith("src/worker/README.md:5@") and hit["forms"] == ["цвет", "суффикс"]
    only = atlas(repo, *args, "--file", app, "--line", "89", "--format", "json")
    [hit] = [r for r in json.loads(only.out)["shown"] if r["kind"] == "line_hit"]
    assert hit["parameter_id"] == "0" and hit["lines"] == [89]
    assert atlas(repo, *args, "--file", app, "--line", "90").code == 2
    assert atlas(repo, "context", "decide", "--file", app, "--line", "89").code == 2
    assert ask("src/worker/other.py")["runs"]["linked_cases"] == 0
    assert atlas(repo, *args).code == 2
    brief = atlas(repo, *args, "--file", app)
    assert brief.code == 0 and "test_rule[0]" in brief.out and "assert call(value)" in brief.out
    repo.write(app, code + "# edit\n")
    stale = ask(app)
    assert stale["runs"]["sessions"][0]["status"] == "stale"
    assert stale["runs"]["linked_cases"] == 0 and "line_hit" not in stale["counts"]


def test_measured_source_separates_parameters_and_helper_lines(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("src/service/app.py", "def evaluate(v):\n    return v + 1\n")
    repo.write(
        "src/service/tests/suite.py",
        """import pytest
from src.service.app import evaluate
def helper(v):
    return evaluate(v)
class Common:
    @pytest.mark.parametrize("value", [0, 1])
    def test_return(self, value):
        actual = helper(value)
        if value:
            assert actual == 2
        else:
            assert actual == 1
""",
    )
    repo.write("src/service/test_use.py", "from src.service.tests.suite import Common\nclass TestOne(Common): pass\n")
    repo.write("test_example.py", "from src.service.test_use import TestOne\n")
    _record(repo, monkeypatch, trace=True)
    args = ("context", "evaluate", "--project", "pilot", "--runs", "runs.json")
    result = atlas(repo, *args, "--format", "json")
    assert result.code == 0, result
    data = json.loads(result.out)
    hits = [r for r in data["shown"] if r["kind"] == "line_hit"]
    assert {r["parameter_id"]: r["test_lines"] for r in hits} == {"0": [8, 9, 12], "1": [8, 9, 10]}
    assert {r["parameter_id"]: r["check_lines"] for r in hits} == {"0": [12], "1": [10]}
    assert all(r["signal"] == "body_with_check" and not r["assert_calls"] for r in hits)
    for row in hits:
        [link] = row["result_checks"]
        assert link["helper"] == {"name": "helper", "definition": 3, "lines": [4]}
        assert link["call"] == 8 and link["check"] == row["check_lines"][0]
        assert not row["result_review"]
    [tests] = [r for r in data["shown"] if r["kind"] == "test_code"]
    [target] = [r for r in data["shown"] if r["kind"] == "target_code"]
    assert target["rows"] == [{"line": 2, "cases": 2, "text": "    return v + 1"}]
    assert [(r["line"], r["cases"]) for r in tests["rows"]] == [(8, 2), (9, 2), (10, 1), (12, 1)]
    for row in (tests, target):
        assert atlas(repo, "read", row["read"]).code == 0
    brief = atlas(repo, *args)
    assert "test_lines=[8, 9, 12]" in brief.out and "8 ×2 |" in brief.out and "actual = helper" in brief.out


def test_criteria_match_the_same_arguments_and_property_with_versioned_sources(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("src/service/app.py", "def build(values):\n    return (min(values), 2)\n")
    doc = "src/DECISIONS.md"
    repo.write(doc, "# API\n\n`build([8,12]) == (8,2)`\n```\n`build([8]) == 9`\n```\n")
    repo.write("src/worker/README.md", "`build([8]) == 10`\n")
    repo.write("plans/live/plan.md", "# Plan\n\n## Порядок выполнения\n\n- Task 1.1: First [PENDING]\n")
    brief = "plans/live/tasks/1.1.md"
    repo.write(
        brief,
        "FILES:\n1. src/service/app.py\n\nACCEPTANCE:\n`build([8,12]) == (9,2)`\n"
        "`build([12,8]) == (8,2)`\n`build([8,12])[0] == 8`\n\nREDS: `build([8]) == 8`\n",
    )
    repo.write(
        "src/service/test_build.py",
        "def wrap(*args, **kw):\n    from src.service.app import build\n    return build(*args, **kw)\n"
        "def test_budget():\n    result = wrap([8, 12])\n    assert result == (8, 2)\n",
    )
    repo.write("test_example.py", "from src.service.test_build import test_budget\n")
    _record(repo, monkeypatch, trace=True)
    args = ("context", "build", "--project", "pilot", "--runs", "runs.json", "--task", "live#1.1")

    def ask():
        response = atlas(repo, *args, "--format", "json", "--budget", "32000")
        assert response.code == 0, response
        return json.loads(response.out)

    data = ask()
    pairs = {r["status"]: r for r in data["shown"] if r["kind"] == "criterion?"}
    assert data["runs"]["criteria"] == dict(
        same_expectation=1, different_expectation=1, other_property=1, other_inputs=1
    )
    assert "check_read" not in pairs["other_inputs"]
    pair = pairs["same_expectation"]
    assert pair["origin"] == "doc" and pair["read"].startswith(doc + ":3@")
    assert pair["helper"]["lines"] == [2, 3] and pair["result"] == "passed"
    assert ":5@" in pair["call_read"] and ":6@" in pair["check_read"]
    for key in ("read", "call_read", "check_read", "target_read"):
        assert atlas(repo, "read", pair[key]).code == 0
    assert pairs["different_expectation"]["read"].startswith(brief + ":5@")
    assert "different_expectation" in atlas(repo, *args, "--budget", "32000").out
    repo.write(doc, "# API\n\n`build([8,12]) == (7,2)`\n")
    assert atlas(repo, "read", pair["read"]).code != 0
    assert ask()["runs"]["criteria"]["different_expectation"] == 2
    repo.write("src/service/app.py", "def build(values):\n    return (0, 0)\n")
    assert ask()["runs"]["criteria"] == {"no_body": 4}


def test_inherited_cases_versions_and_parameters(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("test_example.py", _CLASS)
    repo.write("suite.py", _SUITE)
    impl = "def identity(x): return x\n"
    repo.write("app.py", impl)
    run = _record(repo, monkeypatch)
    assert run["changed"] == []
    assert run["config_file"] == "pytest.ini"
    plain = atlas(
        repo, "context", "identity", "--file", "app.py", "--project", "pilot", "--runs", "runs.json", "--format", "json"
    )
    assert plain.code == 0
    unmeasured = json.loads(plain.out)["runs"]
    assert unmeasured["sessions"][0]["measured_calls"] == 0 and unmeasured["linked_cases"] == 0
    assert run["sha"] == repo.head
    assert len(run["tests"]) == 4
    first = run["tests"][0]
    assert first["test"] == "suite.py::Common.test_return"
    assert first["nodeid"] == "test_example.py::TestOne::test_return[one]"
    assert first["parameter_id"] == "one"
    seen = _read(repo, atlas, "--test", first["test"])
    assert seen["reported"] == "unverified"
    assert seen["matched_results"] == {"passed": 4}
    assert _read(repo, atlas, "--test", first["nodeid"])["matched_results"] == {"passed": 1}
    assert _read(repo, atlas, "--test", "test_return")["matched_results"] == {}
    repo.write("app.py", impl.replace("return x", "return 3"))
    assert _read(repo, atlas)["runs"][0]["status"] == "stale"
    repo.write("app.py", impl)
    repo.write("pytest.ini", "[pytest]\naddopts=-x\n")
    assert _read(repo, atlas)["runs"][0]["status"] == "configuration_changed"
    repo.write("pytest.ini", "[pytest]\n")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-v")
    assert _read(repo, atlas)["runs"][0]["status"] == "environment_changed"
    monkeypatch.delenv("PYTEST_ADDOPTS")
    with monkeypatch.context() as altered:
        altered.setenv("PYTHONPATH", "other")
        assert _read(repo, atlas)["runs"][0]["status"] == "environment_changed"
    repo.write("suite.py", _SUITE + "# changed\n")
    assert _read(repo, atlas)["runs"][0]["status"] == "stale"
    repo.write("suite.py", _SUITE)
    repo.write("runs.json", json.dumps([run, run]))
    assert {r["status"] for r in _read(repo, atlas)["runs"]} == {"duplicate_run"}
    run["tests"][0]["result"] = ["passed"]
    run.pop("checksum")
    repo.write("runs.json", json.dumps([{**run, "checksum": _digest(run)}]))
    assert _read(repo, atlas)["runs"][0]["status"] == "invalid_report"


def test_failed_teardown_and_skips(repo, atlas, monkeypatch):
    repo.write(
        "test_example.py",
        """
import pytest
@pytest.fixture
def resource():
    yield
    assert False
def test_failed(resource): pass
def test_skip(): pytest.skip()
@pytest.mark.xfail
def test_expected(): assert False
""",
    )
    _record(repo, monkeypatch, code=1)
    result = _read(repo, atlas)
    assert result["matched_results"] == {"failed": 1, "skipped": 1, "xfail_or_xpass": 1}
    assert result["runs"][0]["tests"][0]["phases"]["teardown"] == "failed"
    assert _result({"call": "passed"}) == "incomplete"
    assert _result({"call": "duplicate"}) == "ambiguous"


def test_explain_all_input_changes_and_legacy_reports(repo, atlas, monkeypatch):
    repo.write("test_example.py", "def test_ok(): pass\n")
    repo.write("gone.py", "")
    run = _record(repo, monkeypatch)
    assert _digest(run["source_files"]) == run["sources"]
    result = _read(repo, atlas)
    assert "source_files" not in result["runs"][0]
    assert "source_files" not in result["snapshot"]
    assert result["runs"][0]["differences"] == {}
    repo.write("test_example.py", "def test_ok(): assert True\n")
    (repo.path / "gone.py").unlink()
    repo.write("new.py", "")
    repo.write("pytest.ini", "[pytest]\naddopts=-v\n")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-s")
    changes = _read(repo, atlas)["runs"][0]["differences"]
    assert changes == {
        "sources": {"total": 3, "modified": ["test_example.py"], "added": ["new.py"], "removed": ["gone.py"]},
        "config": {"total": 1, "modified": ["pytest.ini"]},
        "environment": {"total": 1, "modified": ["pytest_env"]},
    }
    for i in range(20):
        repo.write(f"new{i}.py", "")
    changes = _read(repo, atlas)["runs"][0]["differences"]
    assert changes["sources"]["total"] == 23 and len(changes["sources"]["added"]) <= 10
    run.pop("checksum")
    run["source_files"].clear()
    repo.write("runs.json", json.dumps([{**run, "checksum": _digest(run)}]))
    assert _read(repo, atlas)["runs"][0]["status"] == "invalid_report"
    run.pop("source_files")
    repo.write("runs.json", json.dumps([{**run, "checksum": _digest(run)}]))
    repo.commit("other head")
    [old] = _read(repo, atlas)["runs"]
    assert old["status"] == "stale"
    assert old["differences"]["sources"] == {"detail": "unavailable"}
    assert old["differences"]["sha"] == {"before": run["sha"], "now": repo.head}


def test_edits_during_run_are_historical_even_after_revert(repo, atlas, monkeypatch):
    repo.write("test_example.py", "def test_change():\n    open('added.py', 'w').close()\n")
    run = _record(repo, monkeypatch)
    assert run["changed"] == ["sources"]
    assert _read(repo, atlas)["runs"][0]["differences"]["sources"]["added"] == ["added.py"]
    (repo.path / "added.py").unlink()
    result = _read(repo, atlas)
    assert result["matched_results"] == {}
    assert result["runs"][0]["status"] == "unstable_run"
    assert result["runs"][0]["differences"] == {}
    from scripts.atlas.workspace import _test_evidence

    summary, links = _test_evidence(repo.path, "pilot", [repo.path / "runs.json"], {"blocks": {}})
    assert summary["sessions"][0]["changed"] == ["sources"] and not links


def test_inherited_test_in_ignored_file(repo, atlas, monkeypatch):
    repo.write(".gitignore", "suite.py\n")
    repo.write("suite.py", _SUITE)
    repo.write("app.py", "def identity(x): return x\n")
    repo.write("test_example.py", _CLASS)
    _record(repo, monkeypatch)
    assert _read(repo, atlas)["runs"][0]["status"] == "unknown_sources"


def test_recorder_requires_explicit_target_and_new_report(repo, atlas):
    repo.write("test_example.py", "assert False\n")
    repo.commit("fixture")
    args = ("record-pytest", "--project", "demo", "--output", "runs.json")
    assert atlas(repo, *args).code == 2
    repo.write("runs.json", "untouched")
    assert atlas(repo, *args, "--", "test_example.py").code == 2
    assert (repo.path / "runs.json").read_text() == "untouched"
    assert atlas(repo, *_RUN, "--ref", "HEAD").code == 2


def test_workspace_binds_only_selected_sessions_to_shared_definitions(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("src/service/__init__.py", "")
    repo.write("src/service/tests/__init__.py", "")
    shared = "src/service/tests/suite.py"
    repo.write(shared, _SUITE)
    repo.write("src/service/test_other.py", _SUITE + "\nclass TestOther(Common): pass\n")
    repo.write("src/service/test_use.py", _CLASS.replace("from suite", "from .tests.suite"))
    repo.write("test_example.py", "from src.service.test_use import TestOne, TestTwo\n")
    repo.write("app.py", "def identity(x): return x\n")
    run = _record(repo, monkeypatch)
    query = ("workspace", "--module", "service", "--tests")
    reports = ("--project", "pilot", "--runs", "runs.json")
    card_id = shared + "::Common::test_return"

    def ask(*args):
        response = atlas(repo, *query, *args)
        assert response.code == 0, response
        return json.loads(response.out)

    def build(*args):
        response = atlas(repo, "workspace", *args)
        assert response.code == 0, response
        html = (repo.path / "data/atlas.html").read_text(encoding="utf-8")
        return json.loads(re.search(r'id="atlas-data">(.*?)</script>', html).group(1))

    data = ask(*reports, "--find", "TestTwo::test_return[one]")
    assert data["runs"]["linked_cases"] == 4 and data["runs"]["reported"] == "unverified"
    [card] = data["tests"]
    assert card["id"] == card_id and card["shared"]
    [other] = ask(*reports, "--find", "test_other.py")["tests"]
    assert other["observations"] == [] and other["definition_line"] == card["definition_line"]
    assert len(card["observations"]) == 4
    filtered = ask(*reports, "--find", "test_return", "--observed")
    assert filtered["total"] == 1 and filtered["hidden_unobserved"] == 1
    assert filtered["tests"][0]["id"] == card_id
    global_report = atlas(repo, "workspace", "--tests", "--observed", *reports, "--format", "json", "--limit", "1")
    assert global_report.code == 0
    assert json.loads(global_report.out)["tests"] == ask(*reports, "--observed")["tests"]
    brief = atlas(repo, "workspace", "--tests", "--observed", *reports, "--format", "brief")
    assert brief.code == 0
    assert "статически" in brief.out and "assert identity(value) == value" in brief.out
    assert atlas(repo, *query, "--observed").code == 2
    assert {case["parameter_id"] for case in card["observations"]} == {"one", "two"}
    assert {case["nodeid"] for case in card["observations"]} == {c["nodeid"] for c in run["tests"]}
    assembled = build(*reports)["pytest"]
    assert assembled["cards"] == {card_id: {"module": "service", "cases": card["observations"]}}
    assert "command" not in json.dumps(assembled)
    assert ask()["runs"] == "not_observed"
    assert "pytest" not in build()
    assert ask(*reports, "--runs", "runs.json")["runs"]["linked_cases"] == 0
    assert ask("--runs", "runs.json", "--project", "wrong")["runs"]["sessions"][0]["status"] == "other_project"
    assert atlas(repo, *query, "--runs", "runs.json").code == 2
    assert atlas(repo, "workspace", "--file", shared, *reports).code == 2
    repo.write(shared, _SUITE.replace("test_return", "test_copied"))
    assert atlas(repo, *query, "--no-refresh", *reports).code == 2
    stale = ask(*reports)
    assert stale["runs"]["sessions"][0]["status"] == "stale"
    assert stale["runs"]["sessions"][0]["differences"]["sources"]["modified"] == [shared]
    assert build(*reports)["pytest"]["sessions"] == stale["runs"]["sessions"]
    assert stale["runs"]["linked_cases"] == 0
    assert ask(*reports, "--observed")["total"] == 0
    assert any(t["name"] == "Common.test_copied" for t in stale["tests"])


def test_exact_line_and_duplicate_nodeids(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write("src/service/test_case.py", "def test_value(): pass\n")
    repo.write("test_example.py", "from src.service.test_case import test_value\n")
    run = _record(repo, monkeypatch)
    run.pop("checksum")
    run["tests"][0]["line"] += 1
    repo.write("runs.json", json.dumps([{**run, "checksum": _digest(run)}]))
    response = atlas(repo, "workspace", "--module", "service", "--tests", "--project", "pilot", "--runs", "runs.json")
    assert response.code == 0, response
    assert json.loads(response.out)["tests"][0]["observations"] == []
    run["tests"] *= 2
    repo.write("runs.json", json.dumps([{**run, "checksum": _digest(run)}]))
    assert _read(repo, atlas)["runs"][0]["status"] == "invalid_report"


def test_stopped_session_reports_collection_separately(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write("src/service/test_case.py", "def test_fail(): assert False\ndef test_later(): pass\n")
    repo.write("test_example.py", "from src.service.test_case import test_fail, test_later\n")
    _record(repo, monkeypatch, code=1, options=("-x",))
    assert _read(repo, atlas)["matched_results"] == {"failed": 1}
    response = atlas(repo, "workspace", "--module", "service", "--tests", "--project", "pilot", "--runs", "runs.json")
    assert response.code == 0, response
    data = json.loads(response.out)
    [session] = data["runs"]["sessions"]
    assert session["exitcode"] == 1 and session["results"] == {"failed": 1}
    assert session["not_started"] == 1 and session["cases"] == 2 and data["runs"]["linked_cases"] == 1
    assert data["tests"][1]["observations"] == []
    started = atlas(
        repo, "workspace", "--tests", "--find", "test_", "--project", "pilot", "--runs", "runs.json", "--observed"
    )
    assert started.code == 0
    selected = json.loads(started.out)
    assert selected["hidden_unobserved"] == 1 and selected["total"] == 1
    assert selected["tests"][0]["observations"][0]["result"] == "failed"


def test_import_and_method_roles(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write(
        "src/service/app.py",
        """class Options:
    limit: (
        int
    ) = 7
    @staticmethod
    def apply():
        return 2
    def short(self): return 3
""",
    )
    repo.write(
        "src/service/test_options.py",
        """def test_load():
    from src.service.app import Options
    assert Options.__name__ == "Options"
def test_apply():
    from src.service.app import Options
    assert Options.apply() == 2
""",
    )
    repo.write("test_example.py", "from src.service.test_options import test_load, test_apply\n")
    _record(repo, monkeypatch, trace=True)
    args = ("context", "Options", "--runs", "runs.json", "--project", "pilot")
    result = atlas(repo, *args, "--format", "json")
    assert result.code == 0, result
    data = json.loads(result.out)
    hits = {r["nodeid"].split("::")[-1]: r for r in data["shown"] if r["kind"] == "line_hit"}
    load = hits["test_load"]
    assert 2 in load["roles"]["class_annotation"]
    assert load["signal"] == "ambiguous"
    assert {5, 6} <= set(load["roles"]["declaration"])
    assert load["roles"]["ambiguous"] == [8]
    assert "function_body" not in load["roles"]
    assert sorted(n for group in load["roles"].values() for n in group) == load["lines"]
    assert hits["test_apply"]["roles"] == {"function_body": [7]}
    brief = atlas(repo, *args, "--line", "2").out
    assert "class_annotation" in brief and "declaration_only" in brief
    only = atlas(repo, "context", "Options.short", *args[2:], "--format", "json")
    [hit] = [r for r in json.loads(only.out)["shown"] if r["kind"] == "line_hit"]
    assert hit["roles"] == {"ambiguous": [8]}
    assert "repeat" not in hit
    reverse = _run_fixture(repo, "reverse.json", ["test_example.py::test_apply", "test_example.py::test_load", "-q"])
    combined = (*args, "--runs", "reverse.json", "--format", "json", "--budget", "16000")
    both = json.loads(atlas(repo, *combined, "--line", "2").out)
    assert both["runs"]["varying_hits"] == 2
    assert both["runs"]["varying_body_hits"] == 0
    observations = [r for r in both["shown"] if r["kind"] == "line_hit"]
    assert len(observations) == 2
    for row in observations:
        assert row["signal"] == "declaration_only"
        assert row["repeat"]["different_run"] != row["run"]
        assert row["repeat"]["different_lines"] == []
        assert row["repeat"]["measured"] == 2
        assert row["repeat"]["same"] == 1
    whole = json.loads(atlas(repo, *combined).out)
    apply = [r for r in whole["shown"] if r.get("nodeid", "").endswith("::test_apply")]
    assert len(apply) == 2 and all(r["repeat"]["same"] == 1 for r in apply)
    assert all(r["repeat"]["same_body"] == 2 for r in apply)
    assert whole["runs"]["varying_body_hits"] == 0
    assert next(r for r in apply if r["run"] == reverse["id"])["repeat"]["different_lines"] == [7]
    stable = json.loads(atlas(repo, *combined, "--line", "7").out)
    assert stable["runs"]["varying_hits"] == 0
    assert all(
        r["repeat"] == {"measured": 2, "same": 2, "same_body": 2} for r in stable["shown"] if r["kind"] == "line_hit"
    )
    duplicate = json.loads(atlas(repo, *combined, "--runs", "reverse.json").out)
    assert all("repeat" not in r for r in duplicate["shown"])
    assert duplicate["runs"]["repeated_hits"] == 0
    _run_fixture(repo, "plain.json", ["test_example.py", "-q"], trace=False)
    mixed = json.loads(atlas(repo, *args, "--runs", "plain.json", "--format", "json").out)
    assert mixed["runs"]["repeated_hits"] == 0
    assert all("repeat" not in r for r in mixed["shown"])


def test_nested_body_and_shared_header():
    import ast

    from scripts.atlas.line_evidence import line_roles

    code = """async def outer():
    def inner(
        x,
    ): return x
    async def more():
        return inner(2)
    return await more()
"""
    roles = line_roles(ast.parse(code).body[0], code.splitlines())
    assert roles[2] == roles[3] == roles[5] == "declaration"
    assert roles[4] == "ambiguous"
    assert roles[6] == "nested_body" and roles[7] == "function_body"


def test_assert_candidates_require_a_matching_import_and_a_simple_operand():
    from scripts.atlas.line_evidence import test_checks

    code = """from app import run as invoke
from other import run
def test_ok():
    assert invoke(1) == 1
    assert run(1)
    assert True, invoke(2)
    assert True or invoke(3)
    def hidden():
        assert invoke(4)
    if False: assert invoke(5)
    with pytest.raises(ValueError):
        invoke(6)
def test_shadow(invoke):
    assert invoke(1)
def test_rebind():
    invoke = run
    assert invoke(2)
def test_fail():
    invoke(2)
"""
    checks = test_checks("test_app.py", code, "app.run", {3, 13, 15, 18})
    assert {k: (v.checks, v.calls) for k, v in checks.items()} == {
        3: ({4, 5, 6, 7, 11}, {4}),
        13: ({14}, set()),
        15: ({17}, set()),
        18: (set(), set()),
    }


def test_distinguish_class_code_delayed_expressions_and_varying_bodies():
    import ast

    from scripts.atlas.line_evidence import assess, compare_measurements, line_roles

    code = """class Options:
    limit = build()
    def apply(self):
        convert = lambda x: x + 1
        yield from (convert(x) for x in self.items)
        return 2
"""
    roles = line_roles(ast.parse(code).body[0], code.splitlines())
    assert roles[4] == roles[5] == "ambiguous"
    case = {"lines": [2], "test_lines": []}
    assert assess(roles, case, None)["signal"] == "class_scope"
    case["lines"] = [6]
    assert assess(roles, case, None)["signal"] == "checks_unknown"
    from scripts.atlas.line_evidence import test_checks

    sites = test_checks("test_app.py", "def test_empty(): pass", "app.run", {1})
    assert assess(roles, case, sites[1])["signal"] == "body_only"
    a, b, c = ({"run": key} for key in "abc")
    compare_measurements([(a, (2, 6)), (b, (6,)), (c, ())], roles)
    assert a["repeat"]["same"] == 1 and a["repeat"]["same_body"] == 2
    assert a["repeat"]["different_run"] == "c"
    assert b["repeat"]["same_body"] == 2 and "repeat" not in c


def test_static_assert_call_does_not_imply_a_second_call(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("src/service/app.py", "def run(x):\n    return x\n")
    repo.write(
        "src/service/test_args.py",
        """from src.service.app import run
def test_argument():
    run(1)
    assert run(1 / 0)
""",
    )
    repo.write("test_example.py", "from src.service.test_args import test_argument\n")
    _record(repo, monkeypatch, code=1, trace=True)
    args = ("context", "run", "--file", "src/service/app.py", "--runs", "runs.json", "--project", "pilot")
    data = json.loads(atlas(repo, *args, "--format", "json").out)
    [hit] = [r for r in data["shown"] if r["kind"] == "line_hit"]
    assert hit["signal"] == "assert_call" and hit["assert_calls"] == [4]
    assert hit["result"] == "failed" and hit["lines"] == [2]
    assert any("static import match" in limit and "No proof" in limit for limit in data["limits"])


def test_assigned_result_review_tracks_each_parameter_before_budget(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("src/service/app.py", "def build(x):\n    return x\n")
    repo.write(
        "src/service/test_result.py",
        """import pytest
from src.service.app import build as call
@pytest.mark.parametrize("kind", ["field", "presence", "other", "value"])
def test_result(kind):
    value = call(3)
    if kind == "field":
        assert value.real == 3
    elif kind == "presence":
        assert value is not None
    elif kind == "value":
        copy = value
        assert copy == 3
    else:
        value = 5
        assert value == 5
""",
    )
    repo.write("test_example.py", "from src.service.test_result import test_result\n")
    _record(repo, monkeypatch, trace=True)
    args = ("context", "build", "--project", "pilot", "--runs", "runs.json")
    data = json.loads(atlas(repo, *args, "--format", "json").out)
    hits = {r["parameter_id"]: r for r in data["shown"] if r["kind"] == "line_hit"}
    assert hits["field"]["result_review"] == {"attributes_only": [5]}
    assert hits["presence"]["result_review"] == {"presence_only": [5]}
    assert hits["other"]["result_review"] == {"unlinked": [5]}
    assert not hits["value"]["result_review"]
    [link] = hits["value"]["result_checks"]
    assert link["via"] == [5, 11] and link["check"] == 12 and link["kind"] == "value"
    expected = {"attributes_only": 1, "presence_only": 1, "unlinked": 1}
    assert data["runs"]["result_review"] == expected
    compact = json.loads(atlas(repo, *args, "--format", "json", "--budget", "3100").out)
    assert compact["runs"]["hidden_results"] and compact["runs"]["result_review"] == expected
    brief = atlas(repo, *args)
    assert "result? call=5 via=[5, 11] check=12" in brief.out and "attributes_only" in brief.out
    repo.write("src/service/app.py", "def build(x):\n    return x + 1\n")
    stale = json.loads(atlas(repo, *args, "--format", "json").out)
    assert stale["runs"]["sessions"][0]["status"] == "stale" and not stale["runs"]["result_review"]


def test_file_selection_prioritizes_measured_changed_body_and_preserves_static_leads(repo, atlas, monkeypatch):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    app = "src/service/app.py"
    code = """class App:
    label: int = 0
    def run(self):
        return 1
    def other(self):
        return 3
"""
    repo.write(app, code)
    repo.write(
        "src/worker/test_app.py",
        """import pytest
def test_load():
    from src.service.app import App
    assert App.label == 0
def test_other():
    from src.service.app import App
    assert App().other() == 3
@pytest.mark.parametrize("value", [1, 2])
def test_run(value):
    from src.service.app import App
    assert App().run() == value
""",
    )
    repo.write("test_example.py", "from src.worker.test_app import test_load, test_other, test_run\n")
    _record(repo, monkeypatch, code=1, trace=True)
    repo.write(app, code.replace("return 1", "return 2"))
    _run_fixture(repo, "current.json", ["test_example.py", "-q"], code=1)
    args = ("context", "--file", app, "--project", "pilot", "--runs", "current.json")
    result = atlas(repo, *args, "--changed", "--format", "json")
    assert result.code == 0, result
    data = json.loads(result.out)
    rows = [r for r in data["shown"] if r["kind"] == "rerun?"]
    assert [r["basis"] for r in rows] == ["changed_body", "changed_body", "body", "file_lines"]
    assert [r["parameter_id"] for r in rows[:2]] == ["1", "2"]
    assert rows[0]["result"] == "failed" and rows[0]["name"] == "App.run"
    assert rows[0]["bodies_hit"] == rows[0]["files_hit"] == 1 and rows[-1]["bodies_hit"] == 0
    assert rows[0]["target_read"].startswith(app + ":4@")
    assert atlas(repo, "read", rows[0]["target_read"]).code == 0
    assert atlas(repo, "read", rows[0]["read"]).code == 0
    assert data["counts"]["test?"] and data["runs"]["linked_cases"] == 4
    assert data["runs"]["selection"] == {"changed_body": 2, "body": 1, "file_lines": 1}
    assert "test_run[1]" in atlas(repo, *args).out
    plain = json.loads(atlas(repo, *args, "--format", "json").out)
    assert plain["runs"]["selection"] == {"body": 3, "file_lines": 1}
    stale = json.loads(
        atlas(
            repo, "context", "--changed", "--file", app, "--project", "pilot", "--runs", "runs.json", "--format", "json"
        ).out
    )
    assert stale["runs"]["sessions"][0]["status"] == "stale" and "rerun?" not in stale["counts"]
    assert stale["counts"]["test?"]
    assert atlas(repo, *args, "--line", "4").code == 2
    assert atlas(repo, "context", "--file", app, "--runs", "current.json").code == 2


def test_report_lookup_opens_only_definition_blocks(monkeypatch):
    from scripts.atlas import workspace

    calls = []

    def unpack(key):
        calls.append(key)
        return [key]

    monkeypatch.setattr(workspace, "_unpack", unpack)
    catalog = {
        "blocks": {"service": "first", "worker": "second"},
        "test_owners": {"src/worker/tests/base.py": "worker", "src/service/test_derived.py": "service"},
    }
    keys = [("src/worker/tests/base.py::Base.test_other", 3), ("src/worker/tests/base.py::Base.test_one", 5)]
    assert list(workspace._report_cards(catalog, keys)) == ["second"]
    assert calls == ["second"]
    assert not list(workspace._report_cards(catalog, [(None, None)]))
    assert calls == ["second"]
    assert list(workspace._report_cards(catalog, [*keys, ("unknown.py::test", 4)])) == ["first", "second"]
    assert list(workspace._report_cards({"blocks": catalog["blocks"]}, keys)) == ["first", "second"]
