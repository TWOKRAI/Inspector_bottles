"""Плагин `memory`: поиск по урокам памяти (актив и архив) и хук-подсказка.

Только stdlib, Python >= 3.9. Две команды:

- `hook` — JSON события Claude Code на stdin. `PreToolUse`: строки ловушек уроков, чей `trigger:`
  совпал с вызовом (не больше `memory_hook_max`, одна выдача на пару «агент, урок»), и строка
  журнала `hits.jsonl` на каждую выдачу. `SessionStart`: одна строка о каталоге уроков.
  Хук не может помешать работе: код выхода всегда 0, stderr пуст, полей решения нет.
- `search` — поиск уроков по словам и фильтрам или по части имени файла (`--path`).

Разбор frontmatter скопирован из `scripts/memory/_lessons.py` и дополнен полями верхнего уровня
`trap:` (строка ловушки) и `trigger:` (`commands`, `paths` — списки в одинарных кавычках).
Дизайн: `plans/2026-11-28_memory-tidy/tasks/2.2.md`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

DEFAULTS = {
    "memory_dir": "docs/claude/memory",
    "memory_archive": "_archive",
    "memory_hook_max": "3",
    "memory_log_dir": ".claude/logs/memory",
}
NON_LESSONS = ("MEMORY.md", "ARCHIVE.md")
SKIP_PREFIXES = ("CRAFT", "BY-MODULE")  # дайджесты и сгенерированный индекс, не уроки
COMMAND_TOOLS = ("Bash", "PowerShell")
PATH_TOOLS = ("Edit", "Write")
HEADER = "Память: ловушки этого вызова — сверь результат до следующего шага"
SCRIPT_REL = ".claude/plugins/memory/bin/memory.py"
TRAP_MAX = 120  # длина начала `description`, когда `trap:` нет
LOCK_LIMIT_S = 2.0  # общий предел попыток взять блокировку журнала
LOCK_STEP_S = 0.05
SEARCH_LIMIT = 8

# Ключи frontmatter. Скаляры — одна строка, списки режутся по запятым, `trigger` — особый формат.
SCALAR_KEYS = ("name", "description", "trap")
LIST_KEYS = ("module", "mechanism", "role")
TOP_ONLY_KEYS = ("trap",)  # новые поля читаются только с верхнего уровня, не из `metadata:`
TRIGGER_KEYS = ("commands", "paths")
TRIGGER_SEEN = "trigger"  # служебный ключ: `["seen"]`, если во frontmatter есть `trigger:` верхнего уровня
FM_KEYS = (*SCALAR_KEYS, *LIST_KEYS, *TRIGGER_KEYS, TRIGGER_SEEN)

_KEY_LINE = re.compile(r"^(?P<indent>[ \t]*)(?P<key>[A-Za-z_][\w-]*):(?P<value>.*)$")
_BARE_DQUOTE = re.compile(r'(?<!\\)"')  # `"` без экранирующего `\` перед ним
_ESCAPED = re.compile(r'\\(["\\])')  # `\"` и `\\` внутри "..."
_SETTING_LINE = re.compile(r"^(memory_dir|memory_archive|memory_hook_max|memory_log_dir)[ \t]*=[ \t]*([^#]*)")

_regex_cache: dict[str, re.Pattern[str] | None] = {}


# ---------------------------------------------------------------------------
# Корень и настройки
# ---------------------------------------------------------------------------


def plugin_root() -> str:
    """Корень: `MEMORY_PLUGIN_ROOT`, иначе main checkout дерева, в котором лежит этот файл."""
    env = os.environ.get("MEMORY_PLUGIN_ROOT", "").strip()
    if env:
        return env
    tree = os.path.abspath(__file__)
    for _ in range(5):  # memory.py -> bin -> memory -> plugins -> .claude -> дерево
        tree = os.path.dirname(tree)
    return main_checkout(tree)


def main_checkout(tree: str) -> str:
    """Worktree (`.git` — файл `gitdir: <main>/.git/worktrees/<имя>`) -> `<main>`; иначе само дерево.

    Без вызова `git`: старт процесса `git` дороже всего хука.
    """
    try:
        with open(os.path.join(tree, ".git"), "rb") as fh:
            head = fh.read(4096).decode("utf-8", "replace")
    except OSError:  # нет `.git` или это каталог — обычный checkout
        return tree
    for line in head.splitlines():
        if line.startswith("gitdir:"):
            gitdir = os.path.normpath(os.path.join(tree, line[len("gitdir:") :].strip()))
            worktrees = os.path.dirname(gitdir)
            if os.path.basename(worktrees) == "worktrees":
                return os.path.dirname(os.path.dirname(worktrees))
            break
    return tree


def read_settings(root: str) -> dict[str, str]:
    """Строки `ключ = значение  # комментарий` из `<корень>/.claude/modes/_stack.md`; нет — по умолчанию."""
    values = dict(DEFAULTS)
    try:
        with open(os.path.join(root, ".claude", "modes", "_stack.md"), "rb") as fh:
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return values
    seen: set[str] = set()
    for line in text.splitlines():
        match = _SETTING_LINE.match(line)
        if match is None or match[1] in seen:
            continue
        seen.add(match[1])  # первая строка ключа побеждает
        value = match[2].strip()
        if value:
            values[match[1]] = value
    return values


def hook_limit(settings: dict[str, str]) -> int:
    """`memory_hook_max`; не число или меньше 1 — значение по умолчанию."""
    try:
        limit = int(settings["memory_hook_max"])
    except ValueError:
        return int(DEFAULTS["memory_hook_max"])
    return limit if limit > 0 else int(DEFAULTS["memory_hook_max"])


def display_path(root: str, path: str) -> str:
    """Путь от корня через `/`; вне корня — абсолютный через `/`."""
    try:
        rel = os.path.relpath(path, root)
    except ValueError:  # другой диск Windows
        rel = ""
    if not rel or rel.startswith(".."):
        return os.path.abspath(path).replace(os.sep, "/")
    return rel.replace(os.sep, "/")


# ---------------------------------------------------------------------------
# Уроки и frontmatter (копия scripts/memory/_lessons.py + trap, trigger)
# ---------------------------------------------------------------------------


def _is_lesson_name(name: str) -> bool:
    return name.endswith(".md") and name not in NON_LESSONS and not name.startswith(SKIP_PREFIXES)


def _is_file(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_file()
    except OSError:
        return False


def lesson_names(directory: str) -> list[str]:
    """Имена файлов уроков прямо в каталоге, по имени; нет каталога — пусто."""
    try:
        with os.scandir(directory) as entries:
            names = [entry.name for entry in entries if _is_lesson_name(entry.name) and _is_file(entry)]
    except OSError:
        return []
    return sorted(names)


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _is_quoted(value: str) -> bool:
    """Всё значение — один скаляр в кавычках (внутри нет такой же кавычки без экранирования)."""
    if len(value) < 2 or value[0] != value[-1] or value[0] not in "\"'":
        return False
    inner = value[1:-1]
    if value[0] == '"':
        return _BARE_DQUOTE.search(inner) is None
    return "'" not in inner.replace("''", "")


def _unquote(value: str) -> str:
    value = value.strip()
    return value[1:-1].strip() if _is_quoted(value) else value


def _unquote_scalar(value: str) -> str:
    r"""Скаляр: в `"..."` снимаются `\"` и `\\`, в `'...'` — `''`."""
    value = value.strip()
    if not _is_quoted(value):
        return value
    inner = value[1:-1]
    if value[0] == '"':
        return _ESCAPED.sub(r"\1", inner).strip()
    return inner.replace("''", "'").strip()


def _split_list(raw: str) -> list[str]:
    """`a`, `"a"`, `a, b`, `[a, b]`, `["a", "b"]` -> список значений; пустое значение -> []."""
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    else:
        raw = _unquote(raw)
    return [v for v in (_unquote(part) for part in raw.split(",")) if v]


def parse_quoted_list(raw: str) -> list[str]:
    """Список `trigger:` в одну строку: `['a', 'it''s']` -> `['a', "it's"]`.

    Элементы в одинарных кавычках; обратная косая — как есть, `''` — это `'`; запятая, `]` и `{1,3}`
    внутри кавычек элемент не режут. Разбор не по форме останавливается: берутся элементы до сбоя.
    Пустой элемент отбрасывается (пустое регулярное выражение совпало бы с любой командой).
    """
    s = raw.strip()
    if not s.startswith("["):
        return []
    items: list[str] = []
    i, n = 1, len(s)
    while True:
        while i < n and s[i] in " \t":
            i += 1
        if i >= n or s[i] != "'":  # `]`, конец строки или не кавычка
            return items
        i += 1
        parts: list[str] = []
        while True:
            j = s.find("'", i)
            if j < 0:  # незакрытая кавычка: элемент не берётся
                return items
            parts.append(s[i:j])
            if j + 1 < n and s[j + 1] == "'":
                parts.append("'")
                i = j + 2
                continue
            i = j + 1
            break
        item = "".join(parts)
        if item and item not in items:
            items.append(item)
        while i < n and s[i] in " \t":
            i += 1
        if i < n and s[i] == ",":
            i += 1
            continue
        return items


def _add(out: dict[str, list[str]], key: str, raw: str) -> None:
    values = [v for v in [_unquote_scalar(raw)] if v] if key in SCALAR_KEYS else _split_list(raw)
    for v in values:
        if v not in out[key]:  # один ключ в двух местах — объединение, без дублей
            out[key].append(v)


def parse_frontmatter(text: str) -> dict[str, list[str]]:
    """Построчный разбор frontmatter урока; нет frontmatter — `{}`.

    Иначе словарь со всеми ключами (отсутствующий = пустой список). `name`, `description`, `module`,
    `mechanism`, `role` читаются на верхнем уровне и под `metadata:`; `trap` — только на верхнем;
    `commands` и `paths` — только с отступом под `trigger:` верхнего уровня. Блок кончается на
    строке без отступа. BOM и `\\r` снимаются; `---` в теле после frontmatter не важен.
    """
    lines = [ln.rstrip("\r") for ln in text.lstrip("﻿").split("\n")]
    if not lines or lines[0].rstrip() != "---":
        return {}
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].rstrip() == "---")
    except StopIteration:
        return {}

    out: dict[str, list[str]] = {k: [] for k in FM_KEYS}
    block = ""
    for ln in lines[1:end]:
        match = _KEY_LINE.match(ln)
        if match is None:
            continue
        key = match["key"]
        if not match["indent"]:
            block = key if key in ("metadata", "trigger") else ""
            if key == "trigger":
                out[TRIGGER_SEEN] = ["seen"]
            if key in SCALAR_KEYS or key in LIST_KEYS:
                _add(out, key, match["value"])
        elif block == "metadata" and (key in SCALAR_KEYS or key in LIST_KEYS) and key not in TOP_ONLY_KEYS:
            _add(out, key, match["value"])
        elif block == "trigger" and key in TRIGGER_KEYS:
            for item in parse_quoted_list(match["value"]):
                if item not in out[key]:
                    out[key].append(item)
    return out


def trigger_frontmatter(path: str, name: str, log_dir: str | None) -> dict[str, list[str]] | None:
    """Frontmatter урока с `trigger:`; урок без него или нечитаемый — None (нечитаемый — в errors.log).

    `trigger:` есть, а ни одного элемента не разобралось (двойные кавычки, скаляр, блочный список,
    `[]`) — строка `EmptyTrigger` в errors.log с именем урока: подсказка молча не работала бы.
    """
    try:
        data = read_bytes(path)
        if b"trigger:" not in data:  # быстрый отсев: большинство уроков без подсказки
            return None
        fm = parse_frontmatter(data.decode("utf-8", "replace"))
        if fm and fm[TRIGGER_SEEN] and not (fm["commands"] or fm["paths"]):
            log_note(log_dir, "EmptyTrigger", "lesson " + name)
        return fm or None
    except Exception as exc:  # noqa: BLE001 — один сломанный урок не роняет соседей
        log_error(log_dir, exc, "lesson " + name)
        return None


# ---------------------------------------------------------------------------
# Совпадение вызова с trigger
# ---------------------------------------------------------------------------


def _compiled(pattern: str) -> re.Pattern[str] | None:
    """Скомпилированное выражение; плохое — None: выключается только этот элемент."""
    if pattern not in _regex_cache:
        try:
            _regex_cache[pattern] = re.compile(pattern)
        except Exception:  # noqa: BLE001 — re.error, OverflowError, RecursionError
            _regex_cache[pattern] = None
    return _regex_cache[pattern]


def command_matches(patterns: list[str], command: str) -> bool:
    """`re.search` любого элемента по команде."""
    for pattern in patterns:
        regex = _compiled(pattern)
        if regex is not None and regex.search(command):
            return True
    return False


def path_matches(patterns: list[str], file_path: str) -> bool:
    """`fnmatch` по пути целиком или по хвосту после любого `/`; `\\` -> `/`, регистр не важен."""
    import fnmatch  # лениво: нужен только Edit/Write

    path = file_path.replace("\\", "/").lower()
    tails = [path] + [path[i + 1 :] for i, ch in enumerate(path) if ch == "/"]
    for pattern in patterns:
        wanted = pattern.replace("\\", "/").lower()
        if any(fnmatch.fnmatchcase(tail, wanted) for tail in tails):
            return True
    return False


# ---------------------------------------------------------------------------
# hook
# ---------------------------------------------------------------------------


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_payload(raw: bytes) -> dict[str, object] | None:
    """JSON-объект из байтов stdin (UTF-8); пусто, не JSON, не объект — None."""
    text = raw.decode("utf-8", "replace").lstrip("﻿").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def agent_key(payload: dict[str, object]) -> str | None:
    """Ключ отметки: `agent_id` субагента, у главной сессии — `session_id`."""
    agent_id = _text(payload.get("agent_id"))
    if agent_id is not None:
        return "agent\n" + agent_id
    session_id = _text(payload.get("session_id"))
    return None if session_id is None else "session\n" + session_id


def take_mark(log_dir: str, key: str, lesson: str) -> bool:
    """Атомарно создать отметку «выдан» для пары (ключ, урок); уже есть или не создать — False."""
    import hashlib  # лениво: нужен только при совпадении

    digest = hashlib.sha1(f"{key}\n{lesson}".encode("utf-8", "replace")).hexdigest()
    try:
        open(os.path.join(log_dir, f"mark-{digest}"), "xb").close()  # noqa: SIM115 — создать и закрыть
    except FileExistsError:  # выдан раньше или проиграна гонка: берём следующий урок
        return False
    except OSError as exc:
        log_error(log_dir, exc, "mark")
        return False
    return True


def trap_line(fm: dict[str, list[str]], name: str) -> str:
    """`trap:`; нет — начало `description` (<= 120 символов); нет и его — имя файла."""
    if fm["trap"]:
        return fm["trap"][0]
    if fm["description"]:
        return fm["description"][0][:TRAP_MAX].rstrip()
    return name


def pre_tool_use(
    payload: dict[str, object], root: str, settings: dict[str, str], log_dir: str
) -> tuple[str, list[str]] | None:
    """(текст подсказки, имена выданных уроков) или None — выдать нечего."""
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    if tool in COMMAND_TOOLS:
        kind, value, matches = "commands", tool_input.get("command"), command_matches
    elif tool in PATH_TOOLS:
        kind, value, matches = "paths", tool_input.get("file_path"), path_matches
    else:
        return None
    key = agent_key(payload)
    if not isinstance(value, str) or not value or key is None:
        return None

    mem_dir = os.path.join(root, settings["memory_dir"])
    matched: list[tuple[str, dict[str, list[str]]]] = []
    for name in lesson_names(mem_dir):  # только актив: архив (подкаталог) сюда не попадает
        fm = trigger_frontmatter(os.path.join(mem_dir, name), name, log_dir)
        if fm is None or not fm[kind]:
            continue
        try:
            if matches(fm[kind], value):
                matched.append((name, fm))
        except Exception as exc:  # noqa: BLE001 — один урок не роняет соседей
            log_error(log_dir, exc, "lesson " + name)
    if not matched:
        return None

    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError:  # каталога отметок нет и не создать: отметку не поставить — не выдаём
        return None
    limit = hook_limit(settings)
    issued: list[tuple[str, dict[str, list[str]]]] = []
    for name, fm in matched:  # порядок имён файлов
        if len(issued) >= limit:
            break
        if take_mark(log_dir, key, name):
            issued.append((name, fm))
    if not issued:
        return None
    lines = [HEADER] + [
        f"{trap_line(fm, name)} → {display_path(root, os.path.join(mem_dir, name))}" for name, fm in issued
    ]
    return "\n".join(lines), [name for name, _ in issued]


def session_start(root: str, settings: dict[str, str], log_dir: str) -> str | None:
    """`Память: уроков N, с подсказкой M · <канон> · поиск: <команда>`; нет каталога — None."""
    mem_dir = os.path.join(root, settings["memory_dir"])
    if not os.path.isdir(mem_dir):
        return None
    names = lesson_names(mem_dir)
    hinted = 0
    for name in names:
        fm = trigger_frontmatter(os.path.join(mem_dir, name), name, log_dir)
        if fm is not None and (fm["commands"] or fm["paths"]):
            hinted += 1
    return (
        f"Память: уроков {len(names)}, с подсказкой {hinted} · {display_path(root, mem_dir)}"
        f" · поиск: python {SCRIPT_REL} search <слова>"
    )


def emit(event: str, text: str) -> None:
    """Один JSON, только ASCII; кроме `hookEventName` и `additionalContext` полей нет."""
    body = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    sys.stdout.buffer.write(json.dumps(body, ensure_ascii=True).encode("ascii") + b"\n")
    sys.stdout.buffer.flush()


if os.name == "nt":
    import msvcrt

    def _lock_byte(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # одна попытка, без ожидания

    def _unlock_byte(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock_byte(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_byte(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def acquire_lock(path: str) -> int:
    """Взять 1 байт lock-файла со смещения 0: попытки без ожидания, общий предел 2 с, иначе TimeoutError."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    deadline = time.monotonic() + LOCK_LIMIT_S
    while True:
        try:
            _lock_byte(fd)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise TimeoutError("hits.lock busy") from None
            time.sleep(LOCK_STEP_S)


def release_lock(fd: int) -> None:
    try:
        _unlock_byte(fd)
    finally:
        os.close(fd)  # закрытие снимает блокировку и само, если снятие не удалось


def write_journal(log_dir: str, payload: dict[str, object], issued: list[str]) -> None:
    """Строка `hits.jsonl` на каждый выданный урок, под межпроцессной блокировкой `hits.lock`.

    Не взяли блокировку или файл не пишется — строки нет, сбой уходит в errors.log; подсказка к
    этому моменту уже выдана.
    """
    agent_id = _text(payload.get("agent_id"))
    row = {
        "session_id": _text(payload.get("session_id")),
        "agent_id": agent_id,
        "agent_type": _text(payload.get("agent_type")) if agent_id is not None else None,
        "tool": _text(payload.get("tool_name")),
    }
    ts = _now()
    data = "".join(json.dumps({"ts": ts, **row, "lesson": name}) + "\n" for name in issued).encode("ascii")
    try:
        fd = acquire_lock(os.path.join(log_dir, "hits.lock"))
        try:
            with open(os.path.join(log_dir, "hits.jsonl"), "ab") as fh:
                fh.write(data)
        finally:
            release_lock(fd)
    except Exception as exc:  # noqa: BLE001 — журнал не может отменить выдачу
        log_error(log_dir, exc, "journal")


def _code_place(exc: BaseException) -> str:
    """`файл:строка` — самый глубокий кадр этого файла в трассе исключения (иначе самый глубокий)."""
    here = os.path.normcase(os.path.abspath(__file__))
    place = own = ""
    tb = exc.__traceback__
    while tb is not None:
        filename = tb.tb_frame.f_code.co_filename
        place = f"{os.path.basename(filename)}:{tb.tb_lineno}"
        if os.path.normcase(os.path.abspath(filename)) == here:
            own = place
        tb = tb.tb_next
    return own or place or f"{os.path.basename(__file__)}:0"


def log_error(log_dir: str | None, exc: BaseException, where: str) -> None:
    """Строка errors.log: время, тип исключения, `файл:строка`, место (константа или имя урока).

    Ни stdin, ни команды, ни путей из `tool_input`, ни `str(exc)`: в командах бывают токены.
    Писать некуда — молча: хук не может помешать работе.
    """
    _append_error(log_dir, f"{_now()} {type(exc).__name__} {_code_place(exc)} {where}\n")


def log_note(log_dir: str | None, kind: str, where: str) -> None:
    """Строка errors.log без исключения: время, вид (константа), место (константа или имя урока)."""
    _append_error(log_dir, f"{_now()} {kind} {where}\n")


def _append_error(log_dir: str | None, line: str) -> None:
    if log_dir is None:
        return
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "errors.log"), "ab") as fh:
            fh.write(line.encode("utf-8", "replace"))
    except OSError:
        return


def hook_main() -> None:
    """Точка входа хука: ни исключения, ни stderr наружу не выходят."""
    log_dir: str | None = None
    try:
        import warnings

        warnings.simplefilter("ignore")  # например FutureWarning от `re` на `[[a]`
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 — до конца процесса
        payload = read_payload(sys.stdin.buffer.read())
        if payload is None:
            return
        root = plugin_root()
        settings = read_settings(root)
        log_dir = os.path.join(root, settings["memory_log_dir"])
        event = payload.get("hook_event_name")
        if event == "PreToolUse":
            hint = pre_tool_use(payload, root, settings, log_dir)
            if hint is not None:
                emit("PreToolUse", hint[0])  # сначала подсказка: журнал её не задерживает и не отменяет
                write_journal(log_dir, payload, hint[1])
        elif event == "SessionStart":
            text = session_start(root, settings, log_dir)
            if text is not None:
                emit("SessionStart", text)
    except BaseException as exc:  # noqa: BLE001 — хук не может помешать работе
        log_error(log_dir, exc, "hook")


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def _module_matches(values: list[str], wanted: str) -> bool:
    """Точное совпадение или префикс до `/`: `frontend_module` находит `frontend_module/widgets`."""
    return any(v == wanted or v.startswith(wanted + "/") for v in values)


def search_main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="memory.py search",
        description="Search memory lessons, active and archived. Prints '<absolute path> - <description>'.",
    )
    parser.add_argument("words", nargs="*", help="words, any case: file name, name, description, trap, tags")
    parser.add_argument("--module", help="module id; also matches the prefix before '/'")
    parser.add_argument("--mechanism", help="mechanism tag")
    parser.add_argument("--role", help="role tag")
    parser.add_argument("--path", dest="stem", help="part of the file name (old references); no words or filters")
    parser.add_argument("--limit", type=int, default=SEARCH_LIMIT, help=f"at most N lines (default {SEARCH_LIMIT})")
    args = parser.parse_args(argv)
    filters = bool(args.module or args.mechanism or args.role)
    if args.stem is not None:
        if args.words or filters:
            parser.error("--path takes no words or filters")  # exit 2
        if not args.stem:
            parser.error("--path needs a non-empty STEM")
    elif not (args.words or filters):
        parser.error("give WORDS, --module/--mechanism/--role or --path")
    if args.limit < 1:
        parser.error("--limit must be at least 1")

    root = plugin_root()
    settings = read_settings(root)
    mem_dir = os.path.join(root, settings["memory_dir"])
    archive = os.path.join(mem_dir, settings["memory_archive"])
    words = list(dict.fromkeys(w.lower() for w in args.words))
    stem = (args.stem or "").lower()

    found: list[tuple[int, bool, str, str, str]] = []
    for archived, directory in ((False, mem_dir), (True, archive)):
        for name in lesson_names(directory):
            if stem and stem not in name.lower():
                continue
            path = os.path.join(directory, name)
            try:
                fm = parse_frontmatter(read_bytes(path).decode("utf-8", "replace"))
            except OSError as exc:
                note = f"memory.py: skipped unreadable lesson {name} ({type(exc).__name__})\n"
                sys.stderr.buffer.write(note.encode("utf-8", "replace"))
                continue
            if not fm:  # файл без frontmatter: ищется только по имени
                fm = {k: [] for k in FM_KEYS}
            if args.module and not _module_matches(fm["module"], args.module):
                continue
            if args.mechanism and args.mechanism not in fm["mechanism"]:
                continue
            if args.role and args.role not in fm["role"]:
                continue
            haystack = " ".join(
                [name, *fm["name"], *fm["description"], *fm["trap"], *fm["module"], *fm["mechanism"]]
            ).lower()
            score = sum(1 for w in words if w in haystack)
            if words and score == 0:
                continue
            description = (fm["description"] or fm["trap"] or [""])[0]
            found.append((score, archived, name, os.path.abspath(path), description))

    found.sort(key=lambda hit: (-hit[0], hit[1], hit[2]))  # больше слов; актив раньше архива; имя
    lines = [f"{path} — {description}" for _, _, _, path, description in found[: args.limit]] or ["none"]
    sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))  # UTF-8 при любой консоли
    sys.stdout.buffer.flush()
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["hook"]:
        hook_main()
        os._exit(0)  # код 0 при любом исходе; сброс stdout при выходе не может дать 120
    if argv[:1] == ["search"]:
        return search_main(argv[1:])
    sys.stderr.write("usage: memory.py hook < event.json | memory.py search WORDS [--module M] ... | --path STEM\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
