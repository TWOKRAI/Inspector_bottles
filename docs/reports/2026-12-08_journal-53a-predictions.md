# 5.3a: предсказания поломок (записаны до прогона)

Код: `5f673a964` (тот же коммит после rebase; прежний SHA `8d7fa0303`, в ветках его нет), ветка `feat/journal-53a-fallback`. Мутируется только `Services/auth/journal_audit.py`.
Наборы: `test_journal_audit_fallback.py` (слепой тестер, далее Т), `test_journal_audit_hazards.py` (автор, далее А).
Приёмка 5.3 `test_journal_audit.py` гоняется в той же матрице, но поимённо для неё не предсказываю: её красные
записываются как наблюдение. Сокращения ниже — имя теста без `test_`.

## Поломки автора (I1–I21; патчи дословно в брифе прогона)

| № | Что ломается | Ожидаю красными |
|---|---|---|
| I1 | файл декодируется целиком | А line_torn_inside_cyrillic; Т recover_isolates_bad_line[not_utf8] — 2 |
| I2 | оборванный хвост не закрывается `\n` | А torn_tail_is_not_glued, torn_tail_of_bad_file — 2 |
| I3 | разбор строки ловит только ValueError | А deeply_nested; Т isolates_bad_line[not_object, fields_not_dict, ts_missing, data_missing] — 5 |
| I4 | сбой дозаписи не держит `.replaying` | А failed_write_back, unplaced_leftover — 2 |
| I5 | остаток не разобран, `<path>` всё равно берётся | А unplaced_leftover, undeletable_replaying — 2 |
| I6 | ошибка чтения не ловится | А unreadable_replaying, recover_warning_that_calls_recover — 2 |
| I7 | ошибка удаления не ловится | А undeletable_replaying — 1 |
| I8 | `data` не режется | А ts_original_at_data_cap (все 4) — 4 |
| I9 | замер без surrogatepass | А ts_original_at_data_cap[lone_surrogate] — 1 |
| I10 | режется только `after` | А ts_original_at_data_cap[after_not_a_string, after_too_small] — 2 |
| I11 | обрезка в цикле | А data_over_cap_without_string_parts — 1. Гонять ТОЛЬКО этот тест (`-k`): два соседних зависнут |
| I12 | `_lock` → nullcontext | А counter_lock_is_real[dropped, deferred] — 2; потоковые тесты и serialized_by_lock зелёные |
| I13 | дозапись в `log` без `_file_lock` | А log_writes_the_file_only_under_file_lock — 1; log_during_recover возможен (недетерминирован) |
| I14 | переименование без `_file_lock` | А recover_renames_only_under_file_lock — 1 |
| I15 | дозапись обратно без `_file_lock` | А recover_writes_back_only_under_file_lock — 1; log_during_recover возможен |
| I16 | `record` под `_file_lock` | Т concurrent_recover_no_duplicates; А log_during_recover, recover_writes_back_only_under_file_lock — 3 |
| I17 | копия вместо переименования | Т recover_into_real_journal, keeps_rejected_lines[raise, zero], replaying_then_path[card_both, leftover_rejected], isolates_bad_line (все 10), concurrent_recover — 16; А line_torn_inside_cyrillic, failed_write_back, writes_back_only_under_file_lock, log_during_recover, recover_warning_may_call_log — 5; всего 21 |
| I18 | предупреждение «отложена» под `_file_lock` | А log_warning_may_call_log[deferred] — 1 |
| I19 | предупреждение «потеряна» под `_lock` | А log_warning_may_call_log[dropped] — 1 |
| I20 | предупреждение `recover` под `_file_lock` | А recover_warning_may_call_log — 1 |
| I21 | `_recover_lock` → Semaphore(100) | Т concurrent_recover_no_duplicates; А recover_warning_that_calls_recover — 2 |

## Мои поломки гарантий карточки (J1–J7)

| № | Старое → новое | Ожидаю красными |
|---|---|---|
| J1 | `if removed or repeated else raw` → `if removed else raw` | Т duplicate_key_secret_stripped (все 8), secrets_never_reach_file[duplicate_key] — 9 |
| J2 | `data["ts_original"] = fields["ts"]` → `pass` | Т recover_into_real_journal, keeps_rejected_lines (2); А ts_original_at_data_cap (4) — 7 |
| J3 | `if os.path.exists(replaying) and not self._replay(path, replaying, tally):` → `if False and not self._replay(path, replaying, tally):` | Т replaying_then_path (3); А unplaced_leftover, undeletable_replaying, writes_back_only_under_file_lock, recover_warning_that_calls_recover — 7 |
| J4 | `self._recover_lock.acquire(blocking=False)` → `self._recover_lock.acquire()` | Т concurrent_recover; А recover_warning_that_calls_recover — 2 |
| J5 | `return path + _BAD_SUFFIX` → `return None` | Т isolates_bad_line (10); А line_torn_inside_cyrillic, torn_tail_of_bad_file, deeply_nested, unplaced_leftover — 14 |
| J6 | убрать ` or isinstance(ts, bool)` в `_parse_line` | Т isolates_bad_line[ts_bool] — 1 |
| J7 | `self._warned_dropped = True` → `pass` | Т no_path_keeps_old_behaviour (3), unwritable_file_counts_dropped (2); А one_warning_under_threads — 6 |

Любое расхождение (лишний или недостающий красный) — находка, а не повод править таблицу.
