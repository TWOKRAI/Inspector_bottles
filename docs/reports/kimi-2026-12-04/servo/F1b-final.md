# F1b — итог исполнителя (developer, второй исполнитель)

Дерево `.claude/worktrees/f1b-dev`, ветка `feat/f1b-impl`, база `378513eac`. Не коммитил; всё в индексе, сообщение коммита —
`F1b-commit-msg.txt`.

## Что сделано

- Д1-Д2: `ModbusDevice.transaction(lock_timeout_s)`; `ModbusBusyError` (экспорт в `sdk` и `Services.modbus`);
  аргумент проходит через `RegisterTransport`, `RobotClient`, протоколы `robot_comm`, `FakeTransport`,
  `ExchangeLogTransport`, `VfdClient.stop` (вниз только когда задан).
- Д3-Д5, Д8-Д11 в `VfdDriver`: срок 0,2 с на мосте, тексты T, состояние «стоп ждёт записи», отказ `run`/`set_freq` раньше DRAW,
  такт первым дописывает стоп, замок состояния и номер запроса, WARNING при явном `disconnect`.
- Д6, Д12: `needs_link=False` у `vfd_stop`; `STOP_UNCONFIRMED_CODE` в `spi.py` (не в `SAFE_STOP_CODES`).
- Д7, Д14: атрибуты класса в `BaseDeviceDriver`; `_pause_pick` / `_pause_one` в `manager.py`.
- Двойники `transaction` в трёх тестах — только сигнатура; `_SCANNED_FILES` 98 -> 100; литерал `no_link` += `vfd_stop`.
- README/STATUS/DECISIONS: `device_hub` (ADR-DH-018), `modbus` (ADR-MB-004), `vfd_comm` (ADR-VC-005).

## Прогоны (`machine_gate.sh`, PYTHONPATH=дерево; путь импорта: `...\.claude\worktrees\f1b-dev\multiprocess_framework\__init__.py`)

- Слепой файл `test_vfd_stop_unconfirmed_acceptance.py`: 29 passed.
- Мои: `test_vfd_stop_bridge_busy.py` 15 passed; `test_transaction_lock_timeout.py` 4 passed;
  `test_stop_not_blocked.py` 16 passed (3 новых).
- Радиус device_hub (слепой, мой, test_vfd_driver*, test_vfd_draw_lock_*, test_pause_all*, test_no_private_driver_state,
  test_spi_contract, журнал обмена): 325 passed и один красный `test_no_duck_typing_on_drivers` (мой первый вариант с `getattr`, см. ниже); после правки
  тот же файл и соседние (`test_spi_contract`, `test_pause_all*`, слепой, мой) — 147 passed.
- `Services/modbus/tests`: 221 passed. `Services/vfd_comm/tests`: 53 passed.
- `Services/robot_comm/tests` целиком: gate вернул 75 (NO WINDOW) — не запускал. Вместо него `test_client.py`,
  `test_client_v2.py`, `test_client_v2_acceptance.py`, `test_belt_drive.py`: 208 passed.
- `Plugins/hub/device_hub/tests` целиком: 741 passed (6 мин 11 с).
- `ruff check -q Services Plugins/.../test_stop_not_blocked.py`: чисто. `ruff format --check`: мои файлы чисты; 3 чужих
  файла `robot_comm/tests` форматом не тронуты (были до меня).

## Что я истолковал, а не выполнил

- Д7/Д14: в задании «читать через `getattr(driver, ...) is True`», но чужой сторож `test_no_duck_typing_on_drivers` запрещает
  `getattr` к драйверу в `manager.py`. Читаю `driver.stop_write_pending is True` (образец `disconnect_pending is True`);
  атрибуты есть в базе. Драйвер-двойник вне `BaseDeviceDriver` без этих имён дал бы `AttributeError` в паузе — в радиусе таких нет.
- Сначала написал код `modbus` и `device_hub`, потом свои тесты: красных прогонов своих тестов до кода нет. Покрытие красного
  дают слепой файл (до кода был красный) и REDS из задания; «красный по ожидаемой причине» для моих тестов не показан.
- Свои REDS 1-5, 7, 8, 12, 13 используют стенд слепого файла (`_rig`, `_timed`, `_Sdk` импортируются из него), поэтому
  перекрываются с его проверками; своё — литералы, `stats`, REDS 6 на двойнике и сторож Д13.
- Сторож «отключён оператором» и «ни разу не подключён» — в слепом файле (`test_guard_*`); отдельных копий не писал.
- `Plugin` не правил: ПЧ с незаписанным стопом попадает в health при остановке процесса (`_report_unconfirmed_stops`) — это
  правда о состоянии.

## Что осталось открытым / ненадёжно

- Д13 держится на повторе стопа движком команд: сторож зелёный, но это одна гонка на одном запуске; на железе не проверялось.
- Состояние стопа — одно общее для прямого стопа, такта и `reset_fault`; неудача такта текст причины не обновляет.
- `_stop_pending` читается свойствами без замка (простое чтение bool); решение принято сознательно, на CPython безопасно.
- «Записан» значит записан в регистры робота, а не «лента стоит»; обслуживает ли прошивка v2 mailbox ПЧ — не проверено.
- Рабочие копии файлов были CRLF; мои правки записаны с LF (git нормализует, `git diff` показывает только строки правок).
- `Services/robot_comm/tests` целиком не прогнан (gate 75): прогнаны только четыре файла клиента, 208 passed.

- Ревью волны Opus (2026-12-09), находка 2, решение владельца «принять остаток»: `safe_stop_all` шага «Стоп» отвечает `ok`, пока стоп ПЧ не записан (`skipped/no_safe_stop` у ПЧ, как до F1b); честность дают пауза, `vfd_stop` и health. Записано в ADR-DH-018.
