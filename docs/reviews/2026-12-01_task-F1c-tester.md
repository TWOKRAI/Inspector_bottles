# F1c: слепые приёмочные тесты П-СТОП (тестер, RED)

Дерево `dsf-f1c`, ветка `feat/dsf-f1c-preempts`, HEAD `82a873db2` (реализации нет). Прикладной код и старые тесты
не менялись. Коммита нет.

Разбор шапки брифа: строки `MODE`/`INTERFACE`/`MODULE_CONTRACT` в нём нет; режим взят из `ROLE: tester` и
«written BEFORE the implementation» — RED. Источник контракта: `tasks/F1c.md`, `design.md` §8.

## Файлы

- `multiprocess_framework/modules/command_module/tests/test_preempt_stop.py` — приёмка 1-6, 8-23
- `multiprocess_framework/modules/process_module/tests/test_plugin_preempt_options.py` — приёмка 7

## Прогон

Команда из брифа (через `machine_gate.sh light inspector-bottles-24`), по одному файлу.

| Файл | Красных | Зелёных |
|---|---|---|
| `test_preempt_stop.py` | 53 | 0 |
| `test_plugin_preempt_options.py` | 4 | 1 |

`ruff check` — без замечаний; `ruff format --check` — `2 files already formatted`.

## Почему красное сегодня (четыре причины)

- **Р (на регистрации).** `register_command(preempts=…, key_from=…)` без `executor`, а также `targets="all"` без
  `executor`, сегодня отклоняются правилом «key_from/targets без executor». `AssertionError: регистрация … отклонена`.
  **Поведенческая часть этих тестов ни разу не исполнялась.**
- **П (поведение, `preempts` проглочен `**kwargs`).** Регистрация проходит, эффекта нет.
- **Д7.** `KeyedExecutor` исполняет служебную на месте: `ret False`, `nested_at_return ['nested']`.
- **О (опции плагина).** `preempts` не в белом списке `base.py`: ERROR «не из …», опция отброшена.

## Таблица по приёмке

| № | Тесты | Сегодня | Причина |
|---|---|---|---|
| 1 | `test_rule1_waiting_preempted` | красный | Р |
| 2 | `test_rule2_running_then_repeat`, `test_rule3_after_stop_runs`, `test_rule7_idle_one_stop` | 3 красных | Р |
| 3 | `test_rule6_cancel_before_handler` | красный | Р |
| 4 | `test_rule5_stop_reply_unchanged` ×2 | 2 красных | Р |
| 5 | `test_targets_all_no_repeat` | красный | Р (`targets` без `executor`) |
| 6 | `test_ctx_preempt_repeat` | красный | Р |
| 6 (Д3) | `test_acc06_ctx_always_eleven_keys` | красный | поведение: в `ctx` 10 ключей, нет `preempt_repeat` |
| 6 (Д3) | `test_acc06_failed_repeat_one_warning_and_no_reply` | красный | Р |
| 7 | `test_refused_preempts_logs_one_error` ×2 | 2 красных | О: есть лишняя INFO |
| 7 | `test_acc07_refused_targets_all_with_own_executor` | красный | О: в `metadata` остались `executor`, `targets` |
| 7 | `test_acc07_accepted_preempts_reaches_command_manager` | красный | О: ERROR и INFO вместо пустого лога |
| 7 | `test_acc07_refused_without_preempts_no_error` | **зелёный** | ожидаемо: «как сегодня» |
| 8 | `test_repeat_over_global_ceiling` | красный | Р |
| 9 | `test_acc09_smuggled_preempts_hidden_on_{register,overwrite,update}` | 3 красных | поведение: чужой `preempts` виден |
| 9 | `test_acc09_metadata_names_preempted_executor`, `test_acc09_update_keeps_real_preempts` ×2 | 3 красных | Р |
| 10 | `test_acc10_two_stop_class_commands_repeat` | красный | Р |
| 11 | `test_acc11_targets_all_keeps_foreign_repeat` | красный | Р |
| 12 | `test_acc12_five_stops_one_repeat_silent` | красный | Р |
| 13 | `test_acc13_waiting_repeat_counts_as_busy` | красный | Р |
| 14 | `test_acc14_*` ×3 | 3 красных | П: ждущая `run` A не снята (`[] == [preempted]`) |
| 15 | `test_acc15_no_key_no_preempt_one_warning` ×3 | 3 красных | Р |
| 16 | `test_acc16_reply_base_exception_still_stops`, `test_acc16_cancel_exception_counts_as_busy_one_error` | 2 красных | Р |
| 17 | `test_acc17_*` ×4 | 4 красных | Р |
| 18 | `test_acc18_stop_from_running_operation_of_same_device` | красный | Р |
| 19 | `test_acc19_repeat_gets_snapshot` ×2 | 2 красных | Р |
| 20 | `test_acc20_repeat_refused_system_stopping` | красный | Р |
| 21 | `test_acc21_registration_refused` ×8, `…same_object_passed_as_object`, `…no_registry` | 10 красных | П: `assert True is False` |
| 21 | `test_acc21_both_key_from_and_targets` | красный | Р на контроле (см. ниже) |
| 22 | `test_acc22_overwrite_removes_preempt` | красный | Р |
| 23 | `test_acc23_sticky_from_action_is_queued` ×3 (ключ в ключе родителя, `serial`, родитель `None`) | 3 красных | Д7 |

Все имена из REDS задачи есть под своими именами.

## Строки спеки: неверные или неразрешимые

1. **Приёмка 7, «ровно одна ERROR».** Сегодня ERROR уже одна (неизвестная опция `preempts`). Литерал один не
   различает «до» и «после». Тесты требуют ещё отсутствия INFO (Д4: «ERROR вместо INFO»).
2. **Приёмка 21, «заданы и `key_from`, и `targets`».** Отказ есть уже сегодня по старому правилу. Сам по себе тест был
   бы зелёным. Добавлен положительный контроль (`preempts` + `key_from` регистрируется).
3. **Д2(д), `Exception` из `cancel_pending`.** На настоящем `KeyedExecutor` не возникает: `Exception` из `reply` ловит
   `_deliver`. В списке ACCEPTANCE строки нет. Проверено внесением отказа (подкласс `_BrokenCancel`).
4. **Вопрос 10.** Оба литерала приёмки 10 и 13 записаны, выбор — `REPEAT_ONLY_LAST = False`. Ветка `True` не
   исполнялась.

Литералов, невозможных на настоящем исполнителе, при чтении `keyed_executor.py` не найдено. Это чтение, не прогон.

## Что я истолковал, а не выполнил дословно

- «Тот же ответ без `preempts`» — команда `stop` на отдельном `CommandManager` без исполнителя; сравнение `repr`
  и литерал.
- Приёмка 3, «держится ещё 0,3 с» — `threading.Event().wait(0.3)`: это окно для неверного порядка, не синхронизация.
- Приёмка 2 разложена на три теста; поздний `run` подан, пока первый `run` ещё держится.
- Приёмка 17, «одна ERROR» — прирост ERROR в логе `CommandManager` за время повтора равен 1; в логе исполнителя ERROR
  нет; метрика ошибок равна 1.
- Приёмка 20, «один WARNING о повторе» — всего один WARNING у менеджера, в нём `system_stopping`.
- Приёмка 21, «значения негодных аргументов в тексте нет» — проверено на `914273` и `SECRET-NAME-91`.
- Адаптер PM (нет `cancel_pending`) изображён малым классом, а не настоящим адаптером `ProcessManagerProcess`.
- Сверх приёмки: порядок подстановки `sender`/`origin` у повтора (Д3), поле сообщения `preempt_repeat` не влияет,
  `preempts` из `metadata` вызывающего у `stop` заменён на `io`, приёмка 14 без `reply` (Д2(а)).

## Что осталось открытым или ненадёжным

- У всех тестов с причиной Р поведенческая часть не исполнялась: в ней возможны ошибки самого теста. Эталонную
  реализацию я не писал (роль это запрещает). На сегодняшнем коде проверены только приёмы стенда: удержание, очередь,
  `drain`, `occupy`, ответ без `preempts`, то, что обработчик получает `message["data"]` по ссылке (приёмка 19 не
  вакуумна).
- Инъекции из задачи не выполнялись (нечего ломать). Какая из них кого красит — не доказано.
- Нет теста порядка внутри приёмки 10 для трёх команд (`stop`, `clear_queue`, `stop` — «в порядке последнего приёма»).
- Нет теста: сообщение вовсе без `data` у стоп-команды; копия `message["data"]` против правки вложенных объектов
  (спека требует поверхностную копию).
- Гонка «повтор на рабочем пересекается с новым СТОП на потоке приёма» (остаток Д5) не проверяется.
- Прогонялись только два новых файла. Правки `ctx` в старых тестах (FILES 11-12) и h3a (FILES 9) — у исполнителя;
  h3a после Д7 покраснеет.
- Прогон шёл рядом с чужими тяжёлыми прогонами; сроки ожидания 3-5 с. Устойчивость под нагрузкой одним прогоном не
  доказана.

memory hits: `search.py preempt stop keyed executor tests` ->
`docs/claude/memory/project_one_keyed_queue_replace_pm_ready_gate.md`,
`docs/claude/memory/feedback_a_decision_orphans_what_encoded_the_previous_one.md` (по заголовкам; файлы не открывались).
