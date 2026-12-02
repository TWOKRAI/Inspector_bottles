# Задание исполнителю: довести JIW (T0′) до готовности к слиянию

Ты продолжаешь чужую работу. Пишешь код и документы, гоняешь тесты и **всё записываешь в файлы**. Проверяет другой агент (Claude, «проверяющий»);
решения о слиянии принимает владелец. Все ответы и отчёты — по-русски, простым языком, с числами.

## 1. Где что лежит

| Что | Где |
|---|---|
| Репозиторий | `D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles` (Windows, Git Bash) |
| Твоё рабочее дерево | `.claude\worktrees\jiw`, ветка `fix/journal-purge-interval-warn` (на начало задания HEAD — коммит с этим файлом) |
| Слепые тесты | коммит `bcd289b15` в ветке `test/jiw-read-field` (дерево `.claude\worktrees\jiw-t2`) |
| Действующая спецификация | `docs/reports/2026-12-02_journal-interval-warn-spec.md` (v4.2, раздел «v4»); история v3 — `…-spec-v3.md`, действует только там, где v4 на неё ссылается |
| Почему так | `docs/reports/2026-12-02_config-validation-architecture.md`, карта `docs/maps/config-flow.md` |
| Правила проекта | `CLAUDE.md` и `.claude/CLAUDE.md` (прочитать разделы про тесты, коммиты и «Tests before a merge into main») |
| Твои отчёты | `docs/reports/jiw-delegation/` (создай; по файлу на шаг) |
| Вердикты проверяющего | `docs/reports/jiw-delegation/check-NN.md` |

Задача одной фразой: вместо `NumberRule` (реализация `e579462bf`) сделать общий читатель `read_field` поверх поля Pydantic-схемы; `run_config_value`
становится его обёрткой; ключи `purge_interval_sec` и `sync_busy_timeout_sec` — поля двух малых схем; `number_rule.py` удаляется новыми коммитами.

## 2. Запреты

- Нет `git push`. Нет слияния в `main`. Нет `--force`, `reset --hard`, `--no-verify`. Ветку не пересобирать без шага 5.
- Не редактировать тесты слепого тестера: `test_read_field.py`, `test_config_key_schemas_pre.py`, `test_purge_interval_warning.py`, `test_sync_wait_rule.py`.
  Считаешь тест неверным — запиши в отчёт (вход → ожидание теста → что по спеке) и остановись по этому пункту.
- Не трогать `plans/queue/ORDER.md`, `defects.md`, `plan.md` журнала, `CLAUDE.md`, `.claude/`, настройки и хуки.
- В дереве `main` лежат чужие незакоммиченные правки: туда не писать. Чужие деревья и ветки не удалять.
- Не делать работу T2+: `sanitize`, разборщики истории, `FieldMeta`/`SchemaBase`, `busy_timeout_sec`, `retention_sec`.

## 3. Окружение

- Python только `D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.venv\Scripts\python.exe`, `PYTHONPATH` = корень твоего дерева. **Никогда `uv sync`**
  (заменит CUDA-сборку torch на CPU), даже если хук просит. Перед первым прогоном выведи `import multiprocess_framework as m; print(m.__file__)` — путь внутри `jiw`.
- Каждая тестовая команда — через гейт: `bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" <light|medium|heavy> jiw-delegate <команда>`.
  `light` < 2 мин, `medium` 2–5 мин; `heavy` (> 5 мин) — только в своём окне (`request` / `release`); код 75 = окна нет, команда не запускалась.
- Тесты фреймворка запускать из `multiprocess_framework/modules`.
- Коммиты: Conventional Commits, тема ≤ 72 символов, трейлеры по одной строке в конце: `Why:`, `Layer:`, `Refs: plans/2026-11-27_journal-unified-service/plan.md`;
  `Co-Authored-By:` — свою модель, не чужую. Стейджить только явные пути. Pre-commit хук может молча откатить коммит (пробелы в конце строк) — после каждого коммита проверяй `git log -1` и `git status`.

## 4. Шаги

### Шаг 1. База (отчёт `01-baseline.md`)
`git cherry-pick bcd289b15`. Отчёт тестера потерян, поэтому сними базу сам: прогони четыре тестовых файла из раздела 2, запиши число passed/failed по
каждому и тип ошибки красных. Ожидание: новые тесты красные (`AttributeError`/`ImportError`); храповик в твоей ветке красный, пока есть `NumberRule`.
Расхождение с ожиданием — находка, записать.

### Шаг 2. Реализация (отчёт `02-green.md`) — потом СТОП
Строго по разделу «v4» спецификации (DESIGN v4, FILES v4, Acceptance v4). Копий сборки «прочитать + предупредить» быть не должно (`check_field` в фасаде).
Приёмка: все четыре файла зелёные; радиус из «Тестовый радиус v4»; `ruff check` и `ruff format --check`; `scripts/validate.py`; команда храповика даёт 0;
`sentrux check .` (CLI), если доступен — новых нарушений слоёв нет. Остановись и жди `check-02.md`.

### Шаг 3. Предсказания поломок (`03-predictions.md`) — отдельным коммитом ДО прогона
Для каждого заявленного свойства: какой патч его ломает и какие тесты поимённо покраснеют. Минимум: причины отказа (bool, str, не число, nan/inf,
нижняя и верхняя граница), `check_mode`, `warn_rejected(None)`, `try/except` вокруг писателя, `KeyError` на чужой ключ, `raw is None` в `run_config_value`,
`config_check: off`, умолчание из поля схемы, оба внутренних вызова с `mode="off"`.

### Шаг 4. Матрица и документы (`04-matrix.md`, `05-docs.md`) — потом СТОП
Применяй патчи по одному, прогоняй те же файлы без `-k`, таблица «предсказано / получено», после каждого патча восстанови файл и в конце покажи чистый
`git status`. Несовпадение — находка: объясни, патч эквивалентен или тест слаб; тесты не правь.
Документы: `README.md`, `STATUS.md`, `DECISIONS.md` модуля `data_schema_module`; `DECISIONS.md` и `STATUS.md` модуля `process_module` (где описан интервал уборки).
После правки `DECISIONS.md` — `python -m scripts.sync`, затем `validate.py`. В ADR назвать переходные части и что остаётся на T2–T5. Жди `check-04.md`
(это ревью кода; самому себе ревью не засчитывается).

### Шаг 5. Перед слиянием (`06-premerge.md`) — потом СТОП
Только после `check-04.md` с `APPROVED`. `git rebase main`. Ловушка: часть docs-коммитов ветки уже перенесена в `main` другими хешами; при конфликте
файлы `docs/reports/2026-12-02_journal-interval-warn-spec*.md` бери из ветки, `plans/queue/inbox/*` и `…config-validation-architecture.md` — из `main`.
Затем в окне `heavy`: полный набор фреймворка (`cd multiprocess_framework/modules && python ../../scripts/run_framework_tests.py`, около 45 мин),
`validate.py`, тесты `Services/documents`, `Services/journal`, `Plugins/io/otel_export`, `multiprocess_prototype/backend/tests`
(там тест К5 `test_hot_rebuild_provenance_acceptance.py`). Каждый красный назови по реестру `plans/queue/defects.md` (известные: C-106, C-113, C-127, C-132, C-20);
красный вне реестра блокирует. Укажи дерево прогона (`git rev-parse HEAD`, `git merge-tree --write-tree main HEAD`). **Не сливай.**

## 5. Формат каждого отчёта

1. `STATUS: DONE | BLOCKED`.
2. Что сделано; коммиты (хеш и тема).
3. Команды и хвост их вывода дословно (числа passed/failed). Не пересказ.
4. Предсказано / получено, если применимо.
5. Что истолковал сам, а не нашёл в спеке.
6. «Что осталось открытым / ненадёжно» — раздел не бывает пустым.
7. Вопросы проверяющему.

Правила честности: не пиши «работает», «невозможно», «гарантировано» без команды и вывода рядом. Пропущенный шаг назови пропущенным.
Две неудачные попытки на одном месте — `STATUS: BLOCKED` и остановка, не третья наугад. Отчёты коммить вместе с шагом.
После СТОП напиши владельцу одну строку: «Шаг N готов, отчёт: <путь>».

## 6. Правила, добавленные после проверки шага 2 (действуют для всех следующих шагов)

1. **«Было и до меня» доказывается на `main`,** а не на базе своей ветки: временное дерево в своей временной папке, полная команда и вывод дословно.
2. **Слова «детерминированный», «флейк», «тайминг» — только с доказательством:** строка кода, где считается значение; от чего оно зависит
   (часы, порядок потоков, данные); минимум три прогона, для часов — со сдвигом `time.monotonic`.
3. **Команды целиком:** гейт, cwd, `PYTHONPATH`, все имена файлов. Заглушки вида `<5 файлов диффа>` не принимаются.
4. **Дельта поведения** обязательна при замене реализации: таблица «вход / было / стало», включая numpy, `Decimal`, `Fraction`, подклассы, `None`.
5. **Новый публичный API проверяй за пределами спеки:** для каждого обещания докстринга («не бросает», «на браке есть причина») придумай
   схему или вход, которого нет в таблице (другой тип поля, alias, другая граница), и покажи вывод. Не выполнил обещание — это находка, а не мелочь.
6. **Самооценка не заменяет проверку.** Не пиши оценок «качество выше среднего»; пиши, что ты проверил и что нет.
7. **`--amend`** — только для своего последнего неопубликованного коммита и только ради сообщения или хука; коммит с отчётом не переписывать.
8. **Красный вне реестра:** приложи черновик строки для `defects.md` (симптом, команда, вывод, есть ли на `main`); вносит его ведущий.
9. **Открытые пункты спеки,** которые уже можно выполнить, выполняй на этом же шаге или называй пропущенными поимённо.
10. **«Дословно» и кавычки** — только копия из реального вывода. Нет вывода под рукой — пересказ без кавычек или прогон заново.

Команды (подставь свой cwd; тесты фреймворка — из `multiprocess_framework/modules`):

```bash
ROOT="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/jiw"
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
GATE="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh"
export PYTHONPATH="$ROOT"
cd "$ROOT/multiprocess_framework/modules"
bash "$GATE" medium jiw-delegate "$PY" -m pytest data_schema_module/tests tests/test_import_cycles_ratchet.py -q
bash "$GATE" medium jiw-delegate "$PY" -m pytest process_module/tests/test_purge_interval_warning.py process_module/tests/test_f2_task29_*.py -q
cd "$ROOT"
bash "$GATE" medium jiw-delegate "$PY" -m pytest Services/documents/tests Services/journal/tests/test_journal_hazards.py -q
bash "$GATE" light jiw-delegate "$PY" scripts/validate.py
```
