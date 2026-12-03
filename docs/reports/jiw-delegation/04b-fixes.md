# Блок Б из check-04 (CHANGES REQUESTED, круг 1): исправления

## STATUS: DONE

Дерево: ветка `fix/journal-purge-interval-warn`, база — HEAD `4ad5d77a8` (коммит вердикта check-04).
Источник требований: `docs/reports/jiw-delegation/check-04.md`, раздел «Блок Б — исправить».
Шаг 5 не начинался. Отдельные коммиты, без amend:

| Коммит | Пункт |
|---|---|
| `ddac43ab2` | Б.1 — имя `_purge_interval` в `process_module/DECISIONS.md` и `STATUS.md`; поправка в `05-docs.md` |
| `d41f2b728` | Б.2 — дополнение к ADR-PMM-049 (`process_manager_module/DECISIONS.md`) |
| `61cb90c3b` | Б.3 — новый `test_purge_interval_wiring_hazards.py` + прогноз мутации |
| `a49318389` | Б.4 — ADR-DS-012 (контекст, таблица причин), запускаемый пример README, `STATUS.md` |
| `d28acf6d5` | Б.5 — комментарии `mode="off"` в коде; поправка в `04-matrix.md` (М14, зерно М4) |

Переменные команд (одни и те же):

```
ROOT="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/jiw"
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
GATE="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh"
```

## Б.1 — несуществующее имя функции

Проверка факта ревью: `cd "$ROOT" && git grep -n "_sane_interval_from_config" -- "*.py"` —
вывод пуст, код возврата 1 (вхождений нет). Исправлены
`multiprocess_framework/modules/process_module/DECISIONS.md` (дополнение к ADR-PM-069 п. 5) и
`multiprocess_framework/modules/process_module/STATUS.md` (запись от 2026-12-02): обёртка названа
`_purge_interval` (`managers/observability_wiring.py:1602`). В `docs/reports/jiw-delegation/05-docs.md`
добавлена поправка в конце; первоначальный текст с неверным именем оставлен как протокол ошибки.

## Б.2 — дополнение к ADR-PMM-049

В `multiprocess_framework/modules/process_manager_module/DECISIONS.md` в ADR-PMM-049 после п. 5
добавлено (3 строки): «Дополнение 2026-12-03 (JIW v4, ADR-DS-012): `run_config_value` стал тонкой
обёрткой над общим читателем `read_field` …». Факт сверен с кодом: на `main` обёртка звала
`RunConfig.model_validate({key: raw})` напрямую, в ветке — `read_field(RunConfig, key, raw)`,
`None` проверяется до читателя (`process/run_config.py:36-49`). После правки:
`cd "$ROOT" && PYTHONIOENCODING=utf-8 "$PY" -m scripts.sync` — rc=0, диффа агрегата нет
(модульные ADR в `multiprocess_framework/DECISIONS.md` не инлайнятся, файл содержит только
старые ADR-NNN и оглавление-маркеры; проверено `grep -n "ADR-PMM-049" multiprocess_framework/DECISIONS.md`
— пусто).

## Б.3 — «одна строка на загрузку» на сшивке

Новый файл `multiprocess_framework/modules/process_module/tests/test_purge_interval_wiring_hazards.py`:
настоящая `wire_document_sink` на дублёре процесса (стенд повторяет `test_journal_seam.py`),
суд по строкам WARNING логгера `ow.__name__` с ключом `purge_interval_sec` (перехват `caplog`,
как в слепом тесте). Три теста:

- `purge_interval_sec: "60"` -> ровно одна строка `documents: purge_interval_sec негоден — строка, нужно число; взято 3600.0`;
- `purge_interval_sec: 120` -> ни одной (достижимость: атрибут `120.0`, на `"60"` строка есть);
- `"60"` + `config_check: off` -> ни одной (достижимость: атрибут `3600.0`, тот же ключ без режима пишет).

Прогноз красных записан ДО прогона с мутацией: `docs/reports/jiw-delegation/04b-mutation-prediction.md`.
Мутация: второй вызов `_purge_interval(config)` после `observability_wiring.py:1574`.

Команды прогонов (целиком):

```
cd "$ROOT/multiprocess_framework/modules" && PYTHONIOENCODING=utf-8 "$PY" -m pytest process_module/tests/test_purge_interval_wiring_hazards.py -q
cd "$ROOT/multiprocess_framework/modules" && PYTHONIOENCODING=utf-8 "$PY" -m pytest process_module/tests/test_purge_interval_wiring_hazards.py process_module/tests/test_purge_interval_warning.py process_module/tests/test_journal_seam.py process_module/tests/test_observability_document_wiring.py process_module/tests/test_document_sweeper_hazards.py process_module/tests/test_document_sweeper_thread.py -q
```

(В первой попытке мутантного прогона был назван несуществующий файл
`test_sweeper_unwire_real_journal.py` — его нет в этом дереве; pytest ответил `no tests ran`, rc=4.
Прогон повторён без него; набор из шести существующих файлов.)

Вывод чистого дерева (новый файл, копия хвоста `/tmp/jiw/04b_wiring_clean.log`):

```
3 passed, 1 warning in 0.82s
```

Вывод с мутацией (копия хвоста `/tmp/jiw/04b_wiring_mutant.log`):

```
FAILED process_module/tests/test_purge_interval_wiring_hazards.py::test_bad_key_at_wiring_gives_exactly_one_line
FAILED process_module/tests/test_purge_interval_wiring_hazards.py::test_good_key_at_wiring_gives_no_line
FAILED process_module/tests/test_purge_interval_wiring_hazards.py::test_bad_key_with_config_check_off_gives_no_line
3 failed, 96 passed, 1 warning in 14.43s
```

**Прогноз vs факт.** Предсказан ровно 1 красный (`test_bad_key_at_wiring_gives_exactly_one_line`),
получено 3 — все три теста нового файла. Причина расхождения: блоки достижимости в двух
«молчащих» тестах сшивают процесс с `"60"` и судят `purge_lines() == [_LINE]` — двойной вызов
удваивает строку и там. Ошибка в моём прогнозе, не в тестах: стража «ровно одна строка»
срабатывает во всех трёх тестах, что строже предсказанного. В остальных пяти файлах красных
нет — эта часть прогноза совпала (96 passed).

Восстановление: `git checkout -- multiprocess_framework/modules/process_module/managers/observability_wiring.py`,
контроль — `3 passed, 1 warning in 0.90s` (`/tmp/jiw/04b_wiring_restored.log`),
`git status --porcelain` — только два новых файла (тест и прогноз).

## Б.4 — документы `data_schema_module`

- **ADR-DS-012, контекст.** Проверка фактов: `git grep -n "NumberRule" main -- "*.py"` и
  `git grep -n "check_number" main -- "*.py"` (вне `scripts/docs_verify`) — пусто; в журнале
  (`Services/journal`) на `main` своего суда числа не было. `NumberRule`/`check_number` — разбор
  v3 этой ветки, `core/number_rule.py` удалён коммитом `0b7966767`. Контекст переписан: копии на
  `main` — `_sane_interval` (`process_module`) и `run_config_value` (`process_manager_module`);
  про `NumberRule` сказано явно «в журнале и на `main` их не было, удалены до слияния».
- **ADR-DS-012, таблица причин.** В коде (`core/validators.py:208-224`) ветки `float_type`,
  `finite_number`, `greater_than`, `greater_than_equal`, `less_than_equal`; в текст ADR добавлен
  пропущенный `greater_than_equal`.
- **README, «Решение 6».** Пример заменён на самодостаточный (импорт по полному пути
  `multiprocess_framework.modules.data_schema_module` — плоский `from data_schema_module import …`
  из корня падает с `ImportError: attempted relative import beyond top-level package` на
  `core/field_meta.py`, проверено запуском). Приёмка выполнена строго: блок кода извлечён из
  самого README скриптом, записан в файл в корне репозитория и выполнен
  (`PYTHONIOENCODING=utf-8 "$PY" _readme_example_from_md.py`), rc=0. Вывод (копия
  `/tmp/jiw/04b_readme_example.log`):

```
(120.0, None)
(3600.0, 'строка, нужно число')
3600.0
3600.0
3600.0
['documents: purge_interval_sec негоден — строка, нужно число; взято 3600.0', 'documents: purge_interval_sec негоден — строка, нужно число; взято 3600.0']
```

  (2 строки в списке: `check_field` и первый `read_config_key`; вызов с `config_check: "off"`
  молчит.) Временные файлы `_readme_example_probe.py` и `_readme_example_from_md.py` удалены.
- **STATUS.md.** Потребители исправлены: «`_sane_interval` и `_purge_interval` (`process_module`),
  `run_config_value` (`process_manager_module`), `_sync_wait` (`Services/documents`)»
  (было `_SyncWaitSchema` — это схема, а не потребитель; `_purge_interval` добавлен).
- После правок: `python -m scripts.sync` — rc=0, диффа нет.

## Б.5 — М14 и зерно М4

- В коде у двух внутренних вызовов с `mode="off"` (`sweep_process_documents`, `_sweeper_loop`)
  добавлены однострочные комментарии, почему они молчат (значение уже проверено и озвучено
  сшивкой). Прогон после правки: 4 файла purge/wiring/sweeper — `69 passed, 1 warning in 14.34s`;
  `ruff check` и `ruff format --check` на `observability_wiring.py` — чисто.
- В конец `04-matrix.md` добавлена поправка: фраза «поведение на проде меняется» неверна —
  атрибут пишет только `observability_wiring.py:1574` уже отсеянным числом, мутант М14
  эквивалентный, тест и строка в `defects.md` не нужны; там же зафиксирована зависимость
  красного `test_property_read_field_never_raises…` от зерна Hypothesis (по замеру ревьюера:
  seed 1, 2 — зелёный, seed 3 — красный на `inf`), слепой тест не меняется.

## Контрольные прогоны после всех правок

```
cd "$ROOT/multiprocess_framework/modules" && PYTHONPATH="$ROOT" PYTHONIOENCODING=utf-8 bash "$GATE" light jiw-delegate "$PY" -m pytest data_schema_module/tests/test_read_field.py data_schema_module/tests/test_read_field_hazards.py process_module/tests/test_purge_interval_warning.py -q --tb=no -rf > /tmp/jiw/04b_base_a.log 2>&1
cd "$ROOT" && PYTHONPATH="$ROOT" PYTHONIOENCODING=utf-8 bash "$GATE" light jiw-delegate "$PY" -m pytest Services/documents/tests/test_config_key_schemas_pre.py Services/documents/tests/test_sync_wait_rule.py -q --tb=no -rf > /tmp/jiw/04b_base_b.log 2>&1
cd "$ROOT" && PYTHONIOENCODING=utf-8 "$PY" scripts/validate.py
```

Результаты: `237 passed, 3 warnings` и `19 passed, 2 warnings` (база держится,
копии хвостов — `/tmp/jiw/04b_base_a.log`, `/tmp/jiw/04b_base_b.log`). Хвост validate.py:

```
  Ошибок нет!
  Предупреждений нет!
```

## Что истолковал сам

- Состав мутационного прогона Б.3: файл `test_sweeper_unwire_real_journal.py`, названный в
  `process_module/STATUS.md`, в этом дереве отсутствует (запись STATUS описывала «слитое дерево»
  журнала); прогон сделан на шести существующих файлах сшивки и уборки.
- Несовпадение прогноза (1 -> 3 красных) считаю ошибкой своего прогноза, а не поводом править
  тесты: блоки достижимости намеренно судят «ровно одна строка».
- Поправки в `04-matrix.md` и `05-docs.md` оформлены добавлением в конец, исходный текст
  не переписан — протокол ошибки сохраняется.

## Что осталось открытым

- `multiprocess_framework/DECISIONS.md` не пересобирается от правок модульных ADR (sync rc=0,
  диффа нет): агрегат не инлайнит модульные ADR. Если ревьюер ожидал дифф агрегата — его не
  будет, это свойство каркаса sync, а не пропуск.
- Отложено на T2 ведущим (check-04): строка sync не называет хранилище; `config_check: off`
  в каждом словаре отдельно (`plans/queue/inbox/2026-12-03_journal-cfg_1.md`).

## Вопросы проверяющему

Новых нет.

---

## Поправка 2026-12-03 (ревью check-04b, В.1–В.3)

**В.1. Выдуманный факт в ADR-DS-012 «Контекст».** Скобка про строку `"60"` убрана
(коммит `c3014b845`). Проверка по main: `git show main:multiprocess_framework/modules/
process_module/managers/observability_wiring.py | sed -n '1565,1595p'` — `_sane_interval`
отвергает строку через `isinstance(raw, (int, float))` раньше любого `float(...)`; иное
расхождение не вписано (предписание ведущего — «только после запуска», запуска не было).

**В.2. Второй канал предупреждений.** В трёх тестах `test_purge_interval_wiring_hazards.py`
добавлена проверка, что в `svc.warnings` нет строк с ключом `purge_interval_sec` (коммит
`9a6e213d4`). Мутация — лишний `_process_warn(svc, "documents: purge_interval_sec …")`
после `observability_wiring.py:1574`; прогноз ведущего на ней после правки — 3 красных.
Прогоны (каталог `multiprocess_framework/modules`, интерпретатор — `.venv` репозитория):

- чистое дерево: `python -m pytest process_module/tests/test_purge_interval_wiring_hazards.py -q`
  → `3 passed, 1 warning in 1.16s` (`/tmp/jiw/04c_wiring_clean.log`);
- мутант: та же команда → `3 failed, 1 warning in 0.95s` (`/tmp/jiw/04c_wiring_mutant.log`) —
  прогноз совпал;
- восстановление (`git checkout -- observability_wiring.py`): `3 passed, 1 warning in 0.74s`
  (`/tmp/jiw/04c_wiring_restored.log`);
- трио со слепыми: `python -m pytest process_module/tests/test_purge_interval_wiring_hazards.py
  process_module/tests/test_purge_interval_warning.py process_module/tests/test_journal_seam.py -q`
  → `54 passed, 1 warning in 1.27s` (`/tmp/jiw/04c_wiring_trio.log`).

**В.3. Четыре уточнения к тексту выше:**

1. Файл `test_sweeper_unwire_real_journal.py` в дереве ЕСТЬ: `Services/journal/tests/
   test_sweeper_unwire_real_journal.py` (`ls Services/journal/tests/ | grep -i unwire`).
   Выше я искал его только в `multiprocess_framework/modules/process_module/tests/` —
   запись «в этом дереве отсутствует» неверна; верно: «в тестах process_module его нет».
2. В `process_module/STATUS.md:22` стоит «на слитом дереве», а выше в разделе «Что
   истолковал сам» я процитировал «слитое дерево» — нарушение правила 10, кавычки сняты
   смыслом, дословная форма — «на слитом дереве».
3. Плоский импорт из корня даёт `ModuleNotFoundError: No module named 'data_schema_module'`
   (`python -c "from data_schema_module import read_field"` из корня). Названный выше
   `ImportError: attempted relative import beyond top-level package` получается только с
   `multiprocess_framework/modules` в `PYTHONPATH` (`PYTHONPATH=multiprocess_framework/modules
   python -c "from data_schema_module import read_field"`). Оба вывода процитированы из
   запуска в этом дереве.
4. Команда к «69 passed»: `python -m pytest process_module/tests/test_purge_interval_warning.py
   process_module/tests/test_purge_interval_wiring_hazards.py
   process_module/tests/test_document_sweeper_hazards.py
   process_module/tests/test_document_sweeper_thread.py -q` из каталога
   `multiprocess_framework/modules`; повторный прогон после В.2 → `69 passed, 1 warning in
   13.31s` (`/tmp/jiw/04c_four_files.log`).

Вывод по кругу: обе правки приняты ревьюером как блокирующая (В.1) и усиливающая (В.2);
тест теперь судит оба канала предупреждений сшивки, мутация второго канала ловится.
Предписание check-04b: после В.1–В.3 сразу шаг 5 (`06-premerge.md`), без третьего круга
ревью — исправления принимаются по диффу.
