# Дизайн: единый сервис журнала (`Services/journal`), ред. 2

Спецификация для тестера и исполнителя; литералы (имена, умолчания, возвраты, коды) — [`contract-v1.md`](contract-v1.md). Основание — разбор `docs/reports/2026-11-26_journal-design.md` (ветка
`docs/robot-device-architecture`), решения владельца 2026-11-26/27 и решения лида по поручению владельца D-A…D-D
(2026-11-27, журнал решений в `plan.md`). Пометки: **[Ч]** — прочитано в `main` `1b3e29b48`; **[Р]** — воспроизвёл ревьюер плана.

## Д1. Что во фреймворке, что в `Services/journal`

Журнал встаёт в существующий шов: строка фабрики `observability.documents.factory` (ADR-PM-028, `wire_document_sink`,
`observability_wiring.py:1241-1328` [Ч]). Фабрика — `Services.journal.wiring:make_journal_sink`. Фреймворк зовёт у
объекта **без аргументов** и в `try/except pass`: `append(dict)` (аудит `:1312`, `ctx.write_document` `plugins/base.py:392-403`),
`purge_expired()` (такт, `:1373`), `close()` (снятие, `:1399-1402`); `document_plane_report` читает `sink.dropped` как `int` (`:1167`) [Ч].
Сигнатуры журнала обязаны это принять (Д4).

Правка фреймворка — одна задача (1.3), три места, всё структурно, без импорта `Services`:
1. `wire_document_sink`: после сборки, если у стока есть `bind_process` — `sink.bind_process(svc.name)`. Без этого процесс
   журналу неизвестен: аудит и `write_document` идут через `append`, а `ProcessManager` плагинов не имеет [Р].
2. Встроенная команда `journal.read`: dict запроса → `sink.read(dict)` → dict страницы. Нужна `backend_ctl` и хранилищам в
   памяти (их видит только свой процесс).
3. `document_plane_report`: если у стока есть `stats()` — добавить его dict ключом `journal` внутри `report["documents"]` (`introspect.observability`).

Ошибки, статистику и логи пишет фреймворк (store-tap → `BatchDrainWorker` → `ObservabilityStore`, `:1689-1747` [Ч]).
В 1.0 окно их **читает** через адаптер (5.1); перенос **записи** на журнал — 2.0 (5.2, 5.4), вместе с `signal-contracts`.
Для адаптера 5.1 стору нужны аддитивные параметры чтения (Д11).

**Отвергнуто:** класс журнала в `Services/device_hub` (решение владельца: отдельный сервис); журнал во фреймворке (SQL-стек
против правила слоёв); новый ключ конфига рядом с `documents` (второй шов на ту же работу).

## Д2. Хранилища: второго движка SQLite нет

- SQL-хранилище — `DocumentStore`, доделанный вперёд (1.4), на `Services/sql`. Старые `append`, `query(kind, since, until)`,
  `purge_expired`, `count` — FREEZE по сигнатуре и поведению
  для вызывающего (`append` внутри берёт `pos`).
- Миграция старого файла (`B1` [Р]): сейчас `_ensure_schema` выполняет весь вывод `DDLBuilder.build_create_table`, где после
  `CREATE TABLE` идут `CREATE INDEX` (`ddl_builder.py:133-137,174` [Ч]). SQLite строит индекс по отсутствующей колонке как по
  строке-литералу, после `ADD COLUMN` `integrity_check` даёт «row 1 missing from index», чтение по индексу — 0 строк.
  Поэтому: первый оператор (`CREATE TABLE IF NOT EXISTS`) → добавить недостающие колонки (`ADD COLUMN … NOT NULL DEFAULT …`;
  при ошибке перечитать колонки инспектором: колонка есть — её добавил соседний процесс, не отказ; по тексту ошибки не судить)
  → только потом индексы. Список колонок — инспектором SQLAlchemy, не
  `PRAGMA` (PostgreSQL). Первым миграцию делает запускатель (1.5) до старта процессов; процессы её повторяют без вреда.
- Курсор (`B7` [Р]): `rowid` после полной уборки снова начинается с 1. Позиция — своя колонка `pos`, номер выдаёт счётчик
  в таблице `journal_meta` (`UPDATE … SET value = value + :n` в транзакции записи) — переносимо на PostgreSQL.
  `epoch` в той же таблице меняется, только если файл создан заново. `pos` берёт из счётчика каждая дорога записи в таблицу,
  и старый `DocumentStore.append`: после миграции строк с `pos = 0` нет.
- `ObservabilityStore` (фреймворк, свой `sqlite3`) не переписывается: в 1.0 его оборачивает адаптер только для чтения (5.1) без
  своего SQL по их таблице.
- Горячие журналы (`device_command`, `user_action`) лежат в **другом файле** — `data/journal_hot.db`, чтобы не держать
  замок файла вердиктов (D-A).

## Д3. Конверт записи v1

| Поле | Кто ставит | Смысл |
|---|---|---|
| `v` | библиотека | 1 |
| `journal` | писатель | имя журнала; в SQL — колонка `kind`; имена на `_` заняты (Д4) |
| `ts` | писатель, иначе библиотека | момент события, epoch-с |
| `process` | библиотека (`bind_process`) | имя процесса-писателя; до привязки `""` |
| `source` | писатель, иначе = `process` | кто записал: плагин или процесс, как сегодня (`test_verdict_real_wiring.py:92` ждёт `robot_control`) |
| `boot`, `seq` | библиотека | `boot` — строка, запуск процесса; `seq` — свой на `(process, boot, journal)`, с 1 без пропусков; пропуск = потеря до хранилища |
| `event` | писатель | `admit`, `refuse`, `outcome`, `link`, `change`, `verdict`, `audit`, `action`, … |
| `level`, `level_no` | писатель; `level_no` иначе из `level` | важность словом и числом по шкале фреймворка (OTel: WARNING = 13) |
| `repeats` | библиотека | 1; у сводки схлопнутой серии — число повторов (поправка 6) |
| `summary` | писатель | строка для человека |
| `origin` | писатель | кто попросил: `gui`, `robot_io`, `backend_ctl`, `system`, имя плагина |
| `author` | писатель | пользователь или `system` |
| `author_check` | библиотека | `""`, `ok`, `no_pass`, `expired`, `bad_signature`, `no_verifier`; до шага 3 — `""` |
| `author_verified` | библиотека | `author_check == "ok"` |
| `subject`, `subject_kind` | писатель | про что: прибор, пользователь, изделие |
| `op`, `job_id`, `ref_seq` | писатель | операция; номер задания заказчика; у исхода — `seq` допуска **того же журнала** |
| `outcome` | писатель | `done`, `failed`, `cancelled`, `unknown` |
| `reason_code`, `reason` | писатель | причина отказа или неудачи команды (не итог проверки автора) |
| `dur_ms` | писатель | длительность |
| `data` | писатель | прочее; JSON ≤ 8192 байт, обрезка с `_truncated` (форма — `contract-v1.md`) |
| `pos` | хранилище | позиция чтения; в запись писателя не входит |
| `cursor` | хранилище, на чтении | непрозрачный курсор этой записи; выходной ключ (Д4) |

**Правила конверта.** Разбор входа (`kind`, свой `seq` писателя, `ts`, `source`, `data`) — `contract-v1.md`.
- `NULL` в полях конверта нет: `None` и отсутствие поля библиотека приводит к умолчанию типа (`""`, `0`, `False`; `data` —
  `{}`). Иначе курсор по такому полю теряет строки (проба CTO: отдано 50 из 100). Колонки SQL — `NOT NULL DEFAULT`.
- Ключ верхнего уровня вне конверта библиотека кладёт в `data`; новый `read` отдаёт его в `data`, у строк v0 тоже. Сегодня
  `write_document(**fields)` кладёт такие поля наверх (`plugins/base.py:406-412`).
- `credential` — только входной ключ: библиотека снимает его и не хранит.
- Поля библиотеки писатель перекрыть не может (как `base.py:369-372`). Старый документ читается как v0: `journal = kind`, `seq = 0`.

**Логи, ошибки, статистика** (`hub_record_to_display`, `record_display.py:210`) ложатся в конверт так:

| Запись стора | `kind` | `module` | `message` | `severity` | `severity_number` | `metric` | прочее |
|---|---|---|---|---|---|---|---|
| Конверт | `journal` | `source` | `summary` | `level` | `level_no` | `subject`, `subject_kind="metric"` (нет метрики — оба `""`) | `data` |

## Д4. API: одна точка импорта `Services/journal/interfaces.py`

**`IJournal`** (по одному на процесс; его сшивает фреймворк):
- `append(record: dict) -> bool` — шов `IDocumentSink`. `sync`-журнал: `True` = **записан** (смысл ADR-PM-028 не меняется);
  `queued`: `True` = принят в очередь. Поле `kind` понимается как `journal`.
- `record(journal, event, /, **fields) -> int` — то же ядро, возвращает `seq` (0 — не принят или не записан). **Почему оба:**
  `append` — замороженный шов фреймворка с `bool`; писателю команд нужен `seq` для `ref_seq` и ответа `accepted + seq + boot`.
- `append_records(records: list[dict]) -> int` — пачка: тот же конверт, группировка по хранилищу, один `write_batch` на
  хранилище, на потоке вызывающего; возвращает число записанных. Синхронна при любой `delivery`: она для кода, у которого уже
  есть свой поток. Пачка по нескольким журналам берёт замки имён журналов в порядке сортировки имён, в том же объёме, что
  одиночный `append`. Причина (замер CTO): 1000 одиночных `append` — 7795 мс,
  5 пачек по 200 — 59 мс.
- Имена журналов на `_` заняты: `append`, `record`, `append_records` их отклоняют (`reserved_rejected` +1). Пишет туда только
  `publish_policy` (Д7), через порт хранилища.
- `read(q: dict) -> dict`; `capabilities(journal: str) -> dict`; `passport(journal: str) -> dict` (паспорт после разрешения — для окна).
- `purge_expired(now: float | None = None) -> int` — **единственная** операция уборки: срок и потолок всех журналов по
  политике из хранилища (Д7). Отдельного `purge(journal)` у журнала нет.
- `flush(timeout: float = 2.0) -> dict`, `close(timeout: float = 2.0) -> dict` — `{"written", "lost", "pending"}`;
  `bind_process(name: str) -> None`; `stats() -> dict`; атрибут `dropped: int`.
- `stats()`: `{"process", "boot", "journals": {имя: {"delivery", "accepted", "written", "dropped_queue", "lost_sink",
  "retried", "queue_depth"}}, "storages": {имя: {"path", "policy_rev"}}, "unknown_journal_writes", "reserved_rejected",
  "passport_unknown_keys", "bad_records", "bad_field_values", "last_sweep_ts"}`; у журнала ещё `disabled`, `rejected_closed`.
  `dropped` = сумма `dropped_queue + lost_sink + rejected_closed` плюс `bad_records`.
  `lost_sink` у `queued` асинхронен: тест сначала зовёт `flush`.
- Ни одна операция не бросает исключение наружу.

**`IJournalStorage`** (порт): `write_batch(records: list[dict]) -> int` (всё или ничего: `len(records)` или исключение;
короткий возврат — потеря без повтора); `read(q) -> dict`;
`capabilities() -> dict`; `purge(journal, *, older_than_ts=None, keep_last=None) -> int` (оба `None` → 0, ничего не удаляет);
`close() -> None`. Реализации: `Services/journal/memory_storage.py::MemoryStorage` (фабрика `make(config)`), SQL —
`Services.documents.wiring:make_journal_storage` (1.4), адаптер наблюдаемости (5.1).

**Запрос v1:** `{"journal": str | list[str], "where": {поле: скаляр | [значения] | {"gte"|"lte"|"gt"|"lt": v}}, "since", "until", "text", "after",
"order": [[поле, "asc"|"desc"]], "fields", "limit"}`; `limit` 1…1000, по умолчанию 100.
**Страница v1:** `{"v": 1, "records": [...], "next": строка, "has_more": bool, "lost": bool, "dropped": int, "error": null | {"code", "detail"}}`.
- Порог важности — `{"level_no": {"gte": 13}}` (WARNING и выше; шкала фреймворка OTel, `levels.py:61-67`; поправка 6). Операция вне `capabilities()["filter_ops"]` → `unsupported`.
- Курсор для клиента непрозрачен: клиент отдаёт `next` назад и не разбирает. `pos` сравнима только внутри одного хранилища
  (у Redis позиция — строка).
- Каждая запись, отданная `read` (порт и публичный API), несёт поле `cursor` — свой непрозрачный курсор, ставит хранилище;
  `next` = курсор последней записи страницы. Это выходной ключ: в `data` не переносится, на записи игнорируется.
- Курсор внутри SQL и памяти — `{"epoch", "key", "pos"}`: `key` = значения полей `order` его записи. Следующая страница — строго
  после `(key, pos)` в направлении `order` (`asc` — больше, `desc` — меньше). Без `order` — `[["pos","asc"]]`.
- `next` и `cursor` — всегда строки: на пустой странице и при ошибке `next` = переданный `after`, без него — начальный
  курсор. У списка журналов строка несёт `{имя хранилища: курсор}`.
- `lost = true`: эпоха другая, или при `order` по `pos asc` `after.pos < journal_meta["purged:<журнал>"]` (наибольшая `pos`,
  удалённая уборкой).
- Ключ вне `capabilities()` → `error.code = "unsupported"`, `records = []`. Молча выполнить без фильтра нельзя (ADR-JRN-003).
- Неизвестный журнал: запись идёт в хранилище по умолчанию и не удаляется никогда (`unknown_journal_writes` +1); чтение
  читает там же — не ошибка; `delivery = sync`.

**Способности:** `{"shared", "durable", "filter": [...], "filter_ops": [...], "sort": [...], "text", "data_filter", "count",
"cap", "retention"}`.

| Хранилище | shared | sort | text | чего нет |
|---|---|---|---|---|
| память | нет | все поля | нет | видно только своему процессу |
| SQL (`documents.db`, `journal_hot.db`) | да | поля конверта и `pos` | нет | фильтр по `data` |
| наблюдаемость (5.1) | да | `ts`, `pos` (параметры Д11) | да, если FTS5 есть (`search_available`) | запись, уборка (`retention=False`) |
| Redis (не в плане) | да | `pos`, `ts` | нет | фильтры кроме `journal`/`ts` |

`filter_ops`: память и SQL — `gte`, `lte`, `gt`, `lt`; наблюдаемость — только то, что умеют параметры стора (порог
`level_no` — `min_severity`).

**Пример — писатель:**
```python
from Services.journal import journal_of

j = journal_of(ctx.services)          # объект, сшитый фреймворком; без него — NullJournal со счётчиком
seq = j.record("device_command", "refuse", subject="robot1", subject_kind="device", op="move_to",
               origin=data.get("origin", "gui"), author=data.get("author", "system"),
               job_id=data.get("job_id"), reason_code="mode_manual", reason="ручной режим: задания не принимаются")
ctx.write_document("verdict", "брак, 0.91", subject="item-42")    # старый путь: sync, True = записан
```
**Пример — читатель:**
```python
from Services.journal import current_journal

j = current_journal()                 # журнал своего процесса (в GUI — процесс GUI)
caps = j.capabilities("verdict")
page = j.read({"journal": "verdict", "where": {"subject": "item-42"}, "order": [["ts", "desc"]], "limit": 50})
feed = j.read({"journal": ["verdict", "audit", "device_command"], "order": [["ts", "desc"]], "limit": 100})
# backend_ctl: send_command("<процесс>", "journal.read", {...тот же dict...}) -> {"status": "ok", ...страница}
```

## Д5. Чтение через границу процессов

Отдельного читателя и командного транспорта в нём нет (D-C). Общее хранилище (файл) процесс читает **своим** журналом:
GUI — это тоже процесс фреймворка (`GuiProcess(ProcessModule)`, `frontend/process.py:29` [Ч]), фабрика сшивается и у него.
Окно берёт журнал через `current_journal()` — его ставит `bind_process`.
Вторая дверь рядом с `journal_of(services)` оставлена намеренно: фабрика вкладки получает `AppServices`
(`tabs_registry.py:81-84`, поля `domain/app_services.py` журнала не несут), а протащить сшитый сток из процесса — править
файлы полосы Ф. `journal_of` — для кода, у которого есть services процесса. `backend_ctl` и хранилища в памяти читаются
командой `journal.read` у процесса-владельца. Контрактный тест (1.3): один запрос в процессе и командой даёт одну страницу.

## Д6. Паспорт (data_schema) и включение (`system.yaml`, задача 1.5)

`JournalPassport(SchemaBase)` (в `interfaces.py`, данные контракта): `title`, `storage`, `delivery: "sync"|"queued"`, `queue` (ёмкость очереди журнала),
`retry` (повторов пачки, по умолчанию 3), `retention_sec`, `cap_rows`, `columns`, `events`, `protected`, `enabled`, `exclude_ops`.
`JournalSinkConfig`: `default_storage`, `storages: {имя: {factory, config}}`, `journals: {имя: паспорт}`.
```yaml
observability:
  documents:
    factory: "Services.journal.wiring:make_journal_sink"
    config:
      default_storage: main
      storages:
        main: {factory: "Services.documents.wiring:make_journal_storage", config: {db_path: data/documents.db}}
        hot:  {factory: "Services.documents.wiring:make_journal_storage", config: {db_path: data/journal_hot.db}}
      journals:
        verdict:        {title: Вердикты, storage: main, delivery: sync, retention_sec: 315360000, protected: true}
        audit:          {title: Аудит наблюдаемости, storage: main, delivery: sync, retention_sec: 31536000, protected: true}
        auth_audit:     {title: Аудит входа, storage: main, delivery: sync, retention_sec: 31536000, protected: true}
        device_command: {title: Команды приборов, storage: hot, delivery: queued, queue: 4096,
                         retention_sec: 7776000, cap_rows: 500000, protected: true, exclude_ops: [get_telemetry, jog_hold],
                         collapse_events: [refuse]}
        user_action:    {title: Действия пользователя, storage: hot, delivery: queued, queue: 1024, retention_sec: 7776000, cap_rows: 500000}
```
Старая форма `{db_path, retention_sec: {род: с}}` читается как одно хранилище `main` и `sync`-журналы по родам. Строка фабрики
по умолчанию для неё — константа в `wiring.py` (строка, не импорт). Старую форму читает 1.4, не 1.1.
`queued`-журнал в хранилище, где есть `sync`-журналы, — предупреждение при разрешении.
Другая база на `Services/sql` — `config` хранилища `{dialect, url}`, как у `make_document_sink` (`Services/documents/wiring.py:85-118`):
при `sqlite` явный `url` сильнее `db_path`; другой диалект без `url` — отказ с именем диалекта (1.4). База вне `Services/sql` —
свой адаптер порта `IJournalStorage` и одна строка фабрики в `storages`; журнал и писатели не меняются. Что проверено — Д13.
Неизвестный ключ паспорта не молчит: счётчик `passport_unknown_keys` и строка лога (сегодня
`Passport(retension_sec=5)` даёт умолчания).

## Д7. Срок и потолок: одно решение на всю систему (D-D)

Сегодня слой рецепта L2 доходит до процессов топологии (`assembler.py:95-104`, `launch.py:740-756` [Ч]); доходит ли он до
`ProcessManager`, не доказано (`B4` [Р]). Сток сшивается один раз на старте процесса (`process_module.py:788`;
`CONTROL_PANEL.md:356` [Ч]). Значит, при нескольких уборщиках процесс со значением по умолчанию удалит то, что рецепт велел
хранить дольше.
1. **Одно разрешение.** Запускатель (`launch.py`) один раз собирает `observability.documents` = L1 `system.yaml` ⊕ рецепт
   (`Services/journal/policy.py::resolve_journal_config`, чистая функция). Результат одинаков для каждого процесса. Сборка для
   смены топологии зовёт ту же функцию (п. 4).
2. **Политика лежит рядом с данными.** До старта процессов запускатель пишет в каждое общее хранилище запись служебного
   журнала `_policy` (`data: {rev, journals: {имя: {retention_sec, cap_rows}}}`), через порт хранилища. Тем же открытием он выполняет миграцию файла.
3. `purge_expired()` любого процесса берёт срок и потолок **из последней записи `_policy` хранилища**, а не из своего конфига.
   Свой паспорт действует только для хранилищ в памяти. Записи `_policy` нет — общее хранилище не убирается
   (не отказ: счётчик и одна строка). Убирать может каждый процесс: значения одни, `DELETE` идемпотентен. Битая или
   обрезанная запись = записи нет; журнал, которого нет в политике, не удаляется; хранилища с capabilities `retention=False`
   не получают политику и не убираются.
4. **Когда действует.** Хранилища, пути, `delivery` — со следующего старта системы. Срок и потолок — с первой уборки после
   новой записи `_policy`; её пишут запуск и смена топологии; пути и `delivery` у переживших процессов — со следующего
   старта.
5. **Приёмочный тест опасности (1.5):** рецепт удлиняет `audit` с 1 года до 2 лет; процесс, у которого в своём конфиге 1 год,
   зовёт `purge_expired(now = ts + 1.5 года)` → запись на месте. Обратный случай: рецепт укоротил срок → уборка удаляет.

**Отвергнуто:** `sweep_owner` — второй механизм, когда значения и так одни; разрешение слоёв в каждом процессе (источник опасности).

## Д8. Доставка `sync` и `queued` (D-A)

- `sync`: `append`/`record` пишут на потоке вызывающего через `storage.write_batch([r])` под замком этого имени журнала; замок
  `seq` держится только на инкремент и никогда вокруг вызова хранилища. `True` = записан.
  Это бюджет редкого события, как сегодня (`base.py:384-389`).
- `queued`: свой `BatchDrainWorker` (`batch_drain.py:109`, `DROP_OLDEST`) **на каждый журнал** со своей ёмкостью — один журнал
  не вытесняет другой. Сток воркера — обёртка: пачка не записалась → до `retry` повторов (всего `1 + retry` попыток) с паузой 0.05/0.2/0.8 с на потоке
  слива, потом `lost_sink += len`. Вызывающий не ждёт никогда.
- Замер (1.6): горячая нагрузка `queued` на `journal_hot.db` и параллельно вердикты `sync` на `documents.db`; цена записи
  вердикта p50/p99/max, цена `record()` у `queued`, счётчики потерь. Цели — в задаче; промах → эскалация, порог не двигать.

## Д9. Журнал, `Services/auth` и действия пользователя

- Аудит auth → журнал `auth_audit` (5.3); `AuditWriter` и `SqliteAuditStorage` — FREEZE; `auth_sessions` остаётся в auth.
- Действия пользователя (5.5): адаптер `IActionLogWriter` поверх журнала (порт фреймворка, `actions_module/bus.py:113`) —
  повторно используем, не дублируем; `Services/sql/action_log` — FREEZE. Точку отправки команд GUI согласовать с полосой Ф.
- Личность: место заложено в 1.0 — порт `IAuthorVerifier`, строка фабрики `author_verifier` и вызов в ядре записи (1.1a,
  литералы — `contract-v1.md`, поправка 2); журнал ставит `author_check` и из него `author_verified`; запись и команда не
  отклоняются никогда. Подпись, ключ, выдача пропуска (3.1–3.3) — после 1.0 (владелец 2026-11-27: «переносим проверку
  личности, но заранее закладываем под неё место»).

## Д10. Общая лента

`read` со списком журналов: журнал сам читает каждое хранилище и сливает страницы по `(ts, journal, pos)`; курсор —
строка с `{хранилище: курсор}`, где курсор — поле `cursor` последней ВЗЯТОЙ из него записи (Д4). Фильтр, которого не умеет одно из хранилищ, даёт `unsupported` по имени хранилища (2.5).

## Д11. Стыки с другими планами (в обе стороны; чужие планы не правлю, кроме строки amendments из 5.1)

| План | Чем владеет | Даёт / берёт | Конфликт |
|---|---|---|---|
| `2026-11-21_observability-signal-contracts` (IN PROGRESS, `ORDER` 27.1; срез 0 в `main`: `15858154e`, `d42f188ac`; фазы 1–4 — 2.0) | store-tap, `ObservabilityStore`, отказы стора (1.10), один писатель на процесс (3.3, 3.4), FTS (4.13), инструменты `backend_ctl` (2.12) | даёт `BatchDrainWorker`; берёт порт хранилища и заказ на потолок по роду | 5.1 читает их стор и **сама** добавляет в него параметры (ниже); 5.2, 5.4 — 2.0, после их 1.10, 3.3, 3.4. **Поправка 2:** 1.3b добавляет в `backend_ctl/mcp_tools.py` инструменты `journal`, `journal_admin` (логика — новый `journal_ops.py`, `dispatch.py` не трогаем); их 2.12 (57 → 19, фаза 2 = 2.0) владеет поверхностью и сводит оба в своё намерение. Общие файлы: `mcp_tools.py`, `README.md`, `DECISIONS.md` `backend_ctl`. Порядок: 1.3b раньше 2.12; строка в их `amendments.md` — лиду (этой полосе их план не править) |
| `observability-unified-routing` (Ф8.5, Ф8.7; ADR-PM-028/029) | шов фабрики, такт уборки | даёт шов | смысл `append` у `sync` не меняется; ADR — только о команде `journal.read` и `bind_process` |
| `2026-11-26_device-common-base` (полоса К) | камеры | берёт конверт v1 в 2.0 (5.7) | файлы К не трогаем |
| `robot-protocol-v2`, полоса Р2 | `device_hub`, `robot_io`, вкладка робота | берёт журнал `device_command` и события `link` | фаза 4 BLOCKED до слияния `fix/modbus-link-drop`, `fix/robot-servo-intent` и согласия Р2 |
| полоса Ф | `frontend/app.py`, `process.py`, `bridge_impl.py`, `process_manager_process.py` | — | 3.3, 5.5 — по согласию |
| `queue/ORDER.md` | порядок | — | строки нет; предложение лиду: весь план в зоне 1.0 после строки 27.1, фаза 4 — после слияния веток Р2 |

**Правка `ObservabilityStore` полосой «Журнал» (в 5.1, до адаптера).** `list_records`/`search` листают по `offset` и контракт не
держат (проба CTO: 30 дублей из 120; уборка прячет живые строки; порядок только по `id`). Эта полоса сама добавляет им
`after_id`, `before_id`, `order_by="ts"`, а четвёртым параметром — открытие только на чтение: живой полосы `signal-contracts`
нет, `observability_store.py` никто не правит. Условия:
- только аддитивные параметры; поведение по умолчанию не меняется, это доказывает тест;
- тем же коммитом — строка в `plans/2026-11-21_observability-signal-contracts/amendments.md`: параметры добавила полоса «Журнал»;
- тот план IN PROGRESS: до 5.1 проверить, что его оставшиеся задачи не меняют те же `list_records` и `search`.

Адаптер открывает файл только `mode=ro` и своего SQL по их таблице не пишет.

## Д12. Бюджет по задачам: участники × ~56k на старт + работа

| Задача | Участники | Старт | Работа | Всего |
|---|---|---|---|---|
| 1.1 | teamlead, tester, reviewer | 168k | 450k | 0.62M |
| 1.1a | tester, teamlead (тот же), reviewer | 168k | 230k | 0.40M |
| 1.1b (поправка 2) | tester, teamlead (тот же), reviewer | 168k | 200k | 0.37M |
| 1.1d (поправка 6) | tester, teamlead (тот же), reviewer | 168k | 150k | 0.32M |
| 1.1c (поправка 6) | tester, teamlead (тот же), reviewer | 168k | 250k | 0.42M |
| 1.2 | tester, teamlead (тот же), reviewer | 168k | 270k | 0.44M |
| 1.3 | developer, reviewer | 112k | 200k | 0.31M |
| 1.3a (поправка 2) | developer, reviewer | 112k | 260k | 0.37M |
| 1.3b (поправка 2) | developer, reviewer | 112k | 200k | 0.31M |
| 1.4 | teamlead, reviewer | 112k | 350k | 0.46M |
| 1.5 | developer, reviewer | 112k | 250k | 0.36M |
| 1.5a (поправка 2) | teamlead, reviewer | 112k | 280k | 0.39M |
| 1.5b (поправка 4) | developer, reviewer | 112k | 200k | 0.31M |
| 1.6 | developer, haiku | 112k | 120k | 0.23M |
| инъекции и CTO фазы 1 | haiku, cto | 112k | 420k | 0.53M |
| 2.1 (с «Командами приборов», поправка 6) | developer, reviewer | 112k | 280k | 0.39M |
| 2.2–2.4 | по developer + reviewer | 3 × 112k | 3 × 230k | 1.03M |
| 2.6 + CTO | tester, cto | 112k | 500k | 0.61M |
| 4.1–4.4 + CTO | teamlead/developer + reviewer ×4, cto | 504k | 1.15M | 1.65M |
| поправка 8: стадия 0 (reviewer sonnet) у 20 задач, слепой tester у 15 | reviewer, tester | 35 × 56k | 20 × 20k | 2.36M |
| **Итого 1.0 (23 задачи)** | | | | **~11.88M** (токены; sonnet вместо opus дешевле за токен) |
| после 1.0: 2.5, 2.8; 3.1–3.3; 5.1, 5.3, 5.5, 5.6; 5.8 | прежняя оценка; 2.8 — 112k + 150k; 5.8 грубо 4 × 56k + 400k | | | ~0.34M + 0.26M + 1.14M + 1.80M + 0.62M |
| 5.2, 5.4, 5.7 (2.0) | — | — | — | не оценены |

## Д13. Известные ограничения (на потом)

- PostgreSQL (`dialect: postgresql` + `url`) не проверен: драйвера и сервера нет; тест 1.4 проверяет только разбор
  `dialect`/`url` без сервера.
- MySQL с сегодняшним `DDLBuilder` из `Services/sql` не работает: `TEXT PRIMARY KEY`, `CREATE INDEX IF NOT EXISTS`, двойные кавычки.
- Гонку `ADD COLUMN` разбирать повторным осмотром колонок, не текстом ошибки (1.4).
- Полнотекст в SQL-хранилище — предусловие 5.4.
- До Redis способность `retention` разделить на «по возрасту» и «по потолку».
- `cap_rows` — на журнал: болтливый прибор вытесняет записи остальных, пока у него нет своего журнала.
- Поле `node` конверта — под несколько линий на одном PostgreSQL (CTO §B, по желанию): в 1.0 нет, добавляется колонкой позже.
- Схема `data` на журнал — позже аддитивным полем паспорта (поправка 6); в 1.0 схема только у конверта (`EnvelopeV1`).
- Сессионная правка (L3) истекает через `session_ttl_sec` (300 с), журнал возвращается к нижнему слою; постоянная — существующий `observability.persist` (L2). `apply="policy"` в `APPLY_MODES` нет: поля политики помечены `"config"`.

## Д14. Фундамент `backend_ctl` и настройки (поправка 2; CTO `docs/reports/2026-11-27_journal-mcp-foundation-cto.md` §B)

Литералы — `contract-v1.md`, «Дополнения поправки 2». Коротко:
- **Области.** `storage` (общее хранилище: отвечает любой процесс), `process` (каждый процесс: `flush`, `stats`, очередь,
  `enabled`, `read` необщего), `by_storage`. Ответ каждой команды несёт `process`, `boot`, `config_rev`; свод MCP — по
  процессам с `missing`, без суммы.
- **Каталог** `journals()` отличает объявленный журнал от увиденного; `passport("nope")` — умолчание, им не судить.
- **Один канал настройки** — существующие слои: каждая смена секции (`config.reload`, истечение L3) → `reconfigure(section)` (1.5b); поля паспорта в схеме горячие или
  холодные (`FieldMeta(apply=...)`); неизвестный ключ — отказ по имени. Источник правды вне процесса: слои и `_policy`.
- **Защита внутри журнала:** имена на `_` закрыты в 1.1a раньше любой пишущей команды; запрет укорачивать защищённые — 1.5a.
- **След:** уборка, настройка и диагностическая запись через любой транспорт пишут в `audit`.
- **Сторож:** каждый член `IJournal` — команда или записанное исключение, каждая команда — область (1.1b, 1.3a, 1.3b).
- **Поправка D-C:** ручная уборка одного журнала (`journal.purge`) — такт, суженный до журнала; особого правила для `protected` нет (поправка 4).
- Отвергнуто: отдельные операции «хвост» и «пробная запись» (`read` + `after`, `record`); своя команда настройки рядом с
  `config.reload`; поле `node` сейчас.

## Д15. Направление после 1.0: «супер-журнал» (без задач и оценки)

Слово владельца (2026-11-27, дословно): «я считаю надо сделать хороший фундамент и на нём сделать журнал команд. затем когда
время будет будем остальное переносить. После этого может быть будет супер-журнал из которого можно будет обращаться ко всем
базам из одного gui и выполнять разные функции и операции.»

Порядок: 1.0 — фундамент и журнал команд; перенос остального (лента, логи, ошибки, статистика, аудит auth, действия) — потом;
«супер-журнал» — после этого: один GUI над всеми базами, с функциями и операциями.

Что фундамент уже даёт: порт `IJournalStorage` (Д4); одна база — один адаптер порта и одна строка фабрики (Д6); каталог
`journals()` — какие журналы, где лежат, объявлены ли; `capabilities()` — что умеет каждое хранилище (фильтр, сортировка,
текст, уборка); запрос и страница v1 с непрозрачным курсором; команды и MCP по областям (Д14).
Что не спроектировано: операции сверх чтения и уборки по политике — правка и удаление пользователем, запрос сразу к
нескольким базам, кроме ленты 2.5, запись в чужие базы, права на операции, выгрузка за пределами одного журнала.

## Д16. Действия в GUI и откат (после 1.0; поправка 8)

Слово владельца (2026-11-27, дословно): «кстати запомни чтоб журнал привязать потом к действиям в GUI чтобы во первых смотреть
кто нажимал (какой пользователь, какие кнопки, что изменял и тп) а также возможность отката типо ctrl+Z». Объём 1.0 не меняется.

Что есть (проверено по коду 2026-11-27): откат и повтор по снимкам — `multiprocess_prototype/adapters/dispatch/command_dispatcher.py`
(`undo` `:223`, `redo` `:241`), Ctrl+Z / Ctrl+Y привязаны в `frontend/app.py:923`; во фреймворке `actions_module` — `ActionBus`
(`bus.py:58`) с `forward_patch`/`backward_patch` (`builder.py:65-66`) и порт `IActionLogWriter` (`interfaces.py`,
`bus.set_log_writer` `bus.py:113`); `frontend/actions/bus_factory.create_action_bus` вне тестов никто не зовёт (только реэкспорт
в `frontend/actions/__init__.py`); `Services/sql/action_log` — FREEZE по решению плана (Д9), пометки в коде нет.

Предложения лида (не решение владельца): журнал только дописывает, откат — новое обратное действие с `ref_seq` на исходное;
физические команды приборов не откатываются; запись несёт поле, старое и новое; большие снимки живут в механизме отката, не в
`data` журнала (предел 8192); второго стека отката и второго журнала действий нет. Задачи: 5.5 (кто, элемент, что изменено) и
5.8 (откат), обе после 1.0.
