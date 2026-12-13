"""Build and install the pinned Developer Tools pilot from the Atlas sources in Git."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

REPOSITORY = Path(__file__).resolve().parents[1]
SOURCE_REF = "1393a608599aef95598d76a2ed794fb7c49f5ec7"
VERSION = "0.0.2"
SOURCE_PATHS = (
    "scripts/atlas",
    "scripts/plans_ledger.py",
    "scripts/plans_progress/plans_progress.py",
    "scripts/s2_gate.py",
    "scripts/validate_commit/__init__.py",
    "scripts/validate_commit/validate_commit.py",
)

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
        raise ValueError(f"Pilot patch expected one occurrence of {old!r} in {SOURCE_REF}")
    return source.replace(old, new)


def _pilot_source(path: str, source: str) -> str:
    source = re.sub(r"(?m)^([ \t]*from )scripts(?=[. ])", r"\1klubok", source)
    if path in ("atlas/passport.py", "atlas/__main__.py"):
        return _replace(
            source, 'store.connect(root / "data" / "atlas.sqlite")', "store.connect(store.project_cache_path(root))"
        )
    if path == "atlas/store.py":
        return _replace(source, "import itertools", "from hashlib import sha256\nimport itertools") + PILOT_CACHE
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


def _uv(*args: str | Path, cwd: Path) -> None:
    subprocess.run(["uv", *map(str, args)], cwd=cwd, check=True)


def build_and_install(destination: Path) -> None:
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="build-", dir=destination) as folder:
        build = Path(folder)
        _stage(build)
        dist = build / "dist"
        _uv("build", "--wheel", "--python", sys.executable, "--out-dir", dist, cwd=build)
        (built_wheel,) = dist.glob("*.whl")
        wheel = built_wheel.replace(destination / built_wheel.name)
    venv = destination / "venv"
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not (venv / "pyvenv.cfg").is_file() or not python.is_file():
        _uv("venv", "--allow-existing", "--python", sys.executable, venv, cwd=destination)
    _uv("pip", "install", "--python", python, wheel, cwd=destination)
    _uv("pip", "check", "--python", python, cwd=destination)
    print(f"Source {SOURCE_REF}\nWheel {wheel}\nSHA-256 {sha256(wheel.read_bytes()).hexdigest()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="directory reserved for this pilot wheel and venv")
    args = parser.parse_args()
    build_and_install(args.destination)


if __name__ == "__main__":
    main()
