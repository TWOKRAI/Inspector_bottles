# 02. Разбор Lua-кода робота (`robot/`) — вход для дизайна универсальной прошивки

Дата среза: 2026-12-07. Только чтение кода; на железе и в lupa ничего не запускалось. Пути — от корня репозитория.
**[гипотеза]** = следует из кода, не проверено на железе. **[не знаю]** = в коде ответа нет.

## 1. Инвентарь

| Файл | Строк | Назначение | Поколение |
|---|---|---|---|
| `robot/main_actual.lua` | 1194 | «v1», канон в git с 2026-07-19 (a45cff3e0). Режимы CVT / DRAW / MANUAL / RETURN / TOOLCHANGE, MultiTask | **v1, боевая; на ней работал стенд** |
| `robot/universal3/cvt_universal_full.lua` | 1194 | предок `main_actual.lua`; по `diff` отличается 3 строками: стр. 590 `Override(draw_spd)` вместо `Override(100)`; стр. 1100-1101 `SpdJ(25)/SpdL(500)` вместо `SpdJ(70)/SpdL(1500)` | черновик v1 (06-14..06-18) |
| `robot/universal3/leapfrog_two_chips.lua` | 89 | автономная демо «чехарда»: две фишки Ø55, перенос НАД соседней (LIFT=60) | эксперимент |
| `robot/universal3/RETURN_MODE.md` | 83 | ТЗ режима RETURN (карта 0x1350, handshake) | документ |
| `robot/universal3/pc_full.py` | 681 | ПК-консоль/клиент v1 (pymodbus, класс `Robot`, `ROBOT_IP=192.168.1.7:502`, unit 2: стр. 36-38) | парный к v1 |
| `robot/universal3/neuroun_2805_big.py` | 1781 | **к роботу не относится**: Colab-ноутбук обучения нейросети букв (TensorFlow) | мусор в папке |
| `robot/universal2/cvt_universal.lua` + `pc_robot.py` | 713 + 776 | CVT на **AuxTasks**, `SPDL_MAX` (стр. 110-111), watchdog погони (151, 168), `MovL` со скоростью в мм/с (623) | промежуточное |
| `robot/universal/cvt_universal.lua` | 540 | CVT + ПЧ + CFG на AuxTasks (`AuxTasksAdd(Motion, Mirror)`, стр. 530) | старое |
| `robot/universal/cvt_universal_mt.lua` | 542 | то же на **MultiTask** (Motion с `while`, Mirror без); v1 = «cvt_universal_mt.lua дословно» + режимы (`main_actual.lua:7`) | переход AuxTasks→MultiTask |
| `robot/universal/pc_robot.py`, `pc_robot copy.py` | 487 / 665 | ПК-клиент ранних версий (второй файл — дубль) | старое |
| `robot/pc_robot_test/robot.lua`, `pc_cvt.py` | 209 / 266 | «Шаг 4»: зеркало энкодера + слот задания, AuxTasks | самое раннее |
| `robot/pc_vfd_test/robot.lua`, `pc_vfd_control.py` | 298 / 251 | мост ПК → робот → ПЧ INVT GD20 по RS-485, сырой RTU со своим CRC16; в шапке «проверено на железе» | самое раннее |
| `robot/pc_platform_probe/` (`probe.lua` 895, `pc_probe.py` 1031, `dry_run.py` 339, `test_dry_run.py` 390, `README.md` 134) | | **проба платформы GATE-1** (2026-09-27): мини-протокол seq→ответ + ~35 тестов возможностей контроллера, сухой прогон в lupa (Lua 5.1 и 5.4) | v2-эра; **на железе не запускалась** (`plans/robot-protocol-v2/plan.md:77`: T0.3 BLOCKED до визита; папки `reports/` нет) |
| `robot/v2/main_v2.lua` (696) + `src/00_header.lua`, `src/10_generated.lua`, `.luacheckrc` | | **только каркас**: FW_BUILD + GENERATED-таблицы из `delta_v2.yaml`. Логики нет (см. §4) | v2, T1.3 |

Хронология (git): 06-14 pc_robot_test, pc_vfd_test, universal, universal2 → 06-16..18 universal3 + правки рисования (a66fde71a, c98f8c0b3, 212c65136, 45c76a060, dd842e898, 4afb31531) → 07-19 `main_actual.lua` в git → 09-27 проба → 09-30 сборщик `build_fw` → 11-07 диапазоны APARAM в YAML (последний коммит `robot/`).

Связи: `main_actual.lua` ≈ `universal3/cvt_universal_full.lua`; v1 ← `universal/cvt_universal_mt.lua` ← AuxTasks-версии. v2 — не наследник кода v1, а замена по спецификации: механики v1 и пробы — «доноры» (`plans/robot-protocol-v2/firmware-architecture.md:3-5`).

## 2. `main_actual.lua` (v1) — разбор

### 2.1 Структура
- 35-123: карта регистров — **глобальные** `REG_*` (часть `local`).
- 125-154: геометрия/константы; `SetGlobalPoint` для `GL_HOME(90)`, `GL_PLACE(91)`, `GL_PICK(80)`, `GL_MAN(81)`, `GL_RET(82)` (138-142); пул 100 точек `GL_D1..GL_D100` (id 101..200) заводится на старте (1116-1118).
- 156-172 константы RS-485/ПЧ; 174-196 **глобальное состояние** (`mode, have_job, job_*, stop_mode, tracking_active, motion_stopped, running, servo_on, zone_*, draw_abort, manual_abort, instrument`).
- 198-232 хелперы; 235-259 `initCVT`; 262-341 RS-485 (`xor16, crc16, with_crc, txn, frame_crc_ok, mb_read, mb_write`); 343-386 ПЧ; 389-429 телеметрия/конфиг; 432-516 стоп/miss/`run_job`; 521-669 рисование; 677-714 `run_manual`; 721-760 `run_return`; 767-840 смена инструмента; 844-915 `Mirror()`; 921-1096 `motion_body`/`Motion()`; 1099-1194 старт.

### 2.2 «Машина состояний»
Явной state machine нет. Диспетчер — **режим** `REG_MODE` 0x1109: 0 CVT, 1 DRAW, 2 MANUAL, 3 RETURN, 4 TOOLCHANGE (`main_actual.lua:922-923`; невалидное → 0) + **флаги-маркеры** по режиму. `motion_body` — одна цепочка `if mode == … elseif` (925-1085); внутри режима приоритет `стоп → ПЧ → CFG → серво → job → idle` (CVT 1046-1084; MANUAL/RETURN/TOOL — три копии без CFG, 959-1041). «Занят» — отдельный регистр на режим (`REG_FREE`, `DRAW_BUSY`, `MAN_BUSY`, `RET_BUSY`, `TOOL_BUSY`). Переключать режим можно только свободному роботу (шапка, 32).

### 2.3 Транспорт и карта
- Контроллер — **Modbus TCP slave** (порт 502, unit 2). Lua **сокет не слушает**: ПК пишет во внутренние регистры, Lua читает `ReadModbus/WriteModbus/MultiReadModbus/MultiWriteModbus` (522, 543, 362, 401). Пользовательская область `0x1000..0x1FFF` (v1 занимает 0x1100-0x154B); `0x3000..` сохраняется при выключении (мануал, `pc_platform_probe/README.md:23`).
- Типы `"W"` (±32767, знаковое) и `"DW"` (32 бита, **чётный адрес**, слова `[lo,hi]`: `pc_full.py:98`). Масштаб ×10 (0.1 мм, 0.1°).
- Карта: CVT-задание 0x1100-0x1104 (`FLAG,X,Y,Z,ECAP`), укладка 0x1140-0x1144, `STOP` 0x1106, `SERVO` 0x1108, `MODE` 0x1109, `FREE` 0x1110, энкодер 0x1112 (DW), эхо 0x1120-0x1124, телеметрия 0x1130 (11 слов), ПЧ 0x1200-0x1204 (команды) и 0x1210 (статус, 8 слов), CFG 0x1300 + 0x1301 (11 слов), MANUAL 0x1340-0x1346, RETURN 0x1350-0x1354, TOOL 0x1360-0x1363, DRAW 0x1400-0x1416, буфер точек 0x1420-0x154B (100×3). История: MAN/RET/TOOL стояли на 0x1500.. внутри буфера и затирались (комментарий 101-104).
- Второй канал — **RS-485 мастер к ПЧ INVT GD20**: `SCM_FreePort/SCM_Tx/SCM_Rx` (1105, 289-299), порт 1, slave 1, свой CRC16 (262-286).

### 2.4 Прикладной протокол
Это набор «почтовых ящиков», а не командный протокол с ответом. ПК пишет поля, **маркер-флаг — последним** (`pc_full.py:182-194`); Lua забирает, обнуляет флаг (приём), исполняет, потом сигнализирует готовность (`FREE=1` или `*_BUSY 1→0`). Идентификатора запроса, кода ошибки, NAK нет.

| Команда | Вход | Подтверждение | Ошибки |
|---|---|---|---|
| CVT-job (mode 0) | `X,Y,Z?,ECAP`, `PLACE_X/Y/Z/RZ/FLAG`, `FLAG=1` (1061-1079) | `FLAG→0`, затем `FREE 0→1` | `miss_count` (телеметрия [11]) + print |
| STOP | `REG_STOP`: 1 домой+продолжить / 2 домой+серво OFF+выход / 3 на месте+выход (51, 432-447) | регистр→0 | нет |
| SERVO | `REG_SERVO` 1/2 (1055-1058) | регистр→0 | нет |
| VFD | `CMD_RUN/DIR/FREQ/RESET`, `VFD_FLAG=1` (368-386, 1049) | статус 0x1210.. (heartbeat, comm_errors) | `comm_errors` |
| CFG | 11 слов + `CFG_FLAG=1` (409-429) | флаг→0 | диапазон проверен только у `spd` (419) |
| DRAW | тип (линия/круг), `COUNT`, буфер (X,Y,pen), `DRAW_FLAG=1` (928-937) | `DRAW_BUSY`, `PROG`, `DONE_N` (read-back числа выполненных точек, 618-622) | нет |
| MANUAL | `MAN_DX/DY/SPD/ABS`, `MAN_FLAG=1` (978-982) | `MAN_BUSY` | обрезка хода до 200 мм (698-702) |
| RETURN | `RET_X/Y/Z`, `RET_FLAG=1` (1007-1009) | `RET_BUSY` | нет |
| TOOLCHANGE | `TOOL_TARGET`, `TOOL_FLAG=1` (1034-1036) | `TOOL_BUSY`, `TOOL_CUR` | print «неверный target» (821-824) |

Сторожевого таймера «ПК пропал» нет.

### 2.4a Поле MultiTask
- `MultiTask(Motion, Mirror)` (1184). **Motion** (function1): `while running do pcall(motion_body) end` (1088-1096), единственный двигает робота и делает `DELAY`. **Mirror** (function2): исполняется контроллером **во время хода** function1, «без while/WAIT/DELAY» (13, 842-843). В простое Mirror, по комментарию `universal/cvt_universal_mt.lua:18-21`, управления не получает, поэтому Motion сам зеркалит энкодер в простое (`mirror_encoder()` 1045). Подтверждения пробой нет (`README.md:42`).
- Общее состояние — **глобальные переменные**, без блокировок: `stop_mode`, `motion_stopped`, `tracking_active`, `zone_tripped`, `draw_abort`, `manual_abort`, `job_*`. Безопасность держится на кооперативном планировщике **[гипотеза]**; доказательства атомарности в коде нет.
- Mirror: публикует позу/энкодер, читает `REG_STOP` и `*_ABORT`, зовёт `MotionStop()` (878, 903), следит за зоной трекинга (906-914). `motion_stopped` не даёт звать `MotionStop` повторно; сбрасывается в Motion (443, 604).
- `MultiTask` по мануалу «устарел» (RL 11-6); `AuxTasks` режет по 15 мс, блокирующий `MovL` держит свой слайс (`README.md:29`).

### 2.5 Движение
- `MovP("имя")` — PTP по суставам: домой, укладка, смена инструмента (439, 503, 513, 615, 837, 1178). `MovL("имя")` — линейно: pick, рисование, jog, return, tool (486, 574-596, 709, 743-755, 785-809). `MovL(pt, PASS())` + `PassMode("DISTANT","PLON")` + `SetOverlapDistance` — блендинг при рисовании (570-571, 594). `MCircle(PR, PT, "BORDER")` — круг (651). `MotionStop()` — только из Mirror.
- Скорость: `Override(%)`, `SpdJ/AccJ/DecJ`, `SpdL/AccL/DecL` (1099-1101), `AccL/DecL` меняются в рисовании (533, 606). `Accur("HIGH"/"ROUGH")` — только в смене инструмента (788-808). `SPD(%)` — только на старте (1178). **`Override` глобален и утекает между режимами** (находка v2 №1).
- Точки — **глобальные**: `SetGlobalPoint(id, name, x, y, z, r, hand, 0, 0, POSTURE)` (138-141); на ходу `WritePoint(pt, "X"/"Y"/"Z"/"R", v)` (473-476, 498-501). 7-й аргумент — рука: проба передаёт реальную `hand` (`probe.lua:886`), значит у v1 `1` = левая (Hand 0 правая / 1 левая, README:27). Два последних `0,0` и `POSTURE` — смысл **[не знаю]**.
- Пользовательские СК и инструмент (UF/TF) в v1 не заводятся; есть только `cvtUFIdx = 1` в `CVT_Initialization` (247).
- CVT: `CVT_ChangeMotion`, `CVT_SelectMode`, `CVT_SetTriggerMode`, `CVT_Initialization(...)` (235-259), `CVT_VelIn/VelOut` (485, 493), `CVT_GetEncoderPulseCount` (211, 463), `CVT_GetCVSpeed` (397). Захардкожено: `FACTOR_MM=0.144473` (127), `robotTrigLine(334631,-381077)` и `zoneEndLine(334631,-200000)` (248-249), `NGZoneRadius=20000`.
- Трекинг (`run_job`): `trav = (enc_now - job_enc) * FACTOR_MM`, позиция `job_xy + UY*trav` (464-467).

### 2.6 Ввод-вывод
- Захват — **DO1** (`DO_GRIP=1`, 135; `DO(DO_GRIP,"ON"/"OFF")`, 489, 505). **DO2=ON на всю сессию** (1113). **Обратной связи по вакууму нет**; только таймер `GRIP_S=0.4 с` (134, 490, 506; из CFG `grip_ms`, 423).
- ПЧ: статус публикуется **только при команде от ПК** (`handle_vfd` вызывается по `VFD_FLAG`, 1049, и в ветках режимов 2/3/4, 970-973, 999-1002, 1026-1029); без команд ПК heartbeat ПЧ замерзает.
- Энкодер зеркалится в `REG_ENC` (DW) каждый шаг (210-213, 899).

### 2.7 Рисование
`execute_path(count)` (521-624): параметры с пульта (522-534) → пред-чтение пачки ≤100 точек блоками по 10 (539-551; «в цикле движения Modbus-чтений нет») → запись в пул `GL_D*` (556-560) → цикл `MovL`: внутри штриха `MovL(P, PASS())` (594), между штрихами П-образный переезд через `GL_MAN` (582-592), прогресс `PROG` только на границах штриха, потому что Modbus-запись между PASS-ходами рвёт look-ahead (577-581; коммит dd842e898) → финал: перо вверх на месте, при `DRAW_HOME=1` +10 мм и `MovP GL_HOME` (600-617), `DONE_N=count` (620). Стоп: Mirror читает `DRAW_ABORT` → `MotionStop` (848-851), цикл ломается по `draw_abort` (575). `draw_circle` — `MCircle` по трём точкам (628-669). Ограничения: 100 точек на проход, нет проверки зоны.

### 2.8 Pick-and-place (`run_job`, 461-516)
1. проверка серво (462); эхо (468-472); запись `GL_PICK X/Y/Z` (473-476);
2. проверка зоны (477-483) — промах → `miss_count`, `FREE=1`;
3. `tracking_active=true; CVT_VelIn; MovL("GL_PICK")` (484-486);
4. `DO ON; DELAY(GRIP_S)` (489-490); `CVT_VelOut` (493);
5. при `place_fl==1`: `WritePoint("GL_PLACE", X/Y/Z/"R")` (498-501);
6. `MovP("GL_PLACE")` (503) → `DO OFF; DELAY(GRIP_S)` (505-506);
7. при `place_fl==1`: `WritePoint("GL_PLACE","R",R_BASE)` (511); `MovP("GL_HOME")` (513); `FREE=1` (515).
Между шагами проверяются `stop_mode` и `zone_tripped` (487-488, 491-492, 504, 507).

Python-сторона `place_rz`: `Plugins/processing/word_layout/plugin.py:232` (`place_rz_deg = job["angle_deg"]` — доворот к `angle_zero`, знак от `angle_invert`); `Services/device_hub/drivers/robot_driver.py` `_deliver` (около стр. 322-345) читает реальный R робота (`read_position().rz_deg`) и шлёт `place_rz = rz_now + доворот`; при обрыве телеметрии задание теряется (комментарий C-1). Lua кладёт значение в `GL_PLACE` как абсолютный R (`main_actual.lua:496-501`).

### 2.9 Ошибки и логи
- `pcall` вокруг `motion_body` (1090-1093): печать и продолжение. **Mirror без `pcall`**. Повсеместные `or 0` (`iround/clampW`, 201-208, 685-688) — следствие падений задачи на nil (комментарии 199-200, 683-684, 1070).
- Логов нет, только `print` на русском («CFG», «STOP mode», «MISS #», «DRAW:», «RETURN», «TOOL», «SERVO ON/OFF»). Кода ошибки на ПК нет; сигналы: `miss_count`, `comm_errors`, залипший `*_BUSY`.
- Телеметрия 11 слов раз в `TLM_EVERY=5` итераций (389-406). Позу в CVT-движении не читают: геттеры `RobotX/Y` в fault возвращают nil и роняют скрипт (894-897).

## 3. Проблема «перенос диска с буквой» — гипотезы

Контекст со слов владельца: рисование нормально, перенос не вполне. В коде перенос = `run_job` (pick с ленты → укладка с доворотом) и `run_return`. Порядок — от более вероятных. Железных данных нет; без протокола наблюдений (какие буквы/позиции/углы) порядок условный.

**H1. Ось 4 в `WritePoint` названа `"R"`, мануал говорит `"RZ"`** (`main_actual.lua:501, 511`; `README.md:24`; `firmware-architecture.md` §8 №11). Варианты: (а) молча игнорируется → диск кладётся без доворота; (б) ошибка → `pcall` ловит, `have_job` остаётся true, задание **повторяется** (см. H8). Код сам сомневается: «ВАЖНО на роботе: имя 4-й оси WritePoint (R/C/A)» (510). Проверка: `WritePoint("GL_PLACE","R",50); print(ReadPoint("GL_PLACE","R"), ReadPoint("GL_PLACE","RZ"))`, затем `MovP` и сверка `RobotRZ()`; либо пробные тесты 13/«ось» (`pc_probe.py`).

**H2. Нет подъёма после захвата и нет подвода над ячейкой.** После `DO ON` сразу `CVT_VelOut` и `MovP("GL_PLACE")` (493-503). Дефолты pick Z=-100, place Z=-90 (131, 139): диск тащится ≈1 см над поверхностью, возможен контакт с уже уложенными буквами. Эталон — `leapfrog_two_chips.lua:44-61` (LIFT=60 мм: над → вниз → захват → вверх → перелёт → вниз → отпуск → вверх). Проверка: снять переезд при малом `Override`; добавить `MovL` вверх до/после.

**H3. Укладка по PTP и без `Accur("HIGH")`.** `MovP` идёт по суставам (дугой), `Accur` задан только в смене инструмента (788-808), где точность важна. Если по умолчанию ROUGH/блендинг, `DO OFF` (505) может сработать до установки точки **[гипотеза]**. Проверка: `Accur("HIGH")` перед укладкой, разброс 20 укладок.

**H4. Захват и отпускание по таймеру без датчика, без сдува.** `DO OFF; DELAY(0.4)` и сразу `MovP("GL_HOME")` (505-513); при пассивном сбросе вакуума диск может уйти с присоской. Захват тоже по таймеру (489-490). `GRIP_S` уменьшали «ради скорости» (комментарий 134: было 2 с). Проверка: увеличить `grip_ms` через CFG (`pc_full.py` `set_grip_time`).

**H5. Абсолютный R = `rz_now + доворот` без нормализации и проверки хода J4.** Lua ничего не проверяет. Риски: `rz_now` читается в «idle», он равен R при HOME (-100°); если R не вернулся или HOME пересчитан, ошибка накапливается; сумма может выйти за ход J4 (±360°) → ошибка движения или обход «длинной стороной» при PTP. Проверка: логировать `rz_now`, `place_rz`, фактический `RobotRZ()` после `MovP("GL_PLACE")` и угол буквы по фото. Знак `angle_invert`/`angle_zero` — калибровка (Python).

**H6. Диск не центрирован под присоской/осью R.** Забор в `GL_PICK (px,py)` из калибровки камеры; смещение присоски от центра диска при доворот вращается вокруг оси R и уводит центр с ячейки. В v1 нигде нет компенсации вылета инструмента (нет TF/Tool). Проверка: укладка с доворотом 0° и 90°, сравнить положение центра.

**H7. Захват и `CVT_VelOut` на движущейся ленте.** `DO ON; DELAY(0.4)` выполняются пока трекинг активен (485-493); затем `VelOut` и `MovP` стартуют из точки на ленте. Зона проверяется Mirror только при `tracking_active` (906), во время `MovP` укладки — нет.

**H8. Ошибка внутри `run_job` → бесконечный повтор задания.** Исключение (nil, отказ `WritePoint`, ошибка движения) ловит `pcall` (1090); через 20 мс при `have_job==true` вызывается `run_job` заново (1059-1060): повторный захват при уже сдвинувшейся ленте, возможно с диском в схвате. В обработчике нет ни `DO OFF`, ни `VelOut`, ни `tracking_active=false` (1091-1093). Проверка: в консоли DRAStudio искать «Motion: поймал ошибку, продолжаю».

**H9. Блокируют ли `MovP/MovL` до прихода — неизвестно.** Код всюду предполагает «вернул управление = пришёл» (`DO` сразу после). Для `PASS()` это явно не так (577-581). Явного ожидания «in position» в коде нет **[не знаю]**. Проверка: пробные тесты motion или `print(RobotX())` сразу после `MovP`.

**H10. Z захвата/укладки — константы/общий регистр.** `Z_PICK=-100`, `GL_PLACE Z=-90`; `place_z` одинаков для всех букв (`word_layout/plugin.py`). Проверка: фиксировать `RobotZ()` в момент `DO OFF`.

**H11. RETURN (`run_return` 730-760):** `RET_PUSH_MM` по X «знак подобрать на железе» (154), Z отпускания = Z слота (755), а не высота ленты; DO сбрасывается только в `ret_abort` (724).

**H12. Единицы/диапазон:** `place_rz` ×10 в s16; `rz_now + доворот` в Python на выход из s16 не проверялся мной **[не проверено]**.

## 4. v2 (`robot/v2/`)

- **Что есть.** Сборка `Services/robot_comm/build_fw.py`: `00_header.lua` (`FW_BUILD`, `main_v2.lua:4`) + GENERATED-блок из `Services/robot_comm/protocols/delta_v2.yaml` (хеш e9e06893; `main_v2.lua:7-696`): `REG` (mailbox `CMD_FLAG 0x1000 … CMD_ARGS`, ответ `RES_* 0x1010`, `HB_PC, STOP_REQ, JOG_LEASE`, телеметрия `TLM_* 0x1040-0x105E`, зеркало параметров `PMIR 0x3000`, буфер сценария `SC_BUF 0x1400`); `OP` (13 опкодов: PING, CLEAR_ERR, PTP_MOVE, HOME, JOG_STEP, JOG_CONT, CVT_JOB, SC_RUN, SERVO, DO_SET, PARAM_SET/GET/APPLY; у каждого `argc` и `busy`); `ERR` (17 кодов E_*); `PDEF` (~50 параметров, `min/max/def/apply = live|idle|reinit`); `KIND` (LINE/LINE_PASS/JOINT); `ACT` (DO_ON/OFF, DELAY_MS, SPEED_PCT, ACCEL, ACCUR); `ARNG`; `C` (`SC_CAP=55`, `WRITE_CHUNK=30`, `WIRE_SCALE=10`, `PMIR_MAGIC_VALUE=0x5632`); `RSN`; `STOP` (SOFT/HARD/HALT).
- **Чего нет.** Вся логика: Motion, Mirror, `mb_poll`, `answer`, `move`, `run_long`, мост ПЧ, CVT, сценарий, `MultiTask`. `.luacheckrc` — только `allow_defined_top`. Секции 20-99 из `firmware-architecture.md` §2 — задачи T4.1-T4.6 (`plan.md:118-121`, **PENDING**; ждут GATE-1).
- **Отличия от v1** (`firmware-architecture.md`): ответ всегда (seq → ACK/NAK → DONE_SEQ / событие ошибки, «busy-флагов нет»); проверка на входе (зона SCARA, диапазоны параметров, сценарий целиком до первого хода); один путь к движению `move()` (стоп через `error(ABORT)`) и `run_long()` (эпилог скорости на любом выходе); «прошивка исполняет, ПК решает» — сценарий = массив записей `kind/action`, рисование/возврат/смена инструмента — генераторы на ПК; параметры в зеркале 0x3000 (MAGIC+CRC); сторожевой таймер (`HB_PC`, `TLM_WDG_STATE`); jog с «поводком» (`JOG_LEASE`); 12 «находок v1» закрыты механизмами (§8 документа).
- **Python-сторона v2 готова**: `Services/robot_comm/core/client_v2.py`, `protocol_v2.py`, `params_v2.py`, `server/sim_core_v2.py` (симулятор), `Services/device_hub/drivers/robot_driver_v2/`. Не хватает только Lua-реализации и факт-чека платформы.
- Замечание: `CVT_JOB` (`delta_v2.yaml:539`) несёт `place_rz` s16, но ось `"R"/"RZ"` закрывает только планируемый `pt_set` (§6 документа), которого пока нет.

## 5. Полезное из universal/2/3 и проб

- **`universal/cvt_universal_mt.lua`** — историческая база MultiTask-гибрида; всё полезное уже в v1. Шапка 1-33 — объяснение «почему MultiTask».
- **`universal2/cvt_universal.lua`** — идеи, которых нет в v1: watchdog погони (151, 168); перевод % → мм/с для `MovL` через `SPDL_MAX` (110-111, 623; «MovL хочет мм/с, MovP — проценты» — **не проверено на железе**).
- **`leapfrog_two_chips.lua`** — шаблон правильного переноса диска (подъём/перелёт/опускание) и базирование от обученной точки: `MovL('p0')` → `BX,BY,BZ = RobotX/Y/Z()` (70-73), сетка `STEP = DIA + GAP`. Структуру `jump(nf, nt)` брать как генератор сценария.
- **`RETURN_MODE.md`** — handshake (`flag→0`, `busy 0→1→0`) и последовательность возврата; в v2 это генератор программы (T3.4 `plan.md:106`).
- **`pc_vfd_test/robot.lua`**, **`pc_robot_test/`** — единственная реализация моста ПЧ, **проверенная на железе** (шапка `pc_vfd_test/robot.lua:1-4`); скопирована в v1 (262-341) и пробу.
- **`pc_platform_probe/probe.lua`** — лучший донор для универсальной прошивки:
  - mailbox с `seq` (повтор запроса не исполняется) и ответ «маркер последним» (`probe_step` 798-816, `answer` 788-796);
  - таблица команд `TESTS[n]` по номеру (332, 806-807) — эталон диспетчера;
  - `rd` nil-safe (118-124), `wr`, `pose()` без nil (165-174), `s16/u16`, `join` вместо `table.concat`, `push_i32`;
  - `guard` + `verify_point` (281-311): сверка точки через `ReadPoint` перед ходом;
  - Mirror целиком в `pcall` + счётчик ошибок (828-866); быстрый стоп `DecL(25000)` → `MotionStop` (845-846);
  - `dry_run.py` — запуск `.lua` в `lupa` (Lua 5.1/5.4) с заглушками DRAS и живым Modbus-сервером; `test_dry_run.py` — 53 теста (README:112-126). **Единственный существующий путь тестировать прошивку без робота.** Уже нашёл: `os.clock()` — процессорное время (во время `DELAY` стоит), часы — `TimerRead`.
  - `README.md` — таблица «факт из мануала → что проверить»: готовый чек-лист платформы.
- `neuroun_2805_big.py` — вынести из `robot/` (не про робота).

## 6. Дубли, костыли, глобалы, мёртвый код

**Не переносить:**
1. Глобальные состояния и `REG_*` как глобалы (174-196, 35-123) — одна таблица.
2. `motion_body` как цепочка `if mode…` с четырьмя копиями блока «стоп → ПЧ → серво → флаг → idle» (959-1041).
3. Режимы по `REG_MODE` + `*_BUSY`/`*_FLAG` на режим (залипание BUSY при аборте) — заменить seq/ACK/DONE.
4. `WritePoint(.., "R", ..)` (501, 511); `Override(100)` как «возврат» скорости (590) — утечка скорости.
5. Захват по таймеру без датчика; `DO(2,"ON")` навсегда (1113).
6. Захардкоженные CVT-константы (127, 248-249) — в v2 уже параметры `P_BELT_*`, `P_TRIG_*`.
7. Мёртвая настройка скорости пера: `REG_DRAW_SPD` перебивается `Override(travel_spd)/Override(100)` (584-590).
8. Статус ПЧ только по `VFD_FLAG` (замерзает).
9. Mirror без `pcall`; поза публикуется не во всех режимах.
10. Дубли: `main_actual.lua` ≡ `universal3/cvt_universal_full.lua`; `universal/pc_robot copy.py`; AuxTasks-версии. Кандидаты в архив, но по правилу проекта «FREEZE, не KILL» — только с отмашки владельца.
11. `RET_PUSH_MM`, `MAX_MAN_MM`, `RET_LIFT_MM` — константы в Lua; должны быть параметрами.

**Переиспользовать (имена):**
- v1: `iround`, `clampW`; `xor16`, `crc16`, `with_crc`, `txn`, `frame_crc_ok`, `mb_read`, `mb_write`; `desired_cmd`, `handle_vfd`, `vfd_poll_publish` (кэш `last_cmd/last_freq` экономит шину); `initCVT`; формула трекинга `trav` (`run_job`); `execute_path` (пред-чтение блоками ≤10, пул точек, П-образный переезд, прогресс на границах штриха, read-back `DONE_N`); `draw_circle` (`MCircle`).
- проба: `rd`, `wr`, `pose`, `s16`, `u16`, `join`, `push_i32`, `resolve`, `guard`, `verify_point`, `probe_step`, `answer`, шаблон Mirror с `pcall`, `begin_move/end_move`.
- leapfrog: `jump` (структура).

## 7. Факты о языке

- Доказано рабочим v1 на роботе: `local function`, таблицы-массивы и записи (`px[i]`, `POSTURE`, `TOOL[n]={over=..}`), `#`, `%`, `..`, `math.floor/sqrt`, `string.char/byte/sub`, `tostring`, `type`, `pcall(f)`, `print`, числовой `for`, `while`, `and/or`. Бит-операторов нет: свой `xor16` на `%`/`floor` (262-269) — стиль Lua 5.1.
- По мануалу есть `goto` → Lua ≥ 5.2 (`README:33`); точная версия **неизвестна**; `probe.lua:28-30` сознательно ограничен подмножеством v1 и guard'ит остальное через `type(...)` (`pairs, table.sort, error, _G, load, loadstring, select, unpack` — список имён на 337).
- В рабочем коде ни разу: `setmetatable`, `string.format`, `table.concat/insert/sort`, `pairs/ipairs`, `string.gmatch`, `load/loadstring/dofile/require`, `os.*`, `error` с таблицей. Работают ли — проверяет проба (тесты 1, 2, 32), отчёта нет.
- Следствие для ООП: безопасный минимум — **замыкания и таблицы с полями-функциями** (`local function new_x(cfg) local self = {}; function self.f() … end; return self end`) — это то, что уже работает. `setmetatable/__index` вероятен (стандартный 5.1+), но не доказан: проверить первым. `require/dofile` бесполезны (один файл на проект) → сборка в один `main_*.lua`, как `build_fw`.
- Ограничения платформы: 200 locals на chunk (константы таблицами), Mirror без `while/WAIT/DELAY`, `os.clock` = CPU-время, часы — `TimerOn/TimerRead` (RL 3-4, не проверено), `a and f() or b` даёт `b` при `f()==nil` (ловушка, `firmware-architecture.md` §9).

## 8. Что оставлено открытым / ненадёжно

- Ничего не запускалось (ни железо, ни lupa); §3 — только чтение кода. Отчёта GATE-1 нет (`robot/pc_platform_probe/reports/` отсутствует).
- Неизвестно: точная версия Lua; блокируют ли `MovL/MovP` до прихода; дефолт `Accur`; смысл 8-9-го аргументов `SetGlobalPoint` (`0,0`) и `POSTURE`; поведение `WritePoint(..,"R",..)` (игнор/ошибка/работает); видит ли Mirror `local` из Motion; крутится ли Mirror в простое; единицы `SPD()` у `MovL`.
- Не читал целиком: `universal2/cvt_universal.lua`, `universal/cvt_universal.lua`, `*_mt.lua`, `pc_robot*.py`, `pc_probe.py`, `dry_run.py`, `test_dry_run.py`, `pc_full.py` (только структура/клиент), `pc_cvt.py`, `pc_vfd_control.py`. Утверждения о них — по шапкам, grep и README.
- `robot_driver.py:_deliver`: номера строк приблизительные (~322-345). Python-сторону (`word_layout` нормализация угла, `pixel_to_robot` калибровка) глубоко не разбирал; H5/H6/H12 от неё зависят.
- «Рисование ок, перенос не вполне» — со слов владельца; объективного лога нет. Рекомендация: 20 укладок с логом `rz_now`, `place_rz`, `RobotRZ()`, `RobotZ()` в момент `DO OFF` и видео.
- Вопросы, переживающие задачу (в `docs/claude/OPEN_QUESTIONS.md` не вносил — read-only): точная версия Lua на контроллере; ось `"R"` vs `"RZ"`; блокирующие ли движения; смысл `SetGlobalPoint` arg 8-9.
