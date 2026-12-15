import json
import sqlite3

import pytest

from scripts.atlas import focus
from scripts.atlas import focus_index
from scripts.atlas.__main__ import main
from scripts.atlas.tests.test_plan_index import _MODULES
from scripts.atlas.workspace import build_workspace


@pytest.fixture
def project(repo):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("src/service/app.py", 'class Store:\n    def save(self):\n        """Keep it."""\n        return 2\n')
    repo.write("src/service/DECISIONS.md", "# ADR-1\nStore saves twice\n")
    repo.write("src/worker/client.py", "from app import Store\nStore().save()\n")
    repo.write("src/service/test_store.py", "from app import Store\ndef test_twice():\n    assert Store().save()==2\n")
    repo.write("plans/live/plan.md", "# Plan\n\n## Порядок выполнения\n\n- Task 1.1: Store [PENDING]\n")
    repo.write("plans/live/tasks/1.1.md", "# Task 1.1\n\nFILES (complete list):\n1. src/service/app.py\n")
    repo.commit("initial")
    return repo


def query(repo, capsys, *args):
    assert main(["focus", *args, "--root", str(repo.path), "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_one_answer_with_scoped_evidence_and_read_version(project, capsys):
    build_workspace(project.path)
    result = query(project, capsys, "Store.save", "--hint", "twice")
    assert result["status"] == "located" and result["module"] == "service"
    assert result["plans"] == "matched_inputs" and result["open_links"] == 1
    rows = {r["kind"]: r for r in result["shown"]}
    assert rows["plan"]["source"] == "plans/live/tasks/1.1.md:4"
    assert "check plans/live/plan.md:5" in rows["plan"]["label"]
    assert rows["doc?"]["source"] == "src/service/DECISIONS.md:2"
    assert rows["test?"]["source"] == "src/service/test_store.py:2-3"
    assert rows["mention?"]["source"] == "src/worker/client.py:2"
    assert result["evidence"] == "worktree_static"
    assert main(["read", rows["definition"]["source"], "--root", str(project.path), "--expect", result["version"]]) == 0
    assert "Keep it" in capsys.readouterr().out
    project.write("plans/live/tasks/1.1.md", "# Dropped path\n")
    stale = query(project, capsys, "Store", "--no-refresh")
    assert stale["plans"] == "stale" and stale["open_links"] is None
    assert "plan" not in stale["counts"]
    build_workspace(project.path)
    refreshed = query(project, capsys, "Store")
    assert refreshed["plans"] == "matched_inputs" and refreshed["open_links"] == 0


def test_three_definitions_and_disambiguation(project, capsys):
    for name in ("b", "c"):
        project.write("src/worker/" + name + ".py", "class Store: pass\n")
    result = query(project, capsys, "Store")
    assert result["status"] == "ambiguous" and result["counts"] == {"candidate": 3}
    assert "version" not in result and "plans" not in result
    row = query(project, capsys, "Store", "--file", "src/worker/b.py")
    assert row["module"] == "worker" and row["shown"][0]["source"] == "src/worker/b.py:1-1"
    assert row["plans"] == "matched_inputs" and row["open_links"] == 0


def test_unindexed_path_and_ready_ranges(project, capsys):
    project.write("plans/old/phase-1.md", "# Older\n1. src/service/app.py\n")
    project.write(
        "src/service/test_store.py",
        "import pytest\nfrom app import Store\n@pytest.mark.parametrize('x',[1])\n"
        "def test_one(x):\n    assert Store().save()==2\n",
    )
    result = query(project, capsys, "Store.save", "--hint", "Keep", "--no-refresh")
    rows = {r["kind"]: r for r in result["shown"]}
    assert result["plans"] == "missing" and result["open_links"] is None
    assert rows["plan?"]["source"] == "plans/old/phase-1.md:2"
    assert rows["test?"]["source"] == "src/service/test_store.py:3-5"
    assert rows["hint?"]["source"] == "src/service/app.py:3"
    assert "plan" not in rows


def test_no_guess_and_stale_lookup(project, capsys, monkeypatch):
    assert query(project, capsys, "Deleted")["status"] == "not_found"
    project.write("src/service/broken.py", "class Store(\n")
    assert query(project, capsys, "Store")["status"] == "incomplete"
    fingerprint = iter(["old", "new"])
    monkeypatch.setattr(focus, "_fingerprint", lambda *_: next(fingerprint))
    assert main(["focus", "Store", "--root", str(project.path)]) == 2
    assert not capsys.readouterr().out


def test_bounded_output_and_invalid_targets(project, capsys):
    root = ["--root", str(project.path)]
    assert main(["focus", "Store", *root, "--budget", "512"]) == 0
    output = capsys.readouterr().out
    assert len(output.encode()) <= 512 and "definition" in output and "tests not run" in output
    for extra in [["--file", "../outside.py"], ["--budget", "40"]]:
        assert main(["focus", "Store", *root, *extra]) == 2
        assert not capsys.readouterr().out
    assert main(["--ref", "HEAD", "focus", "Store", *root]) == 2


def test_test_definition_and_broken_hint_are_different(project, capsys):
    project.write("src/worker/test_other.py", "class Store: pass\n")
    assert query(project, capsys, "Store")["status"] == "ambiguous"
    project.write("src/worker/test_other.py", "from app import Store\nunfinished(\n")
    result = query(project, capsys, "Store", "--file", "src/service/app.py")
    assert result["status"] == "located" and result["skipped_hints"] == 1


def test_unreadable_markdown_keeps_definition(project, capsys):
    (project.path / "src/service/DECISIONS.md").write_bytes(b"Store\xff")
    (project.path / "plans/live/other.md").write_bytes(b"src/service/app.py\xff")
    result = query(project, capsys, "Store")
    assert result["status"] == "located" and result["skipped_hints"] == 2
    assert "doc?" not in result["counts"]
    assert [r["source"] for r in result["shown"] if r["kind"] == "plan"] == ["plans/live/tasks/1.1.md:4"]


def test_handoff_separate_versions_and_rebuilt_index(project, capsys):
    build_workspace(project.path)
    result = query(project, capsys, "Store.save")
    rows = {r["kind"]: r for r in result["shown"]}
    plan = rows["plan"]
    assert plan["task_line"] == "- Task 1.1: Store [PENDING]"
    assert plan["check"].startswith("plans/live/plan.md:5@")
    assert rows["definition"]["read"] == rows["definition"]["source"] + "@" + result["version"]
    root = ["--root", str(project.path)]
    for address in [r["read"] for r in rows.values()] + [plan["check"]]:
        assert main(["read", address, *root]) == 0
        assert address.split("@")[-1] in capsys.readouterr().out
    test = rows["test?"]
    for address in [test["source"] + "@" + result["version"], test["source"] + "@", test["read"] + "0"]:
        assert main(["read", address, *root]) == 2
        assert not capsys.readouterr().out
    assert main(["read", test["read"], "--expect", result["version"], *root]) == 2
    assert not capsys.readouterr().out
    project.write("plans/live/plan.md", "# Plan\n\n## Порядок выполнения\n\n- Task 1.1: Store [DONE]\n")
    project.write("src/service/test_store.py", "def test_change():\n    assert True\n")
    build_workspace(project.path)
    for old in [test["read"], plan["check"]]:
        assert main(["read", old, *root]) == 2
        assert "version mismatch" in capsys.readouterr().err
    assert main(["read", rows["definition"]["read"], *root]) == 0
    capsys.readouterr()
    current = query(project, capsys, "Store.save")
    assert next(r for r in current["shown"] if r["kind"] == "history")["task_line"].endswith("[DONE]")


def test_handoff_rejects_another_checkout(project, capsys, tmp_path):
    result = query(project, capsys, "Store.save")
    clone = tmp_path / "second"
    project.git("clone", "--quiet", str(project.path), str(clone))
    for row in result["shown"]:
        assert main(["read", row["read"], "--root", str(clone)]) == 2
        assert "version mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("damage", ["files", "status"])
def test_index_disagrees_with_primary_line(project, capsys, damage):
    build_workspace(project.path)
    index = project.path / "data/atlas-plans.json"
    data = json.loads(index.read_bytes())
    item = data["links"][0]
    if damage == "files":
        item["file_lines"]["src/service/app.py"] = 1
    else:
        item["status"] = "done"
    index.write_text(json.dumps(data), "utf8")
    # Simulate an internally coherent publication from a faulty extractor.
    import hashlib

    manifest = index.with_name("atlas-manifest.json")
    metadata = json.loads(manifest.read_bytes())
    metadata["sha256"][index.name] = hashlib.sha256(index.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(metadata), "utf8")
    result = query(project, capsys, "Store")
    assert result["conflicts"] == 1 and result["open_links"] == 0
    assert "plan" not in result["counts"]
    row = next(r for r in result["shown"] if r["kind"] == "conflict")
    assert "mismatch" in row["label"]
    if damage == "status":
        assert "[PENDING]" in row["task_line"]


def build_index(project, capsys):
    assert main(["workspace", "--focus-index", "--root", str(project.path)]) == 0
    assert "fts" in capsys.readouterr().out


def compare(project, capsys, symbol):
    git = query(project, capsys, symbol, "--engine", "git")
    fast = query(project, capsys, symbol)
    assert fast.pop("engine") == "fts" and git.pop("engine") == "git"
    assert fast == git
    return fast


def test_index_handles_worktree_edits_and_reverts(project, capsys):
    project.write("src/service/app.py", "class Changed: pass\n")
    project.write("src/worker/new.py", "class Store: pass\n")
    build_index(project, capsys)
    assert compare(project, capsys, "Store")["module"] == "worker"
    project.git("restore", "src/service/app.py")
    project.write("src/worker/new.py", "class Clone: pass\n")
    project.write("plans/extra.md", "1. src/service/app.py\n")
    result = compare(project, capsys, "Store")
    assert result["module"] == "service"
    assert any(r["source"] == "plans/extra.md:1" for r in result["shown"])
    assert compare(project, capsys, "Changed")["status"] == "not_found"
    assert compare(project, capsys, "Clone")["module"] == "worker"
    project.write("src/worker/plus.py", "class Store: pass\n")
    assert compare(project, capsys, "Store")["status"] == "ambiguous"
    (project.path / "src/service/app.py").unlink()
    assert compare(project, capsys, "Store")["module"] == "worker"


def test_index_ignored_paths_case_and_underscores(project, capsys):
    project.write("src/worker/.hidden.py", "def _private_2(): pass\n")
    project.write("src/worker/twin.py", "def _PRIVATE_2(): pass\nclass Store2: pass\n")
    project.write("data/ignored.py", "def _private_2(): pass\n")
    project.write(".ignore", "src/worker/\n")
    project.write("plans/план.md", "src/worker/.hidden.py\n")
    build_index(project, capsys)
    assert compare(project, capsys, "_private_2")["module"] == "worker"
    project.write(".gitignore", "data/\nsrc/worker/.hidden.py\n")
    assert compare(project, capsys, "_private_2")["status"] == "not_found"


def test_index_missing_corrupt_foreign_and_new_head(project, capsys, tmp_path):
    assert query(project, capsys, "Store")["engine"] == "git"
    build_index(project, capsys)
    index = project.path / "data/atlas-focus.bin"
    clone = tmp_path / "copy"
    project.git("clone", "--quiet", str(project.path), str(clone))
    (clone / "data").mkdir()
    (clone / "data/atlas-focus.bin").write_bytes(index.read_bytes())
    assert main(["focus", "Store", "--root", str(clone), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["engine"] == "git"
    project.write("src/worker/new.py", "class Store: pass\n")
    project.commit("add twin")
    assert query(project, capsys, "Store")["engine"] == "git"
    index.write_bytes(b"damaged")
    assert query(project, capsys, "Store")["status"] == "ambiguous"
    assert main(["focus", "Store", "--engine", "fts", "--root", str(project.path)]) == 2
    assert not capsys.readouterr().out


def test_index_query_failure_falls_back_to_git(project, capsys, monkeypatch):
    build_index(project, capsys)

    def broken(*args):
        raise sqlite3.OperationalError("match unavailable")

    monkeypatch.setattr(focus_index.Lookup, "plans", broken)
    result = query(project, capsys, "Store")
    assert result["engine"] == "git" and result["status"] == "located"
    assert main(["focus", "Store", "--engine", "fts", "--root", str(project.path)]) == 2
    assert not capsys.readouterr().out


def test_tracked_archive_and_ignored_untracked_are_distinct(project, capsys):
    project.write("src/worker/_archive/first.py", "class Store: pass\n")
    project.commit("tracked archive")
    project.write(".gitignore", "data/\n_archive/\n")
    project.write("src/worker/_archive/second.py", "class Store: pass\n")
    build_index(project, capsys)
    assert compare(project, capsys, "Store")["counts"]["candidate"] == 2


def test_index_path_membership_and_atomic_failure(project, capsys, monkeypatch):
    project.git("rm", "--cached", "src/service/app.py")
    project.write(".gitignore", "data/\nsrc/service/app.py\n")
    build_index(project, capsys)
    assert compare(project, capsys, "Store")["status"] == "not_found"
    project.write(".gitignore", "data/\n")
    assert compare(project, capsys, "Store")["status"] == "located"
    index = project.path / "data/atlas-focus.bin"
    before = set(index.parent.iterdir())
    initial = index.read_bytes()

    def busy(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(type(index), "replace", busy)
    assert main(["workspace", "--focus-index", "--root", str(project.path)]) == 2
    assert set(index.parent.iterdir()) == before and index.read_bytes() == initial


def test_index_candidates_are_restricted_to_live_git_inputs(project, capsys, monkeypatch):
    build_index(project, capsys)
    original = focus_index._raw
    reads = set()

    def checked(root, path):
        reads.add(path)
        return original(root, path)

    monkeypatch.setattr(focus_index, "_raw", checked)
    project.git("rm", "--cached", "src/service/app.py")
    project.write(".gitignore", "data/\nsrc/service/app.py\n")
    result = query(project, capsys, "Store", "--engine", "fts")
    assert result["status"] == "not_found"
    assert "src/service/app.py" not in reads


def test_index_refuses_to_replace_unrelated_file(project, capsys):
    project.write("data/atlas-focus.bin", "keep")
    assert main(["workspace", "--focus-index", "--root", str(project.path)]) == 2
    assert "unrecognized" in capsys.readouterr().err
    assert (project.path / "data/atlas-focus.bin").read_text("utf8") == "keep"


def test_index_restores_sparse_file_on_same_head(project, capsys):
    rel = "src/service/app.py"
    original = (project.path / rel).read_bytes()
    project.git("update-index", "--skip-worktree", rel)
    (project.path / rel).unlink()
    build_index(project, capsys)
    project.git("update-index", "--no-skip-worktree", rel)
    (project.path / rel).write_bytes(original)
    assert compare(project, capsys, "Store")["status"] == "located"


def test_present_skip_worktree_file_uses_disk_for_both_engines(project, capsys):
    build_index(project, capsys)
    rel = "src/service/app.py"
    project.git("update-index", "--skip-worktree", rel)
    project.write(rel, "class Replacement: pass\n")
    assert compare(project, capsys, "Replacement")["status"] == "located"
    assert compare(project, capsys, "Store")["status"] == "not_found"
