# `scripts/` — каталог утилит проекта

> **BUNDLE README — НЕ project copy.** Этот README лежит в seed-bundle
> `.claude/plugins/lang-python/templates/scripts/`. При `claude-kit new` / `claude-kit sync`
> весь bundle (включая этот файл) auto-копируется в проектный `scripts/`.
> Project-local правки выигрывают: существующие `scripts/<X>/` НЕ
> перезаписываются. Детали и trade-off — `docs/decisions/0002-script-bundle-delivery.md`
> и [BOOTSTRAP.md](../../BOOTSTRAP.md#scripts-bundle-два-уровня).

Учётный индекс того, что лежит в `scripts/`. Один источник истины: какие скрипты есть, для чего и как запускать.

Все скрипты запускать **из корня проекта**, иначе относительные пути в конфигах могут не сработать. Зависимости — stdlib Python 3.12+ (см. оговорки у конкретных подпакетов).

---

## 1. Метрики и аудит

Самостоятельные подпакеты: `*.py` + `*.toml` (конфиг) + `README.md` (детальная справка). Без внешних зависимостей сверх stdlib (кроме `code_stats_tokei.py` — нужен бинарь `tokei`).

| Подпакет | Slash | Что показывает | README |
|----------|-------|----------------|--------|
| [`code_stats/`](code_stats/) | `/core:quality:code-stats`, `/core:quality:code-stats-tokei` | LOC / файлы / символы по расширениям и директориям. Два движка: stdlib (с docstrings и chars) и `tokei` (точный multi-language). | [README](code_stats/README.md) |
| [`test_ratio/`](test_ratio/) | `/core:quality:test-ratio` | LOC-отношение `tests/` к `code/` на каждый модуль. Дополнение к `/mcp-sentrux:sentrux-gaps` (объёмная метрика). | [README](test_ratio/README.md) |
| [`clean_cache/`](clean_cache/) | `/core:infra:clean-cache` | Чистка `__pycache__/`, `.pytest_cache/`, `*.pyc`, `.coverage` и т.п. **Dry-run по умолчанию**, реальное удаление — `--apply`. | [README](clean_cache/README.md) |
| [`todo_inventory/`](todo_inventory/) | `/core:analysis:todo-inventory` | Сбор `TODO/FIXME/HACK/XXX/BUG/NOTE` с автором и возрастом через `git blame`. | [README](todo_inventory/README.md) |
| [`secrets_audit/`](secrets_audit/) | `/core:quality:secrets-audit` | Аудит утечек secrets по regex: AWS / GCP / GitHub PAT / OpenAI / JWT / private keys / generic password assignments. Entropy-фильтр для generic-паттернов. Exit 1 при находках — пригодно для CI/pre-push. | [README](secrets_audit/README.md) |
| [`link_check/`](link_check/) | `/core:quality:link-check` | Проверка Markdown-ссылок: relative paths, `#anchor`'ы, опционально HTTP-проверка через HEAD. Inline-suppression `<!-- link-check: ignore -->`. | [README](link_check/README.md) |
| [`claude_md_audit/`](claude_md_audit/) | `/core:quality:claude-md-audit` | Meta-аудит `.claude/`: frontmatter агентов/команд, осиротевшие slash-скрипты, ссылки в MEMORY.md, хуки в settings.json. | [README](claude_md_audit/README.md) |
| [`changelog_gen/`](changelog_gen/) | `/core:quality:changelog-gen` | Генератор changelog из Conventional Commits: парсит `git log <from>..<to>`, группирует по type, рендерит markdown/plain/json. Breaking changes — отдельной секцией. | [README](changelog_gen/README.md) |

Конфиг подпакета лежит рядом с `*.py` (например, [`code_stats/code_stats.toml`](code_stats/code_stats.toml)) — CLI-флаги перекрывают значения из конфига.

---

## 2. Валидация коммитов

| Подпакет | Запуск | Что делает | README |
|----------|--------|------------|--------|
| [`validate_commit/`](validate_commit/) | git hook `commit-msg` (ставит `install_hook.sh`) | Валидация commit-сообщения: Conventional Commits + обязательные trailers `Why:` / `Layer:`. Формат: `.claude/COMMIT_GUIDE.md`. | [README](validate_commit/README.md) |

---

## 3. Git hooks

| Файл | Slash | Что делает |
|------|-------|------------|
| [`hooks/pre-push`](hooks/pre-push) + [`install_pre_push_hook.sh`](install_pre_push_hook.sh) | `/mcp-sentrux:install-pre-push` | Перед `git push` запускает `sentrux check` (правила) и `sentrux gate` (регрессия vs baseline). Блокирует push при провале. Тихо пропускается если sentrux не установлен. |

Установка хука одной командой:

```bash
bash scripts/install_pre_push_hook.sh
```

Хук работает **локально** (не уезжает в репозиторий) — на новой машине переустановить.

---

## 4. Быстрая навигация по slash-командам

| Slash | Скрипт |
|-------|--------|
| `/core:quality:code-stats` | [`code_stats/code_stats.py`](code_stats/code_stats.py) |
| `/core:quality:code-stats-tokei` | [`code_stats/code_stats_tokei.py`](code_stats/code_stats_tokei.py) |
| `/core:quality:test-ratio` | [`test_ratio/test_ratio.py`](test_ratio/test_ratio.py) |
| `/core:infra:clean-cache` | [`clean_cache/clean_cache.py`](clean_cache/clean_cache.py) |
| `/core:analysis:todo-inventory` | [`todo_inventory/todo_inventory.py`](todo_inventory/todo_inventory.py) |
| `/core:quality:secrets-audit` | [`secrets_audit/secrets_audit.py`](secrets_audit/secrets_audit.py) |
| `/core:quality:link-check` | [`link_check/link_check.py`](link_check/link_check.py) |
| `/core:quality:claude-md-audit` | [`claude_md_audit/claude_md_audit.py`](claude_md_audit/claude_md_audit.py) |
| `/core:quality:changelog-gen` | [`changelog_gen/changelog_gen.py`](changelog_gen/changelog_gen.py) |
| `/mcp-sentrux:install-pre-push` | [`install_pre_push_hook.sh`](install_pre_push_hook.sh) |

---

## 5. Конвенции для новых скриптов

Если добавляешь новый скрипт — придерживайся стиля шаблона:

1. **Подпакет, а не один файл.** Если у скрипта есть конфиг, тесты, или больше одной функции — выноси в `scripts/<name>/` с `<name>.py`, `<name>.toml`, `README.md`, опционально `tests/`.
2. **README обязателен.** Минимум: «Что находит / Запуск / Колонки / Когда полезно / Ограничения».
3. **Конфиг через TOML.** CLI-флаги перекрывают значения, дефолтный конфиг рядом с `.py`.
4. **Запуск из корня.** Все пути относительные от корня проекта. Не использовать `cd`.
5. **Stdlib first.** Внешние зависимости — только если без них нельзя. Указать в README раздел «Требования».
6. **Slash-команда для частого.** Если скрипт планируется к регулярному вызову — завести `.claude/commands/<ns>/<name>.md` с однострочным описанием.
7. **Учёт здесь.** После создания добавить строку в подходящий раздел этого README.

---

## 6. Замер сети букв — `letters_baseline.py` (letters-retrain 0.4, β7)

Измерение, не гейт (код выхода 0; 2 — ошибка вызова; порогов PASS/FAIL нет). Не путать с `capture_baseline.py` (покрытие S7) и `day1_capture_check.py` (качество кадров). Данные и модель вне git — пути к главному дереву, `PYTHONPATH` = корень дерева с кодом. Все команды — через `machine_gate.sh light <сессия>`.

- **Сим** (диски кодом сима, истина = буква и угол рендера, дефекты 0, смещение 10–20 px): `python scripts/letters_baseline.py sim --models-dir /abs/Inspector_bottles/data/models --data-root /abs/Inspector_bottles/data [--letters ПЕРМИ | --all] [--angles 0,45,...,315] [--per-cell 4] [--seed 0] [--json-out out.json]`
- **Кадры дня №1** (`<корень>/<БУКВА>/a<УГОЛ:03d>_<индекс>.png`): `python scripts/letters_baseline.py dir <корень> --crop none --models-dir /abs/Inspector_bottles/data/models` (`--crop pipeline` — полный кадр камеры через плагины рецепта `letter_robot_sim`).
- **Код 2, без таблицы и без `--json-out`:** `dir --crop none` на кадре с большей стороной > 512 px (полный кадр; нужен `--crop pipeline`); `dir --crop pipeline` на кадре ≤ 512 px (уже вырез; нужен `--crop none`); `dir --crop pipeline`, когда круг не найден ни на одном прочитанном кадре; `sim --data-root` с пресетом вне дерева скрипта; буквы нет в каталоге сима (сообщение называет каталог и его буквы). Вывод обоих скриптов (и `day1_capture_check.py`) — UTF-8, в том числе в трубу под `python -I`.
- Печатает top-1, долю ниже порога 0.5, полноту по буквам, топ-5 путаниц, ошибку угла (по модулю симметрии, без неё, с инвертированной истиной, медиана по углам сетки). `--help` показывает оба режима и все флаги. Тесты: `scripts/tests/test_letters_baseline.py` (реальный движок — при `LETTERS_BASELINE_DATA_ROOT=<дерево>/data`, иначе skip).
