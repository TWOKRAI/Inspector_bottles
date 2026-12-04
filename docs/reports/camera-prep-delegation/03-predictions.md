# 03 — Предсказания поломок (до матрицы)

STATUS: DONE

Пишется и коммитится до любого прогона матрицы. Формат каждого пункта: свойство → патч →
какие тесты поимённо покраснеют (и какие названные останутся зелёными). «Слепой К1» — файл
backend_ctl/tests/test_camera_stand_probe_readers.py (70 тестов), «старый К1» —
backend_ctl/tests/test_camera_stand_probe.py (49), «слепой К2» —
multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py (5), «сторожа К2» —
четыре файла из приёмки К2.

## К1

### П1 — признак считывателя (оба ключа)

Патч: в функции чтения считывателя пробы ослабить признак до одного ключа:

```diff
-    if isinstance(block, dict) and "device_held" in block and "device_state" in block:
+    if isinstance(block, dict) and "device_held" in block:
```

Предсказание: блок без device_state (но с device_held) становится источником. Красный ровно
один параметр одного теста слепого К1: test_reader_source_needs_a_dict_with_both_keys[no_device_state]
(источник находится, plugins процесса не пусты, ожидаемой ошибки no_camera_plugin нет).
Остальные 5 параметров этого теста, все прочие тесты слепого К1 и все 49 старого К1 — зелёные
(у камерных блоков оба ключа не проверяются на этом пути, а блока считывателя в их сценариях
нет).

### П2 — «нет данных» вместо 0 (таблица)

Патч: в печати таблицы пустое значение печатать нулём:

```diff
-                f"{v:.1f}" if isinstance(v, float) else _NO_DATA if v is None else str(v)
+                f"{v:.1f}" if isinstance(v, float) else "0" if v is None else str(v)
```

Предсказание: красные 3 теста слепого К1: test_table_reader_row_says_no_data,
test_table_camera_without_fps_and_outages_says_no_data,
test_table_camera_without_samples_has_no_dash_cells. JSON не меняется, поэтому
test_reader_missing_number_is_null_not_zero (все 10) и test_reader_row_literal останутся
зелёными; старый К1 зелёный (в его единственной табличной проверке пустых ячеек нет).

### П3 — device_state != "running"

Патч: порог состояния считывателя сместить на камерный:

```diff
-        if block.get("device_state") != "running":
+        if block.get("device_state") != "grabbing":
```

Предсказание: каждая строка считывателя с device_state "running" получает ложный
state_not_grabbing; параметр [grabbing] наоборот теряет причину. Красные (42) слепого К1:
test_quad_four_sources_all_growing_exit_0, test_reader_row_literal, test_reader_zero_stays_zero,
test_reader_device_none_gives_null_serial, test_reader_param_errors_text_is_not_carried,
test_reader_poll_does_not_need_telemetry_levels (все 4),
test_mixed_process_levels_failure_hits_camera_only,
test_reader_not_running_is_state_not_grabbing[grabbing] (1 из 5),
test_reader_state_is_taken_from_last_poll, test_reader_failure_codes (все 16),
test_reader_constant_errors_are_not_a_failure, test_state_get_count_per_run (все 3),
test_process_with_both_reads_failing_is_detect_failed,
test_both_final_reads_failing_for_found_reader,
test_final_reader_read_failing_with_camera_read_ok_is_accepted,
test_final_camera_read_failing_with_reader_read_ok_is_not_detect_failed,
test_plugins_both_names_give_four_sources,
test_plugins_reader_only_keeps_camera_read_but_takes_no_camera,
test_plugins_reader_only_on_reader_processes_is_green,
test_plugins_reader_row_comes_from_reader_block_not_from_camera_blocks,
test_table_reader_row_says_no_data.
Зелёными останутся в том числе: test_reader_source_is_chosen_by_keys_not_by_truth
("stopped" != "grabbing" — причина сохраняется), 4 параметра
test_reader_not_running_is_state_not_grabbing ([stopped], [error], [Running], [None]),
test_reader_that_appears_only_at_end_gets_no_samples (оба, образцов нет — проверка состояния
не выполняется), все тесты фильтра --plugins без чтения считывателя, обе камерные табличные
проверки и весь старый К1.

### П4 — опрос считывателя без уровней

Патч: удачный опрос считывателя на такте дополнительно требует уровни телеметрии:

```diff
             if readers[p]:
                 block, _ = _reader_read(drv, p)
-                if block is None:
+                if block is None or _dig(_plugin_levels(drv, p), _READER) is None:
                     failed[(p, _READER)] += 1
```

Предсказание: уровней у считывателя нет никогда — почти каждый прогон со считывателем даёт
failed_poll/no_samples. Красные (50) слепого К1: test_quad_four_sources_all_growing_exit_0,
test_reader_row_literal, test_reader_zero_stays_zero,
test_reader_device_none_gives_null_serial, test_reader_param_errors_text_is_not_carried,
test_reader_poll_does_not_need_telemetry_levels (все 4),
test_mixed_process_levels_failure_hits_camera_only,
test_reader_source_needs_a_dict_with_both_keys (все 6 — ломается контрольная строка reader_2),
test_reader_source_is_chosen_by_keys_not_by_truth,
test_reader_not_running_is_state_not_grabbing (все 5 — state читается с последнего образца, а
образцов нет), test_reader_state_is_taken_from_last_poll, test_reader_failure_codes (15 из 16;
параметр [no_samples] зелёный: там такты и так неудачны, итог совпадает),
test_reader_constant_errors_are_not_a_failure, test_state_get_count_per_run (все 3),
test_process_with_both_reads_failing_is_detect_failed,
test_both_final_reads_failing_for_found_reader,
test_final_reader_read_failing_with_camera_read_ok_is_accepted,
test_final_camera_read_failing_with_reader_read_ok_is_not_detect_failed,
test_plugins_both_names_give_four_sources,
test_plugins_reader_only_keeps_camera_read_but_takes_no_camera,
test_plugins_reader_only_on_reader_processes_is_green,
test_plugins_reader_row_comes_from_reader_block_not_from_camera_blocks,
test_table_reader_row_says_no_data.
Зелёными останутся: test_reader_that_appears_only_at_end_gets_no_samples (оба — считыватель
находится только в конце, тактовых чтений не было), оба теста --plugins без имени считывателя,
test_plugins_reader_name_is_not_searched_among_camera_blocks, обе камерные табличные проверки,
весь старый К1 (источник-считыватель в его сценариях не находится, ветка такта не выполняется).
Отдельно фиксирую по двум тестам, которые тоже остаются зелёными и почему:
test_reader_missing_number_is_null_not_zero (все 10) — строка считывателя в отчёте есть и без
образцов, проверяемые поля при no_samples остаются None;
test_camera_rows_unchanged_next_to_readers — якорь требует только наличия строки считывателя,
а числа камерной строки патч не трогает.

### П5 — detect_failed только при двух неудачах

Патч: вернуть старое правило «не прочитался = неудачно камерное чтение»:

```diff
-        if not camera_ok and reader_ok is not True:
+        if not camera_ok:
             report["errors"].append(f"detect_failed:{p}")
```

Предсказание: у процессов reader_1/reader_2 камерное чтение по сценарию quad неудачно —
появляется лишний detect_failed. Красные (35) слепого К1:
test_quad_four_sources_all_growing_exit_0, test_reader_zero_stays_zero,
test_reader_device_none_gives_null_serial, test_reader_param_errors_text_is_not_carried,
test_reader_poll_does_not_need_telemetry_levels (все 4),
test_reader_state_is_taken_from_last_poll, test_reader_failure_codes (все 16 — там asserted
errors == []), test_reader_constant_errors_are_not_a_failure, test_state_get_count_per_run
(все 3), test_process_with_both_reads_failing_is_detect_failed (лишний detect_failed:reader_1),
test_final_camera_read_failing_with_reader_read_ok_is_not_detect_failed (целевой),
test_reader_that_appears_only_at_end_gets_no_samples[camera_fail] (1 из 2),
test_plugins_both_names_give_four_sources,
test_plugins_reader_only_keeps_camera_read_but_takes_no_camera,
test_plugins_reader_only_on_reader_processes_is_green.
Зелёными останутся: test_reader_row_literal (errors не проверяет),
test_both_final_reads_failing_for_found_reader (оба чтения и так неудачны),
test_final_reader_read_failing_with_camera_read_ok_is_accepted (камерное удачно),
test_reader_that_appears_only_at_end_gets_no_samples[camera_ok], тесты фильтра без имени
считывателя (там reader_ok None и ветка совпадает со старой), весь старый К1 (правило
совпадает со старым для процессов без считывателя).

### П6 — фильтр --plugins

Патч: считыватель ищется всегда, независимо от фильтра:

```diff
-    want_reader = args.plugins is None or _READER in args.plugins
+    want_reader = True
```

Предсказание: красные ровно 2 сторожа слепого К1:
test_plugins_without_reader_name_does_not_read_reader_block (блок считывателя начинает
читаться — и asked, и набор ошибок меняются) и
test_plugins_without_reader_name_camera_read_decides_detect_failed (чтение проводится —
счётчик asked и detect_failed меняются). Остальные тесты с --plugins называют code_reader_sdk
или процессы без блока считывателя — зелёные; старый К1 зелёный (блока считывателя в его
сценариях нет: чтения добавляются, но отвечает отказ по умолчанию, и поведение строк не
меняется).

## К2

Прогон для обоих патчей: слепой К2 и четыре файла сторожей.

### П7 — reconnect: false

Патч: в копии рецепта вернуть переподключение:

```diff
-            reconnect: false
+            reconnect: true
```

Предсказание: красные 2 теста слепого К2:
test_copy_differs_from_original_only_in_name_and_reconnect (различие схлопывается до name) и
test_copy_camera_register_does_not_reconnect (register получает reconnect True). Зелёные:
test_copy_is_not_wired_into_app_manifest, test_copy_builds_through_system_builder (сборке
всё равно), test_original_keeps_reconnect_on, все четыре сторожа (значений копии не читают).

### П8 — name копии

Патч: в копии рецепта вернуть имя оригинала:

```diff
-name: hikvision_letter_robot_noreconn
+name: hikvision_letter_robot
```

Предсказание: красные 2 теста слепого К2:
test_copy_differs_from_original_only_in_name_and_reconnect (различие схлопывается до
reconnect) и test_copy_is_not_wired_into_app_manifest (якорь имени). Зелёные:
test_copy_camera_register_does_not_reconnect (читает файл копии напрямую),
test_copy_builds_through_system_builder — резолвер ищет рецепт по имени ФАЙЛА
(multiprocess_prototype/backend/launch.py:428, app.recipes / f"{override}.yaml"), поле name
для резолва не используется, соберётся та же копия; test_original_keeps_reconnect_on; все
четыре сторожа.

## Коммиты

Только этот отчёт (коммит шага 3; хеш в git log). Матрица на момент коммита не запускалась.

## Что истолковал сам

- «Патч ломает свойство» трактую как минимальную правку реализации, нарушающую свойство, не
  трогая тесты.
- Подсчёт красных делал чтением сценариев слепых тестов, не прогоном.

## Что осталось открытым / ненадёжно

- Предсказания по параметризованным тестам с большими списками (П3, П4, П5) делались вручную
  по коду сценариев; расхождение хотя бы в одном параметре — находка матрицы.
- В П4 один параметр ([no_samples]) предсказан зелёным по совпадению итога, а не по
  незатронутости — это самое слабое место предсказаний.

## Вопросы проверяющему

- Достаточно ли поимённости «имя теста (все N параметров)» или нужно расписывать каждый
  параметр отдельной строкой?
