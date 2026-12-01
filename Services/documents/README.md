# documents — плоскость документов (аудит + вердикты)

## Назначение

Долговечное хранилище **документов** — записей, отвечающих на вопрос «что было решено»,
а не «что происходило». Два рода: аудит смен наблюдаемости (кто, когда, чем менял
настройку) и вердикты о качестве изделия («деталь N признана браком, уверенность 0.91»).

В документе аудита (задача 1.3g) `origin` — вход смены (`""` у смен командой, иначе `system`), а то, чем меняли
(`command:config.reload`, `ttl-sweeper`), лежит в `mechanism`. Документ больше 4096 байт режется: крупное поле заменяет
пометка `_truncated` с размером и началом, `mechanism` остаётся целым.

Отделено от диагностики намеренно и в обе стороны: чистка логов не имеет права унести
документ, а вечное хранение документов не должно распространяться на диагностику. Срок
хранения задаётся **по времени** и per-kind.

## Публичный API

Ре-экспорт из `__init__.py` (совпадает с `__all__`):

- `IDocumentSink` — приёмник документов, единственное, что видит фреймворк ([interfaces.py](interfaces.py))
- `IDocumentStore` — приёмник + чтение + ретеншен ([interfaces.py](interfaces.py))
- `DocumentStore` — реализация поверх `Services/sql` ([store.py](store.py))
- `KIND_AUDIT`, `KIND_VERDICT` — роды документов
- `make_document_sink(config)` — фабрика стока для сшивки из конфига ([wiring.py](wiring.py))

## Сшивка с фреймворком (Ф8.5, вариант B)

Фреймворк не имеет права импортировать `Services`, а живой сток ему нужен: аудит смен
наблюдаемости рождается внутри его процесса. Поэтому он знает **строку из конфига**:

```yaml
# multiprocess_prototype/backend/config/system.yaml
observability:
  documents:
    factory: "Services.documents.wiring:make_document_sink"
    config:
      db_path: data/documents.db
      retention_sec: {audit: 31536000, verdict: 315360000}
      purge_interval_sec: 3600
```

Фреймворк резолвит `factory` importlib'ом, зовёт с `config` и вешает результат на аудит
процесса; уборку исполняет такт heartbeat. Пустая `factory` → плоскости нет, поведение
прежнее. Отказ фабрики → процесс стартует без плоскости и **пишет WARNING с адресом
ключа**: молчаливый `sink is None` неотличим от «не настроено».

Экземпляр стока публикуется на процессе как `svc.document_sink` — второй клиент
(вердикты приложения) обязан писать в него же, а не заводить свой: один писатель на
процесс, одна БД на систему в режиме WAL.

## Использование

Создание (композиционный корень):

```python
from Services.documents import DocumentStore, KIND_AUDIT, KIND_VERDICT
from Services.sql.adapters.sqlite import SQLiteSyncAdapter
from Services.sql.configs import SQLManagerConfig

adapter = SQLiteSyncAdapter(SQLManagerConfig(url="sqlite:///documents.db", dialect="sqlite"))
adapter.setup()
store = DocumentStore(adapter, retention_sec={KIND_AUDIT: 90 * 24 * 3600})  # вердиктам срок не задан
```

Запись вердикта с линии — **не напрямую в стор, а через контекст плагина** (Ф8.7,
[ADR-PM-029](../../multiprocess_framework/modules/process_module/DECISIONS.md)). Сток у
процесса один и общий с аудитом; заведи плагин свой стор — писателей на файл стало бы
вдвое больше:

```python
ctx.write_document(
    KIND_VERDICT,
    "отбраковка #17: дефектов 2",
    action="reject", defect_count=2, min_defect_area=500,
)   # -> bool: False = плоскость не настроена ЛИБО запись отказала
```

Зовётся на СОБЫТИИ, а не на такте: `append` синхронный (медиана 3.6 мс, max 928 мс), а
бюджет кадра на 25–60 FPS — 16–40 мс. Образец писателя — `Plugins/control/robot_control`:
документ пишется на фронте решения pass→reject, поэтому серия кадров одного брака даёт
один документ (живой прогон: 95 → 1).

Чтение за период и уборка протухшего:

```python
store.query(kind=KIND_VERDICT, since=day_start, limit=50)   # свежие первыми
store.purge_expired()                                        # → число удалённых
```

## Ретеншен возвращает байты, а не только удаляет строки (3.1)

`DELETE` в SQLite файл не уменьшает: страницы уходят во freelist и ждут новых строк.
Ретеншен, который удалил документы и не вернул место, выполнил букву («строк нет») и не
выполнил смысла («приёмник не пухнет»). Поэтому:

1. файл живёт в режиме `auto_vacuum=INCREMENTAL`. Унаследованные файлы (родившиеся до
   задачи) переводятся разовой миграцией под гейтом `PRAGMA user_version` — режим страниц
   на непустой БД меняет только `VACUUM`, а он держит писателей, поэтому один раз за жизнь
   файла, а не на каждом открытии;
2. `purge_expired`, что-то удалив, возвращает свободные страницы ОС.

Оба условия нужны вместе: `auto_vacuum` без второго шага ничего не уменьшает, а второй шаг
без режима — не-операция. Механику держит `SQLiteSyncAdapter` (ADR-SQL-012), здесь —
политика: номер версии схемы и громкость.

Числа приёмки: легаси-файл `auto_vacuum` **0 → 2** при целых документах; удаление 150
крупных документов режет файл больше чем вдвое и оставляет **0** свободных страниц; на
контрольном файле в режиме 0 тот же ретеншен размера не меняет вовсе.

Что видно снаружи: `store.auto_vacuum` — режим, который файл имеет ФАКТИЧЕСКИ (не тот,
который просили); `store.pages_reclaimed` / `store.reclaim_failed` — сколько страниц
возвращено и сколько раз уборка отказала.

## Границы

**Что этот модуль НЕ делает:**

- не заводит своего движка, пула и DDL — таблицу собирает `DDLBuilder` из `SQLMeta`,
  вставку делает `GenericRepository`;
- не дедуплицирует: документ — событие, а не состояние, два одинаковых вызова дают две
  строки;
- не удаляет документы рода, для которого срок не задан. Молчание конфига не является
  разрешением потерять документ о качестве;
- не переносит историю `action_log` — это отдельное решение;
- не отвечает за диагностику. Логи и `ObservabilityStore` — соседняя плоскость.

**Зависит от:** `Services/sql` (репозиторий, адаптеры, DDL),
`multiprocess_framework.modules.data_schema_module` (`SchemaBase`).

**Кто импортирует:** композиционный корень (`multiprocess_prototype`). Фреймворк
импортировать этот пакет **не имеет права** (правило слоёв 9) и не импортирует — он знает
только `IDocumentSink`, то есть один вызов с `dict`.

## Почему сток, а не фильтр по уровню

Допуск в долговечное хранилище фреймворка гейтится severity (tap с `min_level="ERROR"`),
а документ — не severity: запись аудита пишется на INFO/WARNING и потому не доезжает туда
вообще (ADR-CRM-013, воспроизведено запуском). Здесь правило допуска выражено
**структурно** — у документа свой приёмник, и попадание в него не зависит от уровня.
Фильтра, который надо не забыть настроить, нет вовсе.

## Хранилище журнала (задача 1.4)

`DocumentStore` реализует ещё и порт журнала `IJournalStorage` (`Services/journal/interfaces.py`):
`write_batch`, `read`, `purge`, `policy`, `set_policy`, `close`, `capabilities`. Строка фабрики —
`Services.documents.wiring:make_journal_storage`; ключи `config`: `db_path` (умолч. `data/documents.db`),
`url`, `dialect` (умолч. `sqlite`), `busy_timeout_sec` (умолч. 5.0), прочие не читаются. Литералы —
`contract-v1.md` плана `plans/2026-11-27_journal-unified-service`, «Дополнения поправки 48» и «51».

- **Таблица.** Старая `documents` (6 колонок `DocumentRow`) плюс 24 колонки конверта
  (`schema.JOURNAL_COLUMNS`, каждая `NOT NULL DEFAULT`), добавленные `ALTER TABLE … ADD COLUMN` по одной;
  свежий файл проходит тот же путь. `journal` → `kind`, `data` → `payload_json`, `group` → `grp` (последняя
  колонка; у строк старого файла `''`). Миграция только добавляет.
- **Порядок открытия.** Колонки → `journal_meta` (`epoch`, `pos`, `policy`, `purged:<журнал>`) → новые индексы
  (`ix_documents_kind_pos`, `…_kind_subject_ts`, `…_kind_event_ts`, `…_kind_job_id`, `…_kind_grp_pos`) → нумерация строк с
  `pos = 0` одним `UPDATE … FROM` с `ROW_NUMBER() OVER (ORDER BY ts, rowid)`. Гонка `ADD COLUMN` двух
  процессов различается повторным осмотром новым инспектором.
- **Открытие без замка (поправка 56).** Схема сперва осматривается только чтением (колонки, `journal_meta`, ключи
  `epoch`/`pos`, индексы, есть ли строки `pos = 0` — по частичному индексу `ix_documents_pos_unnumbered`). Полная
  схема — ни одного пишущего оператора: чужой `BEGIN IMMEDIATE` открытию не мешает. Пишущий шаг отказал
  `database is locked` — шаг повторяется с нового осмотра до `SCHEMA_WAIT_SEC = 60.0` (или `busy_timeout_sec`, если
  он больше).
- **`pos`.** Каждая запись (`write_batch` и старый `append`) берёт номер из счётчика `journal_meta.pos` в своей
  транзакции; первый оператор транзакции — `UPDATE` счётчика (pysqlite не берёт замок на `SELECT`).
- **`prefix`** (поддерево, например по `group`) — диапазоном `[p + '.', p + '/')` и равенством `p`, не `LIKE`.
  Индекс `…_kind_grp_pos` нужен порядку по `group`; при порядке по `pos` SQLite берёт `…_kind_pos`.
- **Разбор запроса** — общий с памятью: `Services/journal/storage_query.py`. Сверх памяти SQL отказывает
  целому вне int64 и строке с одиночным суррогатом: на записи — `ValueError`, в запросе и курсоре — `bad_query`.
- **Отказы** несут только имя класса исключения (`RuntimeError("…(OperationalError)")`), без SQL и значений. Отказ
  порта — `StorageFailure` (подкласс `RuntimeError`, 1.5e) с `failure_cause` и `failure_code` (`SQLITE_BUSY`);
  закрытое хранилище — `StoreClosed`, нет порта — `NoPort`.
- **Открытие файла** у `make_document_sink` и `make_journal_storage` одно (`_open_store`): `auto_vacuum`,
  затем `PRAGMA journal_mode=WAL` с повтором при `database is locked` в пределах `busy_timeout_sec`.
- **Ограничения 1.0.** Порт есть только у SQLite-адаптера с `connection()`; иначе — плоскость как до 1.4,
  порт бросает `RuntimeError`. PostgreSQL не проверен (Д13: `rowid`, `json_each`, `COLLATE "C"`). Старый
  `purge_expired` отметок `purged:<журнал>` не пишет: курсор порта по такому журналу не узнает о потере.

## Стабильность

`contract` — README + `interfaces.py` с Pre/Post + контрактные тесты
([tests/test_contract.py](tests/test_contract.py), 17 тестов).
