# R2-S1 — матрица инъекций после переноса на main

Роль: developer. Дерево `r2-servo-inj`, `a45c84682`. Прогнозы: `plans/robot-protocol-v2/tasks/R2-S1.injections.md`
(последний раздел) и прошлый прогон `docs/reviews/2026-11-26_task-R2-S1-injections.md`. Каждая инъекция внесена
инструментом Edit, после ряда `git checkout -- <файл>`. pytest-timeout не установлен, ряд ограничен `timeout`.

## База

| Набор | Файлы | collected | Итог |
|---|---|---|---|
| I | r2s1: servo_intent_acceptance, hazards, real_transport | 63 | 63 passed, 30.57 с |
| N3 (ряды N3-N5) | набор I + r2s1d: stop_gate_acceptance, hazards | 131 | 131 passed, 203.49 с |
| N1 | набор I + r2s1a: link_drop_acceptance, hazards | 148 | 148 passed, 324.91 с |

Первая попытка базы N1 с лимитом 150 с не уложилась в него (rc=124); результат базы N1 — из повторного прогона.
Отдельной базы набора N2 нет: его файлы целиком покрыты базами N3 (131) и N1 (148), общие 63 теста набора I;
вместе 216 тестов. Ряд N2 прогнан двумя запусками: набор N3 (131) и два файла r2s1a (85).
Каждый запуск: `machine_gate.sh heavy inspector-bottles-be timeout <150|500|600> <python> -m pytest <файлы> -q
--tb=line -p no:cacheprovider -rfE --durations=8`. Импорт `Services` — из дерева
`...\.claude\worktrees\r2-servo-inj\Services\__init__.py`.

## Правило сравнения (решение лида)

Прошлый прогон шёл до исправлений F2-F5. `git diff 30e45eab9~1 HEAD` по тестам: из `test_r2s1_hazards.py` убран
`servo_on_started_before_drop_does_not_release_new_latch`, добавлены 7 тестов:

- `on_written_while_new_connect_waits_does_not_leave_drive_enabled` (далее on_written_while_new_connect_waits)
- `on_waiting_for_lock_during_new_connect_is_not_written` (on_waiting_for_lock)
- `tick_postpones_reconnect_while_operator_servo_is_in_flight` (tick_postpones_reconnect)
- `tick_connect_postponed_by_busy_lock_is_not_a_failed_attempt` (tick_connect_postponed)
- `deferred_off_that_keeps_failing_publishes_once_per_mark` (off_keeps_failing)
- `servo_off_is_written_when_dropped_text_publication_raises` (off_written_when_publication_raises)
- `publication_failure_does_not_replace_servo_off_write_error` (publication_failure)

Красные из этих тестов расхождением не считаются: пометка «совпало (+новые)». RT — `test_r2s1_real_transport.py`;
RT-drop — `drop_seen_by_operation_latches_and_queued_jobs_never_reach_robot[fin], [rst]`. «Прежние N» — те же
тесты поимённо, что в прогоне 2026-11-26. Сокращения имён: aN = `test_aN_*` приёмки; прочие имена даны без `test_`
и могут быть обрезаны с конца (начало имени сохранено).

Файлы кода: `Services/device_hub/drivers/robot_driver_v2/`.

## Итог

29 рядов: 28 совпали с прогнозом, 1 расхождение (N3).

- **N3, расхождение.** Оба `repeated_device_connect_while_moving…` зелёные при снятой Д4. Объяснение по чтению
  кода, отдельным прогоном не проверено: в этих тестах робот едет, а `_run_on_connect` (driver.py:486-487) занятому
  роботу SERVO не пишет, а откладывает; на повторном подключении отложенная отметка не применяется. Поломка Д4 при
  едущем роботе на проводе не видна. Ловит её только a7 (робот стоит).
- **Ряды без красных:** I11 (допускался: перекрыт I18, вместе I11b даёт 9) и N5.
- **N5, пробел покрытия:** ожидание `_servo_lock` в `stop` / `abort` оператора не ловит ни один из 131 теста.
- **N2:** прогноз «и/или» выполнен только тестом рисков; `a9_stop_between_transport_close_and_open_is_written` в
  приёмке зелёный, причина не разбиралась.
- Тест `publication_failure_does_not_replace_servo_off_write_error` не покраснел ни на одном ряду матрицы.

## Что оставил открытым

- «Совпало» значит: покраснели названные тесты. Тексты падений по рядам не читались (кроме N4), поэтому красный
  по посторонней причине внутри названного теста не исключён.
- pytest-timeout не установлен; зависших рядов не было.
- Повторов рядов не было: флак среди красных или зелёных не исключён.
- Проверка осиротевших процессов pytest после остановленной в 20:04 базы не делалась (отклонена правами, лид снял
  запрос). Ряд I1 (около 20:05) мог идти одновременно с таким процессом; его лимит `timeout` истекал около 20:06.
- Ряды I1-I7 измерены в первом окне (около 20:05-20:11), остальные — во втором (21:12 и позже); между ними дерево
  по коду не менялось.

## Таблица

| Ряд | Патч (файл:строка) | Прогноз красных | Наблюдалось (collected 63, если не сказано иное) | Итог |
|---|---|---|---|---|
| I1 | driver.py:271-272 — умолчание `servo` → `True` | прежние 23; RT-drop | 28: прежние 22 (без убранного теста) + on_written_while_new_connect_waits, on_waiting_for_lock, tick_postpones_reconnect, off_keeps_failing; RT-drop | совпало (+новые) |
| I2 | state.py:413 — очереди снимаются, `_parked` прежний | прежние 12; RT-drop | 15: прежние 11 (a1_over_tcp, a2, a8_deferred ×2, a8_on_before_tick, a8_old_mark ×2, a16_away, new_connection_during_enqueue, link_reopened, late_replies) + on_written_while_new_connect_waits, on_waiting_for_lock; RT-drop | совпало (+новые) |
| I2b | driver.py:448 — `latch=False` | прежние 13; RT-drop | 16: прежние 12 (a1_over_tcp, a2, a4 ×2, a8_deferred ×2, a8_on_before_tick, a8_old_mark ×2, a16_away, new_connection_during_enqueue, link_reopened) + on_written_while_new_connect_waits, on_waiting_for_lock; RT-drop | совпало (+новые) |
| I3 | state.py:413 — `_parked = True` без снятия очередей | a4 ×2; RT-drop | 4: a4 [drop_seen_by_tick], [drop_seen_by_call]; RT-drop | совпало |
| I4 | ops.py:179-183 — SERVO 0 пишется раньше защёлки | a13 ×2 | 2: a13_failed_servo_off_still_latches [nak], [link] | совпало |
| I5 | state.py:1106 — `servo_off_admit` не ставит защёлку и не снимает очереди | прежние 7 | 8: a6, a9_off_survives, a13 ×2, a14, a15_latch_between_return_checks, a15_taken_return_is_not_requeued + off_written_when_publication_raises | совпало (+новые) |
| I6 | state.py:720-721 — `enqueue_job` без проверки `_parked` | прежние 3 | 3: a14, new_connection_during_enqueue, late_replies | совпало |
| I7 | driver.py:448 — `servo_off_pending=False` | прежние 8 | 9: прежние 8 (a8_deferred ×2, a8_repeated_connect, a8_on_while_busy, operator_on_between_tick_check, deferred_off_busy_nak, deferred_off_timeout, deferred_off_raw_oserror) + off_keeps_failing | совпало (+новые) |
| I8 | driver.py:448 — не новое подключение снимает отложенную отметку (`else: servo_off_done`) | a8_repeated_connect | 1: a8_repeated_connect_keeps_deferred_off | совпало |
| I9 | state.py:365 — `connect_begin` без проверки «желаемо» | a11 | 1: a11 | совпало |
| I10 | state.py:900 — park не смотрит на защёлку | a16_away | 1: a16_away | совпало |
| I11 | driver.py:379 — `was_connected = self._ready` | 0 допустим (перекрыт I18) | **0** (63 passed, collected 63) | совпало; ряд без красных |
| I11b | driver.py:379 и 405 — I11 вместе с I18 | прежние 6 | 9: прежние 5 (a4 [drop_seen_by_call], a8_old_mark ×2, new_connection_during_enqueue, link_reopened) + on_written_while_new_connect_waits, on_waiting_for_lock; RT-drop (прогноз разрешает красные RT) | совпало (+новые) |
| I12 | state.py:409 — новое подключение не снимает старую отметку (`or`) | a8_old_mark | 2: a8_old_mark [servo_on_at_connect], [servo_off_at_connect] | совпало |
| I13 | state.py:1125 — `servo_on_done` без проверки поколения | прежние 2 | 1: late_replies. Второй из прежних убран из файла; заменивший его on_written_while_new_connect_waits зелёный: в `_servo_enable` (ops.py:164 и 173) есть свои проверки поколения и связи | совпало (убранный тест) |
| I14 | driver.py:207 — замок серво заменён пустышкой (с `locked() -> False`) | прежние 2 | 6: operator_on_between_tick_check, tick_does_not_wait + on_written_while_new_connect_waits, on_waiting_for_lock, tick_postpones_reconnect, tick_connect_postponed | совпало (+новые) |
| I15 | state.py:696-697 и 708-709 — `requeue_*` без проверки `_parked` | прежние 2 | 2: a15_taken_return_is_not_requeued, taken_job_is_not_requeued | совпало |
| I16 | driver.py:687 — отложенное «ВЫКЛ» без `_sync_cancelled()` | прежние 3 | 3: operator_on_between_tick_check, deferred_off_is_not_written_after_stop [request_disconnect], [request_stop] | совпало |
| I17 | state.py:672 — тик не смотрит на `_connecting` | 1 | 1: tick_takes_nothing_while_connect_runs | совпало |
| I18 | driver.py:405 — переоткрытие внутри `connect` не делает подключение новым | 1 | 1: link_reopened_inside_connect_counts_as_new | совпало |
| I19 | state.py:477 — `disconnect_begin` не снимает отметку | 1 | 1: disconnect_clears_deferred_mark | совпало |
| I20 | state.py:1105 — отклонённое «ВЫКЛ» ставит `_parked` | прежние 2 | 2: refused_servo_off_does_not_latch [parking], [no_link] | совпало |
| I21 | driver.py:695 — NAK `E_BUSY` считается ошибкой | 1 | 1: deferred_off_busy_nak_is_retried_without_error | совпало |
| I22 | state.py:728-729 — `enqueue_return` без проверки `_parked` | 1 | 1: a15_latch_between_return_checks_and_append | совпало |
| N1 | jobs.py:187 — запись очереди задания без сеанса допуска (`self._admission()` → `None`) | ≥ 1 в link_drop_acceptance (a11) | collected 148; 3: a11_queued_job_admitted_before_drop_is_not_sent [enqueue_job-fin], [enqueue_job-rst]; r2s1a_hazards queued_item_from_old_session_does_not_close_new_connection [enqueue_job] | совпало |
| N2 | driver.py:395 — в `_connect_locked` вместо `_drop_link()` вызывается `transport.disconnect()` | ≥ 1 в stop_gate_acceptance (a9) и/или r2s1d_hazards | collected 131 + 85 = 216; 1: r2s1d_hazards stop_between_drop_and_open_in_connect_is_written (второй запуск: 85 passed) | совпало (a9 приёмки зелёный) |
| N3 | driver.py:475 — Д4 снята (`if False:`): повторный `connect()` при `servo: false` пишет SERVO 0 | оба `repeated_device_connect_while_moving…`; a7 и/или a8_repeated_connect | collected 131; 1: a7_repeated_connect_keeps_servo_and_jobs | **расхождение**: оба `repeated_device_connect_while_moving…` [robot_stop], [robot_abort] зелёные |
| N4 | driver.py:419-422 — `_connect_locked` не берёт `_servo_lock` вокруг `_run_on_connect` | on_written_while_new_connect_waits, on_waiting_for_lock, tick_connect_postponed | collected 131; 3: те же три | совпало |
| N5 | ops.py:111 — `stop` / `abort` оператора ждут `_servo_lock` (acquire + release до записи) | 0 в старых тестах (тогда это пробел покрытия) | collected 131; **0** (131 passed) | совпало; **находка: пробел покрытия**, ряд без красных |
