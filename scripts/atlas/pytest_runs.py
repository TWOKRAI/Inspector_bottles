"""Локальный протокол pytest. Только явная команда record загружает pytest и код тестов."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sqlite3
import sys
import tempfile
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from importlib.metadata import distributions
from pathlib import Path

from scripts.atlas.freshness import _digest
from scripts.atlas.tree import AtlasError, git_z, resolve

_CONFIG = {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "tox.ini", "setup.cfg"}


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value}")


def _run_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in run JSON")
    return result


def load_runs(file: str) -> tuple[dict, ...]:
    try:
        runs = json.loads(
            Path(file).read_text(encoding="utf-8"), parse_constant=_reject_json_constant, object_pairs_hook=_run_object
        )
    except (OSError, ValueError, RecursionError) as exc:
        raise AtlasError(f"atlas requirement: --runs {file!r}: {exc}") from exc
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        raise AtlasError(f"atlas requirement: --runs {file!r}: ожидался JSON-массив объектов")
    return tuple(runs)


def snapshot(root: Path, paths: dict[str, str] | None = None, *, limits: dict | None = None) -> dict:
    """Хеши рабочих байтов, включая неотслеживаемые исходники и новые конфигурации."""
    sha = resolve(root, "HEAD")
    sources, config = {}, {}
    for rel in git_z(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"):
        path = root / rel
        if path.suffix.lower() != ".py" and path.name.lower() not in _CONFIG:
            continue
        if path.resolve() != path:
            raise AtlasError(f"atlas pytest: linked input {rel}")
        if path.is_file():
            target = sources if path.suffix.lower() == ".py" else config
            raw = path.read_bytes()
            target[rel] = hashlib.sha256(raw).hexdigest()
            if limits is not None and target is sources:
                limits[rel] = len(raw.splitlines())
    if paths is not None:
        paths.update(sources)
    packages = sorted({(dist.name or "", dist.version or "") for dist in distributions()})
    pytest_env = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTHONPATH")
    return {
        "sha": sha,
        "sources": _digest(sources),
        "config": config,
        "environment": {
            "python": sys.version.split()[0],
            "optimize": sys.flags.optimize,
            "platform": sys.platform,
            "machine": platform.machine(),
            "sqlite": sqlite3.sqlite_version,
            "pytest": next((v for name, v in packages if name.lower() == "pytest"), None),
            "packages": _digest(packages),
            "pytest_env": _digest({k: os.environ[k] for k in pytest_env if k in os.environ}),
        },
    }


def _result(phases: dict) -> str:
    if "duplicate" in phases.values():
        return "ambiguous"
    if "failed" in phases.values():
        return "failed"
    if "skipped" in phases.values():
        return "skipped"
    if "xfail" in phases.values():
        return "xfail_or_xpass"
    if phases == {"setup": "passed", "call": "passed", "teardown": "passed"}:
        return "passed"
    return "incomplete"


class _Recorder:
    def __init__(self, paths):
        self.paths = paths
        self.tests = []
        self.phases = defaultdict(dict)
        self.config = None

    def pytest_configure(self, config):
        import pytest

        root = Path.cwd()
        if config.rootpath != root or config.getoption("numprocesses", default=None):
            raise pytest.UsageError("atlas record-pytest requires --rootdir=. and single-process pytest")
        if config.inipath:
            if not config.inipath.is_relative_to(root):
                raise pytest.UsageError("atlas record-pytest requires a configuration inside the repository")
            self.config = config.inipath.relative_to(root).as_posix()

    def pytest_collection_finish(self, session):
        root = Path.cwd()
        for item in session.items:
            location, line, _ = item.location
            source = Path(location).as_posix()
            name = getattr(getattr(item, "function", None), "__qualname__", None)
            known = source in self.paths and item.path.relative_to(root).as_posix() in self.paths
            self.tests.append(
                {
                    "nodeid": item.nodeid,
                    "sources_known": known,
                    "test": f"{source}::{name}" if name else None,
                    "line": line + 1 if line is not None else None,
                    "parameter_id": getattr(getattr(item, "callspec", None), "id", None),
                }
            )

    def pytest_runtest_logreport(self, report):
        phases = self.phases[report.nodeid]
        outcome = "xfail" if hasattr(report, "wasxfail") else report.outcome
        phases[report.when] = "duplicate" if report.when in phases else outcome

    def cases(self):
        for item in self.tests:
            phases = self.phases[item["nodeid"]]
            yield {**item, "phases": phases, "result": _result(phases)}


def record(root: Path, project: str, output: Path, args: list[str], *, trace_lines: bool = False) -> int:
    if not project.strip() or len(args) < 2 or args[0] != "--" or not args[1].partition("::")[0].endswith(".py"):
        raise AtlasError("atlas record-pytest: expected --project NAME --output FILE -- test_file.py [pytest options]")
    if output.suffix.lower() != ".json" or output.exists() or not output.parent.is_dir():
        raise AtlasError("atlas record-pytest: expected a new .json file in an existing directory")
    output = output.absolute()
    paths = {}
    before = snapshot(root, paths)
    if Path(args[1].partition("::")[0]).as_posix() not in paths:
        raise AtlasError("atlas record-pytest: expected a Git-visible test file relative to the project root")
    started = datetime.now(timezone.utc).isoformat()
    recorder = _Recorder(paths)
    plugins = [recorder]
    if trace_lines:
        from scripts.atlas.pytest_lines import CallLines

        tracer = CallLines(root, paths)
        plugins.append(tracer)
    import pytest

    # Keep pytest's own config discovery, including nested pytest.ini. Case IDs
    # and item.location must still use the same root as the Atlas test catalog.
    command = args[1:]
    if not any(a.partition("=")[0] == "--rootdir" for a in command):
        command = ["--rootdir=.", *command]

    # -B отключает запись, но старый pyc мог сохраниться при правке той же длины.
    prefix = sys.pycache_prefix
    with tempfile.TemporaryDirectory() as directory:
        try:
            sys.pycache_prefix = directory
            # pytest can prepend options from its config or environment in place.
            code = int(pytest.main(command.copy(), plugins=plugins))
        finally:
            sys.pycache_prefix = prefix
    run = {
        **before,
        "source_files": paths,
        "id": uuid.uuid4().hex,
        "project": project,
        "started": started,
        "command": ["pytest", *command],
        "config_file": recorder.config,
        "exitcode": code,
        "changed": [key for key, value in snapshot(root).items() if before[key] != value],
        "tests": list(recorder.cases()),
    }
    if trace_lines:
        run["line_trace"] = tracer.meta
        for case in run["tests"]:
            if case["nodeid"] in tracer.by_case:
                case["lines"] = tracer.by_case[case["nodeid"]]
    with output.open("x", encoding="utf-8") as file:
        json.dump([{**run, "checksum": _digest(run)}], file, ensure_ascii=False, indent=2)
    print(f"atlas record-pytest: {output} ({len(run['tests'])} cases, changed={run['changed']})")
    return code


def _valid_lines(case, run, limits):
    if "lines" not in case:
        return "line_trace" not in run or "call" not in case["phases"]
    if (
        "line_trace" not in run
        or "call" not in case["phases"]
        or "duplicate" in case["phases"].values()
        or not isinstance(case["lines"], dict)
    ):
        return False
    return all(
        path in run["source_files"]
        and isinstance(lines, list)
        and all(type(n) is int and n > 0 for n in lines)
        and sorted(set(lines)) == lines
        and (limits is None or not lines or lines[-1] <= limits.get(path, 0))
        for path, lines in case["lines"].items()
    )


def status(run: dict, current: dict, *, limits=None) -> str:
    if run.get("checksum") != _digest({k: v for k, v in run.items() if k != "checksum"}):
        return "invalid_report"
    if "source_files" in run and (
        not isinstance(run["source_files"], dict) or _digest(run["source_files"]) != run.get("sources")
    ):
        return "invalid_report"
    if type(run.get("exitcode")) is not int or run["exitcode"] not in (0, 1):
        return "session_incomplete"
    if "line_trace" in run:
        trace = run["line_trace"]
        if (
            "source_files" not in run
            or not isinstance(trace, dict)
            or trace.get("tool") != "coverage.py"
            or trace.get("phase") != "call"
            or not isinstance(trace.get("version"), str)
            or not trace["version"].strip()
        ):
            return "invalid_report"
    config = run.get("config_file")
    if config is not None and not isinstance(config, str):
        return "invalid_report"
    if not run.get("tests") or not isinstance(run["tests"], list):
        return "session_incomplete"
    seen = set()
    for case in run["tests"]:
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("nodeid"), str)
            or not case["nodeid"]
            or case["nodeid"] in seen
            or (case.get("test") is not None and not isinstance(case["test"], str))
            or (case.get("line") is not None and type(case["line"]) is not int)
            or (case.get("parameter_id") is not None and not isinstance(case["parameter_id"], str))
            or not isinstance(case.get("phases"), dict)
            or not _valid_lines(case, run, limits if run.get("sources") == current["sources"] else None)
            or case.get("result") != _result(case["phases"])
        ):
            return "invalid_report"
        seen.add(case["nodeid"])
        if case.get("sources_known") is not True:
            return "unknown_sources"
    if not isinstance(run.get("changed"), list) or any(
        not isinstance(key, str) or key not in current for key in run["changed"]
    ):
        return "invalid_report"
    if run["changed"]:
        return "unstable_run"
    if run.get("sha") != current["sha"] or run.get("sources") != current["sources"]:
        return "stale"
    if run.get("config") != current["config"] or (config is not None and config not in current["config"]):
        return "configuration_changed"
    if run.get("environment") != current["environment"]:
        return "environment_changed"
    return "matched"


def _changes(before, now):
    if not isinstance(before, dict):
        return {"detail": "unavailable"}
    changes = {
        "modified": sorted(key for key in before.keys() & now.keys() if before[key] != now[key]),
        "added": sorted(now.keys() - before.keys()),
        "removed": sorted(before.keys() - now.keys()),
    }
    return {"total": sum(map(len, changes.values())), **{k: v[:10] for k, v in changes.items() if v}}


def differences(run: dict, current: dict, paths: dict[str, str]) -> dict:
    """Compare every group, even when a different mismatch determined the status."""
    result = {}
    if run["sha"] != current["sha"]:
        result["sha"] = {"before": run["sha"], "now": current["sha"]}
    if run.get("sources") != current["sources"]:
        result["sources"] = _changes(run.get("source_files"), paths)
    for key in ("config", "environment"):
        if run.get(key) != current[key]:
            result[key] = _changes(run.get(key), current[key])
    if run.get("config_file") is not None and run["config_file"] not in current["config"]:
        result["config_file"] = {"detail": "outside_snapshot"}
    return result
