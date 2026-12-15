"""Static recommendations use the same side of the diff as each source location."""

import json

from scripts.atlas.impact import impact, render_brief

_API = "def send(x):\n    return x + 1\n"


def test_api_removal_keeps_second_hop_and_drops_deleted_test(repo, atlas):
    repo.write("api.py", _API)
    repo.write("service.py", "from api import send\ndef submit():\n    return send(0)\n")
    repo.write("test_service.py", "from service import submit\ndef test_send():\n    assert submit() == 1\n")
    repo.write("test_removed.py", "from api import send\n")
    repo.write("conftest.py", "from api import send\n")
    base = repo.commit("initial")
    repo.git("rm", "api.py", "test_removed.py")
    head = repo.commit("remove")
    result = atlas(repo, "impact", "--base", base, "--ref", head)
    assert result.code == 0, result
    data = json.loads(result.out)
    assert data["retired_tests"] == ["test_removed.py"]
    [test] = data["tests"]
    assert test["path"] == "test_service.py"
    reason = test["reasons"][0]
    assert reason["scope"] == "indirect_file" and reason["changed"] == "api.py"
    assert reason["sha"] == reason["through"]["sha"] == base
    assert reason["through"]["site"]["path"] == "service.py"
    assert "service.py:" in render_brief(data)
    assert data["changes"][0]["symbols"]["before"] == [{"name": "send", "line": 1}]
    omitted = impact(repo.path, base, head, exclude_tests=True)
    assert omitted["tests"] == [] and omitted["gaps"]["tests_excluded"]
    assert {e["site"]["path"] for e in omitted["consumers"]} == {"service.py"}
    assert omitted["fallback"] == "full_ci"


def test_two_test_files_share_stand_and_current_checkout_is_separate(repo):
    repo.write("manager.py", _API)
    repo.write("test_stand.py", "from manager import send\nclass Stand:\n    def run(self): return send(4)\n")
    repo.write("test_more.py", "from test_stand import Stand\ndef test_more(): assert Stand().run() == 5\n")
    base = repo.commit("stand")
    repo.write("manager.py", _API.replace("+ 1", "+ 2"))
    head = repo.commit("change")
    repo.write("manager.py", "def other(): pass\n")
    data = impact(repo.path, base, head)
    assert data["stale"] == ["manager.py"]
    assert [t["path"] for t in data["tests"]] == ["test_stand.py", "test_more.py"]
    reasons = data["tests"][1]["reasons"]
    assert {r["sha"] for r in reasons} == {base, head}
    assert all(r["through"]["site"]["path"] == "test_stand.py" for r in reasons)
    assert not data["coverage"]["complete"] and data["coverage"]["runs"] == "no_data"


def test_comment_config_and_unresolved_dynamic_change(repo):
    repo.write("api.py", _API)
    repo.write("test_api.py", "from api import send\n")
    base = repo.commit("initial")
    repo.write("api.py", "# comment\n" + _API)
    one = repo.commit("comments")
    result = impact(repo.path, base, one)
    assert result["changes"][0]["ast_equal"] and result["tests"] == []
    repo.write("settings.yaml", "all: true\n")
    two = repo.commit("configuration")
    config = impact(repo.path, one, two)
    assert config["gaps"]["configuration_change"] and config["fallback"] == "full_ci"
    repo.write("api.py", "def send(x): return getattr(x, 'invoke')()\n")
    dyn = impact(repo.path, two, repo.commit("dynamic"))
    assert dyn["gaps"]["dynamic_dispatch_not_covered"]
    assert dyn["changes"][0]["symbols"]["after"] == [{"name": "send", "line": 1}]


def test_rename_and_facade_changes_preserve_snapshot_evidence(repo):
    repo.write("pkg/__init__.py", "from .api import send\n")
    repo.write("pkg/api.py", _API)
    repo.write("test_public.py", "from pkg import send\ndef test_send(): assert send(1) == 2\n")
    base = repo.commit("initial")
    repo.git("mv", "pkg/api.py", "pkg/moved.py")
    repo.write("pkg/__init__.py", "from .moved import send\n")
    head = repo.commit("move")
    data = impact(repo.path, base, head)
    [moved] = [c for c in data["changes"] if c["status"].startswith("R")]
    assert (moved["before"], moved["after"]) == ("pkg/api.py", "pkg/moved.py")
    [test] = data["tests"]
    reasons = [r for r in test["reasons"] if r["scope"] == "facade"]
    assert {(r["sha"], r["changed"]) for r in reasons} == {(base, "pkg/__init__.py"), (head, "pkg/__init__.py")}
    assert all("pkg/__init__.py" in r["via"] for r in reasons)
