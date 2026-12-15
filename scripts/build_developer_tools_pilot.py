"""Build and install the Developer Tools pilot or a pinned delivery candidate."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

REPOSITORY = Path(__file__).resolve().parents[1]
SOURCE_REF = "1393a608599aef95598d76a2ed794fb7c49f5ec7"
VERSION = "0.0.2"
CANDIDATE_VERSION = "0.0.3"
SOURCE_PATHS = (
    "scripts/atlas",
    "scripts/plans_ledger.py",
    "scripts/plans_progress/plans_progress.py",
    "scripts/s2_gate.py",
    "scripts/validate_commit/__init__.py",
    "scripts/validate_commit/validate_commit.py",
)
CANDIDATE_FILES = (
    "scripts/developer_tools_context.py",
    "scripts/developer_tools_runtime.py",
    "scripts/code_stats/code_stats.py",
)
CANDIDATE_SCRIPTS = """\
klubok-context = "klubok.developer_tools_context:main"
klubok-runtime = "klubok.developer_tools_runtime:main"
code-stats = "klubok.code_stats:installed_main"
code-stats-specification = "klubok.code_stats:specification_main"
"""
CANDIDATE_ASSETS = ("scripts/atlas/workspace.css", "scripts/atlas/workspace.js")

MANIFEST = f"""[build-system]
requires = ["hatchling==1.33.0"]
build-backend = "hatchling.build"

[project]
name = "innotech-klubok-trial"
version = "{VERSION}"
requires-python = ">=3.12"
dependencies = ["PyYAML==6.0.4"]

[project.scripts]
klubok-atlas = "klubok.atlas.__main__:main"
klubok-plans = "klubok.plans_progress.plans_progress:main"
klubok-ledger = "klubok.plans_ledger:main"

[tool.hatch.build.targets.wheel]
packages = ["src/klubok"]
"""

PILOT_CACHE = """

def project_cache_path(project_root: Path) -> Path:
    directory = Path(os.getenv("KLUBOK_CACHE_DIR") or Path(sys.prefix) / "cache").expanduser().resolve()
    identity = os.path.normcase(str(project_root.resolve())).encode("utf-8")
    return directory / sha256(identity).hexdigest() / "atlas.sqlite"
"""


def _git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(REPOSITORY), *args], encoding="utf-8")


def _replace(source: str, old: str, new: str) -> str:
    if source.count(old) != 1:
        raise ValueError(f"Packaging expected one occurrence of {old!r}")
    return source.replace(old, new)


def _pilot_source(path: str, source: str, *, candidate: str | None = None) -> str:
    source = re.sub(r"(?m)^([ \t]*from )scripts(?=[. ])", r"\1klubok", source)
    if path in ("atlas/passport.py", "atlas/__main__.py"):
        return _replace(
            source, 'store.connect(root / "data" / "atlas.sqlite")', "store.connect(store.project_cache_path(root))"
        )
    if path == "atlas/store.py":
        cache = PILOT_CACHE
        if candidate is not None:
            cache = _replace(
                cache,
                'return directory / sha256(identity).hexdigest() / "atlas.sqlite"',
                f'path = (directory / "{CANDIDATE_VERSION}" / "{candidate}"'
                ' / sha256(identity).hexdigest() / "atlas.sqlite").resolve()\n'
                "    if path.is_relative_to(project_root.resolve()):\n"
                '        raise ValueError("Atlas cache must be outside the target project")\n'
                "    return path",
            )
        return _replace(source, "import itertools", "from hashlib import sha256\nimport itertools") + cache
    if path == "plans_ledger.py":
        return _replace(
            source,
            "module_path = plans_dir.parent.joinpath(*_PARSER_REL)",
            'module_path = Path(__file__).resolve().with_name("plans_progress") / "plans_progress.py"',
        )
    if path == "plans_progress/plans_progress.py":
        return _replace(source, "REPO_ROOT = Path(__file__).resolve().parents[2]", "REPO_ROOT = Path.cwd()")
    return source


def _stage(build: Path) -> None:
    package = build / "src" / "klubok"
    files = _git("ls-tree", "-r", "--name-only", SOURCE_REF, "--", *SOURCE_PATHS).splitlines()
    for path in files:
        if not path.endswith(".py") or "/tests/" in path:
            continue
        relative = path.removeprefix("scripts/")
        destination = package / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            _pilot_source(relative, _git("show", f"{SOURCE_REF}:{path}")), encoding="utf-8", newline="\n"
        )
    for namespace in (package, package / "plans_progress"):
        (namespace / "__init__.py").touch()
    (build / "pyproject.toml").write_text(MANIFEST, encoding="utf-8", newline="\n")


def _candidate_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (
        path == PurePosixPath(*parts).as_posix()
        and all(part not in (".", "..") and re.fullmatch(r"[a-zA-Z0-9_.-]+", part) for part in parts)
        and (
            path in (*SOURCE_PATHS[1:], *CANDIDATE_FILES, *CANDIDATE_ASSETS)
            or (parts[:2] == ("scripts", "atlas") and "tests" not in parts and path.endswith(".py"))
        )
    )


def _candidate_git(*args: str) -> bytes:
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        env.pop(key, None)
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return subprocess.check_output(["git", "-C", str(REPOSITORY), *args], env=env)


def _commit(value: str) -> str:
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value):
        raise ValueError("Provide a full lowercase Git commit SHA")
    return value


def _source_manifest(files: dict[str, bytes], kind: str, commit: str) -> dict:
    required = (*SOURCE_PATHS[1:], *CANDIDATE_FILES, *CANDIDATE_ASSETS, "scripts/atlas/__main__.py")
    missing = sorted(set(required) - files.keys())
    if missing:
        raise ValueError(f"Candidate source missing {', '.join(missing)}")
    return {
        "version": CANDIDATE_VERSION,
        "source": kind,
        "commit": _commit(commit),
        "builder_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "files": {path: sha256(content).hexdigest() for path, content in sorted(files.items())},
    }


def _manifest_bytes(manifest: dict) -> bytes:
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")


def freeze_candidate(manifest: Path) -> None:
    """Keep the original source bytes with their checksums beside the manifest."""
    manifest = manifest.resolve()
    source = manifest.parent / "sources"
    if manifest.exists() or source.exists():
        raise ValueError("Choose a directory without a previous manifest or sources")
    head = _candidate_git("rev-parse", "HEAD").decode("ascii").strip()
    paths = (
        _candidate_git(
            "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *SOURCE_PATHS, *CANDIDATE_FILES
        )
        .decode("utf-8")
        .split("\0")
    )
    files = {
        path: (REPOSITORY / path).read_bytes()
        for path in sorted(set(paths))
        if _candidate_path(path) and (REPOSITORY / path).is_file()
    }
    if _candidate_git("rev-parse", "HEAD").decode("ascii").strip() != head:
        raise ValueError("Git HEAD changed while freezing candidate sources")
    contents = _manifest_bytes(_source_manifest(files, "local-snapshot", head))
    source.mkdir(parents=True)
    for path, data in files.items():
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    with manifest.open("xb") as file:
        file.write(contents)


def _candidate_from_manifest(path: Path) -> tuple[dict[str, bytes], dict]:
    manifest = json.loads(path.read_bytes())
    if not isinstance(manifest, dict) or manifest.get("source") != "local-snapshot":
        raise ValueError("Expected a local-snapshot source manifest")
    recorded = manifest.get("files")
    commit = manifest.get("commit")
    if not isinstance(recorded, dict) or not isinstance(commit, str):
        raise ValueError("Invalid source manifest")
    if any(not _candidate_path(name) for name in recorded):
        raise ValueError("Manifest path is outside the candidate package sources")
    files = {name: (path.parent / "sources" / name).read_bytes() for name in recorded}
    expected = _source_manifest(files, "local-snapshot", commit)
    if expected != manifest:
        changed = sorted(name for name, digest in expected["files"].items() if recorded[name] != digest)
        raise ValueError(f"Manifest verification failed: {', '.join(changed) or 'builder or metadata changed'}")
    return files, expected


def _candidate_from_git(commit: str) -> tuple[dict[str, bytes], dict]:
    commit = _commit(commit)
    resolved = _candidate_git("rev-parse", "--verify", f"{commit}^{{commit}}").decode("ascii").strip()
    if resolved != commit:
        raise ValueError("Candidate ref must identify a Git commit")
    paths = (
        _candidate_git("ls-tree", "-r", "-z", "--name-only", commit, "--", *SOURCE_PATHS, *CANDIDATE_FILES)
        .decode("utf-8")
        .split("\0")
    )
    files = {path: _candidate_git("cat-file", "blob", f"{commit}:{path}") for path in paths if _candidate_path(path)}
    manifest = _source_manifest(files, "git", commit)
    builder = _candidate_git("cat-file", "blob", f"{commit}:scripts/build_developer_tools_pilot.py")
    if builder.replace(b"\r\n", b"\n") != Path(__file__).read_bytes().replace(b"\r\n", b"\n"):
        raise ValueError("Run the candidate builder from the selected Git commit")
    manifest["builder_sha256"] = sha256(builder).hexdigest()
    return files, manifest


def _stage_candidate(build: Path, files: dict[str, bytes], manifest: dict) -> None:
    package = build / "src" / "klubok"
    contents = _manifest_bytes(manifest)
    identity = sha256(contents).hexdigest()
    for path, data in sorted(files.items()):
        relative = "code_stats.py" if path == "scripts/code_stats/code_stats.py" else path.removeprefix("scripts/")
        destination = package / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if path.endswith(".py"):
            source = data.decode("utf-8").replace("\r\n", "\n")
            data = _pilot_source(relative, source, candidate=identity).encode("utf-8")
        destination.write_bytes(data)
    for namespace in (package, package / "plans_progress"):
        (namespace / "__init__.py").touch()
    (package / "_source.json").write_bytes(contents)
    project = _replace(MANIFEST, f'version = "{VERSION}"', f'version = "{CANDIDATE_VERSION}"')
    project = _replace(
        project,
        'dependencies = ["PyYAML==6.0.4"]',
        'dependencies = ["PyYAML==6.0.4", "markdown-it-py==4.2.0", "mdurl==0.1.2"]',
    )
    project = _replace(
        project, "\n[tool.hatch.build.targets.wheel]", CANDIDATE_SCRIPTS + "\n[tool.hatch.build.targets.wheel]"
    )
    (build / "pyproject.toml").write_text(project, encoding="utf-8", newline="\n")


def _uv(*args: str | Path, cwd: Path, env: dict[str, str] | None = None) -> None:
    options = ["--no-config", "--no-python-downloads"] if env is not None else []
    subprocess.run(["uv", *options, *map(str, args)], cwd=cwd, check=True, env=env)


def build_and_install(
    destination: Path, *, candidate_ref: str | None = None, candidate_manifest: Path | None = None
) -> None:
    destination = destination.resolve()
    if candidate_ref is not None and candidate_manifest is not None:
        raise ValueError("Choose one candidate source")
    candidate = None
    if candidate_ref is not None:
        candidate = _candidate_from_git(candidate_ref)
    if candidate_manifest is not None:
        candidate = _candidate_from_manifest(candidate_manifest)
    destination.mkdir(parents=True, exist_ok=candidate is None)
    env = None
    if candidate is not None:
        env = os.environ.copy()
        env.update(SOURCE_DATE_EPOCH="315532800", UV_CACHE_DIR=str(destination / "uv-cache"))
    with TemporaryDirectory(prefix="build-", dir=destination) as folder:
        build = Path(folder)
        if candidate is None:
            _stage(build)
        else:
            _stage_candidate(build, *candidate)
        dist = build / "dist"
        _uv("build", "--wheel", "--python", sys.executable, "--out-dir", dist, cwd=build, env=env)
        (built_wheel,) = dist.glob("*.whl")
        wheel = built_wheel.replace(destination / built_wheel.name)
    venv = destination / "venv"
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not (venv / "pyvenv.cfg").is_file() or not python.is_file():
        _uv("venv", "--allow-existing", "--python", sys.executable, venv, cwd=destination, env=env)
    _uv("pip", "install", "--python", python, wheel, cwd=destination, env=env)
    _uv("pip", "check", "--python", python, cwd=destination, env=env)
    source = SOURCE_REF
    if candidate is not None:
        subprocess.run(
            [python, "-I", "-B", "-X", "utf8", "-m", "klubok.atlas", "--help"],
            cwd=destination,
            env=env,
            stdout=subprocess.DEVNULL,
            check=True,
        )
        subprocess.run(
            [
                python,
                "-I",
                "-B",
                "-X",
                "utf8",
                "-c",
                "from klubok.atlas.views import connections, connection_context\n"
                "from klubok.atlas.manual import build_manual\n"
                "from klubok.atlas.trace import trace\n"
                "from klubok.code_stats import installed_main, specification_main\n"
                "from klubok.developer_tools_runtime import main",
            ],
            cwd=destination,
            env=env,
            check=True,
        )
        _, manifest = candidate
        digest = sha256(_manifest_bytes(manifest)).hexdigest()
        source = f"{manifest['source']} {manifest['commit']}\nManifest SHA-256 {digest}"
    print(f"Source {source}\nWheel {wheel}\nSHA-256 {sha256(wheel.read_bytes()).hexdigest()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, nargs="?", help="directory reserved for this wheel and venv")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--freeze-candidate", type=Path, metavar="MANIFEST", help="save local sources and hashes")
    source.add_argument("--candidate-manifest", type=Path, metavar="MANIFEST", help="build from verified local sources")
    source.add_argument("--candidate-ref", metavar="COMMIT", help="build from a full Git commit SHA")
    args = parser.parse_args()
    if args.freeze_candidate:
        if args.destination is not None:
            parser.error("--freeze-candidate does not take a build destination")
        freeze_candidate(args.freeze_candidate)
    elif args.destination is None:
        parser.error("build destination is required")
    else:
        build_and_install(
            args.destination, candidate_ref=args.candidate_ref, candidate_manifest=args.candidate_manifest
        )


if __name__ == "__main__":
    main()
