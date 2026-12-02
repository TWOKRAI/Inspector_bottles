# Шаг 3. Предсказания поломок — матрица патчей против свойств (до прогонов шага 4)

## STATUS: DONE

Проверяемое дерево: ветка `fix/journal-purge-interval-warn`, HEAD на момент написания — `1066df2c9`
(после блока А из check-02b). Файл написан и коммитится ДО любого прогона шага 4.

## Набор прогона (шаг 4, «те же файлы без `-k`»)

- **A** = `data_schema_module/tests/test_read_field.py`
- **B** = `data_schema_module/tests/test_read_field_hazards.py`
- **C** = `process_module/tests/test_purge_interval_warning.py`
- **D** = `Services/documents/tests/test_config_key_schemas_pre.py`
- **E** = `Services/documents/tests/test_sync_wait_rule.py`

Команды прогона (cwd, гейт, PYTHONPATH — как в разделе 6 задания):

```
$ cd "$ROOT/multiprocess_framework/modules" && PYTHONPATH="$ROOT" bash "$GATE" light jiw-delegate "$PY" -m pytest data_schema_module/tests/test_read_field.py data_schema_module/tests/test_read_field_hazards.py process_module/tests/test_purge_interval_warning.py -q --tb=no -rf
$ cd "$ROOT" && PYTHONPATH="$ROOT" bash "$GATE" light jiw-delegate "$PY" -m pytest Services/documents/tests/test_config_key_schemas_pre.py Services/documents/tests/test_sync_wait_rule.py -q --tb=no -rf
```

Для М11 и М14 — дополнительные файлы (сказано у патча). После каждого патча файл восстанавливается
(`git checkout -- <файл>`), в конце — чистый `git status`.

D (`test_config_key_schemas_pre.py`) сторожит статические умолчания полей схем; ни один из патчей
схемы не трогает — прогноз по D для всех 17 патчей: зелёный, дальше не упоминается.

## Патчи и прогнозы

Файл `V` = `multiprocess_framework/modules/data_schema_module/core/validators.py`,
файл `W` = `multiprocess_framework/modules/process_module/managers/observability_wiring.py`,
файл `R` = `multiprocess_framework/modules/process_manager_module/process/run_config.py`.

### М1 — причина «bool, нужно число»

Патч: в `V._reject_reason` убрана ветка `isinstance(raw, bool)` (bool упадёт в общую ветку
`тип bool, нужно число`).

Красные:
- A: `test_h1_bool_is_rejected[true, false]`;
  `test_h9_check_field_mode_off_and_no_writer_keep_the_result_and_stay_silent[true, false]`;
  `test_check_field_bad_value_gives_default_and_exactly_one_line[true, false]`;
  `test_read_field_over_the_real_run_config_schema[stop-bool]`;
  `test_property_read_field_never_raises_and_matches_the_v4_table` (стратегия `st.booleans()`).
- C: `test_w2_each_bad_value_gives_default_and_exactly_one_warning_with_its_reason[true, false]`.
- E: `test_d1_bad_value_gives_default_and_exactly_one_warning_with_its_reason[bool]`.
- B: без красных (схемы hazards не получают bool на входе).

### М2 — причина «строка, нужно число»

Патч: в `V._reject_reason` убрана ветка `isinstance(raw, str)` (строка даст `тип str, нужно число`).

Красные:
- A: `test_h2_string_is_rejected_even_if_numeric[digits, letters]`;
  `test_h8_value_never_enters_the_text[string]`;
  `test_h9_check_field_mode_off_and_no_writer_keep_the_result_and_stay_silent[str-60, str-abc]`;
  `test_h10_failing_writer_does_not_change_the_check_field_result`;
  `test_h10_failing_writer_does_not_change_the_read_config_key_result`;
  `test_h10_read_field_without_voice_returns_the_default`;
  `test_h11_schema_without_bounds_accepts_negative`, `test_h11_schema_without_bounds_accepts_huge`
  (достижимость в конце), `test_h11_schema_without_bounds_still_rejects_a_string`;
  `test_h12_absent_key_or_non_dict_gives_default_silently` (все 6 параметров — достижимость);
  `test_h12_present_bad_key_gives_default_and_one_line[string-value]`;
  `test_h12_scope_goes_into_the_line`;
  `test_h13_config_check_off_silences_read_config_key`,
  `test_h13_garbage_config_check_means_warn_not_an_error`,
  `test_h13_config_check_is_not_judged_by_the_schema_whatever_it_holds` (все 5);
  `test_h14_inclusive_lower_bound_accepts_the_bound`,
  `test_h14_schema_without_bounds_accepts_any_finite_number` (достижимость);
  `test_read_field_over_the_real_run_config_schema[stop-str]`;
  `test_check_field_valid_value_is_returned_as_float_and_silent` (все 4 — достижимость);
  `test_check_field_bad_value_gives_default_and_exactly_one_line[str-60, str-abc]`;
  `test_property_read_field_never_raises_and_matches_the_v4_table` (`st.text`).
- C: `test_w1_string_interval_gives_default_and_one_warning`; `test_w2_...[str-abc]`;
  `test_w3_good_interval_is_returned_as_float_without_a_record` (все 6 — `_assert_channel_is_live`);
  `test_w4_absent_key_or_non_dict_config_is_silent` (все 3 — канал);
  `test_w4_present_bad_key_gives_default_and_one_warning[string-value]`;
  `test_w4_present_good_key_is_returned_without_a_record` (канал);
  `test_w4_config_check_off_silences_the_bad_key` (достижимость);
  `test_w5_mode_off_keeps_the_result_and_writes_nothing` (достижимость).
- E: `test_d1_absent_key_gives_default_silently` (канал); `test_d1_bad_value_...[string]`;
  `test_d1_good_value_is_returned_silently[half, cap-edge]` (канал);
  `test_d1_config_check_off_silences_the_bad_value` (достижимость);
  `test_d2_real_storage_config_check_off_reaches_the_helper_and_is_silent`,
  `test_d2_real_storage_config_check_warn_gives_one_warning`,
  `test_d2_real_storage_without_config_check_gives_one_warning`;
  `test_d3_cap_by_busy_timeout_stays_silent` (канал).
- B: без красных.

Останутся зелёными (поучительно): A `test_h12_present_good_key_is_returned_silently` (проверяется
только `len(calls) == 1`), A `test_h12_bad_key_without_writer_gives_default_and_does_not_raise`
(текст не проверяется), C `test_w6_failing_writer_does_not_change_the_result` (текст не
проверяется), A `test_check_field_over_the_real_run_config_schema` (поле `StrictBool` — там
запасной текст, не «строка»).

### М3 — причина «тип X, нужно число» (не число)

Патч: в `V._reject_reason` общая ветка `float_type` (`f"тип {type(raw).__name__}, нужно число"`)
заменена на `_FALLBACK_REASON`. Ветки bool/str/int-переполнение не тронуты.

Красные:
- A: `test_h3_other_type_names_the_type` (все 6); `test_h8_value_never_enters_the_text[list]`;
  `test_h9_check_field_...[none, list]`; `test_check_field_bad_value_...[none, list]`;
  `test_h12_present_bad_key_gives_default_and_one_line[none-value]`;
  `test_read_field_over_the_real_run_config_schema[grace-none]`;
  `test_decimal_signalling_nan_is_rejected_by_type` (sNaN даёт `float_type`);
  `test_property_read_field_never_raises_and_matches_the_v4_table`.
- C: `test_w2_...[none, list]`.
- E: `test_d1_bad_value_...[none]`.
- B: без красных.

Останутся зелёными: A `test_h4_...[huge-int, huge-negative-int]` и E `test_d1_bad_value_...[huge-int]`
(переполненный int — своя ветка внутри `float_type`).

### М4 — причина «не конечное число» (nan/inf)

Патч: в `V._reject_reason` убрана ветка `finite_number` (nan/inf уходят в запасной текст).

Красные:
- A: `test_h4_not_finite_is_rejected_before_bounds[nan, inf, minus-inf]`;
  `test_h9_check_field_...[nan, inf, minus-inf]`; `test_check_field_bad_value_...[nan, inf, minus-inf]`;
  `test_decimal_nan_is_not_finite`; `test_decimal_not_finite_or_not_representable[inf, -inf, huge]`;
  `test_read_field_over_the_real_run_config_schema[grace-nan]`;
  `test_property_read_field_never_raises_and_matches_the_v4_table` (`st.floats` с nan/inf).
- C: `test_w2_...[nan, inf, minus-inf]`.
- E: `test_d1_bad_value_...[nan]`.
- B: без красных.

Останутся зелёными: A `test_h4_...[huge-int, huge-negative-int]`, E `[huge-int]` (тип ошибки
`float_type`, не `finite_number`); A `test_decimal_signalling_nan_is_rejected_by_type`.
Неуверенность: `Decimal("1E+400")` считаю дающим `finite_number` (как `inf`); если тип ошибки
другой — параметр `huge` останется зелёным, это несовпадение прогноза, разбор на шаге 4.

### М5 — нижняя граница («не больше 0», тип `greater_than`)

Патч: в `V._reject_reason` ветка `greater_than` возвращает `_FALLBACK_REASON`.

Красные:
- A: `test_h5_lower_bound_is_strict` (все 4);
  `test_h9_check_field_...[minus-one, int-zero, float-zero, minus-zero]`;
  `test_check_field_bad_value_...[minus-one, int-zero, float-zero, minus-zero]`;
  `test_h14_exclusive_lower_bound_rejects_the_bound`;
  `test_decimal_zero_or_underflow_is_not_above_zero[zero, tiny]`;
  `test_fraction_zero_is_not_above_zero`;
  `test_read_field_over_the_real_run_config_schema[stop-zero, grace-minus]`;
  `test_property_read_field_never_raises_and_matches_the_v4_table` (целые ≤ 0).
- C: `test_w2_...[minus-one, int-zero, float-zero]`.
- E: `test_d1_bad_value_...[zero, minus-one]`.
- B: без красных.

### М6 — верхняя граница («больше 604800», тип `less_than_equal`)

Патч: в `V._reject_reason` ветка `less_than_equal` возвращает `_FALLBACK_REASON`.

Красные:
- A: `test_h6_upper_bound_is_rejected_with_integer_looking_number` (все 3);
  `test_h9_check_field_...[above-week, huge-float, huge-int-below-overflow]`;
  `test_check_field_bad_value_...[above-week, huge-float, huge-int-below-overflow]`;
  `test_h14_above_upper_bound_is_rejected`; `test_h14_upper_bound_itself_is_valid` (достижимость);
  `test_h14_bound_text_follows_the_schema_bound_not_a_constant`;
  `test_property_read_field_never_raises_and_matches_the_v4_table` (значения > 604800).
- C: `test_w2_...[above-week]`.
- E: `test_d1_bad_value_...[above-cap]`.
- B: без красных.

### М7 — `check_mode`

Патч: `V.check_mode` всегда возвращает `"warn"`.

Красные:
- A: `test_h13_check_mode_table[off]`; `test_h13_config_check_off_silences_read_config_key`.
- C: `test_w4_config_check_off_silences_the_bad_key`.
- E: `test_d1_config_check_off_silences_the_bad_value`;
  `test_d2_real_storage_config_check_off_reaches_the_helper_and_is_silent`.
- B: без красных.

Останутся зелёными: A `test_h13_config_check_off_alone_is_silent_and_gives_default` (ключа `k`
в словаре нет — режим не читается); C `test_w5_mode_off_keeps_the_result_and_writes_nothing`
(`mode="off"` подан напрямую, `check_mode` не зовётся).

### М8 — `warn_rejected(None, ...)` — пустая операция

Патч: в `V.warn_rejected` из раннего выхода убрано `reason is None`.

Красные:
- A: `test_warn_rejected_with_no_reason_is_a_no_op[warn, garbage]`.

Останется зелёным: тот же тест с параметром `[off]` (выход по `mode` остался). Других красных нет:
`check_field` зовёт голос только при причине.

### М9 — `try/except` вокруг писателя

Патч: в `V.warn_rejected` вызов `warn(...)` без `try/except Exception`.

Красные:
- A: `test_h10_failing_writer_does_not_break_warn_rejected`;
  `test_h10_failing_writer_does_not_change_the_check_field_result`;
  `test_h10_failing_writer_does_not_change_the_read_config_key_result`.
- C: `test_w6_failing_writer_does_not_change_the_result`.
- B, E: без красных.

### М10 — `KeyError` на чужой ключ

Патч: в `V.read_field` и `V.read_config_key` первая строка `schema_cls.model_fields[key].default`
обёрнута в `try/except KeyError` с мягким отказом (`(None, None)` / `None`).

Красные:
- A: `test_read_field_foreign_key_raises_key_error` (все 4);
  `test_read_field_attribute_that_is_not_a_field_raises_key_error_not_attribute_error` (все 3);
  `test_check_field_foreign_key_raises_key_error`;
  `test_read_config_key_foreign_key_raises_key_error[present, absent]`.
- B, C, E: без красных (чужих ключей в них не подают).

Останется зелёным: A `test_read_field_foreign_key_is_not_a_soft_failure` (свой ключ не затронут).

### М11 — `raw is None` в `run_config_value`

Патч: в `R.run_config_value` убран ранний выход `if raw is None: return (умолчание, True)`;
`None` уходит в `read_field` и судится как значение.

Прогноз по набору из 5 файлов: **красных нет** — `run_config_value` в нём не вызывается.
Свойство сторожат тесты соседнего модуля, поэтому для этого патча — дополнительный прогон:

```
$ cd "$ROOT/multiprocess_framework/modules" && PYTHONPATH="$ROOT" bash "$GATE" light jiw-delegate "$PY" -m pytest process_manager_module/tests/test_run_config_and_view.py process_manager_module/tests/test_run_config_and_view_hazards.py -q --tb=no -rf
```

Красные там:
- `test_run_config_value_numeric[run_stop_timeout_s-none, run_restart_grace_s-none]`
  (ожидают `(умолчание, True)`, будет `(умолчание, False)`);
- `test_run_gate_false_is_valid_not_default_fallback` (`run_config_value("run_autostart", None)`
  даст `(False, False)` вместо `(False, True)`).

### М12 — `config_check: off` на уровне `read_config_key`

Патч: в `V.read_config_key` `mode=check_mode(cfg.get(_MODE_KEY))` заменён на `mode="warn"`.

Красные:
- A: `test_h13_config_check_off_silences_read_config_key`.
- C: `test_w4_config_check_off_silences_the_bad_key`.
- E: `test_d1_config_check_off_silences_the_bad_value`;
  `test_d2_real_storage_config_check_off_reaches_the_helper_and_is_silent`.

Останутся зелёными (отличие от М7): A `test_h13_check_mode_table` целиком (функция `check_mode`
не тронута) и A `test_h13_config_check_off_alone_is_silent_and_gives_default` (ключа нет —
режим не читается).

### М13 — умолчание из поля схемы

Патч: в `V.read_field` и `V.read_config_key` умолчание заменено константой `3600.0`.

Красные (там, где умолчание схемы ≠ 3600.0):
- A: `test_h11_schema_without_bounds_accepts_negative`, `test_h11_schema_without_bounds_accepts_huge`,
  `test_h11_schema_without_bounds_still_rejects_a_string` (умолчание `_Free` — 5.0);
  `test_h12_default_comes_from_the_field_not_from_a_constant[absent-gives-field-default]` (2.0);
  `test_h14_inclusive_lower_bound_accepts_the_bound`, `test_h14_below_inclusive_lower_bound_is_rejected`,
  `test_h14_above_upper_bound_is_rejected`, `test_h14_upper_bound_itself_is_valid`,
  `test_h14_exclusive_lower_bound_rejects_the_bound` (умолчание `_Closed`/`_OpenLow` — 2.0);
  `test_h14_schema_without_bounds_accepts_any_finite_number` (5.0);
  `test_fallback_text_for_an_error_type_outside_the_table` (10.0);
  `test_fallback_text_for_strict_bool_field_of_run_config` (все 4 — `False`);
  `test_read_field_over_the_real_run_config_schema[stop-str, stop-zero, stop-bool, grace-minus, grace-nan, grace-none]`
  (10.0 и 30.0);
  `test_check_field_line_names_key_scope_and_the_field_default` (2.0);
  `test_check_field_over_the_real_run_config_schema` (`False`).
- B: `test_d1_non_numeric_gt_bound_gives_default_and_fallback_text`,
  `test_d1_non_numeric_ge_bound_gives_default_and_fallback_text`,
  `test_d1_non_numeric_le_bound_gives_default_and_fallback_text` (умолчание — `date(2021, 1, 1)`);
  `test_d1_numeric_bound_texts_are_unchanged` (5.0);
  `test_d2_garbage_by_field_name_is_judged_not_silently_defaulted` (5.0);
  `test_d3_huge_int_le/ge/gt_bound_gives_default_and_fallback_text` (5).
- E: все тесты файла (умолчание `_SyncWaitSchema` — 2.0; даже «тихие» тесты держат достижимость
  через `_assert_channel_is_live` со сравнением на `_DEFAULT = 2.0`).

Останутся зелёными (поучительно): **C целиком** — умолчание `_PurgeIntervalSchema` равно 3600.0
и совпадает с константой патча; A `test_property_read_field_never_raises_and_matches_the_v4_table`
(схема `_S`, умолчание 3600.0); A `test_h12_default_comes_from_the_field_not_from_a_constant[present]`
(годное значение, умолчание не читается); A `test_strict_bool_field_valid_value_is_returned_as_bool`
(годные bool).

### М14 — оба внутренних вызова `_sane_interval(..., mode="off")`

Патч: в `W` из вызовов на строках 1636 (`sweep_process_documents`) и 1696 (`_sweeper_loop`)
убрано `mode="off"`.

Прогноз по набору из 5 файлов: **красных нет** — обёртки вызываются только в C, и только напрямую
(`test_w5` зовёт `_sane_interval("60", mode="off")` сам, точки вызова 1636/1696 он не задевает).
Дополнительный прогон:

```
$ cd "$ROOT/multiprocess_framework/modules" && PYTHONPATH="$ROOT" bash "$GATE" light jiw-delegate "$PY" -m pytest process_module/tests/test_document_sweeper_hazards.py -q --tb=no -rf
```

Прогноз и там: **красных нет**. В `test_interval_is_sanitised_before_purge_periodic` атрибут
периода уже отсеян сшивкой (`_purge_interval` на `wire_document_sink`), внутреннему вызову
достаётся годное 3600.0 — предупреждения нет при любом `mode`; в
`test_poisoned_interval_attribute_is_sanitised_too` предупреждение ушло бы в `_unwired_log`
(модульный `FallbackLogger`), а перехвата его в тесте нет (`svc.warnings` кормит только
`_process_warn`). Если прогноз сбудется — это находка «свойство на точках вызова не охраняется»:
сторожит только механизм (C `test_w5`), а не факт `mode="off"` в двух местах `W`.

### М15 — откат `_bound_reason` (check-02, D1)

Патч: в `V._bound_reason` убран `try/except` (прямой `format(bound, ".15g")`).

Красные:
- B: `test_d1_non_numeric_gt_bound_gives_default_and_fallback_text`,
  `test_d1_non_numeric_ge_bound_gives_default_and_fallback_text`,
  `test_d1_non_numeric_le_bound_gives_default_and_fallback_text` (`ValueError: Unknown format code 'g'`);
  `test_d3_huge_int_le/ge/gt_bound_gives_default_and_fallback_text` (`OverflowError` тоже не ловится).
- A, C, E: без красных (числовые границы форматируются как раньше).

Зелёными: B `test_d1_valid_date_is_returned_without_reason`, `test_d1_numeric_bound_texts_are_unchanged`.

### М16 — откат ловли `OverflowError` отдельно (check-02b, блок А п. 1)

Патч: в `V._bound_reason` кортеж `except (TypeError, ValueError, OverflowError)` сужен до
`(TypeError, ValueError)`.

Красные:
- B: `test_d3_huge_int_le_bound_gives_default_and_fallback_text`,
  `test_d3_huge_int_ge_bound_gives_default_and_fallback_text`,
  `test_d3_huge_int_gt_bound_gives_default_and_fallback_text`.

Зелёными (отличие от М15): все три `test_d1_non_numeric_*` — `ValueError` ловится.

### М17 — откат `by_name=True` (check-02, D2)

Патч: в `V.read_field` судья `schema_cls.model_validate({key: raw})` без `by_name=True`.

Красные:
- B: `test_d2_garbage_by_field_name_is_judged_not_silently_defaulted`
  (мусор по имени поля снова молча даёт умолчание);
  `test_d2_valid_value_by_field_name_is_returned` (годное `7.5` теряется: `(5.0, None)`).
- A, C, E: без красных (схем с alias там нет).

## Что истолковал сам

- «Те же файлы» прочитал как приёмочный набор задачи плюс авторский hazard-файл (A, B, C, D, E):
  именно они фигурировали в приёмке шага 2 и кругов исправлений. Для свойств, которых набор не
  покрывает (М11, М14), добавлены прогоны файлов, где свойство сторожится, — это сверх минимума,
  а не вместо.
- Патчи М10 и М13 трогают две функции сразу (`read_field` и `read_config_key`): свойство
  («чужой ключ — KeyError», «умолчание из поля») заявлено для обеих, и точечный патч одной
  оставил бы половину тестов зелёными по случайности, а не по смыслу.

## Что осталось открытым / ненадёжно

- Прогнозы для параметров Hypothesis (`test_property_read_field_never_raises_and_matches_the_v4_table`
  в М1–М6): красный почти наверняка (стратегии содержат ломающие классы входов), но конкретный
  falsifying-пример заранее не назван.
- `Decimal("1E+400")` в М4: тип ошибки предсказан (`finite_number`), не проверен — если неверно,
  параметр `huge` останется зелёным и это будет несовпадение прогноза.
- М14: прогноз «красных нет» опирается на прочтение кода (перехвата `_unwired_log` в
  `test_document_sweeper_hazards.py` нет, атрибут периода отсеян сшивкой), а не на прогон —
  прогон будет на шаге 4.

## Вопросы проверяющему

1. Допустимо ли, что М11 и М14 проверяются дополнительными файлами вне «тех же» пяти (свойства
   в пятёрке не покрыты вовсе)?
2. М14 при сбывшемся прогнозе «красных нет» — это находка «тест слаб» по правилам шага 4;
   тесты я не правлю. Достаточно ли записи находки в `04-matrix.md`, или нужен отдельный
   черновик строки для `defects.md`?
