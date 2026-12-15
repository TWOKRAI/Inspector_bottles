import json
import os
import sys
import tomllib
from hashlib import sha256
from pathlib import Path

import pytest

from scripts import build_developer_tools_pilot as builder

COMMIT = "a" * 40


@pytest.fixture
def sources():
    paths = (*builder.SOURCE_PATHS[1:], *builder.CANDIDATE_FILES, *builder.CANDIDATE_ASSETS)
    return {
        **dict.fromkeys(paths, b"# source\n"),
        "scripts/atlas/__main__.py": b'store.connect(root / "data" / "atlas.sqlite")\n',
        "scripts/atlas/store.py": b"import itertools\n",
        "scripts/atlas/passport.py": b'store.connect(root / "data" / "atlas.sqlite")\n',
        "scripts/plans_ledger.py": b"module_path = plans_dir.parent.joinpath(*_PARSER_REL)\n",
        "scripts/plans_progress/plans_progress.py": b"REPO_ROOT = Path(__file__).resolve().parents[2]\n",
    }


def test_snapshot_replay_uses_frozen_sources_and_checks_hashes(tmp_path, monkeypatch, sources):
    repo = tmp_path / "checkout"
    monkeypatch.setattr(builder, "REPOSITORY", repo)
    test = "scripts/atlas/tests/test_unrelated.py"
    for path, data in {**sources, test: b"ignored"}.items():
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    listing = "\0".join([*sources, test, ""]).encode("utf-8")
    monkeypatch.setattr(
        builder, "_candidate_git", lambda command, *_: COMMIT.encode() if command == "rev-parse" else listing
    )

    manifest_path = tmp_path / "snapshot" / "source.json"
    builder.freeze_candidate(manifest_path)
    (repo / "scripts/developer_tools_context.py").write_text("# changed", encoding="utf-8")
    replayed, manifest = builder._candidate_from_manifest(manifest_path)
    assert replayed == sources
    assert manifest["commit"] == COMMIT
    assert manifest["source"] == "local-snapshot"
    assert manifest["files"]["scripts/developer_tools_context.py"] == sha256(b"# source\n").hexdigest()

    (manifest_path.parent / "sources/scripts/developer_tools_context.py").write_bytes(b"# changed again")
    with pytest.raises(ValueError, match="Manifest verification failed: scripts/developer_tools_context.py"):
        builder._candidate_from_manifest(manifest_path)


def test_snapshot_rejects_path_outside_package(tmp_path):
    manifest = tmp_path / "source.json"
    manifest.write_text(
        json.dumps({"source": "local-snapshot", "commit": COMMIT, "files": {"scripts/atlas/../../other.py": ""}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="outside the candidate package sources"):
        builder._candidate_from_manifest(manifest)


def test_git_mode_reads_commit_blobs_and_checks_builder(monkeypatch, sources):
    def git(command, *args):
        if command == "rev-parse":
            assert args == ("--verify", COMMIT + "^{commit}")
            return COMMIT.encode()
        if command == "ls-tree":
            return "\0".join([*sources, ""]).encode()
        assert command == "cat-file" and args[0] == "blob"
        commit, path = args[1].split(":", 1)
        assert commit == COMMIT
        if path == "scripts/build_developer_tools_pilot.py":
            return Path(builder.__file__).read_bytes()
        return sources[path]

    monkeypatch.setattr(builder, "_candidate_git", git)
    files, manifest = builder._candidate_from_git(COMMIT)
    assert files == sources
    assert manifest["source"] == "git"
    with pytest.raises(ValueError, match="full lowercase Git commit SHA"):
        builder._candidate_from_git("HEAD")


def test_candidate_stage_embeds_provenance_and_isolates_cache(tmp_path, sources):
    manifest = builder._source_manifest(sources, "local-snapshot", COMMIT)
    builder._stage_candidate(tmp_path, sources, manifest)
    package = tmp_path / "src/klubok"
    provenance = (package / "_source.json").read_bytes()
    project = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == "0.0.3"
    assert project["scripts"]["klubok-runtime"] == "klubok.developer_tools_runtime:main"
    assert project["scripts"]["code-stats-specification"] == "klubok.code_stats:specification_main"
    assert (package / "atlas/workspace.js").is_file()
    assert json.loads(provenance) == manifest
    assert sha256(provenance).hexdigest() in (package / "atlas/store.py").read_text(encoding="utf-8")
    assert 'version = "0.0.2"' in builder.MANIFEST


def test_candidate_rejects_cache_inside_the_target(tmp_path, monkeypatch):
    root = tmp_path / "target"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("KLUBOK_CACHE_DIR", ".cache")
    staged = builder._pilot_source("atlas/store.py", "import itertools\n", candidate="abc")
    namespace = {"os": os, "sys": sys, "Path": Path}
    exec(staged, namespace)
    with pytest.raises(ValueError, match="cache must be outside the target"):
        namespace["project_cache_path"](root)
    assert not (root / ".cache").exists()
    monkeypatch.setenv("KLUBOK_CACHE_DIR", str(tmp_path / "outside"))
    assert namespace["project_cache_path"](root).is_relative_to(tmp_path / "outside/0.0.3/abc")
