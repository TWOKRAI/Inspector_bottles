# 1.5m-race: прогон инъекций (дерево race-inj, HEAD 618f795e3)

Каждая поломка вносилась отдельно скриптом `drive.py` (точная замена строки, совпадение ровно одно, проверка
`compile`), патч сохранён в `<ключ>.patch`, логи — `<ключ>_<прогон>_<номер файла>.log`. После каждой —
`git checkout -- <файл>`, `git status --porcelain` пуст. Импорт проверен: модули берутся из дерева race-inj.
Все запуски через `machine_gate.sh medium claude-journal`, по одному пути в команде, кода 75 не было.

## База (чистое дерево) — всё зелёное, 108 тестов

| Путь | Прошло |
|---|---|
| process_module/tests/test_health_state_once_blind.py | 6 |
| process_module/tests/test_plugin_levels_once.py | 3 |
| logger_module/tests/test_windowed_zero_window_blind.py | 2 |
| logger_module/tests/test_windowed_zero_window.py | 2 |
| Plugins/io/robot_io/tests | 79 |
| Plugins/io/robot_draw/tests | 16 |

## Наблюдаемое против предсказанного

Сокращения: closed_check = `test_closed_check_and_append_are_one_critical_section`, hang_cancel =
`test_hanging_cancel_report_does_not_hold_deque_lock`.

| # | Ждали | Получили (из 3, где повтор) | Итог |
|---|---|---|---|
| C1 | H1–H4 | H1–H4, 3/3 | совпало |
| C2 | H1–H4 | H1–H4, 3/3 | совпало |
| C3 | ничего | ничего | совпало |
| C4 | L1 | L1 (`assert 2 == 1`), 3/3 | совпало |
| C5 | reentrant | reentrant | совпало |
| C6 | reentrant (по сроку join) | файл целиком: `.F`, затем зависание, снят по таймауту 300 с без сводки; тест отдельно: красный «реентерабельный вызов повис», 6 с | красный совпал; расхождение: файл виснет |
| C7 | V1, negative_window | оба | совпало |
| R1 | S4, S5, S5b, closed_check | S4, S5, S5b, hang_cancel; 3/3 (S5b 3/3) | **расхождение**: нет closed_check, лишний hang_cancel |
| R2 | S5, closed_check | только S5, 3/3 | **расхождение**: closed_check зелёный |
| R3 | S1, S5b, shutdown_clears_deque | эти три + closed_check, hang_cancel | **расхождение**: два лишних |
| R4 | S4 | S4 | совпало |
| R5 | S6 | S6 | совпало |
| R6 | S7, second_shutdown | оба | совпало |
| R7 | during_failure_report_of_counted_job | он | совпало |
| R8 | unexpected_failure_before_accounting | он | совпало |
| R9 | S9 (все), тесты R7 и R8 | S9[ok, refused, raised, no_client], тесты R7 и R8 (6) | совпало |
| R10 | second_shutdown | он | совпало |
| R11 | hang_cancel | он | совпало |
| R12 | S1, S2, shutdown_clears_deque, hang_cancel | эти четыре + closed_check | **расхождение**: один лишний |
| R13 | concurrent_publish_failures_give_one_warning; прочие — только сторожа порядка | он + `test_evicting_process_puts_job_first_then_waits_only_for_publish_order` («вытеснение опубликовало state мимо порядка») + `test_b4_delayed_older_publish_does_not_overwrite_newer_value` («записано по порядку возвратов: [2, 1]») | совпало |
| W1 | D1 | D1, 3/3 | совпало |
| W2 | D1 | D1, 3/3 | совпало |
| W3 | D2 | D2 | совпало |
| W4 | hanging_enqueue_incident | он | совпало |
| W5a | hanging_forwarder[ipc] | он | совпало |
| W5b | hanging_forwarder[log] | он | совпало |
| W6 | ничего | 16 passed | совпало |

Всего 27 поломок: набор красных совпал в 23, расхождения в 4 (R1, R2, R3, R12). C6 засчитан в совпавшие с оговоркой
о зависании файла.

## Факты по расхождениям

- R1, closed_check зелёный: в этом тесте производитель делает один вызов `process()` и останавливается после выхода
  из секции, где вставка уже выполнена; после `shutdown` он `_closed` больше не читает (строки 216–233 файла тестов).
- R1, hang_cancel красный: после `shutdown` тест зовёт `process(_job(2))` и ждёт `jobs_dropped == 2` (стр. 243–247);
  получено `1 == 2`.
- R2, closed_check зелёный: правка вынесла только чтение `_closed` перед `with`; проверка и вставка не стали двумя
  захватами замка, а обёртка теста ставит паузу после первого ВЫХОДА из замка, то есть уже после вставки.
- R3, лишние: closed_check ждёт `(0, 1)`, получил `(0, 0)` (стр. 232); hang_cancel ждёт `jobs_dropped == 2`,
  получил 1 (стр. 247). Оба считают отменённое задание.
- R12, лишний closed_check: стр. 233 требует `services.contexts() == [cancelled]`, получено `[]`.
- S5b: под R1 `accounted 936 != 1000`, `sent_by_probe 64` (прогон 1); под R3 `accounted 936 != 1000`.
- C6, зависание: после красного reentrant daemon-поток остаётся висеть; следующий тест файла
  (`test_services_refusing_attribute_still_get_none`) зовёт ту же функцию из главного потока. Вывод по коду: он ждёт
  тот же модульный замок, уже нереентерабельный. Прямого стека зависшего процесса не снято.

## Что не прогнано / открыто / ненадёжно

- Прогнаны все 27 поломок. Повторы по 3: C1, C2, C4, R1, R2, W1, W2; остальные по одному разу.
- Под C6 третий тест файла не получил вердикта (зависание). Остальные три файла части C зелёные.
- После снятия C6 по таймауту `communicate()` вернулся (канал вывода закрыт), прогон пошёл дальше. Список процессов
  не проверен: команда с перечислением python-процессов отклонена классификатором прав, обходить не стал.
- Тесты из раздела TESTS задания вне «Файлов прогона» (statistics_module, base_manager, device_hub и др.) не гонялись.
- Серии запускались как `medium` по команде из задания, без окна `heavy`.

## Разбор лида (2026-12-06)

- R1, R3, R12: красных больше названных. Лишние тесты держат то же сломанное свойство; предсказание было уже.
- R1 и R2: `test_closed_check_and_append_are_one_critical_section` не ловит ни снятый `_closed`, ни проверку вне замка;
  он держит только разнос на два захвата. Свойство «проверка и вставка под одним замком» держит слепой S5 (3 из 3).
- C3 (ничего не краснело) и C6 (файл вис): закрыты после прогона коммитом `99232fc5c`; новый тест под C3 красный.
- Матрица шла классом medium без окна heavy: нарушение класса гейта, замок `stand` был свободен.
