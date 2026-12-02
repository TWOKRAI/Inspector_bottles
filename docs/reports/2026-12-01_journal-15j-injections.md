# 1.5j — матрица намеренных поломок

Предсказания записаны и закоммичены до прогона. Наблюдаемое дописывает прогон. Патчи — отчёт исполнителя (ниже в колонке
«поломка»). Набор прогона одним процессом: `test_batch_drain_close_race.py`, `test_batch_drain_inflight_on_close.py`,
`Services/journal/tests/test_journal_hazards.py`, `test_loss_summary.py`, `test_otel_inflight_on_close.py`.

| № | Поломка | Предсказано красным |
|---|---|---|
| И1 | `close`: отданное без ответа считается `lost_on_close` | Р1, Р2, Р3, Р6; плюс Р5, Р10, `test_close_zero_timeout_counts_every_accepted_record`, `test_close_with_frozen_queued_storage_returns_and_counts_lost` и тесты автора, где `close` оставляет пачку в полёте |
| И2 | `_push`: поздний ответ не переносится в `written` | Р1, Р3, Р6 и тесты автора о позднем ответе |
| И3 | `_abandoned = True` вне секции `close` | Р4 |
| И4 | `_push`: убрана проверка брошенности перед куском | Р2, `test_close_between_abandon_check_and_handing_never_reaches_sink_or_goes_negative` |
| И5 | `_drain_inline` берёт записи мимо `_take_batch` | Р5 |
| И6 | `_NULL` без `on_drop` | Р7 |
| И7 | отчёт плоскости без счётчика процесса | Р7 и тест автора о строке WARNING (сверяет `without_sink`) |
| И8 | `status_report` без `_NULL.dropped` | Р7, Р8 |
| И9 | `status_report` без `undeclared_rejected` | Р9 |
| И10 | `reset_current_journal` не обнуляет | Р8 |
| И11 | `_queue_snapshot` без `inflight_on_close` | Р10 |
| И12 | проверка «брошено?» вынесена из секции `_progress` | только `test_close_between_abandon_check_and_handing_never_reaches_sink_or_goes_negative` |
| И13 | `_ensure_thread`: прежний порядок `self._thread` до `start()` | `test_thread_start_failure_keeps_records_queued_and_voices_once`, `test_queued_record_survives_drain_thread_start_failure` |

## Наблюдаемое

Базовый прогон без патча: собрано 109, прошло 109, 1 warning, 19.72 с. Каждая поломка — один процесс pytest через
`machine_gate.sh heavy` в окне `inspector-bottles-journal`. После каждой файл восстановлен из копии,
`git status --short` пуст. И3, И4, И12 — по три прогона.

Метки: Р1 `test_stuck_batch_is_in_flight_not_lost`, Р2 `test_taken_not_handed_and_channel_rest_are_lost`,
Р3 `test_late_failure_after_close_moves_to_sink_failed`, Р4 `test_close_zero_never_counts_a_record_twice`,
Р5 `test_flush_inline_racing_close_counts_in_flight`, Р6 `test_close_deadline_counts_in_flight_separately`,
Р7 `test_null_journal_writes_reach_plane_and_status`, Р8 `test_reset_current_journal_zeroes_null_count`,
Р9 `test_undeclared_rejections_in_status_lost`, Р10 `test_otel_stop_names_in_flight`.
Короткие имена: `zero_timeout` = `test_close_zero_timeout_counts_every_accepted_record`; `inside_sink` =
`test_close_from_inside_sink_returns_without_waiting_for_itself`; `own_inline` =
`test_close_from_own_inline_drain_waits_only_for_foreign_flight`; `late_partial` =
`test_late_partial_answer_splits_into_written_and_sink_failed`; `no_voice` =
`test_no_sink_voice_after_close_abandoned_the_batch`; `frozen` =
`test_close_with_frozen_queued_storage_returns_and_counts_lost`; `between_abandon` =
`test_close_between_abandon_check_and_handing_never_reaches_sink_or_goes_negative`; `warns_once` =
`test_unwired_journal_write_warns_once_per_process_cuts_name_and_skips_nonpositive`.

| № | Наблюдаемые красные | Совпало / расхождение |
|---|---|---|
| И1 | 11: Р1, Р2, Р3, Р5, Р6, Р10, `frozen`, `inside_sink`, `own_inline`, `late_partial`, `no_voice` | **Расхождение:** `zero_timeout` предсказан, но зелёный. Остальное совпало |
| И2 | 12: Р1, Р2, Р3, Р4, Р5, Р6, `zero_timeout`, `inside_sink`, `own_inline`, `late_partial`, `no_voice`, `frozen` | Предсказанные красные; сверх Р1/Р3/Р6 и тестов автора о позднем ответе красные ещё Р2, Р4, Р5 |
| И3 | прогон 1: Р4; прогоны 2 и 3: зелено (109 из 109) | **Расхождение:** Р4 ловит поломку 1 раз из 3 |
| И4 | 3 из 3: Р2, `between_abandon` | Совпало |
| И5 | 1: `own_inline` | **Расхождение:** предсказанный Р5 зелёный; красным стал не предсказанный `own_inline` |
| И6 | Р7 | Совпало |
| И7 | Р7, `warns_once` | Совпало |
| И8 | Р7, Р8 | Совпало |
| И9 | Р9 | Совпало |
| И10 | Р8, Р7, Р9, `warns_once` | Р8 совпал; сверх предсказания Р7, Р9, `warns_once` |
| И11 | Р10 | Совпало |
| И12 | 3 из 3: только `between_abandon` | Совпало |
| И13 | `test_thread_start_failure_keeps_records_queued_and_voices_once`, `test_queued_record_survives_drain_thread_start_failure` | Совпало |

Разбор расхождений (по чтению кода, отдельными прогонами не проверялся):

- И1, `zero_timeout`: тест сверяет только `totals()`. Второе число — сумма корзин; при поломке поздний ответ уводит
  `inflight_on_close` в -1, а `lost_on_close` остаётся 4, сумма прежняя (3). Раскладку по корзинам тест не видит.
- И5, Р5: в Р5 четыре записи идут одним куском, `_handed_items` их считает и без `_take_batch`, а ожидание `close`
  тест не проверяет. Свойство «`close` видит полёт inline-дренажа» сторожит только `own_inline`.
- И3: окно гонки узкое; детерминированного сторожа у этой поломки в наборе нет.

### Два каталога, пропущенные гейтом раньше

`logger_module/tests` и `channel_routing_module/observability/tests` целиком, одним процессом: 993 прошло,
1 упал, 2 пропущено, 40.54 с. Красный — `logger_module/tests/test_std_logger_guard.py::test_no_bare_stdlib_logger_outside_whitelist`:
6 вызовов `getLogger` в `Services/camera_device`, `Services/hikvision_camera`,
`multiprocess_prototype/frontend/widgets/chrome/run_control.py`. Ветка эти пути не меняла
(`git diff --name-only 12b2a56bd HEAD` по ним пуст), те же строки есть в merge-base `12b2a56bd`
(проверено `git grep`, тест на базе не прогонялся).

## Разбор расхождений лидом

Таблица предсказаний выше не правится. Три расхождения прогона:

- И1: `test_close_zero_timeout_counts_every_accepted_record` сверял только `totals()`; `inflight_on_close` уходил в −1 и сумма
  не менялась. Тест ужесточён автором (сверка корзин): под И1 краснеет.
- И3 ловился Р4 один раз из трёх (статистика). Добавлен детерминированный сторож
  `test_abandoned_flag_is_part_of_close_decision_section`: красный 3 из 3 под И3, зелёный на коде 3 из 3.
- И5: Р5 зелёный — четыре записи одним куском, ожидание `close` слепой тест не проверяет. Свойство сторожит
  `test_close_from_own_inline_drain_waits_only_for_foreign_flight` (тест автора). Принято; слепой тестер второй раз не
  запускается (правило: один раз на механизм).
