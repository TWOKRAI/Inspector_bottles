# vfd_comm — сервис ПЧ INVT GD20 (транспорт-агностик)

Тонкий сервис устройства поверх [`Services/modbus`](../modbus/README.md):
клиент зависит только от `RegisterTransport` и не знает, как доставляются
регистры.

## Топология (текущий путь — мост через робота)

```
VfdClient ──(RegisterTransport)──> RobotClient ──TCP──> Робот (Lua) ──RS-485──> GD20
              mailbox 0x1200/0x1210            ретрансляция + зеркало статуса
```

vfd_comm **не импортирует** robot_comm — связку выполняет `DeviceManager`
в процессе `devices` (bridge-транспорт через RobotClient).

```python
# Пример: VfdClient получает транспорт от DeviceManager (внутри VfdDriver)
vfd = VfdClient(transport=robot_client)   # мост = клиент робота
vfd.run(50.0)            # частота+направление+RUN+FLAG одной транзакцией
vfd.run()                # без частоты: последняя заданная (>0), иначе default_freq_hz
st = vfd.poll()          # пульс VFD_FLAG + чтение зеркала
vfd.ensure_alive()       # heartbeat моста не растёт -> VfdBridgeStaleError
vfd.stop()
```

## Память последней частоты

`run()` без частоты стартует на **последней успешно записанной частоте > 0**
(`run(f)` / `set_freq(f)`), а если её ещё не задавали — на `default_freq_hz`
(10 Гц). Правила:

- ноль на провод уходит, но «последней заданной» не становится;
- неудачная запись (транспорт вернул False или бросил) память не меняет;
- запись на провод и запоминание идут под одним замком (`_freq_lock`): память
  совпадает с последней командой на проводе;
- память живёт в `VfdClient` (в процессе); при реконнекте `VfdDriver`
  пересоздаёт клиента и передаёт память через kwarg `last_freq`
  (свойство `VfdClient.last_freq` — для чтения);
- успешный `reset_fault()` сбрасывает память (после аварии пуск идёт на `default_freq_hz`);
  обычный `stop()` память сохраняет; неудачный `reset_fault()` память не трогает.
  Верхней границы сверх `freq_min_hz..freq_max_hz` нет. См. ADR-VC-004.

## КРИТИЧНО: зеркало обновляется только по команде

В текущем Lua (`cvt_universal_full.lua`) статус ПЧ зеркалится **только при
обработке VFD_FLAG**. Прямое `read_status()` без команд читает замороженный
снимок, heartbeat не растёт даже при живом мосте. Поэтому:

- периодический опрос — **`poll()`** (пульс флага; Lua кэширует last_cmd/
  last_freq — лишних записей на RS-485 не будет, только чтение статуса);
- живость моста — **`ensure_alive()`** по динамике heartbeat между poll'ами;
- Lua-улучшение «публикация статуса в idle» — кандидат №1 в плане
  `plans/robot-vfd-services.md`.

Ограничение безопасности: Lua обслуживает VFD_FLAG только в CVT-ветке между
заданиями — в DRAW-режиме и во время job команды ПЧ (включая Stop) не
исполняются. GUI обязан дизейблить VFD-кнопки в DRAW (до Lua-фикса №2).

## Будущее прямое RTU-подключение

Закладка готова: `DIRECT_MAP` в `core/registers.py` — регистры самого GD20
(0x2000 cmd / 0x2100 status / 0x3000 monitor, из мануала goodrive20). Смена
пути = `VfdClient(ModbusDevice(ModbusConfig(transport="rtu", ...)),
register_map=DIRECT_MAP)` + клиентский код команд GD20 (1=FWD/2=REV/5=STOP).
Полей heartbeat/comm_errors там нет — они существуют только в мосте
(`VFDStatus` допускает None).

## Срок на замок для стопа (F1b)

`VfdClient.stop(lock_timeout_s=None)`: `None` — как раньше (транспорт зовётся без нового аргумента); иначе срок уходит
в `transaction(ops, lock_timeout_s=...)`, и занятый замок носителя даёт `ModbusBusyError` без кадров.

## Масштабирование

Новый регистр ПЧ = строка в `core/registers.py` (+ точечная ретрансляция в
Lua, если через мост). Новое устройство = копия паттерна (см. README modbus).

## Тесты

```bash
pytest Services/vfd_comm    # 53: юнит (стаб) + интеграция моста (фейк-робот)
```
