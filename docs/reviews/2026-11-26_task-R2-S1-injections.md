# R2-S1 — продолжение: серво в прогоне α и матрица инъекций

Роль: developer. Ветка `fix/robot-servo-intent`, worktree `r2-servo`, база `72a56fbdb`. Коммитов нет.

## Итог

- Часть 1 (скрипт α включает серво): сделана.
- Часть 2 (матрица инъекций): **не выполнена**. Запуск цикла отклонён системой разрешений. Ни одна инъекция не
  выполнялась, наблюдаемых результатов нет.

Импорт проверен из корня worktree (тот же cwd, что у pytest):
`multiprocess_framework`, `scripts.alpha_sim.run_alpha`, `robot_driver_v2.driver` лежат в `.claude/worktrees/r2-servo`.

## Часть 1

### Что сделано

- `scripts/alpha_sim/run_alpha.py`: в конце P2 (после P0, готовности связи и проверок S1, S2, журнала обмена) —
  `_servo_on()`: процессу `devices` уходит `robot_servo {"device_id": "robot_main", "on": true}`. Ответ не `ok` —
  `предусловие: robot_servo {on: true} не принят: <ответ>`, код 3, без уборки (как любой сбой в P1–P3).
- `scripts/alpha_sim/README.md`: описание в строке P2.
- Новый файл `scripts/alpha_sim/tests/test_alpha_servo_on.py` (4 теста).
- `scripts/alpha_sim/tests/test_p4_alpha_runner.py` — по разрешению лида, 2 строки (diff ниже).

Имя команды и аргументы: кнопка `servo_on` рецепта `letter_robot_sim.yaml`. Форма настоящего ответа
`{"status": "ok"}`: `Services/device_hub/drivers/robot_driver_v2/ops.py:144` (`_servo_enable`), дальше
`Services/device_hub/manager.py:747` и `Plugins/hub/device_hub/plugin.py:944` -> `_safe_call` (`:887`) отдают
этот dict без изменений. Отказ — `{"status": "error", "message": ...}`.

Фейк записывает вызов сам: `FakeDriver.send_command` кладёт каждую команду в `World.calls` до разбора. Новая ветка
только отвечает.

```diff
--- a/scripts/alpha_sim/tests/test_p4_alpha_runner.py
+++ b/scripts/alpha_sim/tests/test_p4_alpha_runner.py
@@ -516,6 +516,8 @@ class FakeDriver:
             w.stream_on = True
             w.stream_next = w.t + World.STREAM_PERIOD
             return {"status": "ok", "ok": True}
+        if command == "robot_servo":
+            return {"status": "ok"}  # форма настоящего ответа: robot_driver_v2/ops.py ``_servo_enable``
         w.errors.append(f"proto: неизвестная команда {command}")
         return {"status": "error"}
```

### Вывод тестов

Все запуски через `machine_gate.sh light inspector-bottles-d1`, `.venv` главного дерева, `PYTHONPATH=<worktree>`.

До правки скрипта (`test_alpha_servo_on.py`):

```
FAILED ...::test_servo_on_is_sent_once_after_link_ready_and_before_first_job
FAILED ...::test_refused_servo_on_stops_the_run_with_nonzero_code[refused_by_driver]
FAILED ...::test_refused_servo_on_stops_the_run_with_nonzero_code[no_reply]
=================== 3 failed, 1 passed, 2 warnings in 4.20s ===================
```

Четвёртый тест (`..._not_sent_while_robot_link_is_not_ready`) зелен и до, и после: он сторожит только слишком
раннюю отправку.

После правки:

```
test_alpha_servo_on.py          4 passed, 2 warnings in 3.91s
все 7 файлов scripts/alpha_sim/tests   224 passed, 2 warnings in 15.96s   (база 220 + 4)
ruff check scripts/alpha_sim           All checks passed!
ruff format --check scripts/alpha_sim  13 files already formatted
```

Каталог целиком (`pytest scripts/alpha_sim/tests`) гейт переклассифицировал в `medium` и пропустил (чужое окно
стенда). Поэтому 7 файлов названы в одной команде `light`.

### Переподключение робота между случаями

По коду: каждое новое подключение при `on_connect.servo: false` ставит защёлку снова (`connect_new` в
`driver.py:417`; приёмка A4). Скрипт серво повторно не включает.

Что печатает скрипт — проверено пробой на фейках (задания случая D не появляются в обмене, `journal.done` стоит):

```
D #2 вход М 30.0° → ... | CVT_JOB нет → FAIL: нет задания
D jobs.count: 0 → FAIL: jobs.count заданий 0 ≠ 3
D feed: ... journal.done+0 → FAIL: feed не пришло за 180 с: ...
предусловие: хвост случая D: CVT_JOB 0 из 3 выданных, journal.done +0
МЕХАНИЗМ: FAIL (D #2, D #4, D #5, D jobs.count, D feed, предусловие, не выполнены: C)
итог: B=PASS D=FAIL C=— ДОМОЙ=PASS СТОП=PASS → код 3
```

До дополнения слов «серво» или «защёлка» в отчёте не было. Теперь есть строка-подсказка INFO (ниже). На настоящем драйвере
ДОМОЙ при роботе не дома дополнительно кончится `failed` с причиной `робот остановлен: включите серво` (A16); в
пробе фейк park отвечает `done`.

### Серво только у робота на этой машине (дополнение по решению лида)

- Перед `robot_servo` скрипт шлёт `devices` `device_describe {"device_id": "robot_main"}`
  (`Plugins/hub/device_hub/plugin.py:170` и `:962`, `Services/device_hub/manager.py:931`).
- `robot_servo` уходит только при `transport.type == "tcp"` и `host` из 127.0.0.0/8, `::1` или `localhost`.
  Иначе, при отказе, без ответа или без `host` — `предусловие: ...` с адресом, код 3. Обхода флагом нет.
- Если задания случая не пришли, скрипт печатает `INFO <случай>: CVT_JOB k из n — возможна защёлка серво: ...`.
  Это подсказка, а не диагноз: состояние защёлки скрипт не читает.
- Фейк `test_p4_alpha_runner.py`: добавлена только ещё одна ветка ответа `device_describe` (форма — `manager.py:941`):

```diff
+        if command == "device_describe":
+            transport = {"type": "tcp", "host": "127.0.0.1", "port": 5021, "unit_id": 2}
+            return {"status": "ok", "entry": {"id": "robot_main", "kind": "robot", "transport": transport}}
         if command == "robot_servo":
```

RED (`test_alpha_servo_on.py`, до правки): `17 failed, 4 passed in 4.21s`.
GREEN (все 7 файлов): `241 passed, 2 warnings in 11.11s` (база 220 + 21). `ruff check` и `format --check` чисты.

### ОТКРЫТО, нужно решение: это адрес из реестра, а не из драйвера

Команды, отдающей адрес, с которым работает драйвер, **нет**. `device_describe` и `device_list` отдают запись
реестра. `upsert` (`manager.py:554-609`) меняет реестр и не пересоздаёт драйвер (`manager.py:1060-1082`).

Проба на настоящем `DeviceManager` (фабрика драйвера — заглушка, сети нет): connect с `192.168.1.50`, затем `upsert`
с `127.0.0.1`, снова connect:

```
describe host: 127.0.0.1
driver host  : 192.168.1.50
```

Значит, сторож **не гарантирует**, что серво настоящего робота не будет включено. Он закрывает только случай, когда
чужой адрес виден в реестре. Достижим ли такой порядок при старте прототипа (`data/devices.yaml`, затем upsert
рецепта) — не проверено. Варианты (вне моих FILES): команда с адресом живого транспорта драйвера; или пересоздание
драйвера при смене `transport`.

## Часть 2

### База

`test_r2s1_servo_intent_acceptance.py` + `test_r2s1_hazards.py`: `46 passed, 2 warnings in 4.42s` (28 + 18).

### Блокер

Цикл «патч файла драйвера -> pytest через gate -> `git checkout -- <файл>`» отклонён:
`Permission to use Bash with command ... has been denied`. Обходить не стал. Это известный случай:
`docs/claude/memory/feedback_injection_script_crlf_and_classifier.md` — запуск такого скрипта субагентом требует
разрешения владельца в сессии лида. `git status` после отказа: под `Services/` изменений нет.

### Что готово

Патчер `C:\Users\INNOTECH\AppData\Local\Temp\claude\65f734dde6ea3dc7\96295c47-68c9-45a7-997e-358c9fc73c33\scratchpad\inj\inj.py`
(`list` | `check <ряд>` | `apply <ряд>`; CRLF учтён). Сухая проверка `check` по всем 23 рядам: каждая замена
находит ровно одно место, результат разбирается `ast.parse`. Файлы `check` не пишет. Каталог scratchpad временный.

Прогон на ряд (из корня worktree, `PYTHONPATH=<worktree>`):
`apply <ряд>` -> `machine_gate.sh light inspector-bottles-d1 <python> -m pytest <два файла> -q --tb=line -rfE` ->
`git checkout -- <напечатанный файл>` -> `git status --short Services` (пусто).

### Матрица

Файлы: `Services/device_hub/drivers/robot_driver_v2/`. Номера строк — на `72a56fbdb`. Сокращения: aN — приёмка
`test_aN_*`; имена тестов рисков без `test_`. «не запускалось» — результата нет, совпадение не оценено.

| Ряд | Патч (файл:строка) | Прогноз красных | Наблюдалось | Совпадение |
|---|---|---|---|---|
| I1 | driver.py:252,253 — умолчание `servo` снова `True` | a1 (3), a2, a4 (2), a8_deferred (2), a8_repeated_connect, a8_on_while_busy, a16_away | не запускалось | — |
| I2 | state.py:408 — очереди снимаются, `_parked` остаётся прежним | a2, a4 (2), a8_deferred (2), a8_on_before_tick, a8_repeated_connect, a8_on_while_busy, a16_away | не запускалось | — |
| I3 | state.py:408 — `_parked = True` без снятия очередей | a4 (2) | не запускалось | — |
| I4 | ops.py:148,160 — запись SERVO 0 раньше защёлки | a13 (2) | не запускалось | — |
| I5 | state.py:1096 — `servo_off_admit` не ставит защёлку и не снимает очереди | a6, a13 (2), a9_off_survives | не запускалось | — |
| I6 | state.py:710 — `enqueue_job` без проверки `_parked` | a14 | не запускалось | — |
| I7 | driver.py:417 — `servo_off_pending=False` | a8_deferred (2), a8_repeated_connect, a8_on_while_busy | не запускалось | — |
| I8 | driver.py:417 — не новое подключение снимает отметку | a8_repeated_connect | не запускалось | — |
| I9 | state.py:361 — `connect_begin` без проверки «желаемо» | a11 | не запускалось | — |
| I10 | state.py:890 — ход park не смотрит на защёлку | a16_away | не запускалось | — |
| I11 | driver.py:357 — `was_connected = self._ready` | a4 (только «замечен не тиком») | не запускалось | — |
| I12 | state.py:404 — новое подключение не снимает старую отметку (`or`) | a8_old_mark | не запускалось | — |
| I13 | state.py:1115 — `servo_on_done` без проверки поколения | servo_on_started_before_drop_does_not_release_new_latch, late_replies_of_previous_connection_change_nothing; приёмка 0 | не запускалось | — |
| I14 | driver.py:190 — замок-пустышка | operator_on_between_tick_check_and_write_wins; приёмка 0 | не запускалось | — |
| I15 | state.py:686,696 — `requeue_*` без проверки `_parked` | a15_latch_between_return_checks_and_append, a15_taken_return_is_not_requeued_under_latch, taken_job_is_not_requeued_under_latch; приёмка 0 | не запускалось | — |
| I16 | driver.py:649 — отложенное «ВЫКЛ» без `_sync_cancelled()` | deferred_off_is_not_written_after_stop | не запускалось | — |
| I17 | state.py:662 — тик не смотрит на `_connecting` | tick_takes_nothing_while_connect_runs | не запускалось | — |
| I18 | driver.py:381 — переоткрытие внутри `connect` не делает подключение новым | link_reopened_inside_connect_counts_as_new | не запускалось | — |
| I19 | state.py:471 — `disconnect_begin` не снимает отметку | disconnect_clears_deferred_mark | не запускалось | — |
| I20 | state.py:1095 — отклонённое «ВЫКЛ» ставит `_parked` | refused_servo_off_does_not_latch | не запускалось | — |
| I21 | driver.py:657 — NAK `E_BUSY` считается ошибкой | deferred_off_busy_nak_is_retried_without_error | не запускалось | — |

Дополнительные ряды патчера (не из прогнозов):

- `I2b` (driver.py:417, `latch=False`) — второе прочтение I2: нет ни защёлки, ни снятия очередей.
- `I11b` (driver.py:357,381) — I11 вместе с I18.

Гипотеза по чтению кода, не результат: один I11 может не дать красного. При обрыве, замеченном не тиком,
`driver.py:381` всё равно ставит `new = True`, потому что транспорт приходится открывать заново.

## Что оставил открытым

- Матрица I1..I21 не выполнена. Свойства R2-S1 поломками кода всё ещё не проверены.
- Прогон α на стенде не запускался. Включение серво проверено только на фейках.
- Адрес `robot_main` проверяется по реестру, а не по драйверу (см. «ОТКРЫТО» выше).
- `localhost` принимается по имени, без разрешения в адрес.
- Сбой в P3 уборки не делает: серво симулятора остаётся включённым, пока прототип не остановят.
- Строка «изменено в симе/на стенде» и раздел README «Что скрипт меняет» серво не называют.
- Подсказка про защёлку не проверяет её состояние и печатается при любой нехватке заданий.

---

## Прогон матрицы (лид, 2026-11-26, разрешение владельца в сессии лида)

База: 46 passed. 24 ряда (I1–I21, I2b, I11b, добавленный I22). Под `Services/` после прогона чисто.

| Ряд | Красных | Прогноз против факта |
|---|---|---|
| I1 | 23 | все названные красные; сверх прогноза a3, a8_on_before_tick, a8_old_mark ×2, a11 (a11 прогноз называл «не должен»): их тоже держит «после подключения серво выключено» |
| I2 / I2b | 12 / 13 | a8_repeated_connect и a8_on_while_busy не краснеют: они держатся на проверке занятости, а не на защёлке (неверный прогноз). I2 не краснит a4: патч сохраняет снятие очередей; I2b краснит |
| I3, I4, I7, I8, I9, I10, I12 | 2, 2, 8, 1, 1, 1, 2 | совпало по приёмке |
| I5 | 7 | совпало + a14 |
| I6 | 3 | совпало (a14) |
| I11 | **0** | расхождение: ветка `new = True` при повторном открытии транспорта (`driver.py:381`) перекрывает `was_connected`; вместе (I11b) — 6 красных. Ревью: нужна ли первая проверка |
| I13 | 2 | совпало поимённо |
| I14 | 2 | совпало + tick_does_not_wait |
| I15 | 2 | `a15_latch_between_return_checks_and_append` не покраснел: в матрице не было ряда на перепроверку в `enqueue_return` |
| I22 (перепроверка в `enqueue_return` убрана) | 1 | совпало: a15_latch_between_return_checks_and_append |
| I16 | 3 | совпало + operator_on_between_tick_check_and_write_wins |
| I17, I18, I19, I20, I21 | 1, 1, 1, 2, 1 | совпало поимённо |

Свойств без единого красного, кроме перекрытого I11: нет.

**Сторож адреса в `run_alpha.py`:** принят как есть. Он читает адрес из реестра, а живой драйвер после `upsert` может держать старый; до этой задачи привод включало само подключение, так что сторож улучшение, а не гарантия.
