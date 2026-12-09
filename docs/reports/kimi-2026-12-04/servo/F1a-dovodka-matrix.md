# F1a доводка — матрица инъекций: наблюдено против предсказаний

Дата: 2026-12-06. Дерево `kimi-servo`, HEAD `847e933f6` до прогона, tracked-дерево чистое. Сессия окна `claude-servo-f1a2`,
окно heavy 11:46–13:06 (получено сразу после заявки, освобождено `release` по завершении).
Предсказания: `F1a-dovodka-predictions.md` (приняты как есть, не правились). Продуктовый код и тесты не менялись:
инъекции — временные точные подстановки (`inj2.py`: каждый паттерн ровно один раз, бэкап, откат в `trap`).
Целевые пути матрицы: `Plugins/hub/device_hub/tests` и `Services/device_hub/tests/test_spi_contract.py`, без `-k`.
Логи: `docs/reports/kimi-2026-12-04/servo/logs/f1a2-*.txt`.

## База (до инъекций)

`703 tests collected` (`f1a2-base-collect.txt`); прогон: **703 passed, 16 warnings, красных 0** (`f1a2-base.txt`, 352.9 с).

## Матрица I1–I8

Во всех строках «красные» — полный список `FAILED` из лога инъекции; всего тестов 703.

| # | Инъекция (применённая подстановка) | Предсказано (красные) | Наблюдено (красные) | Совпало |
|---|---|---|---|---|
| I1 | `plugin.py`: строка `closed = [...]` заменена на `closed: list[str] = []` | `test_j6_marked_stop_executor_blocks_start` | 1: `test_j6_marked_stop_executor_blocks_start` | да |
| I2 | `plugin.py`: тело `_intake_closed` -> `return False` | `test_immediate_while_intake_closed[J1_jog_hold]`, `[J4_set_servo]` | 2: `[J1_jog_hold]`, `[J4_set_servo]` | да |
| I3 | `spi.py`: строка `passes_hold=True` у `jog_release` удалена | `test_immediate_while_intake_closed[J2_jog_release]`, SNB `test_immediate_ops_classified` | 2: те же два | да |
| I4 | `plugin.py`: `if not is_marked(_DEVICE_IO):` -> `if io.get("preempt_on_pause") is not True:` | `test_j7_label_read_from_preempt_on_pause_not_describe` (и только он) | **104**: `test_j7_...` + 103 лишних (см. ниже) | **нет** |
| I5 | `plugin.py`: вызов `self._check_stop_protection(ctx)` в `start()` -> `pass` | SNB `test_unprotected_stop_reason`, `test_j6_marked_stop_executor_blocks_start`, `test_j7_*`, SNB `test_workers_warning`, `test_workers_warning_registry_before_start` | 4: `test_j6_marked_stop_executor_blocks_start`, `test_workers_warning`, `test_workers_warning_registry_before_start`, `test_unprotected_stop_reason` | **нет** (недостающий красный: `test_j7_label_read_from_preempt_on_pause_not_describe`) |
| I6 | `plugin.py`: условие `total <= workers` -> `total + 1 <= workers` | SNB `test_workers_warning` | 1: `test_workers_warning` | да |
| I7 | `plugin.py`: текст WARNING «меньше числа приборов ({total})» -> «меньше числа приборов+1 ({total + 1})» | SNB `test_workers_warning`, `test_workers_warning_registry_before_start` | 2: те же два | да |
| I8 | `plugin.py`: ветка `preempted` в `_op_command` удалена (2 строки) | то же, что I2 | 2: `[J1_jog_hold]`, `[J4_set_servo]` | да |

После матрицы `git status --short` по tracked-файлам пуст (строка `MATRIX END; tracked status: []` и повтор в `ALL END`).

### Несовпадения (находки, не правки)

**I4 — лишние красные (103).** Список в `f1a2-inj-I4.txt`; по файлам (`Plugins/hub/device_hub/tests/`):
`test_readiness_and_pause.py` 17, `test_readiness_keep_latch.py` 6, `test_readiness_pause_hazards.py` 10,
`test_readiness_pause_v2.py` 16, `test_readiness_pause_v2_hazards.py` 17, `test_readiness_servo.py` 15,
`test_readiness_servo_hazards.py` 11, `test_resume_run_start.py` 2, `test_tick_fails_limit_real_driver_v2.py` 9
(+ ожидаемый `test_hold_immediate.py::test_j7_...` = 104). Причина по тексту `conftest.py:64-65`: двойник
`_StopProtectedExecutors.describe()` возвращает `{"executors": {"device_io": {"max_workers": 64}}}` без ключа
`preempt_on_pause`; под I4 `io.get("preempt_on_pause") is not True` истинно, `device_io` попадает в `bad`, в `readiness()`
появляется лишняя причина `failure` «СТОП не защищён». Подтверждено выборочно: строки `AssertionError: assert [...'failure'}] == [...]`
в логе (проверен `test_readiness_and_pause.py:151/159/166`, у `test_j7` — `assert [] == [{...failure}]`);
остальные 100+ тестов по одному не разбирались. Предсказание «на настоящем `ExecutorManager` `describe()` и
`preempt_on_pause()` согласованы» верно для настоящего менеджера, но не для двойника из `make_ctx`: предсказание не учло, что
большинство тестов хаба идёт через двойник.

**I5 — недостающий красный.** `test_j7_label_read_from_preempt_on_pause_not_describe` под I5 зелёный (`f1a2-inj-I5.txt`: 4 красных).
Причина по тексту теста (`test_hold_immediate.py:130-146`): он сам зовёт `rig.plugin._check_stop_protection(rig.ctx)` после
`monkeypatch`, поэтому снятие вызова из `start()` его не задевает; первая его проверка `readiness == []` под I5 тоже верна.
Остальные четыре предсказанных красных получены; J1–J5 зелёные, как предсказано.

## Полные наборы (в том же окне, после матрицы)

| Набор | Путь | passed | failed | skipped | error | Время | Лог |
|---|---|---|---|---|---|---|---|
| plugins | `Plugins/hub/device_hub/tests` | 645 | 0 | 0 | 0 | 338.9 с | `f1a2-full-plugins.txt` |
| services | `Services/device_hub/tests` | 1469 | 0 | 6 | 0 | 1007.2 с | `f1a2-full-services.txt` |
| backend-tests | `multiprocess_prototype/backend/tests` | 472 | 0 | 0 | 0 | 64.0 с | `f1a2-full-backend-tests.txt` |
| backend-topology | `multiprocess_prototype/backend/topology` (каталог `tests/` внутри) | 88 | 0 | 0 | 0 | 10.2 с | `f1a2-full-backend-topology.txt` |
| command-module | `multiprocess_framework/modules/command_module/tests` | 171 | 0 | 0 | 0 | 6.7 с | `f1a2-full-command-module.txt` |

Красных в полных наборах нет; таблицы «тест / причина» нет. Числа взяты из итоговой строки pytest каждого лога.

## Что оставил открытым / ненадёжным

- Предсказания I4 и I5 не совпали с наблюдением (см. выше); я их не правил и не подгонял. Решение — исправить таблицу предсказаний или
  усилить/сузить тесты — за лидом.
- Причину 103 лишних красных I4 установил по двойнику в `conftest.py` и по выборке сообщений, а не разбором каждого теста.
  Реальное доказательство: прогон I4 с двойником, у которого `describe()` несёт `preempt_on_pause: True` (не делал: тесты менять нельзя).
- Матрица гонялась один раз на инъекцию. Тесты с потоками/таймерами (`test_readiness_pause_v2*`, `test_tick_fails_limit*`) на стабильность
  повтором не проверялись; в базе и полных наборах красных нет, но один зелёный прогон дребезга не исключает.
- «Collected» измерено числом только для базы (703). Для полных наборов число собранных отдельно не считал: passed+skipped
  равно итоговой строке, deselected/xfail в логах нет.
- Не проверено, падают ли что-либо из матрицы на чистом main-коде (не требовалось).
- Таймаут `machine_gate.sh wait --timeout` измеряется в минутах, не секундах (в брифе стояло 360); я брал 3 минуты на цикл. Окно было
  получено с первого `wait`, ожидания не было.
- Предсказания не покрывают дребезг первого такта паузы и остаток п.7 (так записано в самом файле предсказаний); матрица их тоже не проверяет.
