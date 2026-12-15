# Services/device_hub — Статус

## Текущее состояние

**Фазы 0-5 DONE** — полный цикл: YAML-протоколы, реестр, DeviceManager,
4 драйвера, always-on процесс `devices`, тонкий robot_io, GUI-вкладки
(Робот/ПЧ/Камеры), миграция с runtime.py, чистка vfd_control/robot_draw.

## F1b (2026-12-09): стоп ПЧ через мост (ADR-DH-018)

- Срок 0,2 с на замок носителя для записи стопа ПЧ на мосте; отказ — `stop_unconfirmed`, не «ок».
- Пока стоп не записан: `run`/`set_freq` отклоняются, `pause_all` даёт `error`, такт дописывает стоп первым.
- `vfd_stop` доходит до драйвера и без связи (`needs_link=False`).
- Тесты: `tests/test_vfd_stop_unconfirmed_acceptance.py` (слепые, 29), `tests/test_vfd_stop_bridge_busy.py` (автор).
- Остаток: пуск, ждущий замок в момент стопа, может записать RUN позже отложенного стопа (закрывают повторы);
  срок самой записи при плохой связи (до ~2 с на кадр); стоп при остановке процесса не шлётся.

## R2-S1d (2026-11-27): СТОП оператора не запирается готовностью (ADR-DH-016)

- `robot_stop` (v2) и `robot_abort` (v1/v2) идут мимо затвора `manager.call` (`needs_link=False`). v2 пишет STOP,
  пока прошивка подтверждена (`firmware_confirmed`) и связь не закрыта намеренно; v1 без связи — прежний отказ.
- Отказ несёт `message` и `error`; без драйвера — «Устройство '<id>' не подключено» (журнал — прежний литерал).
- Повтор записи СТОПа оператора — один и только на мёртвом сокете (`__cause__` — встроенный `ConnectionError`).
- `_connect_locked` и `_link_lost` снимают связь `drop_link` (клиент SDK жив): tick_first — STOP на проводе.
- `stop_unconfirmed` переживает неудачный connect. Повторный `disconnect` после намеренного молчит.
- Тесты: `tests/test_r2s1d_stop_gate_acceptance.py` (слепые, 43), `tests/test_r2s1d_hazards.py` (автор).
- Исключения до R2-S1e/R2-S1f: `pause_all` пропускает неготового; СТОП на потоке приёма команд.

## R2-S1a (2026-11-26): обрыв связи и робот v2

- Принятое до обрыва (операция, программа, поводок jog, задание, возврат, park) по новому соединению не уходит.
- STOP простому роботу пишется, пока клиент проверен, даже без связи. После законченного `disconnect()`
  `request_stop` и повторный `disconnect` молчат.
- Связь, потерянную тиком: STOP не уходит (транспорт закрыт), теперь это видно: «стоп не подтверждён роботом».
- `ExchangeLogTransport.transaction` принимает `expected_session`.
- Упавшая запись STOP в обычном `disconnect()` повторяется один раз; обе упали — «стоп не подтверждён роботом».

## Компоненты

| Компонент | Статус | Тесты |
|-----------|--------|-------|
| DeviceEntry | done | test_entry.py |
| RegistryStore | done | test_store.py |
| build_transport | done | test_transports.py |
| DeviceManager | done | test_manager.py |
| RobotDriver | done | test_robot_driver.py |
| VfdDriver | done | test_vfd_driver.py |
| HikvisionDriver | done (lazy SDK) | test_device_hub_plugin (enum/release) |
| GenericModbusDriver | done | test_generic_modbus.py |
| RobotDriverV2 (пакет `drivers/robot_driver_v2/`) | done (T5.3f; стенд `harness_smoke` 3 passed ×3, 2026-10-20) | test_robot_driver_v2.py, test_robot_v2_state_acceptance.py, test_no_private_driver_state.py |
| SPI драйвера (`spi.py`, `OpSpec`, команды из описаний) | done (SPI a–g, 2026-10-26; стенд не гонялся) | test_spi_contract.py, test_spi_acceptance.py, test_op_commands.py, test_spi_commands_acceptance.py |
| Пауза драйверов (`pause_action`, `PAUSE_OPS`, `DeviceManager.pause_all`, `conn_cb`) | done (2.2a2 S4a, ADR-DH-015; на железе время ответа stop v2/v1/ПЧ не измерено) | test_pause_all.py, test_pause_all_acceptance.py |
| Серво и запуск (2.15, ADR-DH-020) | Пройдено на симуляторе. Аппаратная приёмка открыта. | test_run_start_action.py, test_readiness_run_start_action.py, test_resume_run_start.py, test_start_action_pm.py, test_launch_run_start_autostart.py |
| Смена в паузе и холодная сверка (F7a) | C-136 и C-180 проверены на симуляторе. Внешний допуск горячей смены открыт. | test_recipe_foundation_pm.py, test_device_change_pm.py, test_device_change_crash_pm.py, test_registry_driver_consistency.py |
| DeviceHubPlugin | done | test_device_hub_plugin.py |
| DeviceHubClient | done | test_client.py |

## ADR

- ADR-DH-001: Один мастер — процесс devices
- ADR-DH-002: Bridge-транспорт шарит Lock носителя
- ADR-DH-003: YAML-протокол → RegisterMap + meta
- ADR-DH-004: Удаление носителя — блокировка, НЕ каскад
- ADR-DH-005: YAML-протокол закреплено (parity-инвариант)
- ADR-DH-006: supervisor connect последовательно (known limitation)
- ADR-DH-008: чтение реестра и драйверов только через snapshot-API
- ADR-DH-009: потоки робота — у области плагина; стоп процесса один раз, параллельно, под одним сроком
- ADR-DH-010: одно состояние RobotDriverV2 под одним замком; драйвер — пакет
- ADR-DH-011: `connect` и `request_stop` драйвера робота v2 линеаризуются переходами `RobotState`
- ADR-DH-012: явный SPI драйвера и команды хаба из описаний операций

## T5.3f — итог

Драйвер робота v2: файл 2037 строк -> пакет из 12 файлов; 30 полей и 53 секции `_flags_lock` -> `RobotState`
(27 полей, 49 секций одного замка; после T5.3g — 31 поле: 27 + 4 `_JogRun`, 55 секций); тестовые обращения к полям состояния 31 -> 0, швы — белый список 112 (сторож
`test_no_private_driver_state.py`). Поведение не менялось — по наборам, матрице инъекций и стенду `harness_smoke` 3×3. Детали и коммиты — `plans/robot-protocol-v2/tasks/T5.3f.result.md`.

**T5.3g:** окна W1, W1′, W2, W4 и WW (`request_stop` посреди `connect`) закрыты переходами `RobotState` (ADR-DH-011).

## R2-S1 — привод включает только оператор (ADR-DH-017)

`on_connect.servo` по умолчанию `false`; защёлка после нового подключения и «серво ВЫКЛ»; отложенное «ВЫКЛ» занятому
роботу; тик не подключает после «Отключить» (C-38); park под защёлкой не движется. Тесты:
`test_r2s1_servo_intent_acceptance.py` (приёмка), `test_r2s1_hazards.py` (гонки),
`Plugins/hub/device_hub/tests/test_r2s1_plugin_default.py` (умолчание через плагин). Ревью стадии 5, находки 2–5,
исправлены; находка 1 (обрыв не виден на настоящем `ModbusDevice`) — отдельная задача в `Services/modbus`, до неё
защёлка после обрыва посреди запроса не гарантирована. Задача —
`plans/robot-protocol-v2/tasks/R2-S1.md`.

**Открыто:** на роботе и стенде не проверено; перезапуск программы контроллера без обрыва TCP защёлку не ставит;
`jog_step`, прошедший проверки до защёлки, может уйти роботу после неё.

## SPI хаба — итог (ADR-DH-012)

Контракт драйвера — `Protocol` и умолчания базы вместо `getattr` / `hasattr`; 59 операций в каталогах `OpSpec`, из них
генерируются команды `robot_*` / `vfd_*` (72 имени не менялись); исполнитель `device_io` (4/64) объявлен в топологии
(`base.yaml`, C-47 исправлен в framework); `drv._client` в тестах хаба вне v1/ПЧ/сторожа 43 -> 0; затвор переподключения
в базе. Команды и фабрики — из таблицы видов `kinds.py` по `OP_SPECS` драйверов (SPI.h); подкласс плагина со своим
`device_kinds` получает команды сам, опции драйверов — по виду и по `(вид, протокол)` (SPI.h2). Подзадачи и коммиты — `plans/robot-protocol-v2/tasks/SPI.md`, отступления — `SPI.deviations.md`.

**Открыто:**
- **Условие слияния (входит в задачу, SPI c2):** регенерация `docs/contracts/CAPABILITIES.yaml` / `.md`
  (`python -m backend_ctl.dump_capabilities`, headless-бэкенд, окно `heavy`): до неё `backend_ctl/tests/test_capabilities.py::test_dump_matches_committed` красный.
- Значения `device_io` 4/64 — умолчания `ExecutorSpec`, не замер; стенд для SPI не гонялся.
- Длинные синхронные операции (`toolchange` v1, `stop` v2 до 0,8 с) задерживают поток роутера (вне SPI).

## T5.4 — калибровка робота v2

Команды `robot_calib_belt` / `robot_calib_frame` / `robot_calib_tools` (77 команд хаба, в каталогах 59); расчёт в пакете
`Services/robot_comm/calibration` (`belt_from_marks`, `fit_frame`, `check_tool_points`). Приёмка: A1–A9
(`Services/robot_comm/tests/test_t54_calibration_acceptance.py`), B1–B9
(`Plugins/hub/device_hub/tests/test_t54_calib_commands_acceptance.py`), C1–C3
(`Plugins/calibration/camera_robot/tests/test_v2_driver_contract.py`).

**Открыто:**
- `P_BELT_FACTOR` допускает до 65535 (`delta_v2.yaml:636`), а слово протокола знаковое (±32767): sim принимает 40000
  без отказа (читано по `sim_core_v2.py:1523`, не запускалось); поведение на железе не проверено до GATE-0.
  `param_bounds` оставлены по умолчанию (вопрос В8).

## T5.5 — рисунок на v2

- `draw_polyline` на v2 — программой (генератор `draw`, путь `program_run`); робот v2 принимает подачу CVT и рисунок.
  Влито слиянием ветки `feat/robot-v2-t55` (T5.5a).
- Открыто: `robot_draw_abort` на v2 — «неизвестная операция» (О2; остановка — `robot_program_abort` / `robot_abort`);
  очередь рисунков на v2 нет (второй рисунок во время первого теряется, `jobs_dropped`); REVIEW-5 после T5.4 (стенд).
