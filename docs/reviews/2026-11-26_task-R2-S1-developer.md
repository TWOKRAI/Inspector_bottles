# R2-S1 — отчёт developer

Задача: `plans/robot-protocol-v2/tasks/R2-S1.md`. Ветка `fix/robot-servo-intent`, worktree `r2-servo`. Коммитов нет.

## Что сделано

- Д1: `on_connect.servo` по умолчанию `false` (`driver.py`, `_parse_on_connect`).
- Д2: защёлка — прежнее поле `RobotState._parked`. Ставят новое подключение, «серво ВЫКЛ» оператора (до записи), park
  `done`. `enqueue_*` и `requeue_*` проверяют её в своей секции. Поколение подключения защищает от поздних ответов.
- Д3: отложенное «ВЫКЛ» в тике (`_deferred_servo_off`), замок `_servo_lock`.
- Д4: повторный `connect()` при `servo: false` SERVO не пишет.
- Д5 (C-38): тик передаёт проверку «желаемо», она читается внутри `connect_begin` под замком состояния.
- Д6: `admit_launch(kind="park")` под защёлкой отказывает, park кончается `failed`.
- ADR-DH-016 (номер взят этой задачей; в `main` последний — ADR-DH-015), README, STATUS.

## Приёмка

Запуск из корня worktree, `.venv` главного дерева, `PYTHONPATH=<worktree>`, через `machine_gate.sh`. Импорт проверен:
`robot_driver_v2.__file__` и `multiprocess_framework.__file__` лежат в `.claude/worktrees/r2-servo`.

| Команда | Итог |
|---|---|
| `pytest Services/device_hub/tests/test_r2s1_servo_intent_acceptance.py` | 28 passed |
| `pytest Services/device_hub/tests` | 1179 passed, 6 skipped (490 с) |
| `pytest Services/robot_comm/tests` | 1699 passed, 5 skipped, 2 xpassed (143 с) |
| `pytest Plugins/hub/device_hub/tests` | 585 passed (317 с) |
| `python scripts/validate.py` | exit 0, ошибок и предупреждений нет |
| `ruff check` по изменённым и новым `.py` (31 файл) | All checks passed |
| `ruff format --check` по ним же | 31 files already formatted |

Тесты рисков: `test_r2s1_hazards.py`, 18 тестов (входят в 1179); A15 — три из них (`test_a15_*` и
`test_taken_job_is_not_requeued_under_latch`). Поломками кода я их не проверял (инъекции — за лидом).
Файл слепой приёмки не менял.

## Что я решил сам, а не по задаче

1. Подписи `connect_begin()` и `connect_finish()` не изменены: их оборачивают тесты T5.3g и T5.3h
   (`test_robot_v2_t53h_disconnect.py`). Проверка «желаемо» и решение нового подключения переносятся полями
   `RobotState` (`connect_intent`, `connect_new`, `connect_dropped`). Чтение — внутри тех же секций замка.
2. «Новое» подключение — не только `is_connected = False` на входе, но и случай, когда транспорт пришлось открывать
   заново внутри этого `connect` (обрыв между проверкой и открытием). Тест
   `test_link_reopened_inside_connect_counts_as_new`.
3. `take_next_action` ничего не берёт, пока идёт `connect`: защёлка нового подключения ложится только в конце, а тик,
   прошедший проверку связи раньше, взял бы старое задание.
4. «Серво ВКЛ», чей ответ пришёл после нового подключения, отвечает ошибкой «робот остановлен: включите серво».
5. Отложенная запись: NAK не `E_BUSY` оставляет отметку и растит `tx_err`; отметка применяется только к TLM своего
   поколения.
6. Тесты рисков берут стенд из файла слепой приёмки (`_Rig`, `_busy_reconnect`).

## Изменённые существующие тесты

Проверки не менял, кроме двух литералов-реестров (ниже). Остальное — явный `on_connect: {"servo": True}` в фабрике
записи (тесты о другом; без правки эти файлы или их потребители были красными: у фейкового транспорта connect не
получал подтверждения SERVO 0, у sim постановка отказывала). Тестов, утверждающих старое умолчание, `rg` по словам
«умолчание/default + серво/servo» не нашёл. Часть файлов — слепые приёмки прежних задач; меняется только фабрика.

`Plugins/hub/device_hub/tests/` (после правки `ruff format` развернул затронутые словари в несколько строк):

- `test_robot_v2_commands_acceptance.py` — `_v2_entry` (её берут `test_readiness_and_pause.py` и
  `test_t55_plugins_v2_acceptance.py`).
- `test_robot_v2_scope.py` — `_entry` и рецепт.
- `test_robot_v2_scope_acceptance.py` — `_upsert` и `_recipe`.
- `test_robot_park_all_plugin_acceptance.py` — одна запись настоящего драйвера.
- `test_t53r2_stop_acceptance.py` — рецепт.
- `test_t53r2_stop_hazards.py` — восемь записей (`test_t53f_m6_guard.py` берёт их же).

`Services/device_hub/tests/`:

- `test_robot_v2_park_tick.py` — запись стенда (комментарий перенесён на строку выше).
- `test_robot_v2_park_all.py` — запись настоящего робота.
- `test_robot_v2_t53g_blind.py`, `test_robot_v2_t53h_blind.py` — фабрика записи.
- `test_robot_v2_state_acceptance.py` — две правки: фабрика `make_driver`; по разрешению лида литерал
  `_LATCH_EXEMPT` +7 новых методов `RobotState` с комментарием «R2-S1, +7» (сброса защёлки стопа они не делают).
- `test_robot_driver_v2.py` — две фабрики записи.
- `test_robot_driver_v2_acceptance.py` — `_entry` и две записи `DeviceManager` для робота v2.
- `test_robot_driver_v2_jobs_acceptance.py` — `_entry`.
- `test_robot_park_all_acceptance.py` — запись живого робота.
- `test_robot_v2_draw.py` — `_entry`.
- `test_robot_v2_lease_log.py` — запись стенда.
- `test_robot_v2_ops.py` — запись `DeviceManager`.
- `test_robot_v2_ops_acceptance.py` — запись `DeviceManager`.
- `test_robot_v2_ops_timing_acceptance.py` — запись `DeviceManager`.
- `test_robot_v2_park_acceptance.py` — `_entry`.
- `test_robot_v2_t53g_windows.py` — фабрика фейкового стенда (её берут `test_c29_probe.py` и
  `test_robot_v2_t53h_disconnect.py`).
- `test_no_private_driver_state.py` — `_SCANNED_FILES` 73 -> 75; `_SEAMS` без изменений.

## Кто шлёт задания или park сразу после подключения (не менял)

- `scripts/alpha_sim/run_alpha.py:674` — `robot_park_all`. Дома — `done`, не дома — теперь `failed`.
- `scripts/alpha_sim/run_alpha.py:473` — ждёт `CVT_JOB` в журнале обмена; задания идут по цепочке `robot_io` ->
  `enqueue_job`. Команду `robot_servo` в `scripts/` не нашёл (`rg`): под защёлкой задания получат отказ.
- Рецепты `letter_robot_sim.yaml` и `hikvision_letter_robot.yaml` не задают `on_connect`: после подключения робот
  ждёт кнопку «Серво ВКЛ».
- `backend_ctl/probes` — совпадений нет. `multiprocess_prototype/backend/tests/test_launch_pre_stop.py:64` — только
  список параметров с `robot_park_all`, живой отправки нет.

## Что оставил открытым

- На роботе и стенде не проверено.
- `jog_step`, прошедший проверки до защёлки, уходит роботу после неё: у него нет допуска одной секцией.
- `servo: true` под защёлкой у занятого робота: SERVO 0 сразу, NAK, повтор подключения (прежнее поведение).
- `on_connect.do` у занятого робота при подключении, вероятно, получит NAK и сорвёт подключение (не проверял).
- Перезапуск программы контроллера без обрыва TCP защёлку не ставит.
- Возврат, снятый тиком до «ВЫКЛ», исполнится, если оператор успеет «ВЫКЛ» и «ВКЛ» до запуска программы.
- Отложенная запись ждёт ACK без пульсов `HB_PC` (до `res_timeout_s`).
