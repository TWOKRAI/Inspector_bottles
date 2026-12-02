# 1.5i: результаты break-injection (фаза 2)

Дерево: `.claude/worktrees/journal-t15i-inj`, detached HEAD `bb088fffb` (перенесён лидом; baseline перемерен). Предсказания: `docs/reports/2026-12-02_journal-15i-injection-predictions.md` (коммит `108d0d978`).
Прогон — драйвером (вне дерева): копия `.orig`, замена по точному тексту «было» (ровно одно совпадение, иначе стоп), pytest через `machine_gate.sh` с `timeout`, восстановление копией `.orig`, проверка `git status`.
Путь импорта доказан: `multiprocess_framework/__init__.py` и `Services/journal/__init__.py` лежат внутри `-inj` дерева.
Collect: 65 тестов в пяти файлах предсказанных красных; id параметров B-I18 — `[0]`, `[-1.0]`, `[nan]`, `[inf]`, `[True]`; C-C5 — `[604800.5-3600.0]`, `[10000000000.0-3600.0]`, `[nan-3600.0]`, `[inf-3600.0]`, `[-inf-3600.0]`.


## Предсказания (записаны ДО прогона)

Источники: коммит `108d0d978` (A, B, C, P), отчёт части C «Итерация ревью» (R1, R3, R4, R5) и «Итерация ревью 1, продолжение» (R6–R14), решения лида. Для `bb088fffb` обновлены якоря C-C3, C-C8, P-3; C-C12 (`after`) удалён кодом, механизм заменён R1. Дубли прогоняются один раз: `P-5=R10`, `P-11=R11`.

| id | файл | предсказанные красные | примечание |
|---|---|---|---|
| A-I2 | `Services/documents/store.py` | test_one_pass_per_interval_among_four_journals, test_stamp_expiry_reboot_and_manual_ticks, test_foreign_revision_never_blocks_own, test_stamp_claim_contract |  |
| A-I3 | `Services/documents/store.py` | test_sync_write_gives_up_after_sync_wait |  |
| A-I4=B-I4 | `Services/documents/store.py` | test_queued_waits_busy_timeout_not_sync_wait |  |
| A-I5 | `Services/documents/store.py` | test_stamp_expiry_reboot_and_manual_ticks, test_stamp_claim_contract |  |
| A-I6 | `Services/documents/store.py` | test_stamp_claim_contract |  |
| A-I10 | `Services/documents/store.py` | test_purge_releases_lock_between_chunks | Новые тесты R-серии (JREAL) используют monkeypatch PURGE_CHUNK_ROWS: красные там не предсказаны. |
| A-I12 | `Services/documents/store.py` | test_purge_releases_lock_between_chunks | ВЕРОЯТНОСТНАЯ: 10 повторов целевого теста |
| P-1 | `Services/documents/store.py` | test_stamp_claim_contract |  |
| P-2 | `Services/documents/store.py` | test_stamp_claim_contract |  |
| P-3 | `Services/documents/store.py` | test_stamp_claim_contract | якорь обновлён под bb088fffb (добавлен OverflowError); test_unreadable_stamp_lets_the_pass тоже ожидаем (не названо) |
| P-4 | `Services/documents/store.py` | test_hazard_write_batch_sync_gives_up_on_instance_lock, test_sync_wait_bounded_behind_own_process_writer | возможен зависание: жёсткий срок |
| P-5=R10 | `Services/documents/store.py` | test_hazard_store_closed_between_chunks_stops_purge, test_unwire_during_a_long_pass_keeps_the_shared_deadline |  |
| P-6 | `Services/documents/store.py` | test_hazard_chunk_failure_keeps_written_chunks_and_reports_removed |  |
| P-11=R11 | `Services/documents/store.py` | test_claim_pass_on_a_closed_store | в предсказаниях фазы 1 P-11 ожидалось «выживет»; теперь есть тест D (R11) |
| R12 | `Services/documents/store.py` | test_claim_pass_on_a_closed_store |  |
| R13 | `Services/documents/store.py` | test_write_batch_sync_on_a_closed_store |  |
| R14 | `Services/documents/store.py` | test_interval_change_between_passes | сверх того названы «тесты test_sweep_stamp.py с границей» без имён |
| R5 | `Services/documents/store.py` | [int-1e400] |  |
| P-7 | `Services/documents/wiring.py` | test_sync_wait_key_values |  |
| P-8 | `Services/documents/wiring.py` | test_sync_wait_key_values |  |
| P-9 | `Services/documents/wiring.py` | test_sync_wait_key_values |  |
| P-10 | `Services/sql/adapters/sqlite.py` | — (выживет / не выведено) | ожидается «выживет» (теста на настоящий адаптер с pages нет) |
| B-I7=A-I7 | `Services/journal/journal.py` | test_sync_wait_bounded_behind_own_process_writer, test_hazard_series_summaries_share_one_sync_wait |  |
| B-I7b | `Services/journal/journal.py` | test_hazard_batch_name_lock_bounded_by_sync_wait |  |
| B-I7c | `Services/journal/journal.py` | test_hazard_collapsing_record_bounded_on_series_lock |  |
| B-I7d | `Services/journal/journal.py` | test_hazard_batch_series_close_bounded, test_hazard_series_summaries_share_one_sync_wait |  |
| B-I8=A-I8 | `Services/journal/journal.py` | test_stamp_expiry_reboot_and_manual_ticks |  |
| B-I9=A-I9 | `Services/journal/journal.py` | test_foreign_revision_never_blocks_own |  |
| B-I13 | `Services/journal/journal.py` | test_hazard_storage_without_sweep_stamp_sweeps_every_tick |  |
| B-I14 | `Services/journal/journal.py` | test_hazard_claim_pass_failure_skips_storage |  |
| B-I15 | `Services/journal/journal.py` | test_hazard_closed_journal_never_starts_sweep_step_and_close_waits |  |
| B-I16 | `Services/journal/journal.py` | test_hazard_purge_failure_counts_removed_chunks[4000-4000] |  |
| B-I17 | `Services/journal/journal.py` | test_hazard_purge_failure_counts_removed_chunks[-3-0] |  |
| B-I18 | `Services/journal/journal.py` | test_hazard_purge_periodic_rejects_bad_interval_before_storage |  |
| B-I19 | `Services/journal/journal.py` | test_hazard_queued_only_batch_waits_busy_timeout |  |
| P-12 | `Services/journal/journal.py` | — (выживет / не выведено) | предсказание лида: хотя бы один красный в test_sweep_stamp.py, какой — не выведено; если все зелёные — находка «допуск не закреплён» |
| C-C1 | `multiprocess_framework/modules/process_module/core/process_module.py` | test_process_wiring_starts_the_sweeper |  |
| A-I1=C-C2 | `multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py` | test_sweeper_thread_lifecycle, test_heartbeat_never_runs_document_sweep, test_heartbeat_does_not_sweep_on_any_thread |  |
| A-I11 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_sweeper_thread_lifecycle, test_audit_through_real_seam |  |
| C-C3 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_sweeper_thread_lifecycle, test_stop_while_a_pass_runs, test_concurrent_unwire_during_a_pass, test_restart_during_a_stuck_pass_never_sweeps_twice_at_once | якорь изменён: в bb088fffb ожидание — handle.done.wait(...), а не event.wait; предсказание то же |
| C-C4 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_sweeper_thread_lifecycle, test_idle_stop_is_immediate_and_quiet |  |
| C-C5 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_sweeper_thread_lifecycle, test_interval_is_sanitised_before_purge_periodic, test_poisoned_interval_attribute_is_sanitised_too |  |
| C-C6 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_interval_is_sanitised_before_purge_periodic |  |
| C-C7 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_sweeper_thread_lifecycle, test_interval_is_sanitised_before_purge_periodic, test_repeat_and_concurrent_start_keep_one_thread, test_real_sweep_is_not_skipped_by_its_own_deadline |  |
| C-C8 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_body_exception_is_heard_and_the_loop_goes_on, test_throwing_logger_does_not_kill_the_loop | якорь изменён: цикл теперь try/except/finally (замок прохода); убран только except |
| C-C9 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_throwing_logger_does_not_kill_the_loop |  |
| C-C10 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_slow_pass_does_not_trigger_catch_up_burst |  |
| C-C11 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_schedule_steps_by_interval_from_due, test_body_exception_is_heard_and_the_loop_goes_on |  |
| C-C12 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_restart_during_a_stuck_pass_never_sweeps_twice_at_once | механизм `after` удалён в bb088fffb: якорь, вероятно, не найдётся — заменён строкой R1 |
| C-C13 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_idle_stop_is_immediate_and_quiet, test_sweeper_thread_lifecycle |  |
| C-C14 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_repeat_and_concurrent_start_keep_one_thread, test_start_without_purge_stops_the_previous_thread | ВЕРОЯТНОСТНАЯ: 10 повторов SH |
| C-C15 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_restart_during_a_stuck_pass_never_sweeps_twice_at_once |  |
| R1 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_stop_then_start_with_a_hung_pass_never_overlaps, test_restart_during_a_stuck_pass_never_sweeps_twice_at_once |  |
| R3 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_unwire_waits_for_a_hung_pass_of_a_replaced_thread |  |
| R4 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_stop_then_start_with_a_hung_pass_never_overlaps |  |
| R6 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_unwire_passes_remaining_budget_to_close, test_unwire_during_a_long_pass_keeps_the_shared_deadline |  |
| R7 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_unwire_passes_remaining_budget_to_close, test_unwire_during_a_long_pass_keeps_the_shared_deadline |  |
| R8 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_type_error_inside_close_is_not_retried |  |
| R9 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_old_form_close_is_called_without_argument | названы лишь двойники close(self) «вероятно» — остальное не предсказано |

Группы прогона: `svcf` — файлы test_sync_wait, test_store_closed_and_interval_change, test_sweep_stamp_unreadable, test_sweep_stamp, test_wiring_slice, test_sweeper_unwire_real_journal (одна команда `light`); `svcw` (только A-I10) и `svcsql` (только P-10) — целые каталоги, по одному на команду `medium`; `fw` — два файла sweeper, test_wiring_slice, test_sweeper_unwire_real_journal и все `*heartbeat*` (`light`). Для остальных store/journal-патчей полные каталоги не гонялись (время): лишние красные вне этих файлов возможны и не наблюдались.

## Результаты
- baseline (bb088fffb), один раз:
- baseline `svcf` (light): OK; `46 passed, 1 warning in 94.69s (0:01:34)`; красных 0 []
- baseline `svcw` (medium): OK; `294 passed, 1 warning in 156.52s (0:02:36) | 719 passed, 1 warning in 108.90s (0:01:48)`; красных 0 []
- baseline `fw` (light): OK; `183 passed, 23 warnings in 133.94s (0:02:13)`; красных 0 []

#### A-I2 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I3 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I4=B-I4 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I5 · Services/documents/store.py
- предсказано: test_stamp_expiry_reboot_and_manual_ticks, test_stamp_claim_contract
- итог pytest: `2 failed, 44 passed, 1 warning in 55.04s`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract
Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks
```
- git tracked после восстановления: чисто

#### A-I6 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I10 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I12 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### P-1 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### P-2 · Services/documents/store.py
- предсказано: test_stamp_claim_contract
- итог pytest: `2 failed, 44 passed, 1 warning in 57.28s`; статус OK
- вердикт: лишних красных: 1
- красный набор (2), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_claim_pass_on_a_closed_store
Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract
```
- git tracked после восстановления: чисто

#### P-3 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### P-4 · Services/documents/store.py
- предсказано: test_hazard_write_batch_sync_gives_up_on_instance_lock, test_sync_wait_bounded_behind_own_process_writer
- итог pytest: `2 failed, 44 passed, 1 warning in 73.91s (0:01:13)`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_write_batch_sync_gives_up_on_instance_lock
Services/documents/tests/test_sync_wait.py::test_sync_wait_bounded_behind_own_process_writer
```
- git tracked после восстановления: чисто

#### P-5=R10 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### P-6 · Services/documents/store.py
- предсказано: test_hazard_chunk_failure_keeps_written_chunks_and_reports_removed
- итог pytest: `1 failed, 45 passed, 1 warning in 71.26s (0:01:11)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_chunk_failure_keeps_written_chunks_and_reports_removed
```
- git tracked после восстановления: чисто

#### P-11=R11 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R12 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R13 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R14 · Services/documents/store.py
- предсказано: test_interval_change_between_passes
- итог pytest: `3 failed, 43 passed, 1 warning in 51.55s`; статус OK
- вердикт: лишних красных: 2
- красный набор (3), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_interval_change_between_passes
Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract
Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks
```
- git tracked после восстановления: чисто

#### R5 · Services/documents/store.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### P-7 · Services/documents/wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### P-8 · Services/documents/wiring.py
- предсказано: test_sync_wait_key_values
- итог pytest: `1 failed, 45 passed, 1 warning in 69.81s (0:01:09)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_sync_wait.py::test_sync_wait_key_values
```
- git tracked после восстановления: чисто

#### P-9 · Services/documents/wiring.py
- предсказано: test_sync_wait_key_values
- итог pytest: `1 failed, 45 passed, 1 warning in 68.26s (0:01:08)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_sync_wait.py::test_sync_wait_key_values
```
- git tracked после восстановления: чисто

#### P-10 · Services/sql/adapters/sqlite.py
- предсказано: —
- итог pytest: `294 passed, 1 warning in 193.64s (0:03:13) | 719 passed, 1 warning in 86.57s (0:01:26) | 108 passed, 1 warning in 1.58s`; статус OK
- вердикт: ВЫЖИЛА (красных нет)
- красный набор (0), литерально:
```

```
- git tracked после восстановления: чисто

#### B-I7=A-I7 · Services/journal/journal.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### B-I7b · Services/journal/journal.py
- предсказано: test_hazard_batch_name_lock_bounded_by_sync_wait
- итог pytest: `2 failed, 44 passed, 1 warning in 86.13s (0:01:26)`; статус OK
- вердикт: лишних красных: 1
- красный набор (2), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_batch_name_lock_bounded_by_sync_wait
Services/documents/tests/test_sync_wait.py::test_hazard_series_summaries_share_one_sync_wait
```
- git tracked после восстановления: чисто

#### B-I7c · Services/journal/journal.py
- предсказано: test_hazard_collapsing_record_bounded_on_series_lock
- итог pytest: `1 failed, 45 passed, 1 warning in 81.79s (0:01:21)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_collapsing_record_bounded_on_series_lock
```
- git tracked после восстановления: чисто

#### B-I7d · Services/journal/journal.py
- предсказано: test_hazard_batch_series_close_bounded, test_hazard_series_summaries_share_one_sync_wait
- итог pytest: `2 failed, 44 passed, 1 warning in 76.69s (0:01:16)`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_batch_series_close_bounded
Services/documents/tests/test_sync_wait.py::test_hazard_series_summaries_share_one_sync_wait
```
- git tracked после восстановления: чисто

#### B-I8=A-I8 · Services/journal/journal.py
- предсказано: test_stamp_expiry_reboot_and_manual_ticks
- итог pytest: `2 failed, 44 passed, 1 warning in 69.55s (0:01:09)`; статус OK
- вердикт: лишних красных: 1
- красный набор (2), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_hazard_claim_pass_failure_skips_storage
Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks
```
- git tracked после восстановления: чисто

#### B-I9=A-I9 · Services/journal/journal.py
- предсказано: test_foreign_revision_never_blocks_own
- итог pytest: `1 failed, 45 passed, 1 warning in 69.78s (0:01:09)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_foreign_revision_never_blocks_own
```
- git tracked после восстановления: чисто

#### B-I13 · Services/journal/journal.py
- предсказано: test_hazard_storage_without_sweep_stamp_sweeps_every_tick
- итог pytest: `46 passed, 1 warning in 70.52s (0:01:10)`; статус OK
- вердикт: НАЗВАННЫЙ КРАСНЫЙ ОТСУТСТВУЕТ: test_hazard_storage_without_sweep_stamp_sweeps_every_tick
- красный набор (0), литерально:
```

```
- git tracked после восстановления: чисто

#### B-I14 · Services/journal/journal.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### B-I15 · Services/journal/journal.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### B-I16 · Services/journal/journal.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### B-I17 · Services/journal/journal.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### B-I18 · Services/journal/journal.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### B-I19 · Services/journal/journal.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### P-12 · Services/journal/journal.py
- предсказано: —
- итог pytest: `1 failed, 45 passed, 1 warning in 80.90s (0:01:20)`; статус OK
- вердикт: лишних красных: 1; красные при «выживет/не выведено»
- красный набор (1), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks
```
- git tracked после восстановления: чисто

#### C-C1 · multiprocess_framework/modules/process_module/core/process_module.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I1=C-C2 · multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I11 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C3 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C4 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C5 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_sweeper_thread_lifecycle, test_interval_is_sanitised_before_purge_periodic, test_poisoned_interval_attribute_is_sanitised_too
- итог pytest: `6 failed, 177 passed, 24 warnings in 131.71s (0:02:11)`; статус OK
- вердикт: совпало
- красный набор (6), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[10000000000.0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800.5-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[nan-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_poisoned_interval_attribute_is_sanitised_too
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle
```
- git tracked после восстановления: чисто

#### C-C6 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_interval_is_sanitised_before_purge_periodic
- итог pytest: `8 failed, 175 passed, 23 warnings in 139.01s (0:02:19)`; статус OK
- вердикт: лишних красных: 4
- красный набор (8), литерально:
```
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_short_pass_is_quiet_and_lets_it_finish
Services/journal/tests/test_wiring_slice.py::test_audit_through_real_seam
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_heartbeat_does_not_sweep_on_any_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[None-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[True-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[\u0447\u0430\u0441\u0442\u043e-3600.0]
```
- git tracked после восстановления: чисто

#### C-C7 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C8 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C9 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C10 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C11 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C12 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C13 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C14 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C15 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R1 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R3 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R4 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R6 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R7 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R8 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### R9 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### A-I2 · Services/documents/store.py
- предсказано: test_one_pass_per_interval_among_four_journals, test_stamp_expiry_reboot_and_manual_ticks, test_foreign_revision_never_blocks_own, test_stamp_claim_contract
- итог pytest: `12 failed, 34 passed, 1 warning in 49.74s`; статус OK
- вердикт: лишних красных: 8
- красный набор (12), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_interval_change_between_passes
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[bool]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[broken]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[float-inf]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[int-1e400]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[list]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[null]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[str]
Services/journal/tests/test_sweep_stamp.py::test_foreign_revision_never_blocks_own
Services/journal/tests/test_sweep_stamp.py::test_one_pass_per_interval_among_four_journals
Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract
Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks
```
- git tracked после восстановления: чисто

#### A-I3 · Services/documents/store.py
- предсказано: test_sync_write_gives_up_after_sync_wait
- итог pytest: `4 failed, 42 passed, 1 warning in 73.54s (0:01:13)`; статус OK
- вердикт: лишних красных: 3
- красный набор (4), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_batch_name_lock_bounded_by_sync_wait
Services/documents/tests/test_sync_wait.py::test_hazard_sync_busy_timeout_stays_on_its_connection
Services/documents/tests/test_sync_wait.py::test_sync_wait_bounded_behind_own_process_writer
Services/documents/tests/test_sync_wait.py::test_sync_write_gives_up_after_sync_wait
```
- git tracked после восстановления: чисто

#### A-I4=B-I4 · Services/documents/store.py
- предсказано: test_queued_waits_busy_timeout_not_sync_wait
- итог pytest: `3 failed, 43 passed, 1 warning in 66.51s (0:01:06)`; статус OK
- вердикт: лишних красных: 2
- красный набор (3), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_queued_only_batch_waits_busy_timeout
Services/documents/tests/test_sync_wait.py::test_hazard_sync_busy_timeout_stays_on_its_connection
Services/documents/tests/test_sync_wait.py::test_queued_waits_busy_timeout_not_sync_wait
```
- git tracked после восстановления: чисто

#### A-I6 · Services/documents/store.py
- предсказано: test_stamp_claim_contract
- итог pytest: `1 failed, 45 passed, 1 warning in 49.15s`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract
```
- git tracked после восстановления: чисто

#### A-I10 · Services/documents/store.py
- предсказано: test_purge_releases_lock_between_chunks
- итог pytest: `3 failed, 291 passed, 1 warning in 110.38s (0:01:50) | 719 passed, 1 warning in 85.32s (0:01:25)`; статус OK
- вердикт: лишних красных: 2
- красный набор (3), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_chunk_failure_keeps_written_chunks_and_reports_removed
Services/documents/tests/test_sync_wait.py::test_hazard_store_closed_between_chunks_stops_purge
Services/documents/tests/test_sync_wait.py::test_purge_releases_lock_between_chunks
```
- git tracked после восстановления: чисто

#### A-I12 · Services/documents/store.py
- предсказано: test_purge_releases_lock_between_chunks
- итог pytest: `4 failed, 42 passed, 1 warning in 74.60s (0:01:14)`; статус OK
- вердикт: лишних красных: 3
- вероятностная: красных в 10/10 прогонах целевых тестов
- красный набор (4), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_chunk_failure_keeps_written_chunks_and_reports_removed
Services/documents/tests/test_sync_wait.py::test_hazard_store_closed_between_chunks_stops_purge
Services/documents/tests/test_sync_wait.py::test_purge_releases_lock_between_chunks
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
```
- git tracked после восстановления: чисто

#### P-1 · Services/documents/store.py
- предсказано: test_stamp_claim_contract
- итог pytest: `2 failed, 44 passed, 1 warning in 58.95s`; статус OK
- вердикт: лишних красных: 1
- красный набор (2), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_claim_pass_on_a_closed_store
Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract
```
- git tracked после восстановления: чисто

#### P-3 · Services/documents/store.py
- предсказано: test_stamp_claim_contract
- итог pytest: `16 failed, 30 passed, 1 warning in 69.00s (0:01:08)`; статус OK
- вердикт: лишних красных: 15
- красный набор (16), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_claim_pass_on_a_closed_store
Services/documents/tests/test_store_closed_and_interval_change.py::test_interval_change_between_passes
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[bool]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[broken]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[float-inf]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[int-1e400]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[list]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[null]
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[str]
Services/journal/tests/test_sweep_stamp.py::test_foreign_revision_never_blocks_own
Services/journal/tests/test_sweep_stamp.py::test_hazard_claim_pass_failure_skips_storage
Services/journal/tests/test_sweep_stamp.py::test_one_pass_per_interval_among_four_journals
Services/journal/tests/test_sweep_stamp.py::test_stamp_claim_contract
Services/journal/tests/test_sweep_stamp.py::test_stamp_expiry_reboot_and_manual_ticks
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_short_pass_is_quiet_and_lets_it_finish
```
- git tracked после восстановления: чисто

#### P-5=R10 · Services/documents/store.py
- предсказано: test_hazard_store_closed_between_chunks_stops_purge, test_unwire_during_a_long_pass_keeps_the_shared_deadline
- итог pytest: `2 failed, 44 passed, 1 warning in 83.35s (0:01:23)`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_store_closed_between_chunks_stops_purge
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
```
- git tracked после восстановления: чисто

#### P-11=R11 · Services/documents/store.py
- предсказано: test_claim_pass_on_a_closed_store
- итог pytest: `1 failed, 45 passed, 1 warning in 77.20s (0:01:17)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_claim_pass_on_a_closed_store
```
- git tracked после восстановления: чисто

#### R12 · Services/documents/store.py
- предсказано: test_claim_pass_on_a_closed_store
- итог pytest: `1 failed, 45 passed, 1 warning in 68.86s (0:01:08)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_claim_pass_on_a_closed_store
```
- git tracked после восстановления: чисто

#### R13 · Services/documents/store.py
- предсказано: test_write_batch_sync_on_a_closed_store
- итог pytest: `1 failed, 45 passed, 1 warning in 70.69s (0:01:10)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_store_closed_and_interval_change.py::test_write_batch_sync_on_a_closed_store
```
- git tracked после восстановления: чисто

#### R5 · Services/documents/store.py
- предсказано: [int-1e400]
- итог pytest: `1 failed, 45 passed, 1 warning in 80.27s (0:01:20)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_sweep_stamp_unreadable.py::test_unreadable_stamp_lets_the_pass[int-1e400]
```
- git tracked после восстановления: чисто

#### P-7 · Services/documents/wiring.py
- предсказано: test_sync_wait_key_values
- итог pytest: `1 failed, 45 passed, 1 warning in 71.93s (0:01:11)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_sync_wait.py::test_sync_wait_key_values
```
- git tracked после восстановления: чисто

#### B-I7=A-I7 · Services/journal/journal.py
- предсказано: test_sync_wait_bounded_behind_own_process_writer, test_hazard_series_summaries_share_one_sync_wait
- итог pytest: `2 failed, 44 passed, 1 warning in 83.76s (0:01:23)`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_series_summaries_share_one_sync_wait
Services/documents/tests/test_sync_wait.py::test_sync_wait_bounded_behind_own_process_writer
```
- git tracked после восстановления: чисто

#### B-I14 · Services/journal/journal.py
- предсказано: test_hazard_claim_pass_failure_skips_storage
- итог pytest: `1 failed, 45 passed, 1 warning in 69.82s (0:01:09)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_hazard_claim_pass_failure_skips_storage
```
- git tracked после восстановления: чисто

#### B-I15 · Services/journal/journal.py
- предсказано: test_hazard_closed_journal_never_starts_sweep_step_and_close_waits
- итог pytest: `2 failed, 44 passed, 1 warning in 77.74s (0:01:17)`; статус OK
- вердикт: лишних красных: 1
- красный набор (2), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_hazard_closed_journal_never_starts_sweep_step_and_close_waits
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
```
- git tracked после восстановления: чисто

#### B-I16 · Services/journal/journal.py
- предсказано: test_hazard_purge_failure_counts_removed_chunks[4000-4000]
- итог pytest: `1 failed, 45 passed, 1 warning in 68.48s (0:01:08)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_failure_counts_removed_chunks[4000-4000]
```
- git tracked после восстановления: чисто

#### B-I17 · Services/journal/journal.py
- предсказано: test_hazard_purge_failure_counts_removed_chunks[-3-0]
- итог pytest: `1 failed, 45 passed, 1 warning in 97.56s (0:01:37)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_failure_counts_removed_chunks[-3-0]
```
- git tracked после восстановления: чисто

#### B-I18 · Services/journal/journal.py
- предсказано: test_hazard_purge_periodic_rejects_bad_interval_before_storage
- итог pytest: `5 failed, 41 passed, 1 warning in 100.35s (0:01:40)`; статус OK
- вердикт: совпало
- красный набор (5), литерально:
```
Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_periodic_rejects_bad_interval_before_storage[-1.0]
Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_periodic_rejects_bad_interval_before_storage[0]
Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_periodic_rejects_bad_interval_before_storage[True]
Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_periodic_rejects_bad_interval_before_storage[inf]
Services/journal/tests/test_sweep_stamp.py::test_hazard_purge_periodic_rejects_bad_interval_before_storage[nan]
```
- git tracked после восстановления: чисто

#### B-I19 · Services/journal/journal.py
- предсказано: test_hazard_queued_only_batch_waits_busy_timeout
- итог pytest: `1 failed, 45 passed, 1 warning in 80.38s (0:01:20)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
Services/documents/tests/test_sync_wait.py::test_hazard_queued_only_batch_waits_busy_timeout
```
- git tracked после восстановления: чисто

#### C-C1 · multiprocess_framework/modules/process_module/core/process_module.py
- предсказано: test_process_wiring_starts_the_sweeper
- итог pytest: `1 failed, 182 passed, 23 warnings in 132.44s (0:02:12)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_process_wiring_starts_the_sweeper
```
- git tracked после восстановления: чисто

#### A-I1=C-C2 · multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py
- предсказано: test_sweeper_thread_lifecycle, test_heartbeat_never_runs_document_sweep, test_heartbeat_does_not_sweep_on_any_thread
- итог pytest: `2 failed, 181 passed, 23 warnings in 131.19s (0:02:11)`; статус OK
- вердикт: НАЗВАННЫЙ КРАСНЫЙ ОТСУТСТВУЕТ: test_sweeper_thread_lifecycle
- красный набор (2), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_heartbeat_does_not_sweep_on_any_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_heartbeat_never_runs_document_sweep
```
- git tracked после восстановления: чисто

#### A-I11 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_sweeper_thread_lifecycle, test_audit_through_real_seam
- итог pytest: `27 failed, 156 passed, 23 warnings in 130.64s (0:02:10)`; статус OK
- вердикт: лишних красных: 25
- красный набор (27), литерально:
```
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
Services/journal/tests/test_wiring_slice.py::test_audit_through_real_seam
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_body_exception_is_heard_and_the_loop_goes_on
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_concurrent_unwire_during_a_pass
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-1-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0.5-0.5]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[10000000000.0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-60.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800-604800.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800.5-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[False-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[None-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[True-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[\u0447\u0430\u0441\u0442\u043e-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[nan-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_poisoned_interval_attribute_is_sanitised_too
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_schedule_steps_by_interval_from_due
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_slow_pass_does_not_trigger_catch_up_burst
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_then_start_with_a_hung_pass_never_overlaps
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_while_a_pass_runs
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_passes_remaining_budget_to_close
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle
```
- git tracked после восстановления: чисто

#### C-C3 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_sweeper_thread_lifecycle, test_stop_while_a_pass_runs, test_concurrent_unwire_during_a_pass, test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
- итог pytest: `2 failed, 181 passed, 23 warnings in 129.43s (0:02:09)`; статус OK
- вердикт: НАЗВАННЫЙ КРАСНЫЙ ОТСУТСТВУЕТ: test_sweeper_thread_lifecycle, test_stop_while_a_pass_runs, test_concurrent_unwire_during_a_pass; лишних красных: 1
- красный набор (2), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
```
- git tracked после восстановления: чисто

#### C-C4 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_sweeper_thread_lifecycle, test_idle_stop_is_immediate_and_quiet
- итог pytest: `13 failed, 170 passed, 23 warnings, 35 errors in 329.30s (0:05:29)`; статус OK
- вердикт: лишних красных: 35
- красный набор (37), литерально:
```
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_short_pass_is_quiet_and_lets_it_finish
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_body_exception_is_heard_and_the_loop_goes_on
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_concurrent_unwire_during_a_pass
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_idle_stop_is_immediate_and_quiet
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-1-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0.5-0.5]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[10000000000.0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-60.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800-604800.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800.5-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[False-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[None-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[True-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[\u0447\u0430\u0441\u0442\u043e-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[nan-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_old_form_close_is_called_without_argument
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_poisoned_interval_attribute_is_sanitised_too
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_quick_stop_leaves_close_almost_the_whole_budget
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_real_sweep_is_not_skipped_by_its_own_deadline
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_repeat_and_concurrent_start_keep_one_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_schedule_steps_by_interval_from_due
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_slow_pass_does_not_trigger_catch_up_burst
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_start_without_purge_stops_the_previous_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_then_start_with_a_hung_pass_never_overlaps
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_while_a_pass_runs
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_throwing_logger_does_not_kill_the_loop
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_type_error_inside_close_is_not_retried
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_passes_remaining_budget_to_close
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_process_wiring_starts_the_sweeper
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle
```
- git tracked после восстановления: чисто

#### C-C7 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_sweeper_thread_lifecycle, test_interval_is_sanitised_before_purge_periodic, test_repeat_and_concurrent_start_keep_one_thread, test_real_sweep_is_not_skipped_by_its_own_deadline
- итог pytest: `23 failed, 160 passed, 23 warnings in 128.33s (0:02:08)`; статус OK
- вердикт: лишних красных: 5
- красный набор (23), литерально:
```
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_heartbeat_does_not_sweep_on_any_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-1-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0.5-0.5]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[10000000000.0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-60.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800-604800.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800.5-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[False-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[None-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[True-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[\u0447\u0430\u0441\u0442\u043e-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[nan-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_poisoned_interval_attribute_is_sanitised_too
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_real_sweep_is_not_skipped_by_its_own_deadline
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_repeat_and_concurrent_start_keep_one_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_then_start_with_a_hung_pass_never_overlaps
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle
```
- git tracked после восстановления: чисто

#### C-C8 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_body_exception_is_heard_and_the_loop_goes_on, test_throwing_logger_does_not_kill_the_loop
- итог pytest: `2 failed, 181 passed, 25 warnings in 136.15s (0:02:16)`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_body_exception_is_heard_and_the_loop_goes_on
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_throwing_logger_does_not_kill_the_loop
```
- git tracked после восстановления: чисто

#### C-C9 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_throwing_logger_does_not_kill_the_loop
- итог pytest: `1 failed, 182 passed, 24 warnings in 134.36s (0:02:14)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_throwing_logger_does_not_kill_the_loop
```
- git tracked после восстановления: чисто

#### C-C10 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_slow_pass_does_not_trigger_catch_up_burst
- итог pytest: `1 failed, 182 passed, 23 warnings in 129.70s (0:02:09)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_slow_pass_does_not_trigger_catch_up_burst
```
- git tracked после восстановления: чисто

#### C-C11 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_schedule_steps_by_interval_from_due, test_body_exception_is_heard_and_the_loop_goes_on
- итог pytest: `2 failed, 181 passed, 23 warnings in 129.93s (0:02:09)`; статус OK
- вердикт: НАЗВАННЫЙ КРАСНЫЙ ОТСУТСТВУЕТ: test_body_exception_is_heard_and_the_loop_goes_on; лишних красных: 1
- красный набор (2), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_schedule_steps_by_interval_from_due
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_slow_pass_does_not_trigger_catch_up_burst
```
- git tracked после восстановления: чисто

#### C-C12 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- НЕ ПРИМЕНЕНА: текст «было» найден 0 раз(а) (нужно 1)

#### C-C13 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_idle_stop_is_immediate_and_quiet, test_sweeper_thread_lifecycle
- итог pytest: `14 failed, 169 passed, 23 warnings, 29 errors in 322.35s (0:05:22)`; статус OK
- вердикт: лишних красных: 29
- красный набор (31), литерально:
```
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_short_pass_is_quiet_and_lets_it_finish
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_body_exception_is_heard_and_the_loop_goes_on
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_concurrent_unwire_during_a_pass
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_idle_stop_is_immediate_and_quiet
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-1-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0.5-0.5]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[10000000000.0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-60.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800-604800.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800.5-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[False-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[True-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[nan-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_old_form_close_is_called_without_argument
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_quick_stop_leaves_close_almost_the_whole_budget
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_real_sweep_is_not_skipped_by_its_own_deadline
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_repeat_and_concurrent_start_keep_one_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_schedule_steps_by_interval_from_due
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_slow_pass_does_not_trigger_catch_up_burst
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_start_without_purge_stops_the_previous_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_then_start_with_a_hung_pass_never_overlaps
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_while_a_pass_runs
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_throwing_logger_does_not_kill_the_loop
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_type_error_inside_close_is_not_retried
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_passes_remaining_budget_to_close
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_process_wiring_starts_the_sweeper
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle
```
- git tracked после восстановления: чисто

#### C-C14 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_repeat_and_concurrent_start_keep_one_thread, test_start_without_purge_stops_the_previous_thread
- итог pytest: `4 failed, 179 passed, 23 warnings, 33 errors in 306.39s (0:05:06)`; статус OK
- вердикт: лишних красных: 31
- вероятностная: красных в 10/10 прогонах целевых тестов
- красный набор (33), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_body_exception_is_heard_and_the_loop_goes_on
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_concurrent_unwire_during_a_pass
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_idle_stop_is_immediate_and_quiet
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-1-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[-inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[0.5-0.5]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[10000000000.0-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[60-60.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800-604800.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[604800.5-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[False-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[None-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[True-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[\u0447\u0430\u0441\u0442\u043e-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[inf-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_interval_is_sanitised_before_purge_periodic[nan-3600.0]
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_old_form_close_is_called_without_argument
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_poisoned_interval_attribute_is_sanitised_too
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_quick_stop_leaves_close_almost_the_whole_budget
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_real_sweep_is_not_skipped_by_its_own_deadline
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_repeat_and_concurrent_start_keep_one_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_schedule_steps_by_interval_from_due
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_slow_pass_does_not_trigger_catch_up_burst
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_start_without_purge_stops_the_previous_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_then_start_with_a_hung_pass_never_overlaps
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_while_a_pass_runs
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_throwing_logger_does_not_kill_the_loop
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_type_error_inside_close_is_not_retried
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_passes_remaining_budget_to_close
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
```
- git tracked после восстановления: чисто

#### C-C15 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
- итог pytest: `2 failed, 181 passed, 23 warnings in 133.33s (0:02:13)`; статус OK
- вердикт: лишних красных: 1
- красный набор (2), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
```
- git tracked после восстановления: чисто

#### R1 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_stop_then_start_with_a_hung_pass_never_overlaps, test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
- итог pytest: `3 failed, 180 passed, 23 warnings in 132.90s (0:02:12)`; статус OK
- вердикт: лишних красных: 1
- красный набор (3), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_then_start_with_a_hung_pass_never_overlaps
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
```
- git tracked после восстановления: чисто

#### R3 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
- итог pytest: `1 failed, 182 passed, 23 warnings in 134.11s (0:02:14)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
```
- git tracked после восстановления: чисто

#### R4 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_stop_then_start_with_a_hung_pass_never_overlaps
- итог pytest: `3 failed, 180 passed, 23 warnings in 130.02s (0:02:10)`; статус OK
- вердикт: лишних красных: 2
- красный набор (3), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_then_start_with_a_hung_pass_never_overlaps
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
```
- git tracked после восстановления: чисто

#### R6 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_unwire_passes_remaining_budget_to_close, test_unwire_during_a_long_pass_keeps_the_shared_deadline
- итог pytest: `2 failed, 181 passed, 23 warnings in 131.89s (0:02:11)`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_passes_remaining_budget_to_close
```
- git tracked после восстановления: чисто

#### R7 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_unwire_passes_remaining_budget_to_close, test_unwire_during_a_long_pass_keeps_the_shared_deadline
- итог pytest: `2 failed, 181 passed, 23 warnings in 130.98s (0:02:10)`; статус OK
- вердикт: совпало
- красный набор (2), литерально:
```
Services/journal/tests/test_sweeper_unwire_real_journal.py::test_unwire_during_a_long_pass_keeps_the_shared_deadline
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_passes_remaining_budget_to_close
```
- git tracked после восстановления: чисто

#### R8 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_type_error_inside_close_is_not_retried
- итог pytest: `1 failed, 182 passed, 23 warnings in 130.99s (0:02:10)`; статус OK
- вердикт: совпало
- красный набор (1), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_type_error_inside_close_is_not_retried
```
- git tracked после восстановления: чисто

#### R9 · multiprocess_framework/modules/process_module/managers/observability_wiring.py
- предсказано: test_old_form_close_is_called_without_argument
- итог pytest: `4 failed, 179 passed, 23 warnings in 129.53s (0:02:09)`; статус OK
- вердикт: лишних красных: 3
- красный набор (4), литерально:
```
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_old_form_close_is_called_without_argument
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_stop_while_a_pass_runs
multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread
multiprocess_framework/modules/process_module/tests/test_document_sweeper_thread.py::test_sweeper_thread_lifecycle
```
- git tracked после восстановления: чисто
