# Хранилище и порт

Порт `IJournalStorage`, хранилище в памяти, SQL-хранилище (`DocumentStore`), отбор, порядок, курсор на стороне хранилища, политика через порт. Часы возраста - `retention.md`.

## Порт: запись

Источник: поправки 2, 42, 64.

- **Порт.** `write_batch` получает нормализованное и сериализует строго (`json.dumps(data, ensure_ascii=False,
  allow_nan=False)`, без `default`) **всю пачку до первой вставки**: отказ → исключение, не записано ничего. Хранит и
  отдаёт копию (`json.loads`).
- `write_batch` отклоняет всю пачку (`ValueError`), если поле конверта не своего типа: числовое — конечное `int`/`float`,
  представимое во `float`, не `bool`; строковое — `str`; `bool` — `bool`. Отсутствующее поле получает умолчание.
  списки.
- Лишний ключ: занят и `data["extra.<ключ>"]` — приставка `extra.` добавляется ещё, пока имя не свободно. Несериализуемое
  значение → `write_batch` бросает, пачка не записана.

## Порт: общий набор `StorageContractSuite`

Источник: поправки 35, 39.

Набор `StorageContractSuite` — для хранилищ с записью. `make_storage()` каждым вызовом даёт новое пустое хранилище;
набор подаёт полные конверты. `close` дважды — не ошибка; `write_batch` и `set_policy` после `close` бросают, `read` и
`policy` работают. Поля, которого в записи нет, на чтении берётся умолчание `ENVELOPE_V1_FIELDS`. Ключ верхнего уровня
вне конверта (кроме `pos`, `cursor`) переносится в `data[ключ]`; занят — в `data["extra.<ключ>"]`.

## Способности (`capabilities`)

Источник: основа; поправки 35, 48, 86.

**Способности** памяти и SQL: `filter` — поля конверта без `data`; `sort` — они же и `pos`; `filter_ops` = `FILTER_OPS` (список - `read.md`).
**Способности SQL.** `shared`=True, `durable`=True, `filter` — поля конверта без `data`, `filter_ops` = `FILTER_OPS`,
`sort` — те же поля и `pos`, `text`=False, `data_filter`=False, `count`=False, `cap`=True, `retention`=True.

## Отбор и порядок

Источник: поправки 35, 39, 42, 48, 51, 56.

**Отбор.** `where` — dict `поле → скаляр | [значения] | {операция: v}`: скаляр — равенство, список — вхождение (пустой —
ничего), несколько операций — все сразу. `since`/`until` — по `ts`, включительно. Отбор идёт ДО `limit`; `has_more` ⇔
есть ещё подходящие записи.
**Порядок.** `order` — непустой список пар `[поле, "asc"|"desc"]`; строки сравниваются по кодовым точкам. Равные значения
идут по `pos` в направлении первого поля. Следующая страница — строго после записи курсора в этом порядке. При порядке по
`pos` из курсора берётся только `pos`; при ином порядке курсор, чей `key` не подходит по длине или типу, — `bad_query`.
- Отбор видит умолчание отсутствующего поля; несколько полей `where` — «и»; в SQL и памяти `pos` сравнивается числом.
- Типы `where`, `since`, `until`: числовое поле (и `ts`) принимает `int` и `float`, не `bool`; строковое — `str`; `bool` —
  `bool`, только равенство и вхождение (операции порядка над `bool` → `bad_query`; операция `prefix` — `groups.md`). `NaN` и `None` в
  `where` → `bad_query`. Строки в операциях порядка сравниваются по кодовым точкам.
- `since: None` и `until: None` — как отсутствующий ключ.
- Курсор: сперва эпоха (другая → `lost`, чтение с начала), потом форма. Курсор другого порядка той же длины и типов не
  распознаётся (ограничение 1.0).

## Негодный запрос, `lost`

Источник: поправки 35, 39, 42, 48, 51, 56.

**Негодный запрос** (`read` не бросает, `records=[]`, в `detail` нет значений): не та форма `where`/`order`/`since`/
`until`, пустой `{}` операций, тип значения не подходит полю (`bool` не число), чужой по форме курсор → `bad_query`; поле
вне `filter`/`sort` (в том числе `data`), операция вне `filter_ops`, `text`, `fields`, список журналов → `unsupported`.
**`lost`.** `true`: эпоха курсора другая (при любом порядке); либо порядок `[["pos","asc"]]` (и по умолчанию) и
`after.pos` меньше наибольшей `pos`, удалённой уборкой ЭТОГО журнала. Без `after` (или `""`) — `false`.
- Страница с ошибкой: `lost` = `false`.
- `detail` показывает не более 10 имён из запроса, каждое обрезано до 64 символов; значения не показываются.
- Курсор непрозрачен; его ключ обязан восстанавливать значение поля без изменений (в том числе отдельные суррогаты).
- Целое вне int64 в курсоре и одиночный суррогат в `where` или курсоре → `bad_query` (не исключение из `read`).
- `NULL` в старых `source`, `summary` читается как `""`; отбор и порядок видят то же (`COALESCE`).
- `read` (SQL): суррогат в имени журнала → `bad_query`; повтор поля в `order` в SQL берётся по первому вхождению (длина ключа
  курсора не меняется). `read` не держит замок экземпляра на время запроса.

## Политика хранилища через порт

Источник: поправки 13, 35, 39.

- `IJournalStorage.policy() -> dict`: последняя политика или `{}`; копия. `set_policy(policy: dict, /) -> None`: заменяет
  целиком; отказ → исключение. Форма: `{"rev": str, "journals": {имя: {"retention_sec": float | None, "cap_rows": int | None}}}`.
- Память — в объекте; SQL — ключ `policy` (JSON) в `journal_meta`, там же `purged:<журнал>`.
- Записи журнала `_policy` никто не пишет. `POLICY_JOURNAL` и отказ именам на `_` остаются; `read({"journal": "_policy"})` —
  пустая страница, без ошибки (`write.md`).
- Обрезка одна — журнала (байты, `_bytes`). Хранилище `data` с `_truncated` второй раз не оборачивает; `_original_len`
  остаётся только у старого `DocumentStore.append`.
**Политика.** `policy()` и `set_policy` — глубокие копии; без политики `{}`; несериализуемое в JSON — исключение, прежняя
политика остаётся.
- Политика хранится как после `json.loads(json.dumps(p, allow_nan=False))`: `NaN` → исключение, ключи → `str`, кортежи →

## Хранилище в памяти

Источник: основа; поправки 42, 73.

| | что |
|---|---|
| умеет | `write_batch`, `read` по `journal`/`after`/`limit`, `where`, `since`, `until`, `order`, `lost`, ключ вне конверта в `data`, `cursor`/`next`, `purge` |
| на прочее | `text` → `unsupported` |
| `filter` / `filter_ops` | все поля конверта кроме `data` / `FILTER_OPS` |
| `sort` | те же поля и `pos` |
Всегда: `shared`=False, `durable`=False, `text`=False, `data_filter`=False, `count`=False, `cap`=True, `retention`=True.
`stats()["storages"]["<имя>"]` = `{"path": "", "policy_rev": None}`. `close` хранилища данных не стирает.
> Спорное место: см. `questions.md`, В6.
- Под замком хранилища памяти берётся только снимок строк и отметка уборки; отбор, сортировка и выгрузка — вне замка.
- `memory_storage._matches(row, plan)`: имя, сигнатура и вызов через модуль сохраняются (на них стоят тесты 1.2).
- `memory_storage.make(config)`: `max_rows_per_journal` — нет ключа 100 000, `None` — без потолка; на журнал;
  вытеснение по `pos` тем же путём, что `purge(keep_last=…)`; `MemoryStorage.evicted(journal) -> int`.

## SQL: фабрика, диалекты, отказы

Источник: поправки 48, 51, 56.

**Фабрика.** `Services.documents.wiring:make_journal_storage(config) -> DocumentStore`. Ключи `config`: `db_path` (умолч.
`data/documents.db`), `url`, `dialect` (умолч. `sqlite`), `busy_timeout_sec` (умолч. 5.0); прочие ключи не читаются. Режима
только для чтения нет: потребителя в 1.0 нет (адаптер 5.1 открывает свой файл сам).
- Порт журнала есть только у `sqlite` с `adapter.connection`; на прочих диалектах методы порта бросают `RuntimeError`.
**Отказы.** `error.detail`, строки лога и текст исключений хранилища несут только имя класса исключения SQLAlchemy, не
`str(exc)` (в нём параметры запроса). Любой отказ открытия и миграции, кроме гонки `ADD COLUMN` (колонка есть после повторного
осмотра новым инспектором), выходит из `make_journal_storage` исключением.
**Ограничение (в Д13).** Строки, удалённые старым `purge_expired`, отметку `purged:<журнал>` не двигают: курсор порта
по такому журналу получит `lost=false` при потере. Старый `purge_expired` зовёт только `make_document_sink` (система на
нём не работает); риск — смешанный конфиг или откат, где старый сток и читатель порта открыли один файл.

## SQL: таблица и колонки

Источник: поправки 13, 48, 86.

**Таблица.** `documents` = старая таблица `DocumentRow` (6 колонок, не меняется) плюс колонки конверта, добавленные
`ALTER TABLE documents ADD COLUMN`. Свежий файл проходит тот же путь (старый `CREATE TABLE`, затем те же `ADD COLUMN`): у свежего
и мигрированного файла одна схема. Отображение: `journal` → `kind`, `data` → `payload_json`, `ts`, `source`, `summary` — свои
колонки; `doc_id` = `uuid4().hex`.
- Колонки (имя вид умолчание): `v` int 0, `process` text '', `boot` text '', `seq` int 0, `event` text '', `level` text '',
  `level_no` int 0, `repeats` int 1, `node` text '', `origin` text '', `author` text '', `author_check` text '',
  `author_verified` int 0, `subject` text '', `subject_kind` text '', `op` text '', `job_id` text '', `ref_seq` int 0,
  `outcome` text '', `reason_code` text '', `reason` text '', `dur_ms` real 0.0, `pos` int 0. Каждая `NOT NULL DEFAULT <умолч.>`.
- Тип по виду: `sqlite` — `TEXT`/`INTEGER`/`REAL`; `postgresql` — `TEXT`/`BIGINT`/`DOUBLE PRECISION` (не проверено, Д13).
- Новые индексы — только после всех `ADD COLUMN`: `ix_documents_kind_pos (kind, pos)`, `ix_documents_kind_subject_ts`,
  `ix_documents_kind_event_ts`, `ix_documents_kind_job_id`. Старые `ix_documents_ts`, `ix_documents_kind_ts` остаются.
- Колонка `node`: `node TEXT NOT NULL DEFAULT ''`. Колонка `grp` (поле `group`) и её индекс - `groups.md`.
- Старый DDL (до 1.4, `1b3e29b48`), литерал для фикстуры миграции (`''` — пустая строка SQL):
```
CREATE TABLE IF NOT EXISTS "documents" ("doc_id" TEXT PRIMARY KEY, "kind" TEXT NOT NULL, "ts" REAL NOT NULL,
  "source" TEXT DEFAULT '', "summary" TEXT DEFAULT '', "payload_json" TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS "ix_documents_ts" ON "documents" ("ts");
CREATE INDEX IF NOT EXISTS "ix_documents_kind_ts" ON "documents" ("kind", "ts");
```

## SQL: `journal_meta`, нумерация `pos`, транзакции

Источник: поправки 48, 51.

**`journal_meta(key TEXT PRIMARY KEY, value TEXT)`.** Ключи: `epoch` (uuid4 hex), `pos` (счётчик, целое текстом), `policy`
(JSON), `purged:<журнал>` (наибольшая `pos`, удалённая `purge`). `epoch` и `pos` заводятся `INSERT … ON CONFLICT(key) DO NOTHING`;
`epoch` хранилище читает из таблицы после вставки, свой uuid не берёт (у соседа мог быть свой).

**Нумерация.** Открытие хранилища одной транзакцией нумерует строки с `pos = 0` (старые строки и строки, дописанные старой версией
после отката): `pos = <счётчик до> + ROW_NUMBER() OVER (ORDER BY ts, rowid)`, счётчик растёт на их число. Нет строк `pos = 0` —
счётчик не меняется. Каждая запись в таблицу (`write_batch` и старый `append`) берёт `pos` из счётчика в своей транзакции.

**Транзакции.** pysqlite открывает транзакцию только перед изменяющим оператором: `SELECT` первым не держит замок, и соседняя
запись между ним и `UPDATE` теряется (проба: счётчик 1 вместо 11). Поэтому первый оператор каждой пишущей транзакции — изменяющий:
- `write_batch`: `UPDATE journal_meta SET value = CAST(value AS INTEGER) + :n WHERE key = 'pos'` → чтение `value` → `INSERT`
  пачки с `pos` от `value - n + 1` до `value` в порядке входа. Всё или ничего.
- старый `append`: тот же путь с одной строкой.
- `purge`: `INSERT` отметки `purged:<журнал>` со значением `'0'` `ON CONFLICT DO NOTHING` → выбор удаляемых и их наибольшей `pos`
  → `DELETE` → отметка = `max(старая, наибольшая удалённая)`. Отметка не убывает. Убирать может каждый процесс.
- `read`: сначала строки, затем отметка `purged:<журнал>` (отдельные чтения). Уборка между ними даёт лишний `lost=true`,
  пропуска молча не даёт.
- старый `purge_expired` не меняется и отметок не пишет.
- Счётчик `pos` начинается с `'0'`. `purge` после `close` выполняется, как в памяти.
- Тест восьми писателей: по 50 записей на процесс.

## SQL: открытие и миграция

Источник: поправки 48, 51, 56.

- **Гонка открытия (дефект есть и до 1.4).** `PRAGMA journal_mode=WAL` при одновременном открытии нового файла падает
  `database is locked` (проба: 9 из 120), `busy_timeout` не помогает. Общий помощник открытия повторяет эту прагму при этом
  отказе в пределах `busy_timeout_sec`; прочие отказы выходят исключением. Тест гонки — и на свежем файле: 5 раундов,
  в каждом новый файл и 8 процессов по барьеру.
- `ORDER BY ts, rowid` при нумерации — только SQLite: строка в ограничениях Д13.
- Схема сперва проверяется только чтением (колонки, ключи `epoch` и `pos`, индексы, есть ли строки `pos = 0`). Полная
  схема → открытие не берёт замок записи и ничего не пишет; чужой `BEGIN IMMEDIATE` открытию не мешает.
- Чего-то не хватает и пишущий оператор отказал `database is locked` → шаг схемы повторяется с нового осмотра не дольше
  `SCHEMA_WAIT_SEC = 60.0` (или `busy_timeout_sec`, если он больше). Прочие отказы — исключением сразу.
- Частичный индекс по `pos` для строк `pos = 0` разрешён (сверх названных индексов).

## SQL: значения и старые строки

Источник: поправки 48, 56.

**Значения.** `author_verified` на чтении — `bool`. Целое вне `[-2**63, 2**63-1]` в поле конверта → `write_batch` бросает
`ValueError`, пачка не записана; такое же целое в `where`/`since`/`until` → `bad_query`. Строка с одиночным суррогатом в поле
конверта или в `data` → `ValueError`, пачка не записана (pysqlite кодирует UTF-8 строго: проба `UnicodeEncodeError`). Строки
сравниваются по кодовым точкам (SQLite BINARY по UTF-8; PostgreSQL потребовал бы `COLLATE "C"`, вне объёма).
Ключи записи `doc_id`, `kind`, `payload_json` — не поля конверта: идут в `data` по правилу лишнего ключа.

**Строка до 1.4 на чтении порта** (у неё `v = 0` и колонки конверта по умолчанию). Поля конверта — из колонок; ключи `payload_json`
наверх не поднимаются, `data` = разобранный `payload_json` как есть. Пример: payload `{"origin": "gui", "subject": "x", "n": 1}` →
`v=0`, `origin=""`, `subject=""`, `data={"origin": "gui", "subject": "x", "n": 1}`, `source` и `summary` из своих колонок, `NULL`
в них → `""`. Битый `payload_json` → `data={"_payload_error": "invalid_json", "_raw": <первые 200 символов>}`; JSON не объект →
`"_payload_error": "not_a_dict"` (форма `from_document_row`). Строка с `_truncated` от старого `append` (`_original_len`) отдаётся
как есть.

**Старый `query` по строкам `write_batch`** — форма прежняя: `{doc_id, kind, ts, source, summary, **data}`; колонки конверта
наверх не выходят; ключ `data` с именем `doc_id`, `kind`, `ts`, `source`, `summary` перекрывает колонку (как сегодня).

**`close`.** Флаг: `write_batch`, `set_policy`, старый `append` (→ `False`, `dropped` +1) после него отказывают; `read` и `policy`
работают (при нужде заново `adapter.setup()`); повторный `close` — не ошибка. Адаптер отпускается (`dispose`), как сегодня.

## SQL: `purge` порта

Источник: поправки 48, 56.

- `purge`: `older_than_ts` = NaN — условие не задано (как в памяти ни одна строка ему не подходит); число вне float —
  `inf` своего знака; `keep_last` больше int64 — предел int64. Ни один из этих входов не удаляет больше памяти.

## Сторож границ

Источник: поправки 35, 37.

**Сторож границ.** Разбор AST всех `*.py` под `Services/`, `Plugins/`, `multiprocess_prototype/`, кроме `wiring.py`,
каталогов `tests/` и самих модулей хранилищ. Нарушение — любая форма импорта (`import a.b`, `from a.b import c`,
`from a import b`, относительный) модулей `Services.journal.memory_storage`, `Services.journal.observability_storage`,
`Services.documents.store`. Строки-фабрики — не нарушение. Сам сканер проверяется на `tmp_path`; просканированных
файлов > 0.
- Не нарушение: `__init__.py` пакета, которому принадлежит модуль хранилища (`Services/documents/__init__.py` реэкспортирует
  `DocumentStore`; то же для `Services/journal/__init__.py`). Прочие файлы этих пакетов сторож проверяет.

## Тесты хранилища: прочее

Источник: поправка 51.

- TESTS 1.4 — весь `Services/journal/tests` и `Services/documents/tests`; TESTS 1.4b — плюс `test_boundaries.py`.
