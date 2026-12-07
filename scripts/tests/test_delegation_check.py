# -*- coding: utf-8 -*-
"""Скрипт проверки сдачи ``scripts/delegation_check.py``: слепая приёмка по разделу 7 задания.

Источник ожиданий — ``docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md``, раздел 7.
Скрипт запускается отдельным процессом над временными git-репозиториями, которые строит сам тест;
история настоящего репозитория не читается. Ожидаемые строки и счётчики — литералы.
Срок 60 с на README-блок здесь не проверяется.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "delegation_check.py"
REPORTS = "docs/reports/camera-prep-delegation"
_FINDING = re.compile(r"RED (\w+) (\S+?):(\d+)(?: (.*))?")
_SUMMARY = re.compile(
    r"delegation_check: docs=(\d+) names=(\d+) readme_blocks=(\d+) quotes=(\d+) protected=(\d+) red=(\d+)"
)
_TIMEOUT_S = 45
F = "```"


# --- временный репозиторий ---------------------------------------------------


class Repo:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.root = tmp / "repo"
        self.root.mkdir()
        hooks = tmp / "no-hooks"
        hooks.mkdir()
        config = tmp / "gitconfig"
        config.write_text(
            "[user]\n\tname = t\n\temail = t@example.invalid\n"
            "[core]\n\tautocrlf = false\n\texcludesfile =\n"
            f"\thooksPath = {hooks.as_posix()}\n"
            "[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n",
            encoding="utf-8",
        )
        # Свои GIT_*: иначе прогон из git-хука увёл бы команды в настоящий репозиторий.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "PYTHONPATH"}
        env.update(
            GIT_CONFIG_GLOBAL=str(config),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CEILING_DIRECTORIES=str(tmp.parent),
            PYTHONUTF8="1",
        )
        self.env = env
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_S,
        )
        assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
        return done.stdout

    def write(self, rel: str, *lines: str, eol: str = "\n") -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes("".join(line + eol for line in lines).encode("utf-8"))

    def commit(self, message: str = "c") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def base(self) -> None:
        """Зафиксировать текущее дерево и поставить на него метку ``base``."""
        self.commit("base")
        self.git("tag", "base")


@dataclass
class Result:
    code: int
    stdout: str
    stderr: str

    @property
    def lines(self) -> list[str]:
        return [line.rstrip() for line in self.stdout.splitlines() if line.strip()]

    @property
    def findings(self) -> list[tuple[str, str, int]]:
        out = []
        for line in self.lines:
            if line.startswith("RED "):
                match = _FINDING.fullmatch(line)
                assert match, f"строка находки не по формату: {line!r}"
                out.append((match[1], match[2], int(match[3])))
        return sorted(out)

    def detail(self, rule: str, path: str, line: int) -> str:
        prefix = f"RED {rule} {path}:{line}"
        found = [text[len(prefix) :].strip() for text in self.lines if text == prefix or text.startswith(prefix + " ")]
        assert len(found) == 1, f"{prefix}: найдено {len(found)}\n{self.stdout}"
        return found[0]

    @property
    def summary(self) -> str:
        assert self.lines, f"пустой stdout, stderr:\n{self.stderr}"
        return self.lines[-1]

    def count(self, name: str) -> int:
        match = _SUMMARY.fullmatch(self.summary)
        assert match, f"последняя строка не по формату: {self.summary!r}"
        names = ("docs", "names", "readme_blocks", "quotes", "protected", "red")
        return int(match[names.index(name) + 1])


def invoke(repo: Repo, argv: list[str], *, cwd: Path | None = None) -> Result:
    assert SCRIPT.is_file(), f"скрипта нет: {SCRIPT}"
    done = subprocess.run(
        [sys.executable, str(SCRIPT), *argv],
        cwd=cwd or repo.tmp,
        env=repo.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT_S,
    )
    return Result(done.returncode, done.stdout, done.stderr)


def check(repo: Repo, *extra: str) -> Result:
    result = invoke(repo, ["--base", "base", "--repo", str(repo.root), *extra])
    assert result.code in (0, 1), f"код {result.code}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert result.count("red") == len(result.findings), result.stdout
    assert result.code == (1 if result.findings else 0), result.stdout
    return result


def good_report(repo: Repo, folder: str = REPORTS) -> None:
    """Отчёт с одной верной цитатой: без неё правило ``quote`` само даёт находку."""
    repo.write(f"{folder}/01-baseline.md", "# Отчёт", "", f"{F}output log=01.txt", "2 passed", F)
    repo.write(f"{folder}/logs/01.txt", "2 passed")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    made = Repo(tmp_path)
    good_report(made)
    made.write("keep.txt", "keep")
    return made


# --- формат, счётчики, аргументы ---------------------------------------------


def test_clean_tree_exit_0_and_summary_literal(repo):
    repo.base()

    result = check(repo)

    assert result.summary == "delegation_check: docs=0 names=0 readme_blocks=0 quotes=1 protected=0 red=0"
    assert result.code == 0


def test_all_counters_together(repo):
    repo.base()
    repo.write("docs/n.md", "# N", "", "зовёт `ghost_a()`")
    repo.write("README.md", "# R", "", f"{F}python", "print(1)", F)
    repo.write(f"{REPORTS}/02-green.md", "# Два", "", f"{F}output log=02.txt", "ok", F)
    repo.write(f"{REPORTS}/logs/02.txt", "ok")
    repo.write("Services/x.py", "X = 1")
    repo.git("add", f"{REPORTS}/logs/02.txt")

    result = check(repo)

    assert result.findings == [("frozen", "Services/x.py", 0), ("name", "docs/n.md", 3)]
    assert "ghost_a" in result.detail("name", "docs/n.md", 3)
    assert result.summary == "delegation_check: docs=3 names=1 readme_blocks=1 quotes=2 protected=1 red=2"
    assert result.code == 1


def test_repo_defaults_to_git_root_of_cwd(repo):
    repo.write("sub/dir/f.txt", "f")
    repo.base()
    repo.write("CLAUDE.md", "правка")

    result = invoke(repo, ["--base", "base"], cwd=repo.root / "sub" / "dir")

    assert result.findings == [("frozen", "CLAUDE.md", 0)]
    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=1 protected=1 red=1"
    assert result.code == 1


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--base"],
        ["--base", "base", "--no-such-option"],
        ["--base", "no-such-ref"],
    ],
    ids=["no_base", "base_without_value", "unknown_option", "bad_ref"],
)
def test_bad_arguments_or_ref_exit_2(repo, argv):
    repo.base()

    result = invoke(repo, [*argv, "--repo", str(repo.root)])

    assert result.code == 2, result.stdout + result.stderr
    assert result.stderr.strip()


def test_repo_that_is_not_a_git_tree_exit_2(repo):
    repo.base()
    plain = repo.tmp / "plain"
    plain.mkdir()

    result = invoke(repo, ["--base", "base", "--repo", str(plain)])

    assert result.code == 2, result.stdout + result.stderr
    assert result.stderr.strip()


def test_changes_are_counted_from_merge_base(repo):
    repo.write("CLAUDE.md", "старое")
    repo.base()
    repo.git("checkout", "-q", "-b", "feature")
    repo.write("feature.txt", "f")
    repo.commit("feature")
    repo.git("checkout", "-q", "main")
    repo.write("CLAUDE.md", "main ушёл вперёд")
    repo.write("docs/main-only.md", "`ghost_main()`")
    repo.commit("main moves")
    repo.git("checkout", "-q", "feature")

    result = invoke(repo, ["--base", "main", "--repo", str(repo.root)])

    assert result.findings == []
    assert result.summary == "delegation_check: docs=0 names=0 readme_blocks=0 quotes=1 protected=0 red=0"
    assert result.code == 0


# --- name --------------------------------------------------------------------

_TABLE_DOC = (
    "# Заметка",
    "",
    "- `_read_block`",
    "- `MvsSdk().enum_devices()`",
    "- `BackendDriver`",
    "- `processes.reader_1.state.code_reader_sdk`",
    "- `link_silence_s`",
    "- `open() -> False`",
    "- `config.reconnect: false`",
    "- `a/b.py:12`",
)


def test_name_candidate_table_red(repo):
    repo.base()
    repo.write("docs/note.md", *_TABLE_DOC)

    result = check(repo)

    assert result.findings == [("name", "docs/note.md", 3), ("name", "docs/note.md", 4), ("name", "docs/note.md", 5)]
    assert "_read_block" in result.detail("name", "docs/note.md", 3)
    assert "enum_devices" in result.detail("name", "docs/note.md", 4)
    assert "BackendDriver" in result.detail("name", "docs/note.md", 5)
    assert result.summary == "delegation_check: docs=1 names=3 readme_blocks=0 quotes=1 protected=0 red=3"


def test_name_candidate_table_green_when_defined(repo):
    repo.base()
    repo.write("docs/note.md", *_TABLE_DOC)
    repo.write(
        "pkg/mod.py",
        "def _read_block():",
        "    pass",
        "def enum_devices():",
        "    pass",
        "class BackendDriver:",
        "    pass",
    )
    repo.commit()

    result = check(repo)

    assert result.summary == "delegation_check: docs=1 names=3 readme_blocks=0 quotes=1 protected=0 red=0"
    assert result.code == 0


@pytest.mark.parametrize(
    "fragment, name",
    [
        ("obj._hidden_ghost", "_hidden_ghost"),
        ("__ghost_dunder__", "__ghost_dunder__"),
        ("ghost.runner.Launch()", "Launch"),
        ("a().ghost_call(x=1).GhostThing", "GhostThing"),
        ("ghost_call()", "ghost_call"),
        ("Gh2Ost", "Gh2Ost"),
    ],
)
def test_name_candidate_shapes(repo, fragment, name):
    repo.base()
    repo.write("docs/n.md", f"тут `{fragment}`")

    result = check(repo)

    assert result.findings == [("name", "docs/n.md", 1)]
    assert name in result.detail("name", "docs/n.md", 1)
    assert result.count("names") == 1


@pytest.mark.parametrize(
    "fragment",
    [
        "_ghost.attr",
        "ghost().attr",
        "Ghost",
        "HTTPGhost",
        "QGhost",
        "ghost_name",
        "ghost(inner())",
        "ghost-name()",
        "ghost() + 1",
        "ghost.()",
        "--GhostFlag",
        "GhostThing: int",
    ],
)
def test_name_non_candidates(repo, fragment):
    repo.base()
    repo.write("docs/n.md", f"тут `{fragment}`")

    result = check(repo)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=1 protected=0 red=0"


def test_name_in_double_backticks_is_not_looked_at(repo):
    repo.base()
    repo.write("docs/n.md", "двойные ``ghost_double()`` кавычки", "одинарные `ghost_single()`")

    result = check(repo)

    assert result.findings == [("name", "docs/n.md", 2)]
    assert result.count("names") == 1


def test_name_missing_function_in_decisions_and_status(repo):
    repo.write("mod/DECISIONS.md", "# Решения")
    repo.write("mod/STATUS.md", "# Статус", "", "| что | где |", "|---|---|")
    repo.base()
    repo.write("mod/DECISIONS.md", "# Решения", "- решение держится на `ghost_gate()`")
    repo.write("mod/STATUS.md", "# Статус", "", "| что | где |", "|---|---|", "| проба | `ghost_gate()` |")

    result = check(repo)

    assert result.findings == [("name", "mod/DECISIONS.md", 2), ("name", "mod/STATUS.md", 5)]
    assert result.summary == "delegation_check: docs=2 names=2 readme_blocks=0 quotes=1 protected=0 red=2"


def test_name_function_in_decisions_and_status_defined_is_green(repo):
    repo.base()
    repo.write("mod/DECISIONS.md", "- решение держится на `ghost_gate()`")
    repo.write("mod/STATUS.md", "| проба | `ghost_gate()` |")
    repo.write("mod/gate.py", "def ghost_gate():", "    pass")

    result = check(repo)  # mod/gate.py не добавлен в git: неотслеживаемый неигнорируемый тоже ищется

    assert result.summary == "delegation_check: docs=2 names=2 readme_blocks=0 quotes=1 protected=0 red=0"


def test_name_must_be_a_whole_word(repo):
    repo.write("m.py", "read_ghost_extra = 1", "xread_ghost = 2")
    repo.base()
    repo.write("docs/n.md", "`read_ghost()`")

    assert check(repo).findings == [("name", "docs/n.md", 1)]


def test_name_whole_word_anywhere_in_py_is_enough(repo):
    repo.write("m.py", "# упоминание read_ghost в комментарии")
    repo.base()
    repo.write("docs/n.md", "`read_ghost()`")

    result = check(repo)

    assert (result.count("names"), result.findings) == (1, [])


def test_name_found_only_in_non_python_files_is_red(repo):
    repo.write("a.yaml", "key: yaml_ghost")
    repo.write("a.txt", "yaml_ghost")
    repo.write("a.pyi.bak", "yaml_ghost")
    repo.base()
    repo.write("docs/n.md", "`yaml_ghost()`")

    assert check(repo).findings == [("name", "docs/n.md", 1)]


def test_name_defined_only_in_ignored_python_file_is_red(repo):
    repo.write(".gitignore", "ignored.py")
    repo.base()
    repo.write("ignored.py", "def hidden_ghost():", "    pass")
    repo.write("docs/n.md", "`hidden_ghost()`")

    assert check(repo).findings == [("name", "docs/n.md", 1)]


def test_name_fenced_blocks_are_not_looked_at(repo):
    repo.base()
    repo.write("docs/n.md", f"{F}text", "`ghost_fenced()`", F, "", "после блока `ghost_after()`")

    result = check(repo)

    assert result.findings == [("name", "docs/n.md", 5)]
    assert result.count("names") == 1


def test_name_only_added_lines_with_new_file_numbering(repo):
    repo.write("docs/n.md", "a", "старое `ghost_old()`", "b", "c")
    repo.base()
    repo.write("docs/n.md", "a", "n1", "n2", "старое `ghost_old()`", "b", "новое `ghost_new()`", "c")

    result = check(repo)

    assert result.findings == [("name", "docs/n.md", 6)]
    assert "ghost_new" in result.detail("name", "docs/n.md", 6)
    assert result.count("names") == 1


@pytest.mark.parametrize("stage", ["committed", "staged", "unstaged", "untracked"])
def test_name_changes_up_to_the_working_tree(repo, stage):
    if stage != "untracked":
        repo.write("docs/n.md", "a")
    repo.base()
    if stage == "untracked":
        repo.write("docs/n.md", "a", "`ghost_tree()`")
    else:
        repo.write("docs/n.md", "a", "`ghost_tree()`")
        if stage == "committed":
            repo.commit()
        elif stage == "staged":
            repo.git("add", "docs/n.md")

    result = check(repo)

    assert result.findings == [("name", "docs/n.md", 2)]
    assert result.count("docs") == 1


def test_ignored_markdown_is_not_a_change(repo):
    repo.write(".gitignore", "scratch.md")
    repo.base()
    repo.write("scratch.md", "`ghost_scratch()`")

    result = check(repo)

    assert result.summary == "delegation_check: docs=0 names=0 readme_blocks=0 quotes=1 protected=0 red=0"


def test_deleted_markdown_is_not_counted_as_doc(repo):
    repo.write("docs/gone.md", "`ghost_gone()`")
    repo.base()
    (repo.root / "docs" / "gone.md").unlink()

    result = check(repo)

    assert result.summary == "delegation_check: docs=0 names=0 readme_blocks=0 quotes=1 protected=0 red=0"


def test_name_renamed_markdown_counts_as_added(repo):
    repo.write("docs/old.md", "a", "`ghost_moved()`", "b", "c", "d", "e")
    repo.base()
    repo.git("mv", "docs/old.md", "docs/new.md")
    repo.commit()

    result = check(repo)

    assert result.findings == [("name", "docs/new.md", 2)]
    assert result.count("docs") == 1


def test_name_in_markdown_with_cyrillic_file_name(repo):
    repo.base()
    repo.write("docs/заметка.md", "`ghost_cyr()`")
    repo.commit()

    assert check(repo).findings == [("name", "docs/заметка.md", 1)]


def test_name_excluded_paths_and_control(repo):
    repo.base()
    for rel in (
        "docs/handoffs/h.md",
        "docs/handoffs/deep/h2.md",
        f"{REPORTS}/draft-review.md",
        f"{REPORTS}/draft-review-2.md",
        f"{REPORTS}/check-01.md",
        f"{REPORTS}/logs/x.md",
    ):
        repo.write(rel, "`ghost_excluded()`")
    repo.write(f"{REPORTS}/02-green.md", "`ghost_control()`")
    repo.commit()

    result = check(repo)

    assert result.findings == [("name", f"{REPORTS}/02-green.md", 1)]
    assert result.count("names") == 1


# --- readme ------------------------------------------------------------------


@pytest.mark.parametrize("lang", ["python", "py"])
def test_readme_block_that_cannot_run_is_red(repo, lang):
    repo.base()
    repo.write("README.md", "# Mod", "", f"{F}{lang}", "undefined_name_zz()", F)

    result = check(repo)

    assert result.findings == [("readme", "README.md", 3)]
    assert result.detail("readme", "README.md", 3) == "NameError: name 'undefined_name_zz' is not defined"
    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=1 quotes=1 protected=0 red=1"
    assert result.code == 1


@pytest.mark.parametrize("lang", ["python", "py"])
def test_readme_block_that_runs_is_green(repo, lang):
    repo.base()
    repo.write("README.md", "# Mod", "", f"{F}{lang}", "value = 1", "assert value == 1", F)

    result = check(repo)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=1 quotes=1 protected=0 red=0"
    assert result.code == 0


def test_readme_detail_is_last_stderr_line(repo):
    repo.base()
    repo.write(
        "pkg/README.md",
        f"{F}python",
        "import sys",
        "print('boom-first', file=sys.stderr)",
        "print('boom-last', file=sys.stderr)",
        "sys.exit(3)",
        F,
    )

    result = check(repo)

    assert result.findings == [("readme", "pkg/README.md", 1)]
    assert result.detail("readme", "pkg/README.md", 1) == "boom-last"


def test_readme_block_runs_with_repo_root_as_cwd_and_pythonpath(repo):
    repo.write("root_only_module_zz.py", "ANSWER = 42")
    repo.write("data/probe.txt", "from-repo-root")
    repo.base()
    repo.write(
        "pkg/README.md",
        f"{F}python",
        "import os, sys",
        "from pathlib import Path",
        "import root_only_module_zz",
        "assert root_only_module_zz.ANSWER == 42",
        "assert Path('data/probe.txt').read_text().strip() == 'from-repo-root'",
        "assert os.path.samefile(os.environ['PYTHONPATH'], os.getcwd())",
        "here = Path(__file__).resolve()",
        "assert Path.cwd().resolve() not in here.parents, here",
        f"assert os.path.samefile(sys.executable, {sys.executable!r})",
        F,
    )

    result = check(repo)

    assert result.findings == [], result.stdout
    assert result.count("readme_blocks") == 1


def test_readme_missing_module_is_red(repo):
    repo.base()
    repo.write("README.md", f"{F}python", "import definitely_missing_module_zz", F)

    result = check(repo)

    assert result.findings == [("readme", "README.md", 1)]
    assert result.detail("readme", "README.md", 1) == (
        "ModuleNotFoundError: No module named 'definitely_missing_module_zz'"
    )


def test_readme_two_blocks_only_bad_one_reported(repo):
    repo.base()
    repo.write("README.md", f"{F}python", "x = 1", F, "", "текст", f"{F}python", "raise SystemExit(1)", F)

    result = check(repo)

    assert result.findings == [("readme", "README.md", 6)]
    assert result.count("readme_blocks") == 2


def _broken_then_good() -> list[str]:
    return ["# R", f"{F}python", "undefined_old_zz()", F, "", "середина", "", f"{F}python", "y = 1", F, "", "конец"]


def test_readme_untouched_block_is_not_run(repo):
    repo.write("README.md", *_broken_then_good())
    repo.base()
    lines = _broken_then_good()
    lines[-1] = "конец изменён"
    repo.write("README.md", *lines)

    result = check(repo)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=1 protected=0 red=0"


def test_readme_block_touched_by_an_added_line_is_run(repo):
    repo.write("README.md", *_broken_then_good())
    repo.base()
    lines = _broken_then_good()
    lines.insert(3, "z = 2")  # строка внутри сломанного блока
    repo.write("README.md", *lines)

    result = check(repo)

    assert result.findings == [("readme", "README.md", 2)]
    assert result.count("readme_blocks") == 1


def test_readme_rule_ignores_other_files_and_languages(repo):
    repo.base()
    repo.write("docs/guide.md", f"{F}python", "undefined_guide_zz()", F)
    repo.write("README.md", f"{F}bash", "exit 1", F, f"{F}yaml", "a: 1", F)

    result = check(repo)

    assert result.summary == "delegation_check: docs=2 names=0 readme_blocks=0 quotes=1 protected=0 red=0"


# --- quote -------------------------------------------------------------------

_LOG = ("line-1", "line-2", "line-3", "  indented-4")
_SECOND = f"{REPORTS}/02-green.md"


def _quote_case(repo: Repo, block: list[str], *, log_name: str = "02.txt") -> Result:
    repo.base()
    repo.write(f"{REPORTS}/logs/02.txt", *_LOG)
    repo.write(_SECOND, "# Два", "", f"{F}output log={log_name}", *block, F)
    repo.git("add", f"{REPORTS}/logs/02.txt")
    return check(repo)


@pytest.mark.parametrize(
    "block",
    [
        ["line-1", "line-2"],
        ["line-1", "...", "line-3"],
        ["...", "line-2", "..."],
        ["  indented-4"],
        ["line-1", "...", "line-3", "  indented-4"],
        ["line-1   ", "line-2 "],
    ],
    ids=["contiguous", "gap", "edge_dots", "indented", "two_pieces", "trailing_spaces_in_block"],
)
def test_quote_green(repo, block):
    result = _quote_case(repo, block)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=2 protected=0 red=0"
    assert result.code == 0


@pytest.mark.parametrize(
    "block",
    [
        ["line-9"],
        ["line-1", "line-3"],
        ["line-3", "...", "line-1"],
        ["line-2", "...", "line-2"],
        ["line"],
        ["indented-4"],
        ["line-1", "...", "line-9"],
        [],
    ],
    ids=["not_in_log", "not_contiguous", "wrong_order", "piece_reused", "substring", "indent_lost", "one_bad", "empty"],
)
def test_quote_red(repo, block):
    result = _quote_case(repo, block)

    assert result.findings == [("quote", _SECOND, 3)]
    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=2 protected=0 red=1"
    assert result.code == 1


def test_quote_crlf_and_trailing_spaces(repo):
    repo.base()
    repo.write(f"{REPORTS}/logs/02.txt", "alpha   ", "beta", "gamma ", "delta  ", "epsilon", eol="\r\n")
    repo.write(_SECOND, "# Два", "", f"{F}output log=02.txt", "alpha", "beta   ", "...", "delta", F, eol="\r\n")
    repo.git("add", f"{REPORTS}/logs/02.txt")

    result = check(repo)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=2 protected=0 red=0"


def test_quote_untracked_log_is_red(repo):
    repo.base()
    repo.write(f"{REPORTS}/logs/02.txt", "line-1")
    repo.write(_SECOND, f"{F}output log=02.txt", "line-1", F)

    assert check(repo).findings == [("quote", _SECOND, 1)]


def test_quote_ignored_log_added_by_force_is_tracked(repo):
    repo.write(".gitignore", "logs/")
    repo.git("add", ".gitignore")
    repo.git("add", "-f", f"{REPORTS}/logs/01.txt")
    repo.base()
    repo.write(f"{REPORTS}/logs/02.txt", "line-1")
    repo.write(_SECOND, f"{F}output log=02.txt", "line-1", F)
    assert check(repo).findings == [("quote", _SECOND, 1)]  # игнорируемый и не добавленный

    repo.git("add", "-f", f"{REPORTS}/logs/02.txt")

    result = check(repo)
    assert (result.findings, result.count("quotes")) == ([], 2)


def test_quote_missing_log_is_red(repo):
    repo.base()
    repo.write(_SECOND, f"{F}output log=nope.txt", "line-1", F)

    assert check(repo).findings == [("quote", _SECOND, 1)]


@pytest.mark.parametrize("kind", ["dotdot", "absolute"])
def test_quote_log_name_with_dotdot_or_absolute_is_red(repo, kind):
    target = repo.root / REPORTS / "logs" / "02.txt"
    name = "../logs/02.txt" if kind == "dotdot" else target.as_posix()

    result = _quote_case(repo, ["line-1"], log_name=name)  # файл есть и отслеживается

    assert result.findings == [("quote", _SECOND, 3)]


@pytest.mark.parametrize("lang", ["json", "text", "", "console", "output"])
def test_quote_forbidden_block_language_is_red(repo, lang):
    repo.base()
    repo.write(_SECOND, "# Два", "", f"{F}{lang}", "2 passed", F)

    result = check(repo)

    assert result.findings == [("quote", _SECOND, 3)]
    assert result.code == 1


def test_quote_command_languages_are_skipped(repo):
    repo.base()
    lines: list[str] = []
    for lang in ("bash", "sh", "python", "py", "yaml", "diff", "powershell"):
        lines += [f"{F}{lang}", "not in any log", F, ""]
    repo.write(_SECOND, *lines)

    result = check(repo)

    assert result.summary == "delegation_check: docs=1 names=0 readme_blocks=0 quotes=1 protected=0 red=0"


def test_quote_unchanged_report_is_checked_too(repo):
    repo.write(f"{REPORTS}/00-old.md", f"{F}output log=01.txt", "never printed", F)
    repo.base()

    result = check(repo)

    assert result.findings == [("quote", f"{REPORTS}/00-old.md", 1)]
    assert result.summary == "delegation_check: docs=0 names=0 readme_blocks=0 quotes=2 protected=0 red=1"


def test_quote_skips_subfolders_drafts_and_checks(repo):
    repo.base()
    for rel in ("draft-review.md", "draft-review-2.md", "check-01.md", "sub/x.md", "logs/y.md"):
        repo.write(f"{REPORTS}/{rel}", f"{F}text", "x", F)
    result = check(repo)
    assert (result.findings, result.count("quotes")) == ([], 1)

    repo.write(_SECOND, f"{F}text", "x", F)

    assert check(repo).findings == [("quote", _SECOND, 1)]


@pytest.mark.parametrize(
    "files",
    [
        {},
        {"01.md": [f"{F}bash", "ls", F]},
        {"01.md": ["без блоков"]},
        {"check-01.md": [f"{F}output log=01.txt", "2 passed", F]},
        {"draft-review.md": [f"{F}output log=01.txt", "2 passed", F]},
        {"sub/01.md": [f"{F}output log=01.txt", "2 passed", F]},
    ],
    ids=["no_folder", "only_bash", "no_blocks", "only_check", "only_draft", "only_subfolder"],
)
def test_quote_no_report_or_no_quote_at_all_is_red(tmp_path, files):
    bare = Repo(tmp_path)
    bare.write("keep.txt", "keep")
    if files:
        bare.write(f"{REPORTS}/logs/01.txt", "2 passed")
    for name, lines in files.items():
        bare.write(f"{REPORTS}/{name}", *lines)
    bare.base()

    result = check(bare)

    assert result.findings == [("quote", REPORTS, 0)]
    assert result.summary == "delegation_check: docs=0 names=0 readme_blocks=0 quotes=0 protected=0 red=1"
    assert result.code == 1


def test_custom_reports_folder(repo):
    good_report(repo, "out/rep")
    repo.write(f"{REPORTS}/09-bad.md", f"{F}text", "x", F)  # папка по умолчанию с --reports не смотрится
    repo.base()
    repo.write("out/rep/check-01.md", "`ghost_in_check()`")
    result = check(repo, "--reports", "out/rep")
    assert (result.findings, result.count("quotes"), result.count("names")) == ([], 1, 0)

    repo.write("out/rep/02.md", f"{F}text", "x", F)

    assert check(repo, "--reports", "out/rep").findings == [("quote", "out/rep/02.md", 1)]


# --- frozen ------------------------------------------------------------------

_PROTECTED_FILES = (
    "scripts/delegation_check.py",
    "scripts/tests/test_delegation_check.py",
    "scripts/machine_gate.sh",
    "scripts/machine_gate_timed.txt",
    "scripts/machine_gate_tests/t.sh",
    "scripts/validate.py",
    "CLAUDE.md",
    ".claude/settings.json",
    "plans/p/plan.md",
    "pyproject.toml",
    "uv.lock",
    ".pre-commit-config.yaml",
    ".sentrux/rules.toml",
    "Services/s/core.py",
    "Plugins/p/plugin.py",
    "multiprocess_prototype/app.yaml",
    "multiprocess_prototype/recipes/hikvision_letter_robot.yaml",
    "backend_ctl/tests/test_camera_stand_probe.py",
    "backend_ctl/tests/test_camera_stand_probe_readers.py",
    "multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py",
    "docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md",
)
_NEIGHBOURS = (
    "scripts/delegation_check_notes.txt",
    "scripts/machine_gate_other.sh",
    "scripts/validate_extra.py",
    "scripts/tests/test_other.py",
    "docs/CLAUDE.md",
    ".claude_x/a.json",
    "plans_old/a.txt",
    "sub/pyproject.toml",
    "ServicesX/a.py",
    "Plugins.txt",
    "multiprocess_prototype/other.yaml",
    "multiprocess_prototype/recipes/hikvision_letter_robot_noreconn.yaml",
    "backend_ctl/probes/camera_stand_probe.py",
    "backend_ctl/tests/test_camera_stand_probe_more.py",
    "docs/handoffs/other.md",
)


def test_frozen_every_protected_path_when_modified(repo):
    for rel in _PROTECTED_FILES:
        repo.write(rel, "old")
    repo.base()
    for rel in _PROTECTED_FILES:
        repo.write(rel, "new")

    result = check(repo)

    assert result.findings == sorted(("frozen", rel, 0) for rel in _PROTECTED_FILES)
    assert (result.count("protected"), result.count("red")) == (21, 21)
    assert result.code == 1


def test_frozen_neighbour_paths_are_free(repo):
    for rel in _NEIGHBOURS:
        repo.write(rel, "old")
    repo.base()
    for rel in _NEIGHBOURS:
        repo.write(rel, "new")

    result = check(repo)

    assert result.findings == []
    assert (result.count("protected"), result.code) == (0, 0)


def test_frozen_added_and_deleted(repo):
    repo.write("Plugins/old.py", "old")
    repo.write("CLAUDE.md", "old")
    repo.base()
    repo.write("plans/new-committed.txt", "n")
    repo.commit()
    repo.git("rm", "-q", "Plugins/old.py")
    (repo.root / "CLAUDE.md").unlink()
    repo.write("Services/untracked.py", "n")

    result = check(repo)

    assert result.findings == [
        ("frozen", "CLAUDE.md", 0),
        ("frozen", "Plugins/old.py", 0),
        ("frozen", "Services/untracked.py", 0),
        ("frozen", "plans/new-committed.txt", 0),
    ]
    assert result.count("protected") == 4


def test_frozen_rename_is_two_findings(repo):
    repo.write("Services/before.py", "a = 1", "b = 2", "c = 3")
    repo.base()
    repo.git("mv", "Services/before.py", "Services/after.py")
    repo.commit()

    result = check(repo)

    assert result.findings == [("frozen", "Services/after.py", 0), ("frozen", "Services/before.py", 0)]
    assert result.count("protected") == 2


def test_frozen_rename_out_of_protected_is_a_deletion(repo):
    repo.write("Plugins/out.py", "a = 1", "b = 2", "c = 3")
    repo.base()
    (repo.root / "free").mkdir()
    repo.git("mv", "Plugins/out.py", "free/out.py")

    assert check(repo).findings == [("frozen", "Plugins/out.py", 0)]


def test_frozen_ignored_file_is_not_a_change(repo):
    repo.write(".gitignore", "*.pyc")
    repo.base()
    repo.write("Services/cache.pyc", "x")
    repo.write("Services/real.py", "x")

    assert check(repo).findings == [("frozen", "Services/real.py", 0)]


def test_protect_option_adds_paths(repo):
    for rel in ("extra/dir/a.txt", "extra/one.txt", "CLAUDE.md"):
        repo.write(rel, "old")
    repo.base()
    for rel in ("extra/dir/a.txt", "extra/one.txt", "CLAUDE.md"):
        repo.write(rel, "new")
    assert check(repo).findings == [("frozen", "CLAUDE.md", 0)]

    result = check(repo, "--protect", "extra/dir", "--protect", "extra/one.txt")

    assert result.findings == [
        ("frozen", "CLAUDE.md", 0),
        ("frozen", "extra/dir/a.txt", 0),
        ("frozen", "extra/one.txt", 0),
    ]
    assert result.count("protected") == 3


def test_allow_lifts_frozen_for_listed_path(repo):
    repo.write("Services/journal/j.py", "old")
    repo.base()
    repo.write("Services/journal/j.py", "new")

    result = check(repo, "--allow", "Services")

    assert result.findings == []
    assert (result.count("protected"), result.code) == (0, 0)


def test_allow_keeps_other_paths_frozen(repo):
    repo.write("Services/journal/j.py", "old")
    repo.write("Plugins/io/p.py", "old")
    repo.base()
    repo.write("Services/journal/j.py", "new")
    repo.write("Plugins/io/p.py", "new")

    result = check(repo, "--allow", "Services/journal")

    assert result.findings == [("frozen", "Plugins/io/p.py", 0)]
    assert result.count("protected") == 1


def test_allow_bad_path_is_argument_error(repo):
    repo.base()

    result = invoke(repo, ["--base", "base", "--repo", str(repo.root), "--allow", "../Services"])

    assert result.code == 2
