"""Изолированные проверки ввода и вывода `atlas impact`."""

from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from scripts.atlas import __main__ as cli


@pytest.fixture
def impact_module(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "git", Mock(return_value=str(tmp_path)))
    monkeypatch.setattr(cli, "_default_main_ref", Mock())
    monkeypatch.setattr(cli.store, "connect", Mock())
    module = ModuleType("scripts.atlas.impact")
    module.impact = Mock(return_value={"изменение": True})
    module.render_brief = Mock(return_value="Затронута проверка")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def test_impact_explicit_refs_and_brief(impact_module, tmp_path, capsys) -> None:
    start = tmp_path / "src"
    args = [
        "--ref",
        "feature",
        "impact",
        "--base",
        "stable",
        "--root",
        str(start),
        "--import-root",
        "src",
        "--import-root",
        "lib",
        "--exclude-tests",
        "--format",
        "brief",
    ]
    assert cli.main(args) == 0
    cli.git.assert_called_once_with(start, "rev-parse", "--show-toplevel")
    impact_module.impact.assert_called_once_with(
        tmp_path, "stable", "feature", import_roots=("src", "lib"), exclude_tests=True
    )
    impact_module.render_brief.assert_called_once_with({"изменение": True})
    cli._default_main_ref.assert_not_called()
    cli.store.connect.assert_not_called()
    captured = capsys.readouterr()
    assert captured.out == "Затронута проверка\n"
    assert captured.err == ""


def test_impact_defaults_to_json(impact_module, tmp_path, capsys) -> None:
    assert cli.main(["impact", "--base", "stable", "--ref", "feature"]) == 0
    impact_module.impact.assert_called_once_with(
        tmp_path, "stable", "feature", import_roots=(".",), exclude_tests=False
    )
    impact_module.render_brief.assert_not_called()
    assert capsys.readouterr().out == '{"изменение": true}\n'


@pytest.mark.parametrize(
    ("args", "option"),
    [
        (["impact", "--base", "stable"], "--ref"),
        (["impact", "--ref", "feature"], "--base"),
        (["--main-ref", "unused", "impact", "--base", "stable", "--ref", "feature"], "--main-ref"),
        (["impact", "--base", "stable", "--ref", "feature", "--format", "yaml"], "--format"),
    ],
)
def test_impact_usage_errors_fail_before_git(impact_module, capsys, args, option) -> None:
    assert cli.main(args) == 2
    cli.git.assert_not_called()
    impact_module.impact.assert_not_called()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert option in captured.err
    assert "Traceback" not in captured.err


def test_impact_domain_error_reports_stderr(impact_module, capsys) -> None:
    impact_module.impact.side_effect = cli.AtlasError("неизвестная ревизия")
    assert cli.main(["impact", "--base", "stable", "--ref", "missing"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "неизвестная ревизия\n"
