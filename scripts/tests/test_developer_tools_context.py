"""Compare the agent context adapter with the installed, pinned pilot on temporary repositories."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

_ADAPTER = Path(__file__).resolve().parents[1] / "developer_tools_context.py"
_TARGET = "common.py::Item"


@pytest.fixture
def pilot(tmp_path: Path) -> Callable[..., dict | list]:
    raw = os.environ.get("KLUBOK_PYTHON")
    if not raw:
        pytest.skip("set KLUBOK_PYTHON to the installed Developer Tools pilot interpreter")
    interpreter = Path(raw).resolve(strict=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    env = {**os.environ, "KLUBOK_CACHE_DIR": str(tmp_path / "cache"), "GIT_OPTIONAL_LOCKS": "0"}
    env.pop("PYTHONPATH", None)

    def run(*args: str | Path, code: int = 0) -> dict | list:
        result = subprocess.run(
            [interpreter, "-I", "-B", "-X", "utf8", *args],
            cwd=outside,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        assert result.returncode == code, (result.args, result.stdout, result.stderr)
        return json.loads(result.stdout)

    return run


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", root, *args], capture_output=True, encoding="utf-8", timeout=30, check=True
    ).stdout.strip()


def _plan(path: Path, title: str, status: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Shared\n\n## Execution order\n\n- Task 1.1: {title} [{status}]\n", encoding="utf-8")


def _code(path: Path, side: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'"""{side} file."""\n\nclass Item:\n    """{side} item."""\n', encoding="utf-8")


def _repo(root: Path, side: str, *, nested: bool = False) -> str:
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _code(root / "common.py", side)
    _plan(root / "plans/shared.md", f"{side} task", "PENDING")
    if nested:
        _code(root / "sub/common.py", "Nested")
        _plan(root / "sub/plans/shared.md", "Nested task", "PENDING")
    _git(root, "add", ".")
    _git(
        root,
        "-c",
        "user.name=Atlas test",
        "-c",
        "user.email=atlas@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        f"core.hooksPath={root / '.no-hooks'}",
        "commit",
        "-qm",
        "fixture",
    )
    return _git(root, "rev-parse", "HEAD")


def _artifacts(root: Path) -> dict[Path, tuple[bytes, int]]:
    files = [path for path in root.rglob("*") if path.is_file() and ".git" not in path.relative_to(root).parts]
    files.append(root / ".git/index")
    return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}


def _envelope(response: dict, root: Path, sha: str, source: str, project: str = ".") -> None:
    assert Path(response["root"]) == root.resolve()
    assert response["project"] == project
    assert response["version"] == "0.0.2"
    assert response["source"] == source
    assert response["sha"] == (sha if source == "git" else None)
    if source == "worktree":
        assert response["head"] == sha
    assert response["import_roots"] == ([project] if source == "git" else [])
    assert isinstance(response["gaps"], list)


def test_context_matches_pilot_addresses_in_same_named_projects(tmp_path: Path, pilot) -> None:
    root = tmp_path / "left/lib"
    other = tmp_path / "right/lib"
    sha, other_sha = _repo(root, "Left"), _repo(other, "Right")
    assert sha != other_sha
    before = _artifacts(root), _artifacts(other)
    args = [_ADAPTER, "--root", root, "--project", "."]

    for candidate, revision, label in ((root, sha, "Left"), (other, other_sha, "Right")):
        assert not (candidate / "modules.yaml").exists()
        record = pilot(_ADAPTER, "--root", candidate, "--project", ".", "--symbol", _TARGET)
        _envelope(record, candidate, revision, "git")
        [direct] = pilot(
            "-m", "klubok.atlas", "ref", _TARGET, "--root", candidate, "--ref", revision, "--format", "json"
        )
        fields = ("id", "kind", "path", "line")
        assert {k: record["answer"][k] for k in fields} == {k: direct[k] for k in fields}
        assert record["answer"]["purpose"] == direct["purpose"]["text"] == f"{label} item."

        task = pilot(_ADAPTER, "--root", candidate, "--project", ".", "--task", "shared#1.1")
        _envelope(task, candidate, revision, "worktree")
        [plan] = pilot("-m", "klubok.plans_progress.plans_progress", "--root", candidate, "--json")
        [entry] = plan["tasks"]
        expected = {
            **{k: entry[k] for k in ("id", "status", "title")},
            "kind": "task",
            "path": plan["path"],
            "anchor": plan["anchor"],
        }
        assert {k: task["answer"][k] for k in expected} == expected
        assert task["answer"]["title"] == f"{label} task"

    file_answer = pilot(*args, "--file", "common.py")
    _envelope(file_answer, root, sha, "git")
    [file_record] = pilot("-m", "klubok.atlas", "map", "common.py", "--root", root, "--ref", sha, "--format", "json")
    expected_file = {
        **{k: file_record[k] for k in ("id", "kind", "path", "line")},
        "purpose": file_record["purpose"]["text"],
    }
    assert {k: file_answer["answer"][k] for k in expected_file} == expected_file
    for query in (("--symbol", "common.py::Missing"), ("--symbol", _TARGET, "--ref", other_sha)):
        assert pilot(*args, *query, code=2)["error"]
    assert (_artifacts(root), _artifacts(other)) == before


def test_context_keeps_worktree_plans_separate_and_bounds_nested_project(tmp_path: Path, pilot) -> None:
    root = tmp_path / "root"
    sha = _repo(root, "Outer", nested=True)
    args = [_ADAPTER, "--root", root, "--project", "sub"]

    initial = pilot(*args, "--task", "shared#1.1")
    _envelope(initial, root, sha, "worktree", "sub")
    assert initial["answer"]["path"] == "sub/plans/shared.md"
    assert initial["answer"]["title"] == "Nested task"
    assert initial["answer"]["status"] == "pending"
    _plan(root / "sub/plans/shared.md", "Edited only on disk", "DONE")
    before = _artifacts(root)

    changed = pilot(*args, "--task", "shared#1.1")
    _envelope(changed, root, sha, "worktree", "sub")
    assert changed["answer"] == {**initial["answer"], "title": "Edited only on disk", "status": "done"}
    record = pilot(*args, "--symbol", _TARGET)
    _envelope(record, root, sha, "git", "sub")
    expected_nested = {
        "id": "sub/common.py::Item",
        "kind": "class",
        "path": "sub/common.py",
        "line": 3,
        "purpose": "Nested item.",
    }
    assert {k: record["answer"][k] for k in expected_nested} == expected_nested
    assert pilot(*args, "--file", "../common.py", code=2)["error"]
    outside = tmp_path / "foreign.py"
    _code(outside, "Foreign")
    assert pilot(*args, "--file", outside, code=2)["error"]
    assert pilot(_ADAPTER, "--root", root, "--project", "../outside", "--file", "common.py", code=2)["error"]
    assert _artifacts(root) == before


def _commit(root, message):
    _git(root, "add", ".")
    _git(
        root,
        "-c",
        "user.name=Atlas test",
        "-c",
        "user.email=atlas@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        f"core.hooksPath={root / '.no-hooks'}",
        "commit",
        "-qm",
        message,
    )


def test_paged_imports_and_observations(tmp_path, pilot):
    root = tmp_path / "main"
    old = _repo(root, "Initial")
    for name in ("first", "second"):
        (root / f"{name}.py").write_text("from common import Item\n", encoding="utf-8")
    _commit(root, "two consumers")
    args = [_ADAPTER, "--root", root, "--symbol", _TARGET, "--section", "used-by", "--limit", "1"]
    page = pilot(*args)
    uses = page["answer"]["used_by"]
    assert uses["total"] == 2 and len(uses["items"]) == 1
    cursor = uses["next_cursor"]
    following = pilot(*args, "--cursor", cursor)["answer"]["used_by"]
    assert following["next_cursor"] is None
    assert {row["path"] for row in uses["items"] + following["items"]} == {"first.py", "second.py"}
    assert pilot(*args, "--cursor", cursor, "--ref", old, code=2)["error"]
    assert pilot(*args, "--cursor", cursor, "--limit", "2", code=2)["error"]
    hint = tmp_path / "hint.json"
    assert pilot(*args, "--hint", hint)["mcp"]["status"] == "unavailable"
    hit = dict(
        tool="Graphify",
        root=page["root"],
        project=".",
        sha=page["sha"],
        kind="code",
        label="EXTRACTED",
        id=_TARGET,
        path="common.py",
        line=3,
    )
    for patch, status in [
        ({}, "address_matched"),
        ({"sha": old}, "stale"),
        ({"project": "other"}, "conflict"),
        ({"label": "INFERRED"}, "unverified"),
    ]:
        hint.write_text(json.dumps({**hit, **patch}))
        observed = pilot(*args, "--hint", hint)
        mcp = observed.pop("mcp")
        assert mcp["status"] == status
        assert {**observed, "mcp": page["mcp"]} == page
        if status != "address_matched":
            assert mcp["fallback"]["object"] == page["sha"] + ":common.py"


def test_ambiguous_module_and_rejected_alternates(tmp_path, pilot):
    from scripts.developer_tools_context import _env

    root = tmp_path / "main"
    _repo(root, "Main")
    for path in ("src/demo.py", "extra/demo.py"):
        _code(root / path, "Demo")
    (root / "consumer.py").write_text("from demo import Item\n", encoding="utf-8")
    _commit(root, "duplicates")
    args = [_ADAPTER, "--root", root]
    result = pilot(
        *args, "--symbol", "src/demo.py::Item", "--import-root", "src", "--import-root", "extra", "--section", "used-by"
    )
    assert result["answer"]["import_ambiguities"] == {"demo": ["extra/demo.py", "src/demo.py"]}
    assert "ambiguous_imports" in result["gaps"]
    assert pilot(*args, "--symbol", "Item", code=2)["candidates"]
    assert pilot(*args, "--file", "common.py", "--section", "used-by", code=2)["error"]
    assert pilot(*args, "--task", "shared#1.1", "--ref", "HEAD", code=2)["error"]
    assert "GIT_ALTERNATE_OBJECT_DIRECTORIES" not in _env()
