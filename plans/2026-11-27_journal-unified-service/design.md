# Дизайн: единый сервис журнала (`Services/journal`), ред. 2

Спецификация для тестера и исполнителя. Основание — разбор `docs/reports/2026-11-26_journal-design.md` (ветка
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

**Отвергнуто:** класс журнала в `Services/device_hub` (решение владельца: отдельный сервис); журнал во фреймворке (SQL-стек
против правила слоёв); новый ключ конфига рядом с `documents` (второй шов на ту же работу).

## Д2. Хранилища: второго движка SQLite нет

- SQL-хранилище — `DocumentStore`, доделанный вперёд (1.4), на `Services/sql`. Старые `append`, `query(kind, since, until)`,
  `purge_expired`, `count` — FREEZE.
- Миграция старого файла (`B1` [Р]): сейчас `_ensure_schema` выполняет весь вывод `DDLBuilder.build_create_table`, где после
  `CREATE TABLE` идут `CREATE INDEX` (`ddl_builder.py:133-137,174` [Ч]). SQLite строит индекс по отсутствующей колонке как по
  строке-литералу, после `ADD COLUMN` `integrity_check` даёт «row 1 missing from index», чтение по индексу — 0 строк.
  Поэтому: первый оператор (`CREATE TABLE IF NOT EXISTS`) → добавить недостающие колонки (`ADD COLUMN … DEFAULT …`; ошибка
  «duplicate column» от соседнего процесса — не отказ) → только потом индексы. Список колонок — инспектором SQLAlchemy, не
  `PRAGMA` (PostgreSQL). Первым миграцию делает запускатель (1.5) до старта процессов; процессы её повторяют без вреда.
- Курсор (`B7` [Р]): `rowid` после полной уборки снова начинается с 1. Позиция — своя колонка `pos`, номер выдаёт счётчик
  в таблице `journal_meta` (`UPDATE … SET value = value + :n` в транзакции записи) — переносимо на PostgreSQL.
  `epoch` в той же таблице меняется, только если файл создан заново.
- `ObservabilityStore` (фреймворк, свой `sqlite3`) не переписывается: в 1.0 его оборачивает адаптер только для чтения (5.1).
- Горячие журналы (`device_command`, `user_action`) лежат в **другом файле** — `data/journal_hot.db`, чтобы не держать
  замок файла вердиктов (D-A).

## Д3. Конверт записи v1

| Поле | Кто ставит | Смысл |
|---|---|---|
| `v` | библиотека | 1 |
| `journal` | писатель | имя журнала; в SQL — колонка `kind` |
| `ts` | писатель, иначе библиотека | момент события, epoch-с |
| `process` | библиотека (`bind_process`) | имя процесса-писателя; до привязки `""` |
| `source` | писатель, иначе = `process` | кто записал: плагин или процесс, как сегодня (`test_verdict_real_wiring.py:92` ждёт `robot_control`) |
| `boot`, `seq` | библиотека | запуск процесса и номер записи в нём с 1 без пропусков; пропуск `seq` = потеря до хранилища |
| `event` | писатель | `admit`, `refuse`, `outcome`, `link`, `change`, `verdict`, `audit`, `action`, … |
| `summary` | писатель | строка для человека |
| `origin` | писатель | кто попросил: `gui`, `robot_io`, `backend_ctl`, `system`, имя плагина |
| `author`, `author_verified` | писатель; отметку — библиотека | пользователь или `system`; `false` до шага 3 |
| `subject`, `subject_kind` | писатель | про что: прибор, пользователь, изделие |
| `op`, `job_id`, `ref_seq` | писатель | операция; номер задания заказчика; у исхода — `seq` допуска |
| `outcome` | писатель | `done`, `failed`, `cancelled`, `unknown` |
| `reason_code`, `reason` | писатель | причина отказа или неудачи |
| `dur_ms` | писатель | длительность |
| `data` | писатель | прочее; JSON ≤ 8192 байт, обрезка с `_truncated` |
| `pos` | хранилище | позиция чтения; в запись писателя не входит |

Поля библиотеки писатель перекрыть не может (как `base.py:369-372`). Старый документ читается как v0: `journal = kind`, нет `seq`.

## Д4. API: одна точка импорта `Services/journal/interfaces.py`

**`IJournal`** (по одному на процесс; его сшивает фреймворк):
- `append(record: dict) -> bool` — шов `IDocumentSink`. `sync`-журнал: `True` = **записан** (смысл ADR-PM-028 не меняется);
  `queued`: `True` = принят в очередь. Поле `kind` понимается как `journal`.
- `record(journal, event, /, **fields) -> int` — то же ядро, возвращает `seq` (0 — не принят или не записан). **Почему оба:**
  `append` — замороженный шов фреймворка с `bool`; писателю команд нужен `seq` для `ref_seq` и ответа `accepted + seq + boot`.
- `read(q: dict) -> dict`; `capabilities(journal: str) -> dict`; `passport(journal: str) -> dict` (паспорт после разрешения — для окна).
- `purge_expired(now: float | None = None) -> int` — **единственная** операция уборки: срок и потолок всех журналов по
  политике из хранилища (Д7). Отдельного `purge(journal)` у журнала нет.
- `flush(timeout: float = 2.0) -> dict`, `close(timeout: float = 2.0) -> dict` — `{"written", "lost", "pending"}`;
  `bind_process(name: str) -> None`; `stats() -> dict`; атрибут `dropped: int`.
- `stats()`: `{"process", "boot", "journals": {имя: {"delivery", "accepted", "written", "dropped_queue", "lost_sink",
  "retried", "queue_depth"}}, "storages": {имя: {"path", "policy_rev"}}, "unknown_journal_writes", "last_sweep_ts"}`. `dropped` = сумма `dropped_queue + lost_sink`.
  `lost_sink` у `queued` асинхронен: тест сначала зовёт `flush`.
- Ни одна операция не бросает исключение наружу.

**`IJournalStorage`** (порт): `write_batch(records: list[dict]) -> int` (сколько записано); `read(q) -> dict`;
`capabilities() -> dict`; `purge(journal, *, older_than_ts=None, keep_last=None) -> int` (оба `None` → 0, ничего не удаляет);
`close() -> None`. Реализации: `Services/journal/memory_storage.py::MemoryStorage` (фабрика `make(config)`), SQL —
`Services.documents.wiring:make_journal_storage` (1.4), адаптер наблюдаемости (5.1).

**Запрос v1:** `{"journal": str | list[str], "where": {поле: значение | [значения]}, "since", "until", "text", "after",
"order": [[поле, "asc"|"desc"]], "fields", "limit"}`; `limit` 1…1000, по умолчанию 100.
**Страница v1:** `{"v": 1, "records": [...], "next": курсор, "has_more": bool, "lost": bool, "dropped": int, "error": null | {"code", "detail"}}`.
- Курсор — `{"epoch", "key", "pos"}`: `key` = значения полей `order` последней записи страницы. Следующая страница — строго
  после `(key, pos)` в направлении `order` (`asc` — больше, `desc` — меньше). Без `order` — `[["pos","asc"]]`. `next` есть
  всегда, кроме ошибки; на пустой странице — тот же `after`. У списка журналов — `{имя хранилища: курсор}`.
- `lost = true`: эпоха другая, или при `order` по `pos asc` `after.pos < journal_meta["purged:<журнал>"]` (наибольшая `pos`,
  удалённая уборкой).
- Ключ вне `capabilities()` → `error.code = "unsupported"`, `records = []`. Молча выполнить без фильтра нельзя (ADR-JRN-003).
- Неизвестный журнал: запись идёт в хранилище по умолчанию и не удаляется никогда (`unknown_journal_writes` +1); чтение
  читает там же — не ошибка; `delivery = sync`.

**Способности:** `{"shared", "durable", "filter": [...], "sort": [...], "text", "data_filter", "count", "cap", "retention"}`.

| Хранилище | shared | sort | text | чего нет |
|---|---|---|---|---|
| память | нет | все поля | нет | видно только своему процессу |
| SQL (`documents.db`, `journal_hot.db`) | да | поля конверта и `pos` | нет | фильтр по `data` |
| наблюдаемость (5.1) | да | `ts`, `pos` | да, если FTS5 есть (`search_available`) | запись, уборка (`retention=False`) |
| Redis (не в плане) | да | `pos`, `ts` | нет | фильтры кроме `journal`/`ts` |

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
Окно берёт журнал через `current_journal()` — его ставит `bind_process`. `backend_ctl` и хранилища в памяти читаются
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
                         retention_sec: 7776000, cap_rows: 500000, protected: true, exclude_ops: [get_telemetry, jog_hold]}
        user_action:    {title: Действия пользователя, storage: hot, delivery: queued, queue: 1024, retention_sec: 7776000, cap_rows: 500000}
```
Старая форма `{db_path, retention_sec: {род: с}}` читается как одно хранилище `main` и `sync`-журналы по родам. Строка фабрики
по умолчанию для неё — константа в `wiring.py` (строка, не импорт).
`queued`-журнал в хранилище, где есть `sync`-журналы, — предупреждение при разрешении.

## Д7. Срок и потолок: одно решение на всю систему (D-D)

Сегодня слой рецепта L2 доходит до процессов топологии (`assembler.py:95-104`, `launch.py:740-756` [Ч]); доходит ли он до
`ProcessManager`, не доказано (`B4` [Р]). Сток сшивается один раз на старте процесса (`process_module.py:788`;
`CONTROL_PANEL.md:356` [Ч]). Значит, при нескольких уборщиках процесс со значением по умолчанию удалит то, что рецепт велел
хранить дольше.
1. **Одно разрешение.** Запускатель (`launch.py`) один раз собирает `observability.documents` = L1 `system.yaml` ⊕ рецепт
   (`Services/journal/policy.py::resolve_journal_config`, чистая функция). Результат одинаков для каждого процесса. Сборка для
   смены топологии зовёт ту же функцию (п. 4).
2. **Политика лежит рядом с данными.** До старта процессов запускатель пишет в каждое общее хранилище запись служебного
   журнала `_policy` (`data: {rev, journals: {имя: {retention_sec, cap_rows}}}`). Тем же открытием он выполняет миграцию файла.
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
  не вытесняет другой. Сток воркера — обёртка: пачка не записалась → до `retry` повторов с паузой 0.05/0.2/0.8 с на потоке
  слива, потом `lost_sink += len`. Вызывающий не ждёт никогда.
- Замер (1.6): горячая нагрузка `queued` на `journal_hot.db` и параллельно вердикты `sync` на `documents.db`; цена записи
  вердикта p50/p99/max, цена `record()` у `queued`, счётчики потерь. Цели — в задаче; промах → эскалация, порог не двигать.

## Д9. Журнал, `Services/auth` и действия пользователя

- Аудит auth → журнал `auth_audit` (5.3); `AuditWriter` и `SqliteAuditStorage` — FREEZE; `auth_sessions` остаётся в auth.
- Действия пользователя (5.5): адаптер `IActionLogWriter` поверх журнала (порт фреймворка, `actions_module/bus.py:113`) —
  повторно используем, не дублируем; `Services/sql/action_log` — FREEZE. Точку отправки команд GUI согласовать с полосой Ф.
- Личность (шаг 3): `IAuthorVerifier` в `interfaces.py`; журнал ставит `author_verified`; команда не отклоняется никогда.

## Д10. Общая лента

`read` со списком журналов: журнал сам читает каждое хранилище и сливает страницы по `(ts, journal, pos)`; курсор —
`{хранилище: курсор}`. Фильтр, которого не умеет одно из хранилищ, даёт `unsupported` по имени хранилища (2.5).

## Д11. Стыки с другими планами (в обе стороны; чужие планы не правлю)

| План | Чем владеет | Даёт / берёт | Конфликт |
|---|---|---|---|
| `2026-11-21_observability-signal-contracts` (срез 0 в `main`: `15858154e`, `d42f188ac`; фазы 1–4 — 2.0) | store-tap, `ObservabilityStore`, отказы стора (1.10), один писатель на процесс (3.3, 3.4), FTS (4.13), инструменты `backend_ctl` (2.12) | даёт `BatchDrainWorker`; берёт порт хранилища и заказ на потолок по роду | 5.1 только читает их стор; 5.2, 5.4 — 2.0, после их 1.10, 3.3, 3.4; нового инструмента `backend_ctl` нет |
| `observability-unified-routing` (Ф8.5, Ф8.7; ADR-PM-028/029) | шов фабрики, такт уборки | даёт шов | смысл `append` у `sync` не меняется; ADR — только о команде `journal.read` и `bind_process` |
| `2026-11-26_device-common-base` (полоса К) | камеры | берёт конверт v1 в 2.0 (5.7) | файлы К не трогаем |
| `robot-protocol-v2`, полоса Р2 | `device_hub`, `robot_io`, вкладка робота | берёт журнал `device_command` и события `link` | фаза 4 BLOCKED до слияния `fix/modbus-link-drop`, `fix/robot-servo-intent` и согласия Р2 |
| полоса Ф | `frontend/app.py`, `process.py`, `bridge_impl.py`, `process_manager_process.py` | — | 3.3, 5.5 — по согласию |
| `queue/ORDER.md` | порядок | — | строки нет; предложение лиду: весь план в зоне 1.0 после строки 27.1, фаза 4 — после слияния веток Р2 |

## Д12. Бюджет по задачам: участники × ~56k на старт + работа

| Задача | Участники | Старт | Работа | Всего |
|---|---|---|---|---|
| 1.1 | teamlead, tester, reviewer | 168k | 450k | 0.62M |
| 1.2 | tester, teamlead (тот же), reviewer | 168k | 250k | 0.42M |
| 1.3 | developer, reviewer | 112k | 200k | 0.31M |
| 1.4 | teamlead, reviewer | 112k | 350k | 0.46M |
| 1.5 | developer, reviewer | 112k | 250k | 0.36M |
| 1.6 | developer, haiku | 112k | 120k | 0.23M |
| инъекции и CTO фазы 1 | haiku, cto | 112k | 330k | 0.44M |
| 2.1–2.5 | по developer + reviewer | 5 × 112k | 5 × 230k | 1.71M |
| 2.6 + CTO | tester, cto | 112k | 500k | 0.61M |
| 3.1–3.3 | teamlead, cto, teamlead, reviewer, developer, reviewer | 336k | 800k | 1.14M |
| 4.1–4.4 + CTO | teamlead/developer + reviewer ×4, cto | 504k | 1.15M | 1.65M |
| 5.1, 5.3, 5.5, 5.6 + CTO | developer + reviewer ×4, cto | 504k | 1.2M | 1.70M |
| **Итого 1.0** | | | | **~9.6M** |
| 5.2, 5.4, 5.7 (2.0) | — | — | — | не оценены |
