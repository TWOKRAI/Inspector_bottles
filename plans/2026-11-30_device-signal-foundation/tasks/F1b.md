# Task F1b: стоп ПЧ на мосте — срок на замок, честное «стоп не подтверждён», отложенная запись

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** меняется публичный контракт `RegisterTransport.transaction` (новый аргумент) — нужен контрактный тест
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F1a, F1s, F1t уже в `feat/kimi-servo` (`ea5c7a2ce`); RIO1 там нет. ДО журнала 4.1. Дефект C-138, путь 3
- **Редакция 2** (2026-12-08): переписано по стадии 0 (`../reports/F1b.stage0.md`) и ответам владельца 2026-12-08

TASK: F1b — стоп ленты через мост не ждёт чужой обмен носителя дольше 0,2 с и не врёт об успехе     PLAN: ../plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(слепой, до кода) -> you(REDS, hazard, GREEN, break-injection) -> reviewer(concurrency)

## Решения владельца (2026-12-08, не пересматривать)

1. Стоп пытались записать и не смогли -> он не подтверждён, пауза не подтверждается. ПЧ, отключённый ещё до «Стоп»,
   ведёт себя как сегодня.
2. Пока стоп не записан, «Пуск» и смена частоты отклоняются.
3. Видно во вкладке ПЧ, в причине паузы и строкой лога. Пульт — не в этой задаче.
4. Робот v1 в режиме рисования (`ok` + `deferred`) — не менять.

## Что известно из кода (проверено на `ea5c7a2ce`)

- Замок один: `ModbusDevice._lock` (`RLock`, `Services/modbus/core/device.py:61`), `transaction` берёт его на всю серию
  (`:211`). `VfdDriver` видит не его, а `RobotClient` (v1) или `ExchangeLogTransport` (v2).
- `VfdDriver._op_stop` не смотрит на результат записи (`vfd_driver.py:254`).
- `pause_all` пропускает неподключённый прибор (`manager.py:381-382`).
- `tick` до любой записи выходит по: нет связи, `poll_interval_s <= 0` (умолчание), носитель занят, троттлинг.
- `stop` ПЧ — `immediate`, `preempts` (`spi.py:515`): при занятом ключе движок команд повторяет стоп после занявшей его
  команды (`command_manager.py:653-654`).

## DESIGN (decided by the lead — you type it, you do not derive it)

Д1. `ModbusDevice.transaction(ops, *, expected_session=None, lock_timeout_s: float | None = None)`. `None` — как сейчас.
    Иначе `self._lock.acquire(timeout=lock_timeout_s)`; не взят -> `ModbusBusyError(ModbusDriverError)` ДО первого
    кадра: `_fail`, счётчики, `session`, `on_error` не тронуты. Взятый замок отпускается в `finally`.
Д2. Аргумент проходит насквозь: `RegisterTransport` / протоколы `robot_comm`, `RobotClient.transaction`,
    `ExchangeLogTransport.transaction`, `FakeTransport`. Во всех обёртках передаётся вниз ТОЛЬКО когда задан (образец —
    `expected_session`, `exchange_log.py:446`). `VfdClient.stop(lock_timeout_s: float | None = None)` — то же правило.
Д3. `VfdDriver`: срок `0.2` только когда `entry.transport["type"] == "bridge"`; у `tcp`/`rtu` вызов `stop()` без
    аргумента (у прямого ПЧ свой замок, носитель его не занимает).
Д4. Стоп подтверждён только если запись вернула истину и не бросила. Иначе ответ
    `{"status": "error", "code": "stop_unconfirmed", "message": T, "error": T}`, где T:
    - замок не взят: `ПЧ <id>: стоп не подтверждён — мост занят`
    - запись бросила другое или вернула ложь: `ПЧ <id>: стоп не подтверждён — запись не прошла`
    - клиента нет или связи нет: `ПЧ <id>: стоп не подтверждён — нет связи с мостом`
    Успех — прежний ответ, включая ветку DRAW.
Д5. Вместе с отказом ставятся «стоп ждёт записи», `stop_unconfirmed = True`, `stop_unconfirmed_text = T`. Исключение:
    `desired_connected is False` (прибор отключил оператор или попытки исчерпаны до стопа) -> ответ из Д4, но «стоп ждёт
    записи» НЕ ставится.
Д6. `OpSpec` `stop` ПЧ получает `needs_link=False`: стоп доходит до драйвера и без связи.
Д7. `BaseDeviceDriver.stop_write_pending` (свойство, `False`); `VfdDriver` отдаёт «стоп ждёт записи». В
    `DeviceManager._pause_pick`: прибор неподключён И `stop_write_pending` ->
    `{"status": "error", "op": "stop", "message": <stop_unconfirmed_text>}` вместо `skipped`. Эта проверка раньше
    `skip` («уже остановлен»). Без флага — как сегодня.
Д8. Такт: САМЫМ ПЕРВЫМ, раньше выходов «poll выключен», «носитель занят» и троттлинга: стоп ждёт записи и клиент
    подключён -> одна запись стопа тем же путём (на мосте с тем же сроком), такт возвращает `None`. Это сознательное
    исключение из «приоритет у робота». Удача — снять всё из Д5 и лог `ПЧ <id>: отложенный стоп записан`. Неудача —
    флаг остаётся, такт не бросает. Без связи такт переподключается как сегодня; пишет следующим тактом.
Д9. Любая удачная запись стопа снимает всё из Д5: прямой `stop`, повторный `pause()`, такт, `reset_fault` (он пишет
    RUN=0). Флаг переживает `set_degraded`, `disconnect`, переподключение; теряется с самим драйвером.
Д10. Потоки (приём, пауза, такт, `device_io`): замок состояния и номер запроса. Замок НЕ держится во время обмена.
    Прямой `stop` берёт новый номер; такт и `reset_fault` читают текущий. По итогу записи состояние меняет только тот,
    чей номер всё ещё последний: старый успех не снимает флаг нового запроса, старый отказ не ставит флаг после нового
    успеха.
Д11. Пока стоп ждёт записи, `run` и `set_freq` отвечают раньше проверки DRAW:
    `{"status": "error", "code": "stop_unconfirmed", "message": "ПЧ <id>: стоп не подтверждён — пуск отклонён",
    "error": <тот же>}`; в ПЧ ничего не пишется, `tx_ok`, `tx_err`, память частоты не меняются.
Д12. Код `stop_unconfirmed` объявить в `spi.py` отдельной константой для приборных кодов, НЕ в `SAFE_STOP_CODES`.
Д13. Пуск, уже идущий в момент стопа (проверку флага прошёл, ждёт замок), может записать RUN позже отложенного стопа.
    Закрывают это существующие повторы: F1k/F1c повторяет `vfd_stop` после занявшей ключ команды, `pause()` повторяется.
    Под замком транспорта флаг НЕ проверять. Это доказывается тестом (REDS 10); красный после Д1-Д12 — стоп, лиду.

## FILES (complete list — nothing else; need another file -> stop and ask the lead)

1. `Services/modbus/core/device.py`, `sdk/errors.py`, `interfaces.py`, экспорт в `__init__.py` пакета
2. `Services/modbus/tests/test_transaction_lock_timeout.py` — новый, контракт Д1
3. `Services/vfd_comm/core/client.py` (и его тесты)
4. `Services/robot_comm/core/client.py`, `interfaces.py`, `testing/fake_transport.py`
5. `Services/device_hub/drivers/exchange_log.py`, `vfd_driver.py`, `base.py` (только свойство Д7)
6. `Services/device_hub/manager.py` (только Д7), `spi.py` (Д6, Д12)
7. `Services/device_hub/tests/test_vfd_stop_bridge_busy.py` — новый
8. `Services/device_hub/tests/test_vfd_draw_lock_hazards.py` — двойник транспорта принимает новый аргумент
9. `Services/device_hub/tests/test_spi_contract.py` — литерал про `needs_link` стопа ПЧ
10. `Services/device_hub/tests/test_no_private_driver_state.py` — `_SCANNED_FILES` 98 -> 100 (файл исполнителя и файл
    слепой приёмки `test_vfd_stop_unconfirmed_acceptance.py`)
11. `Plugins/hub/device_hub/tests/test_stop_not_blocked.py` — REDS 9, 10
12. README, STATUS, DECISIONS `Services/device_hub`; README, DECISIONS `Services/modbus` и `Services/vfd_comm`

## REDS (predicted red tests)

Замок держать НАСТОЯЩИМ `ModbusDevice` с фейковым SDK-клиентом, чьё чтение спит 3,0 с (для v2 — через настоящий
`ExchangeLogTransport`). Двойник транспорта со своим замком запрещён. Драйвер — настоящий `VfdDriver`.

1. `test_vfd_stop_bridge_busy.py::test_stop_answers_fast_unconfirmed` — ответ < 0,5 с, literal Д4 «мост занят»
2. `::test_tick_writes_pending_stop_with_poll_off_and_carrier_busy` — после освобождения первая запись ПЧ — стоп
3. `::test_run_and_set_freq_refused_while_pending` — literal Д11, записей нет
4. `::test_direct_stop_and_reset_fault_clear_pending`
5. `::test_pause_all_reports_error_while_pending_and_link_down`
6. `::test_operator_disconnected_vfd_stays_skipped`
7. `::test_newer_request_wins_over_older_write_outcome` — обе стороны Д10
8. `Services/modbus/tests/test_transaction_lock_timeout.py::test_busy_raises_without_side_effects`
9. `test_stop_not_blocked.py::test_vfd_stop_via_busy_bridge`
10. `::test_run_in_flight_then_stop_last_write_is_stop`

Контроль, не RED (зелёный и до кода): прямой ПЧ (`tcp`) отвечает на стоп и зовёт транспорт без нового аргумента.

## ACCEPTANCE (для слепого тестера)

Транспорт носителя держит замок 3,0 с -> `vfd_stop` отвечает < 0,5 с с `code: stop_unconfirmed`; `pause_all` по этому
прибору даёт `status: error`; пауза не подтверждена, пока стоп не записан тактом или повторным `pause()`; после записи
`vfd_run` принят. Связь с мостом пропала после неудачной попытки -> `pause_all` по-прежнему `error`. ПЧ, отключённый
оператором до «Стоп», -> `pause_all` `skipped/not_connected`, как сегодня.

## Инъекции (прогнозы лид фиксирует коммитом до прогона)

Убрать срок замка; не ставить флаг; не отказывать `run`; не снимать флаг после записи; не писать в такте раньше выхода
«poll выключен»; не смотреть на `stop_write_pending` в `_pause_pick`; убрать номер запроса (Д10); убрать Д6.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light|medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short <файлы>`.
Радиус: новые файлы, `test_vfd_driver*.py`, `test_vfd_draw_lock_*.py`, `test_pause_all*.py`,
`test_no_private_driver_state.py`, `test_spi_contract.py`, тесты журнала обмена, `Services/modbus/tests`,
`Services/vfd_comm/tests`, `Plugins/hub/device_hub/tests`.

REPORT: `docs/reports/kimi-2026-12-04/servo/F1b-final.md` — что сделано, прогоны числами, прогноз/наблюдение по
инъекциям, «Что осталось открытым».

OUT OF SCOPE: прошивка; аппаратный стоп; C-129; пульт (кнопка «Лента стоп» ответа не ждёт); выключение процесса стоп
ПЧ не шлёт (`manager.py:686`), незаписанный стоп теряется; `device_safe_stop_all` по ПЧ даёт `skipped/no_safe_stop`;
прямой `tcp`/`rtu` по-прежнему может блокировать; DRAW; срок самой записи при плохой связи (до ~2 с на кадр).

TRAPS: лежит мост — ПЧ с ПК не остановить, ответ обязан это сказать; «записан» значит записан в регистры робота, а не
лента стоит (обслуживает ли прошивка v2 mailbox ПЧ — не проверено); замок не FIFO — «первым» значит первой записью ПЧ.
Любой другой покрасневший литерал чужого теста — стоп, лиду.

HANDOFF IN: none
