# F1a доводка — предсказания инъекций (записаны ДО любого прогона инъекций, 2026-12-06)

Автор: developer claude-servo (сессия `claude-servo-f1a2`). Матрицу не гонял: её гонят в окне heavy по запросу лида.
Все тесты — в `Plugins/hub/device_hub/tests/`. «J-тесты» — `test_hold_immediate.py`; «SNB» — `test_stop_not_blocked.py`.
Инъекция — откат одной гарантии в `plugin.py` / `spi.py`; после каждой — откат инъекции.

| # | Инъекция (что убрать) | Должны покраснеть (и только они) | Остаются зелёными |
|---|---|---|---|
| I1 | Проверка п.8 в `_check_stop_protection` (`closed` всегда пуст) | `test_j6_marked_stop_executor_blocks_start` | всё прочее |
| I2 | Проверка `held` п.7 (`_intake_closed` всегда `False`) | `test_immediate_while_intake_closed[J1_jog_hold]`, `[J4_set_servo]` | J2, J3, J5, `test_hub_own_command_not_closed` |
| I3 | `passes_hold=True` у `jog_release` в `spi.py` | `test_immediate_while_intake_closed[J2_jog_release]`, SNB `test_immediate_ops_classified` | J1, J3, J4, J5 |
| I4 | Метка у `device_io` снова из `describe()["executors"]["device_io"]["preempt_on_pause"]` | `test_j7_label_read_from_preempt_on_pause_not_describe` (добавлен ровно ради этой инъекции) | прочие: на настоящем `ExecutorManager` `describe()` и `preempt_on_pause()` согласованы, без J7 инъекция осталась бы незамеченной |
| I5 | Вызов `_check_stop_protection` из `start()` убран (проверки нет вовсе) | SNB `test_unprotected_stop_reason`, `test_j6_marked_stop_executor_blocks_start`, `test_j7_*`, SNB `test_workers_warning`, `test_workers_warning_registry_before_start` (максимум рабочих не прочитан) | J1-J5 |
| I6 | Условие WARNING снова `total + 1 > workers` | SNB `test_workers_warning` (первая WARNING на 4 приборах с числом 4, а не 5) | `test_workers_warning_registry_before_start` (5 приборов: «(5)» и там, и там) |
| I7 | Текст WARNING снова «меньше числа приборов+1 (<n+1>)» | SNB `test_workers_warning`, `test_workers_warning_registry_before_start` | прочие |
| I8 | Убрать `preempted`-ответ в `_op_command` целиком (ветка удалена) | то же, что I2 | то же, что I2 |

Что инъекции НЕ проверят (честно): дребезг первого такта паузы (срок `held` истинно задан опросом до 2,0 с, а не точкой
времени); остаток п.7 (команда, прошедшая проверку перед закрытием приёма) — тестом не закрыт, записан в ADR-PH-005.
Для `test_pause_scenarios_r1_r3` (п.5) инъекция — вернуть блокирующий такт нельзя без правки фреймворка; тест красный
на слитом дереве до правки, это его «красное».
