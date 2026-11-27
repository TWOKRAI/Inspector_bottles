---
title: "CTO: точка записи в CommandManager, готовые блоки, backend_ctl"
type: report
date: 2026-11-27
---

# CTO (Fable): что журнал берёт из фреймворка и сервисов

Дословно из ответов агента `a2c11b8b292136433`, модель по журналу агента: `claude-fable-5-2`, `claude-fable-5-2`.

**Вердикт: ДА, с условиями.** Крючок в `CommandManager` — верное место, предложение лида принимаю. Три условия: наблюдатель видит и отказы до обработчика; признак «отказ» наблюдатель считает сам; пишет один писатель на событие. Формат записи и хранилища не меняется. В начатом коде одна правка сейчас: зарезервировать член `IJournal` в 1.1b.
База: `c5819f304`. Модули `command_module`, `dispatch_module`, `event_module` в рабочем дереве равны коммиту (`git diff --stat` пуст). Строки вне зонда — по картам двух помощников, сам я эти файлы не открывал.

## A. Место крючка

Все три входа команд идут через `CommandManager.handle_command`: роутер (`router_manager.py:1369, 1371`), ProcessManager (`process_manager_process.py:5354`), консоль (`console_adapter.py:66`). Клиенты хаба ходят командой: `Plugins/hub/device_hub/client.py:119-128`, `Plugins/io/robot_io/plugin.py:239`.

Точки в `command_module/core/command_manager.py`:
1. «принята» — после чтения имени (`:413-416`), на потоке приёма, до очереди исполнителя;
2. отказ `key_missing` (`:426-434`) — выходит мимо `_finish_command`, нужен явный вызов;
3. отказ исполнителя — `counted_reply` (`:452-463`);
4. «завершена» — `_finish_command` (`:481-506`): общая точка прямого пути (`:478`) и пути исполнителя (`:449`, поток исполнителя), до отправки ответа.

Зонд `p7_command_hook.py` (настоящий `CommandManager`):
- неизвестная команда → `No handler for key 'no_such_command'`, точка завершения видит `error` (ответ строит `dispatcher.py:448-452`);
- исключение обработчика → `error`, видно;
- ответ `{'success': False, 'reason': 'mode_manual'}` → точка завершения считает **`success`**. Ошибкой считается только `status == "error"` (`:485`), а `key_missing` (`:434`) и отказы `_typed` (`builtin_commands.py:420-426`) отвечают `success: False`. Наблюдатель получает сырой ответ и решает сам: отказ = `status == "error"` или `success is False`.

Не видно из крючка:
- команды, снятые до `CommandManager` (`router_manager.py:1471-1474`; фильтр и строгий контракт `builtin_commands.py:4204, 4224-4226`) — ответа нет, есть счётчик `middleware_dropped`;
- поздний физический исход прибора;
- дошёл ли ответ (`router_manager.py:1293-1295`).

На уровень `Dispatcher` не опускать: тот же класс — `channel_dispatcher` роутера (`router_manager.py:206`). Туда придёт весь поток сообщений, а исполнитель, ключ и отложенный ответ живут только в `CommandManager` (`:418-467`).

## B. Интерфейс

- `CommandManager.add_observer(name, callback)` и `remove_observer(name)`.
- `callback(phase: str, ctx: dict) -> None`; фазы `"received"` и `"finished"`. `ctx` — один словарь на вызов: `command`, `message` (как пришло: `sender`, `request_id`, `command_envelopes.py:42-53`), `observe`, `result`, `duration`, `refused_by` (`None | "key_missing" | "executor"`), `refs: {}`.
- Включение по команде — существующим `metadata` регистрации: `metadata={"observe": {...}}`. Фреймворк смотрит только на наличие ключа, содержимое отдаёт наблюдателю. Плагин объявляет сам через `command_options` (`plugins/base.py:42, 1851-1860`); `device_hub` это уже переопределяет (`plugin.py:325-350`). Журналу нужны `journal`, `subject_from`, `subject_kind`, `job_from` — по образцу `key_from` (`command_manager.py:269-277`).
- Потоки и порядок: `received` — поток приёма; `finished` — поток, исполнивший обработчик, до отправки ответа. Порядок гарантирован внутри ключа исполнителя, между ключами — нет.
- Цена выключенного: одна проверка. Замер: команда 12.53 мкс, проверка 34 нс (0.27 %). `ctx` без подписчика не строится.
- Изоляция: каждый вызов в `try`; исключение → счётчик и оконное предупреждение; ответ команды не меняется. Наблюдатель не делает ввода-вывода на чужом потоке: `device_command` уже `queued` (Д6).
- Связь записей: после `finished` непустой `ctx["refs"]` дописывается в dict-ответ ключом `refs`. Журнал кладёт туда `seq` и `boot`; клиент получает их без участия обработчика.
- Писатель один на событие. Журнал пишет одну запись на `finished`: `admit` либо `refuse`, с `op`, `subject`, `origin`, `job_id`, `reason_code`, `reason`, `dur_ms`. Запись на `received` — по объявлению, по умолчанию выключена. Хаб пишет только поздний `outcome` с тем же `job_id` и события `link`.

## C. Готовые блоки: брать или нет

Фреймворк:
- `command_module` — **брать** (крючок).
- `dispatch_module` — нет, причина в A.
- `event_module` — **позже**. Ярус optional, а `command_module` стоит на core; шина фактов не даёт порядка «до ответа» и обратного `refs`. Адаптер на `EventBus.publish` сможет стать одним из наблюдателей.
- `service_module` (`IService`) — **брать**, если контракт не требует владеть запуском: тонкий `Services/journal/service.py`, жизненный цикл остаётся у шва документов. У девяти сервисов он есть, у журнала нет.
- `base_manager` / `logger_module` — `ObservableMixin` **нет**: фабрика получает только конфиг. **Брать** `FallbackLogger` (`_fallback.py:72`), как `Services/documents/wiring.py:23, 34`. Сейчас у журнала голый `logging` (`journal.py:49`, `wiring.py:19`).
- `data_schema_module` — используется (`interfaces.py:151-186`). **Брать** ещё `deep_merge` (`core/helpers.py:83`) в 1.5 и `FieldMeta(apply=…)` (`field_meta.py:243-277`) в 1.1b.
- `config_module`, `state_store_module`, `registers_module`, `shared_resources_module`, `chain_module`, `display_module`, `console_module`, `worker_module`, `error_module` — нет: записи не состояние и не конфиг времени работы.
- `statistics_module`, `telemetry_readmodel_module` — **позже**: счётчики журнала как метрики. В 1.0 хватает `introspect.observability`; для окна записей read-model не подходит.
- `channel_routing_module` — используется (`journal.py:30, 244`). `message_module` и контракты команд — используются (1.3, 1.3a). Шов документов и `resolve_factory` — используются (`wiring.py:89-95`).
- `actions_module` — **брать** в 5.5: `IActionLogWriter` (`persistence/interfaces.py:24-36`), шина зовёт `enqueue` (`bus.py:270, 314`).
- `frontend_module` — **брать** `StructuredTableWidget` (`widgets/tables/structured_table.py:32`) и `TableWithToolbar` (`table_with_toolbar.py:21`). Сортировки и скрытия колонок там нет — добавить в виджет фреймворка, не новый класс в прототипе (2.2). `RecordHistoryPresenter` листает по `offset` (`record_history_presenter.py:166`) — под курсор не годится.
- `recipe`, `app_module` — без правки: `resolve_journal_config` и `publish_policy` живут в `Services/journal`, запускатель их только зовёт.

Сервисы:
- `sql` — **брать** `TableExporter` (`export/table_exporter.py:36`, csv `:137`, xlsx `:152`) в 2.3; свой CSV не писать.
- `documents` — SQL-хранилище (1.4).
- `auth` — реализация `IAuthorVerifier` (3.2); его `AuditWriter` (`audit_writer.py:46`) повторяет доставку `queued`, снимается 5.3.
- `otel_export` — позже (экспорт записей наружу).
- `device_hub` — первый объявитель `observe`. `robot_comm`, `vfd_comm`, `modbus`, камеры, `code_reader` — кода журнала не получают: всё через команды хаба.

Где журнал повторяет готовое: голый `logging`; ручные `admit`/`refuse` в хабе (4.1); слияние слоёв в 1.5; выгрузка в 2.3; два правила обрезки (`documents/schema.py` `PAYLOAD_CAP` против `journal.py:888`) — в 1.4 оставить одно; `_warn_once` (`journal.py:414`) рядом с `log_windowed`.

## D. План

- **Сейчас, 1.1b:** член `IJournal.command_observer(phase, ctx) -> None`, пустой в `NullJournal`, в `JOURNAL_COMMAND_EXCLUSIONS`; туда же `FallbackLogger`. Протокол после этого не открывается заново.
- **Новая Ф1 (фреймворк, teamlead, ревью IPC), около 0.35M:** крючок, `observe`, `refs` в ответе, ADR. Красные тесты: проверка без подписчика; исключение наблюдателя не меняет ответ; `key_missing` и отказ исполнителя видны; `finished` раньше ответа. Файлы `command_module` с цепочкой B не пересекаются — можно третьей цепочкой.
- **Новая 1.3c (после Ф1 и 1.3a), около 0.3M:** шов `wire_document_sink` структурно подписывает `sink.command_observer` и снимает в `unwire_document_sink`; в `Services/journal` — отображение `ctx` в конверт.
- **Изменить 4.1:** объявление `observe`, `reason_code` в ответах отказа, поздний `outcome`; ручные `admit`/`refuse` убрать.
- 1.5 — `deep_merge`; 2.2 и 2.3 — виджеты и `TableExporter`; `service.py` — малой задачей после 1.2.
- Порядок: A без изменений; B: 1.3 → 1.3a → Ф1 → 1.3c → 1.3b. Уже сданное не переделывается.

## Что оставил открытым

- Крючка нет — прогонял только сегодняшний путь. Путь исполнителя (`:437-467`) в зонде не исполнялся.
- `event_module`: видел только имена `publish` и `subscribe`. `IService`: три члена не читал. Виджеты `frontend_module` сам не открывал.
- Не проверено: кто использует `BaseCommandManager.handle_command` (`base_command_manager.py:38`); зовут ли потоки `device_hub` (`plugin.py:316, 771`) операции мимо команд; ломает ли ключ `refs` типизированных потребителей ответа.
- Задачи 4.3 и Д16 не читал: нужен ли клиенту `seq` до конца исполнения, не знаю. Если нужен — запись на `received` становится обязательной.
- Решение лида или владельца: показывать ли в журнале команды, снятые до `CommandManager`.
- Долг фреймворка, вне Ф1: метрика успеха считает ответы `success: False` успехом (зонд).
- Атлас: индекс прочитан целиком по обрезанным строкам; карточки открыты четыре (`event`, `service`, `telemetry_readmodel`, `dispatch`).
- Тексты задач 1.5 и 2.3 не перечитывал: возможно, `deep_merge` и `TableExporter` там уже названы.

Зонд: `C:/Users/INNOTECH/AppData/Local/Temp/claude/65f734dde6ea3dc7/91b3f63b-982f-47c2-950e-1e333ec5a52f/scratchpad/p7_command_hook.py`. Файлы: `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/multiprocess_framework/modules/command_module/core/command_manager.py`, `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/Plugins/hub/device_hub/plugin.py`, `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/Services/journal/interfaces.py`.

## E. backend_ctl: что значит «максимально интегрирован» для 1.0 (дополнение к вердикту A–D)

**Вердикт: плана 1.3a/1.3b недостаточно; добавить четыре вещи, все на готовых механизмах `backend_ctl`.** Нового push-канала в бэкенде не нужно. База `c5819f304`, `backend_ctl` в рабочем дереве равен коммиту. Строки вне трёх моих проверок — по карте помощника.

Мерило для 1.0: каждая операция журнала и каждое число его здоровья доступны тем же инструментом, которым оператор уже смотрит остальную систему. Своего у журнала — два инструмента и один питатель.

**Что добавить**

1. **Плоскость `journal` в канале событий, питатель — опрос по курсору на стороне драйвера (1.3b).** Сейчас плоскостей семь, журнала нет (`backend_ctl/events.py:85`). Зонд `p8_hub_plane.py`: сообщение `journal.record` попадает в `other`. Драйвер сам зовёт `journal.read` с `after` и кладёт записи в канал. Это даёт сразу четыре вещи без кода в бэкенде:
   - живой хвост через `events_page` с курсором `plane:seq@gen` (`events.py:17`);
   - ожидание записи на стенде через `await_condition`;
   - попадание записей журнала в запись сеанса (`recorder.py:313`);
   - показ в `watch_like_gui`.
   Запрет плана «без push-подписки» не нарушен: бэкенд ничего не шлёт сам.

2. **Ожидание записи в стендовом тесте (1.3b, нужно для 2.6 и 4.x).** `await_condition` умеет три вида: `state_path`, `event_matches`, `metric_threshold` (`mcp_tools.py:1124-1129`); поле ответа команды он ждать не умеет (`conditions.py:104-116, 316-359`). Вид `event_matches` сравнивает маской только `command` и `data.path` (`conditions.py:432`). Поэтому питатель ставит `data.path = "<журнал>.<событие>.<субъект>"`; тогда «дождись отказа робота» — это `plane="journal", pattern="device_command.refuse.robot1"`. Отдельный вид условия не нужен.

3. **Потери и очередь журнала в `system_overview` (1.3b, файл `overview.py`).** Обзор уже зовёт `introspect.observability` у каждого процесса (`overview.py:170-176`, `driver.py:1025`), но аномалии строит только из плоскостей наблюдаемости (`overview.py:296-322`); секции `documents` там нет. После 1.3 счётчики журнала лежат в `documents.journal`. Добавить аномалии: `journal_losses` (`dropped_queue`, `lost_sink` > 0), `journal_queue_high`, `journal_not_wired`, `journal_config_rev_mismatch` (ревизии процессов разошлись). Там же: в фильтре секций `introspect_observability` нет `documents` (`mcp_tools.py:187-195`) — добавить, иначе секция журнала не выбирается.

4. **Журналы в «контактной книжке» `capabilities` (1.3b).** Книжка собирается из `introspect.capabilities` каждого процесса (`driver.py:1487-1519`). Добавить раздел из `journal.journals`: имена журналов, хранилища, `config_rev`. Команды `journal.*` появятся там сами, если зарегистрированы с описанием.

**По остальным механизмам**

- `send_command_many` (`driver.py:2765-2854`) — **брать**: свод `by_process` и `missing` в 1.3b строить на нём, не писать второй разбор «кто не ответил».
- Классы безопасности и режим только чтения (`mcp_tools.py:1569-1711`) — **брать**: `journal_admin` класса `write`. В плане уже есть тесты `test_admin_tool_is_write_class`, `test_read_only_mode_blocks_admin`.
- `session_log` (`dispatch.py:360-377`) — **брать** как есть: пишущие вызовы инструмента попадут туда. Запись в `audit` журнала (1.3a) остаётся: один след у драйвера, второй долговечный.
- `config_reload_verified` — **брать** для настройки (уже в плане).
- `process_restart_verified` — **брать** в стендовой приёмке 1.5a и 2.6: перезапустить один процесс и сверить `config_rev` у всех.
- `history_query` — **не повторять** для журнала: он читает файл SQLite напрямую (`driver.py:1146-1176`), мимо порта хранилища; с PostgreSQL, Redis и памятью так нельзя. Журнал читается только командой `journal.read`. После 5.1 это второй путь к тем же логам — заморозить, не удалять.
- `log_tail`, `observability_tail` (push через брокер ProcessManager, `driver.py:2447, 2511, 2574`) — **позже**: вместе с 5.4, когда запись логов и ошибок переедет в журнал, этот брокер понесёт и записи журнала. В 1.0 второй push-механизм — дубль.
- `supervision_status` — кода не нужно. Строка в документе: `boot` журнала меняется вместе с инкарнацией процесса (нужно 4.3).
- `run_start/stop/ack` (`driver.py:707-725`) — **брать через крючок раздела A**: объявить `observe` у `system.run.*`. Это второй потребитель крючка помимо хаба; путь идёт через `handle_command` (`process_manager_process.py:5354`). Задача 1.3c.
- `telemetry_*`, `state_subscribe` — **позже**: счётчики журнала как метрики и в дереве состояния.
- Выгрузка через MCP — не нужна, согласен с планом.

**Делает ли крючок раздела A каждую команду видимой `backend_ctl` бесплатно? Нет.**
- Видны только команды, объявившие `observe`, и только после 1.3a/1.3b — через чтение журнала.
- Включать все команды нельзя. Один `system_overview` шлёт пять команд на каждый процесс (`overview.py:170-176`): журнал заполнился бы собственным опросом `backend_ctl`. Команды `journal.*` и `introspect.*` не объявляются никогда; `journal.read` иначе писал бы запись на каждое чтение.
- Зато с питателем из п.1 объявленные команды впервые попадают в запись сеанса: сегодня `Recorder` пишет только входящие события, без команд и ответов (`recorder.py:313, 354-368`).

**Размер.** Всё в 1.3b, файлы `backend_ctl/events.py`, `driver.py`, `overview.py`, `mcp_tools.py`, `conditions.py` без правки фреймворка. Грубо +0.4M к оценке 1.3b; если шапка задачи превысит предел файлов — отделить питатель и обзор в 1.3d после 1.3b.

## Что оставил открытым

- Питателя и новых аномалий нет — запускал только классификатор событий (`p8_hub_plane.py`) и читал строки `overview.py:296-322`, `events.py:85-92`, `mcp_tools.py:187-195`. Живой стенд не поднимал.
- Не проверено: показывает ли `introspect.capabilities` метаданные команды (нужно, чтобы пометить «журналируется»); тело `supervision_status` (`driver.py:1266`); брокер `observability.tail.subscribe_all` на стороне ProcessManager — помощник знает его только по докстрингу.
- Период опроса питателя и его цена на общем файле не мерил; предлагаю 0.5 с и один процесс-ответчик на общее хранилище.
- Хранилище в памяти видно только своему процессу: питатель для него должен опрашивать каждый процесс — в 1.0 можно не делать, записать ограничением.
- Утверждение «ответы команд в канал событий не попадают» взято из докстрингов (`transport.py:25-27`, `events.py:40`), кодом не подтверждено.

Зонд: `C:/Users/INNOTECH/AppData/Local/Temp/claude/65f734dde6ea3dc7/91b3f63b-982f-47c2-950e-1e333ec5a52f/scratchpad/p8_hub_plane.py`. Файлы: `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/backend_ctl/events.py`, `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/backend_ctl/overview.py`, `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/backend_ctl/conditions.py`, `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/backend_ctl/mcp_tools.py`.
