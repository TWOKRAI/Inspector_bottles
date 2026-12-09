# RIO1b — пауза прогона снимает задания robot_io (отчёт исполнителя)

Ветка `feat/rio1b-pause`, дерево `.claude/worktrees/rio1b-dev`. Не закоммичено (коммитит лид).

## Что изменено

| Файл | Что |
|---|---|
| `Plugins/io/robot_io/plugin.py` | `pause`/`resume`; `_paused`, `_pause_epoch` в `configure()`; проверки в `_enqueue`, `_forwarder_loop` (эпоха при взятии), `_forward_job` (первая строка `while True`), `_wait_to_retry`; `_pause_hit`; параметризация `_report_cancelled`; константа `_PAUSE_REASON` |
| `Plugins/io/robot_io/tests/test_robot_io_pause_drop.py` | новый, 3 hazard-теста (отчёты и state вне `_deque_lock`; поток заданий + `pause` из другого потока) |
| `Services/device_hub/DECISIONS.md` | ADR-DH-019 (CRLF сохранён; sync-правило для этого файла не действует, `scripts/validate.py` — ошибок нет) |

`registers.py`, `config.py`, ключи `_publish_state` не тронуты. Окончания строк plugin.py и DECISIONS.md — CRLF, сохранены.

## Приёмка

- `pytest -q Plugins/io/robot_io/tests` (gate medium servo-claude): 177 passed, 2 failed (оба — один тест слепого файла, см. ниже).
- Старые файлы robot_io (кроме слепого и hazard): зелёные без правки.
- `ruff check -q Plugins/io/robot_io`: чисто; `ruff format --check`: чисто.
- Слепой файл 3 раза подряд: 37 passed / 2 failed, 37 passed / 2 failed, 37 passed / 2 failed — мигания нет, красные те же.
- Импорт: `multiprocess_framework.__file__` лежит в дереве `rio1b-dev`.

## Красные до / после (слепой файл, 39 тестов)

| | до кода | после |
|---|---|---|
| красных | 30 | 2 |
| зелёных (охранные) | 9 | 9 |
| остальные 28 красных | красные | зелёные |

Остались красными: `test_after_pause_and_resume_new_job_goes_and_dropped_ones_do_not_return[pause]` и `[_do_pause]`.

## ESCALATION -> lead (красный, который считаю ошибкой теста)

Тест: `test_robot_io_pause_drop_blind.py:248-269`.
Вход: `_hand_and_queue` (J1 в руках после `executor_busy`, J2 и J3 в очереди), `pause`, `resume`, `release`, `process(J3)`.
Ожидает `jobs_dropped == 2`, `jobs_forwarded == 1`, `sent_x_mm == [1.0, 3.0]`.
Наблюдено: `jobs_dropped == 3`, остальное совпадает. Диагностика (`scratchpad/diag3.py`):

```
xs [1.0, 3.0] fwd 1 drop 3
('robot_io.forward.paused', "RobotIoPlugin: пауза прогона, сброшено заданий: 2: буква 'А', ячейка 2; буква 'А', ячейка 3")
('robot_io.forward.paused_drop', "RobotIoPlugin: задание потеряно (буква 'А', ячейка 1): пауза прогона")
```

Почему тест неверен: принято четыре задания (J1, J2, J3, новое J3). Ушло и принято хабом одно (новое J3). J1 хаб один раз ответил
`executor_busy` и не принял; J1 не повторено (`sent_x` содержит 1.0 один раз), значит оно потеряно. Итого потеряно J1, J2, J3 = 3.
Тот же сценарий без `resume` тест RED 2 (`test_pause_drops_three_jobs_...`) ожидает как `jobs_dropped == 3`. Ожидание 2 означало бы
потерю задания без учёта; Д2/Д9 (эпоха) прямо требуют учесть J1. Ожидаемое значение должно быть 3. Тест не правил.

## Что оставил открытым / ненадёжно

- Красный выше — решение за лидом (поправить литерал 2 -> 3 в слепом файле или иначе).
- `hub_busy_retry_limit` исчерпан к моменту паузы: ответ `executor_busy` не входит в ветку повтора и идёт по старому пути «отказ»
  (`hub_errors` +1), а не как «пауза прогона». Д5 говорит о повторе; этот случай не тестирован и не менялся.
- Hazard-тест «поток заданий + pause» не ловит инъекцию «`_enqueue` не проверяет `_paused`»: страхует проверка форвардера (глубина
  защиты). Ловит её слепой `test_enqueue_during_pause_*`. Инъекция «отчёт под замком в `_enqueue`» hazard-тест ловит (проверено).
- Прочие инъекции из списка ИНЪЕКЦИИ (1,2,4-10) я не гонял: прогнозы пишет лид.
- Окно `pre_stop -> pause`, отзыв отправленного задания, живой робот, возраст задания на пути `pause_event` — остатки из задания, не менялись.
- Сброс на любую паузу (не только СТОП) — решение лида; владельцу подтвердить (записано в ADR-DH-019).
- Слепой файл полагается на тайминги (0,2 с повтор, окна 0,3-0,7 с): 3 прогона стабильны, на загруженной машине мигание возможно.
- Номер ADR-DH-019 — сверить при слиянии (018 занят F1b на другой ветке).
