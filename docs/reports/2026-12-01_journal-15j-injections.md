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
