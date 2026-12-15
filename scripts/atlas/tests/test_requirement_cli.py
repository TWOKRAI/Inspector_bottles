"""Изолированные проверки аргументов и вывода `atlas requirement` и `atlas check`."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest

from scripts.atlas import __main__ as cli

_COMMAND = ["requirement", "--project", "demo", "--requirements", "docs/req.md"]


@pytest.fixture
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Mock, Mock]:
    root = tmp_path / "repo"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "git", Mock(return_value=str(root)))
    monkeypatch.setattr(cli, "_default_main_ref", Mock(return_value="main"))
    connection = Mock()
    monkeypatch.setattr(cli.store, "connect", Mock(return_value=connection))
    requirement = Mock(return_value={"критерий": "доставка"})
    module = ModuleType("scripts.atlas.requirements")
    module.requirement = requirement
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return root, connection, requirement


def test_requirement_by_id_reads_local_runs_and_writes_utf8_json(cli_env, tmp_path, capsys) -> None:
    root, connection, requirement = cli_env
    runs = [{"run_id": "запуск", "command": "python -m pytest"}]
    (tmp_path / "runs.json").write_text(json.dumps(runs, ensure_ascii=False), encoding="utf-8")
    args = [
        "--main-ref",
        "stable",
        *_COMMAND,
        "--requirements",
        "docs/more.md",
        "--id",
        "DEMO-1",
        "--ref",
        "feature",
        "--root",
        str(root / "src"),
        "--runs",
        "runs.json",
    ]

    assert cli.main(args) == 0
    cli.git.assert_called_once_with(root / "src", "rev-parse", "--show-toplevel")
    cli.store.connect.assert_called_once_with(root / "data" / "atlas.sqlite")
    requirement.assert_called_once_with(
        connection,
        root,
        "feature",
        "stable",
        project="demo",
        documents=("docs/req.md", "docs/more.md"),
        req_id="DEMO-1",
        symbol=None,
        runs=tuple(runs),
    )
    connection.close.assert_called_once_with()
    output = capsys.readouterr()
    assert output.out == '{"критерий": "доставка"}\n'
    assert output.err == ""


def test_requirement_by_symbol_defaults_to_no_runs(cli_env) -> None:
    root, connection, requirement = cli_env
    assert cli.main([*_COMMAND, "--symbol", "src/app.py::run"]) == 0
    requirement.assert_called_once_with(
        connection,
        root,
        "HEAD",
        "main",
        project="demo",
        documents=("docs/req.md",),
        req_id=None,
        symbol="src/app.py::run",
        runs=(),
    )


@pytest.mark.parametrize(
    ("args", "option"),
    [
        (_COMMAND, "--id"),
        ([*_COMMAND, "--id", "DEMO-1", "--symbol", "src/app.py::run"], "--symbol"),
        (["requirement", "--project", "demo", "--id", "DEMO-1"], "--requirements"),
        (["requirement", "--requirements", "docs/req.md", "--id", "DEMO-1"], "--project"),
    ],
)
def test_invalid_requirement_args_fail_before_git(cli_env, capsys, args, option) -> None:
    assert cli.main(args) == 2
    cli.git.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert option in output.err
    assert "Traceback" not in output.err


@pytest.mark.parametrize(
    "content",
    [
        None,
        b"\xff",
        b"[{",
        b"{}",
        b'[{}, "not an object"]',
        b'[{"value": NaN}]',
        b'[{"result":"failed","result":"passed"}]',
    ],
)
def test_bad_runs_fail_without_a_traceback(cli_env, tmp_path, capsys, content) -> None:
    path = tmp_path / "runs.json"
    if content is not None:
        path.write_bytes(content)

    assert cli.main([*_COMMAND, "--id", "DEMO-1", "--runs", str(path)]) == 2
    cli.store.connect.assert_not_called()
    cli_env[2].assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert "--runs" in output.err
    assert "Traceback" not in output.err


@pytest.mark.parametrize("error", [cli.AtlasError("bad requirement"), RuntimeError("bad requirement")])
def test_requirement_error_closes_connection_without_a_traceback(cli_env, capsys, error) -> None:
    _, connection, requirement = cli_env
    requirement.side_effect = error

    assert cli.main([*_COMMAND, "--id", "DEMO-1"]) == 2
    connection.close.assert_called_once_with()
    output = capsys.readouterr()
    assert output.out == ""
    assert "bad requirement" in output.err
    assert "Traceback" not in output.err


@pytest.mark.parametrize(
    ("options", "keywords"),
    [
        ([], {}),
        (
            ["--requirements", "docs/req.md", "--requirements", "docs/more.md"],
            {
                "documents": ("docs/req.md", "docs/more.md"),
            },
        ),
    ],
)
def test_check_passes_documents_only_when_requested(cli_env, monkeypatch, capsys, options, keywords) -> None:
    root, connection, requirement = cli_env
    check = Mock(return_value=(1, ["finding"]))
    monkeypatch.setattr(cli, "check", check)

    assert cli.main(["check", "--base", "stable", *options]) == 1
    check.assert_called_once_with(connection, root, "main", "stable", **keywords)
    requirement.assert_not_called()
    assert capsys.readouterr().out == "finding\n"
