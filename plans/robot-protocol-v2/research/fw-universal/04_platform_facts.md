# 04. Факты платформы Delta SCARA / DRAStudio для универсальной прошивки

Дата: 2026-12-07. Только чтение; код и мануалы не менялись.

## Обозначения источников

- **MANUAL** — мануал RL 2024 (`D:\PROJECT_INNOTECH\knowledge-base\raw\books\delta-ia-robot-drastudio-rl-en-20240920\full_text.txt`). `RL:<строка>` — строка этого файла (приблизительно, ±15); в скобках раздел и страница мануала (напр. «12.4.1, 12-14»). Мануал CVT — про конвейер; Socket, AuxTasks, Thread в нём нет.
- **CODE** — как API реально использует код проекта (`robot/main_actual.lua`, `robot/v2/`, `robot/pc_platform_probe/`).
- **LOCAL** — установленная на этом ПК DRAStudio `C:\Delta Industrial Automation\DELTA_IA-Robot_DRAStudio-V1-00-07-62_SW_20250516\` (строки в бинарниках, примеры проектов, `Alarm_EN.xml`, PDF в `Manual\`). Не мануал RL.
- **INFER** — вывод из фактов, не проверен. **WEB** — в этом проходе в сеть не ходили (мануал и локальная установка ответили на большую часть). **UNKNOWN** — ответа нет, нужна проба на железе.

**Главное предупреждение.** Проба `robot/pc_platform_probe/` (GATE-1) на реальном роботе **не запускалась**: папки `reports/` нет, `docs/handoffs/2026-11-15_day2-robot.md` §7 «Ничего не проверено на железе». Всё про поведение (тайминги, MultiTask в простое, блокировка Receive) — гипотезы.

---

## 1. Язык Lua

| Факт | Метка | Источник |
|---|---|---|
| Интерпретатор Virtual Robot Controller: строка «Delta robot language interpreter based on **Lua 5.3.1** for X3» в `VRC\X3LuaDLL.dll`. Для реального контроллера **не проверено** | LOCAL | `docs/handoffs/2026-10-14_t0.3-virtual-robot.md` |
| В ключевых словах мануала есть `goto` ⇒ Lua ≥ 5.2 | MANUAL | RL:150-200; `docs/claude/memory/reference_delta_rl_manual.md` |
| Язык называется «Robot language»; регистр важен; **необъявленные переменные глобальные**, `local` — обычная область видимости; операторы можно разделять пробелом/запятой | MANUAL | RL:60-110 (Syntax definition) |
| Имена функций — только латиница/цифры | MANUAL | RL:10027+ (8.1, 8-2) |
| Доказано работой v1 на роботе: `#`, `%`, `pcall`, `tostring`, `type`, `string.char/byte/sub`, `math.floor`, `math.sqrt`, локальные функции, таблицы, `print` | CODE | `main_actual.lua`; README пробы §«Язык» |
| `pairs`, `table.sort`, `error`, `_G` в v1 не использовались; наличие проверит проба (тест 1 `lua_info`, тест 2 `globals.txt`) | UNKNOWN | `probe.lua` шапка |
| `split(str,pat)`, `tonumber(str,base)`, `pcall(func)` — «встроенные»; `split` нестандартна для Lua (добавлена Delta) | MANUAL | RL:15600-15700 (12.4.5-12.4.7, 12-16/17) |
| Метатаблицы: системные скрипты VRC (`VRC\middleclass.lua`, `Point.lua`, `Motion.lua`…) — байткод на библиотеке **middleclass**; строка `setmetatable` есть в `DRL.lua`/`middleclass.lua`. Для **пользовательской** программы не доказано | LOCAL/INFER | grep -a по `VRC\*.lua` |
| Строка `coroutine` есть в `VRC\DRL.lua` и `VRC\MS.lua`, там же `MultiTask`. Вероятно, планировщик задач построен на корутинах; доступны ли `coroutine.*` пользователю — UNKNOWN | LOCAL/INFER | grep -a |
| `load/loadstring/dofile/require` для пользователя: мануал **молчит**; строка `loadstring` в `X3LuaDLL.dll` есть, но это не доказывает открытость глобала. Единственный документированный способ подгрузить код — `CALL("файл.lua")` | MANUAL/UNKNOWN | RL:5762-5784 (3.1, 3-2) |
| `string.format`, `table.insert/concat/sort`, `os.*`, `io.*`: мануал не перечисляет. Подсветка в `Lua.xml` содержит эти имена — это список слов редактора, **не доказательство** | UNKNOWN | `Lua.xml` |
| `os.clock()` — CPU-время, на `DELAY` стоит (нашёл сухой прогон); часы платформы — `TimerOn()/TimerRead()` | CODE | README пробы §«Сухой прогон» |
| Слово `thread` в мануале — только тип Lua в списке ключевых слов (RL:200), API потоков нет | MANUAL | RL:200 |

Вывод: ООП на метатаблицах вероятно доступен (Lua 5.3), но до пробы держать fallback (таблицы с функциями-замыканиями). Загрузка кода из строки в рантайме **не гарантирована**.

Скрипт пробы одним заходом: `_VERSION`, `type(setmetatable/load/loadstring/coroutine/string.format/table.concat/os.time/io/require/select/unpack/table.unpack)`, `math.type(1)`, `7//2`.

---

## 2. Структура программы в DRAStudio

| Факт | Метка | Источник |
|---|---|---|
| Проект = папка: `main.lua` + другие `*.lua` + `LPT.bin` + `PointFile.bin` + `UserIO.dio` + `<имя>.dprj` + `<имя>.dbps` (`RegsData.bin` в новых). Примеры: `…\DROEsolution\projectSocket\`, `Project1\` (есть `main.lua`+`sub.lua`) | LOCAL | листинг `…\DROEsolution` |
| Главная программа — `main.lua`; `CALL("RLFile.lua")` вызывает другой файл **той же папки проекта** (расширение обязательно), подпрограмма идёт с первой строки, потом возврат | MANUAL | RL:5762-5784 (3.1, 3-2) |
| Подфункции `function Имя(арг) ... end` объявляются **до** использования | MANUAL | RL:10027-10135 (8.1, 8-2) |
| `QUIT()` — остановить проект; `PAUSE()` — пауза (продолжить может только внешнее ПО/устройство) | MANUAL | RL:10949-11000 (9.1/9.2, 9-2) |
| Несколько проектов в контроллере и выбор **с ПК**: официальный C# API: `ProjectList()`, `SelectProgram(index)`, `RunProgram()`, `PauseProgram()`, `StopProgram()`, `ProjectUploadToController(index, путь)`, `DeleteControllerProjec(имя)`, `ExecutorState()`, `RebootRobot()` | MANUAL (C# API) | `…\Manual\EN\DELTA_IA-ROBOT_C#API_EN_20240131.pdf` §1.9.1-1.9.8 (стр. 49-52 PDF) |
| Выбор/переключение проектов **из Lua**: мануал не описывает | UNKNOWN | — |
| Автозапуск при включении: в RL-мануале и C# API не найден; китайский UM (`DRAStudio_UM_TC_20240509.pdf`) pdftotext не извлёк | UNKNOWN | — |
| `registerErrorHandleFile("ErrorFile.lua")` — подпрограмма вызывается автоматически при «исключении в системе» | MANUAL | RL:14160-14180 (11.5, 11-11) |
| v1 — один файл `main_actual.lua`, `CALL` не используется | CODE | grep |

Следствие: «несколько программ, переключаемых командой» — либо официальный C#/C++/LabVIEW API на ПК (Windows DLL, не Lua; загрузка проекта на ходу — поведение при работающей программе UNKNOWN), либо **режимы/таблицы внутри одной Lua-программы**, выбор по регистру Modbus.

---

## 3. Многозадачность

### AuxTasksAdd / AuxTasks (рекомендованный)

| Факт | Метка | Источник |
|---|---|---|
| `AuxTasksAdd(f1, f2, …)` — до **10** подфункций; в цикле `while 1 do AuxTasks() end`. Каждая подфункция исполняется **по 15 мс**; при следующем проходе продолжается **с места выхода** | MANUAL | RL:13530-13620 (11.2, 11-4) |
| Движение (`MovP, MovPR, MovL, MovLR, MovJ, MArc, MCircle, Lift, MArchP, MArchL, ContinueCartesianJOG`) — **только в первой функции**; остальные могут делить переменные | MANUAL | RL:13530-13560 |
| Одну подфункцию в нескольких задачах — переменные только `local` | MANUAL | RL:13700-13715 (11-5) |
| `MotionStop()` «может использоваться с Task2 в AuxTask» | MANUAL | RL:4837-4860 (1.6.3, 1-51) |
| В `pc_robot_test/robot.lua:194` есть `AuxTasksAdd(Motion, Mirror)`, но боевая v1 перешла на `MultiTask`. «AuxTasks режет по 15 мс, блокирующий MovL держит свой кусок до конца» — формулировка проекта, **замером не подтверждена** | CODE/UNKNOWN | `firmware-architecture.md:96` |

### MultiTask (obsolete, но в v1 рабочий)

| Факт | Метка | Источник |
|---|---|---|
| `MultiTask(f1, f2, …)` — до 10; пока f1 ведёт робота, остальные исполняются во время движения; планировщик кооперативный | MANUAL | RL:13611-13670 (11.2.3, 11-6) |
| Помечен **Obsolete** | MANUAL | RL:13558, 13716 |
| `while`/`WAIT` в f2..N не возвращают управление в f1; `DELAY` в них удлиняет общее время | MANUAL | RL:13716-13728 (Note, 11-6) |
| v1: «Mirror без while/WAIT/DELAY (требование MultiTask)»; `Motion()` — `while running do pcall(motion_body) end`; `Mirror()` — короткая функция, живёт **во время хода** | CODE | `main_actual.lua:27, 844, 1088-1096` |
| «Mirror в простое не крутится» — наблюдение автора, не проверено | UNKNOWN | `firmware-architecture.md:97-98` (⚑ GATE-1) |
| Ошибка (`attempt to compare nil with number`) в задаче MultiTask «крашит задачу»; v1 лечит nil-guard и `pcall` | CODE | `main_actual.lua:196-200, 1088-1096` |

### Чего нет

- API потоков (`Thread*`, `TaskCreate`, `Spawn`) в мануале **нет**. Параллельность = ≤ 10 подфункций планировщика, **движется только первая**.
- Мьютексов, семафоров, флагов событий, приоритетов нет (приоритет = порядок в списке; квант 15 мс у AuxTasks). Синхронизация — глобалы и регистры Modbus; многополевые обновления писать «флаг последним» (CODE v1).
- Точки переключения задач (на границах квантов/блокирующих вызовов или в любой точке по таймеру) для AuxTasks **UNKNOWN**; от них зависит атомарность многопольных глобалов.
- Видна ли `local` из f1 в f2 — UNKNOWN (тест 30 пробы); v1 делит состояние **глобалами** `PB_*`.

---

## 4. Коммуникация

### 4.1 Modbus

| Факт | Метка | Источник |
|---|---|---|
| Основная связь контроллера — Modbus. Пользовательские адреса: **0x1000..0x1FFF — не сохраняются** при выключении, **0x3000..0x3FFF — сохраняются** | MANUAL | RL:14423-14428 (12.1, 12-2) |
| Только целые. `"W"` — 16 бит (мануал: -32 767..32 767), `"DW"` — 32 бит, адрес чётный. `WriteModbus(0x1004,"W",123.45)` читается как 123 | MANUAL | RL:14440-14500 |
| `ReadModbus(addr,size)`, `WriteModbus(addr,size,val)`, `MultiReadModbus(addr,cnt,size)` → таблица, `MultiWriteModbus(addr,cnt,size,tbl)`; Multi* «быстрее» | MANUAL | RL:14440-14730 (12.1.1-12.1.4) |
| `WAIT(var, addr, "W"/"DW", value)` — ждать регистр, **без таймаута**; таймаут (мс) только у `WAIT(DI/DO,…)` | MANUAL | RL:5832-5913 (3.3, 3-3) |
| `WaitSignal` — Modbus-значение останавливает движение (стоп при совпадении) | MANUAL | RL:6678-6730 (4.7, 4-8) |
| Лимит блока FC16/FC3, порядок слов DW, число TCP-соединений, unit/порт — в мануале нет. v1 использует «сплошной» диапазон `0x1400..0x154B` | UNKNOWN/CODE | README пробы; `probe.lua:44` |
| VRC содержит Modbus TCP сервер (`X3Modbus.dll`: «A Modbus server is listening @»), порт неизвестен | LOCAL | handoff 2026-10-14 |
| C# API ПК: `Read/WriteModbus`, `Read/WriteMulitModbus`, пример адреса `0x3000` («зона при отключении питания») | MANUAL (C# API) | `capi.txt` 2100-2220 |
| `RSmasterRead(slave,addr,qty)`, `RSmasterWrite(slave,addr,val)` / `(slave,addr,qty,table)` — встроенный RS-485 мастер | MANUAL | RL:14751-14905 (12.2, 12-6) |
| MBC-клиент Modbus TCP: `ConnectMBC(ip,port,id)`, `SetSlaverMBC`, `SetTimeOutMBC`, `WriteMBC`, `ReadMBC` (пример к 127.0.0.1:502) | MANUAL/LOCAL | RL:14908-15360 (12.3); `…\projectSocket\main.lua` |

### 4.2 Socket (кандидат на «TCP-сервер команд»)

| Факт | Метка | Источник |
|---|---|---|
| Основан на C и «LuaSocket»; заявлены TCP и UDP, но API описан только для TCP-вызовов (UDP-функций нет) | MANUAL | RL:15360-15365 (12.4) |
| **Робот-клиент:** `Obj = SocketClass(IP, Port, Spacing, Delimiter, Cmd, Sleeptime, Timeout)`. `Spacing` (char, по умолчанию `,`) — разбиение принятого в массив; `Delimiter` (по умолчанию `\r\n`) — терминатор отправки; `Sleeptime` — пауза после **каждой** отправки (по умолчанию **0.1 с**); `Timeout` — ожидание **каждого** приёма (по умолчанию **10 с**) | MANUAL | RL:15404-15490 (12.4.1, 12-14/15) |
| `Obj:Send(x)`, `rets = Obj:Receive()` → строка или таблица (разбиение по `Spacing`), `Obj:Close()`, `Obj:CheckStatus()`, `CheckAllStatus()` → порты/статусы `Connected`/`DisConnected`/коды ошибок | MANUAL | RL:15500-15800 |
| «Строка, принятая контроллером, должна оканчиваться **CRLF**» | MANUAL | RL:15401 (Note, 12-14) |
| **Робот-сервер:** `SocketServer(port, spacing, delimiter, cmd, timeout)`; порт **3000..10000** (иначе код 0x000C); `Spacing` по умолчанию `;`, `Delimiter` `\r\n`; `Cmd` и `Delimiter` не должны совпадать; объект с `Send/Receive/CheckStatus` | MANUAL | RL:15706-15760 (12.4.8, 12-17/18) |
| **Противоречие мануала:** синтаксис `(port, spacing, delimiter, cmd, timeout)`, пример вызывает `SocketServer(Port, Spacing, Cmd, Delimiter, Timeout)` | MANUAL | RL:15716 против RL:15775 |
| Коды: 0x0002 Busy; 0x0003 send fail/disconnect; **0x0009 Freeport Connection is full** (число подключений ограничено, число UNKNOWN); 0x000C порт вне 3000-10000; 0x0010/0x0011 bind/listen failed; 0x0012 connection refused; 0x0031 данные без конечного кода | MANUAL | RL:15810-15845 (12.4.12, 12-19) |
| Пример: `SocketClass("192.168.1.150",502,",","\r\n",nil,0.3,5)`, затем `while true do rets = SocketTest:Receive() … end` — Receive в вечном цикле | LOCAL | `…\07-55…\DROEsolution\Socket2\main.lua` |
| Блокирует ли `Receive()` **весь планировщик** (включая движение), есть ли неблокирующий режим, макс. размер сообщения, число клиентов сервера, push без запроса, прямой доступ к `socket` — **UNKNOWN**. По логике MultiTask блокирующий вызов в f2 вешает f1 (INFER) | UNKNOWN | — |
| Socket в проекте **не использовался** (v1/v2 — Modbus) | CODE | `git grep` |

### 4.3 Последовательный порт и строки

- `SCM_FreePort(port, rate, protocol, mode, …)`, `SCM_Rx(port)`, `SCM_Tx(port,str)` — свободный порт; v1 так общается с ПЧ (`main_actual.lua:289-293,1105`). MC-протокол: `MC_Initialization(ip,port)` (RL 12.5).
- Строки: `split`, `tonumber` (MANUAL), `string.byte/char/sub`, `tostring`, `..` (CODE). `string.format/gsub/find` — UNKNOWN.

Вывод: единственный проверенный боем канал — **Modbus-регистры**. Socket-сервер в API есть, но «блокирующий Receive + кооперативный планировщик» — главный риск; без пробы не опираться.

---

## 5. Движение

| Факт | Метка | Источник |
|---|---|---|
| Команды: `MovP` (суставная PTP, скорость %), `MovL` (линейная, мм/с), `MovJ`, `MovMultiJ`, `MovPR/MovLR` (относительные), `Lift`, `RelToolP/L`, `MArchP/L` (арка), `MArc/MCircle` (через опорную и конечную точку; режимы `BORDER*`), `ContinueCartesianJOG` | MANUAL | RL:563-4990 (гл. 1) |
| **Цель — номер/имя точки**, не координаты: `MovP(Point + Offset(), SPD(n)+ACC(n)+DEC(n)+PASS())`. Смещение `X() Y() Z()` мм, `RX/RY/RZ()` градусы в UF: `MovP("GL_P3"+X(25)+Y(-50), SPD(100))` — рисование базовой точкой + смещениями без записи точки | MANUAL | RL:573-720 (1.1.1, 1-2/3) |
| Скорости: `SPD/ACC/DEC` в `MovP` — % (0.001..100); `SpdJ/AccJ/DecJ` — %; `SpdL` мм/с целое **1..2000**; `AccL/DecL` мм/с² (v1 ставит 25000, RL 2-8); `Override(1..100)` целое, итог = заданная × Override | MANUAL | RL:5042-5420 (2.1) |
| `Accur(HIGH/STANDARD/MEDIUM/ROUGH/MAXROUGH,"CART")` — «в позиции» (в 10/100/200/2000 раз грубее HIGH), только для команд **без** PASS; `SetAccur(ось, PUU)` | MANUAL | RL:5601-5700 (2.2, 2-12/13) |
| **Блокировка:** `Mov*` без PASS ждёт «in place»; PASS возвращает управление раньше (в примере `MovP(2,PASS()) DELAY(1) MotionStop()` строка `DELAY(1)` исполняется на ходу) | MANUAL | RL:4885-4900 (1.6.3), RL:1283-1320 (1.1.3) |
| **PASS (блендинг):** при PASS контроллер «предчитывает» и исполняет следующую строку; следующее движение **накладывается**. `PassMode("DISTANT"/"DEC"/"INPOSPASS","PLON"/"PLOFF")`; `SetOverlapDistance` мм (по умолчанию **10**, не больше расстояния между точками); `SetOverlapTime` 1..100 % целое (по умолчанию 50). Смесь MovP/MovL — только `PLON`. «Несколько точек в PASS подряд **замедляют** робота» | MANUAL | RL:1283-1560 (1.1.3, 1-9..1-14) |
| Очередь/буфер ходов: в мануале **нет**; PASS — единственный способ подать несколько ходов вперёд. Глубина — UNKNOWN. v1 гонит PASS-цепочку через пул 40-55 точек | UNKNOWN/CODE | `main_actual.lua:521-628`; `probe.lua:104` |
| Аварии планирования: `AL80C Interpretation error on buffer for motion command`, `AL82E Motion command superposition exception` (смена UF во время движения), `AL803 Motion command does not support overlay mode` | LOCAL | `Alarm_EN.xml` |
| **Стоп:** `MotionStop()` — торможение текущим `Dec*`; для резкого стопа поднять `DecL/DecJ` до максимума (рекомендация мануала); вызывать из Task2. `MotionStop("FBK")` — стоп и сброс ошибки позиции (моментный режим). `PAUSE()` — продолжает только внешнее ПО; `QUIT()` — остановка. **Resume прерванного хода в RL нет** | MANUAL | RL:4837-4860; RL:10949-11000 |
| Функциональная пауза (системные DI 2/3): `SafetyMode(1..5)`, `SafetyStatus()`; режим 1 — доделать действие, пауза, сброс DI3 `OFF→ON→OFF` | MANUAL | RL:11070-11400 (9.3/9.4, 9-3) |
| Рабочая зона: `OpenWorkSpace/CloseWorkSpace/WorkSpace` | MANUAL | RL:11401-11520 (9.5-9.7) |
| UF/TF: `SetUF/SetTF/ChangeUF/ChangeTF/GetUF/GetTF` (0..9; точка хранит свои UF/TF) | MANUAL | RL гл. 7; RL:6850 |
| Чтение позы: `RobotX/Y/Z/RZ()`, `RobotHand()`, `RobotPOS`, `RobotJ1..J6`; `RobotServoOn()/RobotServoOff()` (без Servo ON команда движения даёт аварию) | MANUAL/CODE | RL:4820-4836 (1.6.1); `main_actual.lua` |
| «В позиции» отдельной командой: не найдено в RL (у C# API есть `RobotMovingStatus`, `OperatingStatus`); v1 сама знает «движется» (Motion заблокирован в `MovL`) и публикует флаг | UNKNOWN/CODE | `capi.txt:906` |
| Пределы: `AL822/E1.3002 OVER_WORKSPACE`, `E1.3003 OVER_JOINT_LIMIT`, `E1.3009/300A DECODE_KINE_OVER_*` (проверка при декодировании — INFER), `AL815 Out of software-limit`, `AL824` | LOCAL | `Alarm_EN.xml` |
| 4-я ось в `WritePoint/ReadPoint` — **`"RZ"`**; v1 пишет `"R"` (возможная ошибка, не проверено) | MANUAL/CODE | RL:7427-7640; `main_actual.lua:501,511` |
| CVT: `CVT_ChangeMotion`, `CVT_*` (в v1 `initCVT`, `CVT_GetEncoderPulseCount`, `CVT_VelIn/Out` …). Обычный `MovL` работает и в CVT-режиме | MANUAL/CODE | RL:18090+ (гл. 14); `main_actual.lua:25-27,235-260` |
| Альтернатива «путь по списку точек» вне RL: C# API `StartContinuousMovL/PathL/EndContinuousMovL`, `StartAPIMoveFunction`; «API-режим движения **не может запускать RL**» — взаимоисключающий с Lua-программой | MANUAL (C# API) | `capi.txt:3069-3110, 3800-3860` |
| Аварии «малого линейного сегмента» (`E1.971 speed too high, distance between points too short`, `E1.976`, `E1.979`, `E1.97B`) и `RemoteTCP` (`E1.960-968`, только `MovL/MovLR/MovP/MovPR`) есть в таблице, в RL-мануале функций нет. Для рисования много мелких точек ограничение «скорость ↔ шаг между точками» реально | LOCAL/INFER | `Alarm_EN.xml` |

---

## 6. Хранение

| Что | Факт | Метка | Источник |
|---|---|---|---|
| Глобальные точки | номера **1..1000**; «во внутренней памяти», **перезаписывают** исходную; `SetGlobalPoint(Point,"GL_имя",X,Y,Z,RZ,Hand,UF,TF,JRC)` (4 оси). Префикс `GL_` нужен DRAStudio. Переживает ли перезапуск питания запись из программы — **UNKNOWN** | MANUAL | RL:6825-6990 (5.1.1, 5-2) |
| Локальные точки | **1001..31000**; не в внутренней памяти; **при остановке программы восстанавливаются исходные значения**; `SetLocalPoint/WritePoint/CopyPoint` — только для заведённых в проекте точек; имя задать нельзя | MANUAL | RL:7084-7130 (5.1.2, 5-5); RL:7372-7400, 7522-7560 |
| Генерация точек | `SetPointIndex(PointTable, Index)`, `CopyPoint(куда, откуда)`, паллеты `PalletDef/PalletP/PalletLength` | MANUAL | RL:7308-7400 (5.1.3, 5-7); гл. 6 |
| Регистры, переживающие выключение | Modbus **0x3000..0x3FFF** (≤ 4096 слов). Сохранение **не проверено** (`retain-write/check` пробы) | MANUAL/UNKNOWN | RL:14423-14428 |
| Переменные Lua | в ОЗУ, при остановке программы теряются (INFER). Лимит ОЗУ RL: аварии `EC025 Out of memory` («Optimize the use of DRL memory»), `EC027 Memory for RL is not enough`; **размер UNKNOWN** | LOCAL/INFER | `Alarm_EN.xml` |
| Файлы из Lua (`io.open`) | мануал не описывает; единственный файловый вывод — UserLog (§7). Проект подменяют снаружи (C# API `ProjectUploadToController`) | UNKNOWN/MANUAL | RL:14180-14280 |
| Где держать сценарий с ПК | (а) 0x1000..0x1FFF (≤ 4096 слов, теряется при выключении; v2: `SC_BUF = 0x1400`, 55 точек); (б) 0x3000..0x3FFF (держится, не проверено); (в) глобальные точки 1..1000 (UNKNOWN); (г) загрузка проекта через C# API | INFER | — |

Объём: точка (X,Y,Z,RZ ×0.1) = 4 слова `W` ⇒ ≤ ~1000 точек в 4096 словах. `"W"` знаковый 16 бит: ±3276.7 мм при 0.1 — для SCARA хватает; для шага 0.01 мм нужен `DW`.

---

## 7. Ввод-вывод, время, журнал

| Что | Факт | Метка | Источник |
|---|---|---|---|
| Цифровой IO | `DI(n)`, `DO(n,"ON"/"OFF")`, `ExtDI/ExtDO`, `WaitDI`, `SyncDO` (выход во время движения), `WAIT(DI/DO,idx,ON/OFF,timeout_мс)` (можно таблицей). Имена IO нужно завести на странице IO в UI | MANUAL | RL:6029-6700 (гл. 4); RL:5828-5913 |
| Внешняя ось/ПЧ | `ExtServoOn/ExtMovJ/ExtMotionStop/ExtSetHome`; ПЧ — `SCM_*` (CODE v1) или `RSmasterRead/Write` (не проверено) | MANUAL/CODE | RL:11581-11850 (10.2) |
| `DELAY(s)` | секунды, минимум 0.001, дробные; в MultiTask `DELAY` в f2 удлиняет общий цикл | MANUAL | RL:5785-5827 (3.2); RL:13716-13728 |
| Время | `TimerOn()` / `TimerRead()` — мс, **один** таймер (INFER). Календарного времени в мануале нет. Читается ли `TimerRead` из Mirror на ходу — тест пробы | MANUAL/UNKNOWN | RL:5917-5985 (3.4/3.5) |
| Журнал | `print(data)` → **UserLog** контроллера (и Output DRAStudio): строка **до 128 символов** (лишнее отбрасывается); `SetUserLogSize(5..512)` КБ (по умолчанию 512); `SetUserLogToUSB("имя.txt/csv")` (FAT32); просмотр в «User Log» DRAStudio | MANUAL | RL:14185-14260 (11.6, 11-12/13) |
| Стоимость `print` | UNKNOWN (не печатать в Mirror) | UNKNOWN | — |

---

## 8. Ошибки и аварии

| Что | Факт | Метка | Источник |
|---|---|---|---|
| Ошибка Lua в основной программе | что делает контроллер (стоп проекта?) в мануале **не описано**; `registerErrorHandleFile` вызывается «при исключении в системе» — какие именно (Lua или движение) UNKNOWN | MANUAL/UNKNOWN | RL:14160-14180 |
| Ошибка в задаче MultiTask | «крашит задачу»; защита — `pcall` внутри функции задачи | CODE | `main_actual.lua:198-200, 1088-1096` |
| `pcall` | в мануале форма `pcall(func)`; v1 вызывает `pcall(motion_body)`. Ловит ли `error(таблица)` — вопрос пробы | MANUAL/CODE | RL:15685; README пробы |
| Аварии | `ALxxx` (привод), `E1.8xx/E1.3xxx` (кинематика), `EC0xx` (RL); в `Alarm_EN.xml` 255 записей. `AL802 Give motion command when the alarm occurs` → «click reset» | LOCAL | `Alarm_EN.xml` |
| Сброс аварии из программы | в RL-мануале функции **нет** (поиск `ResetAlarm/ClearAlarm` пуст). С ПК: C# API `ResetAlarm()`, `HasAlarm()`, `GetAlarmCodes()`, `MonitorAlarmCode()` | UNKNOWN (RL) / MANUAL (C# API) | `capi.txt:1935` |
| Е-стоп/пауза | системные DI 2/3 (пауза `DI2 OFF`, сброс `DI3 OFF→ON→OFF`), `SafetyMode(1..5)`, `SafetyStatus()` | MANUAL | RL:11070-11400 |
| Прочее | `WA004 RL Stop error — Check RL command is correct` | LOCAL | `Alarm_EN.xml` |

---

## 9. Ограничения, формирующие дизайн

1. **Движется только первая функция** планировщика (AuxTasks/MultiTask); остальные ≤ 9 — IO, чтение, телеметрия, стоп. (MANUAL)
2. **Потоков, мьютексов, семафоров, приоритетов нет.** Кооперативные подфункции, квант 15 мс у AuxTasks, возобновление с места выхода. Синхронизация — глобалы и Modbus; многополевые обновления «флаг последним». (MANUAL/CODE)
3. `MultiTask` obsolete, но в v1 он единственный, чей f2 работает **на ходу**; `AuxTasks` — кандидат, блокирует ли `MovL` свой квант — UNKNOWN (ключевой вопрос пробы). Риск исчезновения `MultiTask` — `plan.md:171`.
4. **В f2..N нельзя `while`/`WAIT`/`DELAY`/блокирующие вызовы** (MANUAL + CODE). Блокирующий `SocketServer:Receive()` в f2 вероятно вешает движение (INFER).
5. **TCP-сервер** `SocketServer(порт 3000..10000)` существует, но неизвестны: блокировка Receive, число клиентов, буфер, push, порядок параметров Cmd/Delimiter (мануал противоречив). Базовый проверенный канал — **Modbus-регистры**.
6. **Загрузка кода в рантайме** (`load/loadstring/dofile/require`) не документирована. Документирован `CALL("файл.lua")` из папки проекта. «ПК шлёт Lua-скрипт» нереалистично; «ПК шлёт **данные** (точки/опкоды) + интерпретатор в прошивке» осуществимо.
7. **Цели — только точки + смещения** (`MovP(P+X()+Y())`). Произвольные координаты — записать точку (`WritePoint/SetGlobalPoint/SetLocalPoint`) или смещение от базовой. Локальные 1001..31000 нужно заранее завести в проекте, сбрасываются при остановке программы; глобальные 1..1000 переписывают память.
8. **Непрерывный путь** = цепочка ходов с `PASS()` + `PassMode`/`SetOverlap*`; подряд PASS замедляет; смесь MovP/MovL — `PLON`; близкие точки на скорости → `E1.971`-подобные ошибки; глубина PASS-очереди UNKNOWN. Стоп цепочки: `MotionStop()` + проверка флага после каждого хода.
9. **Стоп:** `MotionStop()` текущим `Dec*`; для резкого сначала поднять `DecL/DecJ`; из f2. Продолжить прерванный ход нельзя.
10. **Хранение сценария:** ОЗУ (теряется при остановке программы), 0x1000..0x1FFF (теряется при выключении), 0x3000..0x3FFF (не проверено), глобальные точки (UNKNOWN). Файловой записи из Lua нет. Лимит ОЗУ RL UNKNOWN.
11. **Несколько программ:** переключение — C# API (`SelectProgram/RunProgram`, Windows DLL, API-режим вытесняет RL); в Lua — режимы/таблицы в одной программе. Автозапуск UNKNOWN.
12. **Ошибки:** сброс аварии из RL не найден; ошибка в задаче «крашит» её ⇒ каждую функцию задач в `pcall`; `print` ≤ 128 символов; журнал ≤ 512 КБ.
13. **ООП/юнит-тесты:** метатаблицы вероятны (Lua 5.3), но держать fallback. Чистая логика — на ПК в Lua 5.1/5.4 (`lupa`, как `dry_run.py`), платформа за интерфейсом-заглушкой (`robot/v2/harness/fake_dras.py` — в плане, ещё нет). 5.3 лежит между 5.1 и 5.4 (целые, `//`): тестировать и на 5.3.
14. **Часы:** `TimerRead()` (мс), `os.clock()` не годится. Один таймер.
15. **Modbus:** `W` знаковый 16 бит; `DW` с чётным адресом; порядок слов и размеры блока — проба.
16. **«Движется/в позиции»:** запроса в RL нет, публикует сама программа.

---

## 10. Что оставил открытым / ненадёжным

- **Ничего не измерено на железе.** Критичные UNKNOWN: (1) блокирует ли `SocketServer:Receive()` планировщик; (2) крутится ли f2 в простое и в `AuxTasks`; (3) где переключаются задачи; (4) `load/loadstring/coroutine/setmetatable` у пользователя; (5) сохранение 0x3000+ и `SetGlobalPoint` после выключения; (6) лимит ОЗУ RL; (7) глубина PASS-очереди.
- **Lua 5.3.1** — по строке в DLL виртуального контроллера (handoff 2026-10-14), не по реальному контроллеру; версия прошивки реального робота неизвестна.
- **Мануал контроллера (железо) и пользовательский UM DRAStudio (китайский)** не прочитаны (pdftotext не извлёк китайский текст): там могут быть автозапуск, переключение программ, лимиты проекта.
- **RL читан выборочно**: гл. 1, 2, 3, 5.1, 8.1, 9, 11, 12.1-12.4 + 12.2; гл. 4, 5.2/5.3, 6, 7, 10, 12.5-12.6, 13, 14 — только по оглавлению/выборке. Номера строк `full_text.txt` приблизительны (±15). По рекомендации координатора таблицы (сигнатуры, диапазоны, коды) стоит сверить по PDF-страницам `source.pdf` — **не сделано**: полный текст таблиц Socket (12.4) и PASS я брал из `full_text.txt` без сверки с PDF.
- Вывод про корутины/метатаблицы из grep -a по байткоду VRC — косвенный: строка в скомпилированном файле не равна доступности пользовательской программе.
- C# API и аварии читались из PDF/XML версии 07.62; на старой прошивке набор функций может быть меньше.
- Веб не использовался; вопрос «исполняет ли Virtual Robot Lua и открывает ли Modbus-порт для ПК» остаётся открытым (handoff 2026-10-14).
- Вопросы, переживающие задачу, надо внести в `docs/claude/OPEN_QUESTIONS.md` — я файл не трогал.

---

## 11. Привод и ПЧ (кратко)

Сервопривод руки — внутри контроллера Delta; пользовательский доступ — через RL/C# API, не через ASD-MS напрямую. Мануал `asd-ms-um-en-20161230` (приводы ASD-MS) цитируется только по `cheatsheet.md`, полностью не читан.

| Что | Факт | Метка | Источник |
|---|---|---|---|
| Servo ON/OFF руки | `RobotServoOn()` / `RobotServoOff()` (RL); C# API `ServoOn()/ServoOff()/ServoState()`. Без Servo ON команда движения даёт аварию | MANUAL/CODE | RL:4820-4836 (1.6.1/1.6.2); `capi.txt` список функций |
| Аварии привода и сброс | `ALxxx` в `Alarm_EN.xml`; у привода ASD-MS сброс аварии — DI `ARST` (по фронту) или запись 0 в P0-01 (Modbus 0002H); `SON` (0x01) — Servo ON по уровню. Сброс аварии руки из RL не найден; с ПК — C# API `ResetAlarm()` | MANUAL (cheatsheet)/LOCAL | `asd-ms-um-en-20161230/cheatsheet.md:99,190-191`; `Alarm_EN.xml` |
| ПЧ конвейера (INVT Goodrive20): управление по Modbus RTU/RS-485 (порт робота `SCM_FreePort`, код v1) | CODE/MANUAL | `main_actual.lua:158-166,1105`; `goodrive20-series-inverter-v15.md:68-110` |
| Регистры ПЧ: `2000H` команда (0001 вперёд, 0002 назад, 0003/0004 толчок, **0005 стоп, 0006 выбег/аварийный, 0007 сброс аварии**, 0008 стоп толчка); `2001H` задание частоты (×0.01 Гц); состояние `2100H` (0001/0002 ход, 0003 стоп, **0004 авария**), `2102H` код аварии, `3000H` частота выхода, `5000H` текущий код аварии. Для управления по связи: P00.01=2, P00.06/07=8 | MANUAL | `goodrive20-series-inverter-v15.md:68-110` (стр. 108) |
| Параметры связи ПЧ: P14.00 адрес (1-247), P14.01 скорость (по умолчанию 19200), P14.02 формат (по умолчанию E,8,1), P14.03 задержка ответа (5 мс), **P14.04 таймаут связи (0 = выкл; иначе ошибка CE)**, P14.05 действие при ошибке связи | MANUAL | `goodrive20-series-inverter-v15.md:48-54` |
| Поддерживаемые коды Modbus ПЧ: 03H чтение, 06H запись одного регистра (полный список не снят) | MANUAL | `goodrive20-series-inverter-v15.md:121+` |
| Управление ПЧ **не** по DI/DO в v1: стоп/ход/сброс идут словами `2000H` | CODE | `main_actual.lua:346-370` |

Для прошивки: ПЧ надо опрашивать в простое (RS-485 требует `DELAY`, в f2 запрещён); `P14.04` как аппаратный сторож связи; стоп ПЧ (0005) при старте — как в v1.
