"""Cross-command acceptance of a worktree snapshot, including failures during publication."""

import json
import shutil

import pytest

from scripts.atlas import workspace
from scripts.atlas.__main__ import main
from scripts.atlas.tests.test_plan_index import _MODULES


@pytest.fixture
def checkout(repo):
    repo.write(".gitignore", "data/\n")
    repo.write("modules.yaml", _MODULES)
    repo.write("src/service/app.py", "class App: pass\n")
    repo.write("src/service/test_app.py", "def test_before(): pass\n")
    repo.write("plans/live/plan.md", "# Live\n\n## Порядок выполнения\n\n- Task 1.1: First [PENDING]\n")
    repo.write("plans/live/tasks/1.1.md", "# Task\n\nFILES (complete list):\n1. src/service/app.py\n")
    repo.commit("initial")
    return repo


def ask(repo, capsys, *args, exit_code=0):
    assert main([*args, "--root", str(repo.path), "--format", "json"]) == exit_code
    result = capsys.readouterr()
    assert not result.err
    return json.loads(result.out)


def test_cold_refresh_hidden_edit_rename_delete_and_reuse(checkout, capsys, monkeypatch):
    repo = checkout
    assert ask(repo, capsys, "doctor", exit_code=1)["status"] == "missing"
    assert not (repo.path / "data").exists()
    assert ask(repo, capsys, "focus", "App")["open_links"] == 1
    assert ask(repo, capsys, "doctor")["status"] == "current"
    path = "plans/live/tasks/1.1.md"
    repo.git("update-index", "--assume-unchanged", path)
    repo.write(path, "# File removed from task\n")
    assert ask(repo, capsys, "doctor", exit_code=1)["status"] == "stale"
    from scripts.atlas import test_catalog

    with monkeypatch.context() as patch:
        patch.setattr(test_catalog, "build_tests", lambda *_: pytest.fail("unrelated doc edit rebuilt tests"))
        assert ask(repo, capsys, "focus", "App")["open_links"] == 0
    args = ("workspace", "--module", "service", "--tests")
    old = repo.path / "src/service/test_app.py"
    new = old.with_name("test_new.py")
    old.rename(new)
    assert "test_new.py" in ask(repo, capsys, *args)["tests"][0]["id"]
    new.unlink()
    assert ask(repo, capsys, *args)["total"] == 0
    repo.write("src/service/test_next.py", "def test_next(): pass\n")
    assert ask(repo, capsys, *args)["total"] == 1


def test_checkout_identity_and_foreign_snapshot(checkout, capsys, tmp_path):
    repo = checkout
    before = workspace.build_workspace(repo.path)["snapshot"]
    repo.git("checkout", "-qb", "alternate")
    result = ask(repo, capsys, "workspace", "--module", "service")
    assert result["snapshot"]["head"] == before["head"]
    assert result["snapshot"]["branch"] == "alternate"
    assert result["snapshot"]["inputs"] != before["inputs"]
    clone = tmp_path / "copy"
    repo.git("clone", "--quiet", str(repo.path), str(clone))
    shutil.copytree(repo.path / "data", clone / "data")
    assert main(["doctor", "--root", str(clone), "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "stale"
    repo.git("commit", "--allow-empty", "-qm", "new head")
    assert ask(repo, capsys, "doctor", "--repair")["snapshot"]["head"] == repo.head


def test_refresh_shares_initial_inspection_but_still_checks_final_inputs(checkout, capsys, monkeypatch):
    from scripts.atlas import focus, freshness

    original = freshness.inputs
    captures = []

    def counting(*args):
        stamp = original(*args)
        captures.append(stamp)
        return stamp

    monkeypatch.setattr(freshness, "inputs", counting)
    data = ask(checkout, capsys, "context", "App")
    # Before build, before publication, after publication, after rendering.
    assert captures == [data["inputs"]] * 4
    for query in (("focus", "App"), ("context", "App"), ("context", "--file", "src/service/app.py")):
        captures.clear()
        assert ask(checkout, capsys, *query)["inputs"] == data["inputs"]
        assert captures == [data["inputs"]] * 2

    scan = focus._scan

    def edit_after_scan(*args):
        result = scan(*args)
        # A file outside the result bypasses address-level checks, exercising the final sweep.
        checkout.write("src/worker/new.py", "class New: pass\n")
        return result

    monkeypatch.setattr(focus, "_scan", edit_after_scan)
    assert main(["context", "App", "--root", str(checkout.path)]) == 2
    result = capsys.readouterr()
    assert not result.out and "worktree changed" in result.err


def test_corrupt_mixed_publication_and_repair(checkout, capsys, monkeypatch):
    repo = checkout
    workspace.build_workspace(repo.path)
    for name in ("atlas-plans.json", "atlas-tests.json", "atlas.html", "atlas-manifest.json"):
        repo.write("data/" + name, "{}")
        assert ask(repo, capsys, "doctor", exit_code=1)["status"] == "damaged"
        repaired = ask(repo, capsys, "workspace", "--module", "service")
        assert repaired["worktree_freshness"] == "matched_inputs"
        assert repaired["refresh"] == "damaged"
    repo.write("src/service/test_app.py", "def test_after(): pass\n")
    original = type(repo.path).replace

    def fail(source, target):
        if target.name == "atlas-tests.json":
            raise PermissionError("locked")
        return original(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(type(repo.path), "replace", fail)
        assert main(["workspace", "--root", str(repo.path), "--module", "service"]) == 2
        assert not capsys.readouterr().out
    assert ask(repo, capsys, "doctor", exit_code=1)["status"] != "current"
    assert "test_after" in ask(repo, capsys, "workspace", "--module", "service", "--tests")["tests"][0]["id"]


def test_refuse_tracked_output_and_input_drift(checkout, capsys, monkeypatch):
    repo = checkout
    repo.write("data/atlas.html", "keep")
    repo.git("add", "-f", "data/atlas.html")
    args = ["workspace", "--root", str(repo.path), "--module", "service"]
    assert main(args) == 2
    assert not capsys.readouterr().out
    assert (repo.path / "data/atlas.html").read_text() == "keep"
    repo.git("rm", "--cached", "data/atlas.html")
    assert main(args) == 2
    assert "unrecognized" in capsys.readouterr().err
    repo.write("data/atlas-manifest.json", "{}")
    assert main(args) == 2
    assert "unrecognized" in capsys.readouterr().err
    assert (repo.path / "data/atlas.html").read_text() == "keep"


def test_reject_input_drift_during_render(checkout, capsys, monkeypatch):
    repo = checkout
    args = ["workspace", "--root", str(repo.path), "--module", "service"]
    original = workspace._page

    def edit(*args):
        repo.write("src/service/app.py", "class Changed: pass\n")
        return original(*args)

    monkeypatch.setattr(workspace, "_page", edit)
    assert main(args) == 2
    assert not capsys.readouterr().out

    assert (repo.path / "src/service/app.py").read_text().startswith("class Changed")
    assert not (repo.path / "data/atlas-manifest.json").exists()


def test_case_variant_of_tracked_output_is_also_protected(checkout, capsys):
    checkout.write("DATA/Atlas.HTML", "keep")
    checkout.git("add", "-f", "DATA/Atlas.HTML")
    assert main(["workspace", "--root", str(checkout.path)]) == 2
    assert "tracked output" in capsys.readouterr().err


def test_git_key_follows_moving_tip_and_generator(checkout, monkeypatch):
    from scripts.atlas import build

    checkout.git("branch", "moving")
    checkout.git("commit", "--allow-empty", "-qm", "move")
    old = build.registry_key(checkout.path, "moving", checkout.head)
    checkout.git("branch", "-f", "moving", "HEAD")
    new = build.registry_key(checkout.path, "moving", checkout.head)
    assert old != new
    monkeypatch.setattr(build, "code_fingerprint", lambda: "code changed")
    assert new != build.registry_key(checkout.path, "moving", checkout.head)


def test_output_appearing_during_extraction_is_preserved(checkout, capsys, monkeypatch):
    original = workspace._page

    def inject(*args):
        checkout.write("data/atlas.html", "keep")
        return original(*args)

    monkeypatch.setattr(workspace, "_page", inject)
    assert main(["workspace", "--root", str(checkout.path)]) == 2
    assert "unrecognized" in capsys.readouterr().err
    assert (checkout.path / "data/atlas.html").read_text() == "keep"


def test_repair_fts_after_checksum_damage(checkout, capsys):
    from scripts.atlas import focus_index

    focus_index.build(checkout.path)
    dest = checkout.path / "data/atlas-focus.bin"
    dest.write_bytes(dest.read_bytes()[:-10])
    assert ask(checkout, capsys, "doctor", exit_code=1)["focus"]["status"] == "unavailable"
    assert ask(checkout, capsys, "doctor", "--repair")["focus"]["status"] == "current"
    assert ask(checkout, capsys, "focus", "App")["engine"] == "fts"
