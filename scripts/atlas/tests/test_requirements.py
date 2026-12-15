"""Пилот Req → Task → diff → наблюдение на временном Git-проекте."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest

from scripts.atlas.requirements import _observations

_DOC = "docs/acceptance.md"
_BRIEF = "plans/2026-10-01_demo/tasks/1.1.md"
_TEXT = "Доставить сообщение один раз"
_SPEC = f"Req: SEND-1 — {_TEXT}\nReq: OPEN-2 — Нет задачи\n"
_SYMBOL = "app.py::deliver"
_TEST = "test_delivery.py::Delivery.test_once"
_ARGS = ("requirement", "--project", "pilot", "--requirements", _DOC)
_CODE = "def deliver(items, value):\n    items.append(value)\n"


def _prepare(repo):
    repo.write(".gitignore", "data/\n")
    repo.write(
        "modules.yaml",
        "version: 1\nmodules:\n  - id: demo\n    paths: [app.py, test_delivery.py]\n"
        "    layer: scripts\n    tier: null\n    docs: []\n    parent: null\n",
    )
    repo.write(_DOC, _SPEC)
    repo.write("plans/2026-10-01_demo/plan.md", "# Demo\n\n## Порядок выполнения\n\n- Task 1.1: send [PENDING]\n")
    repo.write(_BRIEF, "# 1.1\nReq: SEND-1\n")
    repo.commit("add criterion\n\nTask: demo#1.1")
    repo.write("app.py", _CODE)
    implementation = repo.commit("implement delivery\n\nTask: demo#1.1")
    repo.write(
        "test_delivery.py",
        "import unittest\nfrom app import deliver\n\nclass Delivery(unittest.TestCase):\n"
        "    def test_once(self):\n        items = []\n        deliver(items, 1)\n"
        "        self.assertEqual(items, [1])\n",
    )
    repo.commit("check delivery\n\nTask: demo#1.1\nTested: python -m unittest")
    return implementation


def _record(repo, atlas, *args):
    result = atlas(repo, *_ARGS, *args)
    assert result.code == 0, result
    return json.loads(result.out)


def _observe(repo, tmp_path):
    sha = repo.head
    assert repo.git("status", "--porcelain") == ""
    cmd = ["-B", "-m", "unittest", "test_delivery.Delivery.test_once"]
    run = subprocess.run([sys.executable, *cmd], cwd=repo.path, capture_output=True, timeout=20)
    assert b"Ran 1 test" in run.stderr, run.stderr
    protocol = tmp_path / f"{sha}.log"
    protocol.write_bytes(run.stdout + run.stderr)
    assert repo.head == sha and repo.git("status", "--porcelain") == ""
    return {
        "id": f"pilot-{sha[:12]}",
        "command": "python " + " ".join(cmd),
        "sha": sha,
        "project": "pilot",
        "environment": sys.version.split()[0],
        "clean": True,
        "requirement": "SEND-1",
        "digest": hashlib.sha256(_TEXT.encode()).hexdigest(),
        "task": "demo#1.1",
        "test": _TEST,
        "result": "passed" if run.returncode == 0 else "failed",
        "protocol": str(protocol),
    }


def test_real_run_both_directions_code_and_criterion_changes(repo, atlas, tmp_path):
    implementation = _prepare(repo)
    by_id = ("--id", "SEND-1")
    old = _observe(repo, tmp_path)
    assert old["result"] == "passed"
    discovered = _record(repo, atlas, *by_id)
    [chain] = discovered["chains"]
    assert chain["criterion"]["digest"] == old["digest"]
    assert chain["reported"] == "unverified" and discovered["runs"] == []
    [task] = chain["tasks"]
    assert task["changes"] == [{"symbol": _SYMBOL, "line": 1, "commit": implementation, "ranges_at_commit": [[1, 2]]}]
    assert [t["symbol"] for t in task["tests"]] == [_TEST]
    assert task["refs"][0]["path"] == _BRIEF and task["refs"][0]["line"] == 2

    runs = tmp_path / "runs.json"
    runs.write_text(json.dumps([old]), encoding="utf-8")
    use = ("--runs", str(runs))
    result = _record(repo, atlas, *by_id, *use)
    assert result["runs"] == [{**old, "status": "matched"}]
    assert result["chains"][0]["reported"] == "passed"
    partial = _record(repo, atlas, *by_id, *use, "--requirements", "docs/missing.md")
    assert partial["runs"][0]["status"] == "unresolved_requirement"
    assert "incomplete_documents" in partial["gaps"]
    assert result["chains"] == _record(repo, atlas, "--symbol", _SYMBOL, *use)["chains"]
    assert result["chains"] == _record(repo, atlas, "--symbol", _TEST, *use)["chains"]

    repo.write("app.py", _CODE.replace("items.append(value)", "pass"))
    dirty = _record(repo, atlas, *by_id, *use)
    assert dirty["stale"] == ["app.py"] and dirty["snapshot"]["sha"] == old["sha"]
    repo.commit("break delivery")
    failed = _observe(repo, tmp_path)
    assert failed["result"] == "failed"
    runs.write_text(json.dumps([old, failed]), encoding="utf-8")
    result = _record(repo, atlas, *by_id, *use)
    assert [r["status"] for r in result["runs"]] == ["stale", "matched"]
    assert result["chains"][0]["reported"] == "failed"
    repo.write(_DOC, _SPEC.replace("один", "ровно один"))
    repo.commit("revise criterion")
    result = _record(repo, atlas, *by_id, *use)
    assert {r["status"] for r in result["runs"]} == {"criterion_changed"}
    assert result["chains"][0]["reported"] == "unverified"
    historical = _record(repo, atlas, *by_id, *use, "--ref", old["sha"])
    assert historical["worktree"]["status"] == "historical" and historical["chains"][0]["reported"] == "passed"


def test_reverse_search_keeps_conflicting_run_from_a_different_task(repo, atlas, tmp_path):
    _prepare(repo)
    plan = "plans/2026-10-01_demo/plan.md"
    repo.write(plan, (repo.path / plan).read_text(encoding="utf-8") + "- Task 1.2: second check [PENDING]\n")
    repo.write(_BRIEF.replace("1.1", "1.2"), "# 1.2\nReq: SEND-1\n")
    repo.write("test_other.py", "def test_other():\n    assert False\n")
    repo.commit("add independent test\n\nTask: demo#1.2")
    passed = _observe(repo, tmp_path)
    failed = dict(
        passed,
        id="second",
        task="demo#1.2",
        test="test_other.py::test_other",
        result="failed",
        protocol="simulated.log",
        command="pytest test_other.py",
    )
    path = tmp_path / "conflict.json"
    path.write_text(json.dumps([passed, failed]), encoding="utf-8")
    by_id = _record(repo, atlas, "--id", "SEND-1", "--runs", str(path))
    by_symbol = _record(repo, atlas, "--symbol", _SYMBOL, "--runs", str(path))
    assert by_symbol["matched_tasks"] == ["demo#1.1"]
    assert by_id["chains"] == by_symbol["chains"]
    assert by_id["chains"][0]["reported"] == "conflicting"
    assert [r["status"] for r in by_symbol["runs"]] == ["matched", "matched"]


def test_gaps_and_recreated_symbol(repo, atlas):
    _prepare(repo)
    orphan = _record(repo, atlas, "--id", "OPEN-2")
    assert orphan["gaps"] == ["no_task:OPEN-2"]
    docs_only = _record(repo, atlas, "--id", "SEND-1", "--ref", "HEAD~2")
    assert set(docs_only["gaps"]) == {"no_changes:demo#1.1", "no_tests:demo#1.1"}
    repo.write("app.py", "# removed\n")
    repo.commit("remove")
    repo.write("app.py", _CODE)
    repo.commit("recreate outside the task")
    assert _record(repo, atlas, "--symbol", _SYMBOL)["chains"] == []
    assert "no_changes:demo#1.1" in _record(repo, atlas, "--id", "SEND-1")["gaps"]
    repo.write(_DOC, _SPEC + "Req: SEND-1 — Другое условие\n")
    repo.commit("duplicate ID")
    duplicate = _record(repo, atlas, "--id", "SEND-1")
    assert duplicate["chains"][0]["criterion"] is None and "duplicate_id:SEND-1" in duplicate["gaps"]


@pytest.mark.parametrize(
    "change,status",
    [
        ({"project": "other"}, "other_project"),
        ({"clean": False}, "dirty_run"),
        ({"clean": "true"}, "incomplete"),
        ({"requirement": "OTHER"}, "other_requirement"),
        ({"digest": "old"}, "criterion_changed"),
        ({"protocol": " "}, "incomplete"),
        ({"result": "skip"}, "unknown_result"),
        ({"test": "test_delivery.py::test_other"}, "unlinked_test"),
        ({"task": "other#1.1"}, "unlinked_test"),
    ],
)
def test_foreign_or_partial_evidence_is_never_matched(change, status):
    chain = {"id": "SEND-1", "criterion": {"digest": "d"}, "tasks": [{"id": "demo#1.1", "tests": [{"symbol": _TEST}]}]}
    data = dict(
        id="1",
        requirement="SEND-1",
        project="pilot",
        digest="d",
        task="demo#1.1",
        test=_TEST,
        sha="abc",
        command="check",
        environment="python",
        clean=True,
        result="passed",
        protocol="1.log",
    )
    assert _observations(({**data, **change},), "pilot", "abc", [chain])[0]["status"] == status
    assert {r["status"] for r in _observations((data, data), "pilot", "abc", [chain])} == {"duplicate_run"}
