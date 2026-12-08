# F1t — предсказания инъекций лида (до первого прогона)

Записано исполнителем дословно из брифа лида, до первого прогона инъекций. Каждая инъекция — отдельно, над слепым
файлом `Plugins/hub/device_hub/tests/test_safe_stop_all_blind_acceptance.py` и файлом исполнителя
`Plugins/hub/device_hub/tests/test_safe_stop_all.py` (для i8, i9 ещё
`multiprocess_framework/modules/process_module/tests/test_plugin_command_options.py`), без `-k`, число собранных
тестов называется, возврат — обычной правкой. Расхождение — находка: сообщить, тесты под предсказание не подгонять.

```
 i1 select only robot v2 devices -> acceptance item 1 (g1) and item 2 red.
 i2 wait for threads without the common deadline -> "reply < 1.5 s", item 1 literals, late-result test red.
 i3 do not ask `stopped` -> T1, T2, the "stopped raises" case, the warning-per-device case red; T3 stays green.
 i4 share _pause_inflight with safe_stop_all -> the pause-during-hanging-safe_stop cases red.
 i5 total status only by status=="error" -> T1, T2, warning-per-device red.
 i6 drop expects_full_message from the plugin's options -> T1, T2, T3 and most command-level cases red.
 i7 remove the executor guard -> acceptance item 8 and your no-executor test red.
 i8 remove expects_full_message from _COMMAND_OPTION_KEYS -> same family as i6 plus the framework option test.
 i9 fallback registration drops expects_full_message -> the framework fallback test only.
 i10 call devices one after another instead of a thread each -> the parallelism case and "< 1.5 s" red.
 i11 call the driver inline when spawn refuses -> your spawn-refusal test only.
```

## Круг 1 ревью (2026-12-08) — предсказания лида, дословно, до первого прогона

Прогон каждой инъекции — мой файл + слепой файл, без `-k`; (а)-(г) — тесты
`test_join_deadline_result_retries_once_with_own_deadline`, `test_join_retry_skipped_when_device_stopped_meanwhile`,
`test_join_retry_skipped_when_own_deadline_passed`, `test_join_retry_deadline_again_is_returned_as_is`.

```
j1 убрать повторный вызов -> красные (а) и (г); остальные зелёные.
j2 повтор без проверки stopped -> красный (б) только.
j3 повтор без проверки своего срока -> красный (в) только.
j4 повторять в цикле, пока deadline и срок впереди -> красный (г) только.
```
