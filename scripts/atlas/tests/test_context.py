import json

from scripts.atlas.__main__ import main
from scripts.atlas.tests.test_plan_index import _MODULES


def test_change_context_traces_task_imports_and_unknown_runtime(repo, capsys):
    repo.write(".gitignore", "data/\n")
    repo.write("modules.yaml", _MODULES)
    repo.write("src/service/app.py", "from src.worker.api import Client\nclass App(Client): pass\n")
    repo.write("src/worker/api.py", "class Client: pass\n")
    repo.write("src/worker/caller.py", "from src.service.app import App\n")
    repo.write("src/service/test_app.py", "def test_exists(): assert App\n")
    repo.write("src/service/README.md", "[bad](app.py#L99)\n")
    repo.write("plans/live/plan.md", "# Plan\n\n## Порядок выполнения\n\n- Task 1.1: First [PENDING]\n")
    repo.write(
        "plans/live/tasks/1.1.md", "# Task\n\nFILES (complete list):\n1. src/service/app.py\n\nTESTS: Check existence\n"
    )
    repo.commit("initial")
    args = ["context", "App", "--task", "live#1.1", "--root", str(repo.path)]
    assert main([*args, "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["task"]["definition_listed"] and data["task"]["status"] == "pending"
    assert data["runs"] == "not_observed" and data["dynamic"] == "not_evaluated"
    assert data["module_tests"] == 1 and data["purpose"] == "Обработка сообщений"
    rows = {r["kind"]: r for r in data["shown"]}
    assert rows["imported_by"]["source"] == "src/worker/caller.py:1"
    assert rows["imports"]["target"] == "src/worker/api.py"
    assert rows["issue"]["label"] == "source_range_invalid"
    assert rows["brief"]["label"].endswith("Check existence")
    assert rows["commit"]["source"] == repo.head
    assert main(["read", rows["definition"]["read"], "--root", str(repo.path)]) == 0
    assert "class App" in capsys.readouterr().out
    assert main(args) == 0
    report = capsys.readouterr().out
    assert "tests not run" in report and "Check existence" in report and "pending" in report
    (repo.path / "src/worker/api.py").unlink()
    assert main([*args, "--format", "json"]) == 0
    deleted = json.loads(capsys.readouterr().out)
    assert deleted["import_gaps"] == 1 and "imports" not in deleted["counts"]
    repo.write("src/service/other.py", "class App: pass\n")
    assert main([*args, "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "ambiguous" and result["counts"]["candidate"] == 2
    assert "module" not in result
    assert result["task"]["definition_listed"] is None
