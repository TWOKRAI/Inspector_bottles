"""Тесты опасностей плагина `memory` (task 2.2): свойства, которых слепая приёмка не прибивает.

Предел 2 с на блокировку журнала, атомарность отметки под гонкой, корень worktree без
`MEMORY_PLUGIN_ROOT`, запасная строка из `description`, фильтры и код 2 у `search`, ключи
`memory_archive` / `memory_log_dir`, чистота errors.log. Всё — через настоящую точку входа
(`memory.py` отдельным процессом с таймаутом); каждый корень — временный каталог.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

TREE = Path(__file__).resolve().parents[4]
SCRIPT = TREE / ".claude" / "plugins" / "memory" / "bin" / "memory.py"
HEADER = "Память: ловушки этого вызова — сверь результат до следующего шага"
TIMEOUT = 40.0
_DROP_ENV = {"PYTHONIOENCODING", "PYTHONUTF8", "PYTHONPATH", "PYTHONHOME", "PYTHONWARNINGS", "MEMORY_PLUGIN_ROOT"}


def _env(root: Path | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _DROP_ENV}
    if root is not None:
        env["MEMORY_PLUGIN_ROOT"] = str(root)
    return env


def run(root: Path | None, stdin: bytes, *args: str, script: Path = SCRIPT) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(script), *(args or ("hook",))],
        input=stdin,
        capture_output=True,
        env=_env(root),
        cwd=str(script.parent),
        timeout=TIMEOUT,
        check=False,
    )


def bash(command: str, agent: str | None = None, session: str = "s1") -> bytes:
    payload: dict[str, object] = {
        "hook_event_name": "PreToolUse",
        "session_id": session,
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    if agent is not None:
        payload["agent_id"] = agent
        payload["agent_type"] = "developer"
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def context(proc: subprocess.CompletedProcess[bytes]) -> list[str]:
    """Строки `additionalContext`; пустой stdout — []. Код 0 и пустой stderr — всегда."""
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stderr == b""
    if proc.stdout == b"":
        return []
    return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"].splitlines()


def issued(lines: list[str]) -> list[str]:
    if not lines:
        return []
    assert lines[0] == HEADER
    return [line.rsplit("/", 1)[1] for line in lines[1:]]


def lesson(
    root: Path,
    name: str,
    *,
    directory: str = "docs/claude/memory",
    trap: str | None = "ловушка",
    description: str = "описание",
    commands: str | None = "['git add']",
    module: str = "[]",
    mechanism: str = "[git]",
    role: str = "[]",
) -> Path:
    lines = ["---", f"name: {name}", f'description: "{description}"']
    if trap is not None:
        lines.append(f'trap: "{trap}"')
    if commands is not None:
        lines += ["trigger:", f"  commands: {commands}"]
    lines += [f"module: {module}", f"mechanism: {mechanism}", f"role: {role}", "---", "", "Тело.", ""]
    path = root / directory / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes("\n".join(lines).encode("utf-8"))
    return path


def rows(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "root"
    (base / "docs" / "claude" / "memory").mkdir(parents=True)
    return base


def _lock(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def held(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    _lock(fd)
    state = {"locked": True}

    def release() -> None:
        if state["locked"]:
            _unlock(fd)
            state["locked"] = False

    try:
        yield release
    finally:
        release()
        os.close(fd)


LOG = Path(".claude") / "logs" / "memory"


# ---------------------------------------------------------------------------
# Блокировка журнала: общий предел 2 с и повторные попытки
# ---------------------------------------------------------------------------


def test_foreign_lock_costs_about_two_seconds_not_more(root: Path) -> None:
    lesson(root, "feedback_one")

    with held(root / LOG / "hits.lock"):
        started = time.monotonic()
        lines = context(run(root, bash("git add -A", agent="a")))
        elapsed = time.monotonic() - started

    assert issued(lines) == ["feedback_one.md"]
    assert 1.9 <= elapsed < 5.0, f"вызов занял {elapsed:.2f} с"
    assert rows(root / LOG / "hits.jsonl") == []
    assert " TimeoutError memory.py:" in (root / LOG / "errors.log").read_text(encoding="utf-8")


def test_lock_released_within_the_limit_still_gets_the_row(root: Path) -> None:
    lesson(root, "feedback_one")

    with held(root / LOG / "hits.lock") as release:
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), "hook"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_env(root),
        )
        try:
            assert proc.stdin is not None
            proc.stdin.write(bash("git add -A", agent="a"))
            proc.stdin.close()
            proc.stdin = None
            time.sleep(0.8)  # хук уже стоит в попытках
            release()
            out, err = proc.communicate(timeout=TIMEOUT)
        finally:
            if proc.poll() is None:
                proc.kill()

    assert proc.returncode == 0 and err == b""
    assert out != b""
    assert [row["lesson"] for row in rows(root / LOG / "hits.jsonl")] == ["feedback_one.md"]


# ---------------------------------------------------------------------------
# Отметка «выдан»: атомарность под гонкой
# ---------------------------------------------------------------------------


def test_twelve_racing_calls_of_one_agent_never_issue_a_lesson_twice(root: Path) -> None:
    for letter in "abcde":
        lesson(root, f"feedback_{letter}")
    procs = [
        subprocess.Popen(
            [sys.executable, str(SCRIPT), "hook"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_env(root),
        )
        for _ in range(12)
    ]
    try:
        time.sleep(0.5)
        for proc in procs:
            assert proc.stdin is not None
            proc.stdin.write(bash("git add -A", agent="racer"))
            proc.stdin.close()
            proc.stdin = None
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=TIMEOUT)
            results.append(issued(context(subprocess.CompletedProcess(proc.args, proc.returncode, out, err))))
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()

    every = [name for names in results for name in names]
    assert sorted(every) == ["feedback_a.md", "feedback_b.md", "feedback_c.md", "feedback_d.md", "feedback_e.md"]
    assert all(len(names) <= 3 for names in results)
    assert sorted(str(row["lesson"]) for row in rows(root / LOG / "hits.jsonl")) == sorted(every)
    assert context(run(root, bash("git add -A", agent="racer"))) == []


def test_a_very_long_agent_id_still_gets_a_mark(root: Path) -> None:
    lesson(root, "feedback_one")
    agent = "x" * 400  # имя отметки — хэш: длина ключа не упирается в предел пути Windows

    assert issued(context(run(root, bash("git add -A", agent=agent)))) == ["feedback_one.md"]
    assert context(run(root, bash("git add -A", agent=agent))) == []


# ---------------------------------------------------------------------------
# Корень без MEMORY_PLUGIN_ROOT
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("relative", [False, True], ids=["absolute-gitdir", "relative-gitdir"])
def test_worktree_without_env_uses_the_main_checkout(tmp_path: Path, relative: bool) -> None:
    main = tmp_path / "main"
    worktree = tmp_path / "wt"
    lesson(main, "feedback_main", trap="ловушка main")
    lesson(worktree, "feedback_tree", trap="ловушка дерева")
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    gitdir = "../main/.git/worktrees/wt" if relative else (main / ".git" / "worktrees" / "wt").as_posix()
    (worktree / ".git").write_bytes(f"gitdir: {gitdir}\r\n".encode())
    script = worktree / ".claude" / "plugins" / "memory" / "bin" / "memory.py"
    script.parent.mkdir(parents=True)
    shutil.copy2(SCRIPT, script)

    lines = context(run(None, bash("git add -A", agent="a"), script=script))

    assert lines == [HEADER, "ловушка main → docs/claude/memory/feedback_main.md"]
    assert [row["lesson"] for row in rows(main / LOG / "hits.jsonl")] == ["feedback_main.md"]
    assert not (worktree / LOG).exists()


def test_plain_checkout_without_env_uses_its_own_tree(tmp_path: Path) -> None:
    tree = tmp_path / "plain"
    lesson(tree, "feedback_tree", trap="ловушка дерева")
    (tree / ".git").mkdir()
    script = tree / ".claude" / "plugins" / "memory" / "bin" / "memory.py"
    script.parent.mkdir(parents=True)
    shutil.copy2(SCRIPT, script)

    lines = context(run(None, bash("git add -A", agent="a"), script=script))

    assert lines == [HEADER, "ловушка дерева → docs/claude/memory/feedback_tree.md"]
    assert (tree / LOG / "hits.jsonl").is_file()


# ---------------------------------------------------------------------------
# Строка без trap:
# ---------------------------------------------------------------------------


def test_without_trap_the_line_is_the_first_120_chars_of_description(root: Path) -> None:
    lesson(root, "feedback_long", trap=None, description="а" * 100 + "б" * 50)
    lesson(root, "feedback_short", trap=None, description="короткое описание")

    lines = context(run(root, bash("git add -A", agent="a")))

    assert lines == [
        HEADER,
        "а" * 100 + "б" * 20 + " → docs/claude/memory/feedback_long.md",
        "короткое описание → docs/claude/memory/feedback_short.md",
    ]


# ---------------------------------------------------------------------------
# search: фильтры, предел, код 2
# ---------------------------------------------------------------------------


def search(root: Path, *args: str) -> list[str]:
    proc = run(root, b"", "search", *args)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    lines = proc.stdout.decode("utf-8").splitlines()
    return [] if lines == ["none"] else [Path(line.partition(" — ")[0]).name for line in lines]


def _tagged(root: Path) -> None:
    lesson(root, "feedback_mod_exact", module="[scripts]", mechanism="[git]", description="слово")
    lesson(root, "feedback_mod_sub", module="[scripts/memory]", mechanism="[hooks]", description="слово")
    lesson(root, "feedback_mod_other", module="[scriptsx]", mechanism="[hooks]", role="[teamlead]")
    lesson(root, "feedback_arch", module="[scripts]", mechanism="[hooks]", directory="docs/claude/memory/_archive")


def test_search_module_matches_exact_and_prefix_before_slash(root: Path) -> None:
    _tagged(root)

    assert search(root, "--module", "scripts") == ["feedback_mod_exact.md", "feedback_mod_sub.md", "feedback_arch.md"]
    assert search(root, "--module", "scripts/memory") == ["feedback_mod_sub.md"]


def test_search_mechanism_role_words_and_limit(root: Path) -> None:
    _tagged(root)

    assert search(root, "--mechanism", "hooks") == ["feedback_mod_other.md", "feedback_mod_sub.md", "feedback_arch.md"]
    assert search(root, "--role", "teamlead") == ["feedback_mod_other.md"]
    assert search(root, "слово", "--mechanism", "git") == ["feedback_mod_exact.md"]
    assert search(root, "--mechanism", "hooks", "--limit", "1") == ["feedback_mod_other.md"]
    assert search(root, "--path", "MOD_", "--limit", "2") == ["feedback_mod_exact.md", "feedback_mod_other.md"]


@pytest.mark.parametrize(
    "args",
    [[], ["--path", "mod", "слово"], ["--path", "mod", "--module", "scripts"], ["--path", ""], ["x", "--limit", "0"]],
    ids=["nothing", "path-with-words", "path-with-filter", "empty-stem", "limit-zero"],
)
def test_search_usage_errors_exit_two(root: Path, args: list[str]) -> None:
    _tagged(root)

    proc = run(root, b"", "search", *args)

    assert proc.returncode == 2
    assert proc.stdout == b""


# ---------------------------------------------------------------------------
# Ключи memory_archive и memory_log_dir из _stack.md
# ---------------------------------------------------------------------------


def test_archive_and_log_dir_come_from_stack_md(root: Path) -> None:
    lesson(root, "feedback_live", description="квазар")
    lesson(root, "feedback_in_old", description="квазар", directory="docs/claude/memory/old")
    lesson(root, "feedback_in_default", description="квазар", directory="docs/claude/memory/_archive")
    stack = root / ".claude" / "modes" / "_stack.md"
    stack.parent.mkdir(parents=True)
    stack.write_bytes(b"```ini\r\nmemory_archive = old    # x\r\nmemory_log_dir = var/journal  # y\r\n```\r\n")

    found = search(root, "квазар")
    lines = context(run(root, bash("git add -A", agent="a")))

    assert found == ["feedback_live.md", "feedback_in_old.md"]
    assert issued(lines) == ["feedback_live.md"]
    assert [row["lesson"] for row in rows(root / "var" / "journal" / "hits.jsonl")] == ["feedback_live.md"]
    assert not (root / LOG).exists()


# ---------------------------------------------------------------------------
# errors.log: ни stdin, ни команды, ни путей, ни str(exc)
# ---------------------------------------------------------------------------


def test_errors_log_carries_no_input_text(root: Path) -> None:
    lesson(root, "feedback_one")
    path_lesson = root / "docs" / "claude" / "memory" / "feedback_path.md"
    path_lesson.write_bytes(
        '---\nname: p\ndescription: "путь"\ntrap: "ловушка пути"\ntrigger:\n  paths: [\'*.py\']\n---\n'.encode()
    )
    (root / LOG / "hits.jsonl").mkdir(parents=True)  # журнал не пишется: каждая выдача — строка errors.log
    edit = {
        "hook_event_name": "PreToolUse",
        "session_id": "SESSION_SECRET",
        "agent_id": "AGENT_SECRET",
        "tool_name": "Edit",
        "tool_input": {"file_path": "D:/PATH_SECRET/x.py", "old_string": "OLD_SECRET"},
    }

    assert issued(context(run(root, bash("git add -A --token=CMD_SECRET", agent="AGENT2_SECRET")))) == [
        "feedback_one.md"
    ]
    assert issued(context(run(root, json.dumps(edit).encode()))) == ["feedback_path.md"]
    assert context(run(root, b"{ STDIN_SECRET git add -A")) == []

    text = (root / LOG / "errors.log").read_text(encoding="utf-8")
    assert len(text.splitlines()) == 2
    for forbidden in ("SECRET", "git add", "x.py", "Errno", "WinError", "token"):
        assert forbidden not in text, f"{forbidden!r} в errors.log: {text!r}"


def test_hook_with_a_missing_root_exits_zero(tmp_path: Path) -> None:
    missing = tmp_path / "no" / uuid.uuid4().hex

    for stdin in (bash("git add -A", agent="a"), b'{"hook_event_name": "SessionStart", "session_id": "s"}'):
        assert context(run(missing, stdin)) == []
    assert not missing.exists()


# ---------------------------------------------------------------------------
# Ревью, раунд 1: триггеры настоящих уроков (таблица «Дополнение после ревью»)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def canon(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Копия настоящих уроков и `_stack.md` проверяемого дерева."""
    base = tmp_path_factory.mktemp("canon_hz") / "r"
    shutil.copytree(TREE / "docs" / "claude" / "memory", base / "docs" / "claude" / "memory")
    (base / ".claude" / "modes").mkdir(parents=True)
    shutil.copy2(TREE / ".claude" / "modes" / "_stack.md", base / ".claude" / "modes" / "_stack.md")
    return base


ADD_FIRES = [
    "git add .;git status",
    "git add ./",
    "git add -- .",
    "git add -v .",
    "git add -f -A",
    "git add -Av",
    "(cd sub && git add .)",
    'bash -c "git add ."',
]
ADD_SILENT = ["git add -- ./a.py", "git add .gitignore"]
REVIEW_CELLS: dict[str, tuple[list[str], list[str]]] = {
    "commit_takes_the_whole_index": (ADD_FIRES, ADD_SILENT),
    "a_peer_session_shares_the_tree": (
        [*ADD_FIRES, "git -C /x stash"],
        [*ADD_SILENT, "git rev-parse refs/stash", "git grep -n stash"],
    ),
    "precommit_stash_collision_2plus_agents": (
        ["git -C /x commit -m x", "git -c user.name=a commit -m x"],
        [
            "git rev-parse --verify HEAD^{commit}",
            "git log --grep=commit",
            "git log -- commit.md",
            "git config commit.gpgsign false",
        ],
    ),
    "git_main_merge_hook_traps": (
        ["git -C /x merge --no-ff feat/x"],
        ["git switch -c feat/memory-merge", "git config --get merge.ff", "git diff -- scripts/merge.py"],
    ),
    "uv_sync_prunes_venv": (
        ["uv -q sync", "uv --directory D:/x sync", "uv.exe sync"],
        ["uv sync --group dev \\\n  --inexact"],
    ),
}


def _review_cells(column: int) -> list[object]:
    return [
        pytest.param(name, command, id=f"{name[:20]}-{index}")
        for name, cells in REVIEW_CELLS.items()
        for index, command in enumerate(cells[column])
    ]


@pytest.mark.parametrize(("name", "command"), _review_cells(0))
def test_review_cell_fires_on_the_real_lesson(canon: Path, name: str, command: str) -> None:
    names = issued(context(run(canon, bash(command, agent=uuid.uuid4().hex))))

    assert f"feedback_{name}.md" in names, f"{command!r} не выдал {name}: {names}"


@pytest.mark.parametrize(("name", "command"), _review_cells(1))
def test_review_cell_is_silent_on_the_real_lesson(canon: Path, name: str, command: str) -> None:
    names = issued(context(run(canon, bash(command, agent=uuid.uuid4().hex))))

    assert f"feedback_{name}.md" not in names, f"{command!r} выдал {name}"


def test_100kb_command_is_handled_under_one_second(canon: Path) -> None:
    command = "git log " + "commit " * 14000
    assert len(command) == 98008

    started = time.monotonic()
    proc = run(canon, bash(command, agent=uuid.uuid4().hex))  # таймаут процесса — 40 с, предел — ниже
    elapsed = time.monotonic() - started

    assert context(proc) == []  # `commit` не в позиции подкоманды: ни один урок не выдан
    assert elapsed < 1.0, f"хук занял {elapsed:.2f} с"


@pytest.mark.parametrize(
    "trigger",
    [
        '  commands: ["git add"]',
        "  commands: git add",
        "  commands:\n    - 'git add'",
        "  commands: []",
    ],
    ids=["double-quotes", "scalar", "block-list", "empty-list"],
)
def test_trigger_without_any_element_leaves_an_error_line(root: Path, trigger: str) -> None:
    lesson(root, "feedback_one")
    (root / "docs" / "claude" / "memory" / "feedback_broken_trigger.md").write_bytes(
        f'---\nname: b\ndescription: "сломанный"\ntrigger:\n{trigger}\n---\n'.encode()
    )

    names = issued(context(run(root, bash("git add -A", agent="a"))))

    assert names == ["feedback_one.md"]
    lines = (root / LOG / "errors.log").read_text(encoding="utf-8").splitlines()
    assert [line.split(" ", 1)[1] for line in lines] == ["EmptyTrigger lesson feedback_broken_trigger.md"]


def test_a_partly_broken_trigger_is_not_an_error(root: Path) -> None:
    lesson(root, "feedback_half", commands="['git add', \"broken\"]")

    assert issued(context(run(root, bash("git add -A", agent="a")))) == ["feedback_half.md"]
    assert not (root / LOG / "errors.log").exists()


# ---------------------------------------------------------------------------
# Ревью, раунд 2: значения -C/-c в кавычках, путь к git.exe, перевод строки, 100 КБ
# ---------------------------------------------------------------------------

ROUND2_CELLS: dict[str, tuple[list[str], list[str]]] = {
    "precommit_stash_collision_2plus_agents": (
        [
            'git -c user.name="Two Krai" commit -m x',
            'git -C "$W"/sub commit',
            '"C:/Program Files/Git/bin/git.exe" commit',
            "git --work-tree /x commit -m x",
        ],
        ["git --no-pager log commit.md", "git --work-tree /x log commit"],
    ),
    "git_main_merge_hook_traps": (['git -c user.name="a b" merge x'], ["which git\nmerge"]),
    "commit_takes_the_whole_index": (['git -C "$W"/sub add -A'], ['echo "see git\nadd . later"']),
    "a_peer_session_shares_the_tree": (['git -C "$W"/sub add -A'], ['echo "see git\nadd . later"']),
}


def _round2_cells(column: int) -> list[object]:
    return [
        pytest.param(name, command, id=f"{name[:20]}-{index}")
        for name, cells in ROUND2_CELLS.items()
        for index, command in enumerate(cells[column])
    ]


@pytest.mark.parametrize(("name", "command"), _round2_cells(0))
def test_round2_cell_fires_on_the_real_lesson(canon: Path, name: str, command: str) -> None:
    names = issued(context(run(canon, bash(command, agent=uuid.uuid4().hex))))

    assert f"feedback_{name}.md" in names, f"{command!r} не выдал {name}: {names}"


@pytest.mark.parametrize(("name", "command"), _round2_cells(1))
def test_round2_cell_is_silent_on_the_real_lesson(canon: Path, name: str, command: str) -> None:
    names = issued(context(run(canon, bash(command, agent=uuid.uuid4().hex))))

    assert f"feedback_{name}.md" not in names, f"{command!r} выдал {name}"


# Время совпадения: дочерний процесс грузит memory.py и ВСЕ элементы `commands` настоящих уроков и гоняет
# каждый элемент отдельно (иначе первое совпадение прятало бы худший случай). Таймаут процесса — 30 с.
_TIMER = """
import importlib.util, pathlib, sys, time
spec = importlib.util.spec_from_file_location("memory_under_test", sys.argv[1])
memory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(memory)
patterns = []
for path in sorted(pathlib.Path(sys.argv[2]).glob("*.md")):
    patterns += memory.parse_frontmatter(path.read_text(encoding="utf-8", errors="replace")).get("commands", [])
command = sys.stdin.buffer.read().decode("utf-8")
started = time.perf_counter()
for pattern in patterns:
    memory.command_matches([pattern], command)
print(len(patterns), time.perf_counter() - started)
"""

BIG_COMMANDS = {
    "git-log-commit": "git log " + "commit " * 14000,
    "git-C": "git -C " * 14300,
    "git-c": "git -c " * 14300,
    "git-C-quote": 'git -C "' * 12500,
    "uv-sync-inexact": "uv sync " * 12500 + "--inexact",
}


@pytest.mark.parametrize("command", list(BIG_COMMANDS.values()), ids=list(BIG_COMMANDS))
def test_100kb_command_against_every_real_trigger_takes_under_one_second(command: str) -> None:
    assert len(command) >= 98000

    proc = subprocess.run(
        [sys.executable, "-c", _TIMER, str(SCRIPT), str(TREE / "docs" / "claude" / "memory")],
        input=command.encode("utf-8"),
        capture_output=True,
        timeout=30,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    count, elapsed = proc.stdout.split()
    assert int(count) >= 10
    assert float(elapsed) < 1.0, f"совпадение заняло {float(elapsed):.2f} с"


# ---------------------------------------------------------------------------
# Дыры, найденные инъекциями: общий перехват и «отметку не создать»
# ---------------------------------------------------------------------------


def test_unexpected_error_inside_the_hook_is_swallowed(root: Path) -> None:
    deep = b"[" * 200_000  # json.loads бросает RecursionError, а не ValueError
    proc = run(root, deep)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")

    stack = root / ".claude" / "modes" / "_stack.md"
    stack.parent.mkdir(parents=True)
    stack.write_bytes(b"memory_dir = docs/\x00bad\n")  # NUL в пути: ValueError из os.scandir
    proc = run(root, bash("git add -A", agent="a"))

    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert " ValueError memory.py:" in (root / LOG / "errors.log").read_text(encoding="utf-8")


_DENY_MARKS = """
import builtins, os, runpy, sys

real_open = builtins.open


def deny(file, *args, **kwargs):
    if os.path.basename(str(file)).startswith("mark-"):
        raise PermissionError(13, "denied")
    return real_open(file, *args, **kwargs)


builtins.open = deny
sys.argv = [sys.argv[1], "hook"]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def test_mark_that_cannot_be_created_means_no_output(root: Path) -> None:
    lesson(root, "feedback_one")
    proc = subprocess.run(
        [sys.executable, "-c", _DENY_MARKS, str(SCRIPT)],
        input=bash("git add -A", agent="a"),
        capture_output=True,
        env=_env(root),
        timeout=TIMEOUT,
        check=False,
    )

    assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"", b"")
    assert " PermissionError " in (root / LOG / "errors.log").read_text(encoding="utf-8")
    # контроль достижимости: тот же вызов без запрета выдаёт урок
    assert issued(context(run(root, bash("git add -A", agent="a")))) == ["feedback_one.md"]
