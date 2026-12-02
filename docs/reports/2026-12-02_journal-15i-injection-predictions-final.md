# 1.5i: результаты break-injection (фаза 2)

Дерево: `.claude/worktrees/journal-t15i-inj`, detached HEAD `bb088fffb` (перенесён лидом; baseline перемерен). Предсказания: `docs/reports/2026-12-02_journal-15i-injection-predictions.md` (коммит `108d0d978`).
Прогон — драйвером (вне дерева): копия `.orig`, замена по точному тексту «было» (ровно одно совпадение, иначе стоп), pytest через `machine_gate.sh` с `timeout`, восстановление копией `.orig`, проверка `git status`.
Путь импорта доказан: `multiprocess_framework/__init__.py` и `Services/journal/__init__.py` лежат внутри `-inj` дерева.
Collect: 65 тестов в пяти файлах предсказанных красных; id параметров B-I18 — `[0]`, `[-1.0]`, `[nan]`, `[inf]`, `[True]`; C-C5 — `[604800.5-3600.0]`, `[10000000000.0-3600.0]`, `[nan-3600.0]`, `[inf-3600.0]`, `[-inf-3600.0]`.


## Предсказания (записаны ДО прогона)

> **Исправлено по воспроизведению (задача 1.5i-fix, отчёт `2026-12-02_journal-15i-findings-fix.md`).** Строки B-I13, A-I1=C-C2 и C-C3 ниже заменены: прежние предсказания ошибочны (эквивалентный и половинчатый патчи, имя теста без пульса), тесты не слабы. Строка C-C11 верна, но тест был слаб и усилен (коммит `6c6f16e25`). Строка C-C12: патч не применён — якорь `after` удалён коммитом `127876a93`, механизм заменён строкой R1. Остальные строки — как в `fd9b2bd80`.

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
| B-I13 | `Services/journal/journal.py` | — (красных нет: эквивалентный мутант) | ИСПРАВЛЕНО по воспроизведению (1.5i-fix): `_stamped.get(storage_name, True)` — умолчание недостижимо (`self._storages[storage_name]` стоит выше и роняет `KeyError`; ключи `_stamped` и `_storages` из одного отображения). Неэквивалентный патч того же замысла B-I13b (проверка `_stamped` снята): test_hazard_storage_without_sweep_stamp_sweeps_every_tick |
| B-I14 | `Services/journal/journal.py` | test_hazard_claim_pass_failure_skips_storage |  |
| B-I15 | `Services/journal/journal.py` | test_hazard_closed_journal_never_starts_sweep_step_and_close_waits |  |
| B-I16 | `Services/journal/journal.py` | test_hazard_purge_failure_counts_removed_chunks[4000-4000] |  |
| B-I17 | `Services/journal/journal.py` | test_hazard_purge_failure_counts_removed_chunks[-3-0] |  |
| B-I18 | `Services/journal/journal.py` | test_hazard_purge_periodic_rejects_bad_interval_before_storage |  |
| B-I19 | `Services/journal/journal.py` | test_hazard_queued_only_batch_waits_busy_timeout |  |
| P-12 | `Services/journal/journal.py` | — (выживет / не выведено) | предсказание лида: хотя бы один красный в test_sweep_stamp.py, какой — не выведено; если все зелёные — находка «допуск не закреплён» |
| C-C1 | `multiprocess_framework/modules/process_module/core/process_module.py` | test_process_wiring_starts_the_sweeper |  |
| A-I1=C-C2 | `multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py` | test_heartbeat_never_runs_document_sweep, test_heartbeat_does_not_sweep_on_any_thread | ИСПРАВЛЕНО по воспроизведению (1.5i-fix): test_sweeper_thread_lifecycle убран — в нём нет `ProcessHeartbeat` |
| A-I11 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_sweeper_thread_lifecycle, test_audit_through_real_seam |  |
| C-C3 | `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | test_restart_during_a_stuck_pass_never_sweeps_twice_at_once, test_unwire_waits_for_a_hung_pass_of_a_replaced_thread | ИСПРАВЛЕНО по воспроизведению (1.5i-fix): патч `quiet = True` половинчатый — на пути `unwire` ожидание `pass_lock` держит те же 0,5 с и тот же WARNING; красные только на пути `start`. Прежний список (test_sweeper_thread_lifecycle, test_stop_while_a_pass_runs, test_concurrent_unwire_during_a_pass, test_restart_during_a_stuck_pass_never_sweeps_twice_at_once) верен для патча C-C3b (оба ожидания отключены) |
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
