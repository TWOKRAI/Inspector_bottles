# Task F1b: стоп ПЧ на мосте — срок на замок, честное «стоп не подтверждён», отложенная запись

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** меняется публичный контракт `RegisterTransport.transaction` (новый аргумент) — нужен контрактный тест
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F1a, F1s, F1t уже в `feat/kimi-servo` (`ea5c7a2ce`); RIO1 там нет. ДО журнала 4.1. Дефект C-138, путь 3
- **Редакция 2** (2026-12-08): переписано по стадии 0 (`../reports/F1b.stage0.md`) и ответам владельца 2026-12-08
- **Редакция 3** (2026-12-08): правки круга 2 стадии 0 внесены лидом; третьего круга нет (лимит 2 итерации)

TASK: F1b — стоп ленты через мост не ждёт чужой обмен носителя дольше 0,2 с и не врёт об успехе     PLAN: ../plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(слепой, до кода) -> you(REDS, hazard, GREEN, break-injection) -> reviewer(concurrency)

## Решения владельца (2026-12-08, не пересматривать)

1. Стоп пытались записать и не смогли -> он не подтверждён, пауза не подтверждается. ПЧ, отключённый ещё до «Стоп»,
   ведёт себя как сегодня.
2. Пока стоп не записан, «Пуск» и смена частоты отклоняются.
3. Видно во вкладке ПЧ, в причине паузы и строкой лога. Пульт — не в этой задаче.
4. Робот v1 в режиме рисования (`ok` + `deferred`) — не менять.
5. Связь с мостом пропала ЕЩЁ ДО «Стоп» (идёт переподключение) -> пауза не подтверждается, стоп дописывается после
   возврата связи, пуск до этого отклоняется. Уточняет п.1: «отключённый» — это отключённый намеренно.
6. Явное отключение ПЧ снимает незаписанный стоп, с предупреждением в логе. («Подключить»/«Отключить» затвором
   паузы не проверяются.)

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
    `expected_session`, `exchange_log.py:446`). `VfdClient.stop(lock_timeout_s: float | None = None)` — то же правило; тот же аргумент в объявлении
    `Services/vfd_comm/interfaces.py:27`.
Д3. `VfdDriver`: срок `0.2` только когда `entry.transport["type"] == "bridge"`; у `tcp`/`rtu` вызов `stop()` без
    аргумента (у прямого ПЧ свой замок, носитель его не занимает).
Д4. Стоп подтверждён только если запись вернула истину и не бросила. Если клиент есть, запись пытаются ВСЕГДА,
    `is_connected` заранее не проверяется (`test_r2s1a_link_drop_acceptance.py:532`, A14: после обрыва стоп через мост
    пишет два кадра и отвечает `ok`). Иначе ответ
    `{"status": "error", "code": "stop_unconfirmed", "message": T, "error": T}`, где T:
    - `ModbusBusyError`: `ПЧ <id>: стоп не подтверждён — мост занят`
    - любое другое исключение или ложь: `ПЧ <id>: стоп не подтверждён — запись не прошла`
    - только когда клиента нет: `ПЧ <id>: стоп не подтверждён — нет связи с мостом`
    Успех — прежний ответ, включая ветку DRAW.
Д5. Вместе с отказом ставятся «стоп ждёт записи», `stop_unconfirmed = True`, `stop_unconfirmed_text = T`. Исключение:
    `desired_connected is False` (прибор отключил оператор или попытки исчерпаны до стопа) -> ответ из Д4, но НЕ ставится
    ничего из трёх (ни «стоп ждёт записи», ни `stop_unconfirmed`, ни `stop_unconfirmed_text`).
Д6. `OpSpec` `stop` ПЧ получает `needs_link=False`: стоп доходит до драйвера и без связи.
Д7. В `BaseDeviceDriver` — атрибут класса `stop_write_pending: bool = False` (правило модуля `base.py:60-61`, не
    `property`); свойство только в `VfdDriver`, отдаёт «стоп ждёт записи». В `Protocol` не добавлять
    (`test_protocol_member_list`). В `DeviceManager._pause_pick` читать как
    `getattr(driver, "stop_write_pending", False) is True` (образец `manager.py:963`): прибор неподключён И флаг ->
    `{"status": "error", "op": "stop", "message": <stop_unconfirmed_text>}` вместо `skipped`. Эта проверка раньше
    `skip` («уже остановлен»). Без флага — как сегодня.
Д8. Такт: САМЫМ ПЕРВЫМ, раньше выходов «poll выключен», «носитель занят» и троттлинга: стоп ждёт записи и клиент
    подключён -> одна запись стопа тем же путём (на мосте с тем же сроком), такт возвращает `None`. Это сознательное
    исключение из «приоритет у робота». Удача — снять всё из Д5 и лог `ПЧ <id>: отложенный стоп записан`. Неудача —
    флаг остаётся, такт не бросает. Без связи такт переподключается как сегодня; пишет следующим тактом.
Д9. Любая удачная запись стопа снимает всё из Д5: прямой `stop`, повторный `pause()`, такт, `reset_fault` (он пишет
    RUN=0). Флаг переживает `set_degraded` и переподключение. Явный `VfdDriver.disconnect()` (кнопка, остановка хаба,
    удаление записи; переподключение его не зовёт) снимает всё из Д5 и, если стоп ждал записи, пишет WARNING
    `ПЧ <id>: незаписанный стоп снят отключением ПЧ`. Теряется также с самим драйвером.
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
    Под замком транспорта флаг НЕ проверять. Это доказывается сторожем
    `test_run_in_flight_then_stop_last_write_is_stop`; красный после Д1-Д12 — стоп, лиду.
Д14. (решение 5) В `BaseDeviceDriver` атрибут класса `stop_without_link: bool = False`; в `VfdDriver` свойство:
    транспорт `bridge` И `desired_connected`. Читать только как
    `getattr(driver, "stop_without_link", False) is True`. `_pause_pick`: драйвер есть, не подключён, флаг и
    действие паузы — `stop` -> отбор как у подключённого, НЕ `skipped` (эта ветка раньше ветки Д7). `_pause_one`:
    для такого прибора и `op == "stop"` зовёт `driver.call`, а не `manager.call` (тот отказывает неподключённому;
    это же закрывает обрыв между отбором и вызовом). Дальше по Д4/Д5; `message` результата паузы содержит T.
    Прибор, ни разу не подключённый с запуска, и ПЧ после исчерпания попыток имеют `desired_connected = False` ->
    как сегодня. Прямой `tcp`/`rtu` — как сегодня.
    Находки слепого тестера (2026-12-08), так и задумано:
    - плагин ставит `desired_connected = False` РАНЬШЕ `disconnect()` (`plugin.py:861-864`), `VfdDriver.disconnect()`
      сам намерение не меняет; тест явного отключения повторяет этот порядок;
    - `disconnect_pending` у ПЧ всегда `False` (`request_disconnect` не переопределён), поэтому его в условии нет;
    - рецепты букв: `max_reconnect_attempts: 0`, решение 5 действует всё время без связи; где лимит по умолчанию (3,
      шаг 3 с), примерно через 6 с `desired_connected` падает и неписаный ещё стоп паузой не требуется (стоп, уже
      ждущий записи, держит Д7 до «Подключить» или «Отключить»);
    - отключение НОСИТЕЛЯ оператором ПЧ не отключает: пауза `error`, выход — подключить носитель или отключить ПЧ.

## FILES (complete list — nothing else; need another file -> stop and ask the lead)

1. `Services/modbus/core/device.py`, `sdk/errors.py`, `interfaces.py`, экспорт в `__init__.py` пакета
2. `Services/modbus/tests/test_transaction_lock_timeout.py` — новый, контракт Д1
3. `Services/vfd_comm/core/client.py`, `interfaces.py` (и тесты пакета)
4. `Services/robot_comm/core/client.py`, `interfaces.py`, `testing/fake_transport.py`
5. `Services/device_hub/drivers/exchange_log.py`, `vfd_driver.py`, `base.py` (только атрибуты Д7, Д14)
6. `Services/device_hub/manager.py` (только Д7, Д14), `spi.py` (Д6, Д12)
7. `Services/device_hub/tests/test_vfd_stop_bridge_busy.py` — новый
8. `Services/device_hub/tests/test_vfd_draw_lock_hazards.py`, `test_vfd_draw_lock_acceptance.py` (двойник `:40`),
   `test_vfd_driver_reconnect.py` (двойник `:30`) — ТОЛЬКО сигнатура `transaction` двойника принимает новый аргумент.
   Первый из двух последних — слепая приёмка C-125: лид разрешает только эту правку, ассерты не трогать
9. `Services/device_hub/tests/test_spi_contract.py` — литерал про `needs_link` стопа ПЧ
10. `Services/device_hub/tests/test_no_private_driver_state.py` — `_SCANNED_FILES` 98 -> 100 (файл исполнителя и файл
    слепой приёмки `test_vfd_stop_unconfirmed_acceptance.py`)
11. `Plugins/hub/device_hub/tests/test_stop_not_blocked.py` — REDS 10, 11 и сторож Д13
12. README, STATUS, DECISIONS `Services/device_hub`; README, DECISIONS `Services/modbus` и `Services/vfd_comm`

## REDS (predicted red tests)

Замок держать НАСТОЯЩИМ `ModbusDevice` с фейковым SDK-клиентом, чьё чтение спит 3,0 с (для v2 — через настоящий
`ExchangeLogTransport`). Двойник транспорта со своим замком запрещён. Драйвер — настоящий `VfdDriver`.
До стопа выставить `driver.desired_connected = True` (по умолчанию `False`, в жизни ставит супервизор,
`plugin.py:840`). `manager.connect` моста требует подключённого носителя в реестре.

1. `test_vfd_stop_bridge_busy.py::test_stop_answers_fast_unconfirmed` — ответ < 0,5 с, literal Д4 «мост занят»
2. `::test_tick_writes_pending_stop_with_poll_off_and_carrier_busy` — после освобождения первая запись ПЧ — стоп
3. `::test_run_and_set_freq_refused_while_pending` — literal Д11, записей нет
4. `::test_direct_stop_and_reset_fault_clear_pending`
5. `::test_pause_all_reports_error_while_pending_and_link_down`
6. `::test_newer_request_wins_over_older_write_outcome` — обе стороны Д10. Только здесь разрешён двойник с воротами
   на событиях БЕЗ своего замка: на настоящем `ModbusDevice` новый стоп не обгонит старый под тем же замком
7. `::test_not_desired_stop_is_unconfirmed_but_pause_skips` — `desired_connected = False`, `vfd_stop` не прошёл:
   ответ `stop_unconfirmed`, `pause_all` даёт `skipped`
8. `::test_unconfirmed_text_write_failed_and_no_client` — literal Д4 «запись не прошла» и «нет связи с мостом»
9. `Services/modbus/tests/test_transaction_lock_timeout.py::test_busy_raises_without_side_effects`
10. `test_stop_not_blocked.py::test_vfd_stop_via_busy_bridge`
11. `::test_vfd_stop_reaches_driver_when_bridge_link_down` — через хаб: `code: stop_unconfirmed`, не «не подключено»
12. `test_vfd_stop_bridge_busy.py::test_pause_attempts_stop_when_link_lost_before` — связь пропала, стоп ещё не
    пытались: `pause_all` даёт `error`; после возврата носителя такт пишет стоп, до того `run` отклонён. Носитель
    отключён через менеджер (клиента нет) — текст «нет связи с мостом»; обрыв на проводе (клиент есть, Д4) — «запись
    не прошла»
13. `::test_explicit_disconnect_drops_pending_stop` — literal WARNING из Д9, `pause_all` даёт `skipped`

Сторожа, не RED (зелёные и до кода): прямой ПЧ (`tcp`) отвечает на стоп и зовёт транспорт без нового аргумента;
ПЧ, отключённый оператором до «Стоп», и ПЧ, ни разу не подключённый, в `pause_all` дают `skipped`; `::test_run_in_flight_then_stop_last_write_is_stop`
(Д13).

## ACCEPTANCE (для слепого тестера)

Транспорт носителя держит замок 3,0 с -> `vfd_stop` отвечает < 0,5 с с `code: stop_unconfirmed`; `pause_all` по этому
прибору даёт `status: error`; пауза не подтверждена, пока стоп не записан тактом или повторным `pause()`; после записи
`vfd_run` принят. Связь с мостом пропала (до или после первой попытки) у ПЧ, который хотели подключённым, ->
`pause_all` `error`; стоп дописывается сам после возврата связи. Явное отключение ПЧ снимает незаписанный стоп с
WARNING. ПЧ, отключённый оператором до «Стоп», -> `pause_all` `skipped/not_connected`, как сегодня.

## Инъекции (прогнозы лид фиксирует коммитом до прогона)

Убрать срок замка; не ставить флаг; не отказывать `run`; не снимать флаг после записи; не писать в такте раньше выхода
«poll выключен»; не смотреть на `stop_write_pending` в `_pause_pick`; убрать номер запроса (Д10); убрать Д6; убрать исключение `desired_connected` из Д5; убрать Д14; не снимать флаг в `disconnect`.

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
