# 1.5j — предсказания инъекций для правок круга 1 ревью (до прогона)

Дата: 2026-12-02. Дерево прогона: отдельное `journal-t15j-inj` на `40509a57a` (не рабочее дерево задачи). Разрешение владельца
на прогоны поломок — 12-02. Предсказания записаны и закоммичены ДО прогона; ожидаемые красные — поимённо.

Базовая линия: все названные тесты зелёные на `40509a57a` (прогон — фаза 2, здесь не прогнано).

| № | Свойство | Файл и патч | Ожидаемые красные |
|---|---|---|---|
| R1 | `write(voice=False)` не подаёт голос | `batch_drain.py`, `write`: вернуть вызов голоса отказа потока в `write` независимо от `voice` (старое поведение до круга 1) | `test_batch_drain_close_race.py::test_write_without_voice_reports_thread_start_failure_instead_of_voicing`; `test_journal_hazards.py::test_thread_start_failure_voice_is_not_heard_under_journal_lock` |
| R2 | Журнал подаёт голос отказа потока после замка | `journal.py`, `_warn_deferred`: убрать вызов `state.worker.voice_thread_failure()` | `test_journal_hazards.py::test_thread_start_failure_voice_is_not_heard_under_journal_lock` (голос не прозвучит вовсе: `heard == []`) |
| R3 | Метка отказа потока доходит до `deferred` | `journal.py`, `_send`: не класть `_QUEUE_THREAD_FAILED` в `deferred` | то же, что R2 |
| R4 | `join`/`is_alive` кончившегося потока читаются как «потока нет» | `batch_drain.py`: в `flush` и `close` вместо `_alive(thread, ...)` вызывать `thread.join(...)` и `thread.is_alive()` напрямую | `test_batch_drain_close_race.py::test_stdlib_join_race_on_finished_drain_thread_reads_as_gone[RuntimeError]` и `[AssertionError]` |
| R5 | Отказ старта потока не теряет записи (И13, новый вид) | `batch_drain.py`, `_ensure_thread`: `self._thread = thread` до `thread.start()` и без `try/except` | `test_thread_start_failure_keeps_records_queued_and_voices_once`; `test_queued_record_survives_drain_thread_start_failure` |
| R6 | `_stop_inflight` задан в `__init__` | `otel_export/plugin.py`: убрать `self._stop_inflight = 0` | ни один тест: свойство не закреплено (ожидаем «0 красных», это находка, а не ошибка предсказания) |

Если красные расходятся с таблицей — расхождение называется находкой и закрывается тестом автора, как в матрице 12-01.
