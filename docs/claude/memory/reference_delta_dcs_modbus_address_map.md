---
name: reference_delta_dcs_modbus_address_map
description: "Delta DCS/DRS: карта регистров Modbus — Excel 'DCS, DCV Modbus Address Manual (User)' (из папки Manual DRAStudio); серво 0006/0007, аварии 014C..014F, System DI/DO 9800/9C00, User DI/DO 02FA/02FC / Delta robot controller Modbus register map, servo status, alarm codes, system IO addresses"
module: [services/robot_comm]
mechanism: [modbus, probes]
role: developer
metadata:
  type: reference
---

Карта адресов — `robot/pc_platform_probe/DCS, DCV Modbus Address Manual (User)_20260528.xlsx`
(лист `DRS (ENG)`, положил владелец 2026-12-08; в git не добавлен — документ Delta). Оригинал — в папке
`Manual` установки DRAStudio. **Прежде чем искать регистр опытом, открыть эту таблицу.**

Программа сама читает любой из этих регистров, подключившись к своему контроллеру
(`ConnectMBC("127.0.0.1", 504, 1)` + `ReadMBC`), около 0,24 мс на чтение — проба `f10`, только VRC;
настоящий робот и поведение при Pause/Stop не проверены.
`ReadMBC(addr, "DW", 1)` при успехе возвращает `ret=2` (не 1, как ждёшь по руководству), а в таблице
одно собранное число — проба `f12` на VRC.

Сверка с VRC и оговорки (в частности `0018` в таблице нет, User DI читается инвертированным) —
`docs/reports/2026-12-08_vrc-probe-f10.md`, раздел «Карта адресов Delta».
