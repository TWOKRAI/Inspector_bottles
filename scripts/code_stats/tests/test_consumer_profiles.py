"""Совместимость установленного счётчика с CLI Inspector и specification."""

import csv
import io
import json
import shutil
import subprocess
import sys

import pytest

from scripts.code_stats import code_stats


PROFILES = [
    ("installed_main", ("group", "files", "dirs", "lines", "code", "blank", "comment", "docstr", "words", "chars"), 2),
    ("specification_main", ("group", "files", "lines", "code", "blank", "comment", "docstr", "chars"), 1),
]


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "working directory"
    root.mkdir()
    source = root / "src"
    source.mkdir()
    (source / "пример.py").write_text('"""Docs."""\n# comment\n\nx = 1\n', encoding="utf-8")
    (source / "notes.md").write_text("# Notes\n", encoding="utf-8")
    (source / "skip.py").write_text("skip = True\n", encoding="utf-8")
    (source / "extra.txt").write_text("ignored extension\n", encoding="utf-8")

    settings = tmp_path / "settings"
    settings.mkdir()
    options = """
[formats]
include = [".py", ".md"]
[exclude]
file_patterns = ["skip.py"]
[count]
comments = false
docstrings = false
chars = false
[output]
format = "json"
group_by = "none"
sort_by = "name"
sort_order = "desc"
"""
    (settings / "installed_main.toml").write_text('[scan]\npaths = ["src"]\n' + options, encoding="utf-8")
    (settings / "specification_main.toml").write_text('[scan]\nroot = "src"\n' + options, encoding="utf-8")

    package_dir = tmp_path / "staged tool"
    package_dir.mkdir()
    module = package_dir / "code_stats.py"
    shutil.copyfile(code_stats.__file__, module)
    return root, settings, module


def run_entry(workspace, entry, *args, cwd=None):
    root, _, module = workspace
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            "-c",
            "import runpy, sys; raise SystemExit(runpy.run_path(sys.argv[1])[sys.argv[2]](sys.argv[3:]))",
            str(module),
            entry,
            *map(str, args),
        ],
        cwd=cwd or root,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
    )


@pytest.mark.parametrize("entry,columns,total_files", PROFILES)
@pytest.mark.parametrize("fmt", ["table", "json", "csv"])
def test_profiles_from_external_working_directory(workspace, entry, columns, total_files, fmt):
    result = run_entry(workspace, entry, "--config", f"../settings/{entry}.toml", "--format", fmt, "--limit", 1)
    assert (result.returncode, result.stderr) == (0, "")

    if fmt == "json":
        payload = json.loads(result.stdout)
        rows = [payload["rows"][0], payload["total"]]
        assert len(payload["rows"]) == 1
        assert tuple(rows[0]) == columns
        assert tuple(rows[1]) == columns
        visible_row, total_row = ({key: str(value) for key, value in row.items()} for row in rows)
    else:
        if fmt == "csv":
            # При захвате stdout Windows нормализует CR в дополнительные пустые строки.
            header, visible, total = (row for row in csv.reader(io.StringIO(result.stdout)) if row)
        else:
            header_text, _, visible_text, total_text = result.stdout.splitlines()
            header, visible, total = (line.split() for line in (header_text, visible_text, total_text))
        assert tuple(header) == columns
        visible_row = dict(zip(header, visible, strict=True))
        total_row = dict(zip(header, total, strict=True))

    assert visible_row["group"] == "пример.py"
    assert {key: visible_row[key] for key in ("files", "lines", "code", "comment", "docstr", "chars")} == {
        "files": "1",
        "lines": "4",
        "code": "1",
        "comment": "1",
        "docstr": "1",
        "chars": "0",
    }
    assert total_row["group"] == "TOTAL"
    assert total_row["files"] == str(total_files)


@pytest.mark.parametrize("entry", [profile[0] for profile in PROFILES])
def test_explicit_target_and_errors(workspace, entry):
    root, settings, _ = workspace
    config = settings / f"{entry}.toml"

    result = run_entry(workspace, entry, "--config", config, "--root", root / "src", "--no-total", cwd=settings)
    assert (result.returncode, result.stderr) == (0, "")
    report = json.loads(result.stdout)
    assert set(report) == {"rows"}
    assert [row["group"] for row in report["rows"]] == ["пример.py", "notes.md"]

    cases = [
        ([], "--config"),
        (["--config", settings / "missing.toml"], "Config not found"),
        (["--config", config, "--root", "missing-source"], "Scan root not found"),
        (["--config", config, "--format", "xml"], "invalid choice"),
    ]
    for args, message in cases:
        result = run_entry(workspace, entry, *args)
        assert (result.returncode, result.stdout) == (2, "")
        assert message in result.stderr


def test_specification_launcher_passes_default_config(workspace, monkeypatch, capsys):
    root, settings, _ = workspace
    monkeypatch.chdir(root)
    config = settings / "specification_main.toml"
    assert code_stats.specification_main([], default_config_path=config) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total"]["files"] == 2
    assert set(report["total"]) == set(PROFILES[1][1])


@pytest.mark.parametrize("argument", ["--git-tracked", "--dir-depth=1", "--sort-by=words", "src"])
def test_specification_cli_keeps_legacy_options(workspace, argument):
    _, settings, _ = workspace
    result = run_entry(workspace, "specification_main", "--config", settings / "specification_main.toml", argument)
    assert (result.returncode, result.stdout) == (2, "")
    assert "error:" in result.stderr
