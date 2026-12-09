# F1a доводка (пп. 1-8) — отчёт исполнителя (claude-servo, 2026-12-06)

Дерево `kimi-servo`, ветка `feat/kimi-servo`. Код: коммит `fix(device_hub): доводка F1a — защита СТОП в start(), закрытый приём`
(SHA — `git log -1 --format=%h -- Plugins/hub/device_hub/tests/test_hold_immediate.py`). Предсказания инъекций:
`docs/reports/kimi-2026-12-04/servo/F1a-dovodka-predictions.md` (записаны ДО любого прогона инъекций; матрица НЕ гонялась).

## Что сделано по пунктам

| п. | Итог |
|---|---|
| 1 | Переопределение `_do_configure` убрано; `_check_stop_protection(ctx)` — первая строка `start()`, до `_update_counters()`. Реестр команд к `start()` полон (`plugins/base.py`: авторегистрация в `_do_configure`, `start` в `_do_start`): условие «стоп и вопрос лиду» не наступило. |
| 2 | Метка `device_io` — `executor_manager.get("device_io") in executor_manager.preempt_on_pause()`; из `describe()` только `max_workers`. Тест J7 (добавлен ради инъекции I4). |
| 3 | Константы модуля `_DEVICE_IO`, `_DEVICE_STOP`; строки в `plugin.py` заменены (кроме текстов сообщений). |
| 4 | WARNING: условие `total > workers`, текст `device_hub: device_io.max_workers=<n> меньше числа приборов (<m>) — команды приборов могут ждать друг друга` (утверждён лидом). Одна за жизнь плагина. |
| 5 | `test_pause_scenarios_r1_r3`: вместо двух вызовов `reconcile_run_event` — такты по 0,05 с до `PAUSED`; сроки литералами R1 <= 0,8 с, R2/R3 <= 1,3 с (как в `test_pause_preempt.py`). |
| 6 | ADR-PH-005 дополнен: п.4 (текст WARNING), п.5 (`start()`, метка из `preempt_on_pause()`), новые п.6 (закрытый приём, шаг 0, остаток) и п.7 (стоп-исполнитель не меченый). Замер приёмки 6 и остатки `robot_park_all` в ADR уже были. |
| 7 | `OpSpec.passes_hold` (только `robot_jog_release`); `_op_command` отвечает `{"success": False, "error": "preempted"}`, если `immediate` без `preempts` и без `passes_hold` и у какого-либо меченого исполнителя `held`. Тесты J1-J5 + собственная команда хаба (`hik_release`). |
| 8 | Вторая причина `failure` «СТОП не защищён: исполнитель стоп-команд закрывается паузой (<имена>)»; одна ERROR на причину. Тест J6. `_stop_protection_reason` (строка) заменён на кортеж `_stop_protection_reasons` — две причины независимы. |

## Шаг 0 п.7 (перечень `immediate` без `preempts`)

Всего `immediate` 11 = 8 стоп-класса + 3: `robot_jog_hold` — отказ; `robot_jog_release` — проходит (`passes_hold`);
`robot_set_servo` (v1) — отказ. Движущей оборудование команды вне описания нет (`hik_enum`, `hik_release` — команды
хаба, не закрываются). Вопросов лиду нет.

## Изменённые старые тесты (вход / было / стало)

| Тест | Вход | Было | Стало |
|---|---|---|---|
| `test_stop_not_blocked::test_workers_warning` (A2) | 5 приборов после `start()` при `max_workers=4`, затем шестой | подстрока `меньше числа приборов+1 (5)`, условие `total+1 > workers` (первая WARNING на 4-м приборе) | `меньше числа приборов (5)`, условие `total > workers` (первая на 5-м); ровно одна WARNING |
| `test_workers_warning_registry_before_start` (A2) | 5 приборов в реестре до `start()` | `меньше числа приборов+1 (6)` | `меньше числа приборов (5)`; ровно одна WARNING |
| `test_pause_scenarios_r1_r3` (A1) | pause_all на сценариях r1-r3 | два вызова `reconcile_run_event` и `PAUSED` сразу (красный после F1p-R: такт неблокирующий) | такты до `PAUSED`, срок литералом (0,8 / 1,3 / 1,3 с) |
| `test_immediate_ops_classified` | перечень `immediate` | проверка `preempts` | + проверка `passes_hold` (только `robot_jog_release`) |
| `test_spi_contract::test_opspec_defaults` | умолчания `OpSpec` | кортеж из 5 полей | кортеж из 7 полей (+ `preempts`, `passes_hold`) |
| `test_no_private_driver_state` | число сканируемых файлов | 93 | 94 (новый `test_hold_immediate.py`) |
| `_Rig` / `make_rig` (SNB) | стенд | только `marked` | + `stop_marked` (метка у `device_stop`, нужна J6) |
| `conftest.make_ctx` | контекст плагина | `MagicMock` целиком | `command_manager` — `MagicMock` с `get_command_info`, отвечающим стоп-меткой; `services.executor_manager` — двойник с меткой `device_io` (см. «Открытое», п.1) |

## Замеры и прогоны (light, сессия `claude-servo-f1a2`, по файлам)

- Время начала B в приёмке 6 (`test_stop_a_then_b_measurement`, `-s`): `robot_stop B started 3.000 s after robot_stop A` — без изменений (остаток immediate).
- Целевые: `test_hold_immediate.py` (8 тестов), `test_stop_not_blocked.py` (12), `test_spi_contract.py`, `test_no_private_driver_state.py` — зелёные.
- `Plugins/hub/device_hub/tests` — все файлы по группам до правки двойника `held`: 306 passed (spi/robot/op-команды), 58 passed (readiness, хук, t55), остальные 369 passed + 41 error (причина — двойник без `reset_mock`, исправлено). После исправлений прогнаны повторно только группы с красным; итоговой единой строки по каталогу нет (окно лида).
- Файлы вне хаба, которые используют `DeviceHubPlugin` (`Services/device_hub/tests`, `multiprocess_prototype`, 17 файлов): 497 passed + 5 failed (двойник executor без `held`: `AttributeError`); после правки `test_c29_disconnect_acceptance`, `test_r2s1d_stop_gate_acceptance` повторно — 96 passed вместе с `test_hold_immediate`, `test_readiness_servo`.
- RED до GREEN: тесты J1-J7 писались ПОСЛЕ кода и сразу зелёные; красного прогона без кода НЕ делал. Их красное — в инъекциях I1-I5 (предсказания в файле выше), матрицу гонит лид.

## Что оставил открытым / ненадёжным

1. **Правка вне FILES: `Plugins/hub/device_hub/tests/conftest.py`.** Перенос проверки в `start()` сломал 92 теста readiness и 41 тест хука остановки: они зовут `plugin.start(ctx)` на `MagicMock`-контексте, у которого «менеджер команд» не отвечает dict'ом, и получали чужую причину «СТОП не защищён». Старый код вызывал проверку только из `_do_configure`, которого эти тесты не зовут, поэтому беды не видели. Починил в `make_ctx` (двойники «защищено»). Это правка вне списка FILES и вне согласования A3 — лид решает, оставить ли. Побочно: обычный `Rig` (все SPI-приёмки) раньше получал причину «не защищён» и ERROR от `MagicMock`-контекста, теперь нет; ни один тест на это не опирался.
2. Остаток п.7 тестом не закрыт: команда, прошедшая проверку `held` прямо перед закрытием приёма, исполнится (записан в ADR-PH-005).
3. J1-J4 опираются на опрос `held` до 2,0 с и приём закрыт, пока `p1` занят 1,0 с; на медленной машине окно (1,0 с) может закрыться раньше, чем тест пошлёт команду. Не проверял под нагрузкой.
4. Инъекция «вернуть чтение `describe()`» без теста J7 остаётся незамеченной (на настоящем `ExecutorManager` источники согласованы). J7 зовёт приватный `_check_stop_protection` напрямую.
5. Сроки PAUSED в `test_pause_scenarios_r1_r3` (R2/R3 — 1,3 с) взяты из `test_pause_preempt.py`, а не из задания (там только R1 <= 0,8 с); при R2/R3 литерал выбрал я.
6. `ruff format --check` ругается на `test_no_private_access.py` — файл не мой, не трогал.
7. Полные наборы, матрица инъекций, `sentrux`, `Services/device_hub/tests` целиком — не гонялись (окно лида).
