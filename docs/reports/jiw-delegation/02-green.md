# Шаг 2 — реализация GREEN-2 по v4.2

## STATUS: DONE

## Что сделано; коммиты (поверх `9bd8bb31c`, новые коммиты поверх `e579462bf`, ветка не пересобиралась)

| Хеш | Тема | FILES v4 |
|---|---|---|
| `ea8624fac` | feat(data_schema_module): читатель read_field и надстройки в validators | п. 4 |
| `3e1fb0d3e` | feat(data_schema_module): фасад экспортирует read_field и надстройки | п. 5 (первая половина) |
| `aad600929` | refactor(process_manager_module): run_config_value — обёртка read_field | п. 7 |
| `aeb7f7350` | refactor(process_module): _PurgeIntervalSchema — читатель по полю схемы | п. 8 |
| `942e8853e` | refactor(documents): _SyncWaitSchema — читатель по полю схемы | п. 9 |
| `0b7966767` | refactor(data_schema_module): удалён core/number_rule.py и старые имена | п. 5 (вторая половина) + п. 6 |

Порядок коммитов отличается от нумерации FILES v4: фасад сначала ДОБАВЛЯЕТ новые имена рядом со старыми
(`3e1fb0d3e`), а снимает старые последним коммитом вместе с удалением `number_rule.py` (`0b7966767`) —
иначе промежуточные коммиты ломали бы импорты `observability_wiring.py`/`Services/documents/wiring.py`.
Каждый коммит серии оставляет дерево рабочим. `Services/documents/tests/test_sync_wait.py` не тронут
(п. 10: «как в `e579462bf`, без изменений»).

Реализация (`multiprocess_framework/modules/data_schema_module/core/validators.py`):
- `read_field`: первая строка `default = schema_cls.model_fields[key].default` (чужой ключ → `KeyError`),
  судья — один `model_validate({key: raw})`, причина из `errors()[0]` (`type`, `ctx`) по таблице v4:
  `float_type` — по классу входа (`bool` → `str` → `int` «не конечное число» → иной «тип <имя>, нужно число»),
  `finite_number`, `greater_than` («не больше»), `greater_than_equal` («меньше»), `less_than_equal` («больше»),
  границы `format(x, ".15g")`; тип вне таблицы → `значение не подходит`. `msg`/`input` ошибки не читаются.
- `check_mode`, `warn_rejected` (причина `None` — пустая операция; `mode="off"`/`warn=None` — молча;
  `warn` в `try/except Exception`), `check_field` (единственная сборка «прочитать + предупредить»),
  `read_config_key` (не словарь/нет ключа → умолчание молча; иначе `check_field` с `check_mode(cfg.get("config_check"))`;
  чужой ключ → `KeyError` до чтения словаря).
- `_sane_interval` зовёт `check_field` через фасад (копии сборки нет — решение лида v4.2); `_purge_interval` и
  `_sync_wait` зовут `read_config_key`; писатели (`_unwired_log.warning`, `_logger.warning`) читаются в момент
  вызова; `mode="off"` у двух внутренних вызовов (`sweep_process_documents`, `_sweeper_loop`) не тронут.
- `run_config_value`: `raw is None` → `(model_fields[key].default, True)` до читателя; иначе
  `read_field(RunConfig, key, raw)` → `(value, reason is None)`; `KeyError` в обеих ветках.

## Команды и вывод (дословно)

Все прогоны — через `scripts/machine_gate.sh` (`light`/`medium`, сессия `jiw-delegate`), Python — `.venv`
главного дерева, `PYTHONPATH` = корень `jiw`.

### Приёмка: четыре файла зелёные

```
$ pytest data_schema_module/tests/test_read_field.py process_module/tests/test_purge_interval_warning.py -q
227 passed, 3 warnings in 3.11s            (exit=0)

$ pytest Services/documents/tests/test_config_key_schemas_pre.py Services/documents/tests/test_sync_wait_rule.py -q
19 passed, 1 warning in 2.74s              (exit=0)
```

### Тестовый радиус v4

```
$ pytest data_schema_module/tests tests/test_import_cycles_ratchet.py -q
861 passed, 3 warnings in 7.40s            (exit=0)

$ pytest process_module/tests/test_document_sweeper_hazards.py process_module/tests/test_document_sweeper_thread.py \
    process_module/tests/test_observability_documents_hazards.py \
    process_manager_module/tests/test_run_config_and_view.py process_manager_module/tests/test_run_config_and_view_hazards.py -q
141 passed, 26 warnings in 23.81s          (exit=0)

$ pytest Services/documents/tests Services/journal/tests/test_journal_hazards.py -q
FAILED Services/documents/tests/test_sync_wait.py::test_hazard_batch_name_lock_bounded_by_sync_wait
1 failed, 404 passed, 1 warning in 187.09s (exit=1)

$ pytest logger_module/tests/test_std_logger_guard.py -q
FAILED logger_module/tests/test_std_logger_guard.py::test_no_bare_stdlib_logger_outside_whitelist
1 failed, 65 passed, 2 skipped in 16.03s   (exit=1)

$ python scripts/validate.py
  Валидация ОК!  (exit=0)
```

### Храповик

```
$ git grep -F -n NumberRule -- 'multiprocess_framework/**/*.py' 'Services/**/*.py' 'Plugins/**/*.py' \
    'multiprocess_prototype/**/*.py' ':!**/tests/**'; echo $?
(вывод пуст) 1
```

### ruff (файлы диффа)

```
$ ruff check <5 файлов диффа>
All checks passed!
$ ruff format --check <5 файлов диффа>
5 files already formatted
```

Репо-широкий `ruff check .` даёт 1 ошибку — `E501` в `multiprocess_prototype/backend/tests/test_bootstrap_run_gate.py:60`
(последний коммит файла `123d0b47f`, файл вне моего диффа, пре-exist); `ruff format --check .` репо-широко не чист
и на базе (432 файла) — широкий прогон не является гейтом, гейт проекта — pre-commit хуки на изменённые файлы
(прошли на каждом коммите серии).

### sentrux check . (CLI 0.5.7)

```
✗ [Error] no_god_files: 4 god file(s) found (fan-out > 15)
    Services/journal/tests/test_command_origin.py (fan-out=17)
    Services/device_hub/tests/test_r2s1d_hazards.py (fan-out=17)
    Services/device_hub/drivers/robot_driver_v2/ops.py (fan-out=17)
    Services/device_hub/drivers/robot_driver_v2/driver.py (fan-out=16)
✗ 1 violation(s) found
```

Сравнение с базой (`42ae0ebc8`, временное дерево, удалено после прогона): нарушение БАЙТ-В-БАЙТ то же
(те же 4 файла, те же fan-out). Новых нарушений слоёв нет; нарушение `no_god_files` — пре-exist, файлы вне диффа.

## Предсказано / получено

| Проверка | Ожидание | Получено |
|---|---|---|
| 4 файла приёмки | зелёные | 227 + 19 passed, 0 failed — совпало |
| радиус v4 | зелёный | зелёный, кроме двух известных/пре-exist красных ниже |
| храповик | 0 вхождений, код 1 | 0 вхождений, код 1 — совпало |
| validate.py | ОК | exit=0 — совпало |
| sentrux | новых нарушений нет | список нарушений равен базовому — совпало |

## Находки (красные, не от моего диффа)

1. **`test_std_logger_guard.py::test_no_bare_stdlib_logger_outside_whitelist`** — известный **C-106**
   (`plans/queue/defects.md:383`: шесть голых `getLogger` — `camera_device/plugin_base.py:469,:956`,
   `camera_device/session.py:51`, `hikvision_camera/driver.py:63`, `hikvision_camera/service.py:13`,
   `prototype/frontend/widgets/chrome/run_control.py:32`). Список совпал с реестром дословно; файлы вне диффа;
   красных не стало больше.
2. **`Services/documents/tests/test_sync_wait.py::test_hazard_batch_name_lock_bounded_by_sync_wait`** — красный
   `assert 0.0 < wait_sec <= 0.3` со значением `0.3000000000001819` (эпсилон над границей). **В РЕЕСТРЕ
   `defects.md` НЕТ** (grep по `sync_wait`, `sync_busy`, `batch_name_lock_bounded` — пусто). Проверено, что
   дефект пре-exist и не от диффа: на базе `42ae0ebc8` (отдельное временное дерево) тест красный с **тем же
   значением** `0.3000000000001819` — то есть красный детерминированный, а не тайминговый, и одинаков до и после
   моих правок. Файл теста и арифметика срока (`_write_group`, Services/journal) моим диффом не тронуты.
   По правилу шага 5 «красный вне реестра блокирует» — регистрация за координатором; фиксирую здесь заранее.

   **Поправка (check-02, круг 1): вывод «детерминированный, а не тайминговый» неверен — см. `02b-fixes.md`.**
   Зависит от абсолютного показания `time.monotonic()` (аптайм машины); на `main` `7a083b12f` красный тоже.

## Что истолковал сам, а не нашёл в спеке

- Порядок коммитов (см. таблицу выше): промежуточное состояние фасада «старые + новые имена» выбрано, чтобы
  каждый коммит оставлял дерево рабочим; нумерация FILES v4 это не запрещает.
- «Копий сборки быть не должно» (v4.2): `_sane_interval` зовёт `check_field` из фасада, а не пару
  `read_field` + `warn_rejected`, хотя п. 3 DESIGN v4 показывает пару — п. 1 DESIGN v4 («сборка живёт в одном
  месте — `check_field`; её зовут `read_config_key` и `_sane_interval`») и раздел «Решено лидом при ревью v4.1»
  (п. 2) новее и конкретнее.
- `warn_rejected` получает `default=value` из `check_field` (значение при браке и есть умолчание поля) —
  так строка «взято …» печатает умолчание схемы без второго чтения `model_fields`.
- `read_config_key` читает `model_fields[key]` ПЕРВОЙ строкой (до проверки словаря): тест требует `KeyError`
  на чужой ключ и при отсутствующем в словаре ключе.
- Хуки `ruff-format` и pre-commit дважды откатывали коммит (переформатирование) — повторный `git add` + коммит;
  один раз — WARNING «subject 73–75 > 72» и «trailers в один блок»: эти коммиты переделаны `--amend` до
  чистого прохождения (хеши выше — финальные).

## Что осталось открытым / ненадёжно

- Красный `test_hazard_batch_name_lock_bounded_by_sync_wait` вне реестра `defects.md` — до регистрации
  координатором шаг 5 по правилу «красный вне реестра блокирует» будет заблокирован этим тестом. Прошу решения
  (зарегистрировать как известный / признать дефектом ветки — по моим прогонам он пре-exist).
- Свойство-оракул Hypothesis (300 примеров) прошёл, но недетерминирован по набору примеров — теоретически
  может найти вход вне моей таблицы классов на другой машине; таблица причин покрывает классы из `_ANY`.
- `run_config_value` на `raw=None` для чужого ключа бросает `KeyError` — как и раньше; контракт не менялся,
  но старый текст докстринга «Ключ не из RUN_CONFIG_KEYS» теперь фактически проверяется по `model_fields`
  (то же множество; расхождения быть не может, т.к. `RUN_CONFIG_KEYS = tuple(RunConfig.model_fields)`).
- `sentrux check` прогнан на дереве без свежего индекса graphify (хук пишет «graphify не найден») — проверка
  правил слоёв честная, но срез графа мог быть кэшированным.

## Вопросы проверяющему

1. Красный `test_hazard_batch_name_lock_bounded_by_sync_wait` (пре-exist, детерминированный эпсилон
   `0.3000000000001819 > 0.3`, вне реестра): регистрирует координатор, или считать блокером шага 5?
2. Порядок коммитов серии (фасад сначала добавляет, потом снимает) — приемлемо, или требуется пересборка
   под нумерацию FILES v4 (ветку не пересобирать без шага 5, поэтому спрашиваю до любых действий)?
