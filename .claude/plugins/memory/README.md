# Плагин `memory`

Уроки памяти (`docs/claude/memory/*.md`) для агента в момент вызова: если команда `Bash`/`PowerShell` или
путь `Edit`/`Write` совпали с `trigger:` урока, хук добавляет к результату вызова строку его ловушки
(`trap:`). Плюс поиск по активу и архиву. Один файл `bin/memory.py`, только stdlib, Python ≥ 3.9.
Дизайн: `plans/2026-11-28_memory-tidy/tasks/2.2.md`.

Stability: partial — README, STATUS и контрактные тесты есть; Protocol-интерфейса нет: публичный контракт —
CLI (`search`, `hook`) и JSON хука, а не импортируемый Python API.

## Поиск

```bash
python .claude/plugins/memory/bin/memory.py search WORDS [--module M] [--mechanism X] [--role R] [--limit N]
python .claude/plugins/memory/bin/memory.py search --path STEM [--limit N]
```

- Ищет в активе (`memory_dir`) и архиве (`memory_dir/memory_archive`). Слова — без регистра, по имени файла,
  `name`, `description`, `trap`, `module`, `mechanism`. `--module` ловит и префикс до `/`.
- Порядок: больше совпавших слов; при равенстве актив раньше архива; затем имя. `--limit` по умолчанию 8.
- `--path STEM` — файлы, чьё имя содержит `STEM` (для старых ссылок); со словами и фильтрами — код 2.
- Строка вывода: `<абсолютный путь> — <description>`; ничего — `none` (код 0). Вывод всегда в UTF-8.
- Без слов, фильтров и `--path` — код 2.

## Подсказка в уроке

```yaml
trap: "строка ловушки, русский, ≤ 120 символов"
trigger:
  commands: ['\bgit\b[^|;&\n]*\badd\s+(-A\b|--all\b|\.(\s|$))']
  paths: ['.claude/plugins/*/hooks/*']
```

- Оба поля — верхнего уровня frontmatter. Список — в одну строку `[...]`, элементы в одинарных кавычках;
  обратная косая — как есть, `''` — это `'`.
- `commands` — регулярные выражения Python (`re.search` по `tool_input.command`), для `Bash` и `PowerShell`.
  Подкоманда git считается только в позиции подкоманды: после `git` и его собственных ключей (`-C <путь>`,
  `-c <k=v>`, `--no-pager`) — см. действующие выражения десяти уроков; за словом — `(?![\w-])`, иначе `merge`
  совпадёт с `merge-tree`. Хвост между словами ограничивайте (`{0,300}`): 100 КБ команды — быстрее 1 с.
- `trigger:`, из которого не разобрался ни один элемент (двойные кавычки, скаляр, блочный список, `[]`), —
  строка `EmptyTrigger lesson <имя>` в `errors.log` на каждом вызове, который читает этот урок.
- `paths` — шаблоны `fnmatch` по `tool_input.file_path`, для `Edit` и `Write`; `\` → `/`, регистр не важен,
  совпадение — путь целиком или хвост после любого `/`.
- Плохое регулярное выражение выключает только свой элемент. Нет `trap:` — выдаётся начало `description`.
- Урок из архива хук не выдаёт. Правку урока видит следующий же вызов (кэша нет).

## Хук

- `PreToolUse` (`Bash|PowerShell|Edit|Write`): не больше `memory_hook_max` уроков за вызов, в порядке имён
  файлов; одна выдача на пару (агент, урок). Ключ агента — `agent_id`, у главной сессии — `session_id`.
  Отметка «выдан» — файл `mark-<sha1>` в `memory_log_dir`, создаётся атомарно (`open(..., "xb")`).
- Каждая выдача — строка `<memory_log_dir>/hits.jsonl`: `ts`, `session_id`, `agent_id`, `agent_type`, `tool`,
  `lesson`. Запись под блокировкой `hits.lock` (1 байт, `msvcrt.locking` / `fcntl.flock`), попытки до 2 с;
  не взяли — подсказка всё равно выдана, строки нет, сбой в `errors.log`.
- `SessionStart`: `Память: уроков N, с подсказкой M · <канон> · поиск: <команда>`.
- Хук не может помешать работе: код выхода 0, stderr пуст, полей решения нет. Внутренняя ошибка — строка
  `errors.log`: время, тип исключения, `файл:строка`, место; без stdin, команд, путей и `str(exc)`.

## Корень и настройки

Корень — `MEMORY_PLUGIN_ROOT`, иначе main checkout дерева со скриптом (`.git`-файл `gitdir:` worktree ведёт
в main): один журнал на все worktree. Настройки — строки `ключ = значение  # комментарий` в
`<корень>/.claude/modes/_stack.md`:

| ключ | по умолчанию | от чего путь |
|---|---|---|
| `memory_dir` | `docs/claude/memory` | корень |
| `memory_archive` | `_archive` | `memory_dir` |
| `memory_hook_max` | `3` | — |
| `memory_log_dir` | `.claude/logs/memory` | корень |

## Подключение

Две записи в `.claude/settings.json` вписаны **руками** (`SessionStart` и `PreToolUse`, `timeout: 10`).
`claude-kit recompose`, `upgrade` и `sync` не запускать: сейчас пересборка выбросила бы
`dev/hooks/machine-gate-guard.sh` и `lint-result.sh`. Команда — в `.claude-plugin/plugin.json`; `; exit 0` в
конце обязателен: `python` на отсутствующем файле даёт код 2, а для `PreToolUse` это блокировка вызова.

## Тесты

```bash
bash scripts/machine_gate.sh light <session> env PYTHONPATH="$PWD" .venv/Scripts/python.exe \
  -m pytest .claude/plugins/memory/tests -q --tb=short -p no:cacheprovider
```

`test_memory_plugin_blind.py` — слепая приёмка (пункты 1–11 задачи), `test_memory_plugin_hazards.py` —
опасности: предел блокировки, гонка отметок, корень worktree, фильтры `search`, чистота `errors.log`.
`.claude/` исключён из `ruff` проекта: проверять `ruff check --no-force-exclude` и
`ruff format --check --no-force-exclude` по файлам плагина.
