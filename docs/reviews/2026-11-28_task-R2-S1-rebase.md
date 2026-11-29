# R2-S1 — перенос на `main` и подгонка под R2-S1a / R2-S1d (teamlead)

Задача: `plans/robot-protocol-v2/tasks/R2-S1.md`. Ветка `fix/robot-servo-intent`, worktree `r2-servo`. Было: `86ce2ec0e`,
5 коммитов, 273 позади `main` `c9fbffa0c`. Резерв: ветка `backup/r2-servo-86ce2ec0e` (на старом HEAD).

## Коммиты после переноса

| Было | Стало | Что |
|---|---|---|
| `e05bdb4da` | `73c5d82f7` | docs(plans): задача R2-S1 |
| `1a89f3cfa` | `c46fb62ba` | fix(device_hub): умолчание, защёлка, отложенное «ВЫКЛ», C-38 |
| `72a56fbdb` | `372ecd04d` | docs(plans): прогнозы инъекций |
| `c4b32b9f0` | `49eba4f0e` | fix(scripts): стенд α |
| `86ce2ec0e` | `30e45eab9` | fix(services): замечания 2-5 ревью |
| — | коммит с этим отчётом | test(services): R2-S1 на настоящем транспорте; фикстуры S1a/S1d; отчёт |

C-108 (только проверка): `multiprocess_prototype/frontend/forms/tests/snapshots/catalog_register_fields.txt` содержит
обе строки — 428 `robot_io.forward_ok`, 433 `robot_io.last_dropped_job`.

Импорт из worktree (тот же cwd, что у pytest):
`multiprocess_framework\__init__.py` и `Services\device_hub\drivers\robot_driver_v2\__init__.py` — под
`.claude\worktrees\r2-servo`.

## Разрешение конфликтов (влияет на поведение)

Конфликты были в двух коммитах: `1a89f3cfa` (6 файлов) и `86ce2ec0e` (4 файла). Каждый раз оставлены обе гарантии.

1. `driver.py::_connect_locked`, открытие транспорта. Оставлено от R2-S1: `new = True`, если транспорт пришлось
   поднимать внутри `connect`. Оставлено от R2-S1d: `_closed_by_disconnect = False` после подъёма. Снятие сокета —
   `main`-овский `_drop_link()` (клиент SDK не обнуляется); строку `transport.disconnect()` R2-S1 в этом месте git
   слил на сторону `main` без конфликта.
2. `driver.py::_connect_locked`, действия при подключении. Порядок: захват `_servo_lock` (R2-S1, ревью 2: ручной
   `connect` ждёт, тик не ждёт и ставит `_connect_postponed`), затем `with self._admitted_as(self._session_now())`
   (R2-S1a: SERVO / DO только по этому соединению) вокруг `_run_on_connect(client, new)`. Замок отпускается в
   `finally` после `connect_finish`. `stop`, `abort`, `request_stop`, `disconnect` замок серво не берут (как было).
3. `state.py::connect_finish`: одной секцией `_ready = True`, `_stop_unconfirmed = False` (R2-S1d) и применение плана
   нового подключения (поколение, отложенное «ВЫКЛ», защёлка со снятием очередей; R2-S1).
4. `jobs.py::_op_enqueue_job` / `_op_return_job`: запись очереди несёт сеанс допуска (R2-S1a, шестое и четвёртое
   поле) и проверяется защёлкой той же секцией (R2-S1, `None` -> отказ `TEXT_PARKED`).
5. `ops.py`: докстринг миксина — объединение списков полей и методов. Семантический конфликт без маркеров git:
   коммит `86ce2ec0e` удалял импорт `logger`, а `main`-овский `_operator_stop` его использует (F821). Импорт
   возвращён.
6. `DECISIONS.md`: номер ADR-DH-016 занят R2-S1d. Решение R2-S1 — ADR-DH-017. По образцу `main` (ADR-DH-009..012,
   016) в `DECISIONS.md` — заголовок, статус, суть, ссылка; полный текст — `docs/adr/ADR-DH-017.md` (в нём и правки
   коммита `86ce2ec0e` про порядок замков). Ссылки в `README.md` и `STATUS.md` переименованы на ADR-DH-017.
   `python -m scripts.sync` — exit 0, файлов не изменил.
7. `test_no_private_driver_state.py::_SCANNED_FILES`: 79 (`main`) + 2 (файлы R2-S1) + 1 (`test_r2s1_plugin_default.py`)
   + 1 (новый `test_r2s1_real_transport.py`) = 83. Сверено прогоном: при 82 сторож дал `assert 83 == 82`.

## DESIGN 4 — находка 1 стадии 5 на настоящем транспорте

Новый файл `Services/device_hub/tests/test_r2s1_real_transport.py`: настоящие `RobotDriverV2`, `ModbusDevice`,
`ModbusSdkClient`, pymodbus; TCP-сервер `LoopbackServer` на 127.0.0.1 поверх `RobotSimCoreV2`; транспорт строит сам
драйвер; параметры по умолчанию.

- Вход: `servo {on: true}` -> ok, `TLM_SERVO = 1`; 2 × `enqueue_job` -> `queue_len` 1, 2; сервер рвёт связь (FIN и
  RST) на чтении TLM операции `get_telemetry`; контроллер с `TLM_SERVO = 1`; тики до переподключения, затем 3 тика.
- Выход (оба режима зелёные): одно новое TCP-соединение; команды SERVO после обрыва — `[(0,)]`; `CVT_JOB` — 0;
  `TLM_SERVO = 0`; в `last_error` есть `после подключения сняты задания: 2, возвраты: 0; включите серво`;
  `enqueue_job` -> `{"status": "error", "message": "робот остановлен: включите серво", "queue_len": 0}`; после
  «ВКЛ» и 3 тиков `CVT_JOB` по-прежнему 0.
- Прогноз лида (GREEN, если R2-S1a закрыл находку 1) подтверждён. Правка «защёлка по смене сеанса транспорта» не
  делалась; ADR о ней не нужен. Второй счётчик сеанса не добавлен.
- Защёлка не зависит от ветки `_link_lost`: в этом сценарии обрыв замечен не тиком, `_link_lost` не зовётся; новое
  подключение определяет `is_connected` на входе `_connect_locked` (`ModbusDevice` сам снял связь на ошибке обмена).

## DESIGN 5 — стоп оператора при переподключении и повторном «Подключить»

Тот же файл, `on_connect.servo: false`, робот едет (`jog_step` 40 мм, `TLM_ACTIVITY != 0`):

- обрыв на `get_telemetry` (FIN и RST), тик переподключается, сервер держит первое чтение нового соединения, в это
  время `stop {level: HARD}` -> ответ `status: ok`, кадр `STOP_REQ` на проводе;
- повторный `connect()` при подключённом драйвере, сервер держит его первое чтение, в это время `stop {level: SOFT}`
  -> `ok`; `connect()` -> `True`; затем `stop {level: HARD}` -> `ok`, ровно 1 кадр `STOP_REQ`, команд SERVO — 0.

Ответа «нет связи» нет ни в одном случае. По коду: `_stop_reachable` смотрит на `firmware_confirmed` клиента и
`_closed_by_disconnect`, а не на готовность; `probe()` сбрасывает `firmware_confirmed` только на чужой прошивке.

Гарантия R2-S1a A13 при умолчании `servo: false` (просьба координатора): `request_stop` и `disconnect` после обрыва
на `get_telemetry`, FIN и RST — ровно 1 кадр `STOP_REQ` в каждом из 4 случаев (тот же файл).

## A4 слепой приёмки: поддельный `_Link` против настоящего транспорта

A4 утверждает: после ошибки обмена в `get_telemetry` транспорт отдаёт `is_connected = False`, «как `ModbusDevice`».
На старой базе ревьюер видел обратное (`drv.is_connected = True`, pymodbus сам открыл новый TCP, 2 `CVT_JOB` ушли).
На `main` после R2-S1a `ModbusSdkClient._call` переводит `ModbusException` / `OSError` в `ModbusIOError` и закрывает
сокет, `ModbusDevice._fail` снимает связь. Новый тест это подтверждает: драйвер переподключился сам (ровно одно новое
TCP-соединение), защёлка легла. Посылка A4 на `main` верна; файл слепого тестера не менялся.

## Изменённые тесты (разрешение координатора 2026-11-28, только фикстуры)

Причина красных: после переноса фикстуры тестов R2-S1a / R2-S1d подключали с умолчанием `servo: false`, защёлка
отказывала заданиям и движению (`{'message': 'робот остановлен: включите серво', 'queue_len': 0, 'status': 'error'}`).
Проверки, ожидания и сценарии не менялись; тесты со своим `on_connect` сохраняют его.

- `test_r2s1a_link_drop_acceptance.py::_v2`: `_entry(_DEV, "delta_v2", port)` -> `_entry(..., {"on_connect":
  {"servo": True}})`. Её `_v2` берут `test_r2s1a_hazards.py` и `test_r2s1d_hazards.py`.
- `test_r2s1d_hazards.py` (рига с настоящим `ModbusDevice`): тот же аргумент в `_entry("rv2", "delta_v2", port)`.
- `test_r2s1d_stop_gate_acceptance.py::_Hub.add`: в `params` добавлено `"on_connect": {"servo": True}` только для
  `delta_v2`, до `**params` теста (тесты с `{"on_connect": {"servo": False}}` его перекрывают).

Теста, утверждающего старое умолчание, среди них нет.

## Прогоны

Все — через `machine_gate.sh medium inspector-bottles-be`, `.venv` главного дерева, `PYTHONPATH=<worktree>`. Окно
heavy выдал координатор до ~19:08 (первые две попытки — exit 75 NO WINDOW: `Services/device_hub/` в
`machine_gate_timed.txt`).

Набор «целевой» = `test_r2s1_hazards`, `test_r2s1_servo_intent_acceptance`, `test_r2s1a_hazards`,
`test_r2s1a_link_drop_acceptance`, `test_r2s1d_hazards`, `test_r2s1d_stop_gate_acceptance`,
`test_no_private_driver_state`, `test_spi_contract`, `test_robot_v2_state_acceptance`,
`test_robot_driver_v2_jobs_acceptance`, `test_robot_v2_ops`, `test_robot_v2_ops_acceptance` (все в
`Services/device_hub/tests`) и `Plugins/hub/device_hub/tests/test_r2s1_plugin_default.py`.

| Прогон | Итог |
|---|---|
| целевой сразу после переноса | 72 failed, 429 passed (488 с) |
| выборка с `--tb=short` | красные S1a / S1d: `{'message': 'робот остановлен: включите серво', ...}`; сторож: `assert 83 == 82` |
| `test_r2s1_real_transport.py` + сторож (83) | 11 passed (16 с) |
| целевой + новый файл после правки фикстур | 4 failed, 506 passed (659 с) |
| новый файл (9 тестов) + сторож после последней правки теста | 15 passed (22 с) |
| `ruff check` / `ruff format --check` по изменённым `.py` | чисто |

Оставшиеся 4 красных — один случай, `test_r2s1d_stop_gate_acceptance.py`: `test_a1_stop_after_failed_repeat_connect_*`
и `test_a9_stop_between_transport_close_and_open_is_written` (`robot_stop`, `robot_abort`).

- Вход: `on_connect: {"servo": false}` (свой ключ теста), «ВКЛ», робот едет, повторный `device_connect`.
- Выход: помощник `_failed_reconnect_while_moving` ждёт неудачного подключения 5 с: `не дождались за 5.0 с:
  повторный connect не удался`.
- Причина: посылка теста — повторный `connect` пишет SERVO 0 едущему роботу и получает NAK `E_BUSY`. R2-S1 Д4:
  повторное «Подключить» при `servo: false` SERVO не пишет, подключение удаётся. Способ, которым тест R2-S1d попадал
  в «неудачный повторный connect», убран решением R2-S1. Гарантия, которую защищают A1 и A9 (СТОП после неудачного
  повторного connect и между закрытием и открытием транспорта), в коде есть; сценарий её достижения нужен другой.
  Тест слепой приёмки R2-S1d; сценарий не менял — решает лид.

## Что не запускалось

- Весь `Services/device_hub/tests`, `Services/robot_comm/tests`, `Plugins/hub/device_hub/tests` целиком (кроме
  `test_r2s1_plugin_default.py`), `scripts/alpha_sim/tests` — за лидом.
- Инъекции, `sentrux check`, стенд, настоящий робот. Свою инъекцию на новый тест (защёлка нового подключения
  выключена) запустить не смог: команда правки кода через `sed` отклонена разрешениями. Новый тест поломкой кода не
  проверен.

## Что я истолковал, а не выполнил дословно

- «3 тика» DESIGN 4: тики до переподключения (порог переподключения драйвера), затем ровно 3 тика.
- «Робот едет» DESIGN 5: `jog_step` на 40 мм (прошивка занята, поток драйвера не живёт); перехват — первое чтение
  нового соединения, удержанное сервером.
- Правка `README.md` и `STATUS.md` — только номер ADR (016 -> 017).
- Разрешение на фикстуры S1a/S1d пришло сообщением координатора, не лида.

## Что осталось открытым / ненадёжным

- 4 красных R2-S1d A1 / A9 (выше): посылка теста против Д4 R2-S1; без решения лида нулевой красный по каталогу не
  получится.
- Новый `test_r2s1_real_transport.py` инъекцией не проверен (см. «Что не запускалось»).

- Режим «pymodbus сам поднял соединение внутри `on_error`» (`fin-reconnected` в тестах R2-S1a) на защёлке R2-S1 не
  проверен: там драйвер обрыва не видит, новое подключение не «новое», SERVO 0 не уходит; задания отклоняет только
  сверка сеанса R2-S1a. В продукте такого `on_error` я не нашёл (по чтению), прогона нет.
- Перезапуск программы контроллера без обрыва TCP защёлку не ставит (остаток R2-S1).
- `DECISIONS.md` device_hub — 34,7 КБ при бюджете 32 КБ (на `main` уже 33,0 КБ); выносить ADR-DH-013..015 — не эта
  задача.
- Окно стопа в DESIGN 5 проверено одним перехватом (первое чтение); прочие точки переподключения не перебирались.

## Дополнение 2026-11-28: A1 / A9 R2-S1d и тест автора (по решению лида)

- Посылка «повторный connect не удался» через (1) `servo: true`: 4 failed, «повторный connect не удался» не
  наступает. Серво уже равно цели (Д5), SERVO не пишется, NAK нет.
- (а) `servo: false` + `do: {"1": true}`, один случай A1: то же. Первое подключение уже выставило DO1.
- (б) `servo: false` + одноразовый ответ-исключение сервера на чтении `_PROBE_PARAM_ADDR` перед `device_connect`
  (тик это зеркало не читает): connect падает, но `is_connected` уже `True`. Ручная неудача не трогает
  `_last_reconnect`, следующий тик переподключается, и по Д3 подключение к занятому роботу удаётся. Второй сбой для
  тика противоречит условию лида; не делал. Правка (б) лежит в дереве без коммита; A1 / A9 красные, решает лид.
- Тест автора `test_repeated_device_connect_while_moving_succeeds_without_servo_and_stop_writes_once` (стенд плагина
  R2-S1d, `servo: false`, робот едет): повторный `device_connect` без неудач, SERVO 0 команд, `robot_stop` и
  `robot_abort` -> `ok`, уровни STOP_REQ `[2]` — 2 passed.
- Решение лида: путь (б) и второй одноразовый сбой пробы для переподключения тиком; помощник ждёт
  `connect_failures >= 2`, дальше — порог 2 с, как `_drop_noticed_by_tick`. Проверки и шаги A1 / A9 не менялись.
- Прогона нет (окна нет): правку проверит прогон каталога у лида.

## Дополнение 2: ревью ветки a45c84682 (CHANGES REQUESTED, 4 замечания) — правки без прогона

1. `ops.py::_op_servo`: не подключён — «нет связи с роботом» до замка серво. Остаточная цена — в ADR-DH-017. Тест
   `test_servo_on_during_reconnect_answers_not_connected_without_waiting_servo_lock` (граница 1,0 с). Ожидание
   `test_r2s1_hazards::test_on_waiting_for_lock_during_new_connect_is_not_written`: текст stale -> «нет связи с
   роботом» (тот же случай; проверка `servo_values == [0]` не менялась).
2. A1 / A9 R2-S1d: посылка — `on_connect {servo: false, do: {1: true}}`, помощник снимает бит DO1 в регистрах sim;
   повторный connect получает NAK `E_BUSY` на DO_SET, транспорт остаётся подключённым; переподключение тиком — тот же
   NAK. Сбои пробы сняты, ожидание `>= 1`. Проверки и шаги A1 / A9 не менялись.
3. `_servo_enable`: `SessionChanged` -> текст stale. Тест `test_servo_on_admitted_before_drop_answers_stale_text`.
4. `_connect_locked`: сеанс берётся до `_servo_lock`.

Прогоны (окно лида, `machine_gate.sh heavy inspector-bottles-be`):

- (A) `test_r2s1_real_transport.py`, `test_r2s1_hazards.py`, `test_r2s1_servo_intent_acceptance.py`, A1 + A9 R2-S1d,
  A11 R2-S1a: первый прогон — 1 failed, 78 passed. Красный —
  `test_r2s1_hazards::test_tick_connect_postponed_by_busy_lock_is_not_a_failed_attempt`: «ВКЛ» запускалось при
  неподключённом драйвере и после правки 1 замок не брало. Посылка теста изменена: «ВКЛ» проходит проверку связи до
  обрыва и ждёт перед замком, а замок берёт уже внутри `connect` тика. Проверки теста не менялись. Повтор: hazards +
  сторож — 30 passed; (A) целиком — **79 passed**.
- (B) A9 с инъекцией `_drop_link()` -> `self._transport.disconnect()` в `_connect_locked`: **2 failed** (`robot_stop`,
  `robot_abort`): `стоп не доставлен: ModbusConnectionError: Клиент не подключён`. Инъекция снята Edit-ом; без неё
  A9 зелёный в (A).
