"""Слепая приёмка плагина `memory` (task 2.2, пункты 1–11), написана до реализации.

Источник — только `plans/2026-11-28_memory-tidy/tasks/2.2.md`. Эффект проверяется через настоящую
точку входа: `python .claude/plugins/memory/bin/memory.py hook|search` отдельным процессом с байтами
на stdin и команда из `.claude/settings.json` через bash. Внутренности модуля не импортируются.

Каждый прогон ставит `MEMORY_PLUGIN_ROOT` на временный каталог; в репозиторий тесты не пишут.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

TREE = Path(__file__).resolve().parents[4]
PLUGIN = TREE / ".claude" / "plugins" / "memory"
SCRIPT = PLUGIN / "bin" / "memory.py"
SETTINGS = TREE / ".claude" / "settings.json"
PLUGIN_JSON = PLUGIN / ".claude-plugin" / "plugin.json"

MEMORY_REL = "docs/claude/memory"
LOG_REL = ".claude/logs/memory"
HEADER = "Память: ловушки этого вызова — сверь результат до следующего шага"
SETTINGS_COMMAND = (
    'p="${CLAUDE_PROJECT_DIR}"/.claude/plugins/memory/bin/memory.py; '
    "py=$(command -v python || command -v python3); "
    '"$py" -I -S "$p" hook 2>/dev/null; exit 0'
)
RUN_TIMEOUT = 40.0

_DROP_ENV = {
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONWARNINGS",
    "CLAUDE_PROJECT_DIR",
    "CLAUDE_PLUGIN_ROOT",
    "MEMORY_PLUGIN_ROOT",
}


# ---------------------------------------------------------------------------
# Запуск
# ---------------------------------------------------------------------------


def _env(root: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _DROP_ENV}
    env["MEMORY_PLUGIN_ROOT"] = str(root)
    env.update(extra)
    return env


def _cwd(root: Path) -> Path:
    # cwd намеренно не равен корню: путь, посчитанный от cwd вместо корня, будет виден.
    cwd = root.parent / f"{root.name}_cwd"
    cwd.mkdir(exist_ok=True)
    return cwd


def run_raw(root: Path, stdin: bytes, *args: str, **env: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *(args or ("hook",))],
        input=stdin,
        capture_output=True,
        env=_env(root, **env),
        cwd=_cwd(root),
        timeout=RUN_TIMEOUT,
        check=False,
    )


def encode(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def pre_tool(
    tool: str,
    tool_input: object,
    *,
    agent_id: str | None = "new",
    session_id: str = "session-main",
) -> dict[str, object]:
    """PreToolUse. `agent_id="new"` — свежий агент; `None` — главная сессия."""
    payload: dict[str, object] = {
        "hook_event_name": "PreToolUse",
        "session_id": session_id,
        "tool_name": tool,
        "tool_input": tool_input,
    }
    if agent_id is not None:
        payload["agent_id"] = uuid.uuid4().hex if agent_id == "new" else agent_id
        payload["agent_type"] = "developer"
    return payload


def bash(command: str, **kwargs: object) -> dict[str, object]:
    return pre_tool("Bash", {"command": command}, **kwargs)


def file_call(tool: str, path: str, **kwargs: object) -> dict[str, object]:
    return pre_tool(tool, {"file_path": path, "content": "x"}, **kwargs)


def assert_quiet_exit(returncode: int, stderr: bytes) -> None:
    shown = stderr.decode("utf-8", "replace")
    assert returncode == 0, f"код выхода {returncode}, stderr: {shown}"
    assert stderr == b"", f"stderr не пуст: {shown}"


def context_of(stdout: bytes, event: str = "PreToolUse") -> str | None:
    """`additionalContext` из вывода хука; None — пустой stdout. Форма JSON проверяется всегда."""
    if stdout == b"":
        return None
    assert stdout.isascii(), f"в выводе не-ASCII байты: {stdout!r}"
    data = json.loads(stdout.decode("ascii"))
    assert set(data) == {"hookSpecificOutput"}
    inner = data["hookSpecificOutput"]
    assert set(inner) == {"hookEventName", "additionalContext"}
    assert inner["hookEventName"] == event
    return inner["additionalContext"]


def hook(root: Path, payload: dict[str, object], **env: str) -> str | None:
    proc = run_raw(root, encode(payload), **env)
    assert_quiet_exit(proc.returncode, proc.stderr)
    return context_of(proc.stdout, str(payload["hook_event_name"]))


def issued(context: str | None) -> list[str]:
    """Имена файлов выданных уроков по порядку строк."""
    if context is None:
        return []
    lines = context.splitlines()
    assert lines[0] == HEADER
    return [line.rsplit(" → ", 1)[1].rsplit("/", 1)[1] for line in lines[1:]]


# ---------------------------------------------------------------------------
# Временные корни
# ---------------------------------------------------------------------------


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Пустой синтетический корень без `_stack.md`: все настройки по умолчанию."""
    base = tmp_path / "root"
    (base / MEMORY_REL).mkdir(parents=True)
    return base


@pytest.fixture(scope="module")
def canon(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """«Настоящий канон»: копия `docs/claude/memory` и `_stack.md` проверяемого дерева."""
    base = tmp_path_factory.mktemp("canon") / "r"
    shutil.copytree(TREE / MEMORY_REL, base / MEMORY_REL)
    (base / ".claude" / "modes").mkdir(parents=True)
    shutil.copy2(TREE / ".claude" / "modes" / "_stack.md", base / ".claude" / "modes" / "_stack.md")
    return base


def write_lesson(
    root: Path,
    name: str,
    *,
    trap: str | None = "ловушка",
    description: str = "описание урока",
    commands: str | None = None,
    paths: str | None = None,
    directory: str = MEMORY_REL,
    newline: str = "\n",
) -> Path:
    """Урок. `commands` и `paths` — буквальный текст списка `[...]`, как в файле."""
    lines = ["---", f"name: {name}", f'description: "{description}"']
    if trap is not None:
        lines.append(f'trap: "{trap}"')
    if commands is not None or paths is not None:
        lines.append("trigger:")
        if commands is not None:
            lines.append(f"  commands: {commands}")
        if paths is not None:
            lines.append(f"  paths: {paths}")
    lines += ["mechanism: [git]", "metadata:", "  type: feedback", "---", "", "Тело урока.", ""]
    target = root / directory / f"{name}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(newline.join(lines).encode("utf-8"))
    return target


def log_file(root: Path, name: str) -> Path:
    return root / LOG_REL / name


def hit_rows(root: Path) -> list[dict[str, object]]:
    path = log_file(root, "hits.jsonl")
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------------------
# Блокировки (средства теста, не реализации)
# ---------------------------------------------------------------------------


def _lock(fd: int, size: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, size)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int, size: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_UNLCK, size)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def held_lock(path: Path):
    """Тест держит 1 байт `hits.lock` со смещения 0 — «чужая зависшая блокировка»."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        _lock(fd, 1)
        try:
            other = os.open(path, os.O_RDWR)
            try:
                with pytest.raises(OSError):
                    _lock(other, 1)  # блокировка действительно держится
            finally:
                os.close(other)
            yield
        finally:
            _unlock(fd, 1)
    finally:
        os.close(fd)


@contextlib.contextmanager
def unreadable(path: Path):
    """Файл, чтение которого падает: Windows — обязательная блокировка, POSIX — chmod 000."""
    if os.name == "nt":
        size = path.stat().st_size
        fd = os.open(path, os.O_RDWR)
        try:
            _lock(fd, size)
            try:
                with pytest.raises(OSError):
                    path.read_bytes()
                yield
            finally:
                _unlock(fd, size)
        finally:
            os.close(fd)
    else:
        mode = path.stat().st_mode
        path.chmod(0)
        try:
            if os.access(path, os.R_OK):
                pytest.skip("файл читается и после chmod 000 (root)")
            yield
        finally:
            path.chmod(mode)


# ---------------------------------------------------------------------------
# bash и команды из настроек
# ---------------------------------------------------------------------------


def find_bash() -> str:
    """Git Bash. Голый `bash` из Python на Windows — это WSL-заглушка System32."""
    if os.name != "nt":
        found = shutil.which("bash")
        assert found, "bash не найден"
        return found
    candidates: list[Path] = []
    git = shutil.which("git")
    if git:
        candidates += [parent / "bin" / "bash.exe" for parent in Path(git).resolve().parents]
    candidates.append(Path("C:/Program Files/Git/bin/bash.exe"))
    for candidate in candidates:
        if candidate.is_file() and "system32" not in str(candidate).lower():
            return str(candidate)
    raise AssertionError("Git Bash не найден")


def run_shell_command(
    command: str, project: Path, root: Path, stdin: bytes, workdir: Path
) -> subprocess.CompletedProcess[bytes]:
    script = workdir / f"hook_{uuid.uuid4().hex[:8]}.sh"
    script.write_bytes((command + "\n").encode("utf-8"))
    env = _env(root, CLAUDE_PROJECT_DIR=project.as_posix())
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    env[path_key] = str(Path(sys.executable).parent) + os.pathsep + env.get(path_key, "")
    return subprocess.run(
        [find_bash(), script.as_posix()],
        input=stdin,
        capture_output=True,
        env=env,
        cwd=_cwd(root),
        timeout=RUN_TIMEOUT,
        check=False,
    )


def memory_entries(config: Path, event: str, marker: str) -> list[tuple[str | None, dict]]:
    """(matcher, hook) тех записей события, чья команда содержит `marker`."""
    assert config.is_file(), f"нет файла {config}"
    data = json.loads(config.read_text(encoding="utf-8"))
    return [
        (group.get("matcher"), item)
        for group in data.get("hooks", {}).get(event, [])
        for item in group.get("hooks", [])
        if marker in item.get("command", "")
    ]


def settings_entry(event: str) -> tuple[str | None, dict]:
    found = memory_entries(SETTINGS, event, "plugins/memory/")
    assert len(found) == 1, f"в settings.json записей memory для {event}: {len(found)}, нужна одна"
    return found[0]


# ---------------------------------------------------------------------------
# 1. Таблица десяти уроков
# ---------------------------------------------------------------------------

# (инструмент, «Срабатывает», «Молчит») — буквально из таблицы задачи.
TEN: dict[str, tuple[str, list[str], list[str]]] = {
    "commit_takes_the_whole_index": (
        "Bash",
        ["git add -A", "git -C /x add --all", "cd a && git add .", "git commit -am x"],
        ["git add scripts/validate.py", "git add ./a.py", 'git commit -m "x"'],
    ),
    "a_peer_session_shares_the_tree": (
        "Bash",
        ["git stash", "git stash pop", "git add -A"],
        ["git status", "git stash list"],
    ),
    "git_main_merge_hook_traps": (
        "Bash",
        ["git merge --no-ff feat/x"],
        ["git merge-tree --write-tree main x", "git log --merges"],
    ),
    "no_global_taskkill": (
        "Bash",
        ["taskkill /IM python.exe /F", "taskkill //IM python.exe"],
        ["taskkill /PID 123 /F"],
    ),
    "uv_sync_prunes_venv": (
        "Bash",
        ["uv sync --group dev"],
        ["uv sync --inexact --group dev", "uv run --no-sync pytest"],
    ),
    "ru_output_encoding_and_wc": (
        "Bash",
        ["wc -w README.md", "cat a | wc -c"],
        ["wc -l README.md", "ls -l"],
    ),
    "precommit_stash_collision_2plus_agents": (
        "Bash",
        ['git commit -m "x"'],
        ["git log --oneline", "git commit-tree HEAD^{tree}"],
    ),
    "protect_branch_blocks_worktree_subagents": (
        "Bash",
        ["git worktree add ../w -b x"],
        ["git worktree list"],
    ),
    "ruff_strips_unused_import": (
        "Edit",
        ["Plugins/x/plugin.py", "D:\\repo\\Plugins\\x\\plugin.py"],
        ["README.md", "D:\\repo\\README.md"],
    ),
    "a_hook_dead_on_windows_by_a_trailing_cr": (
        "Write",
        [".claude/plugins/core/hooks/x.sh", "D:\\repo\\.claude\\plugins\\core\\hooks\\x.sh"],
        ["scripts/x.sh", "D:\\repo\\scripts\\x.sh"],
    ),
}


def _table_call(tool: str, value: str) -> dict[str, object]:
    return bash(value) if tool == "Bash" else file_call(tool, value)


def _cells(column: int) -> list[object]:
    return [
        pytest.param(lesson, row[0], value, id=f"{lesson[:24]}-{index}")
        for lesson, row in TEN.items()
        for index, value in enumerate(row[column])
    ]


@pytest.mark.parametrize(("lesson", "tool", "value"), _cells(1))
def test_item01_table_fires(canon: Path, lesson: str, tool: str, value: str) -> None:
    context = hook(canon, _table_call(tool, value))

    assert f"feedback_{lesson}.md" in issued(context), f"{value!r} не выдал {lesson}: {context!r}"


@pytest.mark.parametrize(("lesson", "tool", "value"), _cells(2))
def test_item01_table_silent(canon: Path, lesson: str, tool: str, value: str) -> None:
    control = hook(canon, _table_call(tool, TEN[lesson][1][0]))
    assert f"feedback_{lesson}.md" in issued(control), "контроль достижимости: урок не выдаётся вовсе"

    context = hook(canon, _table_call(tool, value))

    assert f"feedback_{lesson}" not in (context or ""), f"{value!r} не должен выдавать {lesson}"


def _trap_field(path: Path) -> str:
    """Значение верхнеуровневого `trap:` — сам предмет приёмки п. 1."""
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    found = [line[len("trap:") :].strip() for line in lines[1:end] if line.startswith("trap:")]
    assert len(found) == 1, f"{path.name}: строк `trap:` во frontmatter — {len(found)}"
    value = found[0]
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


@pytest.mark.parametrize("lesson", list(TEN))
def test_item01_each_lesson_has_a_russian_trap_and_it_is_what_is_emitted(canon: Path, lesson: str) -> None:
    name = f"feedback_{lesson}.md"
    trap = _trap_field(canon / MEMORY_REL / name)
    assert re.search("[а-яёА-ЯЁ]", trap), f"в trap нет кириллицы: {trap!r}"
    assert len(trap) <= 120, f"trap длиннее 120 символов: {len(trap)}"
    tool, fires, _ = TEN[lesson]

    context = hook(canon, _table_call(tool, fires[0]))

    assert context is not None
    assert f"{trap} → {MEMORY_REL}/{name}" in context.splitlines()


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("git add -A", ["commit_takes_the_whole_index", "a_peer_session_shares_the_tree"]),
        ("git commit -am x", ["commit_takes_the_whole_index", "precommit_stash_collision_2plus_agents"]),
    ],
)
def test_item01_one_command_may_match_several_lessons(canon: Path, command: str, expected: list[str]) -> None:
    names = issued(hook(canon, bash(command)))

    for lesson in expected:
        assert f"feedback_{lesson}.md" in names


# ---------------------------------------------------------------------------
# 2. Одна выдача на пару (агент, урок)
# ---------------------------------------------------------------------------


def _one_lesson(root: Path) -> None:
    write_lesson(root, "feedback_one", trap="ловушка один", commands="['git add']")


def test_item02_same_agent_second_call_is_empty(root: Path) -> None:
    _one_lesson(root)
    first = hook(root, bash("git add -A", agent_id="agent-a"))
    assert issued(first) == ["feedback_one.md"]

    proc = run_raw(root, encode(bash("git add -A", agent_id="agent-a")))

    assert_quiet_exit(proc.returncode, proc.stderr)
    assert proc.stdout == b""


def test_item02_other_agent_gets_the_lesson_again(root: Path) -> None:
    _one_lesson(root)
    assert issued(hook(root, bash("git add -A", agent_id="agent-a"))) == ["feedback_one.md"]

    context = hook(root, bash("git add -A", agent_id="agent-b"))

    assert issued(context) == ["feedback_one.md"]


def test_item02_agent_id_is_the_key_not_the_session(root: Path) -> None:
    _one_lesson(root)
    assert issued(hook(root, bash("git add -A", agent_id="agent-a", session_id="s1"))) == ["feedback_one.md"]

    context = hook(root, bash("git add -A", agent_id="agent-a", session_id="s2"))

    assert context is None


def test_item02_main_session_is_keyed_by_session_id(root: Path) -> None:
    _one_lesson(root)
    first = hook(root, bash("git add -A", agent_id=None, session_id="s1"))
    again = hook(root, bash("git add -A", agent_id=None, session_id="s1"))
    other = hook(root, bash("git add -A", agent_id=None, session_id="s2"))
    subagent = hook(root, bash("git add -A", agent_id="agent-a", session_id="s1"))

    assert issued(first) == ["feedback_one.md"]
    assert again is None
    assert issued(other) == ["feedback_one.md"]
    assert issued(subagent) == ["feedback_one.md"]


# ---------------------------------------------------------------------------
# 3. Предел выдачи
# ---------------------------------------------------------------------------

FIVE = ["feedback_a.md", "feedback_b.md", "feedback_c.md", "feedback_d.md", "feedback_e.md"]


def _five_lessons(root: Path) -> None:
    for letter in "edcba":  # порядок создания обратен порядку имён
        write_lesson(root, f"feedback_{letter}", trap=f"ловушка {letter}", commands="['git add']")


def test_item03_five_lessons_come_out_three_then_two_then_nothing(root: Path) -> None:
    _five_lessons(root)

    calls = [issued(hook(root, bash("git add -A", agent_id="agent-a"))) for _ in range(3)]

    assert calls == [
        ["feedback_a.md", "feedback_b.md", "feedback_c.md"],
        ["feedback_d.md", "feedback_e.md"],
        [],
    ]


def test_item03_limit_is_read_from_stack_md(root: Path) -> None:
    _five_lessons(root)
    stack = root / ".claude" / "modes" / "_stack.md"
    stack.parent.mkdir(parents=True)
    stack.write_bytes("# Stack\r\n\r\n```ini\r\nmemory_hook_max = 2  # предел\r\n```\r\n".encode())

    calls = [issued(hook(root, bash("git add -A", agent_id="agent-a"))) for _ in range(3)]

    assert calls == [
        ["feedback_a.md", "feedback_b.md"],
        ["feedback_c.md", "feedback_d.md"],
        ["feedback_e.md"],
    ]


# ---------------------------------------------------------------------------
# 4. Параллельные процессы
# ---------------------------------------------------------------------------


def run_parallel(root: Path, payloads: list[dict[str, object]], deadline: float = 60.0) -> list[str | None]:
    """Все процессы стартуют заранее и ждут stdin; stdin раздаётся разом."""
    procs = [
        subprocess.Popen(
            [sys.executable, str(SCRIPT), "hook"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_env(root),
            cwd=_cwd(root),
        )
        for _ in payloads
    ]
    try:
        time.sleep(0.5)
        for proc, payload in zip(procs, payloads, strict=True):
            assert proc.stdin is not None
            with contextlib.suppress(OSError):  # умерший процесс виден по коду выхода ниже
                proc.stdin.write(encode(payload))
            with contextlib.suppress(OSError):
                proc.stdin.close()
            proc.stdin = None
        end = time.monotonic() + deadline
        results = []
        for proc in procs:
            out, err = proc.communicate(timeout=max(0.1, end - time.monotonic()))
            assert_quiet_exit(proc.returncode, err)
            results.append(context_of(out))
        return results
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()


def test_item04_eight_parallel_calls_of_one_agent_emit_the_lesson_once(root: Path) -> None:
    _one_lesson(root)

    for round_number in range(3):
        agent = f"agent-{round_number}"
        results = run_parallel(root, [bash("git add -A", agent_id=agent) for _ in range(8)])

        emitted = [issued(r) for r in results if r is not None]
        assert emitted == [["feedback_one.md"]], f"раунд {round_number}: {emitted}"


def test_item04_eight_parallel_agents_leave_eight_whole_journal_lines(root: Path) -> None:
    _one_lesson(root)
    agents = [f"agent-{n}" for n in range(8)]

    results = run_parallel(root, [bash("git add -A", agent_id=agent) for agent in agents])

    assert [issued(r) for r in results] == [["feedback_one.md"]] * 8
    rows = hit_rows(root)  # json.loads каждой строки
    assert len(rows) == 8
    assert sorted(str(row["agent_id"]) for row in rows) == agents


def test_item04_loser_of_the_race_takes_the_next_lessons(root: Path) -> None:
    _five_lessons(root)

    for round_number in range(3):
        agent = f"agent-{round_number}"
        results = run_parallel(root, [bash("git add -A", agent_id=agent) for _ in range(2)])

        names = [name for r in results for name in issued(r)]
        assert sorted(names) == FIVE, f"раунд {round_number}: {names}"
        assert all(len(issued(r)) <= 3 for r in results)


# ---------------------------------------------------------------------------
# 5. Журнал
# ---------------------------------------------------------------------------

ROW_KEYS = {"ts", "session_id", "agent_id", "agent_type", "tool", "lesson"}


def test_item05_journal_line_carries_agent_tool_and_lesson(root: Path) -> None:
    _one_lesson(root)

    hook(root, bash("git add -A", agent_id="agent-a", session_id="s1"))
    hook(root, bash("git add -A", agent_id="agent-a", session_id="s1"))  # без выдачи — без строки

    rows = hit_rows(root)
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == ROW_KEYS
    assert row["ts"]
    assert {k: v for k, v in row.items() if k != "ts"} == {
        "session_id": "s1",
        "agent_id": "agent-a",
        "agent_type": "developer",
        "tool": "Bash",
        "lesson": "feedback_one.md",
    }


def test_item05_main_session_line_has_null_agent(root: Path) -> None:
    _one_lesson(root)

    hook(root, pre_tool("PowerShell", {"command": "git add -A"}, agent_id=None, session_id="s1"))

    rows = hit_rows(root)
    assert len(rows) == 1
    assert set(rows[0]) == ROW_KEYS
    assert rows[0]["agent_id"] is None
    assert rows[0]["agent_type"] is None
    assert rows[0]["session_id"] == "s1"
    assert rows[0]["tool"] == "PowerShell"
    assert rows[0]["lesson"] == "feedback_one.md"


def test_item05_each_emitted_lesson_gets_its_own_line(root: Path) -> None:
    _five_lessons(root)

    hook(root, bash("git add -A", agent_id="agent-a"))

    assert [row["lesson"] for row in hit_rows(root)] == ["feedback_a.md", "feedback_b.md", "feedback_c.md"]


# ---------------------------------------------------------------------------
# 6. Кодировки, форма вывода, CRLF
# ---------------------------------------------------------------------------

RU_TRAP = "Ёж «съел» индекс — проверь git status → потом коммить"


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"PYTHONIOENCODING": "cp1251"}, id="cp1251"),
        pytest.param({"PYTHONIOENCODING": "cp866"}, id="cp866"),
        pytest.param({"PYTHONIOENCODING": "ascii"}, id="ascii"),
        pytest.param({"PYTHONIOENCODING": "utf-8"}, id="utf-8"),
        pytest.param({"PYTHONUTF8": "0"}, id="utf8-mode-off"),
    ],
)
def test_item06_russian_trap_survives_any_console_encoding(root: Path, env: dict[str, str]) -> None:
    write_lesson(root, "feedback_ru", trap=RU_TRAP, commands="['git add']")

    context = hook(root, bash("git add -A"), **env)  # ASCII и форму JSON проверяет context_of

    assert context is not None
    assert context.splitlines() == [HEADER, f"{RU_TRAP} → docs/claude/memory/feedback_ru.md"]


def test_item06_russian_stdin_is_read_as_utf8_under_cp1251(root: Path) -> None:
    write_lesson(root, "feedback_ru", trap="ловушка", commands="['отчёт №']")

    context = hook(root, bash("echo отчёт № 5 — «ёж»"), PYTHONIOENCODING="cp1251")

    assert issued(context) == ["feedback_ru.md"]


def test_item06_crlf_in_lesson_and_at_end_of_stdin_do_not_matter(root: Path) -> None:
    write_lesson(root, "feedback_crlf", trap="ловушка с CRLF", commands="['git add']", newline="\r\n")

    proc = run_raw(root, encode(bash("git add -A")) + b"\r\n")

    assert_quiet_exit(proc.returncode, proc.stderr)
    context = context_of(proc.stdout)
    assert context is not None
    assert "\r" not in context
    assert context.splitlines() == [HEADER, "ловушка с CRLF → docs/claude/memory/feedback_crlf.md"]


# ---------------------------------------------------------------------------
# 7. Хук не может помешать работе
# ---------------------------------------------------------------------------

BAD_INPUTS = [
    pytest.param(b"", id="empty-stdin"),
    pytest.param(b"git add -A SECRET123 {", id="not-json"),
    pytest.param(b"[]", id="json-array"),
    pytest.param(encode(pre_tool("Bash", None)), id="tool-input-null"),
    pytest.param(encode(pre_tool("Bash", {"command": 5})), id="command-int"),
    pytest.param(encode(pre_tool("Frobnicate", {"command": "git add -A SECRET123"})), id="unknown-tool"),
]


@pytest.mark.parametrize("stdin", BAD_INPUTS)
def test_item07_bad_input_exits_zero_and_says_nothing(root: Path, stdin: bytes) -> None:
    _one_lesson(root)

    proc = run_raw(root, stdin)

    assert_quiet_exit(proc.returncode, proc.stderr)
    assert proc.stdout == b""
    errors = log_file(root, "errors.log")
    if errors.is_file():
        assert b"SECRET123" not in errors.read_bytes()
    assert issued(hook(root, bash("git add -A"))) == ["feedback_one.md"], "контроль достижимости"


def test_item07_missing_memory_dir(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()

    proc = run_raw(root, encode(bash("git add -A")))
    start = run_raw(root, encode({"hook_event_name": "SessionStart", "session_id": "s1"}))

    assert_quiet_exit(proc.returncode, proc.stderr)
    assert proc.stdout == b""
    assert_quiet_exit(start.returncode, start.stderr)
    _one_lesson(root)
    assert issued(hook(root, bash("git add -A"))) == ["feedback_one.md"], "контроль достижимости"


def test_item07_unreadable_lesson_exits_zero(root: Path) -> None:
    broken = write_lesson(root, "feedback_a_broken", commands="['git add']")
    _one_lesson(root)

    with unreadable(broken):
        proc = run_raw(root, encode(bash("git add -A")))
        start = run_raw(root, encode({"hook_event_name": "SessionStart", "session_id": "s1"}))

    assert_quiet_exit(proc.returncode, proc.stderr)
    assert_quiet_exit(start.returncode, start.stderr)


def test_item07_unreadable_lesson_does_not_silence_its_neighbour(root: Path) -> None:
    """ДОПУЩЕНИЕ тестера: «хук не может помешать» + «одна поломка не роняет соседа»."""
    broken = write_lesson(root, "feedback_a_broken", commands="['git add']")
    _one_lesson(root)

    with unreadable(broken):
        context = hook(root, bash("git add -A"))

    assert issued(context) == ["feedback_one.md"]


def test_item07_python_warnings_do_not_reach_stderr(root: Path) -> None:
    # `[[a]` — верный regex, но `re` пишет на него FutureWarning «Possible nested set».
    write_lesson(root, "feedback_warn", commands="['[[a]']")
    _one_lesson(root)

    context = hook(root, bash("git add -A"))  # hook() требует пустой stderr

    assert "feedback_one.md" in issued(context)


def test_item07_no_mark_means_no_output(root: Path) -> None:
    _one_lesson(root)
    blocker = root / LOG_REL
    blocker.parent.mkdir(parents=True)
    blocker.write_bytes(b"not a directory")  # memory_log_dir недоступен: отметку не создать

    proc = run_raw(root, encode(bash("git add -A", agent_id="agent-a")))
    start = run_raw(root, encode({"hook_event_name": "SessionStart", "session_id": "s1"}))

    assert_quiet_exit(proc.returncode, proc.stderr)
    assert proc.stdout == b""
    assert_quiet_exit(start.returncode, start.stderr)
    blocker.unlink()
    assert issued(hook(root, bash("git add -A", agent_id="agent-a"))) == ["feedback_one.md"], "контроль"


def test_item07_journal_is_a_directory_hint_stays_and_error_log_leaks_nothing(root: Path) -> None:
    _one_lesson(root)
    write_lesson(root, "feedback_path", trap="ловушка пути", paths="['*.py']")
    log_file(root, "hits.jsonl").mkdir(parents=True)

    by_command = hook(root, bash("git add -A --token=SECRET123"))
    by_path = hook(root, file_call("Edit", "D:/repo/SECRET123/plugin.py"))

    assert issued(by_command) == ["feedback_one.md"]
    assert issued(by_path) == ["feedback_path.md"]
    errors = log_file(root, "errors.log")
    assert errors.is_file(), "сбой записи журнала не попал в errors.log"
    text = errors.read_text(encoding="utf-8")
    assert any(
        re.search(r"\b(PermissionError|IsADirectoryError|OSError)\b", line) and re.search(r"\.py:\d+", line)
        for line in text.splitlines()
    ), f"нет строки с типом исключения и файл:строка: {text!r}"
    assert "SECRET123" not in text
    assert "git add" not in text
    assert "Errno" not in text, "в errors.log попал str(exc)"


def test_item07_foreign_lock_does_not_hold_the_call(root: Path) -> None:
    _one_lesson(root)

    with held_lock(log_file(root, "hits.lock")):
        started = time.monotonic()
        context = hook(root, bash("git add -A", agent_id="agent-a"))
        elapsed = time.monotonic() - started
        rows_while_locked = hit_rows(root)

    assert elapsed < 8.0, f"вызов занял {elapsed:.1f} с"
    assert issued(context) == ["feedback_one.md"]
    assert rows_while_locked == []
    assert hit_rows(root) == []
    errors = log_file(root, "errors.log")
    assert errors.is_file() and errors.read_bytes().strip(), "сбой записи журнала не попал в errors.log"
    hook(root, bash("git add -A", agent_id="agent-b"))
    assert [row["agent_id"] for row in hit_rows(root)] == ["agent-b"], "контроль: без блокировки строка есть"


@pytest.mark.parametrize("event", ["PreToolUse", "SessionStart"])
def test_item07_settings_command_without_the_plugin_exits_zero(root: Path, tmp_path: Path, event: str) -> None:
    command = settings_entry(event)[1]["command"]
    _one_lesson(root)
    payload = bash("git add -A") if event == "PreToolUse" else {"hook_event_name": event, "session_id": "s1"}
    empty_project = tmp_path / "pro ject without"
    empty_project.mkdir()

    without = run_shell_command(command, empty_project, root, encode(payload), tmp_path)

    assert without.returncode == 0, without.stderr.decode("utf-8", "replace")
    assert without.stdout == b""
    # Контроль: та же команда, тот же вход, проект с плагином и пробелом в пути — вывод есть.
    with_plugin = tmp_path / "pro ject with"
    assert PLUGIN.is_dir(), f"нет каталога плагина {PLUGIN}"
    shutil.copytree(PLUGIN, with_plugin / ".claude" / "plugins" / "memory")
    control = run_shell_command(command, with_plugin, root, encode(payload), tmp_path)
    assert control.returncode == 0
    assert context_of(control.stdout, event) is not None


# ---------------------------------------------------------------------------
# 8. Правка урока видна сразу
# ---------------------------------------------------------------------------


def test_item08_trigger_added_between_calls_is_seen_by_the_next_call(root: Path) -> None:
    write_lesson(root, "feedback_late", trap="ловушка поздняя")
    _one_lesson(root)
    first = hook(root, bash("git add -A", agent_id="agent-a"))
    assert issued(first) == ["feedback_one.md"]

    write_lesson(root, "feedback_late", trap="ловушка поздняя", commands="['git add']")
    second = hook(root, bash("git add -A", agent_id="agent-a"))

    assert issued(second) == ["feedback_late.md"]


def test_item08_changed_trap_is_seen_by_the_next_call(root: Path) -> None:
    write_lesson(root, "feedback_edit", trap="старая строка", commands="['git add']")
    first = hook(root, bash("git add -A", agent_id="agent-a"))
    assert first is not None
    assert first.splitlines()[1] == "старая строка → docs/claude/memory/feedback_edit.md"

    write_lesson(root, "feedback_edit", trap="новая строка", commands="['git add']")
    second = hook(root, bash("git add -A", agent_id="agent-b"))

    assert second is not None
    assert second.splitlines()[1] == "новая строка → docs/claude/memory/feedback_edit.md"


# ---------------------------------------------------------------------------
# 9. Архив
# ---------------------------------------------------------------------------


def search(root: Path, *args: str) -> list[tuple[Path, str]]:
    """Строки `<абсолютный путь> — <description>`; пустой список — ответ `none`. Консоль — cp1251."""
    proc = run_raw(root, b"", "search", *args, PYTHONIOENCODING="cp1251")
    assert proc.returncode == 0, f"код {proc.returncode}: {proc.stderr.decode('utf-8', 'replace')}"
    lines = proc.stdout.decode("utf-8").splitlines()
    if lines == ["none"]:
        return []
    assert lines, "пустой вывод search: нет ни находок, ни `none`"
    found = []
    for line in lines:
        path, separator, description = line.partition(" — ")
        assert separator, f"строка не по форме: {line!r}"
        assert Path(path).is_absolute(), f"путь не абсолютный: {path!r}"
        found.append((Path(path), description))
    return found


def names(found: list[tuple[Path, str]]) -> list[str]:
    return [path.name for path, _ in found]


def _archive_pair(root: Path) -> None:
    # Имя архивного урока раньше по алфавиту: «актив выше» не получится из сортировки по имени.
    write_lesson(
        root,
        "feedback_aaa_old",
        description="квазар пульсар",
        commands="['git add']",
        directory=f"{MEMORY_REL}/_archive",
    )
    write_lesson(root, "feedback_zzz_live", description="квазар", commands="['git add']")


def test_item09_hook_never_emits_an_archived_lesson(root: Path) -> None:
    _archive_pair(root)

    context = hook(root, bash("git add -A"))

    assert issued(context) == ["feedback_zzz_live.md"]


def test_item09_search_finds_archived_and_ranks_active_first_on_a_tie(root: Path) -> None:
    _archive_pair(root)

    found = search(root, "квазар")

    assert names(found) == ["feedback_zzz_live.md", "feedback_aaa_old.md"]
    assert found[1][0].resolve() == (root / MEMORY_REL / "_archive" / "feedback_aaa_old.md").resolve()


def test_item09_more_matched_words_beat_active_over_archive(root: Path) -> None:
    _archive_pair(root)

    found = search(root, "квазар", "пульсар")

    assert names(found) == ["feedback_aaa_old.md", "feedback_zzz_live.md"]


# ---------------------------------------------------------------------------
# 10. search, PowerShell, пути, разбор списков
# ---------------------------------------------------------------------------


def _search_lessons(root: Path) -> None:
    write_lesson(root, "feedback_alpha_marker", trap="жирафопровод течёт", description="описание → первое")
    write_lesson(root, "feedback_beta", trap="другая ловушка", description="описание второе")


@pytest.mark.parametrize("word", ["жирафопровод", "ЖИРАФОПРОВОД"])
def test_item10_word_present_only_in_trap_finds_the_lesson(root: Path, word: str) -> None:
    _search_lessons(root)

    found = search(root, word)

    assert names(found) == ["feedback_alpha_marker.md"]
    assert found[0][0].resolve() == (root / MEMORY_REL / "feedback_alpha_marker.md").resolve()
    assert found[0][1] == "описание → первое"


def test_item10_search_path_matches_part_of_the_file_name(root: Path) -> None:
    _search_lessons(root)

    found = search(root, "--path", "ha_mark")

    assert names(found) == ["feedback_alpha_marker.md"]


@pytest.mark.parametrize("args", [["несуществующееслово"], ["--path", "no_such_stem"]], ids=["words", "path"])
def test_item10_search_with_no_hit_prints_none_and_exits_zero(root: Path, args: list[str]) -> None:
    _search_lessons(root)
    assert names(search(root, "--path", "feedback_beta")) == ["feedback_beta.md"], "контроль достижимости"

    proc = run_raw(root, b"", "search", *args)

    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stdout.decode("utf-8").splitlines() == ["none"]


def test_item10_powershell_command_triggers_like_bash(root: Path) -> None:
    write_lesson(root, "feedback_add", commands="['git add -A']")

    context = hook(root, pre_tool("PowerShell", {"command": "git add -A"}))

    assert issued(context) == ["feedback_add.md"]


@pytest.mark.parametrize("tool", ["Edit", "Write"])
@pytest.mark.parametrize(
    "path",
    [
        ".claude/plugins/core/hooks/x.sh",
        "D:/repo/.claude/plugins/core/hooks/x.sh",
        "D:\\repo\\.claude\\plugins\\core\\hooks\\x.sh",
        "D:\\repo\\.CLAUDE\\Plugins\\core\\HOOKS\\X.SH",
    ],
    ids=["relative", "absolute", "backslashes", "other-case"],
)
def test_item10_path_matches_the_same_for_edit_and_write(root: Path, tool: str, path: str) -> None:
    write_lesson(root, "feedback_hooks", paths="['.claude/plugins/*/hooks/*']")

    context = hook(root, file_call(tool, path))

    assert issued(context) == ["feedback_hooks.md"]


@pytest.mark.parametrize("tool", ["Edit", "Write"])
@pytest.mark.parametrize("path", ["scripts/x.sh", "D:/repo/not.claude/plugins/core/hooks/x.sh"])
def test_item10_path_outside_the_pattern_is_silent_for_edit_and_write(root: Path, tool: str, path: str) -> None:
    write_lesson(root, "feedback_hooks", paths="['.claude/plugins/*/hooks/*']")
    control = hook(root, file_call(tool, ".claude/plugins/core/hooks/x.sh"))
    assert issued(control) == ["feedback_hooks.md"], "контроль достижимости"

    context = hook(root, file_call(tool, path))

    assert context is None


def test_item10_bad_regex_disables_only_its_own_element(root: Path) -> None:
    write_lesson(root, "feedback_bad", commands=r"['(', 'wc\s+-w']")

    context = hook(root, bash("wc -w README.md"))

    assert issued(context) == ["feedback_bad.md"]


QUOTED_LIST = r"['a{1,3}[,\]]', 'it''s']"


@pytest.mark.parametrize("command", ["aa]", "echo it's"])
def test_item10_commas_brackets_and_doubled_quotes_stay_inside_an_element(root: Path, command: str) -> None:
    write_lesson(root, "feedback_quoted", commands=QUOTED_LIST)

    context = hook(root, bash(command))

    assert issued(context) == ["feedback_quoted.md"]


@pytest.mark.parametrize("command", ["aaaa", "echo its", "echo 3}"])
def test_item10_quoted_list_does_not_match_fragments(root: Path, command: str) -> None:
    write_lesson(root, "feedback_quoted", commands=QUOTED_LIST)
    assert issued(hook(root, bash("aa]"))) == ["feedback_quoted.md"], "контроль достижимости"

    context = hook(root, bash(command))

    assert context is None


# ---------------------------------------------------------------------------
# 11. SessionStart и подключение
# ---------------------------------------------------------------------------

BANNER = re.compile(r"^Память: уроков (\d+), с подсказкой (\d+) · (.+?) · поиск: (.+)$")
SESSION_START = {"hook_event_name": "SessionStart", "session_id": "s1", "source": "startup"}


def banner(context: str | None) -> tuple[int, int, str, str]:
    assert context is not None, "SessionStart ничего не вывел"
    lines = context.splitlines()
    assert len(lines) == 1, f"нужна одна строка: {context!r}"
    match = BANNER.match(lines[0])
    assert match, f"строка не по форме: {lines[0]!r}"
    return int(match[1]), int(match[2]), match[3], match[4]


def _counted_catalog(root: Path, memory_dir: str = MEMORY_REL) -> None:
    """6 активных уроков, из них 3 с элементом trigger; рядом — всё, что считать нельзя."""
    write_lesson(root, "feedback_c", commands="['x']", directory=memory_dir)
    write_lesson(root, "feedback_p", paths="['*.py']", directory=memory_dir)
    write_lesson(root, "feedback_both", commands="['y']", paths="['*.md']", directory=memory_dir)
    write_lesson(root, "feedback_plain1", directory=memory_dir)
    write_lesson(root, "feedback_plain2", directory=memory_dir)
    write_lesson(root, "feedback_empty_trigger", commands="[]", directory=memory_dir)
    for name in ("MEMORY", "ARCHIVE", "CRAFT", "CRAFT-tests", "BY-MODULE", "BY-MODULE-tools"):
        write_lesson(root, name, commands="['x']", directory=memory_dir)
    write_lesson(root, "feedback_archived", commands="['x']", directory=f"{memory_dir}/_archive")
    (root / memory_dir / "TAGS.yaml").write_bytes(b"mechanism: []\n")


def test_item11_session_start_counts_active_lessons_and_triggers(root: Path) -> None:
    _counted_catalog(root)

    total, with_trigger, where, command = banner(hook(root, SESSION_START))

    assert (total, with_trigger) == (6, 3)
    assert "docs/claude/memory" in where.replace("\\", "/")
    assert "search" in command


def test_item11_numbers_follow_the_catalog(root: Path) -> None:
    _counted_catalog(root)
    assert banner(hook(root, SESSION_START))[:2] == (6, 3)

    write_lesson(root, "feedback_new", commands="['z']")

    assert banner(hook(root, SESSION_START))[:2] == (7, 4)


def test_item11_memory_dir_comes_from_stack_md(root: Path) -> None:
    _counted_catalog(root, memory_dir="notes/lessons")
    stack = root / ".claude" / "modes" / "_stack.md"
    stack.parent.mkdir(parents=True)
    stack.write_bytes("```ini\r\nmemory_dir = notes/lessons   # канон\r\n```\r\n".encode())

    total, with_trigger, where, _ = banner(hook(root, SESSION_START))

    assert (total, with_trigger) == (6, 3)
    assert "notes/lessons" in where.replace("\\", "/")


def test_item11_session_start_on_the_real_canon(canon: Path) -> None:
    lessons = [
        p
        for p in (canon / MEMORY_REL).glob("*.md")
        if p.name not in ("MEMORY.md", "ARCHIVE.md") and not p.name.startswith(("CRAFT", "BY-MODULE"))
    ]

    total, with_trigger, _, _ = banner(hook(canon, SESSION_START))

    assert total == len(lessons)
    assert with_trigger >= 10


@pytest.mark.parametrize(
    ("event", "matcher"),
    [("PreToolUse", "Bash|PowerShell|Edit|Write"), ("SessionStart", None)],
)
def test_item11_settings_entry_is_the_literal_command(event: str, matcher: str | None) -> None:
    found_matcher, item = settings_entry(event)

    assert item["command"] == SETTINGS_COMMAND
    assert item["type"] == "command"
    assert item["timeout"] == 10
    if matcher is not None:
        assert found_matcher == matcher


@pytest.mark.parametrize("event", ["PreToolUse", "SessionStart"])
def test_item11_settings_command_equals_plugin_json_after_root_substitution(event: str) -> None:
    matcher, item = settings_entry(event)
    declared = memory_entries(PLUGIN_JSON, event, "memory.py")
    assert len(declared) == 1, f"в plugin.json записей для {event}: {len(declared)}"

    expected = item["command"].replace('"${CLAUDE_PROJECT_DIR}"/.claude/plugins/memory', "${CLAUDE_PLUGIN_ROOT}")

    assert declared[0][1]["command"] == expected
    assert declared[0][1]["timeout"] == item["timeout"]
    assert declared[0][0] == matcher


def test_item11_settings_session_start_command_prints_the_banner(root: Path, tmp_path: Path) -> None:
    command = settings_entry("SessionStart")[1]["command"]
    _counted_catalog(root)

    proc = run_shell_command(command, TREE, root, encode(SESSION_START), tmp_path)

    assert_quiet_exit(proc.returncode, proc.stderr)
    assert banner(context_of(proc.stdout, "SessionStart"))[:2] == (6, 3)


def test_item11_settings_pre_tool_command_emits_through_bash(root: Path, tmp_path: Path) -> None:
    command = settings_entry("PreToolUse")[1]["command"]
    write_lesson(root, "feedback_ru", trap=RU_TRAP, commands="['git add']")

    proc = run_shell_command(command, TREE, root, encode(bash("git add -A")), tmp_path)

    assert_quiet_exit(proc.returncode, proc.stderr)
    context = context_of(proc.stdout)
    assert context is not None
    assert context.splitlines() == [HEADER, f"{RU_TRAP} → docs/claude/memory/feedback_ru.md"]
