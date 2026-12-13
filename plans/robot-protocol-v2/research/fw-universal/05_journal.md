# 05. Единый журнал: что он ждёт от драйвера прибора (для событий и логов прошивки)

Дата сверки: 2026-12-07, `main` = `02bdb8389`. Только чтение; код не менялся. Ссылки `contract/...` — в
`plans/2026-11-27_journal-unified-service/` (дальше `J/`). qex недоступен: везде `git grep`/`Read`.

## 1. Журнал в одном абзаце

Единый сервис журнала — пакет `Services/journal/` (`interfaces.py`, `journal.py`, `wiring.py`, `command_events.py`).
На процесс один `IJournal`, его сшивает фреймворк (`bind_process`, `J/contract/seam.md`). Хранилище подключается по
порту (`IJournalStorage`): SQL-файлы `data/documents.db` (`main`, `sync`: вердикт, аудит) и `data/journal_hot.db`
(`hot`, `queued`: `device_command`, `user_action`, `command_refusal`, `command_unknown`) — паспорта в
`multiprocess_prototype/backend/config/system.yaml:70-120`. Продюсер пишет так (`Services/journal/interfaces.py:714-760`):
`journal_of(services).record("device_command", "admit", op=..., subject=..., job_id=..., ...) -> seq` (0 = не принято)
или `append(dict)`/`append_records(list)` (пачка, на потоке вызывающего, мимо очереди; `J/contract/write.md:20-31`).
Если сток не подключён, `journal_of`/`current_journal()` отдаёт `NullJournal` (`Services/journal/wiring.py:451-471`,
записи молча не пишутся, счёт `dropped`).

**Конверт v1** — 28 полей (`J/contract/envelope.md:9-17`, `interfaces.py:32`): `v, journal, ts, process, source, boot, seq,
event, level, level_no, repeats, node, summary, origin, author, author_check, author_verified, subject, subject_kind, op,
job_id, ref_seq, outcome, reason_code, reason, dur_ms, data, group`. Ставит библиотека (писатель не перекроет): `v`,
`process`, `boot`, `seq` (свой на `(process, boot, journal)`, с 1 без пропусков), `repeats`, `node`, `author_check`.
Ставит писатель: `ts` (иначе время приёма; `ts` старше 7 сут или дальше 5 мин в будущем заменяется временем приёма,
`system.yaml:79-80`), `source`, `event`, `level`/`level_no` (OTel: DEBUG 5, INFO 9, WARNING 13, ERROR 17, CRITICAL 21),
`summary`, `origin`, `author`, `subject`/`subject_kind`, `op`, `job_id`, `ref_seq`, `outcome`, `reason_code`, `reason`,
`dur_ms`, `data`. Чужие ключи верхнего уровня уходят в `data`; **свой `seq` писателя тоже уходит в `data["seq"]`**
(`envelope.md:25-26`), поэтому seq прошивки нельзя класть в поле `seq`.

**Словари.** `event`: `admit`, `refuse`, `outcome`, `link`, `change`, `verdict`, `audit`, `action` (`design.md:63`);
`outcome` ∈ `done|failed|cancelled|unknown` (`interfaces.py:159-162`); `origin` ∈ `gui|backend_ctl|system|line|""`
(`envelope.md:128-136`); `ref_seq` у `outcome` = `seq` допуска **того же журнала** (`design.md:73`). `reason_code`
сегодня — плоские коды `refused_by` (`key_missing`, `executor_busy`, `system_stopping`, `unknown_command`, `unknown`,
`preempted`, `running`), словарь F3 (`multiprocess_framework/modules/process_module/health/codes.py`, 24 кода; грамматика
`[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){0,3}`, <=64 знака; `plans/2026-11-30_device-signal-foundation/tasks/F3.md:12-40`).
Коды приборов в framework не кладутся: «их объявляет драйвер» (F3 Д3). Корреляция: `job_id` (строка, «номер задания
заказчика»), `ref_seq` (int), `trace_id` как поля конверта **нет** (ключ `correlation_id` в `journal.read` отбрасывается,
`J/contract/mcp.md`, раздел `journal.read`); при нужде — в `data`.

**Группы.** `group` — путь через точку; правила `classify` в `system.yaml:112-117`: `journal: device_command` -> `devices`;
`op: [get_all_devices, robot_point_list]` -> `devices`. Свою группу писатель может дать подсказкой (`device.robot.motion`
годится, `groups.md:36`), но каталог должен её знать.

**Лимиты и срок** (`system.yaml:90-93`, `J/contract/write.md`, `limits.md`): `device_command` — `queued`, очередь 4096,
`retry` 3 (паузы 0.05/0.2/0.8 с), срок 7 776 000 с (90 сут), потолок 500 000 строк, `protected: true`,
`exclude_ops: [get_telemetry, jog_hold]`, `collapse_events: [refuse]`. `data` <= 8192 байт, иначе
`{"_truncated": true, "_bytes", "_head"}` (`envelope.md:30-31`); глубина `data` <= 32. Схлопывание: только событие из
`collapse_events`, ключ серии `(journal, event, subject, op, reason_code, reason, origin, author, outcome,
author_check)`, до 64 серий, `collapse_sec=60`, `admit`/`outcome` не схлопываются никогда (`NEVER_COLLAPSED`,
`interfaces.py:199`), `append_records` не схлопывает (`write.md:101-110`). Цена `record` на потоке: 40-57 мкс по замеру Fable
(проектное 15-30 мкс, `limits.md`, раздел «Команды и наблюдатель»; `design.md:467`). Жёсткое падение процесса в первые
~0,1 с после `queued`-записи теряет её (`limits.md:9-11`).

**Чтение.** `backend_ctl` MCP-инструменты `journal` (чтение) и `journal_admin` (`journals`, `flush`, `purge`, `record`),
команды `journal.read`/`journal.journals`/`journal.flush`/`journal.purge`/`journal.record` (`J/contract/mcp.md`).
`journal.read` отбирает по `where` (поля конверта: `op`, `reason_code`, `origin`, `subject`, `process`, `ts`,
`group` с `prefix`; `data` в условии не годится — брак `bad_field`, `groups.md:59`), курсор `after`, страница <= 1000
записей / 1 МиБ. Окно «Журналы» (раздел «Команды приборов») читает те же страницы (`screen.md:9-11,43`).
`journal.record` из MCP пишет только объявленный и не защищённый журнал; `device_command` защищён -> `protected`
(отказ), значит записи прошивки в него пойдут только из кода хаба, не из MCP.

## 2. Что подключено для приборов сегодня и что запланировано

**Подключено в `main` (проверено `git grep`):**
- Сам сервис, хранилища, паспорт `device_command` в `system.yaml:90-93`, группа `devices`, колонки окна.
- Наблюдатель команд `CommandManager` (задачи 1.7, 1.3c, 1.3e, 1.3f, 1.3g, DONE): отказы **до обработчика** любой
  команды (`key_missing`, отказ исполнителя `executor_busy`/`system_stopping`/`preempted`, `unknown_command`) пишутся
  в `command_refusal`/`command_unknown`, либо в журнал из `metadata["observe_tag"]` команды
  (`Services/journal/command_events.py`; `multiprocess_framework/modules/command_module/core/command_manager.py:979`).
  `origin` — вход (`gui`/`backend_ctl`/`system`), `author` — отправитель.
- **Эмиттеров прибора нет:** `git grep -iE "journal_of|current_journal|device_command|observe_tag|Services\.journal"
  -- Services/device_hub Plugins/hub Services/robot_comm Plugins/io` вне тестов — 0 совпадений. Хаб и драйвер робота
  в журнал сегодня не пишут вообще. Команды хаба регистрируются без `observe_tag`, поэтому их отказ до обработчика
  уходит в `command_refusal` (default), а не в `device_command`.
- Драйвер сегодня выводит события так: `logger.warning(...)` (`get_std_logger`, `Services/device_hub/drivers/base.py:25-30`,
  `robot_driver_v2/driver.py:489-860`) и `devices.state.<id>.last_error` (`driver.py:730,850-859`); ошибки прошивки
  читаются `client.poll_errors()` — **по одному последнему событию** с `missed` (`Services/robot_comm/core/client_v2.py:222-229,760-778`):
  кольца событий у прошивки нет. Есть и свой **журнал обмена** `ExchangeLog` (кольцо 2000 строк, `seq`, `t`, `side`, `text`,
  `Services/device_hub/drivers/exchange_log.py:1-45`; операции `exchange_log_get/set`) — он НЕ журнал сервиса:
  «сырой обмен робота» явно вне объёма (`J/plan.md`, раздел Out of scope), строки уходят в `logger_module`.

**Запланировано, не сделано (`J/plan.md:79-84`, `design.md:285`, `device-signal-foundation/plan.md:60-96`):**

| Задача | Суть | Статус | Блокер |
|---|---|---|---|
| J 4.1 | хаб: `admit`/`refuse` до драйвера, `outcome` с `ref_seq`, `observe_tag="device_command"`, `reason_code` из F3, путь общий для робота и ПЧ; F9: `status:error` не считается успехом | BLOCKED | `plugin.py` хаба занят; порядок: 2.15c+2.15f(DONE, R215) -> F1a -> F1t -> 4.1 -> 4.4 -> N7 -> F7a -> F7b -> F8 |
| J 4.2 | `robot_io` (`Plugins/io/robot_io/plugin.py`): сохранять `job_id`, ставить `origin="line"` | BLOCKED | зависит от 4.1 |
| J 4.3 | `unknown` при смене `boot`/потере курсора (таблица §9 `docs/reports/2026-11-26_robot-device-architecture.md`) | DEFERRED (после 1.0) | до неё открытое задание без исхода и в «уложено» не считается |
| J 4.4 | `link`: запись на каждую смену состояния связи (`subject`=прибор, `data.from/to`, `reason`), писатель — автомат связи в `BaseDeviceDriver`, журнал `queued`, тик не ждёт | BLOCKED | 4.1 и LK1 (словарь `LinkState`, PENDING) |
| DSF F3 | словарь кодов (24) | DONE | — |
| DSF F8 | `bad_args` в точке допуска 4.1: `refuse` с `reason_code="bad_args"`, драйвер не вызван, `robot_stop` HARD всё равно проходит | PENDING | после F7b, F8f, 4.1 |
| DSF F5 | `origin` у `CommandRef` (кнопка условия) | PENDING | — |
| DSF F1c | `preempts` в `CommandManager`, `refused_by="preempted"` | DONE | пишет наблюдатель сам |
| J 5.5 | действия пользователя (`user_action`) | BLOCKED | «серво» |
| J 5.7 | камеры в журнал | DEFERRED (2.0) | — |

Из after-1.0 к роботу прямо относится только 4.3. В 2.0: `report_error` (инциденты) пишет основа, не журнал (решение CTO,
`tasks/4.4.md`, OUT OF SCOPE). Запись и повтор `backend_ctl`, flight-дамп вне объёма.

Владелец требует единый механизм журнала для всех приборов («у всех устройств — один механизм наблюдаемости и журнала»,
`docs/reports/2026-11-27_journal-owner-requirements.md`) и «журнал видит и помнит всё, помечать, а не выбрасывать»
(память `project_journal_records_everything_marked.md`: защищать от шторма схлопыванием и потолками, не молчанием).

## 3. Требования к пути робота

**Кто маппит.** План однозначен: в журнал пишет **хаб** (`Plugins/hub/device_hub/plugin.py`, точка допуска `_kind_call`/
`_driver_call`, `plugin.py:1059-1083` в `main`), один код для всех видов приборов; `link` — общая основа драйверов
(`BaseDeviceDriver`). Сам драйвер робота (`Services/device_hub/drivers/robot_driver_v2`) журнал сегодня не получает и
не знает (в `BaseDeviceDriver` нет `services`). Событие прошивки (асинхронная ошибка, лог) поэтому нужно прогнать: прошивка
-> клиент (`poll_errors`/новый разбор кольца) -> драйвер (формирует dict записи) -> хаб (пишет `journal_of(...).record`).
Предложение (в плане не решено, вынести в стадию 0 4.1/4.4): драйвер отдаёт хабу очередь «событий прибора» (dict'ы по
Dict at Boundary), хаб одной точкой пишет их в журнал; Services -> Services импорт `Services.journal` из драйвера слои
не запрещают (правила sentrux `Services/* -> framework/` разрешены; запрет только вверх), но драйвер остаётся без
зависимости от конкретного журнала, если события идут через хаб. Не проверено, что sentrux не ругается на
`Services.device_hub -> Services.journal` (правило не найдено, не прогонялось).

**Что должно попасть в `device_command` (из плана) и с какими полями:**

| Событие | `event` | Поля |
|---|---|---|
| команда допущена хабом (до драйвера) | `admit` | `subject`=id робота, `subject_kind`="device", `op`, `origin`/`author` (из сообщения, не из `data`), `job_id`, `data`={args кратко} |
| команда отклонена допуском (ручной режим, `bad_args`, пауза) | `refuse` | `reason_code` из F3, `reason` текст; схлопывается |
| итог команды | `outcome` | `ref_seq`=`seq` допуска, `outcome` done/failed/cancelled/unknown, `dur_ms`, `reason_code` (для `failed`: errno прошивки) |
| стоп (SOFT/HARD/HALT) | `admit`/`outcome` как у любой команды `op=stop` | `data.level`; стоп никогда не отклоняется (RED `test_stop_never_refused`, `4.1.md`) |
| серво вкл/выкл | `admit`/`outcome`, `op=servo` | `data.on` |
| авария (асинхронная ошибка прошивки) | в плане **нет события** (`report_error` — инцидент основы, не журнал) | требует решения владельца |
| старт/конец программы | в плане нет | см. §4 |
| смена связи | `link` | `subject`, `data.from`, `data.to`, `reason` (4.4) |

**Серьёзность:** `level`/`level_no` писателя; отказы и неудачи — WARNING (13), ошибки прошивки E_WDG_TIMEOUT/
E_MOTION_FAULT/E_INTERNAL — ERROR (17); телеметрия и штатные `done` — INFO (9).

**Лимиты, важные при потоке строк (рисунок = тысячи ходов):**
1. `exclude_ops` в паспорте — **фильтр писателя**: журнал его не применяет, писатель обязан читать
   `passport("device_command")["exclude_ops"]` и такие операции не писать (`write.md:21`, `design.md:195-196`).
   Сегодня исключены `get_telemetry`, `jog_hold`; `draw_*`/`move` в списке нет.
2. `admit`/`outcome` не схлопываются (на них ссылается `ref_seq`): тысяча ходов = 2 тыс. записей. Потолок 500 000 строк
   на ВЕСЬ журнал `device_command` (общий для всех приборов), вытеснение старейших; очередь 4096, переполнение — потеря
   (`dropped_queue` в сводке), не блокировка.
3. Правило владельца: не выбрасывать молча. Поэтому для программы/рисунка писать **одну** пару `admit`/`outcome` на
   задание (программу целиком, `job_id` = номер задания), а ходы внутри — не отдельные записи `device_command`, а
   счётчики в `data` итога (`moves`, `lines_logged`, `err_count`), либо отдельный журнал со своим потолком
   (правило «шумный поток — свой журнал, потолков по группам нет», `groups.md:17-19`; новый журнал — одна запись паспорта,
   `plan.md` цель 8). Строки лога прошивки (`print`, <=128 знаков UserLog, `04_platform_facts.md:181`) в `device_command`
   не лить.
4. Пачка: `append_records` — на 1000 записей порядка 5-6 пачек вместо 1000 `append` (замер CTO: 7795 мс против 59 мс),
   но пачка не схлопывает и идёт мимо очереди на потоке вызывающего — вызывать с потока хаба, не с тика драйвера.
5. Поток тика драйвера не должен ждать хранилище: журнал `queued` (`4.4.md`, RED `test_tick_not_blocked_by_journal`).
6. Журнал бросил — команда всё равно выполнена (`4.1.md`, RED `test_journal_failure_does_not_drop_command`).
7. `data` <= 8 КиБ: дамп кольца прошивки целиком в запись не класть.

## 4. Рекомендации по формату записи события/лога прошивки (чтобы драйвер маппил 1:1)

Исходя из конверта и текущего канала ошибок (одно последнее событие + `missed`, `client_v2.py:760`), кольцо в прошивке
должно позволять драйверу восстановить поток без потерь и честно показать потерю. Рекомендую запись фиксированной
ширины (слова Modbus; точная раскладка — задача протокола, здесь только состав полей):

| Поле прошивки | Куда в журнале | Зачем |
|---|---|---|
| `ev_seq` (монотонный, 16-32 бит, с 1; пропуск = потеря в кольце) | `data["fw_seq"]` (не в `seq`: это поле библиотеки), потеря -> запись-сводка с `repeats`/`data.missed` | драйвер читает курсором `after=ev_seq` и видит дыру; зеркало `ERR_EVT`/`missed` |
| `boot_id` / счётчик перезагрузок прошивки (в начале кольца или в каждой записи) | `data["fw_boot"]`; смена -> `link`/`change` + `outcome=unknown` открытым заданиям (J 4.3) | библиотечный `boot` — это запуск процесса ПК, не прошивки |
| `t_ms` (монотонный мс прошивки, 32 бит; опорная пара «мс прошивки <-> время ПК» при каждом чтении) | `ts` = время ПК с поправкой (окно допустимого `ts` 7 сут назад/5 мин вперёд, иначе подменяется); исходное `data["fw_ms"]` | журнал упорядочивает по `ts` и `pos`; монотонные часы на Windows шагают 15,6 мс — разности < 100 мс на сетку (память `project_monotonic_resolution_windows.md`) |
| `level` (0 debug … 4 critical) | `level`/`level_no` (OTel 5/9/13/17/21) | единая шкала для окна и фильтров |
| `code` (числовой, из того же словаря, что `ERR`/E_*, `delta_v2.yaml:548-564`) | `reason_code` = плоский код в грамматике F3 (`motion_fault`, `wdg_timeout`, ...), число — в `data["fw_code"]` | код должен быть в словаре F3/драйвера; `reason` — текст `ERR_TEXT` на ПК |
| `cmd_seq` (seq команды mailbox, 1..65535, 0 запрещён) | `job_id` (строка `"<device_id>:<seq>"`, т.к. в v2 отдельного `job_id` нет, `03_pc_driver.md:115`) и `ref_seq` у исхода — это seq допуска `admit` в журнале, не seq прошивки | связывает событие прошивки с `admit`/`outcome` хаба |
| `job_id`/`prog_id` (id программы/рисунка) | `job_id` | один `admit`/`outcome` на программу |
| `arg0..arg2` (2-3 слова на запись, смысл по `code`) | `data["fw_args"]=[...]` | компактно, укладывается в 8 КиБ; расшифровка (`rval0` — причина, как у `E_RANGE`) на стороне драйвера |
| `kind` (cmd_start/cmd_done/cmd_err/stop/servo/alarm/prog_start/prog_end/log) | `event` (`outcome`, `refuse`, `change`, `audit`…) и `op` | журнал различает `event`; произвольные новые имена допустимы, но фильтры окна знают только заявленные |

Правила для прошивки: (1) кольцо фиксированной ёмкости, запись не блокирует движение, переполнение перезаписывает
старейшую и увеличивает счётчик `lost`; (2) читать курсором `ev_seq` блоком <= N записей за опрос (иначе опрос заедает
шину); (3) `ev_seq` пишется последним в записи (маркер, как `RES_SEQ`); (4) строка `print` (UserLog <=128 знаков) в кольцо
не идёт — только структурные события; текстовые подробности остаются в журнале обмена драйвера; (5) уровни `debug` по умолчанию
выключены в прошивке (рисунок = тысячи ходов), включаются параметром; (6) `cmd_done`/`cmd_err` дублируют `TLM_DONE_SEQ`/`TLM_ERR_SEQ`
для совместимости, кольцо — надстройка, а не замена.

Что писать **в журнал** из этого потока: события уровня >= WARNING и границы команд/программ (`cmd_done`/`cmd_err`,
`prog_start`/`prog_end`, `stop`, `servo`, `alarm`, смена `boot`); уровни INFO/DEBUG — только в журнал обмена или
`telemetry`, а не `device_command`.

## 5. Горячие файлы в неслитых ветках

`git diff --name-only main...<ветка>` по путям журнала/хаба/драйвера (на 2026-12-07):

- `feat/kimi-servo` (175 файлов, +14 594): **трогает `Plugins/hub/device_hub/plugin.py`** (точка допуска 4.1),
  `Plugins/hub/device_hub/DECISIONS.md` и 7 тестов хаба, `Services/device_hub/drivers/base.py`,
  `drivers/robot_driver_v2/driver.py`, `drivers/robot_driver_v2/park.py`, `Services/device_hub/spi.py`,
  `Services/device_hub/DECISIONS.md`/`README.md`/`docs/adr/ADR-DH-016.md`, тесты `Services/device_hub/tests/`
  (`test_safe_stop_*`, `test_spi_contract.py`, `test_robot_v2_draw.py`),
  `multiprocess_framework/modules/command_module/{core/command_manager.py,interfaces.py,README.md,DECISIONS.md}`
  (F1p-R; `command_manager.py` общий с наблюдателем журнала, сборка `ctx`), `process_module/generic/plugin_orchestrator.py`,
  `worker_module/keyed_executor.py`. Файлов `Services/journal/` и `Services/robot_comm/` нет. Это именно те файлы, куда
  придут 4.1/4.4 и изменения прошивочного драйвера: конфликт обязателен.
- `docs/servo-review` (51 файл, только `plans/`/`docs/`): правки планов `device-signal-foundation` (F1a, F1g, F1o, F1p-R, F1s, F8,
  LK1, N7, RIO1, `signals-io.md`, `design.md`); кода нет. Журнальные места: `design.md` (порядок 4.1/4.4), `tasks/F8.md`,
  `tasks/LK1.md`. Эти тексты могли поменять порядок и границы 4.1/4.4 — прочитать перед стадией 0.
- `feat/kimi-journal`, `feat/run-state-2-15-servo-ready`, `fix/robot-servo-intent`: пересечения с путями журнала/хаба/драйвера
  относительно `main` не найдены (diff по фильтру пуст).
- Очередь правок `plugin.py` по плану: R215 (DONE) -> F1a -> F1t -> журнал 4.1 -> 4.4 -> N7 -> F7a -> F7b -> F8
  (`device-signal-foundation/design.md:64`); один писатель на файл.

## 6. Что я оставил открытым / ненадёжно

- Не открывал `Services/journal/journal.py` (2444 строки) целиком: поведение переполнения очереди (какая запись
  вытесняется — новая или старая) и точная цена записи взяты из текстов контракта, не воспроизведены.
- Не проверял, как хаб получает `services` (`ctx.services`/атрибут плагина) для `journal_of(services)`: в `plugin.py`
  на `main` ссылок на `services` не нашёл (`git grep`), способ — вопрос к стадии 0 задачи 4.1.
- Правила sentrux на импорт `Services.device_hub -> Services.journal` не прогонял.
- Памяти `docs/claude/memory/*` про журнал читал выборочно (`project_journal_records_everything_marked`,
  `project_journal_read_access`, `feedback_shared_store_row_cap_evicts_rare_kinds`, `project_robot_view_as_display_service`);
  остальные 20+ файлов по тегу `journal` не открывал.
- Плана событий «авария / старт-конец программы / соединение» для робота в журнале нет, кроме `link` (4.4) и пары
  `admit`/`outcome` (4.1): что считать журнальным событием аварии (`E_MOTION_FAULT`, `E_ZONE_TRIP`) — решение владельца/CTO,
  в планах не найдено. Таблица §3 для этих строк — моё предложение, не договор.
- Точная раскладка кольца событий в Modbus (адреса, ширина записи) — вне этого отчёта; §4 даёт состав полей.
- Состояния `4.1`-`4.4` взяты из `plan.md` и файлов задач (`BLOCKED` с 2026-12-01); актуальность относительно слияний
  последних суток (R215, F3 в `main`) сверена по планам, не по коду хаба.
- Статус ветки `feat/kimi-servo` — по diff на момент чтения; её слияние сдвинет номера строк `plugin.py`
  (`:1059-1083`, `:908-944`).
