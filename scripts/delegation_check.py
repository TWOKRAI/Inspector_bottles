"""Предварительная проверка сдачи внешнего исполнителя.

Правила, формат строки находки, счётчики и коды выхода — раздел 7 задания
``docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md``.

    python scripts/delegation_check.py --base <ref> [--repo <дерево>] [--reports <папка>]
                                       [--protect <путь>]... [--allow <путь>]...

Код 0 — находок нет, 1 — есть, 2 — неверные аргументы или ошибка git (сообщение в stderr).

``--allow`` снимает защиту ``frozen`` с поддерева: для потоков, которым задание разрешает менять файлы
в защищённом корне (например ``Services/journal``). Список ``--allow`` обязан совпадать с разделом FILES задания
и перечисляется в отчёте сдачи.

Внимание: правило ``readme`` ЗАПУСКАЕТ python-блоки из изменённых ``README.md``.

Блоки кода для всех правил — только блоки с забором, в том числе за ``>`` и на строке пункта списка. Дыра: блок
отступом в 4 пробела без забора не распознаётся — вывод, вставленный так, правило ``quote`` не увидит.

Это не вердикт: неверный номер строки, ложь в пересказе и поддельный лог скрипт не ловит.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath, PureWindowsPath

DEFAULT_REPORTS = "docs/reports/camera-prep-delegation"
README_TIMEOUT_S = 60

PROTECTED = (
    "scripts/delegation_check.py",
    "scripts/tests/test_delegation_check.py",
    "scripts/machine_gate.sh",
    "scripts/machine_gate_timed.txt",
    "scripts/machine_gate_tests",
    "scripts/validate.py",
    "CLAUDE.md",
    ".claude",
    "plans",
    "pyproject.toml",
    "uv.lock",
    ".pre-commit-config.yaml",
    ".sentrux",
    "Services",
    "Plugins",
    "multiprocess_prototype/app.yaml",
    "multiprocess_prototype/recipes/hikvision_letter_robot.yaml",
    "backend_ctl/tests/test_camera_stand_probe.py",
    "backend_ctl/tests/test_camera_stand_probe_readers.py",
    "multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py",
    "docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md",
)

# Языки блоков отчёта, которые правило quote пропускает.
COMMAND_LANGS = frozenset({"bash", "sh", "python", "py", "yaml", "diff", "powershell"})
# Файлы проверяющего прямо в папке отчётов: ни name, ни quote их не смотрят.
REVIEWER_FILES = ("draft-review*.md", "check-*.md")

# У забора из обратных кавычек в строке языка обратных кавычек быть не может (иначе это код внутри строки).
_FENCE = re.compile(r"^(\s*)(`{3,}(?=[^`]*$)|~{3,})(.*)$")
# Контейнеры markdown перед забором: маркер цитаты и маркер пункта списка (после 5+ пробелов — уже код отступом).
_QUOTE = re.compile(r"[ \t]*>[ \t]?")
_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]{1,4}(?![ \t])")
_BACKTICKS = re.compile(r"`+")
_LINK = r"[^\W\d]\w*(?:\([^()]*\))?"
_CHAIN = re.compile(rf"{_LINK}(?:\.{_LINK})*")
_LAST_LINK = re.compile(r"([^\W\d]\w*)(\([^()]*\))?\Z")
_CAMEL = re.compile(r"[A-Z][a-z0-9]+[A-Z]\w*")
_OUTPUT_INFO = re.compile(r"output\s+log=(\S+)")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


class GitError(Exception):
    """git вернул ошибку — код выхода 2."""


@dataclass(frozen=True)
class Finding:
    rule: str
    path: str
    line: int
    detail: str

    def __str__(self) -> str:
        return f"RED {self.rule} {self.path}:{self.line} {self.detail}"


@dataclass(frozen=True)
class Block:
    """Блок кода в markdown. Номера строк с единицы, ``end`` — закрывающий забор (или конец файла)."""

    start: int
    end: int
    info: str
    body: list[str]

    @property
    def lang(self) -> str:
        words = self.info.split()
        return words[0] if words else ""


# --- git и файлы -------------------------------------------------------------


def run_git(root: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=root, capture_output=True)
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)}: код {done.returncode} {message}")
    return done.stdout


def git_list(root: Path, *args: str) -> list[str]:
    """Вывод git с ``-z``: пути как есть, без кавычек и экранирования."""
    return [item.decode("utf-8", "surrogateescape") for item in run_git(root, *args).split(b"\0") if item]


def find_root(start: str) -> Path:
    return Path(run_git(Path(start), "rev-parse", "--show-toplevel").decode("utf-8").rstrip("\r\n"))


def changed_paths(root: Path, merge_base: str) -> tuple[list[str], set[str]]:
    """Все изменённые пути (до рабочего дерева) и отдельно неотслеживаемые неигнорируемые."""
    tracked = git_list(root, "diff", "--name-status", "--no-renames", "-z", merge_base, "--")[1::2]
    untracked = set(git_list(root, "ls-files", "-o", "--exclude-standard", "-z"))
    return sorted(untracked.union(tracked)), untracked


def read_lines(path: Path) -> list[str]:
    """Строки файла, разделитель только ``\\n`` (как считает git); ``\\r`` в конце остаётся."""
    lines = path.read_bytes().decode("utf-8-sig", "replace").split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def added_lines(root: Path, merge_base: str, path: str, untracked: bool) -> set[int]:
    """Номера добавленных строк в новой версии файла."""
    if untracked:
        return set(range(1, len(read_lines(root / path)) + 1))
    diff = run_git(
        root,
        "diff",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--text",
        "-U0",
        merge_base,
        "--",
        f":(literal){path}",
    ).decode("utf-8", "replace")
    added: set[int] = set()
    for start, count in _HUNK.findall(diff):
        added.update(range(int(start), int(start) + int(count or 1)))
    return added


# --- разбор markdown ---------------------------------------------------------


def open_containers(line: str) -> tuple[list[int], str]:
    """Снять маркеры цитаты и пунктов списка в начале строки.

    Возвращает контейнеры снаружи внутрь (0 — цитата, иное число — отступ содержимого пункта) и остаток строки.
    """
    containers: list[int] = []
    while match := _QUOTE.match(line) or _ITEM.match(line):
        containers.append(0 if match.re is _QUOTE else match.end())
        line = line[match.end() :]
    return containers, line


def inside_containers(line: str, containers: list[int]) -> str | None:
    """Строка без префикса контейнеров блока, или None, если контейнер на ней кончился."""
    for width in containers:
        if width == 0:
            match = _QUOTE.match(line)
            if match is None:
                return None
            line = line[match.end() :]
        elif not line.strip():
            line = ""  # пустая строка пункт списка не закрывает
        elif len(line) - len(line.lstrip()) >= width:
            line = line[width:]
        else:
            return None
    return line


def code_blocks(lines: list[str]) -> list[Block]:
    """Блоки с забором, в том числе за ``>`` и на строке пункта списка. Блоки отступом без забора не ищутся."""
    blocks: list[Block] = []
    opened: tuple[int, list[int], int, str, str] | None = None  # строка, контейнеры, отступ, забор, язык
    body: list[str] = []
    for number, raw in enumerate(lines, 1):
        line = raw.rstrip("\r")
        if opened is not None:
            start, containers, indent, fence, info = opened
            inner = inside_containers(line, containers)
            if inner is not None:
                match = _FENCE.match(inner)
                if match and match[2].startswith(fence) and not match[3].strip():
                    blocks.append(Block(start, number, info, body))
                    opened = None
                else:
                    body.append(inner[min(indent, len(inner) - len(inner.lstrip(" "))) :])
                continue
            # Контейнер кончился без закрывающего забора; эта строка разбирается заново.
            blocks.append(Block(start, number - 1, info, body))
            opened = None
        containers, rest = open_containers(line)
        match = _FENCE.match(rest)
        if match:
            opened = (number, containers, len(match[1]), match[2], match[3].strip())
            body = []
    if opened is not None:  # незакрытый забор вне контейнера тянется до конца файла
        blocks.append(Block(opened[0], len(lines), opened[4], body))
    return blocks


def single_backtick_spans(line: str) -> list[str]:
    """Фрагменты в одинарных обратных кавычках; ``двойные`` пропускаются целиком вместе с содержимым."""
    runs = list(_BACKTICKS.finditer(line))
    spans: list[str] = []
    i = 0
    while i < len(runs):
        size = len(runs[i][0])
        close = next((j for j in range(i + 1, len(runs)) if len(runs[j][0]) == size), None)
        if close is None:
            i += 1
            continue
        if size == 1:
            spans.append(line[runs[i].end() : runs[close].start()])
        i = close + 1
    return spans


def candidate_name(fragment: str) -> str | None:
    """Имя, которое обязано найтись в коде, или None, если фрагмент не кандидат."""
    if not _CHAIN.fullmatch(fragment):
        return None
    last = _LAST_LINK.search(fragment)
    assert last is not None  # цепочка всегда кончается звеном
    name, call = last[1], last[2]
    if call or name.startswith("_") or _CAMEL.fullmatch(name):
        return name
    return None


# --- правила -----------------------------------------------------------------


def name_rule_skips(path: str, reports: str) -> bool:
    pure = PurePosixPath(path)
    if pure.is_relative_to("docs/handoffs"):
        return True
    if not pure.is_relative_to(reports):
        return False
    inside = pure.relative_to(reports).parts
    if len(inside) == 1:
        return any(fnmatchcase(inside[0], mask) for mask in REVIEWER_FILES)
    return inside[0] == "logs"


def python_words(root: Path) -> set[str]:
    words: set[str] = set()
    for path in git_list(root, "ls-files", "-co", "--exclude-standard", "-z", "--", "*.py"):
        file = root / path
        if file.is_file():  # удалённый с диска, но ещё в индексе
            words.update(re.findall(r"\w+", file.read_bytes().decode("utf-8", "replace")))
    return words


def check_names(root: Path, docs: dict[str, set[int]], reports: str) -> tuple[list[Finding], int]:
    candidates: list[tuple[str, int, str]] = []
    for path, added in docs.items():
        if name_rule_skips(path, reports):
            continue
        lines = read_lines(root / path)
        fenced = {n for block in code_blocks(lines) for n in range(block.start, block.end + 1)}
        for number in sorted(added - fenced):
            if number > len(lines):
                continue
            for fragment in single_backtick_spans(lines[number - 1]):
                name = candidate_name(fragment)
                if name:
                    candidates.append((path, number, name))
    if not candidates:
        return [], 0
    words = python_words(root)
    findings = [
        Finding("name", path, number, f"{name}: нет ни в одном *.py")
        for path, number, name in candidates
        if name not in words
    ]
    return findings, len(candidates)


def run_block(root: Path, body: list[str]) -> str | None:
    """Запустить пример из README. None — прошёл, иначе подробность находки."""
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        script = Path(tmp) / "readme_block.py"
        script.write_text("\n".join(body) + "\n", encoding="utf-8")
        errors = Path(tmp) / "stderr.txt"
        # stderr в файл, а не в канал: внук примера с открытым каналом не подвесит срок.
        with errors.open("wb") as sink:
            try:
                done = subprocess.run(
                    [sys.executable, str(script)],
                    cwd=root,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=sink,
                    timeout=README_TIMEOUT_S,
                )
            except subprocess.TimeoutExpired:
                return "timeout"
        if done.returncode == 0:
            return None
        tail = errors.read_bytes().decode("utf-8", "replace").strip().splitlines()
        return tail[-1].strip() if tail else f"код {done.returncode}, stderr пуст"


def check_readmes(root: Path, docs: dict[str, set[int]]) -> tuple[list[Finding], int]:
    findings: list[Finding] = []
    ran = 0
    for path, added in docs.items():
        if PurePosixPath(path).name != "README.md":
            continue
        for block in code_blocks(read_lines(root / path)):
            if block.lang not in ("python", "py") or added.isdisjoint(range(block.start, block.end + 1)):
                continue
            ran += 1
            detail = run_block(root, block.body)
            if detail is not None:
                findings.append(Finding("readme", path, block.start, detail))
    return findings, ran


def quote_error(root: Path, reports: str, name: str, body: list[str], tracked: set[str]) -> str | None:
    """Почему цитата не подтверждается логом, или None."""
    windows = PureWindowsPath(name)
    if windows.anchor or ".." in windows.parts:
        return f"{name}: имя лога с '..' или абсолютное"
    log = (PurePosixPath(reports) / "logs" / name).as_posix()
    if not (root / log).is_file():
        return f"{name}: лога нет"
    if log not in tracked:
        return f"{name}: лог не отслеживается git"
    quoted = [line.rstrip(" \r") for line in body]
    if not any(line and line != "..." for line in quoted):
        return f"{name}: пустая цитата"
    printed = [line.rstrip(" \r") for line in read_lines(root / log)]
    pieces: list[list[str]] = [[]]
    for line in quoted:
        if line == "...":
            pieces.append([])
        else:
            pieces[-1].append(line)
    position = 0
    for piece in filter(None, pieces):
        size = len(piece)
        found = next((i for i in range(position, len(printed) - size + 1) if printed[i : i + size] == piece), None)
        if found is None:
            return f"{name}: нет в логе подряд и по порядку, кусок со строки {piece[0]!r}"
        position = found + size
    return None


def check_quotes(root: Path, reports: str) -> tuple[list[Finding], int]:
    findings: list[Finding] = []
    quotes = 0
    tracked = set(git_list(root, "ls-files", "-z", "--", f":(literal){reports}"))
    folder = root / reports
    for file in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        if not file.is_file() or any(fnmatchcase(file.name, mask) for mask in REVIEWER_FILES):
            continue
        path = (PurePosixPath(reports) / file.name).as_posix()
        for block in code_blocks(read_lines(file)):
            if block.lang in COMMAND_LANGS:
                continue
            output = _OUTPUT_INFO.fullmatch(block.info)
            if output is None:
                findings.append(Finding("quote", path, block.start, f"язык блока '{block.info}' не разрешён"))
                continue
            quotes += 1
            error = quote_error(root, reports, output[1], block.body, tracked)
            if error:
                findings.append(Finding("quote", path, block.start, error))
    if quotes == 0:
        findings.append(Finding("quote", reports, 0, "нет ни одной цитаты output"))
    return findings, quotes


def check_frozen(changed: list[str], protected: list[str], allowed: list[str] = []) -> list[Finding]:
    return [
        Finding("frozen", path, 0, "изменён защищённый файл")
        for path in changed
        if any(PurePosixPath(path).is_relative_to(guard) for guard in protected)
        and not any(PurePosixPath(path).is_relative_to(ok) for ok in allowed)
    ]


# --- запуск ------------------------------------------------------------------


def tree_path(value: str) -> str:
    """Путь от корня дерева в виде git. Абсолютный или с '..' молча ничего бы не защитил — это ошибка."""
    windows = PureWindowsPath(value)
    if not value or windows.anchor or ".." in windows.parts:
        raise argparse.ArgumentTypeError(f"нужен путь от корня дерева без '..': {value!r}")
    return windows.as_posix()


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Предварительная проверка сдачи внешнего исполнителя.", allow_abbrev=False
    )
    parser.add_argument("--base", required=True, help="ref, от merge-base с которым считаются изменения")
    parser.add_argument("--repo", help="дерево (по умолчанию — корень git текущей папки)")
    parser.add_argument("--reports", type=tree_path, default=DEFAULT_REPORTS, help="папка отчётов от корня дерева")
    parser.add_argument("--protect", type=tree_path, action="append", default=[], help="ещё один защищённый путь")
    parser.add_argument(
        "--allow",
        type=tree_path,
        action="append",
        default=[],
        help="снять защиту frozen с поддерева, разрешённого заданием",
    )
    return parser.parse_args(argv)


def check(args: argparse.Namespace) -> tuple[list[Finding], str]:
    root = find_root(args.repo or ".")
    merge_base = run_git(root, "merge-base", "--end-of-options", args.base, "HEAD").decode("ascii").strip()
    changed, untracked = changed_paths(root, merge_base)
    docs = {
        path: added_lines(root, merge_base, path, path in untracked)
        for path in changed
        if path.endswith(".md") and (root / path).is_file()
    }
    name_findings, names = check_names(root, docs, args.reports)
    quote_findings, quotes = check_quotes(root, args.reports)
    frozen_findings = check_frozen(changed, [*PROTECTED, *args.protect], args.allow)
    # Примеры из README — последними: чужой код не должен менять то, что читают остальные правила.
    readme_findings, blocks = check_readmes(root, docs)
    findings = [*name_findings, *readme_findings, *quote_findings, *frozen_findings]
    summary = (
        f"delegation_check: docs={len(docs)} names={names} readme_blocks={blocks} "
        f"quotes={quotes} protected={len(frozen_findings)} red={len(findings)}"
    )
    return findings, summary


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = parse_args(argv)  # неверные аргументы: argparse сам пишет в stderr и выходит с кодом 2
    try:
        findings, summary = check(args)
    except (GitError, OSError) as error:
        print(f"delegation_check: ошибка: {error}", file=sys.stderr)
        return 2
    for finding in findings:
        print(finding)
    print(summary)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
