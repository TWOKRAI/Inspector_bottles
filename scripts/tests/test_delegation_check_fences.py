# -*- coding: utf-8 -*-
"""Заборы кода за маркерами цитаты и на строке пункта списка (check-01: находки A1 и A4).

Помощники берутся из слепых тестов ``test_delegation_check.py`` (сам тот файл не меняется).
Ожидания — раздел 7 задания: блоки кода — только заборные; префикс контейнера у содержимого убирается;
находка указывает на открывающую строку. Блоки отступом в 4 пробела не распознаются — это закреплено тестом.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "delegation_check_blind_helpers", Path(__file__).with_name("test_delegation_check.py")
)
blind = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = blind
_spec.loader.exec_module(blind)

F = blind.F
REPORT = f"{blind.REPORTS}/02-green.md"
LOG = ("line-1", "line-2", "", "line-4", "  indented-5")

# префикс открывающей строки, префикс строк содержимого и закрывающего забора
CONTAINERS = {
    "quote": ("> ", "> "),
    "quote_no_space": (">", ">"),
    "nested_quote": ("> > ", "> > "),
    "dash": ("- ", "  "),
    "star": ("* ", "  "),
    "plus": ("+ ", "  "),
    "ordered_dot": ("1. ", "   "),
    "ordered_paren": ("12) ", "    "),
    "quote_then_list": ("> - ", ">   "),
    "list_then_quote": ("- > ", "  > "),
    "indented_list": ("  - ", "    "),
    "list_in_list": ("- - ", "    "),
}


@pytest.fixture
def repo(tmp_path: Path):
    made = blind.Repo(tmp_path)
    blind.good_report(made)
    made.write("keep.txt", "keep")
    return made


@pytest.fixture(params=list(CONTAINERS), ids=list(CONTAINERS))
def prefixes(request) -> tuple[str, str]:
    return CONTAINERS[request.param]


def fenced(prefixes: tuple[str, str], info: str, *body: str) -> list[str]:
    first, rest = prefixes
    return [f"{first}{F}{info}", *(rest + line for line in body), f"{rest}{F}"]


def report_case(repo, *lines: str):
    repo.base()
    repo.write(f"{blind.REPORTS}/logs/02.txt", *LOG)
    repo.write(REPORT, "# Два", "", *lines)
    repo.git("add", f"{blind.REPORTS}/logs/02.txt")
    return blind.check(repo)


# --- quote -------------------------------------------------------------------


def test_text_block_in_container_is_red_at_opening_line(repo, prefixes):
    result = report_case(repo, *fenced(prefixes, "text", "99 passed, 0 failed"))

    assert result.findings == [("quote", REPORT, 3)]
    assert "'text'" in result.detail("quote", REPORT, 3)
    assert result.code == 1


def test_true_quote_in_container_is_green(repo, prefixes):
    # После «>» без пробела в префиксе первый пробел содержимого принадлежит маркеру.
    indented = "   indented-5" if prefixes[1].endswith(">") else "  indented-5"

    result = report_case(repo, *fenced(prefixes, "output log=02.txt", "line-1", "line-2", "...", indented))

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=2 protected=0 red=0"
    assert result.code == 0


def test_fabricated_quote_in_container_is_red(repo, prefixes):
    result = report_case(repo, *fenced(prefixes, "output log=02.txt", "line-1", "99 passed, 0 failed"))

    assert result.findings == [("quote", REPORT, 3)]
    assert result.count("quotes") == 2
    assert result.code == 1


@pytest.mark.parametrize("name", ["quote", "dash"])
def test_blank_line_does_not_end_a_container_block(repo, name):
    first, rest = CONTAINERS[name]
    blank = ">" if name == "quote" else ""

    result = report_case(repo, f"{first}{F}output log=02.txt", f"{rest}line-2", blank, f"{rest}line-4", f"{rest}{F}")

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=2 protected=0 red=0"


@pytest.mark.parametrize("line, code", [(">   indented-5", 0), ("> indented-5", 1)], ids=["kept", "lost"])
def test_only_the_marker_and_one_space_are_removed(repo, line, code):
    result = report_case(repo, f"> {F}output log=02.txt", line, f"> {F}")

    assert result.code == code


def test_plain_block_keeps_quote_and_list_markers_of_the_log(repo):
    repo.base()
    repo.write(f"{blind.REPORTS}/logs/02.txt", "> quoted", "- item")
    repo.write(REPORT, f"{F}output log=02.txt", "> quoted", "- item", F)
    repo.git("add", f"{blind.REPORTS}/logs/02.txt")

    assert blind.check(repo).findings == []


@pytest.mark.parametrize("name", ["quote", "dash"])
def test_unclosed_container_block_ends_with_its_container(repo, name):
    first, rest = CONTAINERS[name]

    result = report_case(repo, f"{first}{F}output log=02.txt", f"{rest}line-1", "проза", f"{F}text", "x", F)

    # Первый блок кончился вместе с контейнером и цитата верна; второй найден на своей строке.
    assert result.findings == [("quote", REPORT, 6)]
    assert result.count("quotes") == 2


# --- name --------------------------------------------------------------------


def test_name_rule_treats_container_block_as_code(repo, prefixes):
    repo.base()
    repo.write("docs/n.md", *fenced(prefixes, "text", "`ghost_inside()`"), "", "после `ghost_after()`")

    result = blind.check(repo)

    assert result.findings == [("name", "docs/n.md", 5)]
    assert "ghost_after" in result.detail("name", "docs/n.md", 5)
    assert result.count("names") == 1


@pytest.mark.parametrize("name", ["quote", "dash"])
def test_name_rule_resumes_after_the_container_ends(repo, name):
    first, rest = CONTAINERS[name]
    repo.base()
    repo.write("docs/n.md", f"{first}{F}text", f"{rest}`ghost_inside()`", "проза `ghost_after()`")

    assert blind.check(repo).findings == [("name", "docs/n.md", 3)]


@pytest.mark.parametrize(
    "line",
    ["> цитата `ghost_prose()`", "- пункт `ghost_prose()`", f"- {F}x{F} и `ghost_prose()`"],
    ids=["quote_prose", "list_prose", "inline_triple_backticks"],
)
def test_container_line_without_a_fence_is_still_prose(repo, line):
    repo.base()
    repo.write("docs/n.md", line)

    assert blind.check(repo).findings == [("name", "docs/n.md", 1)]


# --- readme ------------------------------------------------------------------


def test_readme_python_block_in_container_runs_without_the_prefix(repo, prefixes):
    repo.base()
    repo.write("README.md", "# R", "", *fenced(prefixes, "python", "if True:", "    x = 1", "assert x == 1"))

    result = blind.check(repo)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=1 quotes=1 protected=0 red=0"


def test_readme_broken_python_block_in_container_is_red(repo, prefixes):
    repo.base()
    repo.write("README.md", "# R", "", *fenced(prefixes, "python", "undefined_name_zz()"))

    result = blind.check(repo)

    assert result.findings == [("readme", "README.md", 3)]
    assert result.detail("readme", "README.md", 3) == "NameError: name 'undefined_name_zz' is not defined"


# --- известная дыра: блоки без забора ----------------------------------------


@pytest.mark.parametrize(
    "lines",
    [
        ["    99 passed, 0 failed", "    exit=0"],
        [f"-     {F}text", "      99 passed, 0 failed"],
    ],
    ids=["indented_block", "indented_code_in_list_item"],
)
def test_indented_code_block_is_not_recognised(repo, lines):
    """FG3: так задумано (раздел 7). Менять это поведение — осознанно, вместе с разделом 7."""
    result = report_case(repo, "текст", "", *lines)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=1 protected=0 red=0"
    assert result.code == 0


def test_name_in_indented_code_block_is_checked_as_text(repo):
    repo.base()
    repo.write("docs/n.md", "текст", "", "    `ghost_indented()`")

    assert blind.check(repo).findings == [("name", "docs/n.md", 3)]


@pytest.mark.parametrize("name", ["quote", "dash"])
def test_fence_on_the_line_that_ends_a_container_is_opened(repo, name):
    first, rest = CONTAINERS[name]

    result = report_case(repo, f"{first}{F}output log=02.txt", f"{rest}line-1", f"{F}text", "x", F)

    assert result.findings == [("quote", REPORT, 5)]
    assert result.count("quotes") == 2
