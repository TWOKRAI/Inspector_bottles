# 1.5i: предсказания break-injection (фаза 1, до прогона)

Дерево: `.claude/worktrees/journal-t15i`, ветка `feat/journal-sweeper`, HEAD `a15431791`. Файл написан до единого прогона:
ни тест, ни патч не запускались, код и тесты не правились. Строки кода и «было» прочитаны на HEAD `a15431791`.
Фаза 2 — по сообщению лида.

## Источники и правила чтения

- **A** — карточка `plans/2026-11-27_journal-unified-service/tasks/1.5i.md`, блок «Инъекции (предсказания лида до прогона)» I1–I12, и
  `docs/handoffs/2026-12-01_task-1.5i-teamlead.md` (строки 219–224: I4, I7, I8, I9). Отдельного списка исполнителя части A
  («I2, I3, I4, I5, I6, I10, I12 в `store.py`») в дереве нет: эти семь пунктов — те же I2–I6, I10, I12 карточки; конкретный
  патч в `store.py` в источнике не записан, я вывел его из названия и привёл ниже («патч выведен»). Нумерация тестов 1–10 в
  карточке = нумерация `contract/retention.md`, «Литералы тестов 1.5i» = порядок REDS в карточке; расшифровка номеров — по REDS.
- **B** — список части B, присланный лидом (слова исполнителя части B).
- **C** — таблица C1–C15 в `docs/reports/2026-12-02_journal-15i-part-c.md`, «Предлагаемые инъекции». Усечения «…» в именах
  тестов раскрыты поиском по `test_document_sweeper_hazards.py` (одно совпадение на префикс); помечено «(раскрыто)».
- Идентификаторы совпали в разных источниках, поэтому все переименованы: `A-I<n>` (карточка), `B-I<n>` (часть B), `C-C<n>` (часть C).
  Карточная I4 и B-I4 — один и тот же патч; A-I1 — тот же патч, что C-C2; A-I7, A-I8, A-I9 — карточные формулировки тех же мест, что
  B-I7, B-I8, B-I9. В фазе 2 одинаковый патч гонять один раз, сверяя результат с обеими строками предсказаний.
- Имя теста — литерал `путь::имя` (пути тестов не сокращены; в колонках «Файл» сокращены только файлы кода, расшифровка над таблицей). Ids параметров (`[…]`) — как в источнике; где источник
  параметр не называет, стоит «все параметры» и id надо снять `pytest --collect-only` в фазе 2.
- «Красные» — только те, что назвал источник. Если сверх названных возможны другие красные, это не предсказано: в фазе 2
  они — «лишний красный», объяснять по факту.

## Baseline (фаза 2)

| id | что | команда | ожидание |
|---|---|---|---|
| BASE | HEAD `a15431791` без патчей, весь набор строк ниже | не запускалось — «фаза 2». Через гейт `machine_gate.sh`, сессия `inspector-bottles-journal`, python — main `.venv`, `PYTHONPATH` = корень worktree, путь импорта доказать из того же cwd | 0 красных. Числа из чужих коммитов, не проверены: `Services/journal/tests` 717 passed; 3 слепых + 28 своих тестов части C. Набор файлов для фазы 2 — `Services/documents/tests/test_sync_wait.py`, `Services/journal/tests/test_sweep_stamp.py`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py`, `Services/journal/tests/test_wiring_slice.py`, плюс `Services/journal/tests/test_journal_hazards.py` (`top`) |

## Часть A — карточка (12 строк)

Файлы: `S` = `Services/documents/store.py`, `J` = `Services/journal/journal.py`, `W` = `multiprocess_framework/modules/process_module/managers/observability_wiring.py`,
`HB` = `multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py`.

| id | Гарантия | Файл, якорь | Было → стало (HEAD) | Ожидаемые красные (карточка) |
|---|---|---|---|---|
| A-I1 | пульс уборку не зовёт | `HB`, `_loop`, после `self._sweep_observability_session()` (L319) | добавить строку `self._sweep_documents()` (в `_loop` она стояла до `355669119` с комментарием «Ф8.5 (Р-8.5-В)…») = C-C2 | карточка: «8, 9» → `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_heartbeat_never_runs_document_sweep`. **Расхождение с C-C2:** часть C называет только `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_heartbeat_never_runs_document_sweep` и `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_heartbeat_does_not_sweep_on_any_thread`, не `test_sweeper_thread_lifecycle` |
| A-I2 | `claim_pass` пускает не всегда | `S`, `claim_pass`, L755–756 (патч выведен) | `if not _stamp_lets(raw, rev, min_age, moment):` / `    return False` → обе строки удалить (отметка по-прежнему пишется, всегда `True`) | `Services/journal/tests/test_sweep_stamp.py::test_one_pass_per_interval_among_four_journals`, `Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks`, `Services/journal/tests/test_sweep_stamp.py::test_foreign_revision_never_blocks_own`, `Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract` |
| A-I3 | `sync` ставит `PRAGMA busy_timeout` на остаток | `S`, `_insert_rows`, L518 (патч выведен) | `conn.exec_driver_sql(f"PRAGMA busy_timeout = {rest_ms}").close()  # целое, не привязка: PRAGMA` → строку удалить | `Services/documents/tests/test_sync_wait.py::test_sync_write_gives_up_after_sync_wait` |
| A-I4 | `PRAGMA` — только у `write_batch_sync`, `queued` ждёт `busy_timeout_sec` | `S`, `_insert_rows`, ветка `deadline is None`, L505–508 | внутри `with self._lock, self._adapter.connection() as conn:` перед `self._insert_numbered(conn, insert, rows)` добавить `conn.exec_driver_sql("PRAGMA busy_timeout = 500").close()` = B-I4 | `Services/documents/tests/test_sync_wait.py::test_queued_waits_busy_timeout_not_sync_wait` |
| A-I5 | нет правила «`m` меньше отметки» (перезагрузка) | `S`, `_stamp_lets`, L207 (патч выведен) | `return owner != rev or moment < mono or moment - mono >= min_age` → `return owner != rev or moment - mono >= min_age` | `Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks`, `Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract` |
| A-I6 | `now()` — после первого изменяющего оператора | `S`, `claim_pass`, L750–753 (патч выведен) | порядок: seed `conn.execute(text(_META_SEED), …)` → `moment = float(now())` → проверка `isfinite`. Стало: `moment = float(now())` и проверка `isfinite` — ДО строки seed | `Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract` |
| A-I7 | замок имени ждёт срок `W` | `J`, `_store`, L1244 | `if not self._take(state.lock, deadline):` → `if not self._take(state.lock, None):` = B-I7 | карточка: «2» → `Services/documents/tests/test_sync_wait.py::test_sync_wait_bounded_behind_own_process_writer`. Часть B уточняет: плечо 3 этого теста + `Services/documents/tests/test_sync_wait.py::test_hazard_series_summaries_share_one_sync_wait` |
| A-I8 | `purge_expired()` отметку не трогает | `J`, `purge_expired`, L1555 | `…self._sweep_storage(storage_name, states, moment, wall, mono, full=journal is None)` → `…, full=journal is None, interval=3600.0, passes={})` = B-I8 | `Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks` (плечо 4, по B) |
| A-I9 | отметку берёт только своя ревизия | `J`, `_sweep_storage`, L1668 | `if interval is not None and current and self._stamped.get(storage_name, False):` → без `current` = B-I9 | `Services/journal/tests/test_sweep_stamp.py::test_foreign_revision_never_blocks_own` |
| A-I10 | уборка кусками, не одной транзакцией | `S`, L158 (патч выведен) | `PURGE_CHUNK_ROWS = 2000` → `PURGE_CHUNK_ROWS = 10**9` (в `_purge_rows` один `DELETE … LIMIT :chunk` берёт всё; `count < PURGE_CHUNK_ROWS` → выход) | `Services/documents/tests/test_sync_wait.py::test_purge_releases_lock_between_chunks`. Иные красные (тесты автора на размер куска) — **не выведено из источника** |
| A-I11 | поток заводит шов процесса, не `wire_document_sink` | `W`, `wire_document_sink`, перед последним `return sink` (L1514) (патч выведен) | добавить `start_document_sweeper(svc)` перед `return sink` (вызов в `process_module.py` L793 остаётся: старт дважды останавливает прежний) | карточка: «8» → `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle` (первое утверждение: после `wire_document_sink` живых `documents-sweep-` нет), и `Services/journal/tests/test_wiring_slice.py::test_audit_through_real_seam`. Механизм красного во втором тесте **не выведен из источника** (карточка механизм не даёт) |
| A-I12 | пауза между кусками освобождает замок писателю | `S`, `_purge_rows`, L889 | `time.sleep(PURGE_CHUNK_PAUSE_SEC)  # вне транзакции и вне замка: ждущий писатель входит здесь` → `pass` (пауза возврата страниц L659 остаётся) | **вероятностная** (карточка и `Services/journal/DECISIONS.md` L235: «краснеет не в каждом прогоне»): `Services/documents/tests/test_sync_wait.py::test_purge_releases_lock_between_chunks` |

## Часть B — журнал (14 строк)

Сокращения файлов кода `S`, `J` — как в части A (`S` = `Services/documents/store.py`, `J` = `Services/journal/journal.py`).

| id | Гарантия | Файл, якорь | Было → стало (HEAD) | Ожидаемые красные (часть B) |
|---|---|---|---|---|
| B-I4 | `queued` не получает срок `sync`: `PRAGMA` не у `write_batch` | `S`, `_insert_rows`, ветка `deadline is None`, L505–508 | тот же патч, что A-I4 (добавить `conn.exec_driver_sql("PRAGMA busy_timeout = 500").close()`). Гонять один раз | `Services/documents/tests/test_sync_wait.py::test_queued_waits_busy_timeout_not_sync_wait` |
| B-I7 | замок имени в `_store` ждёт `W` | `J`, `_store`, L1244 | `if not self._take(state.lock, deadline):` → `if not self._take(state.lock, None):` | `Services/documents/tests/test_sync_wait.py::test_sync_wait_bounded_behind_own_process_writer` (слепой 2, плечо 3), `Services/documents/tests/test_sync_wait.py::test_hazard_series_summaries_share_one_sync_wait` |
| B-I7b | замки имён пачки в `_write_group` ждут `W` | `J`, `_write_group`, L723 | `if not self._take(lock, deadline):` → `if not self._take(lock, None):` | `Services/documents/tests/test_sync_wait.py::test_hazard_batch_name_lock_bounded_by_sync_wait` (плечо 1) |
| B-I7c | замок серий в `_submit_open` ждёт `W` | `J`, `_submit_open`, L900 | `if not self._take(state.lock, deadline):  # замок серий не взят за W: запись принята и потеряна` → `…self._take(state.lock, None):…` | `Services/documents/tests/test_sync_wait.py::test_hazard_collapsing_record_bounded_on_series_lock` |
| B-I7d | закрытие серий пачки ждёт `W` | `J`, `_close_batch_series`, L1067 | `if not self._sweep_series(state, timeout=None, deadline=deadline):` → `…deadline=None):` | `Services/documents/tests/test_sync_wait.py::test_hazard_batch_series_close_bounded`, `Services/documents/tests/test_sync_wait.py::test_hazard_series_summaries_share_one_sync_wait` |
| B-I8 | `purge_expired()` отметку не берёт | `J`, `purge_expired`, L1555 | `self._sweep_storage(storage_name, states, moment, wall, mono, full=journal is None)` → `…, full=journal is None, interval=3600.0, passes={})` | `Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks` (слепой 5, плечо 4) |
| B-I9 | отметку берёт только своя ревизия | `J`, `_sweep_storage`, L1668 | `if interval is not None and current and self._stamped.get(storage_name, False):` → `if interval is not None and self._stamped.get(storage_name, False):` | `Services/journal/tests/test_sweep_stamp.py::test_foreign_revision_never_blocks_own` (слепой 6) |
| B-I13 | хранилище без `ISweepStamp` убирается каждый такт | `J`, `_sweep_storage`, L1668 | `self._stamped.get(storage_name, False)` → `self._stamped.get(storage_name, True)` | `Services/journal/tests/test_sweep_stamp.py::test_hazard_storage_without_sweep_stamp_sweeps_every_tick` |
| B-I14 | отказ `claim_pass` — хранилище пропущено | `J`, `_sweep_storage`, except у `claim_pass`, L1673 | `won = False` → `won = True` | `Services/journal/tests/test_sweep_stamp.py::test_hazard_claim_pass_failure_skips_storage` |
| B-I15 | закрытый журнал шаг не начинает, `close` ждёт идущий | `J`, `purge_periodic`, L1602–1604 и L1609–1610 | цикл: `if not self._enter():` / `interrupted = True…` / `break` — удалить; `try:` / `total += self._sweep_storage(…)` / `finally:` / `self._leave()` — оставить только `total += self._sweep_storage(…)` (без `try/finally`) | `Services/journal/tests/test_sweep_stamp.py::test_hazard_closed_journal_never_starts_sweep_step_and_close_waits` (оба плеча) |
| B-I16 | отказ уборки: `removed` кусков идёт в `purged` | `J`, `_sweep_storage`, except уборки, L1699–1703 | блок `removed = _written_count(getattr(exc, "removed", 0))` / `if removed > 0:` / `with self._stats_lock: state.purged += removed` / `total += removed` — удалить (остаётся `self._say_failure(…)` и `continue`) | `Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_failure_counts_removed_chunks[4000-4000]` |
| B-I17 | `removed` — только положительное целое | `J`, `_sweep_storage`, L1700 | `if removed > 0:` → `if removed:` | `Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_failure_counts_removed_chunks[-3-0]` |
| B-I18 | негодный интервал — `ValueError` до хранилища | `J`, `purge_periodic`, L1589–1590 | `if not _is_number(interval_sec) or interval_sec <= 0:` / `raise ValueError(…)` — удалить обе строки | `Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_periodic_rejects_bad_interval_before_storage` (все 5 параметров: `0`, `-1.0`, `nan`, `inf`, `True`) |
| B-I19 | пачка из одних `queued` ждёт `busy_timeout`, не `W` | `J`, `_group_deadline`, L702–703 | `if all(state.delivery == DELIVERY_QUEUED for state, _ in items):` / `    return None` — удалить обе строки | `Services/documents/tests/test_sync_wait.py::test_hazard_queued_only_batch_waits_busy_timeout` |

## Часть C — поток уборки (15 строк)

### C-C1 … C-C8

`W` = `multiprocess_framework/modules/process_module/managers/observability_wiring.py`, `PM` = `multiprocess_framework/modules/process_module/core/process_module.py`,
`HB` = `multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py`.

| id | Гарантия | Файл, якорь | Было → стало (HEAD) | Ожидаемые красные (часть C) |
|---|---|---|---|---|
| C-C1 | шов процесса заводит поток | `PM`, `_wire_observability_hub`, L793 | `start_document_sweeper(self)` — удалить строку (импорт L778 остаётся) | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_process_wiring_starts_the_sweeper` |
| C-C2 | пульс не убирает | `HB`, `_loop`, после `self._sweep_observability_session()` (L319) | добавить `self._sweep_documents()` (метод заморожен, L645) | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_heartbeat_never_runs_document_sweep`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_heartbeat_does_not_sweep_on_any_thread` |
| C-C3 | стоп ждёт 0,5 с | `W`, `_await_sweeper`, L1700 | `if not event.wait(max(0.0, deadline - time.monotonic())):` → `if not True:` (вызов `wait` заменён на `True`) | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle` (плечо 2), `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_while_a_pass_runs`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_concurrent_unwire_during_a_pass`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once` (раскрыто) |
| C-C4 | `unwire` останавливает поток | `W`, `unwire_document_sink`, L1750 | `_stop_document_sweeper(svc)` — удалить строку | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_idle_stop_is_immediate_and_quiet` |
| C-C5 | отсев не конечного и > недели | `W`, `_sane_interval`, L1530 | `if not math.isfinite(value) or value <= 0 or value > MAX_PURGE_INTERVAL_SEC:` → `if value <= 0:` | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle` (плечо 4), `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic` (раскрыто; параметры `nan`, `inf`, `-inf`, `604800.5`, `1e10` — id снять `--collect-only`), `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_poisoned_interval_attribute_is_sanitised_too` |
| C-C6 | `bool` и строка — не число | `W`, `_sane_interval`, L1524 | `if isinstance(raw, bool) or not isinstance(raw, (int, float)):` → `if False:` | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic` (раскрыто; `True`, `"60"`; строка `"часто"` — тоже красный по `ValueError` в `float()`) |
| C-C7 | `purge_periodic` с периодом | `W`, `sweep_process_documents`, L1573–1575 | `if callable(periodic):` / `    return int(periodic(interval) or 0)` / `return int(purge() or 0)` → строки `if callable(periodic): …` удалить, остаётся `return int(purge() or 0)` | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle` (плечо 1), `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_repeat_and_concurrent_start_keep_one_thread` (раскрыто), `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_real_sweep_is_not_skipped_by_its_own_deadline` (раскрыто) |
| C-C8 | исключение тела не убивает поток | `W`, `_sweeper_loop`, L1629–1633 | `try:` + две строки (`interval = …`, `sweep_process_documents(svc, now=due)`) + `except Exception as exc: …_sweeper_say(…)` → без `try/except` (две строки напрямую) | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_body_exception_is_heard_and_the_loop_goes_on` (раскрыто), `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_throwing_logger_does_not_kill_the_loop` |

### C-C9 … C-C15

| id | Гарантия | Файл, якорь | Было → стало (HEAD) | Ожидаемые красные (часть C) |
|---|---|---|---|---|
| C-C9 | бросающий логгер не убивает поток | `W`, `_sweeper_say`, L1605–1608 | `try:` / `_process_warn(svc, message)` / `except Exception: pass` → только `_process_warn(svc, message)` | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_throwing_logger_does_not_kill_the_loop` |
| C-C10 | без догоняющей пачки | `W`, `_sweeper_loop`, L1636–1637 | `if due < moment:` / `    due = moment` — удалить | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_slow_pass_does_not_trigger_catch_up_burst` |
| C-C11 | расписание по `due` | `W`, `_sweeper_loop`, L1634 | `due += interval` → `due = time.monotonic() + interval` | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_schedule_steps_by_interval_from_due`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_body_exception_is_heard_and_the_loop_goes_on` (раскрыто) |
| C-C12 | новый поток ждёт выхода прежнего | `W`, `start_document_sweeper`, L1664 | `after = () if previous is None else (*previous.after, previous.done)` → `after = ()` | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once` (раскрыто) |
| C-C13 | остановка прерывает ожидание | `W`, `_sweeper_loop`, L1638 | `if stop.wait(max(_SWEEPER_MIN_WAIT_SEC, due - moment)):` / `    break` → `time.sleep(max(_SWEEPER_MIN_WAIT_SEC, due - moment))` / `if stop.is_set():` / `    break` | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_idle_stop_is_immediate_and_quiet`, `multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle` (плечо 1) |
| C-C14 | старт останавливает прежний | `W`, `start_document_sweeper`, L1662 | `previous.stop.set()` — удалить строку | **вероятностная** (отчёт C: два живых потока видны только в окне гонки; сам отчёт замок старта под инъекцией надёжным не называет): `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_repeat_and_concurrent_start_keep_one_thread` (раскрыто, «два живых потока»), `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_start_without_purge_stops_the_previous_thread` |
| C-C15 | старт ждёт прежний до 0,5 с | `W`, `start_document_sweeper`, L1686 | `_await_sweeper(svc, previous)` — удалить строку (вместе с обрамляющим `if previous is not None:`) | `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once` (раскрыто; `elapsed ≥ 0.45`, WARNING) |

## Предложено исполнителем фазы 1, лид подтвердит

Гарантии части A (`contract/retention.md`, «Уборка кусками», «Свой срок ожидания `sync`», «Отметка прохода»), у которых в
карточке нет инъекции. Колонка «вывод» — чем обоснован ожидаемый красный.

| id | Гарантия (retention.md) | Файл, якорь | Было → стало (HEAD) | Ожидаемые красные | Вывод |
|---|---|---|---|---|---|
| P-1 | пустая `rev` → `ValueError` | `S`, `claim_pass`, L741–742 | `if not isinstance(rev, str) or not rev:` / `raise ValueError(…)` — удалить | `Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract` | литерал 10: «`rev ""` → `ValueError`» |
| P-2 | `min_age_sec` не конечное → `ValueError` | `S`, `claim_pass`, L744 | `if not math.isfinite(min_age) or min_age < 0:` → `if min_age < 0:` | `Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract` | литерал 10: «`min_age_sec` `nan` → `ValueError`» |
| P-3 | нечитаемая отметка пускает | `S`, `_stamp_lets`, L203–204 | `except (TypeError, ValueError, KeyError, IndexError):` / `    return True` → `return False` | `Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract` | литерал 10: «в `sweep_stamp` записано `"{"` → `True`» |
| P-4 | замок экземпляра у `write_batch_sync` — со сроком | `S`, `_insert_rows`, L509 | `if not self._lock.acquire(timeout=max(0.0, deadline - time.monotonic())):` → `if not self._lock.acquire():` | `Services/documents/tests/test_sync_wait.py::test_hazard_write_batch_sync_gives_up_on_instance_lock`, `Services/documents/tests/test_sync_wait.py::test_sync_wait_bounded_behind_own_process_writer` (плечо 1) | первый — по имени теста; плечо 1 — retention.md литерал 2 («`write_batch_sync` берёт замок экземпляра со сроком», handoff, ловушка 2). Зависание под патчем возможно: гонять с join по сроку |
| P-5 | хранилище закрыли посреди цикла → выход | `S`, `_purge_rows`, L877–878 | `if self._closed and not was_closed:` / `    return removed` — удалить | `Services/documents/tests/test_sync_wait.py::test_hazard_store_closed_between_chunks_stops_purge` | только имя теста и retention.md («Хранилище закрыли после начала цикла → выход») — механизм красного **не выведен из источника** |
| P-6 | отказ куска несёт `removed` | `S`, `_purge_rows`, L886 | `raise _failure(action, exc, removed=removed) from None` → `raise _failure(action, exc) from None` | `Services/documents/tests/test_sync_wait.py::test_hazard_chunk_failure_keeps_written_chunks_and_reports_removed` | имя теста и retention.md («бросает `StorageFailure` с атрибутом `removed`») — **не выведено из источника** |
| P-7 | брак `sync_busy_timeout_sec`: `bool` | `Services/documents/wiring.py`, `_sync_wait`, L206 | `and not isinstance(raw, bool)` — удалить строку | `Services/documents/tests/test_sync_wait.py::test_sync_wait_key_values` | литерал 3: `True` → `2.0` |
| P-8 | брак: больше 60 | `Services/documents/wiring.py`, `_sync_wait`, L208 | `and 0 < raw <= _SYNC_WAIT_MAX_SEC` → `and 0 < raw` | `Services/documents/tests/test_sync_wait.py::test_sync_wait_key_values` | литерал 3: `61` → `2.0` |
| P-9 | действует `min(значение, busy_timeout_sec)` | `Services/documents/wiring.py`, L185 | `sync_busy_timeout_sec=min(_sync_wait(cfg), busy_timeout),` → `sync_busy_timeout_sec=_sync_wait(cfg),` | `Services/documents/tests/test_sync_wait.py::test_sync_wait_key_values` | литерал 3: `5.0` при `busy_timeout_sec: 3.0` → `3.0` |
| P-10 | `incremental_vacuum(pages)` ограничивает шаг | `Services/sql/adapters/sqlite.py`, L129 | `pragma = f"PRAGMA incremental_vacuum({int(pages)})"` → `pragma = "PRAGMA incremental_vacuum"` | **не выведено из источника**: `git grep` в `Services/*/tests/test_*.py` находит только двойники `incremental_vacuum(self, pages=None)`; теста на настоящий адаптер с `pages` не видно — вероятно, инъекция выживет (дыра покрытия) | — |
| P-11 | закрытое хранилище → `StorageFailure` у `claim_pass` | `S`, `claim_pass`, L746–747 | `if self._closed:` / `raise _closed_failure(…)` — удалить | **не выведено из источника**: теста на закрытый `claim_pass` в источниках не назван | — |

Не предложено: цикл возврата страниц (`S` L657–658) — без выхода по короткому шагу двойник с постоянным возвратом даёт бесконечный цикл (риск зависания). Формула `min_age = interval − min(60, interval / 10)` (`J` L1670) — часть B: `min_age = interval` должен покраснить `Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks` (литерал +3539 → `False`), но это моё чтение литерала; лид решит.

## Что осталось открытым и ненадёжным

1. Конкретные патчи A-I2, A-I3, A-I5, A-I6, A-I10, A-I11, A-I12 выведены мной из названия в карточке; исполнитель части A их
   в источнике не записал. Это не его слова.
2. Красные, названные источниками, — минимум. Патчи на общих точках (A-I10, A-I2) могут покрасить тесты автора, которых источники не
   называют; такие красные в фазе 2 — «лишние», не расхождение предсказания.
3. Расхождения источников: A-I1 против C-C2 (нужен ли `test_sweeper_thread_lifecycle`); A-I7 («2») против B-I7 (плечо 3 +
   hazard сводок); handoff L222 для I7 («тесты 2–4 автора») шире B-I7: его разнесли B-I7b, I7c, I7d. Записаны обе версии.
4. Ids параметров (`C-C5`, `B-I18`) — не из источника; снять `--collect-only`.
5. «Вероятностная» стоит у A-I12 (по тексту источника) и C-C14 (по указанию лида; в отчёте C у C14 пометки нет, ненадёжным там назван замок старта `_SWEEPER_LOCK`, на который инъекции нет).
6. Номера строк — на HEAD `a15431791`; после первого патча в фазе 2 строки сдвигаются, применять по цитате «было», не по номеру.

## Решения лида до прогона (2026-12-02)

- Предложения P-1…P-11 приняты как инъекции матрицы. Для P-10 и P-11 (теста нет) ожидаем «выживут»: это записывается как
  находка «свойство не закреплено», а не как ошибка предсказания.
- Добавлена P-12: патч `min_age = interval − min(60, interval/10)` → `min_age = interval` (в `Journal._sweep_storage`/где
  считается). Предсказание: красным должен стать хотя бы один тест `test_sweep_stamp.py`, зависящий от допуска раннего
  пробуждения; какой именно — не выведено, наблюдаем. Если все зелёные — находка «допуск не закреплён».
- Одинаковые патчи (A-I4 = B-I4, A-I1 = C-C2, A-I7/I8/I9 = B-I7/I8/I9) прогоняются один раз; сверка идёт с объединением
  названных красных обеих строк. Расхождение источников (A-I1, A-I7) — ожидание = объединение.
- Патчи, выведенные исполнителем фазы 1 из названий (A-I2, A-I3, A-I5, A-I6, A-I10, A-I11, A-I12): прогоняются; красные
  сверх названных записываются как есть и не считаются ошибкой предсказания, если названные красные есть; название без
  красного — находка.
- Каждый pytest-прогон — с жёстким сроком процесса (например `timeout 300` на команду и `-x` не использовать): патчи P-4 и
  подобные могут зависнуть; завис — записать «завис, красный по сроку», восстановить файл, идти дальше.
- Номера строк сдвигаются после первого патча: применять по цитате «было» (ровно одно совпадение, иначе остановка).
- Фаза 2 сверяет число собранных тестов `pytest --collect-only` и id параметров C-C5 и B-I18 до первой инъекции.
