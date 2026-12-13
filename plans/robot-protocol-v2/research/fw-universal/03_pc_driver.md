# 03. PC-сторона робота Delta: драйвер, протокол v2, sim, кодоген (срез на main 02bdb8389, 2026-12-07)

Только чтение. Числа тестов — число `def test_*` по `git grep -c` (параметризация не раскрыта, collect-only не запускал).
Все пути — от корня репозитория.

## 0. Главное в десяти строках

1. Протокол v2 на ПК реализован полностью: YAML -> кодоген -> клиент -> драйвер хаба -> sim -> плагины. Прошивки v2 нет:
   `robot/v2/main_v2.lua` (696 строк) = шапка + сгенерированные таблицы, тела прошивки в `robot/v2/src/` нет (только
   `00_header.lua`, `10_generated.lua`). Ф4 (T4.0, T4.1, T4.5, T4.6) в плане PENDING (`plans/robot-protocol-v2/plan.md:118-121`),
   T0.3 (пробa GATE-1) BLOCKED (`plan.md:77`). `lupa` в `pyproject.toml` нет, `robot/v2/harness/` нет.
2. На реальном роботе сегодня едет v1: `robot/universal3/cvt_universal_full.lua` + `robot/main_actual.lua` (файлы разные,
   `diff -q` расходится), протокол `delta_universal3.yaml`, драйвер `Services/device_hub/drivers/robot_driver.py`.
3. Выбор драйвера — одна строка: `Services/device_hub/kinds.py:~150` `drivers={"delta_v2": RobotDriverV2, ANY_PROTOCOL: RobotDriver}`;
   ключ — поле `protocol:` устройства в рецепте. Всё, что не `delta_v2`, получает v1.
4. Рецепты на v2: `hikvision_letter_robot.yaml:61`, `hikvision_letter_robot_noreconn.yaml:64`, `letter_robot_sim.yaml:74`
   (+ sim линии `apps/line_sim/pipeline.yaml:52 protocol: v2`). На v1: `robot_demo`, `webcam_sketch`, `phone_sketch`,
   `camera_robot_calibration`, `dataset_circle_capture`, `line_filter_inspect`. Рецепт по умолчанию (`multiprocess_prototype/app.yaml`)
   `qr_reader_sdk_dual_demo.yaml` робота не содержит.
5. Транспорт один: Modbus TCP через `Services/modbus` (`ModbusDevice`, pymodbus), unit 2, порт 502.
6. Единственный источник контракта — `Services/robot_comm/protocols/delta_v2.yaml` (673 строки); `core/protocol_v2.py` и
   `core/params_v2.py` сгенерированы, Lua-блок вставляется в `main_v2.lua` сборщиком `build_fw.py`.
7. sim v2 (`server/sim_core_v2.py`, 1711 строк) — эталон поведения протокола в Python; как двойник для контракт-тестов новой
   прошивки пригоден по замыслу (firmware-architecture §10), но стенда «тот же набор тестов против Lua» ещё нет.
8. backend_ctl своих команд для робота не имеет: идёт общий `send_command` в процесс `devices` -> 59 команд `robot_*`/`vfd_*`
   из таблицы `spi.py`. «driver robot v2» для backend_ctl = эти команды хаба.
9. Горячие файлы (меняются в незалитых ветках): `Services/device_hub/spi.py`, `drivers/base.py`,
   `drivers/robot_driver_v2/{driver,park}.py`, `Plugins/hub/device_hub/plugin.py`, `backend/topology/base.yaml`,
   рецепты `hikvision_letter_robot.yaml` / `robot_v2_manual.yaml`. Протокол/кодоген/клиент/sim ветки не трогают (разд. 7).
10. Стоимость смены протокола: YAML -> 2 генерата -> `client_v2` -> `sim_core_v2` -> `main_v2.lua` -> несколько тестов (разд. 6).

## 1. Карта: пакеты, роль, слой

Слой по правилу проекта: framework -> Services -> Plugins -> prototype.

| Пакет | Слой | Роль |
|---|---|---|
| `Services/modbus/` (`core/device.py:32 ModbusDevice`, `connect:105`, `transaction:183`, `get_status:96`) | Services | Modbus TCP/RTU-транспорт (`core/config.py:20 TransportType`, по умолчанию TCP), счётчик `session`, `transaction(ops, expected_session)` |
| `Services/robot_comm/` | Services | Контракт v2 и всё, что от него зависит, без хаба: YAML, кодоген, клиент v1 и v2, программы, калибровка, sim, store |
| `Services/device_hub/` | Services | Хаб приборов: менеджер, реестр `data/devices.yaml`, драйверы `robot_driver.py` (v1), `robot_driver_v2/` (пакет, 4779 строк), `vfd_driver.py`, `hikvision_driver.py`; SPI-каталог операций `spi.py`; таблица видов `kinds.py` |
| `Services/vfd_comm/` | Services | Mailbox ПЧ 0x1200..0x121F, заморожен, общий для v1 и v2 (`delta_v2.yaml:3-4`) |
| `Plugins/hub/device_hub/` | Plugins | `DeviceHubPlugin` в процессе `devices`: регистрирует 59 команд из SPI, исполнители `device_io`, IPC-клиент `client.py` (`DeviceHubClient`) |
| `Plugins/io/robot_io/` | Plugins | Тонкий форвардер «задание из pipeline -> `robot_enqueue_job`/`robot_return_job`» (`plugin.py:1-12,296-330`); собственных команд нет |
| `Plugins/io/robot_draw/` | Plugins | Приёмник `draw_points` -> `robot_draw_polyline` (`plugin.py:1-14`). STATUS.md робота называет его «удалён», каталог в git есть (3 файла тестов) — расхождение, см. разд. 8 |
| `Plugins/control/robot_control/` | Plugins | НЕ драйвер робота: решение reject/pass по детекциям (`plugin.py:1-40`); к протоколу робота не относится |
| `Plugins/calibration/camera_robot/` | Plugins | Мастер калибровки камера-робот; ходит в робота только через `DeviceHubClient` (`plugin.py:39,126`), контракт — те же ключи телеметрии у v1 и v2 (`tests/test_v2_driver_contract.py`) |
| `Plugins/sim/robot_host/` | Plugins | Хост sim-робота в линии line_sim; v2 с T3.7 |
| `multiprocess_prototype/frontend/widgets/tabs/services/robot/` | prototype | Вкладка «Робот» (шлёт v2 имена команд v1, C-56) |
| `multiprocess_prototype/backend/topology/base.yaml` | prototype | Процесс `devices` + `DeviceHubPlugin`, исполнитель `device_io` |
| `robot/universal3/`, `robot/main_actual.lua`, `robot/pc_*` | прошивка v1 / пробы | Прошивка в работе (v1), пробы платформы |
| `robot/v2/` | прошивка v2 | Заготовка: шапка + генерат + `.luacheckrc` |

Основные классы и публичные методы `Services/robot_comm`:
- `core/client_v2.py:285 RobotClientV2` (1278 строк): `probe:402`, `cmd:564`, `wait_done:727`, `poll_errors:760`, `stop:785`,
  `issue_stop:801`, `await_stop_echo:818`, `kick_heartbeat:536`, `jog_lease:548`, `sync_params:874`, обёртки опкодов
  (`ping:939 clear_err ptp_move home jog_step jog_cont cvt_job sc_run servo do_set param_set param_get param_apply`),
  `upload:1040`, `run_chunks:1071`, `admitted(session):366`, `firmware_confirmed:390`. Конфиг `ClientV2Config:169`.
- `core/wire_v2.py` — кодирование (шаг `WIRE_SCALE=10`, нарезка на куски по EXACT).
- `core/protocol_v2.py` (476), `core/params_v2.py` (1777) — генераты.
- `core/client.py` (698, `RobotClient` v1), `core/registers.py` — карта v1 (universal3).
- `programs/` — `Point/FrameDef/Move/Action/Program`, `compile_program -> Scenario`, генераторы `draw/circle_stroke/square_stroke/return_slot/toolchange`, `geometry.py` (рабочая зона SCARA).
- `calibration/` — `belt_from_marks`, `fit_frame`, `check_tool_points` (чистые функции).
- `robot_data.py`, `store.py` — `RobotDataStore`: точки, СК, программы, `params.yaml` (параметры рецепта доходят до драйвера).
- `server/` — sim: `sim_core.py` (v1), `sim_core_v2.py`, `sim_robot.py` (TCP, SimDevice), `sim_journal.py`, `sim_monitor.py`, `belt.py`.
- `testing/fake_transport.py` — in-process транспорт; `tests/e2e_rig_v2.py` — sim по TCP на свободном порту + `ModbusDevice` + `RobotClientV2`.
- `codegen.py` (583), `build_fw.py` (176).

Драйвер v2 `Services/device_hub/drivers/robot_driver_v2/` (пакет, миксины): `driver.py:_RobotDriverCore` (connect `:414`,
disconnect `:576`, tick `:686`, call `:865`, `park_wait:904`, snapshot `:943`), `state.py` (1237, `RobotState` — одно
состояние под одним замком), `ops.py`, `jog.py`, `jobs.py`, `programs.py`, `park.py`, `stop.py`, `params.py`, `args.py`,
`tlm.py`, `texts.py`.

Команды хаба для робота v2 (`Services/device_hub/spi.py`, `ROBOT_V2_OPS` + `_ABORT/_GET_TELEMETRY/_ENQUEUE_JOB/_RETURN_JOB/_DRAW_POLYLINE`):
`jog_hold, jog_release, exchange_log_get/set, stop{level}, servo{on}, do_set, jog_step, point_capture, param_set, param_apply,
program_run, program_abort, park{timeout_s?}, calib_belt, abort, get_telemetry, enqueue_job, return_job, draw_polyline`;
операции данных (`ROBOT_DATA_OPS`): `param_get_all, point_list/save/delete, frame_list/teach, calib_frame, calib_tools,
program_list/get/save/delete`; плюс ручная `robot_park_all`. Имя команды плагина = `robot_<op>` (`kinds.py`: `prefix="robot"`).
Источник правды команд — `OP_SPECS` классов драйверов, строка таблицы видов `DEFAULT_KINDS` (`kinds.py`): новый вид = класс + строка.

## 2. Протокол так, как он реализован в Python

Транспорт и фрейминг. Modbus TCP, робот — slave, unit 2 (`robot_v2_manual.yaml`: `192.168.1.7:502 unit_id 2`).
FC3 чтение (<= 125 рег, `READ_MAX`), FC6 одиночная запись, FC16 блок (<= 30 рег, `WRITE_CHUNK`). Порядок слов DW —
little (`delta_v2.yaml:15`, `TLM_ENC`). Слово W = +-32767 (RL 12-2), поэтому координаты — s16 с шагом 0,1 мм/° (`WIRE_SCALE=10`).

Четыре плоскости (`protocol-spec.md:23-31`):
- Командная: mailbox `CMD_FLAG 0x1000, CMD_SEQ 0x1001, CMD_OPCODE 0x1002, CMD_ARGC 0x1003, CMD_ARGS 0x1004..0x100F`;
  ответ `RES_SEQ 0x1010 (пишется последним — маркер), RES_STATUS (1 ACK/2 NAK), RES_ERRNO, RES_RVALC, RES_RVALS 0x1014..`.
  Запись команды `client_v2.py:cmd:564`: FC16 `[seq, opcode, argc, args...]` с 0x1001, затем отдельным FC6 `CMD_FLAG=1`;
  ожидание `RES_SEQ==seq` опросом (`poll_interval_s=0.02`, `res_timeout_s=2.0`); один слот, повтор того же seq = повтор ответа без исполнения.
- Безопасность вне mailbox: `HB_PC 0x1020` (сторожевой таймер, период <= `P_WDG_TIMEOUT_MS/4`), `STOP_REQ 0x1021`
  (`seq*4+level`, SOFT 1 / HARD 2 / HALT 3, эхо в `TLM_STOP_ACK 0x105C`), `JOG_LEASE 0x1022` (поводок, период <= `P_JOG_LEASE_MS/3`).
- Параметры: словарь id -> значение, `PARAM_SET/GET/APPLY`, зеркало PMIR `0x3000+id`, `PMIR_MAGIC 0x5632`, `PMIR_CRC`,
  `PMIR_DICT` (отпечаток словаря от кодогена, `params_v2.DICT_FINGERPRINT`). Сверка по метке `P_CONFIG_EPOCH` -> `TLM_CFG_EPOCH`;
  `sync_params:874` + `_verify_mirror:924`. Классы применения `live / idle / reinit` (`E_CFG_PENDING`, `TLM_CFG_PENDING`).
- Данные: телеметрия `0x1040..0x105F` одним FC3 на 32 рег; буфер сценария `0x1400` (55 записей x 6 рег, `SC_CAP/SC_STRIDE`).

Телеметрия (все поля — `REG` в `core/protocol_v2.py`): `TLM_PROTO_VER 0x1040` (0x0200), `TLM_FW_BUILD`, `TLM_HB_ROBOT`
(+1 на цикл Motion), `TLM_ACTIVITY` (0 IDLE/1 PTP/2 JOG/3 CVT/4 SCENARIO/5 FAULT), `TLM_X/Y/Z/RZ`, `TLM_MOVING`, `TLM_SERVO`,
`TLM_SPD_PCT`, `TLM_DO_MASK`, `TLM_ENC` (DW), `TLM_BELT_MMS`, `TLM_WDG_STATE`, `TLM_ACK_SEQ`, `TLM_DONE_SEQ`, `TLM_ERR_SEQ`,
`TLM_ERRNO_LAST`, `TLM_ERR_EVT` (+1 на асинхронную ошибку), `TLM_ERR_COUNT`, `TLM_SC_*`, `TLM_MISS_COUNT`, `TLM_HAND`,
`TLM_STOP_ACK`, `TLM_CFG_EPOCH`, `TLM_CFG_PENDING`.

Опкоды (`delta_v2.yaml:532-545`): `PING 0x01, CLEAR_ERR 0x02, PTP_MOVE 0x10, HOME 0x11, JOG_STEP 0x12, JOG_CONT 0x13,
CVT_JOB 0x20, SC_RUN 0x30 (argc 6), SERVO 0x41, DO_SET 0x42, PARAM_SET 0x50, PARAM_GET 0x51, PARAM_APPLY 0x52`. У каждого
`argc`, `busy: allow|deny|by_class`, `result: instant|rvals|done_seq`. Длинные команды (`done_seq`): ACK = «принято и
стартовало», итог — `TLM_DONE_SEQ==seq` либо `TLM_ERR_EVT` изменился и `TLM_ERR_SEQ==seq` (`wait_done:727`).

Ошибки (`errno`, 17 кодов; `E_OK..E_VFD_LINK`): sync (NAK: `E_BAD_OPCODE, E_BAD_ARGC, E_RANGE, E_BUSY, E_BAD_PARAM,
E_NO_SERVO, E_SC_COUNT, E_SC_RECORD, E_BUF_SHORT, E_CFG_PENDING`) и async (`E_WDG_TIMEOUT, E_MOTION_FAULT, E_ZONE_TRIP,
E_ABORTED, E_VFD_LINK`; `E_INTERNAL` оба). Причины (`reasons`, 8 кодов) — в `rval0` у `E_RANGE`, `rval1` у `E_SC_RECORD`.
Исключения ПК: `Services/robot_comm/errors.py` — `WrongFirmware, RobotNak, RobotCommandError, RobotAborted, RobotTimeout,
RobotSyncError`; `SessionChanged` (подкласс `RobotNotConnectedError`, `client_v2.py:243`).

`job_id`: в протоколе v2 отдельного `job_id` нет. Роль идентификатора выполняет `seq` команды (1..65535, 0 запрещён) и
`TLM_DONE_SEQ`/`TLM_ERR_SEQ`; задание конвейера (`CVT_JOB`) несёт `ecap` (DW, отсчёт энкодера при снимке) — привязка кадра
к заданию на стороне ПК (`robot_io`, очереди `enqueue_job`). Для сценария метка `sc_id` (u16, непрозрачна) -> `TLM_SC_ID`.

Mailbox: однослотовый, `_mailbox_lock` сериализует только `cmd()`; `stop/wait_done/kick_heartbeat/jog_lease/poll_errors` его
не берут (стоп проходит, пока `cmd()` ждёт ответ). Метка «в полёте» команды `done_seq` (О5): после стопа новая команда
получает `RobotAborted`, клиент повторяет стоп сам (`client_v2.py:564-606`, док модуля).

Heartbeat: клиент `kick_heartbeat:536` (счётчик `HB_PC`), расписание держит драйвер — пульс каждый тик хаба и в `on_poll`
во время `wait_done` (`driver.py` докстринг 1-6, 52). Таймер на прошивке взводится после первого изменения `HB_PC`;
по умолчанию включён (`P_WDG_TIMEOUT_MS=3000`); просрочка -> стоп ПЧ, `E_WDG_TIMEOUT`, серво остаётся ON (`protocol-spec §9`).

Reconnect: клиент помечает базы устаревшими при любом исключении транспорта и смене `connected_since`; драйвер обязан
звать `probe()` после каждого `transport.connect()` (`client_v2.py` док). Драйвер: `connect:414` = транспорт -> `probe` ->
`sync_params` -> действия `on_connect` (серво по умолчанию OFF, R2-S1). Хаб сам переподключается (`max_reconnect_attempts: 0`
в рецептах). Сеанс допуска R2-S1a: записи после обрыва не уходят по новому соединению; `STOP_REQ` и `HB_PC` сеанс не проверяют.

Probe: `probe:402` читает блок до любых записей; `TLM_PROTO_VER==0` или старший байт != 0x02 -> `WrongFirmware`, ни одной записи
(`protocol-spec §12`). Только после этого разрешены записи (`_ensure_probed`).

Единственный источник и генераты: `delta_v2.yaml` (секции `registers`, `constants`, `opcodes`, `errno`, `reasons`, `scenario`,
`stop_levels`, `groups`, `params`) -> `core/protocol_v2.py` (REG/OP/OP_SPEC/ERR/ERR_TEXT/REASON_TEXT/KIND/ACT/ACT_RANGE/
CONSTANTS/STOP_LEVEL), `core/params_v2.py` (PARAMS/PARAM_ID/DICT_FINGERPRINT/`RobotParamsV2`/`to_eng/to_raw`), Lua-блок
в `robot/v2/main_v2.lua` между `-- ===== BEGIN GENERATED` и `END GENERATED` (в шапке — sha8 YAML `e9e06893`). Заготовка GUI-форм
из того же YAML — пункт плана (Ф6 PENDING), в коде GUI-генерата нет. Контроль свежести: `python -m Services.robot_comm.codegen --check`,
тесты `test_codegen_v2*.py`, инварианты схемы `test_delta_v2_contract.py` (25), `test_protocol_v2_yaml.py`, `test_delta_v2_yaml_shape.py`.

Протокол v1 (universal3), для сравнения: `protocols/delta_universal3.yaml`, `core/registers.py`, `core/client.py`; регистры
0x1100+ (режим `REG_MODE 0x1109`, `REG_MAN_FLAG 0x1340`, `REG_STOP`), без seq/ACK, поллинг флагов; mailbox ПЧ 0x1200 общий.

## 3. Стадия драйвера v2

Что есть (всё влито в main, DONE по `plan.md`): T3.1-T3.9 клиент/программы/e2e; T5.1 `RobotDriverV2` (2026-10-14); T5.2
`RobotDataStore`; T5.3a-h команды хаба, потоки в области плагина, одно состояние `RobotState`, окна гонок connect/stop;
T5.3e штатное выключение (`park`, `robot_park_all`, кнопки); R2-S1/S1a/S1d серво-намерение, сеанс допуска, СТОП не запирается
готовностью; C-29 «Отключить» прерывает подключение; T5.4 калибровка бэкенд; T5.5 плагины (`draw_polyline`); T5.6 журнал обмена
(`exchange_log`).

Тесты (число `def test_*`, collect не запускался):
| Область | Файлы | Тестов |
|---|---|---|
| `Services/robot_comm/tests` всего | 73 | 952 |
| из них клиент v2 (`client_v2*`) | 4 | 131 + 14 + 26 (+ `chunks_acceptance`) |
| sim v2 (`test_sim_v2_*`) | 11 | 201 |
| e2e клиент<->sim (`test_sim_e2e_v2`, `test_e2e_rig_v2`) | 2 | 11 + 15 |
| codegen (`test_codegen_v2*`) | 3 | 18 |
| контракт YAML (`delta_v2_contract`, `protocol_v2_yaml`, `protocol_parity_yaml`) | 3 | 25 + 9 + 9 |
| сборщик `test_build_fw*` | 2 | 17 |
| `Services/device_hub/tests` | 57 | 935 (из них драйвер v2: `test_robot_driver_v2` 24, `test_robot_v2_ops` 28, остальные `test_robot_v2_*`, `test_r2s1*`) |
| `Plugins/hub/device_hub/tests` | 40 | 489 (`test_robot_v2_commands` 14, `test_robot_v2_scope` 16, ...) |
| `Plugins/io/robot_io/tests` | 9 | 71 |
| `Plugins/io/robot_draw/tests` | 3 | 15 |
| `Plugins/control/robot_control/tests` | 13 | 138 |
| `Plugins/calibration/camera_robot/tests` | 5 | 47 (`test_v2_driver_contract` — C1-C3 против настоящего `RobotDriverV2`+sim) |

Подключено: в хаб (`kinds.py`, таблица видов; фабрика `_build_robot_v2` требует `spawn` области плагина и `RobotDataStore`),
в плагин `DeviceHubPlugin` (59 команд, исполнитель `device_io`, готовность/пауза/серво-намерение), в `robot_io` (форвард
заданий), `camera_robot` (калибровка через `DeviceHubClient`), вкладку GUI «Робот», Пульт (`control_panel`: `robot_servo`,
`robot_stop`, `robot_park`, `robot_jog_step`). backend_ctl: специфичных для робота обёрток нет (разд. 5 ниже).

Заглушено / не сделано:
- Прошивка v2 (Ф4) — не существует; весь клиент проверен только на sim, не на железе (`STATUS.md`: «Проверка на железе» — открыто,
  T0.3/GATE-1 BLOCKED, Ф7 bring-up PENDING).
- Движок форм и GUI-страницы `robot.*` (Ф6, T6.0-T6.5) — PENDING; у GUI путь «шаг округления -> `round_step`» не проведён (STATUS: T5.1/T6.1).
- `PROTO_VER` не поднимали при расширении `SC_RUN` (3 -> 6 аргументов): `changes-rev2.md`; обработчик `SC_RUN` в прошивке — Ф4.
- В `Services/device_hub/drivers/robot_driver_v2/texts.py:113` DO-каналы 1..16 захардкожены (`_DO_CHANNELS`), в YAML диапазон DO уже есть
  (`scenario.aparam.DO_ON {1..16}`) — дублирование (долг T1.4).
- Часть параметров помечена `gate1: true` (рука, рабочая зона `P_WS_*`, `PMIR_BASE`, `SC_CAP`): значения «по паспорту модели».
  Знаковые/диапазонные противоречия слова W: `P_ACC_L` max 50000, `P_BELT_FACTOR` max 65535, `P_WDG_TIMEOUT_MS` 60000,
  `P_CONFIG_EPOCH` 65535 > 32767 — вопросы GATE-0 (пометки `⚠` в YAML).
- Три файла тестов с `hypothesis` не запускались на Mac; `lupa` нет: Lua-таблица `ARNG` проверена текстом, не исполнением.

Сосуществование v1 и v2. Два независимых драйвера одного `kind: robot` в одном хабе; выбор по `entry.protocol` (разд. 0 п.3).
Драйвер v1 "не меняется" (`robot_driver_v2/driver.py` докстринг). Общее: `DeviceKind.robot`, префикс команд `robot_`, `OpSpec`
с одинаковыми именами должны быть равны (`command_table`). GUI-вкладка шлёт v2 имена v1. Данные робота (`RobotDataStore`,
`params.yaml`) — только v2. Mailbox ПЧ `0x1200` общий; `vfd` через мост `transport: {type: bridge, bridge: robot_main}`.
Переключение v1 <-> v2 на железе = перезаливка Lua в контроллер + смена `protocol:` в рецепте (Ф7, чек-лист `firmware-architecture §11`).

Какой драйвер реально использует запускаемый прототип: по умолчанию `app.yaml: pipeline: recipes/qr_reader_sdk_dual_demo.yaml`
без робота. Боевой рецепт с роботом — `hikvision_letter_robot` (`run.py hikvision_letter_robot`): `protocol: delta_v2`, значит
драйвер v2, но реальный контроллер при этом по факту прошит v1 (`robot/main_actual.lua`, universal3) -> такой запуск на железе
не заработает до Ф4; на sim работает (`apps/line_sim run.py` порт 5021, `letter_robot_sim.yaml`). v1-рецепты (`robot_demo`,
`webcam_sketch`, `phone_sketch`, `camera_robot_calibration`, ...) идут на v1-драйвере против universal3. Цепочка: рецепт
`devices[].protocol` -> `DeviceManager` upsert -> `DEFAULT_KINDS.driver_class(protocol)` -> `RobotDriverV2`/`RobotDriver` ->
`ModbusDevice` (TCP). Что именно залито в контроллере сегодня — не проверялось (только репозиторий), см. разд. 8.

## 4. Sim v2: пригоден ли как двойник для контракт-тестов новой прошивки

Что симулирует (`server/sim_core_v2.py`, `RobotSimCoreV2.attach/read/write/tick:743`): ядро Motion-цикла НАД массивом регистров:
mailbox (приём одной команды за тик, ACK/NAK, идемпотентность повтора seq, восстановление последнего ответа из регистров
при рестарте); зеркало параметров PMIR (+MAGIC/CRC/DICT, битые слоты откатываются к умолчанию поштучно); плоскость `STOP_REQ`
(действует на изменение, SOFT/HARD/HALT, E_ABORTED, эхо `TLM_STOP_ACK`); все 13 опкодов; интерполяция `PTP_MOVE/HOME/JOG_STEP`
(LINE в Cartesian, JOINT по суставам модели `ScaraModel`), `JOG_CONT` с поводком и остановкой на краю зоны; рабочая зона
через `programs/geometry.py` (кольцо, сектор, Z/RZ, ограждение, мёртвая зона J1); сценарий (`SC_RUN`: проверка всего до хода,
`TLM_SC_INDEX` на EXACT-точках, действия, стартовое состояние T3.9); `CVT_JOB` (трекинг точки по `TLM_ENC`, `E_ZONE_TRIP`);
сторожевой таймер (`TLM_WDG_STATE`); мост ПЧ (mailbox 0x1200 -> `BeltDrive`, `E_VFD_LINK`); инъекции `inject_motion_fault()`,
`inject_vfd_link_fault()`; трассировка `trace_sc` (`SC rec`/`SC act`). Упрощения (в докстринге): замедление `P_DEC_STOP` не
моделируется (поза замирает на тике), нет сервоприводов, нет реальных времён контроллера DRAStudio.

Серверная обвязка: `server/sim_robot.py` (TCP, SimDevice; регистровое пространство `REG_SPACE_SIZE_V2` для PMIR 0x3080),
`Plugins/sim/robot_host` (хост линии), `tests/e2e_rig_v2.py` (E2eRig: sim по TCP на свободном порту, рестарт на том же порту,
`RecordingCore` со штампами времени sim, дедлайн на каждый блокирующий вызов), `testing/fake_transport.py`. `python -m
Services.robot_comm.server` отвечает по v1; sim v2 поднимает `apps/line_sim` (`protocol: v2`).

Годится ли как двойник. Да по контракту, оговорки:
- Для ПК-тестов (клиент, драйвер, хаб, калибровка) sim v2 — рабочий двойник: 201 тест ядра + 26 e2e + контракт драйвера в
  `camera_robot/tests/test_v2_driver_contract.py` + `Services/device_hub/tests/test_robot_v2_*`.
- Для контракт-тестов НОВОЙ ПРОШИВКИ: замысел есть (`firmware-architecture §10`: собранный `main_v2.lua` исполняется в Lua через
  `lupa` с заглушками DRAS в `robot/v2/harness/fake_dras.py`, живой список-регистры на локальном TCP-сервере; «тот же набор
  контрактных тестов гоняется против `sim_core_v2` и против прошивки»), но реализации нет: нет harness, нет `lupa`, нет
  параметризованного по бэкенду контракт-набора. Существующие `test_sim_v2_*` обращаются к `RobotSimCoreV2` напрямую (внутренние
  API `*_internal.py`) — их нельзя без переписывания направить на другой бэкенд. Годится как основа: `test_sim_e2e_v2.py` и
  `E2eRig` ходят по Modbus TCP (то есть по настоящему проводу), их можно направить на любой сервер, говорящий по v2.
- Эталон спорных мест — sim, а не мануал: «уровень 0 = как HARD», «SOFT всегда завершает команду E_ABORTED»
  (`protocol-spec §8` п.6-7, решено в T2.2). Новая прошивка должна совпасть с этим, иначе клиент `_wait_robot_stopped` и драйвер ломаются.
- Времена: sim работает тиками (`tick(dt)`), реальный Motion — циклами контроллера; таймауты клиента
  (`res_timeout_s 2.0`, `longest_gap_s 1.5`, `done_timeout_s 30`) рассчитаны на задержку ответа «до ближайшей точки опроса»
  (`protocol-spec §4` п.3). Новая раскладка прошивки не должна делать окно ответа длиннее `longest_gap_s`.

## 5. Сборщик и кодоген: как получается `robot/v2/main_v2.lua`

Конвейер:
1. `python -m Services.robot_comm.codegen [--check]` (`codegen.py:565`) читает YAML и пишет `core/protocol_v2.py` и
   `core/params_v2.py` (детерминированно, без временных меток; шапка `СГЕНЕРИРОВАНО из ... (sha8)`).
2. `python -m Services.robot_comm.build_fw [--check] [--root PATH]` (`build_fw.py:152`): берёт `robot/v2/src/NN_*.lua` по
   возрастанию имени; обязательны `00_header.lua` и `10_generated.lua`; считает `FW_BUILD = CRC16/MODBUS(склейки сырых
   байт, \r\n->\n) & 0x7FFF` ДО подстановок; подставляет `@@FW_BUILD@@` в шапку и `-- @@GENERATED@@` (ровно одна строка)
   в `10_generated.lua` на вывод `codegen.lua_block(root)`; остаток `@@` -> `BuildError`; пишет байтами, LF. Для `80_mirror.lua`
   запрещены `while|WAIT|DELAY` в коде (`_MIRROR_FORBIDDEN`, build_fw.py:~47); затем `luacheck` с `robot/v2/.luacheckrc` (нет
   luacheck -> предупреждение, не провал).
3. Результат `robot/v2/main_v2.lua`: секции `-- ===== NAME =====`, затем сгенерированные Lua-таблицы `REG, OP, ERR, PDEF, KIND, ACT,
   ARNG (диапазоны APARAM), C (константы), RSN (причины), STOP`. Таблицы, а не `local`: лимит 200 locals на chunk.

Сгенерировано vs руками. Сейчас руками — только `00_header.lua` (3 строки) и заглушка `10_generated.lua`; всё остальное в
`main_v2.lua` — генерат. Запланированные секции (не созданы) — `firmware-architecture.md:24-49`: `20_util, 25_clock, 30_vfd,
40_params, 45_points, 50_safety, 60_mailbox, 70_motion, 71_exec, 73_cvt, 74_scenario, 80_mirror, 90_motion, 99_boot`. Из них
YAML владеет только адресами, опкодами (`OP`, argc, busy-класс), errno, словарём параметров (`PDEF`: id/min/max/default/apply),
диапазонами APARAM, константами; логика (`OPS`-таблица обработчиков, `move/run_long`, Mirror, ПЧ-профили) — руками.

Как встроить новую раскладку прошивки. Сборщик принимает любой набор `NN_*.lua`: достаточно положить файлы в `robot/v2/src/`
с соблюдением двух обязательных и порядка имён; формат контракта (REG/OP/ERR/PDEF/... таблицы) остаётся. Другой набор секций
или имена — без правки `build_fw.py`. Ограничения сборщика, которые новая раскладка обязана учесть: (а) `80_mirror.lua` по
имени проверяется на запрещённые слова — если Mirror окажется в другом файле, проверка его не покрывает (и наоборот, файл с
этим именем проверяется всегда); (б) `FW_BUILD` — CRC исходников, меняется на любую правку src; (в) блочные комментарии
`--[[ ]]` и длинные строки обходят grep-проверку Mirror (док `build_fw.py`). Для универсальной прошивки с несколькими
режимами/профилями: профили ПЧ уже предусмотрены параметром `P_VFD_PROFILE` (0 = INVT GD20), новые режимы — новые опкоды (YAML).

## 6. Что новая прошивка ОБЯЗАНА сохранить для ПК и что можно менять дёшево

Обязана сохранить (ломается клиент, драйвер, sim, тесты):
- Адреса и семантику REG: mailbox 0x1000..0x101F, безопасность 0x1020..0x1022, TLM 0x1040..0x105F, SC 0x1400.., PMIR 0x3000..0x3082,
  mailbox ПЧ 0x1200..0x121F (общий с `Services/vfd_comm`).
- Хендшейк: `CMD_FLAG` пишется последним отдельным FC6; прошивка сбрасывает флаг при приёме; `RES_SEQ` пишется последним; ответ
  пишется ВСЕГДА (включая `E_INTERNAL`); повтор seq = повтор ответа без исполнения.
- `TLM_PROTO_VER` читается до записи (старший байт 0x02), `TLM_FW_BUILD`; значение `PROTO_VER=0x0200`.
- Порядок записи событий: блок событий, затем отдельно `TLM_DONE_SEQ`/`TLM_ERR_EVT` (клиент реагирует на их изменение).
- Стоп: `seq*4+level`, обработка при изменении значения, эхо в `TLM_STOP_ACK`; при старте текущее `STOP_REQ` принимается как
  обработанное; стоп активной команды = `E_ABORTED`, никогда `DONE_SEQ`; уровень 0 как HARD; HALT = серво OFF + стоп ПЧ.
- Сторожевой таймер (`HB_PC`, `TLM_WDG_STATE`), поводок (`JOG_LEASE`), `E_WDG_TIMEOUT`, `P_WDG_TIMEOUT_MS` по умолчанию 3000.
- Словарь параметров (id, масштаб, знак, диапазон, умолчание) — отпечаток `PMIR_DICT` должен совпасть; зеркало PMIR сохраняемое;
  `P_CONFIG_EPOCH`/`TLM_CFG_EPOCH`/`TLM_CFG_PENDING`/`PARAM_APPLY`.
- Серво при старте программы: прошивка серво НЕ трогает (`99_boot` «серво не трогаем»); контроллер после перезапуска сам
  встаёт с серво ON — драйвер гасит его при подключении (`on_connect.servo=false`, R2-S1). Универсальная прошивка не должна
  включать привод сама.
- Формат записи сценария (stride 6: x,y,z,rz,op,aparam; `op = KIND + 256*ACTION`), `SC_CAP`, NAK-проверки до первого движения
  с кодами причин; восстановление `P_SPD_DEFAULT/P_ACC_L/P_ACCUR_DEFAULT` на любом выходе; DO не трогается при стопе.
- Тайминги: ответ mailbox во время хода — не дольше `longest_gap_s` (1,5 с); PTP-аргументы s16 x0.1; `WIRE_SCALE=10`.

Меняется дёшево (внутри прошивки, ПК не видит): внутренняя раскладка секций и имена файлов `src/`, механика Motion/Mirror,
реализация `move/run_long`, профиль ПЧ и транспорт к ПЧ (`RSmaster` vs `SCM_*`), значения по умолчанию внутри допусков
словаря, `P_*` значения (live/idle/reinit-параметры меняются без правки ПК, если id и диапазоны те же), диапазон `SC_CAP` (константа
в YAML, после GATE-1; клиент берёт из генерата), порядок опроса в цикле простоя.

Где оседает цена смены протокола (по типам изменения):
| Изменение | Файлы |
|---|---|
| Новый параметр (id в зарезервированных 0..99 группах) | `delta_v2.yaml` -> `core/params_v2.py` (регенерация) -> `main_v2.lua` PDEF; `tests/param_ids.snapshot`; `test_delta_v2_contract`, `test_codegen_v2*`; GUI-формы (когда будут); `sim_core_v2.py` читает PARAMS автоматически |
| Новый опкод | `delta_v2.yaml` -> `protocol_v2.py` (регенерация) -> `client_v2.py` (`WRAPPERS` + метод) -> `sim_core_v2.py` (ветка) -> прошивка `OPS` -> `spi.py`/`drivers/robot_driver_v2/ops.py` (если выставляется оператору) + тесты клиента/sim/драйвера; `protocol-spec §5` «Добавление опкода» |
| Новое поле TLM (в резерве 0x105F, 0x1060..0x107F) | YAML -> `protocol_v2.py`; `client_v2.py` читает 32 рег — расширение блока за 0x105F потребует `_BLOCK_COUNT` и `drivers/.../tlm.py`; sim |
| Новый errno/причина | YAML -> `ERR/ERR_TEXT/REASON_TEXT`; `errors.py` при необходимости; GUI-тексты; sim |
| Новое действие сценария | YAML `scenario.actions` + `aparam` -> `programs/program.py`, `wire_v2.py`, sim, прошивка, `programs/generators` |
| Смена раскладки существующего (адрес, размер, знак) | новый major `PROTO_VER`; всё перечисленное выше + `Services/vfd_comm` (если ПЧ) + e2e/golden `tests/golden/t32_run_chunks.log` + `STATUS.md/DECISIONS.md` ADR RC-009..014 |
| Смена `SC_CAP`/`WRITE_CHUNK` | только YAML-константа + регенерация + прошивка; клиент/sim читают `CONSTANTS`; тесты пинг-понга |

Горячие файлы (меняются в незалитых ветках, не планировать правки до слияния; подробности — разд. 7):
`Services/device_hub/spi.py`, `Services/device_hub/drivers/base.py`, `Services/device_hub/drivers/robot_driver_v2/driver.py`,
`Services/device_hub/drivers/robot_driver_v2/park.py`, `Plugins/hub/device_hub/plugin.py` (+ `tests/conftest.py`, `test_op_commands.py`,
`test_robot_v2_commands.py`, `test_robot_park_all_*`), `multiprocess_prototype/backend/topology/base.yaml` (+ golden-снимки
`hikvision_letter_robot.build.json`, `phone_sketch.build.json`), `multiprocess_prototype/recipes/hikvision_letter_robot.yaml`,
`.../recipes/robot_v2_manual.yaml` (новый), `multiprocess_framework/modules/{command_module,process_module,worker_module}` (executor/пауза).
Холодные (ветки не трогают): `delta_v2.yaml`, `codegen.py`, `build_fw.py`, `core/protocol_v2.py`, `core/params_v2.py`,
`core/client_v2.py`, `core/wire_v2.py`, `server/sim_core_v2.py`, `programs/*`, `robot/v2/**`, `Services/vfd_comm`, `robot_comm/tests/*`.

## 7. PC-сторона в невлитых ветках (read-only: `git diff --stat main...<ветка> -- Services/ Plugins/ multiprocess_prototype/ backend_ctl/`)

Состояние веток на 2026-12-07 (сверено `git log main..`, `git cherry main <ветка>`).

### 7.1 feat/kimi-servo (40 уникальных коммитов по `git cherry`, последний 09:26 сегодня: F1s «итоговый отчёт — СТОП»)
Статистика по заданным путям: 26 файлов, +1842/-117. Плюс 20 файлов `multiprocess_framework` (+2307/-116).
Содержание: серия F1p -> F1g -> F1a -> F1p-R -> F1s «стоп и серво через очередь исполнителя»:
- Framework: `worker_module/keyed_executor.py`, `executor_manager.py`, `interfaces.py` (метка `preempt_on_pause`, `held`,
  `max_pending_per_key`), `command_module/core/command_manager.py` (снятие общей остановки `preempt_stop_all`),
  `process_module/generic/plugin_orchestrator.py` (+267: подтверждение паузы проходом без занятых исполнителей, закрытый приём
  исполнителя, повтор release), `plugins/base.py`, `plugins/interfaces.py`. ADR-PM-071 ред. 2, ADR-PH-005/006.
- SPI/драйвер: `Services/device_hub/spi.py` (+66): в `OpSpec` новые поля `preempts: bool` и `passes_hold: bool` (валидации в
  `__post_init__`; участвуют в равенстве `OpSpec` для `command_table`); `SAFE_STOP_CODES` (4 кода `device.safe_stop.*`).
  Проставлены `preempts=True` на `abort, stop, program_abort, park` (v2), `jog_abort, clear_queue, draw_abort` (v1), VFD `stop`;
  `passes_hold=True` на `jog_release` (v2). `drivers/base.py` (+12): новый метод `safe_stop(deadline) -> dict | None`
  (умолчание None). `drivers/robot_driver_v2/driver.py` (+9) и `park.py` (+72): `safe_stop` робота v2 = park и ожидание своего
  итога до срока, `safe_stop_via_park(call, current_seq, wait, deadline)`; park-срок зажат 1..60 с. Протокол v2 / wire не трогается:
  безопасная остановка идёт существующими `park`/`stop`.
- device_hub plugin: `Plugins/hub/device_hub/plugin.py` (+151): исполнители `device_io` (с меткой паузы, ключ `device_id`) и новый
  `device_stop` (1 worker) для `robot_park_all`; стоп-команды получают `preempts: device_io` и `key_from`; `_check_stop_protection`
  (ADR-PH-005: готовность `failure`, если очередь не снимается или стоп-исполнитель закрывается паузой); `_intake_closed()` —
  `immediate` без `preempts`/`passes_hold` при закрытом приёме отвечает `preempted`; предупреждение, если `max_workers` < числа
  приборов. Новые тесты: `test_hold_immediate`, `test_stop_not_blocked` (384), `test_safe_stop_blind_acceptance` (402),
  `test_safe_stop_driver` (329).
- Prototype: `backend/topology/base.yaml`: `device_io: {max_workers 4, max_pending 64, max_pending_per_key: 8, preempt_on_pause: true}`
  и `device_stop: {max_workers 1, max_pending 4}`; golden-снимки рецептов (`hikvision_letter_robot.build.json`, `phone_sketch.build.json`).
Servo/run-state: пауза и стоп-класс (что снимается из очереди при `park/stop/abort`), `safe_stop` для остановки процесса; серво-намерение
(R2-S1) в main уже есть, ветка его не меняет. Протокол: нет изменений. Статус: итоговый отчёт F1s «СТОП» (остановка исполнителя Kimi),
в main не влита, активна.

### 7.2 docs/servo-review (28 коммитов; 5e9a82d67 «F1s — красный сторож»)
`git diff --stat main...docs/servo-review -- Services Plugins multiprocess_prototype backend_ctl`: пусто (только `plans/`, `docs/`: 51 файл,
+3985/-78). PC-кода не меняет: ревью-пакет — вердикт CTO по стопу и сигналам приборов, задания F1p-R, F1g, F1a, RIO1, F1o, F1s, SIG-IO
(доставка выходов через дерево состояния), решения владельца. На дизайн прошивки влияет только планами (сигналы входов/выходов
модулей, привязка рецептом/графом: «как в PLC/HMI»), в протокол v2 ничего не вносит.

### 7.3 fix/robot-day-servo-off (2 коммита: постановка R2-DAY и f127eb2c3, 2026-11-27)
6 файлов, +662/-5, все в `multiprocess_prototype/recipes/`: `hikvision_letter_robot.yaml` (+13: `robot_main.params.on_connect: {servo: false}`
и оговорки в шапке), новый `robot_v2_manual.yaml` (+154: камера + хаб + Пульт: Серво ВКЛ/ВЫКЛ, СТОП, Домой, jog 5 мм по X/Y/Z;
`protocol: delta_v2`, `192.168.1.7:502 unit 2`; для sim — порт 5021 через `apps/line_sim`), golden-снимок, тесты
(`test_robot_day_recipes.py` 483 строки). Драйвер и хаб не меняются: сам `on_connect` в main уже реализован
(`driver.py:192 _parse_on_connect`, `:518 _run_on_connect`, умолчание servo=false, R2-S1). Ветка только добавляет явное значение
в боевой рецепт и ручной рецепт. `git cherry`: оба коммита уникальны (не в main). Конфликт возможен по golden-снимку
`hikvision_letter_robot.build.json` — его трогает и `feat/kimi-servo`.

### 7.4 feat/robot-v2-t53b (8 коммитов, последний 2026-10-18) — устарела
`git cherry main`: 6 из 8 коммитов уже в main по patch-id (`-`), уникальны лишь `f7f8ff5b5` (docs: бриф T5.3) и `48215a023`
(T5.3a: потоки драйвера v2 в области плагина через `spawn`, shutdown <= 3 с). По `--stat` ветка правит `Services/device_hub/drivers/robot_driver_v2.py`
как ОДИН файл (+320), а в main это уже пакет `robot_driver_v2/` (рефактор T5.3f), `robot_data.py`, `store.py`, `errors.py` в main есть,
`spawn` в драйвере main есть (`driver.py:22,91`, `ScopeClosedError`, `TEXT_SCOPE_CLOSED`). Вывод: содержимое ветки перекрыто более поздней
историей (T5.3a+b влиты 2026-10-19, `0a4b07af0`); сливать нельзя (конфликт с пакетом), ветка кандидат на удаление. Влияния на дизайн нет.
Вывод проверен по cherry и по наличию символов, не по построчному diff.

## 8. Что я оставил открытым / ненадёжно

- Не запускал ни одного теста: числа — `def test_*`, без параметризации и без учёта skip; реальное число прогонов больше.
- Что залито в контроллер сегодня (v1 `universal3` или `main_actual.lua` — они различаются) — по репозиторию не определить; `robot/main_actual.lua`
  по шапке v1 «ПЯТЬ режимов, 0x1109», расхождение с `cvt_universal_full.lua` не разбирал.
- `Plugins/io/robot_draw`: STATUS.md робота «robot_draw удалён (логика в RobotDriver)», но каталог плагина и тесты (15) в git есть — не выяснено,
  зарегистрирован ли плагин в рецептах; `robot_draw_polyline` в SPI живая (`_DRAW_POLYLINE`).
- Протокол «reconnect с лимитами/backoff» и точные тайминги пульса (период HB в тике хаба, `P_TLM_EVERY`) читал по докстрингам, не по коду `tick:686`.
- Точное число команд v2 в таблице (59 — по `kinds.py` для всех видов robot+vfd, не только v2) не пересчитывал; список `ROBOT_V2_OPS` собран
  по `name=` через awk, `_ABORT/_GET_TELEMETRY/_ENQUEUE_JOB/_RETURN_JOB/_DRAW_POLYLINE` — отдельные константы.
- backend_ctl: `git grep -i robot -- backend_ctl/` нашёл только пробы и тесты, где «robot» — имя sim-процесса; команд драйвера в нём нет.
  Как backend_ctl вызовет `robot_*` — через общий `send_command`/`system_command` в процесс `devices` (по описанию MCP-инструментов; живым
  бэкендом не проверял).
- Ветки: сверялись `git cherry`/`diff --stat`; построчные diff читал только для `spi.py`, `base.py`, `driver.py`, `park.py`, `plugin.py`, рецептов.
  Содержимое тестов и `multiprocess_framework` — только статистика. Ветки активны, срез устареет за часы.
- Ф4: сроки и объём — по плану (PENDING); есть ли у владельца прошивка-черновик вне git (в т. ч. после визита на GATE-1) — неизвестно.
- Gate-1 значения (`P_WS_*`, `P_HAND`, `PMIR_BASE`, `SC_CAP`) «по паспорту модели»: новая прошивка, меняющая эти допущения, меняет YAML и тесты геометрии.
- Вопросы владельцу, пережившие задачу, в `docs/claude/OPEN_QUESTIONS.md` не вносил (отчёт — только исследование).
