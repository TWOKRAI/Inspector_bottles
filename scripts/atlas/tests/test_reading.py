import json

import pytest

from scripts.atlas import reading
from scripts.atlas.__main__ import main


@pytest.fixture
def checkout(repo):
    repo.write(".gitignore", "excluded/\n")
    repo.write("src/readme.md", "контракт\n")
    repo.write("readme.md", "root\n")
    repo.commit("initial")
    repo.write("excluded/no.py", "secret = 42\n")
    repo.write(
        "src/a.py",
        "raise RuntimeError('never run')\n"
        "class A:\n"
        "    def save(self, ok):\n"
        "        if ok:\n"
        "            return 1\n"
        "        return 2\n"
        "    async def load(self):\n"
        "        return None\n"
        "class B:\n"
        "    def save(self): pass\n",
    )
    return repo


def invoke(repo, capsys, target, *args, status=0):
    assert main(["read", target, "--root", str(repo.path), *args]) == status
    result = capsys.readouterr()
    assert not (result.err if status == 0 else result.out)
    return result.out if status == 0 else result.err


def test_untracked_symbol_owner_and_neighbors(checkout, capsys):
    doc = json.loads(invoke(checkout, capsys, "src/a.py:A.save", "--format", "json"))
    assert doc["source"] == "src/a.py:3-6"
    assert doc["owner"] == "A.save" and doc["evidence"] == "worktree_static"
    assert doc["head"] == checkout.head and doc["syntax"] == "python"
    assert doc["previous"] is None and doc["next"] is None
    assert "A.load" in invoke(checkout, capsys, "src/a.py:load", "--expect", doc["version"])
    line = json.loads(invoke(checkout, capsys, "src/a.py:5", "--around", "0", "--format", "json"))
    assert line["guards"] == [4] and line["previous"] == 4 and line["next"] == 6
    assert line["lines"] == ["            return 1"]


def test_ambiguous_names_and_literal_do_not_choose_a_file_location(checkout, capsys):
    doc = json.loads(invoke(checkout, capsys, "src/a.py:save", "--format", "json"))
    assert doc["status"] == "ambiguous" and doc["candidates"] == [3, 10] and "lines" not in doc
    assert "ambiguous (3)" in invoke(checkout, capsys, "src/a.py", "--find", "return")
    assert "not_found_in_file" in invoke(checkout, capsys, "src/a.py", "--find", ".*")
    assert "контракт" in invoke(checkout, capsys, "src/readme.md", "--find", "контракт")


def test_stale_path_head_and_worktree_changes(checkout, capsys):
    stamp = json.loads(invoke(checkout, capsys, "src/a.py:3", "--format", "json"))["version"]
    for path in ["src/readme.md:1", "src/a.py:3"]:
        if path.endswith(":3"):
            checkout.write("src/a.py", "# changed\n# bodies\n# here\n")
        assert "version mismatch" in invoke(checkout, capsys, path, "--expect", stamp, status=2)
    stamp = json.loads(invoke(checkout, capsys, "src/a.py:3", "--format", "json"))["version"]
    checkout.commit("save")
    assert "version mismatch" in invoke(checkout, capsys, "src/a.py:3", "--expect", stamp, status=2)


def test_partial_python_and_control_chars(checkout, capsys):
    checkout.write("src/wip.py", "def unfinished(\n# prefix\x1b[2J\u202e\n")
    row = invoke(checkout, capsys, "src/wip.py:2")
    assert "AST unavailable" in row and "\x1b" not in row and "\u202e" not in row
    assert "prefix" in invoke(checkout, capsys, "src/wip.py", "--find", "prefix")
    assert "AST unavailable" in invoke(checkout, capsys, "src/wip.py:unfinished", status=2)


@pytest.mark.parametrize("target", ["../readme.md:1", "excluded/no.py:1", "src/a.py:0", "src/a.py:11", ".git/config:1"])
def test_invalid_or_excluded_location(checkout, capsys, target):
    assert "secret" not in invoke(checkout, capsys, target, status=2)


def test_explicit_root_and_revision(checkout, capsys):
    assert main(["read", "readme.md:1", "--root", str(checkout.path / "src")]) == 2
    assert not capsys.readouterr().out
    assert main(["--ref", "HEAD", "read", "src/a.py:1", "--root", str(checkout.path)]) == 2
    assert not capsys.readouterr().out


def test_long_unicode_budget_and_truncation(checkout, capsys):
    checkout.write("src/text.md", ("ы" * 100 + "\n") * 11)
    text = invoke(checkout, capsys, "src/text.md:6", "--budget", "600")
    assert len(text.encode()) <= 600 and "6>" in text and "more" in text
    assert "budget" in invoke(checkout, capsys, "src/text.md:6", "--budget", "256", status=2)


def test_source_changed_during_read(checkout, capsys, monkeypatch):
    locate = reading._locate

    def change(*args):
        checkout.write("src/readme.md", "new\n")
        return locate(*args)

    monkeypatch.setattr(reading, "_locate", change)
    assert "changed during lookup" in invoke(checkout, capsys, "src/readme.md:1", status=2)


def test_range_round_trip_cross_method_and_budget(checkout, capsys):
    point = json.loads(invoke(checkout, capsys, "src/a.py:A.save", "--format", "json"))
    row = json.loads(invoke(checkout, capsys, point["source"], "--format", "json", "--expect", point["version"]))
    assert row["lines"] == point["lines"] and row["owner"] is None
    text = invoke(checkout, capsys, "src/a.py:6-8")
    assert "6| " in text and "8| " in text and "7| " in text and "9| " not in text
    for location in ("0-3", "6-4", "1-12"):
        invoke(checkout, capsys, "src/a.py:" + location, status=2)
    invoke(checkout, capsys, "src/a.py:6-8", "--around", "0", status=2)
    assert "exceeds" in invoke(checkout, capsys, "src/a.py:1-10", "--format", "json", "--budget", "256", status=2)
