"""Opt-in acceptance of the pinned Developer Tools wheel, outside its source tree."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import pytest

from scripts import build_developer_tools_pilot as pilot
from scripts.atlas.tests.conftest import RepoFactory

pytestmark = pytest.mark.skipif(os.getenv("ATLAS_PILOT_MATRIX") != "1", reason="requires uv and platform workspace")

# The tool source revision and the revision inspected are independent.
_TARGETS = (
    (
        "Inspector",
        "819e23d025f284dea7e95192fdfaae348c3f3e4d",
        "multiprocess_framework/modules/app_module/builder.py::SystemBuilder",
        294,
        ".",
    ),
    (
        "Specifications",
        "3fe73cf276d962f42288473254d9a605b07b0064",
        "src/specs/application/workspace_service.py::LocalFolderBackend",
        82,
        "src",
    ),
    ("SVN", "8175a8bede1d1123b67131933969f9fbf2f46c73", "svnhelper/shell/spec.py::ColumnSpec", 23, "."),
)


def _inventory(root: Path) -> dict:
    """Compare file metadata including ignored caches, without reading user data or following links."""
    result = {}
    pending = [str(root)]
    while pending:
        directory = pending.pop()
        rows = []
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name == ".git":
                    continue
                stat = entry.stat(follow_symlinks=False)
                rows.append((entry.name, stat.st_size, stat.st_mtime_ns))
                if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                    pending.append(entry.path)
        result[directory] = sha256(repr(sorted(rows)).encode("utf-8")).digest()
    index = root / ".git/index"
    if index.is_file():
        result["index"] = sha256(index.read_bytes()).hexdigest()
    return result


def _read(python: Path, cache: Path, root: Path, sha: str, target: str, imports: str = ".", *, missing=False) -> dict:
    mode = "ref" if "::" in target else "map"
    cmd = [
        python,
        "-I",
        "-B",
        "-X",
        "utf8",
        "-m",
        "klubok.atlas",
        mode,
        target,
        "--root",
        root,
        "--ref",
        sha,
        "--format",
        "json",
        "--import-root",
        imports,
    ]
    if mode == "ref":
        cmd.extend(["--all", "used_by"])
    proc = subprocess.run(cmd, env={**os.environ, "KLUBOK_CACHE_DIR": str(cache)}, capture_output=True, timeout=120)
    if missing:
        assert proc.returncode == 2 and proc.stderr and proc.stdout.strip() in (b"", b"[]")
        return {}
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    (record,) = json.loads(proc.stdout)
    assert record["sha"] == sha and record["path"] == target.partition("::")[0]
    if mode == "ref":
        assert record["id"] == target
    return record


def _install(directory: Path) -> Path:
    started = perf_counter()
    pilot.build_and_install(directory)
    python = directory / "venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    print(f"{pilot.VERSION} {directory.name} build+install {perf_counter() - started:.3f}s")
    return python


def test_portable_profiles(tmp_path: Path, repo_factory: RepoFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setenv("GIT_OPTIONAL_LOCKS", "0")
    # git diff may otherwise refresh the stat cache even with optional locks disabled.
    slot = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", str(slot + 1))
    monkeypatch.setenv(f"GIT_CONFIG_KEY_{slot}", "diff.autoRefreshIndex")
    monkeypatch.setenv(f"GIT_CONFIG_VALUE_{slot}", "false")
    workspace = json.loads((pilot.REPOSITORY / "platform.code-workspace").read_text(encoding="utf-8"))
    roots = {f["name"]: (pilot.REPOSITORY / f["path"]).resolve(strict=True) for f in workspace["folders"]}
    assert len(set(roots.values())) == len(roots)
    assert all(not tmp_path.is_relative_to(root) for root in roots.values())
    first, second = tmp_path / "stable", tmp_path / "candidate"
    stable = _install(first)
    candidate = _install(second)
    assert next(first.glob("*.whl")).read_bytes() == next(second.glob("*.whl")).read_bytes()
    cache = tmp_path / "cache"

    target = "common.py::Item"
    left, right = (repo_factory.create(f"{side}/lib") for side in ("left", "right"))
    left.write("common.py", 'class Item:\n    """Left."""\n')
    right.write("common.py", 'class Item:\n    """Right."""\n')
    old, other = left.commit("one"), right.commit("two")
    before = _inventory(right.path)
    original = _read(stable, cache, left.path, old, target)
    assert original["purpose"]["text"] == "Left."
    assert _read(candidate, cache, right.path, other, target)["purpose"]["text"] == "Right."
    assert len(list(cache.glob("*/atlas.sqlite"))) == 2
    left.write("common.py", 'class Item:\n    """Changed."""\n')
    dirty = _inventory(left.path)
    assert _read(candidate, cache, left.path, old, target)["status"]["stale"] == ["common.py"]
    assert _inventory(left.path) == dirty
    updated = left.commit("change")
    assert _read(candidate, cache, left.path, updated, target)["purpose"]["text"] == "Changed."
    assert _read(candidate, cache, left.path, old, target)["status"]["stale"] is None
    _read(candidate, cache, left.path, other, target, missing=True)
    left.git("switch", "--detach", old)
    assert _read(candidate, cache, left.path, old, target) == original
    assert _inventory(right.path) == before

    # Fail after wheel creation, before switching away from the working installation.
    run_uv = pilot._uv

    def interrupt(*args, cwd):
        if args[:2] == ("pip", "install"):
            raise InterruptedError("install")
        run_uv(*args, cwd=cwd)

    with monkeypatch.context() as patch:
        patch.setattr(pilot, "_uv", interrupt)
        with pytest.raises(InterruptedError, match="install"):
            pilot.build_and_install(tmp_path / "interrupted")
    assert _read(stable, cache, left.path, old, target) == original

    for name, sha, symbol, line, imports in _TARGETS:
        root = roots[name]
        assert (root / ".git").exists()
        before = _inventory(root)
        path, _, cls = symbol.partition("::")
        source = subprocess.check_output(["git", "-C", root, "show", f"{sha}:{path}"])
        assert source.splitlines()[line - 1].startswith(f"class {cls}".encode())
        start = perf_counter()
        cold = _read(stable, cache, root, sha, symbol, imports)
        elapsed = perf_counter() - start
        start = perf_counter()
        warm = _read(candidate, cache, root, sha, symbol, imports)
        repeat = perf_counter() - start
        assert warm == cold and cold["line"] == line
        if name == "Specifications":
            assert any(
                row["where"] == "src/specs/gui/app.py:108" and row["how"] == "import"
                for row in cold["links"]["used_by"]
            )
        if name == "Inspector":
            assert _read(candidate, cache, root, sha, path)["kind"] == "file"
        if name == "SVN":
            plans = subprocess.run(
                [
                    candidate,
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    "-m",
                    "klubok.plans_progress.plans_progress",
                    "--check",
                    "--root",
                    root,
                ],
                capture_output=True,
                encoding="utf-8",
                timeout=60,
            )
            assert plans.returncode == 2 and "нет каталога plans/" in plans.stderr
        after = _inventory(root)
        changes = [p for p in before.keys() | after.keys() if before.get(p) != after.get(p)]
        assert not changes, changes[:10]
        print(f"{name} {sha[:9]} {imports} {cls}:{line} {elapsed:.3f}/{repeat:.3f}s")
    assert len(list(cache.glob("*/atlas.sqlite"))) == 5
