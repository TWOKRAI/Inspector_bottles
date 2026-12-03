# Шаг 1 — база (baseline)

## STATUS: DONE

## Что сделано; коммиты

- `42ae0ebc8 test(data_schema_module): слепая приёмка read_field, перевод H1-H14 с NumberRule` — cherry-pick `bcd289b15` из `test/jiw-read-field`. Конфликтов не было; `git status` после — чистый.
- Проверка окружения перед первым прогоном:
  `PYTHONPATH=. python -c "import multiprocess_framework as m; print(m.__file__)"` →
  `D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\jiw\multiprocess_framework\__init__.py` (внутри `jiw`, как требует спека).
- Прочитаны: задание (`docs/handoffs/2026-12-02_jiw-delegation-prompt.md`), спека v4.2 (`docs/reports/2026-12-02_journal-interval-warn-spec.md`), `CLAUDE.md`, `.claude/CLAUDE.md`.

## Команды и вывод (дословно, хвосты)

Все прогоны через гейт: `bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" light jiw-delegate .venv/Scripts/python.exe -m pytest <файл> -q --tb=line`. Фреймворковый файл — из `multiprocess_framework/modules`, остальные — из корня дерева.

### 1. `multiprocess_framework/modules/data_schema_module/tests/test_read_field.py`

```
FAILED data_schema_module/tests/test_read_field.py::test_facade_exports_the_five_functions_defined_in_validators[read_field]
...
FAILED data_schema_module/tests/test_read_field.py::test_number_rule_module_is_gone
FAILED data_schema_module/tests/test_read_field.py::test_ratchet_no_number_rule_outside_tests
190 failed, 8 passed, 3 warnings in 15.97s
```

Тип ошибки красных — `AttributeError`, образец дословно:

```
E   AttributeError: module 'multiprocess_framework.modules.data_schema_module' has no attribute 'read_field'
```

(`AttributeError` встречается в логе 368 раз — по два на большинство красных.)

### 2. `Services/documents/tests/test_config_key_schemas_pre.py`

```
FAILED Services/documents/tests/test_config_key_schemas_pre.py::test_every_field_has_a_static_default[_PurgeIntervalSchema]
FAILED Services/documents/tests/test_config_key_schemas_pre.py::test_every_field_has_a_static_default[_SyncWaitSchema]
2 failed, 1 passed, 1 warning in 13.09s
```

Тип ошибки — `AttributeError`, дословно:

```
E   AttributeError: module 'multiprocess_framework.modules.process_module.managers.observability_wiring' has no attribute '_PurgeIntervalSchema'
E   AttributeError: module 'Services.documents.wiring' has no attribute '_SyncWaitSchema'
```

### 3. `multiprocess_framework/modules/process_module/tests/test_purge_interval_warning.py`

```
29 passed, 1 warning in 3.31s
```

### 4. `Services/documents/tests/test_sync_wait_rule.py`

```
======================= 16 passed, 1 warning in 11.32s ========================
```

### Храповик (база)

```
$ git grep -F -n NumberRule -- 'multiprocess_framework/**/*.py' 'Services/**/*.py' 'Plugins/**/*.py' 'multiprocess_prototype/**/*.py' ':!**/tests/**' | wc -l
12
```

Распределение по файлам (дословно, `cut -d: -f1 | sort | uniq -c`):

```
      2 Services/documents/wiring.py
      2 multiprocess_framework/modules/data_schema_module/__init__.py
      6 multiprocess_framework/modules/data_schema_module/core/number_rule.py
      2 multiprocess_framework/modules/process_module/managers/observability_wiring.py
```

## Предсказано / получено

| Проверка | Ожидание задания | Получено |
|---|---|---|
| `test_read_field.py` | красный, `AttributeError`/`ImportError` | 190 failed / 8 passed, `AttributeError` — совпало |
| `test_config_key_schemas_pre.py` | красный (схем нет) | 2 failed / 1 passed, `AttributeError` — совпало |
| храповик | красный, пока есть `NumberRule` | красный: 12 вхождений ровно по тем 4 файлам, что названы в спеке — совпало |
| `test_purge_interval_warning.py` | зелёный (реализация `e579462bf` на месте) | 29 passed — совпало |
| `test_sync_wait_rule.py` | зелёный | 16 passed — совпало |

Расхождений с ожиданием нет. Находок нет.

## Что истолковал сам, а не нашёл в спеке

- Формулировку задания «храповик в твоей ветке красный, пока есть NumberRule» отнёс к тесту `test_ratchet_no_number_rule_outside_tests` внутри `test_read_field.py` (спека v4, FILES/Acceptance: «Сам храповик живёт в `test_read_field.py`»), а не к `test_purge_interval_warning.py` — тот зелёный по замыслу (W1–W6 принимают текущую реализацию).
- Прогон каждого файла сделал отдельной командой `light`, чтобы получить честные числа passed/failed по каждому файлу, как требует шаг 1.

## Что осталось открытым / ненадёжно

- 8 зелёных тестов внутри `test_read_field.py` до реализации — по коммиту тестера это «храповик и проверки удалённых имён зелёные»; поимённо не разбирал, приму как данность стадии T. После GREEN-2 весь файл обязан быть зелёным целиком.
- Не проверял, что в `test_read_field.py` нет тестов, случайно зелёных из-за старого API (`NumberRule` ещё экспортируется фасадом): если такие есть, на шаге 2 они могут неожиданно покраснеть — запишу тогда.
- Окно `heavy` на общей машине на момент базы не запрашивал; для шага 5 понадобится `request`.

## Вопросы проверяющему

1. Верно ли, что зелёные `test_purge_interval_warning.py` (29) и `test_sync_wait_rule.py` (16) на базе — это ожидаемое состояние (приёмка существующей реализации `e579462bf`), а не признак проблемы?
