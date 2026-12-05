# 1.5m-race: предсказания инъекций ДО прогона (2026-12-06)

Код на `a1f2c2ceb`. Каждая поломка вносится отдельно во временном дереве. «Ждём» — полный список тестов, которые
должны покраснеть среди перечисленных файлов; любой лишний или недостающий красный — расхождение.

Файлы прогона: `process_module/tests/test_health_state_once_blind.py`, `…/test_plugin_levels_once.py`,
`logger_module/tests/test_windowed_zero_window_blind.py`, `…/test_windowed_zero_window.py`,
`Plugins/io/robot_io/tests`, `Plugins/io/robot_draw/tests`. Сначала база на чистом дереве: всё зелёное, число
собранных тестов записать.

## Часть C (фреймворк)

| # | Поломка | Ждём красные |
|---|---|---|
| C1 | `state.py`: убрать `with _HEALTH_STATE_LOCK` (двойная проверка и повторное чтение остаются) | H1, H2, H3, H4 |
| C2 | `state.py`: убрать повторную проверку внутри замка, замок и перечитывание после конструктора оставить | H1, H2, H3, H4 |
| C3 | `state.py`: убрать перечитывание атрибута после конструктора | ничего (известный пробел: реентерабельный тест есть только у уровней) |
| C4 | `telemetry.py`: убрать `with _PLUGIN_LEVELS_LOCK` | `test_l1_two_first_callers_get_one_store` |
| C5 | `telemetry.py`: убрать перечитывание после конструктора | `test_reentrant_first_call_from_constructor_keeps_inner_store` |
| C6 | `telemetry.py`: `RLock` → `Lock` | `test_reentrant_first_call_from_constructor_keeps_inner_store` (по сроку join) |
| C7 | `windowed_voice.py`: убрать условие `window > 0` | `test_v1_zero_window_is_never_suppressed_when_earlier_stamp_decides_last`, `test_negative_window_is_not_suppressed_when_clock_goes_back` |

## Часть D: `robot_io`

| # | Поломка | Ждём красные |
|---|---|---|
| R1 | `shutdown` не ставит `_closed = True` | S4, S5, S5b, `test_closed_check_and_append_are_one_critical_section` |
| R2 | проверка `_closed` в `_enqueue` вынесена перед `with self._deque_lock` | S5, `test_closed_check_and_append_are_one_critical_section` |
| R3 | `shutdown` без `jobs_dropped += N` | S1, S5b, `test_shutdown_clears_deque` |
| R4 | `start()` не снимает `_closed` | S4 |
| R5 | `_forward_job`: `self._client.request` вместо локальной `client` | S6 |
| R6 | пометка «в отправке» не ставится при `popleft` | S7, `test_second_shutdown_during_request_does_not_name_the_job_twice` |
| R7 | `_count_dropped` не снимает пометку (`finally` остаётся) | `test_shutdown_during_failure_report_of_counted_job_does_not_call_it_unknown` |
| R8 | убрать снятие пометки в `finally` | `test_unexpected_failure_before_accounting_still_removes_in_flight_mark` |
| R9 | убрать все три снятия пометки | S9 (все параметры), тест из R7, тест из R8 |
| R10 | `shutdown` читает пометку, но не забирает | `test_second_shutdown_during_request_does_not_name_the_job_twice` |
| R11 | инцидент `cancelled` пишется под `_deque_lock` | `test_hanging_cancel_report_does_not_hold_deque_lock` |
| R12 | убрать инцидент `cancelled` | S1, S2, `test_shutdown_clears_deque`, тест из R11 |
| R13 | `_publish_lock` заменён на `contextlib.nullcontext()` | обязательно `test_concurrent_publish_failures_give_one_warning`; прочие красные — только сторожа порядка публикаций, перечислить |

## Часть D: `robot_draw`

| # | Поломка | Ждём красные |
|---|---|---|
| W1 | приращение `jobs_dropped` в ветке полной очереди без замка | D1 |
| W2 | приращение `jobs_dropped` в ветке «нет клиента» без замка | D1 |
| W3 | `self._client.request` вместо локальной `client` | D2 |
| W4 | health ветки полной очереди под `_counters_lock` | `test_hanging_enqueue_incident_does_not_hold_counters_lock` |
| W5a | `client.request` под `_counters_lock` | `test_hanging_forwarder_does_not_hold_counters_lock[ipc]` |
| W5b | лог успеха под `_counters_lock` | `test_hanging_forwarder_does_not_hold_counters_lock[log]` |
| W6 | убрать замок у `jobs_sent`, `points_total`, `hub_errors` | ничего (у них один пишущий поток) |

Повторы: C1, C2, C4, R2, W1, W2 и S5b под R1 — по 3 раза (зависят от переплетения потоков).
