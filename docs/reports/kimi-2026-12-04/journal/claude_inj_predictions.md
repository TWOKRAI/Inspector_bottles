# Предсказания лида ДО прогона инъекций (1.5m-fix и P6), 2026-12-05

Файлы тестов: S = Services/journal/tests/test_companion_protection_blind.py (слепой),
S2 = Services/journal/tests/test_companion_protection.py (автор),
L = process_module/tests/test_layer_policy_blind.py (слепой),
L2 = process_module/tests/test_journal_companion_protection.py (автор),
R = robot_io: Plugins/io/robot_io/tests/ (весь пакет: автор, слепой P6, слепой B4, автор B).
Каждая поломка — по одной, на чистом дереве, откат после каждой, base-прогон без поломки обязателен (0 красных, число collected).

## Часть A

| # | Поломка | Ждём красными |
|---|---|---|
| I1 | policy.is_journal_factory: тело заменить на `return path == SINK_FACTORY` | S: a1_a3[a1_short_name], a1_a3[a3_wraps], a2[a2_short_name], a2[a2_wraps], a15[short_name], a16[short_name], a16[wraps], a21[short_name]. L, L2: 0 |
| I2 | effective_documents: путь фабрики брать из слитой секции (plain), а не из слоя L1 | S: a1_a3×2, a4, a5, a6, a7, a8, a9, a18, a19, a20. L: a12, хотя бы один параметр a13. S: a2, a15, a16, a21 зелёные |
| I3 | except вокруг вызова политики: вернуть `plain, None` | L: a10[companion], a10[session]; L2: reload_reports_overlay_dropped_class, rewire_on_same_svc_resets_overlay_dropped, failure_warning_has_class_name; возможно resolver_gets_copies |
| I4 | убрать проверку, что результат dict | L: a11×2 |
| I5 | except вокруг импорта фабрики L1: вернуть `plain, None` | L: a12 |
| I6 | failure = repr(exc) вместо имени класса | L: a10×2, a11×0 или ×2 (зависит от текста); L2: failure_warning_has_class_name, reload_reports_overlay_dropped_class |
| I7 | documents_overlay_name: сравнение с базой инвертировать (`!=` на `==`) | S: a1_a3×2, a2×2, a4, a5, a6, a18; L: protocol[companion], protocol[recipe]; L2: overlay_name_rule (часть случаев). S: a19, a20 зелёные |
| I8 | второй WARNING в цикле по строкам отказа | S: a4, a5, a18; L2: reload_reports_rejected_rows…; S2: l1_rows_are_not_voiced_again |
| I9 | _resolve_layers: начинать с пустого списка вместо копий строк L1 | S: a4, a5; S2: keeps_l1_rows_first, l1_rows_are_not_voiced_again (stats) |
| I10 | убрать отсев полных дублей | S2: does_not_repeat_full_duplicates (и только) |
| I11 | builtin_commands: удалить блок documents_layer_refusals | S: a18; L2: reload_reports_rejected_rows_and_keeps_sink, reload_reports_overlay_dropped_class, switch_reports_rejected_rows; S2: reload_returns_only_rows_new_against_l1, reload-тест из переноса |
| I12 | _remember_overlay_dropped: не писать None | L2: rewire_on_same_svc_resets_overlay_dropped (и только) |
| I13 | documents_layer_refusals: убрать `and row not in known` | S2: l1_rows_are_not_voiced_again, reload_returns_only_rows_new_against_l1 |
| I14 | document_plane_report: брать layers.resolve().get("documents") | L2: observe_false_names_protected_journals_from_effective_section |
| I15 | _rebuild_and_apply: брать resolved.get("documents") | L2: reload_observe_line_reads_effective_section |

## P6 (инъекции ревьюера, дававшие 0 красных у автора)

| # | Поломка | Ждём |
|---|---|---|
| P-B | _count_dropped без замка | test_loud_drops зелёный; в слепом test_p6_blind_acceptance хотя бы 1 красный. 0 красных во всём пакете = находка |
| P-D | popleft вытеснения без замка | то же |

## Часть B (дописано после отчёта исполнителя, до прогона; HEAD 36d6871d3)

CB = command_module/tests/test_observers_enabled_blind.py, CA = command_module/tests/test_observers_enabled.py,
RB = process_module/tests/test_command_report_blind.py, RA = process_module/tests/test_command_report_hazards.py,
SEAM = process_module/tests/test_command_observer_seam.py, R = каталог Plugins/io/robot_io/tests.

| # | Поломка | Ждём красными |
|---|---|---|
| J1 | CommandManager.observers_enabled: читать без `_observers_lock` | CA: reader_does_not_get_half_applied_switch (и только) |
| J2 | observers_enabled: `return True` | CB: b3 false_after_switch_off; CA: switch_from_another_thread_is_seen, switch_position_survives_pickle[False], reader_does_not_get_half_applied_switch, read_from_observer_callback…; RB: b1; L2: observe_false_names_protected_journals_from_effective_section; S2: тесты, ждущие ключ `commands` в отчёте. SEAM зелёный |
| J3a | вернуть только константу и `setattr` после `switch(enabled)` | RB: b2 (и только) |
| J3b | J3a + document_plane_report снова читает свой маркер вместо `observers_enabled` | RB: b1, b2 |
| J4 | отчёт: условие `is False` заменить на `is not True` | RA: report_without_observers_enabled_on_manager_has_no_commands_key (минимум) |
| J5 | строку «наблюдатели команд выключены» печатать до `switch(enabled)` | RA: failed_switch_does_not_say_disabled (и только) |
| J6 | robot_io._publish_state: убрать `_publish_lock` (заменить на nullcontext) | R: test_publish_order_blind b4, hazards evicting_process_puts_job_first…; concurrent_publish_failures_give_one_warning — возможно (гонка) |
| J7 | снимок регистров собрать до захвата `_publish_lock` | R: hazards evicting_process_puts_job_first… (и только; слепой B4 зелёный) |
| J8 | вокруг блока с `_publish_lock` добавить `with self._deque_lock` | R: hazards enqueue_passes_while_forwarder_publish_hangs_in_merge, evicting_process_puts_job_first…; b4 зелёный |
| J9 | `log_warning` о сбое публикации перенести внутрь замка | R: hazards hanging_failure_log_does_not_hold_publish_lock (и только) |
| J10 | state_proxy._send: синхронный `send` вместо `send_async` | R: hazards real_state_proxy_merge_returns_while_router_sender_is_stuck (и только в R) |

Дополнение к A17: вернуть в observability_companion.py строку "Services.journal.wiring:make_journal_sink" — ждём
красным тот тест, что проверяет отсутствие строк `Services.` во фреймворковом спутнике.
