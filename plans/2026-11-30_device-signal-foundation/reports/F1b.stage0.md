# F1b, стадия 0 (2026-12-08): CHANGES REQUESTED

`reviewer` (Sonnet), код — `feat/kimi-servo` `ea5c7a2ce`. Проба: настоящие `pause_all` и `ModbusDevice`, фейковый
SDK-клиент (полный путь хаба с оркестратором не прогонялся).

## Что показала проба

- P1: у транспортов `VfdDriver` (v1 `RobotClient`, v2 `ExchangeLogTransport`) замка нет; замок один —
  `ModbusDevice._lock` (`Services/modbus/core/device.py:61`). `acquire(timeout=0.2)` написать негде.
- P2: стоп ПЧ сегодня ждёт чужой запрос носителя (0,89 с).
- P3: мост оборван -> `pause_all` даёт `skipped/not_connected`, пауза подтверждается, на провод ничего.
- P4: при `poll_interval_s = 0` (умолчание) такт ничего не пишет. P5: `reset_fault` тоже пишет RUN=0.

## Что переписать в `tasks/F1b.md`

1. Д1: назвать API. `transaction(..., lock_timeout_s=None)`; замок не взят -> `ModbusBusyError` до первого кадра, без
   `_fail`, счётчиков и `on_error`; `VfdClient.stop(lock_timeout_s=...)`; проброс в `ExchangeLogTransport` и
   `RobotClient`; аргумент только для стопа на мосте; что делать с транспортом без него
   (`test_vfd_draw_lock_hazards.py:28`).
2. Прибор с незаписанным стопом `pause_all` не пропускает (`manager.py:381-382`): результат `error`. Ответ `vfd_stop`
   при оборванном мосте (вариант `needs_link=False`, `spi.py:515`, тогда литерал `test_spi_contract.py:201`). RED.
3. Такт: незаписанный стоп пишется до выходов «poll выключен», «носитель занят», троттлинг (`vfd_driver.py:155-196`);
   неудача оставляет флаг и не бросает; интервал такта — `params.poll_interval_s`, иначе 0,5 с.
4. Флаг: снимается любой удачной записью стопа вместе с `stop_unconfirmed`/текстом; `reset_fault` разрешён и снимает;
   «замок взят, запись упала» — тот же `code`; переживает `set_degraded`, `disconnect`, переподключение; доступ из
   четырёх потоков — замок или счётчик запросов, такт не снимает флаг при новом запросе во время своей записи.
5. Гонка с идущим `run`: опора на повтор стопа F1k и второй `pause()` F1p-R; тест «последняя запись — стоп».
6. Литералы полностью: `{"status":"error","code":"stop_unconfirmed","message":"ПЧ p1: стоп не подтверждён — мост
   занят","error":<тот же>}`; в Д3 тоже `error`; отказ `run`/`set_freq` не пишет и не меняет `tx_ok`, `tx_err`, память
   частоты; для Д2 назвать причину.
7. Код `stop_unconfirmed` — отдельной таблицей в `Services/device_hub/spi.py`, не в `SAFE_STOP_CODES`.
8. FILES: убрать `drivers/base.py`; добавить `modbus` (`device.py`, `sdk/errors.py`, `interfaces.py`),
   `vfd_comm/core/client.py`, `exchange_log.py`, `robot_comm/core/client.py`, `manager.py`, `spi.py`,
   `_SCANNED_FILES` 98 -> 99, README/DECISIONS/STATUS; шаг 4 — изменение контракта, не `impl-only`.
9. REDS: `test_direct_transport_unchanged` — контроль, не RED; пауза не подтверждена, пока стоп не записан тактом ИЛИ
   повторным `pause()` (`plugin.py:647`); замок держать настоящим `ModbusDevice` с фейковым SDK-клиентом; настоящий
   `VfdDriver` (в `test_stop_not_blocked.py` драйвер фейковый); новые REDS по пп. 2-5.
10. OUT OF SCOPE: выключение процесса стоп ПЧ не шлёт (`manager.py:686`); `device_safe_stop_all` даёт по ПЧ
    `skipped/no_safe_stop`; прямой `tcp`/`rtu` может блокировать; стоп в режиме DRAW.

## Вопросы владельцу

- В1: мост лежит, стоп записать нечем — считать системный «Стоп» неподтверждённым? Совет: да, если стоп пытались
  записать и не смогли; ПЧ, отключённый до «Стоп», оставить как есть.
- В2: режим DRAW (только робот v1) отвечает успехом «исполнится после рисования». Совет: не менять в F1b.
- В3: пока стоп не записан, «Пуск» и смена частоты отклоняются (предложение `cto`). Совет: да.
- В4: где оператору видно. Совет: в F1b — вкладка ПЧ, причина паузы, лог; пульт — отдельной задачей.

## Не проверено

Обслуживает ли прошивка v2 mailbox ПЧ (в `sim_core_v2.py:14` заглушка); хватит ли 0,2 с при исправной связи и частом
опросе; существующие тесты не запускались; RIO1 не смотрели.
