# 2.10 — предсказания поломок, записаны ДО прогона

База: `74d5b7801`. Номера поломок и их текст — в `plans/2026-11-27_journal-unified-service/reports/2.10-dev.md`.
Ожидаемое множество — ровно эти тесты красные, остальные зелёные.

Обозначения: имя без префикса — случай `test_summary_names_what_changed[...]` или `test_summary_guard[guard-...]`
(слепой файл); `h:` — тест из `test_observability_audit_summary_hazards.py`; `GR` —
`test_guard_record_fields_and_ring_are_not_rewritten`; `CL` — `test_summary_marks_removed_that_audit_clipped`;
`ui_headers`, `ui_row` — `test_audit_row_keys_and_process.py`; `s_panel[audit]`, `s_rows` —
`test_verdict_audit_sections.py`; `lc` — `test_system_yaml_enables_journal_factory`; `snap_*` —
`test_build_characterization.py`; `wiring` — тесты `Services/journal/tests/test_wiring_slice.py` с `set log_level`.

| № | Красные | Число |
|---|---|---|
| 1 | lit-newline-in-key-and-keys, name-key-whitespace, name-element-whitespace, name-blank-elements-dropped, name-length-after-whitespace, limit-counts-after-dropping-empty, h:key_is_compared_after_whitespace_collapse, h:removed[all-blank], h:removed[flat-and-cut] | 9 |
| 2 | h:nothing_removed[blank-element] | 1 |
| 3 | name-element-81-cut, h:removed[flat-and-cut], h:length_is_bounded, h:key_is_compared_before_the_length_cut | 4 |
| 4 | name-key-81-cut, h:key_is_compared_before_the_length_cut, h:length_is_bounded | 3 |
| 5 | name-element-80-kept, name-key-80-kept, name-length-after-whitespace | 3 |
| 6 | list-drops-element-equal-to-key, guard-reset-single-leaf, limit-counts-after-dropping-key, lit-newline-in-key-and-keys, h:key_is_compared_before_the_length_cut, h:key_is_compared_after_whitespace_collapse | 6 |
| 7 | h:key_is_compared_before_the_length_cut | 1 |
| 8 | lit-newline-in-key-and-keys, h:key_is_compared_after_whitespace_collapse | 2 |
| 9 | lit-reset-key-and-leaves, list-drops-element-equal-to-key, list-with-key, limit-counts-after-dropping-key, name-key-80-kept, name-length-after-whitespace, h:key_is_compared_before_the_length_cut, h:key_is_compared_after_whitespace_collapse, h:length_is_bounded | 9 |
| 10 | guard-rebuild-keys-not-named, failed-rebuild, ui_row | 3 |
| 11 | guard-layer-keys-not-named | 1 |
| 12 | limit-six, limit-seven, removed-limit, h:built_from_the_record, h:length_is_bounded | 5 |
| 13 | limit-six, limit-seven, removed-limit, h:built_from_the_record, h:length_is_bounded | 5 |
| 14 | removed-hidden-for-set, removed-hidden-for-clear | 2 |
| 15 | removed-not-a-list, CL | 2 |
| 16 | removed-empty-not-shown, h:removed[all-blank] | 2 |
| 17 | h:removed[all-blank], h:removed[flat-and-cut] | 2 |
| 18 | lit-expire-failed, failed-key-only, failed-rebuild, failed-beats-nothing, failed-after-removed, h:length_is_bounded | 6 |
| 19 | failed-beats-nothing | 1 |
| 20 | removed-with-empty-keys, h:nothing_removed_is_only_for_reset | 2 |
| 21 | h:nothing_removed[no-keys] | 1 |
| 22 | h:nothing_removed[blank-element] | 1 |
| 23 | h:failure_does_not_cancel_the_document | 1 |
| 24 | h:built_from_the_record, h:length_is_bounded | 2 |
| 25 | h:repeated_names_are_kept | 1 |
| 26 | h:values_never_reach_the_summary, wiring | 1 + wiring |
| 27 | GR | 1 |
| 28 | ui_headers, ui_row, s_panel[audit], s_rows, lc, snap_phone, snap_hikvision, snap_operator_word | 8 |
| 29 | те же восемь, что в 28 | 8 |

Слабые места по предсказанию: свойства 2, 7, 19, 21–23, 25 держит по одному тесту, и это, кроме 19, тесты автора, а не
слепые.
