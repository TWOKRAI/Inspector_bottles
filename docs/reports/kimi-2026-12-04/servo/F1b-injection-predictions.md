# F1b — прогнозы инъекций (лид, до прогона)

Дерево `f1b-dev`, база `381ce4be9`. Прогон: 5 файлов — `Services/device_hub/tests/test_vfd_stop_unconfirmed_acceptance.py` (слепой, 29
параметризованных случаев), `test_vfd_stop_bridge_busy.py` (12), `Services/modbus/tests/test_transaction_lock_timeout.py` (4),
`Plugins/hub/device_hub/tests/test_stop_not_blocked.py` (3 новых), `Services/device_hub/tests/test_spi_contract.py`.
Обозначения слепого файла: t1 `stop_with_carrier_lock_held…` (2: v1,v2), t2 `stop_write_error_text` (1), t3 `stop_without_link_text` (2),
t4 `pause_is_error_while_lock_held…` (2), t5 `tick_writes_pending_stop_with_poll_off…` (1), t6 `tick_under_held_lock…` (2),
t7 `run_and_set_freq_refused…` (2), t8 `pending_refusal_goes_before_draw…` (2), t9 `successful_stop_or_reset_fault_clears…` (2),
t10 `link_lost_before_stop…` (4), t11 `link_lost_after_failed_stop…` (2), t12 `pending_stop_survives_exhausted…` (1),
t13 `explicit_disconnect_drops…` (1), t14 `not_desired_failed_stop…` (1), сторожа g (4).

| # | Инъекция (одна правка, остальное как есть) | Красные в слепом (прогноз) | Красные в остальных |
|---|---|---|---|
| I1 | `Services/modbus/core/device.py`: `self._lock.acquire(timeout=max(0.0, lock_timeout_s))` → `self._lock.acquire()` | t1, t4, t6 — 6 | modbus `test_busy_raises_without_side_effects`; busy `test_stop_answers_fast_unconfirmed`; SNB `test_vfd_stop_via_busy_bridge`. Больше нет |
| I2 | `vfd_driver.py`, `_finish_stop`: `elif self.desired_connected:` → `elif False:` (флаг не ставится) | t1, t2, t5, t6, t7, t8, t9, t10, t12, t13 — 18. Зелёные: t3, t4, t11, t14, g | busy: те, что смотрят флаг или отказ (1,2,3,4-часть, 5,12 по заданию); `test_unconfirmed_text…` и `test_not_desired…` зелёные |
| I3 | `vfd_driver.py`: в `_op_run` и `_op_set_freq` строку `if self._stop_pending:` → `if False:` | t6, t7, t8, t9, t10 — 12 | busy `test_run_and_set_freq_refused_while_pending`; SNB — зелёные |
| I4 | `_finish_stop`: тело ветки `if text is None:` → `pass` (флаг не снимается) | t4, t5, t6, t7, t9, t10 — 13 | busy `test_tick_writes…`, `test_direct_stop_and_reset_fault_clear_pending`; SNB зелёные |
| I5 | `tick`: `if self._stop_pending and self._vfd_client is not None and self.is_connected:` → `if False and …` | t5, t6, t7, t10 — 9 | busy `test_tick_writes_pending_stop…`, `test_pause_attempts_stop_when_link_lost_before` |
| I6 | `manager.py`: `elif driver.stop_write_pending is True:` → `elif False:` | t12 — 1 (t10/t11 идут через Д14 и зелёные) | busy: 0–1 (`test_pause_all_reports_error_while_pending_and_link_down`, если драйвер там отключён) |
| I7 | `_finish_stop`: `if seq != self._stop_seq:` → `if False:` | 0 (слепой гонок не проверяет) | busy `test_newer_request_wins_over_older_write_outcome` — 1, больше нет |
| I8 | `spi.py`: в `OpSpec(name="stop", …)` убрать `, needs_link=False` | 0 (слепой зовёт драйвер через `driver_call`/`pause`) | `test_spi_contract` литерал `no_link` — 1; SNB `test_vfd_stop_reaches_driver_when_bridge_link_down` — 1 |
| I9 | `_finish_stop`: `elif self.desired_connected:` → `else:` | t14 — 1 | busy `test_not_desired_stop_is_unconfirmed_but_pause_skips` — 1 |
| I10 | `stop_without_link`: `return self._is_bridge() and bool(self.desired_connected)` → `return False` | t10 (2 параметра `carrier-disconnected`; `wire-drop` зелёные, если `is_connected` после обрыва провода остаётся истиной), t11 (1, `carrier-disconnected`) — 3 | busy `test_pause_attempts_stop_when_link_lost_before` — 1 |
| I11 | `disconnect`: после `was_pending = self._stop_pending` убрать две строки `self._stop_pending = False` и `self._stop_pending_text = None` | t13 — 1 | busy `test_explicit_disconnect_drops_pending_stop` — 1 |

Базовая линия без инъекций: слепой 29 passed, busy 12 passed, modbus 4 passed, SNB 16 passed (3 новых из них), `test_spi_contract` зелёный
(числа исполнителя). Любое расхождение с таблицей — находка, не подгонять.
