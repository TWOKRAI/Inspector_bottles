Заморожен 2026-12-01; действующий текст — `contract/`
# Контракт v1: литералы (к `design.md`; на него ссылаются 1.1, 1.1a, 1.2)

Имена, типы, умолчания, возвраты, коды. Слепому тестеру достаточно задачи, `design.md` и этого файла.

## Константы (`Services/journal/interfaces.py`)

- `ENVELOPE_V1_FIELDS: dict[str, object]` — поле → умолчание (изменяемые копируются на запись): `v`=0, `journal`="", `ts`=0.0,
  `process`="", `source`="", `boot`="", `seq`=0, `event`="", `level`="", `level_no`=0, `summary`="", `origin`="", `author`="",
  `author_check`="", `author_verified`=False, `subject`="", `subject_kind`="", `op`="", `job_id`="", `ref_seq`=0, `outcome`="",
  `reason_code`="", `reason`="", `dur_ms`=0.0, `data`={}. Без `pos` и `cursor`. Библиотека пишет `v`=1.
- `QUERY_KEYS` = `journal, where, since, until, text, after, order, fields, limit`; `PAGE_KEYS` = `v, records, next, has_more, lost,
  dropped, error`; `CAPABILITY_KEYS` = `shared, durable, filter, filter_ops, sort, text, data_filter, count, cap, retention`.
- `FILTER_OPS` = `("gte","lte","gt","lt")`; `DELIVERY_SYNC`="sync", `DELIVERY_QUEUED`="queued"; `OUTCOME_*` = `done, failed,
  cancelled, unknown`; `AUTHOR_CHECK_*` = `"", ok, no_pass, expired, bad_signature, no_verifier`.
- Коды `error.code`: `ERROR_UNSUPPORTED`="unsupported", `ERROR_BAD_QUERY`="bad_query", `ERROR_STORAGE`="storage_error",
  `ERROR_NOT_WIRED`="not_wired". `error` = `{"code": str, "detail": str}` или `None`.
- `LIMIT_DEFAULT`=100, `LIMIT_MAX`=1000, `DATA_CAP_BYTES`=8192, `POLICY_JOURNAL`="_policy", `RESERVED_PREFIX`="_".
- `STATS_KEYS` = `process, boot, journals, storages, unknown_journal_writes, reserved_rejected, passport_unknown_keys,
  bad_records, bad_field_values, last_sweep_ts`.
- `journals.<имя>`: `delivery, accepted, written, dropped_queue, lost_sink, retried, queue_depth, disabled, rejected_closed`.
  Журналы паспорта есть в `stats()` с начала, прочие — с первого обращения на запись.

## Разбор входа

- `append(record)`: непустой `kind` сильнее `journal`; ключ `kind` не хранится. `record(journal, event, /, **fields)`:
  позиционные `journal` и `event` сильнее одноимённых ключей и `kind` из `fields`; эти ключи не хранятся и в `data` не идут.
- Нет ни `kind`, ни `journal` (или не непустая строка), `record` не dict → `False`/0, `bad_records` +1.
- `v`, `process`, `boot` писателя перекрываются молча. Свой `seq` писателя (аудит: `observability_audit.py:260,344`) →
  `data["seq"]`.
- `ts`: нет или `None` → время библиотеки; не `int`/`float`, `bool`, не конечное → время библиотеки, `bad_field_values` +1.
  `level_no`: `None` → 0; не `int` или `bool` → 0, `bad_field_values` +1. `source`: `None` или `""` → `process`.
- Остальные строковые поля конверта: `None` → `""`; не `str` → `str(value)`. `ref_seq`, `dur_ms`: `None` → 0; не число
  или `bool` → 0, `bad_field_values` +1. Значения писателя в `author_verified` до 1.1a не определены.
- `data` не dict → `{"value": data}`. Лишний ключ верхнего уровня → `data[ключ]`; занят → `data["extra.<ключ>"]`.
- `_truncated`: если `len(json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")) > 8192`, то `data` =
  `{"_truncated": True, "_bytes": <этот размер>, "_head": <первые 1024 символа той строки>}`.

## Журнал

- `record` → `seq` принятой записи; 0 — не принята. У `sync` неудача хранилища тоже расходует `seq` (пропуск = потеря).
- Выключенный (`enabled: False`): `append` → `False`, `record` → 0, хранилище не зовётся, `journals.<имя>.disabled` +1.
- После `close`: `append` → `False`, `record` → 0, `rejected_closed` +1; `read` из памяти работает (для SQL решает 1.4).
- `dropped` = сумма по журналам `dropped_queue + lost_sink + rejected_closed`, плюс `bad_records`.
- `sync`: `accepted` +1, затем `written` или `lost_sink`. `queued`: `retry`=3 — всего 4 попытки, паузы 0.05/0.2/0.8 с;
  `retried` — число повторных вызовов `write_batch`.
- `write_batch` — всё или ничего: пишет всё и возвращает `len(records)`, иначе бросает. Короткий возврат — недостача в
  `lost_sink`, **без повтора**.
- `flush`/`close` → `{"written","lost","pending"}`, накопительно по `queued`-журналам: `lost` = `dropped_queue + lost_sink`,
  `pending` = `accepted - written - lost`. Брошенное на `close` входит в `lost_sink`.
- `purge_expired(now=None)` (`now` → `time.time()`), по паспортам для хранилищ в памяти: удаляет `ts < now - retention_sec`,
  затем сверх `cap_rows` старые по `pos`; возвращает число удалённых; неизвестный журнал не трогает.
- `exclude_ops` журнал **не** применяет: это фильтр писателя (4.1), он читает `passport()`.
- `passport(journal)` → dict всех полей паспорта; неизвестный журнал → умолчания. `capabilities(journal)` → от его хранилища.

## Паспорт и фабрика

- Умолчания `JournalPassport`: `title`="", `storage`="" (значит `default_storage`), `delivery`="sync", `queue`=1024,
  `retry`=3, `retention_sec`=None, `cap_rows`=None, `columns`=[], `events`=[], `protected`=False, `enabled`=True,
  `exclude_ops`=[]. `JournalSinkConfig`: `default_storage`="", `storages`={}, `journals`={}.
- `make_journal_sink(config)` бросает `ValueError` только если `storages` пуст (в том числе `{}`) или `default_storage` не из
  него. Фреймворк тогда пишет WARNING и плоскость не поднимает. Старая форма `{db_path, ...}` — 1.4.
- Отказ одного не выключает остальные. `storage` паспорта не из `storages` → `default_storage` и строка лога. Фабрика
  не-default хранилища бросила → его журналы отказывают (`append` → `False`, `lost_sink` +1), остальные работают, строка
  лога. Бросила фабрика default-хранилища → исключение выходит из `make_journal_sink`.
- Хранилище: `storages.<имя> = {"factory": "модуль:атрибут", "config": {}}`, разбор `resolve_factory` фреймворка
  (`observability_wiring.py:1220`); вызов `factory(config) -> IJournalStorage`. Память:
  `Services.journal.memory_storage:make`; тест подставляет своё так же (`Services.journal.tests.<модуль>:make_x`).
- `current_journal()` до `bind_process` → `NullJournal`; второй `bind_process` (другого журнала) побеждает;
  `wiring.reset_current_journal()` — для тестов. `journal_of(services)`: атрибут `document_sink`; нет его или у объекта нет
  `record` и `read` → `NullJournal`.
- `NullJournal`: `append` → `False`, `record` → 0, `append_records` → 0 (`dropped`: +1 на `append` и `record`, +`len` на `append_records`); `read` → пустая страница с
  `error.code="not_wired"`; `capabilities`, `passport`, `stats` → `{}`; `purge_expired` → 0; `flush`, `close` → нули.

## Чтение

- Страница: `next` — **всегда строка**: курсор последней записи; пустая страница и ошибка — переданный `after`, без него —
  начальный курсор (чтение с него видит всё с начала). `cursor` записи — строка; клиент их не разбирает.
- Запись на чтении: все поля `ENVELOPE_V1_FIELDS` + `pos` + `cursor`.
- `dropped` страницы — `dropped_queue + lost_sink` журнала из запроса в этом процессе. `lost` — Д4.
- Неизвестный ключ запроса, нет `journal`, `limit` вне 1…1000, неразборчивая строка `after` → `bad_query`, `records=[]`. Хранилище бросило →
  `storage_error`. `since`/`until` включительны по `ts`.
- `journal` списком — с 2.5; до того `unsupported`. `fields` не реализует ни одна задача: `unsupported`.

## Хранилище в памяти

| | 1.1 | после 1.2 |
|---|---|---|
| умеет | `write_batch`, `read` по `journal`/`after`/`limit` в порядке `pos`, `cursor`/`next`, `purge` | плюс `where`, `since`, `until`, `order`, `lost`, ключ вне конверта в `data` |
| на прочее | `where`, `since`, `until`, `text`, `order` (кроме `[["pos","asc"]]`) → `unsupported`; `lost`=False | `text` → `unsupported` |
| `filter` / `filter_ops` | `[]` / `[]` | все поля конверта кроме `data` / `FILTER_OPS` |
| `sort` | `["pos"]` | те же поля и `pos` |

Всегда: `shared`=False, `durable`=False, `text`=False, `data_filter`=False, `count`=False, `cap`=True, `retention`=True.
`stats()["storages"]["<имя>"]` = `{"path": "", "policy_rev": None}`. `close` хранилища данных не стирает.

## Дополнения поправки 2 (2026-11-27; основание — CTO `docs/reports/2026-11-27_journal-mcp-foundation-cto.md` §B)

Только дописывание. Литерал доставляет задача в скобках. Сданное 1.1 не меняется, кроме «Копии `data`» (решение лида по
ревью 1.1, правит автор 1.1).

### Запись, паспорт, каталог (1.1, 1.1a, 1.1b, 1.2)

**Копия `data` (1.1, поправка 5, арбитраж CTO).** Писатель и читатель объектов с хранилищем не делят. Два слоя.
- **Библиотека** (`Journal`, одна функция до любого хранилища, numpy не импортирует): ключ → `str(key)`; ключи,
  совпавшие после приведения, — побеждает позднее значение, в тот же dict добавляется `_collisions: [ключи]`; `bool`,
  `int`, `float`, `str`, `None`, `list`, `tuple`, `dict` — как в JSON; `numbers.Integral` → `int`, `numbers.Real` →
  `float`; объект с `.item()` без длины (скаляр numpy, и `bool_`) → `.item()`; объект с `.tolist()` → `.tolist()`;
  не-конечное число → `None`; прочее → `str(v)` (бросил — `None`); суррогаты → `?`.
- `stats()["data_normalized"]` (в `STATS_KEYS`): +1 за каждый совпавший ключ, не-конечное число и уход в `str(v)` или
  `None`. Приведения чисел без потери не считаются.
- **Поправка 6 (экспресс-ревью `a49025711`, решение лида).** Значение с целым атрибутом `size` больше `DATA_CAP_BYTES`
  (массив) не разворачивается никогда: весь `data` → `{"_truncated": True, "_bytes": 0, "_head": ""}` (массив 480×640×3 стоил
  0.62 с на потоке писателя до той же обрезки). Преобразование бросило → `str(v)`, бросил и он → `None` (`data_normalized` +1);
  запись не теряется никогда. Контейнеры читаются со снимка (`list(items)`): писатель может менять их параллельно.
- **Предел.** Больше `DATA_CAP_BYTES` → `_truncated` (форма — «Разбор входа»). Вложенность глубже 32 уровней (`data` —
  уровень 1) → `{"_truncated": True, "_bytes": 0, "_head": ""}`. Предел — константа, не предел рекурсии.
- **Порт.** `write_batch` получает нормализованное и сериализует строго (`json.dumps(data, ensure_ascii=False,
  allow_nan=False)`, без `default`) **всю пачку до первой вставки**: отказ → исключение, не записано ничего. Хранит и
  отдаёт копию (`json.loads`).

**Порядок и тождество (1.2: README и общий набор).** Порядок чтения задаёт `pos`. `seq` — тождество, не порядок (параллельные
`sync`-писатели: 23 инверсии на 1000). Тождество записи — `(process, boot, journal, seq)`; пропуск `seq` — потеря только после
завершения записей «в полёте». Курсор при `order` по `ts` или `seq` пропускает запись, записанную позже с меньшим ключом;
чтение без пропусков — только `[["pos","asc"]]`. Курсор записи из `[["pos","desc"]]` годен как `after` для `[["pos","asc"]]`
того же хранилища (отдаёт записи с большей `pos`): так читается хвост.

**Паспорт: разбор по полю (1.1b).** Негодное значение сбрасывает к умолчанию **только своё поле** (выключенный журнал не
включается): `passport_bad_values` +1, строка лога «журнал.поле» без значения. Негодны: не тот тип, `bool` вместо числа,
`retention_sec < 0`, `cap_rows < 0`, `queue < 1`, `retry < 0`. `0` сохраняет смысл (`retention_sec=0` — удалить всё с
`ts < now`; `cap_rows=0` — не оставить ни одной); `None` — без срока / без потолка. Неизвестный ключ на сборке — счётчик, лог и
имя в `journals()[имя]["unknown_keys"]`; на `reconfigure` — отказ по имени.
- Поля помечены в схеме `FieldMeta(описание, apply=...)` (`data_schema_module`): горячие `PASSPORT_LIVE_FIELDS` = `title,
  columns, events, enabled, exclude_ops` (`apply="live"`); политика `PASSPORT_POLICY_FIELDS` = `retention_sec, cap_rows`
  (`apply="config"`: действует с публикации `_policy` — запуск и смена топологии; значения `"policy"` в закрытом
  `APPLY_MODES` нет, `field_meta.py:109`); холодные `PASSPORT_RESTART_FIELDS` = `storage, delivery, queue, retry, protected`
  (`apply="restart"`: смена `queue`/`delivery` на живом воркере не делается). Поправка 4.
- Новый журнал — одна запись `journals.<имя>`; новое хранилище — одна строка `storages.<имя>.factory`; кода не нужно.
- `config_rev: str` — первые 12 hex `sha256` канонического JSON (`sort_keys=True`) действующего `observability.documents.config`;
  есть в `stats()` и `journals()`. Одинаковый конфиг — одинаковая ревизия в каждом процессе.
- `STATS_KEYS` дополняют: `config_rev`, `passport_bad_values` (1.1b), `verifier_failed` (1.1a), `sweep_without_policy`,
  `policy_rejected`, `reconfigure_applied`, `reconfigure_rejected` (1.5, 1.5a).
- `PAGE_MAX_BYTES` = 1048576: `read` режет страницу, когда JSON записей превысит предел (минимум одна запись), `has_more=True`,
  `next` = курсор последней отданной (1.1b).

**Каталог (1.1b).** `IJournal.journals() -> dict`, не бросает: `{"v": 1, "process", "boot", "config_rev": str,
"default_storage": str, "journals": {имя: {"declared": bool, "passport": dict, "storage": str, "capabilities": dict,
"unknown_keys": [str]}}, "storages": {имя: {"factory": str, "status": "ok"|"failed", "shared": bool}}}`. `journals` —
объявленные паспортом (`declared=True`) и увиденные на записи необъявленные (`False`); `""` и ни разу не виденное имя не
входят (`passport("nope")` остаётся умолчанием, отличать — по `journals()`). `NullJournal.journals()` → `{}`.

**Порт проверки автора (1.1a; 3.1/3.2 наполняют без правки `IJournal` и конверта).** `IAuthorVerifier` (`Protocol`,
`runtime_checkable`): `verify(request: dict, /) -> dict`. Запрос `{"credential": значение писателя или None, "author",
"origin", "journal", "event", "op", "subject": str, "ts": float}`; ответ `{"check": str}`, прочие ключи в 1.0 не читаются.
Конфиг `JournalSinkConfig.author_verifier` = `{"factory": "модуль:атрибут", "config": {}}`, умолчание `{}`; разбор
`resolve_factory`, вызов `factory(config)`.
- Нет проверяющего → `author_check=""`, `verify` не зовётся. Есть → зовётся на каждой принятой записи на потоке писателя;
  `check` из принятого набора (раздел «Пачка, отказы, ключи входа») → `author_check`. Бросил, вернул не dict или `check` вне
  набора → `author_check = "verifier_failed"` (`AUTHOR_CHECK_VERIFIER_FAILED`), `verifier_failed` +1. Фабрика не построила
  проверяющего → `"no_verifier"` у всех записей и строка лога. `credential` снимается всегда и никуда не пишется. Из-за
  проверки автора запись не отклоняется никогда; отказы по имени на `_`, `enabled` и `close` — свои (раздел ниже, поправка 7).

### Пачка, отказы, ключи входа (1.1a; поправка 7, стадия 0 задачи 1.1a)

**Ключи входа.** `credential`, `cursor`, `author_check`, `author_verified` снимаются только как ключи верхнего уровня, молча,
и не идут ни в `data`, ни в `data["extra.*"]`; содержимое `data` писателя журнал не просматривает. С 1.1a значения писателя в
`author_check` и `author_verified` отбрасываются всегда (с проверяющим и без).

**Имя на `_`.** `append` → `False`, `record` → 0, `append_records` пропускает запись; `reserved_rejected` +1. Проверка раньше
`close` и `enabled`; хранилище не зовётся, `seq` не расходуется, имя не появляется в `stats()["journals"]` и `journals()`;
`dropped`, `bad_records`, `unknown_journal_writes` не растут. `read({"journal": "_policy"})` не отклоняется: `error` `None`,
`records` `[]` (чтение `_policy` хранилищем — путь `purge_expired`, 1.5).

**Порт проверки автора, края.** Запрос — ровно 8 ключей (выше), значения конверта после разбора входа, `credential` — объект
писателя как есть. Принимаются `"", ok, no_pass, expired, bad_signature, no_verifier`; прочее, в том числе `verifier_failed` и
не-строка, → `verifier_failed`. `author_verifier: {}` — проверяющего нет. Нет `factory`, не разрешилась, бросила или вернула не
`IAuthorVerifier` → `no_verifier`, построение журнала не падает. Для отклонённых записей (`_`, выключен, закрыт, негоден)
`verify` не зовётся. Строка лога об отказе проверяющего или его фабрики несёт только имя класса исключения: ни сообщения,
ни `repr`, ни `config`, ни запроса.

**`append_records(records) -> int`.**
- `records` не `list` → 0, `bad_records` +1. Пустой список → 0, хранилище не зовётся.
- Каждый элемент разбирается как в `append`; негодный, выключенный и на `_` пропускаются со своим счётчиком по записи
  (`bad_records`, `disabled`, `reserved_rejected`), остальные пишутся. `seq` и порядок внутри `write_batch` — по входному
  списку. Возврат — число записанных.
- Группа — записи одного хранилища, один `write_batch` на группу. `write_batch` бросил или хранилища нет → `lost_sink` +1 на
  каждую запись группы в её журнале, `seq` израсходован, повторов нет (и у `queued`), остальные группы пишутся. Короткий
  возврат n: первые n записей группы — `written`, остальные — `lost_sink`.
- После `close` → 0, `rejected_closed` +1 на запись; `close` ждёт пачку в полёте.
- `queued`-журнал: пачка идёт мимо очереди; `accepted`, `written`, `lost_sink` растут как у `sync`; после возврата
  `flush()["pending"]` этих записей не содержит. Порядок `pos` относительно ещё не слитой очереди не обещан.
- Замки: на группу берутся замки имён всех её `sync`- и неизвестных журналов по `sorted(имя)` и держатся только вокруг
  `write_batch` группы; `queued` замка имени не берёт; строки лога — вне замков.
- Схлопывания у пачки нет (1.1c): журнал с открытой серией сначала пишет её сводку (до замков группы) и закрывает серию.

Ответы лида на вопросы слепого тестера 1.1a (поправка 11):
- Отказ `verify` и отказ фабрики пишутся в лог (по разу на журнал, только имя класса исключения).
- Счётчик `verifier_failed` растёт только при `author_check == "verifier_failed"`; при `no_verifier` не растёт.
- Запись паспорта с именем на `_` отбрасывается с предупреждением: в `stats()["journals"]` и `journals()` её нет.
- «`credential` как есть» — тот же объект, без копии.
- `verify` зовётся и тогда, когда хранилище журнала не поднялось (запись уходит в `lost_sink`); для отклонённых — нет.
- Словарь писателя библиотека не меняет.

### Защита и настройка (1.5a)

**Запрет укорачивать защищённые (1.5a).** У журнала с `protected: true` в L1 слой выше L1 (рецепт, спутник, `reconfigure`)
не может понизить `retention_sec`/`cap_rows`, поставить `protected: false` или `enabled: false`. Отвергнутое не применяется,
остаётся L1; строка `rejected_overrides` (`{"journal", "field", "layer": "recipe"|"companion"|"runtime", "kind":
"lower"|"unprotect"|"disable"|"invalid"}`, без значения), `policy_rejected` +1, строка лога. Повышать можно.
- «Ниже»: `keep(v) = +∞ при None, иначе v`; понижение ⇔ `keep(новое) < keep(L1)`: при `None` в L1 любое число — понижение,
  `0` — наименьшее; негодное — `kind="invalid"`.
- Разрешение — `JournalSinkConfig.allow_protected_lowering: bool = False`, берётся **только из L1**; выше L1 — `invalid`.
  Пол — `protected_floor: {журнал: {"retention_sec", "cap_rows"}}`, ставит `resolve_journal_config`; нет его — значения сборки.

**Настройка (1.5a).** `IJournal.reconfigure(section: dict, /) -> dict`, не бросает: `{"applied": [путь], "needs_restart":
[путь], "rejected": {путь: код}, "config_rev": str}`; путь — `journals.<имя>.<поле>` или ключ верхнего уровня. Коды:
`unknown_field`, `invalid`, `protected`, `reserved` (имя на `_`). Горячие поля — сразу в этом процессе; поля политики,
холодные, `storages`, `default_storage`, `author_verifier`, удаление журнала — `needs_restart` (`_policy` публикуют только
запуск и смена топологии, Д7); новый журнал на существующем хранилище — `applied`; запрет выше проверяется раньше
(`protected`). Поправка 4: фреймворк зовёт `reconfigure` на **каждую** смену разрешённой секции — `config.reload` и истечение
сессионного слоя L3 (`session_ttl_sec`, умолч. 300 с, `observability_layers.py:37-41`); после истечения журнал и `config_rev`
возвращаются к нижнему слою. Постоянная правка — существующим `observability.persist` (L2). Своей команды настройки нет.

### Команды и `backend_ctl` (1.1b, 1.3a, 1.3b)

**Области и карта команд (1.1b — константы и сторож; 1.3a — команды).**
- `JOURNAL_COMMAND_MAP` (член `IJournal` → команда): `read`→`journal.read`; `journals`, `passport`, `capabilities`→`journal.journals`;
  `stats`, `dropped`→`introspect.observability`; `flush`→`journal.flush`; `purge_expired`→`journal.purge`;
  `reconfigure`→`config.reload`; `record`, `append`→`journal.record`. `JOURNAL_COMMAND_EXCLUSIONS`: `append_records` (пачка для
  кода со своим потоком), `close`, `bind_process` (только фреймворк).
- `JOURNAL_COMMAND_SCOPES`: `storage` (общее хранилище: отвечает любой один процесс) — `journal.purge`; `by_storage` (`storage`
  при `capabilities.shared`, иначе `process`) — `journal.read`; `process` (каждый процесс) — `journal.journals`,
  `journal.flush`, `journal.record`, `introspect.observability`, `config.reload`.
- Ответ каждой команды `journal.*`: `{"status": "ok"|"error", "process", "boot", "config_rev", ...}`; отказы `reason`:
  `journal_not_wired`, `journal_failed` (+ `_process_warn`), `bad_page` (страница не dict, 1.3), `unsupported`, `protected`,
  `undeclared`, `not_written`.
- `journal.journals {}`; `journal.flush {"timeout": 0<t≤5, умолч. 2.0}`; `journal.purge {"journal": str}` →
  `purge_expired(journal=имя)` (поправка D-C); `journal.record {"journal", "event"="diag", "summary"=""}` →
  `record(..., origin="backend_ctl")`; журнал не объявлен паспортом (`journals()[имя]["declared"]` ложно или имени нет) →
  `undeclared`; `protected` → отказ (вторая линия: `_` закрыт в журнале, 1.1a). Хвост — `journal.read` с `after`.
- `purge_expired(now=None, *, journal: str | None = None) -> int`: без `journal` — все (такт, как было); с `journal` — такт,
  суженный до одного журнала: удаляет ровно то, что удалил бы такт, соседние не трогает; особого правила для защищённых нет
  (поправка 4).
- След: `journal.purge`, `journal.record` и `config.reload` секции `documents` пишут запись в `audit` (`origin="backend_ctl"` или
  отправитель команды, `author`, `op` = имя команды) — тем же писателем аудита наблюдаемости.

**MCP `backend_ctl` (1.3b).** Инструмент `journal` (класс `read`): `op` ∈ `journals, read, stats`; `journal_admin` (класс `write`,
аудит): `op` ∈ `flush, purge, record`. Настройка — существующий `config_reload_verified`. Команды `process`-области — всем
процессам из `capabilities`; свод по процессам `{"by_process": {имя: ответ}, "missing": [имя]}`, без суммы; `storage` — первому
ответившему.

## Дополнения поправки 6 (2026-11-27; владелец ответил «да» на три рекомендации координатора)

### Схема конверта и шкала важности (1.1d)

- `EnvelopeV1(SchemaBase)` в `interfaces.py` — одно описание конверта: у каждого поля тип, заголовок
  (`FieldMeta(описание)`) и порядок (`FieldMeta(ui_order=n)`). `ENVELOPE_V1_FIELDS` выводится из схемы (поле → умолчание),
  второго списка нет. Новое поле `repeats: int` = 1 (схлопывание, 1.1c); порядок прочих полей — как в «Константах».
- Проверки Pydantic на каждой записи нет: негодное значение записи не роняет, правила «Разбор входа» прежние.
- `journals()` дополняется ключом `"envelope": [{"field", "title", "type", "order"}]` — заголовки колонок окна берутся отсюда.
- `level_no` — шкала фреймворка (OTel SeverityNumber, `channel_routing_module/levels.py:61-67`: DEBUG 5, INFO 9, WARNING 13,
  ERROR 17, CRITICAL 21). Нет `level_no` (или `None`), есть `level` → `severity_of(level)` (`levels.py:116`); незнакомое имя
  → 0. Явный целый `level_no` писателя в 0…24 сильнее; иное (не целое, `bool`, вне 0…24) — как отсутствующий, `bad_field_values`
  +1 (поправка 7). Порог «предупреждение и выше» — `{"level_no": {"gte": 13}}`.
- `str()` поля конверта бросил → умолчание поля, `data_normalized` +1; ключ записи, чей `str()` бросил, → `data["extra.None"]`.
  Запись не теряется (поправка 7, остатки 1.1).

### Схлопывание повторов (1.1c)

- Паспорт: `collapse_events: list[str]` (умолч. `[]`; `device_command`: `["refuse"]`), `collapse_sec: float` (умолч. 60);
  оба в `PASSPORT_LIVE_FIELDS`. `admit` и `outcome` не схлопываются никогда (на них ссылается `ref_seq`): в списке —
  игнор и `passport_bad_values` +1.
- Ключ серии: `(journal, event, subject, op, reason_code, reason, origin, author, outcome)`. Первая запись серии пишется
  сразу, как обычно. Такие же следом не пишутся: `journals.<имя>.collapsed` +1; `append`/`record` возвращают то же, что
  вернула первая (её `seq` или 0 / `True` или `False`); `seq` не расходуется, пропуска нет.
- Сводка — одна запись: поля ключа, `repeats` = число непереданных повторов, `ts` = время последнего,
  `data["collapse"] = {"first_ts", "first_seq"}`; берёт свой `seq`. Пишется, когда в журнал приходит другая запись, когда
  при записи, `flush`, `close` или `purge_expired` видно, что от первой прошло `collapse_sec`, и на `flush`/`close`. Своего
  потока нет. Хранилище только дописывает: сохранённая строка не правится никогда.
- Решение «повтор» не зависит от успеха записи: отказ хранилища на первой не превращает повторы в поток попыток.
  Состояние серии — под замком имени журнала; два потока с одинаковой записью дают одну серию.
- Убитый процесс теряет несведённый счёт серии (первая запись уже в хранилище или очереди) — как очередь `queued` (ADR-JRN-002).

## Команда `journal.read` и шов (1.3; поправка 8, стадия 0 задачи 1.3)

- Регистрация — `_register_journal_commands()` через `self._typed`; параметры `JournalReadParams` (`extra="forbid"`):
  `journal: Optional[Union[str, List[str]]] = None`; `where: Optional[Dict[str, Any]]`; `since`, `until`: `Optional[float]`; `text`,
  `after`: `Optional[str]`; `order: Optional[List[Any]]`; `fields: Optional[List[str]]`; `limit: Optional[int]`; все `= None`.
  Чужой тип → `{"success": False, "process", "command": "journal.read", "reason": str}` (разбор фреймворка). Без `journal`
  команда сама не отказывает: `status="ok"`, `error.code="bad_query"` от журнала.
- В `read` уходят аргументы без ключа `correlation_id`; прочие ключи не отбираются (неизвестный отклоняет журнал, `bad_query`).
- Успех — `{**page, "status": "ok"}`, в том числе при `page["error"] != None`. Отказ — `status="error"` и `reason`: нет атрибута
  `read` или не вызываем → `journal_not_wired`; бросил → `journal_failed`; не dict → `bad_page`.
- Страница идёт через `_boundary_safe(page, max_depth=40)`; предел 4 прочих команд не меняется (`max_depth` — необязательный
  параметр, умолчание `_BOUNDARY_MAX_DEPTH`).
- `document_plane_report`: `stats` вызываем → в `try`; `dict` → `documents.journal = _boundary_safe(st)`; бросил →
  `{"error": repr(exc)}`; не dict → `{"error": "stats вернул <тип>"}`; нет `stats` → ключа `journal` нет.
- `bind_process` зовётся до `layers.audit.sink = append`; исключение → WARNING с `observability.documents.factory`,
  плоскость поднята, сток возвращён.

- Поправка 12: регистрация — кортежем таблицы метода `_register_journal_commands` (прямой `register_command` краснит
  `test_command_contract_oracle.py`). В `_wired()` файла `test_command_param_types.py` добавляется
  `bc._register_journal_commands()`. Автор обязан тестом показать: обычная полная регистрация `BuiltinCommands` даёт
  команду `journal.read` (забытый вызов не краснил ни одного теста).

## Дополнения поправки 13 (2026-11-27; основание — `docs/reports/2026-11-27_journal-architecture-lead-assessment.md`, CTO круги 1 и 2)

### Члены протокола одним открытием (1.1b)
- `IJournal.reconfigure(section: dict, /) -> dict` и `IJournal.command_observer(phase: str, ctx: dict, /) -> None` объявлены в 1.1b.
  До 1.5a `reconfigure` отвечает `{"applied": [], "needs_restart": [], "rejected": {}, "config_rev": <текущая>}`; до 1.3c
  `command_observer` зовёт `Services/journal/command_events.py::observe` с пустым телом. Оба не бросают.
- Карта: `command_observer` → `JOURNAL_COMMAND_EXCLUSIONS` (зовёт только фреймворк).
- Логи пакета — `FallbackLogger`, не голый `logging`.

### Порт проверки автора: запись из `verify` (ревью 1.1a, п. 4)
- Запись, сделанная из `verify` того же потока, получает `author_check = "verifier_failed"`, счётчик `verifier_failed` растёт,
  `verify` для неё не зовётся (иначе рекурсия). Это исключение из «бросил, не dict, `check` вне набора».
- `verify` зовётся одновременно из многих потоков и обязан быть потокобезопасным. Обе строки — в docstring `IAuthorVerifier`.

### Конверт: `node` (1.1d)
- `node: str = ""` — линия или узел; ставит библиотека из `JournalSinkConfig.node: str = ""`; писатель не перекрывает (как
  `process`). Колонка SQL `node TEXT NOT NULL DEFAULT ''` (1.4). Тождество записи прежнее: `(process, boot, journal, seq)`.

### Бюджет обхода `data` (1.1e)
- `TRAVERSAL_BUDGET = 16 * DATA_CAP_BYTES` (131 072): +1 за узел, плюс длина строки или `bytes`, плюс длина каждого ключа.
  Превышение → `data = {"_truncated": True, "_bytes": 0, "_head": ""}`, `data_normalized` +1, запись не теряется.
- В пределах бюджета форма прежняя: `{"_truncated": True, "_bytes": <настоящий размер>, "_head": <начало>}`.

### Политика хранилища через порт (1.2, 1.4, 1.5; заменяет запись `_policy` Д7)
- `IJournalStorage.policy() -> dict`: последняя политика или `{}`; копия. `set_policy(policy: dict, /) -> None`: заменяет
  целиком; отказ → исключение. Форма: `{"rev": str, "journals": {имя: {"retention_sec": float | None, "cap_rows": int | None}}}`.
- Память — в объекте; SQL — ключ `policy` (JSON) в `journal_meta`, там же `purged:<журнал>`.
- `purge_expired` общего хранилища берёт `policy()`; `{}` или исключение → не убирает, `sweep_without_policy` +1.
  `stats()["storages"][имя]["policy_rev"]` = `policy()["rev"]` или `""`.
- Записи журнала `_policy` никто не пишет. `POLICY_JOURNAL` и отказ именам на `_` остаются; `read({"journal": "_policy"})` —
  как в 1.1a (пустая страница, без ошибки).
- Обрезка одна — журнала (байты, `_bytes`). Хранилище `data` с `_truncated` второй раз не оборачивает; `_original_len`
  остаётся только у старого `DocumentStore.append`.

### Наблюдатель команд (1.7, фреймворк)
- `ICommandManager.add_observer(name: str, callback, /) -> None` (то же имя заменяет); `remove_observer(name: str, /) -> bool`;
  `set_observers_enabled(enabled: bool, /) -> None`, умолчание `True`. `callback(phase: str, ctx: dict) -> None`.
- Фазы: `refused` — обработчик не запускался: `key_missing` и отказ исполнителя; у любой команды, кроме `observe == "off"`.
  `received` (до `dispatch`) и `finished` (после учёта исхода) — только у команды с `metadata["observe"] == "full"`.
- `ctx`: `{"command": str, "phase": str, "refused_by": str ("" вне `refused`), "tag": metadata["observe_tag"] или "",
  "sender": str или "", "data": data сообщения по ссылке, "result": dict | None (только `finished`), "ok": bool, "dur_ms": float}`.
  `refused_by` — `"key_missing"` или поле `error` ответа исполнителя строкой (`system_stopping`, `executor_busy`).
- Исключение наблюдателя ловится: ответ и `reply` не меняются; метрика `command_manager.observer.errors`; WARNING раз на имя.
- Без наблюдателей или при выключателе — одна проверка, `ctx` не собирается.
- Ответ `{"success": False}` считается ошибкой, как `status == "error"` (метрика `errors`, лог).

### Отказ команды в журнале (1.3c)
- Шов: `add_observer("documents", sink.command_observer)` в `wire_document_sink` после `bind_process`; `remove_observer("documents")`
  в `unwire_document_sink` до `close()`. Ключ `observability.commands.observe: bool = True`, довоз — дорогой `log_success`.
- `observe`: только `refused`; `tag` пуст → `command_untagged` +1, записи нет; журнал `tag` выключен → записи нет, поля не
  собираются; иначе `record(tag, "refuse", op=command, reason_code=refused_by, origin=sender or "system", data={"refused_by"})`.
- `STATS_KEYS` дополняет `command_untagged`.

### Записано как есть (решения лида по CTO круга 2)
- Команды, снятые до `CommandManager` (фильтр роутера), в 1.0 не пишутся — только счётчик роутера.
- Жёсткое падение процесса в первые ~0,1 с после `queued`-записи теряет её (проба CTO: `os._exit` сразу — 0 записей, через
  0,3 с — 1); зависание запись переживает; `sync`-допуск не вводится.

## Дополнения поправки 14 (1.1b; стадия 0, 2026-11-28)

**Разбор паспорта.** Уточнение раздела «Паспорт: разбор по полю». Числа `queue`, `retry`, `retention_sec`, `cap_rows`
проверяются строго (целое для `retention_sec` годно; `bool` и строка негодны); прочие поля — как сегодня. Паспорт не `dict`
и хранилище не из `storages` счётчик `passport_bad_values` не растят.

**Константы карты (`interfaces.py`).** `JOURNAL_COMMAND_MAP: dict[str, str]` — член → команда;
`JOURNAL_COMMAND_EXCLUSIONS: dict[str, str]` — член → причина (текст тест не проверяет);
`JOURNAL_COMMAND_SCOPES: dict[str, str]` — команда → `"storage" | "by_storage" | "process"`.
`PASSPORT_LIVE_FIELDS`, `PASSPORT_POLICY_FIELDS`, `PASSPORT_RESTART_FIELDS: tuple[str, ...]`; режим поля читается как
`JournalPassport.get_all_fields_meta()[имя].apply`.

**`config_rev`.** Считает `wiring.py` по `dict`, переданному в `make_journal_sink` (все ключи верхнего уровня): ключи всех
вложенных `dict` → `str`, затем `sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
default=str).encode("utf-8", "replace")).hexdigest()[:12]`. `Journal` получает готовую строку.

**Мера страницы.** `len(json.dumps(page["records"], ensure_ascii=False, default=str).encode("utf-8")) <= PAGE_MAX_BYTES` по
всему списку; минимум одна запись; `next` = `cursor` последней отданной.

**`NullJournal`.** `journals()` → `{}`; `reconfigure(section)` → `{"applied": [], "needs_restart": [], "rejected": {},
"config_rev": ""}`; `command_observer(phase, ctx)` → `None`.

## Дополнения поправки 15 (1.7; стадия 0, 2026-11-28)

Уточнение раздела «Наблюдатель команд».

**`ctx` — всегда все 9 ключей.** Вне `finished`: `result=None`, `ok=False`, `dur_ms=0.0`. `finished`: `result` — ответ, если
`dict`, иначе `None`; `ok` — не (`status == "error"` или `success is False`); `dur_ms` — только `dispatch`, в мс.
`data = message.get("data")`. `sender` — `message["sender"]`, если `str`, иначе `""`. `command` — имя команды. `tag` —
`metadata["observe_tag"]` как есть (тип не проверяется, объявляющий кладёт `str`) или `""`. `observe` вне `"full"`/`"off"` —
умолчание. Неизвестная команда — ни одной фазы.

**Потоки и порядок.** Callback зовётся синхронно, без замка, в порядке подписки, на потоке события. `received` — перед
`dispatch` на потоке исполнения; `finished` — после `_finish_command`; отказ исполнителя даёт только `refused`, на потоке
`submit` или `request_stop`. `refused` и `finished` — до `reply`. Снимок и выключатель берутся на каждую фазу.
`remove_observer` не ждёт идущих вызовов: callback может прийти после возврата. `add`/`remove` из callback разрешены. От
рекурсии (`handle_command` из callback) защиты нет. Callback обязан быть потокобезопасным, не блокировать, не менять `data` и
`result`; каждому подписчику — своя копия `ctx`. Время фазы `received` не входит в метрику длительности исполнения.
`dispatch` бросил (путь без исполнителя) → `finished` (`result=None`, `ok=False`), исключение идёт дальше как сегодня.

**Сбой наблюдателя.** WARNING `Command observer '<имя>' failed: <type(exc).__name__>` — без `str(exc)`, `ctx`, `data`; раз на
имя за жизнь менеджера. Метрика `command_manager.observer.errors`, `tags={"observer": имя}`, на каждый сбой.

**`{"success": False}`.** Признак — `result.get("success") is False`. Текст WARNING — как у `status == "error"`:
`reason`, `error`, `message` (первое непустое), иначе `no reason`. Текст пишет владелец команды; фреймворк значений `data`
не добавляет.

**Замер без подписчика (делает лид).** `CommandManager` без managers, команда `lambda d: d`; прогрев 2000, прогон 20000
`handle_command`; база `808fcfb1d` в отдельном дереве; 5 чередующихся пар в отдельных процессах; сравниваются медианы времени
прогона; в окне `quiet`. Порог 2 %; разброс база—база больше 2 % → критерий не решён, порог задаёт лид. Скрипт и числа —
`docs/reports/`.

## Дополнения поправки 16 (1.1b; вопросы слепого тестера, 2026-11-28)

Закрепляет сегодняшнее поведение и пробелы, не закрытые тестом. Поведение 1.1a не меняется.

- `passport(journal)["storage"]`, `journals()[имя]["passport"]["storage"]` и `journals()[имя]["storage"]` — **разрешённое**
  имя хранилища (паспорт не назвал или назвал чужое → `default_storage`). `""` — только умолчание поля в схеме.
- `passport_unknown_keys` считает ключи, не паспорта. Не-строковый ключ в `unknown_keys` — `str(key)`.
- Строгие числа: для `queue`, `retry`, `cap_rows` дробное (`5.0`) негодно; `queue: None` и `retry: None` негодны;
  `retention_sec: None` и `cap_rows: None` годны.
- Хранилище, чья фабрика отказала: `storages[имя]["shared"]` = `False`. `capabilities()` хранилища бросил →
  `journals()[имя]["capabilities"]` = `{}`, `shared` = `False`.

## Дополнения поправки 17 (1.7; вопросы слепого тестера, 2026-11-28)

- Текст WARNING отказа команды — одно правило для `status == "error"` и `success is False`: первое непустое из `reason`,
  `error`, `message`, иначе `no reason` (сегодня у `status == "error"` без `reason` и `error` печатается `None`).
- Замена наблюдателя по имени сохраняет его место в порядке подписки.
- `refused_by` при отказе исполнителя — `result["error"]`, если ответ `dict` и значение — непустая `str`; иначе `"unknown"`
  (произвольный объект ответа в `ctx` строкой не переводится).
- Из наблюдателя ловится только `Exception`. Текст исключения не идёт ни в один слот лога или ошибок.
- `observe` и `observe_tag` читаются один раз на вызов `handle_command`: у всех фаз команды один режим.

## Дополнения поправки 18 (1.3a; стадия 0, 2026-11-28)

Уточнение раздела «Команды и `backend_ctl`». `purge_expired(journal=)` делает 1.1b; суженный вызов `last_sweep_ts` не меняет.

**Три ключа.** Каждый ответ `journal.*`, включая `journal.read` и все отказы, несёт `process`, `boot`, `config_rev`.
Значения — из `sink.stats()`; недоступны (стока или `stats` нет, бросил, не `dict`, значение не `str`) → `process` = имя
процесса, `boot` и `config_rev` = `""`. Сбой `stats` не меняет `status`.

**Порядок отказов** (`{"status": "error", "reason": …}` + три ключа): стока нет → `journal_not_wired`; у стока нет метода →
`unsupported`; негодные аргументы → `bad_params` (метод не зовётся); затем `undeclared`, `protected`; исключение →
`journal_failed` + `_process_warn`.

**Формы.**
- `journal.journals {}` → `{**sink.journals(), "status": "ok"}` с тремя ключами; глубина границы — как у страницы
  (`_JOURNAL_PAGE_MAX_DEPTH`); ответ метода не `dict` → `journal_failed`.
- `journal.flush`: ключа `timeout` нет → 2.0; значение не `int`/`float`, `bool` или вне `0 < t ≤ 5` (в том числе `null`) →
  `bad_params`. Успех: `{"status": "ok", "written", "lost", "pending"}`.
- `journal.purge`: `journal` — непустая `str`, иначе `bad_params` (без имени уборка не зовётся никогда). Успех:
  `{"status": "ok", "journal": имя, "removed": int}`.
- `journal.record`: `journal` — непустая `str`; `event` (умолч. `"diag"`) и `summary` (умолч. `""`) — `str`; иначе `bad_params`.
  `info = sink.journals()["journals"].get(journal)`; `info is None` или `not info["declared"]` → `undeclared`;
  `info["passport"]["protected"]` → `protected`. Вызов: `record(journal, event, summary=summary, origin="backend_ctl")`;
  вернул 0 → `not_written`; иначе `{"status": "ok", "journal": имя, "seq": int}`. `origin`/`author` из запроса игнорируются.

**След в `audit`** (заменяет строку «След» для двух команд). Пишут `journal.purge` и `journal.record` на исходах: успех,
`undeclared`, `protected`, `not_written`, `journal_failed`. Не пишут на `journal_not_wired`, `unsupported`, `bad_params`.
Вызов: `process_observability_layers(svc).audit.record("journal", origin="command:<команда>", key=<журнал>, ok=…,
error=<reason при отказе>, op=<команда>)`. Действие `"journal"` входит в `ACTIONS`, и такие записи **не схлопываются**: два
одинаковых вызова — две записи кольца и два документа `kind="audit"`.

## Дополнения поправки 19 (1.1d; стадия 0, 2026-11-28)

Уточнение разделов «Разбор входа» и «Схема конверта и шкала важности».

- Конверт — 27 полей: имена «Констант» плюс `repeats` = 1 и `node` = `""`. Порядок схемы и `order`: `v, journal, ts,
  process, source, boot, seq, event, level, level_no, repeats, node, summary, origin, author, author_check, author_verified,
  subject, subject_kind, op, job_id, ref_seq, outcome, reason_code, reason, dur_ms, data`.
- `journals()["envelope"]` — по элементу на каждое из 27 полей (без `pos`, `cursor`), ровно ключи `field, title, type,
  order`; `type` ∈ `"int","float","str","bool","dict"`; `title` — непустое описание `FieldMeta`; `order` — уникальные целые,
  список по возрастанию.
- `repeats` и `node` писателя перекрываются молча, как `process`: не в поле и не в `data`. `JournalSinkConfig.node` не `str`
  (в том числе `None` из пустого `node:` в YAML) → `""` и строка лога без значения; сборка не бросает.
- `level_no` — исключение из «Разбор входа»: нет или `None` → `severity_of(level)`, без счётчика; `int` (не `bool`) в 0…24 —
  как есть; прочее → `severity_of(level)` и `bad_field_values` +1. Незнакомое имя уровня (в том числе `WARN`, `FATAL`) → 0.
- `str()` поля бросил: поле берёт умолчание, у `source` умолчание — `process`; то же для позиционного `event` у `record`.
- Ключ с бросающим `str()` (заменяет прежнюю фразу про `data["extra.None"]`): `{k: 1}` → `data == {"None": 1}`,
  `data_normalized` +1 (как сегодня); тот же `k` и на верхнем уровне, и в `data` (`{k: 1, "data": {k: 2}}`) → запись есть,
  `data == {"None": 2, "extra.None": 1}`, `data_normalized` +2.

## Дополнения поправки 21 (1.1b; края исполнителя и проверка безопасности, 2026-11-28)

- Последняя оставленная на странице запись без строкового `cursor` (так делает только чужое хранилище) → страница не
  режется, строка лога.
- Конфиг не канонизируется → `config_rev` = `""` и строка лога; сборка не бросает.
- `config_rev` — открытый хеш всего конфига журналов, он виден в `stats()`, `journals()` и ответах команд. Секреты в
  `observability.documents.config` (конфиг хранилища, `author_verifier.config`) **не кладут** — только имя переменной
  окружения. Иначе по ревизии можно проверять догадки о слабом пароле.

## Дополнения поправки 22 (1.1b; ревью стадии 5, 2026-11-28)

Заменяет меру страницы из поправки 14: она бросала на одиночном суррогате.

- Мера записи — `len(json.dumps(r, ensure_ascii=False, default=str).encode("utf-8", "replace"))`. Запись, меру которой
  взять нельзя (например `10**5000`), считается размером `PAGE_MAX_BYTES`: уходит на странице одна. Сбой меры чтение не
  роняет.
- `error.detail` при `storage_error` на чтении, поднятой самим журналом, — только имя класса исключения: значения записей
  в ответ и в строки лога не выходят.

## Дополнения поправки 24 (1.7; ревью стадии 5, 2026-11-28)

- Сбой поиска режима команды (после `shutdown`, имя команды не строка и т. п.) → фаз этой команды нет, ответ и `reply`
  не меняются; учёт как сбой наблюдателя с именем `_plan` (метрика на каждый, WARNING раз).
- `CommandManager` копируется через pickle: набор наблюдателей и замок не переносятся, копия — без подписчиков.
- Путь без исполнителя: `finished` приходит и когда `dispatch` бросил `BaseException`. Путь с исполнителем — не обещает.
- Режим берётся у обработчика по имени команды; при `strategy` в сообщении или командном сценарии `dispatch` может
  выбрать другой обработчик.

## Дополнения поправки 25 (1.1d; вопрос слепого тестера, 2026-11-28)

- `level_no` из `level` считается по **исходному объекту** писателя: `severity_of(level)`; -1 или исключение → 0. Поэтому
  `level=LogLevel.ERROR` даёт 17, а текст поля остаётся `str(value)` по «Разбору входа».
- Строка лога о негодном `JournalSinkConfig.node` называет поле `node`, значения не несёт.
- `title` и `order` в `journals()["envelope"]` — `FieldMeta.description` и `FieldMeta.ui_order` схемы.

## Дополнения поправки 26 (1.3a; вопросы слепого тестера, 2026-11-28)

- Чужой тип аргумента отклоняет общий разбор параметров фреймворка в своей форме (`{"success": False, ...}`); `bad_params`
  и три ключа относятся к тому, что дошло до обработчика.
- Сток без метода `read` → `journal.read` отвечает `journal_not_wired` (1.3, не меняется); `unsupported` — у `journals`,
  `flush`, `purge`, `record`.
- Проверки на настоящем `Journal` живут в `Services/journal/tests`: тесты фреймворка `Services` не загружают.

## Дополнения поправки 27 (1.3c; стадия 0, 2026-11-28)

**Выключатель.** Действует с запуска: `wire_document_sink` зовёт `command_manager.set_observers_enabled(...)` по слоям
(`commands.observe`) ДО выхода по пустой фабрике; отсутствие метода у `command_manager` — не сбой. Дальше — `config.reload`
и истечение срока (`sweep_session_ttl` передаёт `command=`; тем же исправляется возврат `log_success`). Readback —
`command.observe`. Ограничение 1.0: горячая правка файла и смена рецепта значение выключателя на лету не переносят.

**Подписка.** Зовётся, только если `sink.command_observer` вызываем и у `command_manager` есть `add_observer`; сбой
`add_observer` → WARNING, плоскость поднята.

**Поля записи.** `subject` берётся, только если `data` — `dict` и `data["subject"]` — `str`; берутся первые 256 символов.
Иначе `subject` пуст. Счётчик `command_untagged` (в `stats()` и `STATS_KEYS`) растёт на каждую фазу `refused` с пустым
`tag`.

**Ограничения 1.0.** `ProcessManager` не кладёт `sender` → `origin="system"`. Неизвестное имя команды фаз не даёт и в журнал
не попадает. Тормоза повторов до подписки нет: объявителей `observe_tag` сегодня 0; нужен до первой периодически
отказывающей команды (4.1). Callback, пришедший после `remove_observer` или `close`, допустим и не бросает.

## Дополнения поправки 28 (1.1e; стадия 0, 2026-11-28; уточняет «Бюджет обхода `data`»)

**Цена.** Каждое значение внутри `data` (контейнер и лист; сам корневой `data` — нет) стоит 1. Сверх того: `str`, `bytes`,
`bytearray` — длина; `memoryview` — `nbytes`, до `tolist()`; `int` — `bit_length() // 4`, до приведения; значение,
ушедшее в `str(v)`, — длина результата; ключ словаря — длина строки ключа. Превышение — строго больше
`TRAVERSAL_BUDGET`.

**Края.** `data = {"s": "x" * 131070}` — в пределах: `_bytes` 131079. `"x" * 131071` — сверх: `_bytes` 0, `_head` пуст.
`data = {"r": [b"a" * 70_000] * 2}` — сверх. `data_normalized` — плюс 1 к уже посчитанным приведениям.

**Что бюджет не ограничивает (1.0).** `str()` на общих кортежах внутри ключа или `set`; `summary` и `event`; пачка из N
записей платит N раз; `array.array` разворачивается `tolist()` до счёта. Строка длиннее ~128 КБ теряет весь `data`
вместе с `_head`.

## Дополнения поправки 29 (1.3b; стадия 0, 2026-11-28; меняет «MCP `backend_ctl`»)

**Аргументы.** `journal`: `op` (обяз.; `journals`, `read`, `stats`), `process`, `journal`, `where`, `since`, `until`,
`text`, `after`, `order`, `limit`, `timeout`. `journal_admin`: `op` (обяз.; `flush`, `purge`, `record`), `journal`,
`event`, `summary`, `process`, `flush_timeout`, `timeout`. `full` — общий ключ инструментов. В `data` команды идут только
переданные и не-`None` параметры самой команды; `op`, `process`, `timeout`, `full` не идут. `timeout` — ожидание ответа;
`flush_timeout` уходит в `journal.flush` как `timeout`, ожидание тогда не меньше `flush_timeout + 2`. `process` — имя,
список имён или `"all"`. Отказ инструмента: `{"success": False, "error": <текст без значений аргументов>}`.

**Таблица `OPS`** (`op` → команда, область): `journals`→(`journal.journals`, `process`); `read`→(`journal.read`,
`by_storage`); `stats`→(`introspect.observability`, `process`); `flush`→(`journal.flush`, `process`); `purge`→
(`journal.purge`, `storage`); `record`→(`journal.record`, `process`).

**Свод (`journals`, `stats`, `flush`, `record`).** Ожидаемые — `list(driver.capabilities().processes)`, суженные
`process`. Ответ `{"success": not missing, "by_process": {...}, "missing": [...]}`: запись есть на КАЖДОЕ ожидаемое имя
(имя вне топологии → `{"success": False, "error": "not_in_topology"}`). `missing` — имена с неуспешным ответом: для
`journal.*` `status != "ok"`; для `stats` `success is not True`, нет `documents.journal` или в нём `error`. Пустой список
ожидаемых → `{"success": False, "error": "список процессов пуст", "by_process": {}, "missing": []}`. Суммы нет.

**`read`** — не свод: `process` обязателен, одно имя; нет его, список или `"all"` → отказ без IPC; ответ — страница этого
процесса как есть. Курсор `after` принадлежит паре (процесс, журнал). Без `limit` уходит `limit=20`.

**Изменяющие.** `purge` и `record` без непустого `journal` → отказ без IPC. `record`: `process` обязателен. `purge`:
процессы по порядку ожидаемых, до первого ответа, который не timeout, не `journal_not_wired`, не `unsupported` и не
«нет обработчика команды»; форма та же, `by_process` — только спрошенные. У хранилища в памяти (`shared=False`) уборка
одного процесса память других не трогает.

**Размер ответа.** Без `full`: `journals` — на процесс `{status, boot, config_rev, journals: [объявленные имена]}`;
`stats` — только `success`, `process`, `documents`, а числовые ключи со значением 0 внутри `documents` опущены (`bool`
остаются). Имена процессов и `missing` читаются при 8 процессах с полными каталогами. `_UNCAPPED_TOOLS` не меняется.

**Подсказки обзора.** Источник — уже полученный `introspect.observability`: `documents.dropped`,
`documents.journal.journals.<имя>.lost_sink` и `.dropped_queue`, `documents.journal.verifier_failed`,
`documents.journal.sweep_without_policy` (появится в 1.5; нет — 0). Хоть один > 0 → ровно одна подсказка на процесс
`{"kind": "journal_loss", "process", "detail": "lost_sink[audit]=3, …"}`. Нет ключа `journal` и `dropped` 0 — тишина.
`documents.journal == {"error": …}` → `{"kind": "journal_stats_failed", "process", "detail": …}`.

## Дополнения поправки 30 (1.1d; ревью стадии 5, 2026-11-28)

- «Запись не теряется» (поправки 6, 7, 19) относится к бросающему `str()` значений и ключей и к `level`, `level_no`
  настоящих типов. Объект с бросающими `__eq__`, `__float__`, `__int__`, `__class__` может стоить записи
  (`bad_records` +1): это край, не обещание.
- `node` из конфига проходит ту же чистку суррогатов, что и строки записи.

## Дополнения поправки 31 (1.3b; вопросы слепого тестера, 2026-11-28)

- `purge`: дошёл до пригодного ответа и он `ok` → `success True`, `missing []` (пропущенные процессы — только в
  `by_process`). Иначе `success False`, `missing` — все спрошенные. Имя вне топологии пропускается, обход идёт дальше.
- `process`: имя, которого нет в `capabilities()`, не выпадает: запись `not_in_topology`, имя в `missing`, ему не шлют.
  `[]` — тот же отказ, что пустой список ожидаемых. Узоров нет: строка — это имя. `process` сужает и обход `purge`.
- `record` — свод: `process` обязателен (имя, список или `"all"`). `read`: имя с `*`, `?`, `[` → отказ без IPC; прочее
  имя не проверяется, ответ как есть.
- Неуспешная запись свода не сжимается.
- Подсказки: `journal_stats_failed` и `journal_loss` независимы (у процесса могут быть обе). `detail` у `journal_loss` —
  `имя=N` или `имя[журнал]=N` через `", "`.
- `flush_timeout`: диапазон проверяет команда; не число → отказ инструмента без IPC.

## Дополнения поправки 32 (1.3b; находки исполнителя, 2026-11-28; уточняет поправку 31)

- «Неуспешная запись не сжимается» — это запись без успешного ответа процесса (timeout, отказ, `not_in_topology`). Ответ
  `stats`, успешный на проводе, но попавший в `missing` (нет `documents.journal`), сжимается как обычный: иначе 8 таких
  процессов не помещаются в ответ, а до 1.5 так выглядит живая система.
- `documents.journal == {}` — то же, что нет ключа (`Journal.stats()` отдаёт `{}` при своём сбое): процесс в `missing`.

## Дополнения поправки 33 (1.3b; ревью стадии 5, 2026-11-28)

- Список процессов взять неоткуда (молчит карточка `ProcessManager`, топология не получена) → отказ свода и `purge`
  `{"success": False, "error": "топология не получена", "by_process": {}, "missing": []}`, команда никому не уходит.
  `read` это не касается.
- Раздача не получила топологию (пустой `batch["topology"]`) → запись процесса `error: "topology_unavailable"`, а не
  `not_in_topology`; `purge` с такой записью идёт к следующему процессу.
- `process: []` — отказ до первого обращения к бэкенду.
- Описание инструмента `journal` предупреждает: при `_truncated` у `read` по `next` не идти, повторить с меньшим
  `limit` или `full`.

## Дополнения поправки 34 (ревью 1.3c и решения владельца, 2026-11-28)

- Объём: 1.1e и 4.3 — после 1.0; схлопывание (1.1c) — в начале фазы 4. До 1.1c паспорт полей `collapse_*` не имеет.
- Журнал, объявленный командой в `observe_tag`, обязан быть объявленным и `delivery: "queued"`: `sync` держит
  отказывающий поток на время записи. Первый объявитель — 4.1, проверка там.
- До 4.3 открытое задание после смены `boot` остаётся без исхода и в «уложено» не считается.

## Дополнения поправки 35 (1.2; стадия 0, 2026-11-28; уточняет «Чтение», «Хранилище в памяти», поправку 13)

**Набор** `StorageContractSuite` — для хранилищ с записью. `make_storage()` каждым вызовом даёт новое пустое хранилище;
набор подаёт полные конверты. `close` дважды — не ошибка; `write_batch` и `set_policy` после `close` бросают, `read` и
`policy` работают. Поля, которого в записи нет, на чтении берётся умолчание `ENVELOPE_V1_FIELDS`. Ключ верхнего уровня
вне конверта (кроме `pos`, `cursor`) переносится в `data[ключ]`; занят — в `data["extra.<ключ>"]`.
**Способности** памяти и SQL: `filter` — поля конверта без `data`; `sort` — они же и `pos`; `filter_ops` = `FILTER_OPS`.
**Отбор.** `where` — dict `поле → скаляр | [значения] | {операция: v}`: скаляр — равенство, список — вхождение (пустой —
ничего), несколько операций — все сразу. `since`/`until` — по `ts`, включительно. Отбор идёт ДО `limit`; `has_more` ⇔
есть ещё подходящие записи.
**Порядок.** `order` — непустой список пар `[поле, "asc"|"desc"]`; строки сравниваются по кодовым точкам. Равные значения
идут по `pos` в направлении первого поля. Следующая страница — строго после записи курсора в этом порядке. При порядке по
`pos` из курсора берётся только `pos`; при ином порядке курсор, чей `key` не подходит по длине или типу, — `bad_query`.
**Негодный запрос** (`read` не бросает, `records=[]`, в `detail` нет значений): не та форма `where`/`order`/`since`/
`until`, пустой `{}` операций, тип значения не подходит полю (`bool` не число), чужой по форме курсор → `bad_query`; поле
вне `filter`/`sort` (в том числе `data`), операция вне `filter_ops`, `text`, `fields`, список журналов → `unsupported`.
**`lost`.** `true`: эпоха курсора другая (при любом порядке); либо порядок `[["pos","asc"]]` (и по умолчанию) и
`after.pos` меньше наибольшей `pos`, удалённой уборкой ЭТОГО журнала. Без `after` (или `""`) — `false`.
**Политика.** `policy()` и `set_policy` — глубокие копии; без политики `{}`; несериализуемое в JSON — исключение, прежняя
политика остаётся. `stats()…policy_rev` в 1.2 не меняется (это 1.5, `journal.py` не трогать).
**Сторож границ.** Разбор AST всех `*.py` под `Services/`, `Plugins/`, `multiprocess_prototype/`, кроме `wiring.py`,
каталогов `tests/` и самих модулей хранилищ. Нарушение — любая форма импорта (`import a.b`, `from a.b import c`,
`from a import b`, относительный) модулей `Services.journal.memory_storage`, `Services.journal.observability_storage`,
`Services.documents.store`. Строки-фабрики — не нарушение. Сам сканер проверяется на `tmp_path`; просканированных
файлов > 0.

## Дополнения поправки 37 (1.2; вопрос слепого тестера, 2026-11-28; уточняет «Сторож границ»)

- Не нарушение: `__init__.py` пакета, которому принадлежит модуль хранилища (`Services/documents/__init__.py` реэкспортирует
  `DocumentStore`; то же для `Services/journal/__init__.py`). Прочие файлы этих пакетов сторож проверяет.

## Дополнения поправки 39 (1.2; молчания по отчёту тестера `docs/reviews/2026-11-28_task-1.2-tester.md`)

- Отбор видит умолчание отсутствующего поля; несколько полей `where` — «и»; в SQL и памяти `pos` сравнивается числом.
- Типы `where`, `since`, `until`: числовое поле (и `ts`) принимает `int` и `float`, не `bool`; строковое — `str`; `bool` —
  `bool`, только равенство и вхождение (все `FILTER_OPS` — операции порядка; над `bool` → `bad_query`). `NaN` и `None` в
  `where` → `bad_query`. Строки в операциях порядка сравниваются по кодовым точкам.
- `since: None` и `until: None` — как отсутствующий ключ.
- Курсор: сперва эпоха (другая → `lost`, чтение с начала), потом форма. Курсор другого порядка той же длины и типов не
  распознаётся (ограничение 1.0).
- Политика хранится как после `json.loads(json.dumps(p, allow_nan=False))`: `NaN` → исключение, ключи → `str`, кортежи →
  списки.
- Лишний ключ: занят и `data["extra.<ключ>"]` — приставка `extra.` добавляется ещё, пока имя не свободно. Несериализуемое
  значение → `write_batch` бросает, пачка не записана.
- Страница с ошибкой: `lost` = `false`.

## Дополнения поправки 42 (1.2; ревью стадии 5, 2026-11-28)

- `write_batch` отклоняет всю пачку (`ValueError`), если поле конверта не своего типа: числовое — конечное `int`/`float`,
  представимое во `float`, не `bool`; строковое — `str`; `bool` — `bool`. Отсутствующее поле получает умолчание.
- `detail` показывает не более 10 имён из запроса, каждое обрезано до 64 символов; значения не показываются.
- Курсор непрозрачен; его ключ обязан восстанавливать значение поля без изменений (в том числе отдельные суррогаты).
- Под замком хранилища памяти берётся только снимок строк и отметка уборки; отбор, сортировка и выгрузка — вне замка.

## Дополнения поправки 43 (1.3d; стадия 0, 2026-11-28; ревью `docs/reviews/2026-11-28_task-1.3d-stage0.md`)

**Плоскость.** `PLANES` = `("state", "logs", "errors", "stats", "telemetry", "ui", "other", "journal")`. Её читает только
`events_page(plane="journal")` (метод драйвера и MCP-инструмент). `events` (дренаж), `events_page("all")`, `subscribe`,
`await_condition`, запись и replay её не видят: arrival-кольцо хранит только push-сообщения. Курсор `"journal:seq@gen"`,
`dropped`, `bookmark`, `reset_required` и `resume_cursor` (ротация поколения на рестарте процесса), `maxlen`, потолок байт,
голос вытеснения, `events_stats()["planes"]["journal"]`, `system_overview.events_evicted` — как у прочих плоскостей.

**`EventHub.push_plane(plane: str, view: dict) -> None`.** `plane` вне `PLANES` → `ValueError`. Иначе `seq` плоскости +1 и
запись в её кольцо. Arrival-`seq` не меняется, подписчики не зовутся.

**Записи плоскости** (`items[i]["event"]`), ровно эти ключи:
- `{"kind": "journal_record", "process", "journal", "seq", "ts", "level", "event", "summary", "cursor"}` — каждое значение
  `record.get(ключ)` записи страницы (`process` — писатель из записи). Полную запись (`data`) даёт `journal op=read`.
- `{"kind": "journal_lost", "process", "journal"}` — пара чтения. Одна на страницу с `lost: true`, перед её записями.
- `{"kind": "journal_feed_error", "process", "journal", "error": str}` — пара чтения. Одна на переход пары в неуспех из
  успеха или из начала; повторный неуспех — тишина; после успеха следующий неуспех даёт новую. `error` — `error.code`
  страницы, иначе `reason` ответа, иначе `error` ответа, иначе имя класса исключения.

**Питатель** `backend_ctl.journal_feed.JournalFeed(drv, hub, *, interval: float | None = None, catalog_every: int = 30)`.
Константы модуля: `POLL_INTERVAL_SEC = 1.0` (берётся при создании, когда `interval is None`), `READ_LIMIT = 100`,
`READ_TIMEOUT_SEC = 2.0`, `STOP_JOIN_SEC = 3.0`.
- `poll_once() -> int` — один такт синхронно в потоке вызова. Возврат — сколько записей всех трёх видов положено в плоскость.
- `start()` — поток-демон `backend-ctl-journal-feed`: такт сразу, затем раз в `interval`. Повторный `start` второго потока не
  даёт. Исключение такта — `_log.exception`, поток живёт. `stop()` идемпотентен: флаг и ожидание потока ≤ `STOP_JOIN_SEC`;
  после `stop()` новый такт не начинается.
- **Каталог** — на тактах 1, 1+k, 1+2k… (k = `catalog_every`, счёт вызовов `poll_once`): `run_journal(drv, {"op": "journals",
  "full": True})`, то есть `journal.journals {}` каждому процессу из `capabilities()`. Ответ с ключом `error` (отказ свода
  целиком) или исключение — прежний каталог остаётся. Иначе процесс вне `missing` даёт пары `(процесс, журнал)` по ключам
  своего `journals`. Процесс из `missing` до следующего каталога не читается, его курсоры хранятся. `missing` каталога событий
  в плоскость не даёт: процесс без журнала — норма.
- **`shared`.** `storages[journals[J]["storage"]]["shared"] is True` → пару (хранилище, `J`) читает только первый процесс
  каталога (порядок `by_process`), у которого она есть. Прочие процессы эту пару не спрашивают. До 1.4 общих хранилищ нет.
- **Чтение пары** — `run_journal(drv, {"op": "read", "process": P, "journal": J, "after": курсор, "limit": 100, "timeout": 2.0})`.
  Курсора нет → ключа `after` в `data` команды нет. Успех: `status == "ok"`, `error` пуст, `records` — список. Тогда
  курсор := `next`, а при `has_more` — следующая страница в том же такте. Неуспех: курсор не двигается, чтение пары в этом
  такте кончается, `journal_feed_error` по правилу выше.
- **Приём.** Пары процесса из его ПЕРВОГО успешного ответа каталога дочитываются до `has_more` ложного без записей в
  плоскость: история не проигрывается, `lost` при дочитывании молчит. Неуспех дочитывания — дочитывание продолжится в
  следующем такте. Пара, появившаяся у процесса в более позднем каталоге, читается с начала, с записями.

**Запуск.** `BackendDriver.events_page(plane="journal", …)` при истинном `drv._running` (ставит `connect`, снимает `close`)
создаёт и запускает один `JournalFeed(drv, drv._hub)`. Ответ — обычная страница; первый вызов обычно пуст. Неподключённый
драйвер (replay) опрос не запускает никогда. `BackendDriver.close()` первым шагом зовёт `stop()`. Реконнект пересоздаёт
драйвер, а с ним питатель и приём: записи между закрытием старого драйвера и приёмом нового в плоскость не попадают (их
видно `journal op=read`).

**`await_condition`.** `event_matches` с `spec.plane == "journal"` → `{"success": False, "error": <текст называет
events_page>}` сразу, без `timed_out` и без ожидания; так же в replay-пути (`setup_condition`). В списке допустимых плоскостей
текста ошибки `journal` нет.

**Цена.** Раз в `interval` — `journal.read` на каждую читаемую пару (8 процессов × 5 журналов = 40 команд в секунду). Раз в
`catalog_every` тактов — `capabilities()` и `journal.journals` каждому процессу. Опрос идёт от первого
`events_page("journal")` до `close` драйвера; без такого вызова цены нет.

**Шов теста.** Фейк — настоящий `BackendDriver` с подменёнными `request`, `_discover_processes`, `capabilities` (как `_fake`
в `test_journal_tools.py`). Ответ `journal.read` фейка учитывает `after`, `has_more`, `lost`. `_running = True` ставит тест;
`POLL_INTERVAL_SEC` тест подменяет на модуле `backend_ctl.journal_feed` до `events_page`.

**Почему опрос, а не push** (текст для BCTL-ADR-013). Push журнала в 1.0 нет. Опрос переиспользует `journal.read` с `after`
и курсор пары (процесс, журнал) без новой команды. Отвергнуто: подписка (новый канал в фреймворке, вне 1.0); опрос при старте
сессии (цена без читателя); проигрыш истории (100 записей в такт на старте).

## Дополнения поправки 44 (1.3d; стадия 0, круг 2; уточняет «Дополнения поправки 43»)

- `shared`: курсор и признак приёма принадлежат паре (хранилище, журнал); при смене читателя новый продолжает с того же
  курсора.
- Приём окончен после первого успешного ответа с ложным `has_more`, в том числе пустого. `next=""` — `after` в `data` не
  идёт, приём не повторяется. `journal_feed_error` при дочитывании кладётся по общему правилу.
- `stop()`: флаг проверяется перед каждой командой. После `close()` питатель не создаётся (тот же замок).
- Пока не было ни одного успешного каталога, каталог запрашивается на каждом такте.
- За один такт на пару — не более 10 страниц; остаток дочитывается в следующем такте.

## Дополнения поправки 46 (1.2a: сервис, карточка, ADR)

### `status_report()` (`wiring.py`) и `JournalService.get_status()` — один dict, всегда девять ключей

Ключи: `name, writing, process, boot, config_rev, journals, written, lost, summary`; `name` = `"journal"`.

| Случай | `writing` | прочие | `summary` |
|---|---|---|---|
| не сшит (нет `bind_process`) | `False` | `process`, `boot`, `config_rev` = `""`; `journals`, `written`, `lost` = `0` | `не пишет: журнал процесса не сшит` |
| сшит, открыт | `True` | из журнала | `пишет: процесс «p1», записано 2, потеряно 0` |
| сшит, закрыт | `False` | из журнала | `не пишет: журнал процесса «p1» закрыт` |

- `process`, `boot`, `config_rev` — из `stats()`.
- `journals` — число объявленных: `sum(1 for e in journals()["journals"].values() if e["declared"])`; `enabled: false`
  входит. Не `len(stats()["journals"])`: там есть и необъявленные имена.
- `written` — сумма `stats()["journals"][*]["written"]`; `lost` — `journal.dropped`.
- `writing` значит «журнал привязан и не закрыт, записи принимает». Кэша нет: каждый вызов читает заново.
- `start` и `stop` на ответ не влияют.

### Карточка

Лейбл `service_status_<имя>`: `<b>Статус:</b> <summary>`. Сбой пробы: `<b>Статус:</b> статус недоступен (<Класс>)`.
Без `status_probe` в `meta` — `<b>Статус:</b> <lifecycle>`, как сегодня.

### Среда тестов

- До и после теста — `Services.journal.wiring.reset_current_journal()`.
- Конфиг: `{"default_storage": "m", "storages": {"m": {"factory": "Services.journal.memory_storage:make"}},
  "journals": {"a": {"delivery": "sync"}, "b": {"enabled": False}}}`; `make_journal_sink(config)`, затем `bind_process("p1")`.
- `test_status_writing`: `record("a", "e")`, `record("b", "e")`, `record("zzz", "e")` → `journals == 2`, `written == 2`,
  `lost == 0`; `boot` и `config_rev` равны значениям `journal.stats()`.
- `test_status_closed`: те же записи, `journal.close()` → строка «закрыт», `written == 2`.
- Класс сервиса берётся только сканером, прямого `import Services.journal.service` нет. Помощник зовётся из тела теста
  (не фикстура: до реализации нужен FAIL, а не ERROR): `old = ServiceRegistry().get("journal")`; `unregister("journal")`;
  `result = discover(Path(__file__).resolve().parents[1])`; ждать `result.failed == []` и
  `result.loaded == ["service.py"]`; взять `entry.cls`; в `finally` — `unregister("journal")` и вернуть `old`.
  `clear()` не звать.
- `test_registered_by_scanner`: ещё `entry.cls.__name__ == "JournalService"` (`is` нельзя: модуль динамический),
  `entry.meta == {"status_probe": "Services.journal.wiring:status_report"}`.
- Тест карточки запись `journal` в реестре не трогает: регистрирует свою под именем `journal_card_probe` с тем же `meta`
  (после — снимает), берёт настоящие `ServiceManagerFromRegistry`, `ServicesPresenter`, `_ServiceSection`, `qtbot`.
  - `test_card_shows_summary_not_lifecycle`: журнал не сшит, lifecycle `READY` → в лейбле «не пишет: журнал процесса не
    сшит», слова `ready` нет.
  - `test_card_writing_after_stop_click`: журнал сшит, `widget()`, `_on_start_click()`, `_on_stop_click()` → lifecycle
    `stopped`, в лейбле «пишет: процесс «p1»».
  - `test_card_refreshes_on_activated`: `widget()` до сшивки, затем сшить, `on_activated()` → «пишет: процесс «p1»».

### ADR пакета (`Services/journal/DECISIONS.md`, заголовки `## ADR-JRN-00N: …`)

Ссылки — на `design.md`.

| N | Решение | Отвергнуто |
|---|---|---|
| 001 шов фабрики | Д1 | Д1, абзац «Отвергнуто» |
| 002 доставка `sync`/`queued` | Д8 | одна доставка на всех: только `sync` — писатель частых команд ждёт хранилище (замер в Д4); только `queued` — меняется смысл `True` = «записан» (ADR-PM-028) |
| 003 `unsupported` | Д4: ключ вне `capabilities()` | молча выполнить без фильтра (Д4) |
| 004 политика — метаданные порта | Д7 п. 2–4 | запись `_policy`; `sweep_owner`; разрешение слоёв в каждом процессе (Д7) |
| 005 порт проверки автора | Д9: `IAuthorVerifier`, строка фабрики | отклонять запись или команду, когда проверка не прошла (Д9) |
| 006 карта команд и области | Д14 | отдельные «хвост» и «пробная запись»; своя команда настройки рядом с `config.reload`; свод по процессам суммой (Д14) |
| 007 наблюдатель команд | Д17 | Д17, абзац «Отвергнуто» |
| 008 сервис и правда о записи | сервис не владеет жизненным циклом журнала; `start`/`stop` всегда `True`; карточка показывает `summary` пробы `status_probe` | запуск журнала через `ServiceHost`; `stop` закрывает журнал; скрыть узел; `start → False` без журнала (lifecycle `error` вместо правды); lifecycle как признак записи; проверка по имени `journal` в GUI; метод статуса в протоколе `ServiceManager` (правка протокола, адаптеров и фейков ради одной строки) |

Ограничения ADR-JRN-008 (в ADR и README):

- Карточка показывает журнал ТОЛЬКО процесса GUI (он назван в строке). Другие процессы — `introspect.observability`.
- Отказ хранилища после старта не делает `writing = False`: виден только ростом `lost`.
- Карточка — снимок на момент открытия узла или клика, таймера нет.
- `lifecycle` и кнопки — учёт `ServiceHost`, не признак записи: после «Остановить» там `stopped`, а журнал пишет.
- У хаба (`service.status`) правда лежит в `detail`; до первого `service.start` `detail` пуст (`host.py`, `_cmd_status`).

## Дополнения поправки 47 (1.2a; стадия 0, круг 2; уточняет «Дополнения поправки 46»)

- Карточка: `resolve()` вернул `None` — как сегодня (lifecycle).
- `test_card_writing_after_stop_click`: журнал сшивается ПОСЛЕ построения карточки и ДО клика — проверяется повторная проба.
- Ветка «статус недоступен (<Класс>)» проверяется внутри `test_card_shows_summary_not_lifecycle` (второй случай).
- `stats()` вернул `{}`: счётчики 0, остальные ключи — по состоянию журнала; исключений нет.
- В `DECISIONS.md` ограничения `design.md` Д13 — отдельный раздел «Ограничения пакета», а не часть ADR-JRN-004.

## Дополнения поправки 48 (1.4, 1.4b; стадия 0, 2026-11-28; ревью `docs/reviews/2026-11-28_task-1.4-stage0.md`)

Уточняет «Хранилище в памяти» (способности SQL), поправки 13, 35, 39, 42
для SQL-хранилища. Поправки 35, 39, 42 действуют для SQL целиком; ниже — только то, чем SQL отличается или что они не задают.

**Таблица.** `documents` из 1.4 = старая таблица `DocumentRow` (6 колонок, не меняется) плюс 23 колонки конверта, добавленные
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
- Старый DDL (до 1.4, `1b3e29b48`), литерал для фикстуры миграции (`''` — пустая строка SQL):
```
CREATE TABLE IF NOT EXISTS "documents" ("doc_id" TEXT PRIMARY KEY, "kind" TEXT NOT NULL, "ts" REAL NOT NULL,
  "source" TEXT DEFAULT '', "summary" TEXT DEFAULT '', "payload_json" TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS "ix_documents_ts" ON "documents" ("ts");
CREATE INDEX IF NOT EXISTS "ix_documents_kind_ts" ON "documents" ("kind", "ts");
```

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

**Ограничение 1.0 (в Д13).** Строки, удалённые старым `purge_expired`, отметку `purged:<журнал>` не двигают: курсор порта
по такому журналу получит `lost=false` при потере. После 1.5 старый `purge_expired` зовёт только `make_document_sink` (система на
нём не работает); риск — смешанный конфиг или откат, где старый сток и читатель порта открыли один файл.

**Способности SQL.** `shared`=True, `durable`=True, `filter` — 26 полей конверта без `data`, `filter_ops` = `FILTER_OPS`,
`sort` — те же поля и `pos`, `text`=False, `data_filter`=False, `count`=False, `cap`=True, `retention`=True.

**Значения.** `author_verified` на чтении — `bool`. Целое вне `[-2**63, 2**63-1]` в поле конверта → `write_batch` бросает
`ValueError`, пачка не записана; такое же целое в `where`/`since`/`until` → `bad_query`. Строка с одиночным суррогатом в поле
конверта или в `data` → `ValueError`, пачка не записана (pysqlite кодирует UTF-8 строго: проба `UnicodeEncodeError`). Строки
сравниваются по кодовым точкам (SQLite BINARY по UTF-8; PostgreSQL потребовал бы `COLLATE "C"`, вне объёма).
Ключи записи `doc_id`, `kind`, `payload_json` — не поля конверта: идут в `data` по правилу лишнего ключа (поправки 35, 39).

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

**Отказы.** `error.detail`, строки лога и текст исключений хранилища несут только имя класса исключения SQLAlchemy, не
`str(exc)` (в нём параметры запроса). Любой отказ открытия и миграции, кроме гонки `ADD COLUMN` (колонка есть после повторного
осмотра новым инспектором), выходит из `make_journal_storage` исключением.

**Фабрика.** `Services.documents.wiring:make_journal_storage(config) -> DocumentStore`. Ключи `config`: `db_path` (умолч.
`data/documents.db`), `url`, `dialect` (умолч. `sqlite`), `busy_timeout_sec` (умолч. 5.0); прочие ключи не читаются. Режима
только для чтения нет: потребителя в 1.0 нет (адаптер 5.1 открывает свой файл сам).

**Старая форма конфига журнала (1.4b).** Признак: в `config` нет ключа `storages`, есть
`db_path` или `retention_sec`. Результат: `default_storage = "main"`, `storages.main = {"factory":
"Services.documents.wiring:make_journal_storage", "config": {db_path, busy_timeout_sec, dialect, url — какие есть}}`; на каждый
род из `retention_sec` журнал `{"storage": "main", "delivery": "sync", "retention_sec": v}`, где `None`, `<= 0` и не число →
`None` (старый стор так понимал 0: «не удалять никогда»; паспорт понимает 0 как «удалить всё»). `protected` — умолчание `False`.
До 1.5 `Journal.purge_expired` общее хранилище не убирает: удалений не ждать.

## Дополнения поправки 49 (решения владельца, поправка 45; задачи 1.3e, 1.1f; уточняет 1.1c, «Отказ команды в журнале», поправку 34)

### Маршрут отказов команд (1.3e; R1)

**Настройка.** `JournalSinkConfig.commands: dict = {}` — ключ `observability.documents.config.commands`; `make_journal_sink`
передаёт его, если это `dict`, иначе `{}` и строка лога без значения. Ключи: `default: str = ""`, `routes: dict = {}`.
- `routes`: ключ — непустая `str`, точное имя команды; значение — непустая `str` (журнал) или `""` / `False` (не писать;
  YAML 1.1 `off`, `no` дают `False`). Иная строка (ключ не `str` или пуст; значение `True`, число, список, `None`, `dict`) и иной
  ключ верхнего уровня `commands` выбрасываются по одному: `command_route_bad` +1, строка лога без значения. `default` не `str`
  → `""`, `command_route_bad` +1. `routes` не `dict` → `{}`, +1.
- Значения `commands` входят в `config_rev` (уже сегодня: ревизия — по всем ключам верхнего уровня, поправка 14).

**Выбор журнала** (только фаза `refused`, прочие фазы — как 1.3c): `routes[command]` → `ctx["tag"]`, если это непустая `str` →
`default` → нет.
- нет → записи нет, `command_untagged` +1 (смысл 1.3c: «писать некуда»);
- «не писать» → записи нет, `command_route_off` +1;
- цель — имя на `_`, не `str`, не объявлена паспортом (`journals()[имя]["declared"]` ложно или имени нет) или
  `delivery != "queued"` → записи нет, `command_route_bad` +1, WARNING раз на имя цели (без `ctx`, `data`). Заменяет для
  наблюдателя разбор `tag` в `record` (1.3c: `bad_records`, `unknown_journal_writes`) и проверку поправки 34 в 4.1;
- цель выключена (`enabled: false`) → записи нет, счётчики не растут (как 1.3c);
- иначе запись 1.3c без изменений: `record(цель, "refuse", op=command, reason_code=refused_by, origin=sender or "system",
  subject=…, data={"refused_by": …})`.

**Каталог.** `journals()["commands"] = {"default": str, "routes": {команда: журнал | ""}}` — таблица после разбора, `""` —
«не писать». `NullJournal.journals()` → `{}` (без изменений).

**Счётчики.** `STATS_KEYS` += `command_route_off`, `command_route_bad`. `command_untagged` остаётся.

**Когда действует.** С запуска. Со сменой секции — `applied` в `reconfigure` (ключ верхнего уровня `commands` горячий, 1.5a),
до 1.5a — со следующего запуска. Таблица заменяется целиком, наблюдатель читает ссылку без замка.

**Цена.** Фреймворк не меняется. Успешная команда — 0 (журнал на её фазы не зовётся, `command_manager.py:697`). Отказ — одно
обращение к `dict` и `passport()` (было и в 1.3c) плюс `record` в `queued`.

**Журнал по умолчанию** (строки `system.yaml`, задача 1.5; включается только после 1.1c):
```yaml
commands: {default: command_refusal}
journals:
  command_refusal: {title: Отказы команд, storage: hot, delivery: queued, queue: 1024,
                    retention_sec: 2592000, cap_rows: 100000, collapse_events: [refuse]}
```
Отбор в журнале — поля конверта (`op` = команда, `reason_code` = причина, `origin`, `subject`, `process`, `ts`); `data` не
отбирается (поправка 35).

### Схлопывание: серия на ключ (1.1c; заменяет «Пишется, когда в журнал приходит другая запись»)

- Открытых серий в журнале — до `COLLAPSE_MAX_SERIES = 64` (константа `interfaces.py`), по одной на ключ серии. Запись с
  другим ключом серий не закрывает. Сводка серии пишется: прошло `collapse_sec` от её первой записи (проверка — на любой записи
  в этот журнал, `flush`, `close`, `purge_expired`); на `flush` и `close` — все; таблица полна → сводка самой старой по
  `first_ts` пишется и серия закрывается до открытия новой. `append_records` пишет сводки всех открытых серий журнала до пачки.
- Остальное в «Схлопывании повторов» — без изменений.

### Место под права чтения (1.1f; R2)

- `ERROR_DENIED = "denied"` — код `error.code`. Страница отказа: `records=[]`, `next` — переданный `after` (без него —
  начальный курсор), `has_more=False`, `lost=False`, `dropped=0`, `error={"code": "denied", "detail": ""}`; `detail` не называет
  ни пользователя, ни роль, ни журналы. В 1.0 этот код не отдаёт никто.
- `QUERY_KEYS` += `credential` — пропуск вызывающего, объект как есть. `Journal.read` снимает его с копии запроса до хранилища
  всегда: хранилище ключа не видит; в страницу, `detail`, лог, `config_rev` он не попадает. В 1.0 значение не читается.
- `IJournal.journals(q: dict | None = None, /)`: в `q` значим только `credential`; прочее и не-`dict` — игнор. Ответ 1.0 прежний.
- **Одна дверь.** Проверка прав (после 1.0) — только в `Journal.read` и `Journal.journals` процесса, который читает. Другого
  пути к хранилищу нет (сторож границ 1.2). Из `journals()['journals']` записи не удаляются и после 3.4 — см. поправку 53.
- **Клиенты** (без новой ветки на каждый код): `journal.read` отдаёт отказ как любую страницу с ошибкой — `{**page, "status":
  "ok"}` (1.3); окно (2.1) на `denied` пишет «нет доступа», выгрузка (2.4) останавливается с тем же текстом; MCP (1.3b) — как есть.
- **Не в 1.0 (направление 3.4, не литерал):** порт `IReadGuard.check(request) -> {"allow": bool}`, ключ
  `JournalSinkConfig.read_guard = {"factory", "config"}` (как `author_verifier`); нет ключа — читать можно всем;
  `credential` в `JournalReadParams` и в параметрах `journal.journals` — аддитивно с 3.1 п. 4.

### Что добавляется другим задачам (поправка 49; внести при их стадии 0)

| Задача | Что | Токены |
|---|---|---|
| 1.5 | `system.yaml`: `commands.default` и паспорт `command_refusal`; зависит ещё от 1.1c и 1.3e | +15k |
| 1.5a | `commands` — горячий ключ (`applied`). Вопрос лиду: маршрут выше L1 уводит команду из защищённого журнала → `rejected`, `kind="disable"` (рекомендую) | +25k |
| 1.5b | Тест на настоящих объектах: `config.reload` меняет маршрут | +15k |
| 1.6 | Сценарий шторма: 1000 отказов/с одной команды и два чередующихся — цена на потоке отказа, число строк | +30k |
| 2.1 | Раздел «Отказы команд» (`command_refusal`; колонки `ts, process, op, reason_code, origin, subject, repeats`); `denied` → «нет доступа» | +30k |
| 2.4 | Фильтры раздела — `op`, `reason_code`, `origin`, `process` (сверить, что фильтры берутся из `capabilities.filter`); выгрузка на `denied` останавливается | +10k |
| 2.6 | Живой показ: отказ команды без `observe_tag` виден в «Отказах команд» и отбирается по `op` | +20k |
| 4.1 | Проверка «журнал `observe_tag` объявлен и `queued`» ушла в 1.3e; отказы хаба между `admit` теперь схлопываются (серия на ключ) | 0 |

- Решения лида: права чтения — без порта в 1.0 (задача 1.1f, только литералы); в 1.5a слой выше L1 не уводит команду
  из защищённого журнала (`rejected`, `kind="disable"`).

## Дополнения поправки 51 (1.4, 1.4b; стадия 0, круг 2; уточняет «Дополнения поправки 48»)

- **Гонка открытия (дефект есть и до 1.4).** `PRAGMA journal_mode=WAL` при одновременном открытии нового файла падает
  `database is locked` (проба: 9 из 120), `busy_timeout` не помогает. Общий помощник открытия повторяет эту прагму при этом
  отказе в пределах `busy_timeout_sec`; прочие отказы выходят исключением. Тест гонки — и на свежем файле: 5 раундов,
  в каждом новый файл и 8 процессов по барьеру.
- `memory_storage._matches(row, plan)`: имя, сигнатура и вызов через модуль сохраняются (на них стоят тесты 1.2).
- TESTS 1.4 — весь `Services/journal/tests` и `Services/documents/tests`; TESTS 1.4b — плюс `test_boundaries.py`.
- Целое вне int64 в курсоре и одиночный суррогат в `where` или курсоре → `bad_query` (не исключение из `read`).
- `NULL` в старых `source`, `summary` читается как `""`; отбор и порядок видят то же (`COALESCE`).
- `ORDER BY ts, rowid` при нумерации — только SQLite: строка в ограничениях Д13.
- Счётчик `pos` начинается с `'0'`. `purge` после `close` выполняется, как в памяти.
- Тест восьми писателей: по 50 записей на процесс.
- 1.4b: `_from_old_form` применяется после `config_revision` (поправка 14: ревизия по переданному dict).

## Дополнения поправки 52 (1.3d; ревью стадии 5; заменяет «Одна на страницу с `lost: true`» поправки 43)

- `journal_lost` кладётся один раз на значение курсора пары (отправленный `after`): страницы с `lost: true` при том же
  `after` молчат, пока курсор не сдвинется. Курсор не сбрасывается.
- Внутри запроса каталога флаг `stop()` не проверяется (уточняет поправку 44 «флаг перед каждой командой»): `close()`
  ждёт не дольше 3 с, команды каталога только читают.

## Дополнения поправки 53 (1.1f; стадия 0)

- `journals()` — и каталог для окна, и реестр «объявлен ли журнал» (`journal.record`, маршрут 1.3e). Права 3.4 записи из
  `journals()["journals"]` НЕ удаляют, а добавляют к записи аддитивный признак доступа; вызывающие не меняются. Окно
  получает отказ чтения как `denied` от `read`.
- `credential` в команде `journal.read` сегодня уже доходит до журнала (ответ `bad_query`, поправка не опирается на
  `extra="forbid"`): после 1.1f команда принимает его и журнал снимает. Это проверяется тестом пути через команду.
- Не заложено сверх списка черновика: `passport(j)` и `capabilities(j)` без `q`; прямое чтение `observability.db`
  (`backend_ctl.history_query`, вкладки наблюдаемости) и `DocumentStore.query` идут мимо двери.

## Дополнения поправки 54 (1.1c; стадия 0, круг 3; заменяет «Схлопывание повторов (1.1c)» поправки 6 и «Схлопывание: серия на ключ» поправки 49)

Два старых раздела не действуют. Литералы схлопывания — только здесь.

**Паспорт.**
- `collapse_events: list[str]` (умолч. `[]`), `collapse_sec: float` (умолч. `60.0`); оба `FieldMeta(apply="live")`, оба в
  `PASSPORT_LIVE_FIELDS`. У `device_command` — `["refuse"]` (Д6, задача 1.5).
- `admit` и `outcome` не схлопываются никогда (на них ссылается `ref_seq`): каждое такое имя в `collapse_events`
  выбрасывается, `passport_bad_values` +1 на имя (`["admit", "outcome", "refuse"]` → +2, `passport()` отдаёт `["refuse"]`).
  Значение не список строк → `[]`, +1 (правило 1.1b: поле к умолчанию само).
- `collapse_sec`: конечное число `>= 0` (`int` или `float`, не `bool`). `0` — схлопывание журнала выключено: пишется каждая
  запись. Иное (отрицательное, `nan`, `inf`, `bool`, строка, `None`) → `60.0`, `passport_bad_values` +1.
- Схлопывается запись `append` / `record`, у которой `event` есть в `collapse_events` журнала и `collapse_sec > 0`.
  `append_records` не схлопывает.
- `COLLAPSE_MAX_SERIES = 64` — константа `interfaces.py`.

**Ключ серии** — значения конверта после разбора входа и проверки автора:
`(journal, event, subject, op, reason_code, reason, origin, author, outcome, author_check)`. `verify` зовётся на каждой
записи, на повторе тоже (правило 1.1a прежнее: не зовётся только для отклонённых). Тот же ключ с другим `author_check` —
другая серия: сводка не приписывает повтору проверку, которой он не прошёл.

**Серии.** В журнале — до `COLLAPSE_MAX_SERIES` открытых серий, одна на ключ. Порядок серий — порядок открытия; повтор
порядок не меняет. «Самая старая» — открытая раньше всех. Запись с другим ключом серий не закрывает.

**Запись в журнал со схлопыванием** (`sync` и `queued` одинаково):
1. Разбор входа и `verify` — вне замка серии.
2. Под замком серии (`RLock` журнала; у `sync` это замок записи, у `queued` он служит только сериям):
   1. Срок: серии, у которых от открытия прошло `collapse_sec` по `time.monotonic()`, закрываются по порядку открытия.
      `ts` записи и `now` уборки в сроке не участвуют. Срок проверяется раньше сравнения ключа входящей записи.
   2. Ключ входящей записи есть в таблице → повтор: `journals.<имя>.collapsed` +1. Иные счётчики журнала не растут
      (`accepted`, `written`, `lost_sink`), `seq` не расходуется, хранилище и очередь не зовутся. Возврат — тот же, что у
      первой: `record` — её `seq` или 0, `append` — `True` или `False`.
   3. Событие схлопывается, ключа нет, таблица полна → самая старая серия закрывается.
   4. Иначе обычный путь: `seq`, `accepted` +1. Если событие схлопывается — серия регистрируется до `write_batch` (у
      `queued` — до постановки в очередь), затем запись. Возврат первой серия запоминает после записи.
   Закрыть серию — снять её из таблицы, затем записать сводку (если есть что сводить).
3. Строки лога (отказ хранилища, отказ очереди) — после выхода из замка.
- Журнал без схлопывающих событий и без открытых серий идёт сегодняшним путём: замок серии не берётся.
- Счётчики процесса `bad_field_values`, `data_normalized`, `verifier_failed` считают каждый вызов, повтор тоже: разбор и
  проверка идут до решения.
- Отказ хранилища или хранилища нет на первой: первая — как сегодня (`lost_sink` +1, возврат 0 / `False`); повторы —
  `collapsed` +1, тот же возврат, хранилище не зовётся.
- Хранилище, которое изнутри `write_batch` пишет в тот же журнал, видит таблицу целой: серия снята до записи своей сводки,
  новая зарегистрирована до записи. Повтор такой записи до конца записи первой возвращает её `seq` / `True`.

**Сводка.** Пишется только при `repeats >= 1`; серия без повторов закрывается молча. Любая сводка закрывает свою серию.
- поля ключа, `level`, `level_no`, `summary`, `source`, `subject_kind`, `author_check`, `author_verified` — из первой записи;
- `ts` — `ts` последнего повтора (после разбора входа);
- `repeats` — число повторов; ставит библиотека (значение писателя в `repeats` по-прежнему отбрасывается: сегодня
  `record(..., repeats=7)` хранит 1, так и остаётся);
- `data` — ровно `{"collapse": {"first_ts": <ts первой>, "first_seq": <seq первой>}}`; `first_seq` — израсходованный
  `seq` первой, даже если её запись не удалась;
- `job_id`, `ref_seq`, `dur_ms` — умолчания конверта; `v`, `process`, `boot`, `node` — как у любой записи;
- свой `seq`; путь записи журнала: `accepted` +1, затем `written` или `lost_sink` (у `queued` — через очередь). Для сводки
  `verify` и проверка серий не зовутся.

**Когда закрываются серии.**
- запись в этот журнал: истёк срок (п. 2.1), таблица полна (п. 2.3);
- `purge_expired` — серии с истёкшим сроком; `flush` и `close` — все открытые;
- `append_records` — до пачки: у каждого журнала пачки с открытыми сериями закрываются все серии, раньше разбора пачки и
  замков групп (`seq` сводок меньше `seq` записей пачки). Записи пачки серий не открывают и повторами не считаются.
- Несколько сводок одного журнала — в порядке открытия серий.

**`flush`, `purge_expired`, `close`.**
- `flush` и `purge_expired` пишут сводки между `_enter()` и `_leave()`; после `close` сводок не пишут. Замок серии `flush`
  ждёт с остатком `timeout`, `purge_expired` не ждёт (замок занят → сводки журнала до следующего такта). `flush` пишет
  сводки до слива очередей.
- Проверка серий в `purge_expired` не зависит от паспорта срока и вида хранилища: журнал без `retention_sec` и `cap_rows` и
  журнал общего хранилища тоже проверяются. `journal=x` — только `x`.
- `close`: `_closed = True` → ожидание пишущих (как сегодня) → сводки всех открытых серий мимо проверки «открыт» (замок —
  с остатком `timeout`) → закрытие очередей → закрытие хранилищ. Замок не взят в срок → сводки журнала не пишутся, строка
  лога с числом серий, без значений.
- Запись после `close` — `rejected_closed` +1; `collapsed` не растёт, серия не открывается.

**Замки** (заменяет ловушку «не держать замок имени дольше записи»). Под замком серии пишутся сводки: на одной записи —
до 64 сводок (у всех серий истёк срок) и сама запись. Замок `seq` — только инкремент. Замок серии и замки групп пачки
вместе не держатся.

**Счётчик.** `journals.<имя>.collapsed: int` — у каждого журнала, 0 без схлопывания. `STATS_KEYS` не меняется.
`passport()` любого журнала, в том числе необъявленного, несёт `"collapse_events": []` и `"collapse_sec": 60.0` по умолчанию.

**Пределы** (строки README «Чего пакет не делает»):
- Больше 64 ключей по кругу — схлопывания нет: каждая серия вытесняется до своего повтора, пишется каждая запись.
- Длина `subject`, `reason` и других полей ключа не ограничена: таблица держит до 64 первых записей на журнал; поле с
  новым значением на каждой записи схлопывание выключает.
- Убитый процесс теряет несведённый счёт до 64 серий на журнал (первые записи уже в хранилище или очереди) — как очередь
  `queued` (ADR-JRN-002).

## Дополнения поправки 55 (1.2a; ревью стадии 5; уточняет «Дополнения поправки 47»)

- `stats()` вернул `{}`: счётчики, `process`, `boot`, `config_rev` остаются 0 и `""`; `summary` не называет ни чисел, ни
  процесса: открытый журнал — `пишет: счётчики недоступны`, закрытый — `не пишет: журнал процесса закрыт`.
- Карточка: сбой `resolve()` — как `None` (lifecycle), WARNING с именем класса; текст пробы экранируется (`html.escape`).

## Дополнения поправки 56 (1.4; ревью стадии 5; 1.1c — молчания исполнителя)

**1.4 — открытие.**
- Схема сперва проверяется только чтением (колонки, ключи `epoch` и `pos`, индексы, есть ли строки `pos = 0`). Полная
  схема → открытие не берёт замок записи и ничего не пишет; чужой `BEGIN IMMEDIATE` открытию не мешает.
- Чего-то не хватает и пишущий оператор отказал `database is locked` → шаг схемы повторяется с нового осмотра не дольше
  `SCHEMA_WAIT_SEC = 60.0` (или `busy_timeout_sec`, если он больше). Прочие отказы — исключением сразу.
- Частичный индекс по `pos` для строк `pos = 0` разрешён (сверх названных индексов).
- Порт журнала есть только у `sqlite` с `adapter.connection`; на прочих диалектах методы порта бросают `RuntimeError`.

**1.4 — порт (паритет с памятью).**
- `purge`: `older_than_ts` = NaN — условие не задано (как в памяти ни одна строка ему не подходит); число вне float —
  `inf` своего знака; `keep_last` больше int64 — предел int64. Ни один из этих входов не удаляет больше памяти.
- `read`: суррогат в имени журнала → `bad_query`; повтор поля в `order` в SQL берётся по первому вхождению (длина ключа
  курсора не меняется). `read` не держит замок экземпляра на время запроса.

**1.1c.** `flush`, `close`, `append_records` закрывают только серии, открытые к моменту взятия замка серии: серия, открытая
хранилищем изнутри записи сводки, ждёт следующего закрытия.

## Дополнения поправки 57 (1.1c; вердикт CTO по эскалации ревью; строка лога об отказе очереди)

- `BatchDrainWorker.write(record, *, voice: bool = True)`: при вытеснении и `voice=True` — как раньше; при `voice=False`
  голоса нет, в ответе ключ `"overflowed": True` (иначе ключа нет; ответ прочий прежний, для `drop_newest` тоже).
- `BatchDrainWorker.voice_overflow() -> None` — зовёт прежний голос переполнения (текст и ключ окна прежние).
- Журнал зовёт очередь с `voice=False`; голос переполнения — после замка серии (все пути `_send`: запись, `flush`,
  `close`, `purge_expired`, `append_records`).
- Обработчик логов, пишущий в тот же `queued`-журнал со схлопыванием, не блокирует писателей.

## Дополнения поправки 58 (1.1c; ревью стадии 5, раунд 2)

- Шаг 2.4: если после вытеснения самой старой серии таблица снова полна (хранилище открыло серию изнутри записи сводки),
  запись идёт обычным путём без серии; второго вытеснения нет. Повторы такой записи не теряются — они пишутся как обычные.

## Дополнения поправки 59 (1.1f; вердикт teamlead по эскалации; заменяет второй пункт поправки 53)

- «Команда принимает `credential`» верно только для прямого вызова обработчика; журнал ключ снимает.
- Через роутер носитель пропуска решает 3.1 п. 4. До этого `credential` в `data` команды `journal.read` или
  `journal.journals` — нарушение контракта (warn: строка лога с одним именем ключа и `contract_violations` +1; при
  `FW_CONTRACTS_STRICT=1` сообщение отбрасывается). В 1.0 никто его не шлёт; окно читает в своём процессе мимо роутера.
- Ограничение для 3.1 п. 4: какой бы носитель ни выбрали, обработчик кладёт его в `q["credential"]` журнала, и
  `journal.journals` начинает передавать `q`.

## Дополнения поправки 60 (живой стенд и ревью 2026-11-28; уточняет поправки 18 и 26)

- Признак журнала у стока процесса — вызываемый `journals`. `DocumentStore` без него — хранилище, а не журнал, хотя с 1.4 у
  него есть `read`.
- Сток без `read` или без `journals` → `journal.read` отвечает `journal_not_wired`: чтения мимо журнала нет (в нём права
  1.1f, предел страницы, паспорта).
- Сток без `journals` или `purge_expired` → `journal.purge` отвечает `unsupported` (его старый `purge_expired(now=None)` имени
  журнала не принимает).

## Дополнения поправки 61 (1.4b; вопросы исполнителя, 2026-11-28; уточняет «Старая форма конфига журнала»)

- Срок старой формы читается как у старого стока: `float(v)` для числа и строки. `None`, `bool`, `<= 0`, не число и не
  конечное (`nan`, `inf`) → `None`; не-`None` значение, которое не прочлось (`bool`, мусор, не конечное), даёт строку
  WARNING с именем рода и именем типа, без значения.
- Прочие ключи верхнего уровня переносятся (`node`, `author_verifier`, неизвестные), кроме `db_path`, `url`, `dialect`,
  `busy_timeout_sec`, `retention_sec`, `purge_interval_sec`. `default_storage` — всегда `main`. Явный `journals` кладётся
  поверх построенных по родам: при совпадении имени побеждает явный.

## Дополнения поправки 62 (1.3e; стадия 0; уточняет «Маршрут отказов команд»)

1. **Тип поля.** `JournalSinkConfig.commands: dict[Any, Any]` (`default_factory=dict`); `make_journal_sink` передаёт dict
   как есть, без `_str_keys`. Читается после `_from_old_form`, рядом с `node` (поправка 61 переносит ключ). Ключа нет → `{}`
   молча. Есть и не `dict` (в том числе `None`) → `{}`, один WARNING с именем типа, `command_route_bad` не растёт.
2. **Выбор.** `tag` равен `None` или `""` → пропуск к `default`. Любое другое значение `tag` — выбранная цель; не `str` →
   негодна, к `default` перехода нет. `routes[command]` смотрится, только если `command` — `str`. `""` в `routes` → «не
   писать», `tag` и `default` не смотрятся. Негодная или выключенная цель к следующему источнику не переходит.
3. **«Объявлен»** — смысл `journals()[имя]["declared"]`, не вызов. Приватный метод `Journal` читает состояние журнала
   (`_states.get(имя)`: `known`, `delivery`, `passport.enabled`). `journals()` и `passport()` на проверке цели не зовутся.
   Порядок: не `str` → имя на `_` → не объявлен → `delivery != "queued"` (всё это негодна); только затем `enabled`
   (выключенный `sync` — негодна). `isinstance(str)` стоит до обращения к dict. У негодной цели `record` не зовётся;
   `bad_records`, `unknown_journal_writes`, `reserved_rejected` не растут. После `close` правила те же; годная цель →
   `rejected_closed` +1.
4. **`build_routes(raw: dict) -> Routes`.** `Routes` заморожен: `default: str`, `routes: MappingProxyType`, `bad: int`. На
   каждый выброшенный элемент `build_routes` сам пишет один WARNING только с `type(...).__name__` ключа и значения.
   `command_route_bad` журнала начинается с `routes.bad`. `False` хранится как `""`. Значение маршрута годно, только если это
   `str` или `value is False` (`0`, `0.0` — брак). Ключа `default` или `routes` нет — не брак; `default: None`,
   `routes: None` — брак, +1. `command_events.__all__` не меняется, `journal.py` берёт `build_routes` по имени. `observe`
   читает ссылку на `Routes` один раз за вызов в локальную переменную.
5. **Каталог.** `journals()["commands"]` есть всегда, и в ответе при сбое сборки каталога; без секции —
   `{"default": "", "routes": {}}`. `routes` — свежий обычный `dict` (`MappingProxyType` не переходит границу процесса).
   Таблица показывает цели как разобраны, в том числе те, что окажутся негодными при отказе.
6. **WARNING о негодной цели** — раз на ключ: имя цели (`str`) или `type(цель).__name__`. Проверка и добавление в множество —
   под тем же `_stats_lock`, что и счётчик; строка лога — после выхода из замка; команды, `data`, `sender` в ней нет. Замок
   вокруг выбора маршрута не берётся.
7. **Старая форма** (1.4b): все построенные по родам журналы `sync`, годной цели среди них нет; явный `queued`-журнал в
   `journals` годен.
8. **Литералы для тестов.** `test_bad_route_entry_drops_only_itself`: `{"default": "q", "routes": {"ok.cmd": "q",
   True: "СЕКРЕТ-A", "b.five": 5, "b.zero": 0, "b.true": True, "b.none": None, "b.list": ["СЕКРЕТ-B"], "": "СЕКРЕТ-C"}}` →
   `command_route_bad == 7`, в каталоге `routes == {"ok.cmd": "q"}`, `СЕКРЕТ` в `caplog.text` (логгер `Services.journal`)
   нет. `test_bad_section_shapes`: `{"default": 5, "routes": [], "defualt": "q"}` → 3, каталог
   `{"default": "", "routes": {}}`; `{True: 1}` → 1, журнал построен; `commands="СЕКРЕТ"` → 0, один WARNING без значения,
   журнал построен. `test_bad_target_not_written_counted`: цели `"nobody"`, `"s"` (`sync`), `"_policy"`, каждая через маршрут
   и через `tag` (6 отказов) → `command_route_bad == 6`; `command_untagged`, `command_route_off`, `bad_records`,
   `unknown_journal_writes`, `reserved_rejected` равны 0; ровно 3 WARNING о негодной цели; контрольная запись есть.
   `test_catalog_shows_effective_routes`: `{"default": "command_refusal", "routes": {"a.b": "verdict", "c.d": False}}` →
   `{"default": "command_refusal", "routes": {"a.b": "verdict", "c.d": ""}}`, `type(...["routes"]) is dict`.

**Отвергнуто:** таблица в `observability.commands` фреймворка (фреймворк узнал бы журналы; правка горячего пути 1.7); тормоз
частоты в наблюдателе (второй механизм рядом с 1.1c); приставки и узоры имён (аддитивно позже).

## Дополнения поправки 64 (ревью 1.3e): значение писателя не роняет чужие записи пачки

- Каждая строковая колонка конверта (`_STRING_FIELDS`, `event`, `source`, `journal`, `process`; `node` — поправка 30):
  суррогаты → `?`, без счётчика. Так же, как в `data`. Два разных значения с суррогатами могут стать одинаковыми (это касается
  и ключа схлопывания). Свойство курсора «ключ восстанавливает значение, в том числе суррогаты» остаётся свойством хранилища.
- `ref_seq` вне `[-2**63, 2**63-1]` → умолчание поля и `bad_field_values` +1.
- Хранилище своей защиты не имеет: прямой `write_batch` мимо журнала по-прежнему отвергает пачку целиком (поправка 1.4 в силе).
- Негодная цель маршрута отказов: имя в строке лога — не длиннее 128 символов.

## Дополнения поправки 65 (стадия 0, круг 2): включение журнала, задачи 1.5 и 1.5c

### Библиотека (1.5)

- `resolve_journal_config`: старая форма переводится (`wiring._from_old_form`) ДО слияния и только когда фабрика результата
  (`recipe_l2.factory`, иначе `l1.factory`) — `Services.journal.wiring:make_journal_sink`; при чужой фабрике `config` не
  переводится. `purge_interval_sec` после перевода сохраняется (сам `_from_old_form` его выбрасывает). `None` — пустая секция;
  `resolve_journal_config(None, None) == {}`.
- `publish_policy`: `published` — имена хранилищ, получивших политику, по алфавиту. Хранилище в памяти и с `retention=False`
  не входит ни в `published`, ни в `failed`. `bad_routes` — отсортированный список имён целей без повторов; `""` и `false` в
  маршруте («не писать») целью не считаются; объявленный `queued`-журнал с `enabled: false` — не плохая цель.

### Приложение (1.5c)

- `resolved == {}` → ключ `documents` в `obs_section` не добавляется (слой обязан уметь молчать).
- В рецепте при короткой форме и `defaults` вместе сильнее `defaults`.
- Смена топологии (`_build_proc_dicts`): на каждый вызов `resolved = resolve_journal_config(obs_section.get("documents"),
  <documents из topology["observability"] тем же правилом, что при старте>)`; `documents` вынимается из копии
  `topology["observability"]` (короткая форма, `defaults`, каждый `processes[*]`) до `BlueprintAssembler`; ассемблер получает
  новый dict `{**obs_section, "documents": resolved}`.
- Хук публикации берёт L1 из `orchestrator.get_config("sys_config")["observability"]["documents"]`, рецепт — из
  `unwrap_recipe(blueprint)["observability"]`; нет `sys_config` → без публикации. «Прежняя политика» — последний успешно
  применённый `resolved` (атрибут оркестратора); до первого switch — `get_config("observability_app")["documents"]`, нет →
  восстановления нет. Восстановление — и когда `success` не истинен, и когда `super_apply` бросил (исключение идёт дальше).

### Точки подмены и наблюдения для тестов (1.5c)

- `main.py` и `orchestrator_hooks.py` импортируют внутри функции `from Services.journal import policy` и зовут
  `policy.publish_policy(...)`; подмена — `monkeypatch.setattr("Services.journal.policy.publish_policy", ...)`.
- Старт: `SystemBuilder(sys_config=…, blueprint=…, topology_path=…, system_path=…).build()`; процессы —
  `dict(launcher._processes)[имя]["config"]["observability_app"]["documents"]`, в `config["observability_override"]` ключа
  `documents` нет; PM — `launcher._orchestrator_config["observability_app"]["documents"]`.
- `launcher.journal_documents` равен тому же dict; без секции — `{}`.
- Строки об отказах — в stderr: для `failed` имя и класс, для `bad_routes` имя цели, для отброшенного
  `processes[x].documents` имя процесса.
- Базы только в `tmp_path`; ни один тест не открывает `data/`.

## Дополнения поправки 66 (стадия 0): защита, `reconfigure`, шов фреймворка (1.5a, 1.5d, 1.5b)

### Защита при разрешении и сборке (1.5a)

- `JournalSinkConfig` += `allow_protected_lowering: bool = False`, `protected_floor: dict = {}`, `commands_floor: dict = {}`,
  `rejected_overrides: list = []`; `make_journal_sink` передаёт их все четыре.
- `resolve_journal_config` кладёт ключи в `result["config"]` и только когда они непусты. `protected_floor` — значения L1 (не
  рецепта) для каждого `protected: true`. `commands_floor` — `commands.routes` из L1. Одноимённые ключи из `recipe_l2`
  отбрасываются; `allow_protected_lowering` из `recipe_l2` даёт строку `{"journal": "", "field":
  "allow_protected_lowering", "layer": "recipe", "kind": "invalid"}`.
- Пока в L1 есть защищённый журнал: не-dict на месте `documents`, `config`, `journals`, паспорта этого журнала и замена
  `factory` из `recipe_l2` отбрасываются (остаётся L1), строка `kind="invalid"`; не-bool в `enabled`/`protected` и негодное
  число — `kind="invalid"`. У защищённого журнала `recipe_l2` не меняет и `storage` (`kind="invalid"`).
- Маршрут отказов: «защищённый» — имя есть в `protected_floor` конфига сборки. Если `tag` команды защищённый, действует
  `commands_floor[команда]`, когда он есть, иначе `tag`; `commands.routes` слоя выше L1 для такой команды не читается. Нет
  `protected_floor` — порядок 1.3e.
- Слой выше L1 не меняет `commands.default` и `commands.routes[c]`, чьё значение в L1 — защищённый журнал: остаётся L1,
  строка `{"journal": <защищённый>, "field": "commands.default" | "commands.routes.<c>", "layer": "recipe", "kind":
  "disable"}`.
- Строки отказа — по одной на отвергнутое поле. Вид → поле: `lower` → `retention_sec` | `cap_rows`; `unprotect` →
  `protected`; `disable` → `enabled`; смена `storage` → поле `storage`, вид `invalid`. Паспорт не-dict → `{"journal": <имя>,
  "field": "", "kind": "invalid"}`. Не-dict `documents`/`config`/`journals` и чужая `factory` → `{"journal": "", "field":
  "documents" | "config" | "journals" | "factory", "kind": "invalid"}`. `recipe_l2 is None` — слоя нет, строки нет.
- `allow_protected_lowering: true` в L1 разрешает только понижение `retention_sec`/`cap_rows`; `protected`, `enabled`,
  `storage`, структура и маршруты запрещены по-прежнему.
- `policy_rejected` = длина `rejected_overrides` при сборке; на каждый отказ — строка лога без значения.

### `reconfigure` (1.5d)

- `section` — это `documents.config`; проходит ту же подготовку, что в фабрике (ленивый импорт из `wiring` внутри метода:
  иначе цикл). `applied` — отличия от действующего состояния; `needs_restart` — отличия холодных полей и полей политики от
  конфига сборки; неизменённый ключ не попадает никуда. `unknown_field` — только ключ не из схемы и не из сборки; изменённый
  `purge_interval_sec` → `needs_restart`. Коды и порядок: `reserved`, `unknown_field`, `invalid`, `protected`, затем
  `needs_restart`. Не-dict → пустой ответ с текущей `config_rev`. `config_rev = config_revision(переданная секция)`, даже если
  часть отвергнута. Повторный вызов с секцией сборки возвращает паспорта и `config_rev` к значениям сборки.
- `protected_floor`, `commands_floor`, `allow_protected_lowering` берутся только из конфига сборки; эти ключи и
  `rejected_overrides` в `section` не действуют; отличие от сборки → `rejected[ключ] = "invalid"`. Отсутствие этих ключей
  в `section` — не отличие.
- Пути: `journals.<имя>.<поле>`; новый журнал в `applied` — `journals.<имя>`. У защищённого понижение, `protected: false`,
  `enabled: false`, смена `storage` → `protected`; паспорт не-dict → `rejected["journals.<имя>"] = "invalid"`. Команды:
  принятая смена — `commands` в `applied`; увод из защищённой цели → `rejected["commands.default" | "commands.routes.<c>"]
  = "protected"`, в том числе когда секция убрала маршрут L1.
- Горячий ключ `commands`: таблица заменяется одним присваиванием; под `_stats_lock`: `command_route_bad` += негодные,
  набор предупреждённых целей очищается (и при добавлении журнала тоже); путь `commands` в `applied`. Слой выше L1 не уводит
  команду из защищённой цели L1 (`routes[c]`, иначе `default`): остаётся L1, `rejected[путь] = "protected"`.
- `_states_lock` берётся только на вставку состояния, других замков внутри нет.
- `reconfigure` — целиком под `_reconf_lock` (порядок: `_reconf_lock` → `state.lock` → `_stats_lock`) и внутри
  `_enter()/_leave()`; после `close` ничего не меняет и потоков не создаёт; строки лога — вне замков; очередь не ждёт.
- Объявленный журнал: одно присваивание `state.passport = state.passport.model_copy(update=<горячие поля>)`; холодные поля,
  срок, потолок, замок, воркер и счётчики прежние. Включение `queued`-журнала без воркера: воркер раньше паспорта. Новый
  журнал: `worker` → `delivery` → `passport` → `known=True` последним; объект состояния не заменяется.
- `collapse_events` проходит `_drop_never_collapsed`. При `enabled → false` и смене `collapse_events`/`collapse_sec` серии
  закрываются со сводкой под `state.lock`; писатель серии перечитывает паспорт под замком. Записи, прошедшие проверку
  `enabled` до замены, дописываются; очередь выключенного журнала сливается.
- `reconfigure_applied`, `reconfigure_rejected` растут на число путей; вместе с `policy_rejected` — в `STATS_KEYS`.

### Шов фреймворка (1.5b)

- `wire_document_sink`. Базовая секция — `documents` слоя app (`layers.app`), если это dict с непустой `factory`; иначе
  разрешённая (как сегодня). Сток строится из базовой. Если у построенного стока нет вызываемого `reconfigure`, а
  разрешённая секция отличается от базовой, этот сток закрывается (`close`, если есть; отказ `close` — предупреждение с
  именем класса), и сток строится из разрешённой; хука нет. Так чужая фабрика получает слои выше L1, как сегодня (в этом
  случае она вызывается дважды). `purge_interval_sec` фреймворк берёт, как сегодня, из разрешённой секции.
- Есть `reconfigure` → после `bind_process` ставится `layers.documents_apply = <замыкание>`. Аргумент замыкания —
  `documents.config` (нет — `{}`). «Прошлая» засевается копией `config`, отданного фабрике. Равна прошлой — `reconfigure` не
  вызывается, замыкание возвращает `None`. Иначе вызывается `sink.reconfigure`, атрибут берётся в момент вызова; при успехе
  «прошлая» = переданная. После установки замыкание один раз вызывается с разрешённой секцией (старт идёт тем же путём;
  отказ — предупреждение, старт не падает). Сравнивается только `documents.config`; `factory` холодный. Зовёт его общая воронка
  `observability_reload._rebuild_and_apply` под `layers.lock` (дорог четыре: `config.reload`, возврат L3, watcher файла и
  спутника, сброс PM при switch). Исключение не выходит наружу: предупреждение только с именем класса, «прошлая» не
  обновляется, ответ несёт `journal={"error": <класс>}`. `ObservabilityLayers.__getstate__` снимает `documents_apply`.
- Ответ `config.reload` получает ключ `journal` (результат `reconfigure`), только когда он вызывался; `success` команды от
  `rejected` не зависит. При `expanded["journal"]` на дороге `config.reload` — одна запись `_journal_audit("config.reload",
  "documents", reason)`; возврат по сроку и watcher новой записи не пишут. `reason` — `"journal_failed"`, если в `journal`
  есть ключ `error`, иначе `""`; непустой `rejected` запись неуспешной не делает.
- `documents.config.commands.routes` добавляется в `OPAQUE_LAYER_PATHS`: имена команд с точками иначе не истекают. Следствие:
  верхний слой заменяет таблицу маршрутов целиком (это слои фреймворка на процессе; `resolve_journal_config` сливает
  `routes` рекурсивно, 1.5 п. 1).

### Ограничения 1.0

- Процесс, переживший смену топологии, получает секцию `documents` нового рецепта неразрешённой (конверт собирает
  `process_manager_process.py`, файл чужой полосы); срок и потолок всё равно берутся из политики хранилища.
- Временный слой L3 не переживает перезапуск процесса: перезапущенный поднимется без него.
- Холодные поля и поля политики из спутника (в том числе после `observability.persist`) не действуют и после перезапуска;
  `needs_restart` для них не значит, что перезапуск их применит. Менять — в `system.yaml` или рецепте.

### Точки подмены и наблюдения для тестов (1.5b)

- Сток — результат `wire_document_sink(svc)`; стек — `process_observability_layers(svc)`. L1 — ключ конфига процесса
  `observability_app`; «спутник» в тесте — слой L2, ключ `observability_override`.
- Команда — настоящий обработчик `config.reload` из `BuiltinCommands`; возврат — `sweep_session_ttl(svc)` со сдвинутым
  `layers.clock`.
- Watcher — `make_observability_on_reload(layers=layers)(cfg)`, где `cfg.get(ключ, умолчание)` отдаёт секцию
  `observability`; сброс PM — прямой `apply_observability_layers(layers, origin="switch")`.
- Шпион и бросающая подмена — заменой `sink.reconfigure` после сшивки (стартовый вызов в счёт не входит). Предупреждение
  идёт через `log_warning`/`_log_warning` процесса. Маршрут — `sink.journals()["commands"]["routes"]`.
## Дополнения поправки 69 (1.6, стадия 0)

- Плечи: `quiet` (только вердикт), `load` (боевое), `same-file` (та же нагрузка, горячий журнал в `documents.db`), `storm`.
  Порядок плеч чередуется по повторам. A/A: `quiet` идёт дважды, разница их p99 — шум. Разброс p99 `quiet` больше 10 мс — серия
  негодна. `same-file` не хуже `load` сверх шума — вывод «отдельный файл защищает» не доказан, так и записать.
- Нагрузка `load`/`same-file`: 6 процессов по 50 записей/с и 1 по 200 в `device_command`; 1 процесс пишет вердикт
  `journal.append({"kind": "verdict", ...})` 20 раз в секунду.
- Прогон 33 с, выборки первых 3 с отбрасываются; в счёт — 30 с, около 600 вердиктов (3000 в пуле). Меньше 570 вердиктов в
  счёте — прогон негоден. p50/p99/max — по сырым выборкам пула; перцентили процессов и повторов не усредняются.
- Длительности — только `time.perf_counter_ns()` (шаг `monotonic` на Windows 15.6 мс). Темп — по расписанию `t0 + i/rate`.
  Отчёт печатает достигнутую частоту каждого писателя; меньше 95 % номинала — прогон негоден. Старт — общий `Event` после того,
  как все процессы построили `Journal`. На каждый прогон новые файлы.
- Оракул — прямой `sqlite3` по файлам после `flush(timeout=10)` и `close`: для каждого `(process, boot, journal)`, кроме
  `command_refusal`, строк = вызовов с `seq > 0` минус `dropped_queue + lost_sink`; `queue_depth == 0`; вердиктов в файле
  столько, сколько вызовов вернуло `True`. Равенство только по счётчикам журнала не доказательство (`pending` — их разность).
- `storm`: настоящий `journal.command_observer("refused", ctx)`, 1000 вызовов/с, журнал `command_refusal` (`queued`,
  `collapse_events: [refuse]`, `collapse_sec: 60`), вердикты параллельно. (а) одна команда и причина → 2 строки, сводка
  `repeats` = число вызовов − 1; (б) две чередующиеся команды → 4 строки, `repeats` каждой = число её вызовов − 1. Цена вызова
  p50/p99/max; цель p99 ≤ 0.2 мс (назначена лидом). Расхождение с этими числами — находка, а не повод править ожидание.
- `--dir` — временный каталог на томе боевого `data/` (диск `D:`; `tempfile` по умолчанию даёт `C:`). Отчёт печатает путь,
  `PRAGMA journal_mode` и `synchronous`, версию SQLite, число ядер, sha и `Services.journal.__file__`.
- Окно `quiet`, не `heavy`: в окне `heavy` чужие `light` и `medium` продолжают работать.

## Дополнения поправки 70 (2.1, стадия 0)

- Колонки паспортов задаёт `system.yaml` в 1.5c: `device_command` — `columns: [ts, event, subject, op, origin, author, outcome,
  reason_code, reason, repeats]`; `command_refusal` — `columns: [ts, process, op, reason_code, origin, subject, repeats]`. У
  остальных паспортов `columns` в 1.0 нет.
- `JournalModel(columns: list[str], titles: dict[str, str], parent=None)`, `set_records(records)` заменяет содержимое. Заголовок —
  `titles.get(поле, поле)`; для `ts` — «Время». Ячейка: `ts` → `datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")`;
  прочее — `str(значение)`; поля нет или `None` → `""`; `repeats` всегда числом.
- `JournalPanel(journal: IJournal, name: str, default_columns=("ts", "event", "subject", "summary"), parent=None)`. Члены: `model`,
  `refresh()`, `next_page()`, `status_text() -> str`, `action_buttons() -> [btn_refresh, btn_next]`. `objectName`:
  `journal_panel_<name>`, `journal_table_<name>`, `journal_status_<name>`.
- `refresh()`: `columns = journal.passport(name).get("columns") or default_columns`; `titles = {e["field"]: e["title"] for e in
  journal.journals().get("envelope", [])}`; `journal.read({"journal": name, "order": [["pos", "desc"]], "limit": 100})`.
  `next_page()` — тот же запрос плюс `after = next` прошлой страницы; страница заменяет таблицу; `btn_next` активна только при
  `has_more`. «Обновить» возвращает первую страницу.
- Строка состояния, первое подходящее: `not_wired` → «журнал не настроен в процессе GUI»; `denied` → «нет доступа»;
  `unsupported` → «хранилище не умеет: <detail>»; другой `error.code` → «ошибка чтения журнала: <code>»; `lost` → «часть записей
  потеряна»; записей нет → «записей нет»; иначе `""`. При `error` таблица пуста, `btn_next` выключена.
- Разделы: ключ — имя журнала (`device_command` «Команды приборов», `command_refusal` «Отказы команд»); открывается
  `ObservabilityTabs.select_tree_key(<имя>)`.
- Рецепт теста. Настоящий журнал — `make_journal_sink(cfg)`, `cfg` = `observability.documents.config` из `system.yaml`, где
  **каждое** хранилище заменено на `{"factory": "Services.journal.memory_storage:make", "config": {}}` (иначе откроются и
  мигрируют настоящие `data/*.db`). Писать `j.record(<журнал>, <событие>, …)`, затем `j.flush()`, в конце `j.close()`.
  `ObservabilityTabs(source=<фейк RecordSource>, journal=j)`. Тест `NullJournal` сначала зовёт `reset_current_journal()`.
- Ожидания (литералами): порядок заголовков равен `columns`; без `columns` — ровно `ts, event, subject, summary`; `reason_code` →
  «Код причины»; 150 записей `r0…r149`: первая страница 100 строк, сверху `r149`, после `next_page` 50 строк, сверху `r49`,
  кнопка выключена; все строки состояния — на фейковых страницах; после конструктора вызовов `read` 0, после активации раздела
  один с `limit=100`.

## Дополнения поправки 71 (1.5; проба лида): рецепт старой формы поверх приложения

- Проба: L1 новой формы, `device_command` — `hot`, `queued`; рецепт `config: {retention_sec: {device_command: 100}}` дал
  `storage: main`, `delivery: sync`, то есть запись команд на потоке вызывающего в файл вердиктов.
- Если слой приложения после перевода непуст, слой рецепта старой формы меняет только названное в нём:
  `retention_sec.<имя>` → `journals.<имя>.retention_sec` для журнала, объявленного в L1 (прочие поля паспорта не трогаются);
  имени нет в L1 → паспорт, как при переводе (`main`, `sync`). `db_path` и прочие ключи SQL → только
  `storages.main.config.<ключ>` (фабрика прежняя; `main` нет в L1 → хранилище целиком). `default_storage` рецепт старой формы
  не задаёт, пока он есть в L1. Явные `journals` рецепта сливаются как обычно. Пустой L1 — перевод, как раньше.

## Дополнения поправки 72 (1.5; ревью стадии 5): публикация и рецепт старой формы

- `publish_policy`: не конечный `retention_sec` (`.inf`, `nan`) уходит в политику как `null` («без срока»). Иначе `set_policy`
  отвергает всю политику, остаётся прежняя, и уборка удаляет по ней то, что велено хранить.
- Рецепт старой формы: у имени, объявленного в L1, явный паспорт `journals.<имя>` без `retention_sec` не отменяет срок из
  `retention_sec.<имя>` того же рецепта.
- Уточнение поправки 71: «слой приложения пуст» — в нём после перевода нет `storages`; тогда рецепт переводится целиком.
- Рецепт только с `retention_sec` поверх L1 без хранилища `main` хранилище не добавляет: новое имя пишется в `default_storage`
  L1 со строкой предупреждения.
- Негодный срок в рецепте старой формы заменяет срок L1 на «без срока» (ошибка в сторону хранения) — как в поправке 61.

## Дополнения поправки 73 (решение владельца после ревью Fable, 2026-11-28; задачи 1.5e, 1.5f, 1.5g, 1.5a)

Основание — `docs/reports/2026-11-28_journal-fable-review.md` (В1–В4, С1, С3, С5) и
решение владельца в `decisions.md` («на все да»). Номер 72 занят исправлениями 1.5.

### Диагностика (1.5e)

- `StorageFailure(RuntimeError)`: `StorageFailure(message: str, *, action: str, failure_cause: str, failure_code: str = "")`.
  `str()` — `message` как есть. `DocumentStore._failure(action, exc)` отдаёт его с прежним текстом
  `DocumentStore.<action>: отказ хранилища (<класс>)`; `failure_cause` — имя класса `getattr(exc, "orig", exc)`;
  `failure_code` — `sqlite_errorname` того же объекта. Закрытое хранилище: `failure_cause = "StoreClosed"`, `failure_code = ""`.
- Образцы: `failure_cause` — `^[A-Za-z_][A-Za-z0-9_]{0,63}$`; `failure_code` — `^[A-Z][A-Z0-9_]{0,63}$`. Не совпало — `""`.
- `describe_failure(exc) -> tuple[str, str]`, по порядку: (1) у `exc` строковые `failure_cause`/`failure_code` по образцам →
  они; (2) первый из `[exc, exc.orig, exc.__cause__, exc.__context__]` со строкой `sqlite_errorname` по образцу →
  (имя его класса, `sqlite_errorname`); (3) иначе `(type(exc).__name__, "")`. Текст исключения не читается никогда.
- Проба 2026-11-28 (Python 3.12.12, sqlite3 напрямую): запертый файл → `OperationalError`, `SQLITE_BUSY`; мусорный файл →
  `DatabaseError`, `SQLITE_NOTADB`. Затёртый на ходу заголовок не пробовался: код может быть `SQLITE_CORRUPT`.
- `last_error` = `None` или `{"op": "write"|"read"|"purge"|"policy", "cause": str, "code": str, "ts": float}` (`ts` —
  `time.time()` отказа). Место: `stats()["journals"][имя]["last_error"]` и `stats()["storages"][имя]["last_error"]`.
  Успех `last_error` не сбрасывает (это «последняя ошибка», а не «состояние»).
- Строка лога об отказе — когда пара `(cause, code)` отличается от пары прошлой строки этого журнала (у хранилища — своя
  пара). Форма: `журнал %r: <op> не удалась: <cause> <code>`. Ограничения частоты по времени нет: две чередующиеся причины
  дают строку на каждую смену (риск записан).
- `read` с отказом хранилища: `error.detail = f"{cause} {code}".strip()`.
- `stats()["journals"][имя]["purged"]` — сумма возвратов `storage.purge` этого журнала с начала жизни журнала.
- Фреймворк: `note_unwired_journal_write(count: int = 1) -> None` в `observability_wiring.py`, счётчик на процесс под
  замком. `document_plane_report(svc)["documents"]`: `"unwired_writes": int` — только когда больше 0; `"sink_error"` —
  только после отказа: `{"stage": "factory" | "shape", "class": str, "cause": str, "code": str, "ts": float}`; `class` — имя
  класса исключения (`stage="shape"` — `"NoAppend"`), `cause`/`code` — атрибуты `failure_cause`/`failure_code` по
  образцам, иначе `""`. Без отказа ключей нет: прежние сверки отчёта литералом не меняются.

### Предохранитель уборки (1.5f)

Ключи `documents.config` (умолчание библиотеки → значение `system.yaml`): `clock_skew_max_sec` 3600 → 3600;
`clock_gap_max_sec` 5 184 000 (60 сут) → 5 184 000; `ts_past_max_sec` `None` → 604 800; `ts_future_max_sec` `None` → 300.
`None` у любого ключа — правило выключено. Число не конечное, `bool`, < 0 → умолчание и строка лога.

- **П1, часы процесса.** При сборке `Journal` запоминает `(wall0, mono0) = (time.time(), time.monotonic())`. Такт с
  `now is None`: `skew = (time.time() - wall0) - (time.monotonic() - mono0)`; `skew > clock_skew_max_sec` → в этом такте
  `older_than_ts = None` у всех журналов; `keep_last` (потолок) действует. Отрицательный `skew` (часы назад) — не отказ.
- **П2, часы хранилища.** `ISweepClock` (runtime_checkable): `sweep_clock() -> float | None`, `raise_sweep_clock(ts: float,
  /) -> None` (хранится `max(старое, ts)`, одним `UPDATE`; `journal_meta`, ключ `sweep_clock`). Такт с `now is None`, общее
  хранилище с `ISweepClock`: `c = sweep_clock()`; `c is None` → принять; `now - c > clock_gap_max_sec` → у журналов этого
  хранилища `older_than_ts = None`; `sweep_clock()` бросил → так же. Принятый такт и П1 не отказал → после уборки
  хранилища `raise_sweep_clock(now)`. Хранилище без `ISweepClock` — только П1; `stats()["storages"][имя]["sweep_clock"]` — `None`.
- **Явный `now`.** `purge_expired(now=X)` — часы вызывающего: П1 и П2 не проверяются, `sweep_clock` не меняется.
- **П3, политика своей ревизии.** Ревизия сборки — `config_rev`, отданная фабрикой при сборке; хранится отдельно и не
  меняется после сборки. `policy()["rev"] ==` ревизии сборки → срок и потолок из политики (как в 1.5). Иначе на журнал:
  `retention = None`, если `None` хоть у одного из (политика, свой паспорт сборки), иначе больший; `cap_rows` — так же.
  Журнала нет в политике — не удаляется (как в 1.5). `stats()["storages"][имя]["policy_current"]: bool`.
- **П4, время писателя.** Число `ts` вне `[time.time() - ts_past_max_sec, time.time() + ts_future_max_sec]` → в конверт
  `ts = time.time()`, в `data["_ts_writer"]` — исходное `float`, `ts_replaced` +1 (не `bad_field_values`).
- **Счётчики** (`STATS_KEYS`): `purge_clock_refused` — +1 на хранилище за такт, где срок не применён по П1 или П2;
  `sweep_policy_mismatch` — +1 на хранилище за такт по П3; `ts_replaced`. Строка лога — при входе хранилища в отказ (с
  причиной `clock_skew` или `clock_gap` и числом целых суток) и при выходе из него; одна на переход.

| Случай | Что происходит |
|---|---|
| ПК выключен 3 недели | новый процесс: П1 молчит; П2: 21 сут ≤ 60 → удаление по сроку законно |
| выключен дольше 60 сут | П2 отказ, потолок действует, строка и счётчик; снять — поднять `clock_gap_max_sec` в `system.yaml` и перезапуск |
| часы +400 сут на ходу | живые процессы — П1 отказ; запущенные после скачка — П2 отказ; по сроку не удалено ничего |
| часы +20 сут на ходу | живые — П1 отказ; процесс, запущенный после скачка, проходит П2 и удаляет записи, которым до срока оставалось ≤ 20 сут. Ущерб не больше скачка; журнал не стёрт |
| часы назад | удаляется меньше; `sweep_clock` не убывает |
| срок укоротили намеренно | П1 и П2 ограничивают часы, не срез: применяется с первой уборки |
| публикация не удалась (замок, нет доступа, `.inf`) | П3: в хранилище чужая ревизия → удаляется только просроченное и по политике, и по своему паспорту; удлинение рецепта соблюдено; укорочение ждёт успешной публикации |
| процесс пережил смену топологии | П3: не удаляет больше, чем велит любой из двух; укорочение делают пересобранные процессы |
| сон или гибернация ПК | `GetTickCount64` (часы `monotonic` в Windows): идёт ли во сне — не проверено. Если нет — П1 отказ до перезапуска процесса, в безопасную сторону |
| первый такт на файле без `sweep_clock` | принят без проверки П2 (защиты нет только на этом такте) |
| `ts` писателя 0 или в далёком будущем | П4 (включено в приложении): `ts` = сейчас, исходное в `data._ts_writer` |

Отвергнуто: «такт не удаляет больше доли журнала» — ломает намеренное укорочение (10 лет → 1 год = 90 %) и законную уборку
30-суточного журнала после трёх недель простоя (около 70 %); «часы далеко от последней записи» — ломает долгий простой, а
`ts` писателя бывает мусором. Правило не привязано к пульсу: хозяин уборки (шаг 5, после 1.6) зовёт тот же `purge_expired`.

### Имена и память (1.5g)

- `undeclared`: `"reject"` | `"default"`; нет ключа — `"default"` (как до 1.5g); иное — `"reject"` и строка лога с именем
  типа. В `system.yaml` — `"reject"`. В `reject` имя без паспорта: `record` → 0, `append` → `False`, элемент пачки
  пропущен; `undeclared_rejected` +1 (`STATS_KEYS`); состояние не создаётся; строка лога на имя — для первых 32 имён.
- Прежние тесты, которые пишут в необъявленное имя (проба 2026-11-28 по `Services/journal/tests`, `test_journal_storage_*`,
  `backend_ctl/tests/test_journal_tools*`, `test_journal_admin_commands`, `test_journal_seam`): `test_collapse.py::
  test_admit_outcome_and_unlisted_never_collapsed`, `test_command_coverage.py::test_real_journal_record_refuses_undeclared_and_protected`,
  `test_envelope_sql_values.py::test_surrogate_in_journal_name_keeps_the_batch`, `test_journal_contract.py::test_unknown_journal_written_and_readable`,
  `test_journal_hazards.py::test_catalog_keys_are_plain_str`, `::test_journals_snapshot_against_concurrent_new_name`,
  `test_journal_service.py::test_status_closed`, `::test_status_writing`, `test_passport_contract.py::test_journals_declared_and_seen`.
  При умолчании `default` их контракт не меняется. Умолчание `reject` в библиотеке — каждому строка `undeclared: default`
  в конфиге, а `test_unknown_journal_written_and_readable` становится тестом режима `default` (отдельная задача: 7 файлов).
- `memory_storage.make(config)`: `max_rows_per_journal` — нет ключа 100 000, `None` — без потолка; на журнал;
  вытеснение по `pos` тем же путём, что `purge(keep_last=…)`; `MemoryStorage.evicted(journal) -> int`.

### Защита (1.5a; меняет форму из поправки 66)

- `protected_floor: {журнал: {"retention_sec", "cap_rows", "storage", "delivery", "enabled", "collapse_events",
  "collapse_sec", "exclude_ops"}}` — значения паспорта L1 после разбора по полю; `enabled` — всегда `true`.
- Рецепт у защищённого журнала не меняет `storage`, `delivery`, `collapse_events`, `collapse_sec`, `exclude_ops`: остаётся
  L1, строка `{"journal", "field", "layer": "recipe", "kind": "invalid"}`. У незащищённого — меняет, как раньше.
- Только L1: `allow_protected_lowering`, `protected_floor`, `commands_floor`, `clock_skew_max_sec`, `clock_gap_max_sec`,
  `ts_past_max_sec`, `ts_future_max_sec`, `undeclared`. Из рецепта → `{"journal": "", "field": <ключ>, "layer": "recipe",
  "kind": "invalid"}`.
- Сборка журнала: паспорт каждого имени из `protected_floor` сверяется с полом по всем полям пола; отличие → значение пола,
  строка со слоем `"process"` и видом по таблице поправки 66 (`lower`, `disable`, `unprotect`, иначе `invalid`),
  `policy_rejected` +1. Имя из `protected_floor` защищено, что бы ни говорил паспорт: `protected: false` → `true`, вид
  `unprotect`. Понижение срока и потолка разрешает только `allow_protected_lowering` конфига сборки.

### Живая приёмка 1.5c (заменяет абзац ACCEPTANCE задачи; идёт после слияния 1.5e)

Сим, временная папка базы, запуск через `run.py` (`BackendHarness` зовёт `build()` напрямую — политики там нет). До первого
живого запуска на настоящем `data/` — копия `data/documents.db` (миграция только добавляет; первая уборка — по политике).
1. `introspect.observability` у `ProcessManager` и у процесса топологии: одинаковые `storages.path` и `policy_rev`;
   `journal.process` равен имени своего процесса.
2. Строка отчёта: как конфиг доходит до PM и GUI (путь:строка).
3. У обоих `storages.<main|hot>.policy_rev == config_rev`. Не равны — путь:строка, где конфиг процесса расходится с
   `resolved` (вход П3 задачи 1.5f; не блок).
4. Через 60 с работы у каждого процесса `unknown_journal_writes` — число; больше 0 — имена с `declared: False` из
   `journals()` в отчёт (вход 1.5g: их надо объявить до `undeclared: reject`).
5. Чужой `BEGIN IMMEDIATE` на `documents.db` 8 с (дольше `busy_timeout_sec` 5 с), за это время хотя бы один вердикт: через MCP
   `journal op=journals` и `introspect.observability` у пишущего процесса `journals.verdict.last_error` — `cause ==
   "OperationalError"`, `code == "SQLITE_BUSY"`; в логе процесса одна строка с этой причиной; после снятия замка новых нет.
6. Второй запуск с мусорным `documents.db` во временной папке: `documents.sink_error` — `stage == "factory"`, `code ==
   "SQLITE_NOTADB"`; после попытки записи вердикта `unwired_writes > 0`; старт процесса не упал.

### Ограничения 1.0 (дополнение)

- Смена секции `documents` на ходу (`config.reload`, L3, спутник после старта) журнал не меняет: `reconfigure` — заглушка
  до 1.5d, шов — 1.5b; обе задачи после 1.0.
- Спутник, переписавший сам `protected_floor`, защиту при сборке обходит; закрывает 1.5b (сток из слоя app), после 1.0.

## Дополнения поправки 74 (стадия 0 задач 1.5e и 1.5f, обе CHANGES REQUESTED; решения лида; уточняет и местами заменяет «Дополнения поправки 73»)

Основание — отчёты стадии 0 (агенты `a174937a159248c6e`, `ab9718e284992117c`) и решения лида 2026-11-28. Где пункт говорит
«заменяет», действует он, а не текст поправки 73.

### Диагностика (1.5e)

- Счётчика фреймворка `unwired_writes` нет (заменяет пункт «Фреймворк: `note_unwired_journal_write`…» поправки 73; лид).
  Потери записи без плоскости — `documents.without_sink` (`plugins/base.py:392-400`); `NullJournal` не меняется.
- `sink_error` в отчёте плоскости остаётся (форма 73, ключ только после отказа). Пока `sink_error` есть, строка
  `note_document_without_sink` говорит «плоскость не собрана (<class> <cause> <code>)» вместо «плоскость не объявлена».
- Пути записи в журнал, который не собран (проверено чтением кода, HEAD `bd2fd9ec0`): (1) `write_document` плагина →
  `note_document_without_sink`, счётчик `without_sink`; (2) команды `journal.*` → отказ `journal_not_wired`
  (`builtin_commands.py:759-763, 798-801`); (3) `journal_of`/`current_journal` → `NullJournal`, возврат 0/`False`; вне
  `Services/journal` их не зовёт никто; (4) аудит наблюдаемости: `layers.audit.sink` ставится только у собранного стока
  (`observability_wiring.py:1376`), без него запись остаётся в кольце аудита и строках лога, в `without_sink` не считается
  (внутренние счётчики модуля аудита не проверялись); (5) отказы команд: наблюдатель подписывается только у собранного
  стока (`observability_wiring.py:1364-1366`), без него отказ не пишется и не считается.
- Пути (4) и (5), решение лида: только когда плоскость объявлена, но не собрана (`sink_error` есть), каждая запись аудита,
  которая ушла бы в сток, и каждый отказ команды, который получил бы наблюдатель, дают +1 `documents.without_sink` через
  `note_document_without_sink` (род `audit` или `command_refused`; источник — `source` аудита или имя команды). Механизм —
  в той же ветке отказа `wire_document_sink`: `layers.audit.sink` = счётная функция (возвращает `None`, поэтому запись
  аудита не получает `document_failed`) и счётный наблюдатель `add_observer(_COMMAND_OBSERVER_NAME, …)`, считающий только
  фазу `refused` (`command_manager.py:697`: `received`/`finished` идут лишь в режиме `full`). Исключение счёта ловится
  внутри: аудит и ответ команды не меняются. Плоскость собрана или не объявлена — ни функции, ни наблюдателя, работы нет.
  Новых счётчиков и ключей нет.
- `op` — `write`, `read`, `purge`, `policy`, `open`. В строке лога слово: `write` → «запись», `read` → «чтение», `purge` →
  «уборка», `policy` → «политика», `open` → «открытие». Форма: `журнал %r: <слово> не удалась: <cause> <code>`; у хранилища —
  `хранилище журнала %r: <слово> не удалась: <cause> <code>` (заменяет форму 73).
- Когда строка пишется (заменяет «Строка лога об отказе» 73): ключ строки — `(op, cause, code)`. Строка — если ключ отличен
  от ключа прошлой строки этого журнала (у хранилища — своего), или ключ тот же и с прошлой строки прошло не меньше 3600 с по
  `time.monotonic()`. Сравнение и отметка — под `_stats_lock`. На пути успеха никакой работы.
- `_note_failure` строку не печатает: возвращает её или `None`; печатает зовущий вне замков (в `_store` — через `deferred`,
  `journal.py:698-699, 937-939`). `describe_failure` и `_note_failure` не бросают (атрибуты чужого исключения — в `try`).
  Счётчики потерь (`lost_sink` и др.) растут до диагностики.
- Короткий возврат `write_batch` без исключения → `last_error` `{op: "write", cause: "ShortWrite", code: ""}`, строка по
  общему правилу (заменяет «записано N из M» `journal.py:597-598`). `_require_port` в `store.py:343-347` бросает
  `StorageFailure` с `failure_cause = "NoPort"`.
- Последняя ошибка хранилища — в `stats()["storage_errors"][имя]` (`last_error` или `None`, по ключу на каждое хранилище
  конфига; новый ключ `STATS_KEYS`), а не в `stats()["storages"][имя]` (заменяет 73): форму `storages.<имя>` в 1.5e не
  трогать. Причина — предел FILES; `storages.<имя>` меняет 1.5f.
- `policy`: `op="policy"` ставит только такт уборки (`_sweep_policy`); `_policy_rev` в `stats()` `last_error` не пишет. Строка
  `хранилище журнала %r: политика не удалась: <cause> <code>` заменяет `_warn_policy_once` для отказа `policy()`.
- Несобранное не-default хранилище: `make_journal_sink` отдаёт `Journal` ошибки сборки хранилищ; `storage_errors.<имя> =
  {op: "open", cause, code, ts}`; `read` журнала на нём — `error.detail = "<cause> <code>"` вместо «хранилище журнала не
  поднялось» (в тестах этот текст не сверяется: `grep` по `Services/journal/tests`, `backend_ctl/tests`, `process_module/tests` — 0).
- `publish_policy`: `failed[имя] = f"{cause} {code}".strip()` из `describe_failure` (было имя класса, `policy.py:187, 197`). То же —
  строки лога `journal.py:1052` (чтение) и `:1278` (закрытие хранилища).
- Литералы тестов: стенд — `_WiringSvc` (`process_module/tests/test_journal_seam.py:40`); конфиг —
  `{"factory": "Services.journal.wiring:make_journal_sink", "config": {"default_storage": "main", "storages": {"main":
  {"factory": "Services.documents.wiring:make_journal_storage", "config": {"db_path": <файл>}}}, "journals": {"verdict":
  {"delivery": "sync"}}}}`. Мусорный файл: фабрика бросает `sqlalchemy` `DatabaseError`, `orig.sqlite_errorname ==
  "SQLITE_NOTADB"` (проба стадии 0); `sink_error.class == "DatabaseError"`. Затёртый на ходу заголовок → `detail ==
  "DatabaseError SQLITE_NOTADB"` (проба стадии 0).

### Живая приёмка 1.5c — пункты 5 и 6 (заменяют пункты 5 и 6 поправки 73)

5. Чужой `BEGIN IMMEDIATE` на `documents.db` 8 с, за это время хотя бы один вердикт: MCP `journal op=stats` →
   `documents.journal.journals.verdict.last_error` — `cause == "OperationalError"`, `code == "SQLITE_BUSY"`; в логе процесса
   одна строка «запись не удалась» с этой причиной; после снятия замка новых строк нет.
6. Второй запуск с мусорным `documents.db`: `documents.sink_error` — `stage == "factory"`, `code == "SQLITE_NOTADB"`; после
   записи вердикта `documents.without_sink > 0`, строка без стока говорит «плоскость не собрана»; старт процесса не упал.

### Предохранитель уборки (1.5f)

- **Один отсчёт на такт.** `moment = time.time()` один раз; П1, П2, срез, П3 и `raise_sweep_clock` берут его. Часы журнал
  зовёт только через атрибут модуля `time` (`journal.time.time`, `.monotonic`, `.sleep`); тест подменяет этот атрибут объектом,
  а не `time.time` всего процесса (урок `feedback_global_clock_patch_flake`).
- **П1** (уточняет 73). База `(wall0, mono0)` ставится при сборке и **переустанавливается каждым принятым тактом** в
  `(moment, monotonic())`. Отказ П1 у процесса, у которого уже был принятый такт: `raise_sweep_clock(wall0 + (monotonic() -
  mono0))` — без текущих стенных часов и без прибавки к значению из файла.
- **П2** (уточняет 73). `c = sweep_clock()`. Отказ, если `moment - c > clock_gap_max_sec` (`clock_gap`) или `c - moment >
  clock_skew_max_sec` (`clock_behind`; ключ не меняется); `sweep_clock()` бросил → отказ `clock_unreadable` (без числа суток).
  Отказ `raise_sweep_clock` ловится на своём хранилище: соседние убираются.
- **Снятие отказа П2** (заменяет «поднять `clock_gap_max_sec`» 73): ключ L1 `clock_accept_until` (epoch-с, умолчание `None`).
  `moment <= clock_accept_until` → отказ П2 не действует, после уборки `reset_sweep_clock(moment)` (и вниз). Ключ разовый:
  после указанного времени не действует сам. `clock_gap_max_sec` для снятия не меняют. Перезапуск нужен (конфиг сборки).
- **Порт** `ISweepClock`: `sweep_clock() -> float | None`; `raise_sweep_clock(ts: float, /) -> None`; `reset_sweep_clock(ts:
  float, /) -> None`. SQL `raise`: `INSERT INTO "journal_meta" ("key", "value") VALUES ('sweep_clock', :v) ON CONFLICT ("key") DO
  UPDATE SET "value" = excluded."value" WHERE CAST("value" AS REAL) < CAST(excluded."value" AS REAL)` (одно `UPDATE … MAX` не
  работает: без строки меняет 0 строк, `'100.0'` как TEXT больше REAL — проба стадии 0). `sweep_clock()` отдаёт `float`.
- **Шаг схемы** `DocumentStore` (до первых записей новым кодом): ключа `sweep_clock` нет, строки есть → `sweep_clock` = `ts`
  строки с наибольшим `pos`, если он конечен и больше 0; иначе ключ не ставится.
- **П5, часы позади.** При сборке `c0` = наибольший `sweep_clock()` общих хранилищ с `ISweepClock` (нет — `None`). Запись:
  `now_w = time.time()`; `c0` есть и `now_w < c0 - clock_skew_max_sec` → `now_w = c0`. Время записи по умолчанию — `now_w`; окно
  П4 считается от `now_w`. Заменённое значение (`ts` писателя, иначе показание часов) → `data["_ts_writer"]`, `ts_replaced` +1.
  `verify` получает `ts` до замены. П5 не действует при `sweep_clock` `None`.
- **Что с записями, пока часы позади (П5 + П4 + сброс вниз).** (а) Батарейка, часы 2000 года: записи получают `ts = c0`
  (одно значение на жизнь журнала; порядок держит `pos`); удаляются через срок после `c0`, то есть раньше срока от настоящего
  времени записи не больше чем на длину периода «позади»; настоящее время записи — в `_ts_writer`. Без П5 после исправления
  часов они удалялись бы все (проба стадии 0: 100 из 100). (б) Писатель с верными часами при часах ПК позади: его `ts`
  больше `now_w + ts_future_max_sec` → заменён на `c0`, исходное в `_ts_writer`. (в) `sweep_clock` отравлен прошлым скачком
  вперёд (`c0` в будущем, часы верны): П5 ставит записям `ts = c0` — они хранятся дольше срока (безопасная сторона), время в
  окне неверно до `reset_sweep_clock` через `clock_accept_until` и перезапуска. Отличить (а) от (в) без внешнего времени нельзя.
- **П3** (уточняет 73): пустая ревизия (сборки или политики) своей не считается — П3 действует; П3 действует и при явном
  `now`. Счётчик `sweep_policy_mismatch` +1 на хранилище за каждый вызов с П3, в том числе с `journal=`.
- **Вызов с `journal=`** (решение менеджера): П1 и П2 проверяются, но `sweep_clock` не поднимается и база П1 не
  переустанавливается. Причина: это частичный ручной такт (`last_sweep_ts` он тоже не меняет); подъём общих часов от ручной
  команды дал бы ей узаконить скачок часов, а уборке соседних журналов он не нужен.
- **Строка отказа** — при входе в отказ и затем не чаще раза в сутки по `time.monotonic()` на хранилище; при выходе — одна.
  `stats()["storages"][имя]`: `{"path", "policy_rev", "sweep_clock": float | None, "policy_current": bool, "purge_refused":
  "clock_skew" | "clock_gap" | "clock_behind" | "clock_unreadable" | None}`.

| Случай (дополняет таблицу 73) | Что происходит |
|---|---|
| часы позади (батарейка) | П2 `clock_behind`: по сроку не удаляется; П5: новые записи с `ts = c0` |
| первый такт на файле без ключа | ключ уже поставлен шагом схемы по строке с наибольшим `pos`; без строк — такт принят |
| часы поправили на 2 ч, линия работает 61 сут | принятый такт переустановил базу; в отказе П1 `sweep_clock` идёт по монотонным часам — после перезапуска П2 разрыва нет |
| 61 сут простоя | отказ П2; снять — `clock_accept_until` в `system.yaml` и перезапуск |

### Защита (1.5a)

- Список «только L1» поправки 73 дополняется ключом `clock_accept_until` (девять ключей).

## Дополнения поправки 75 (стадия 0 задачи 1.5e, круг 2; замены рецензента приняты лидом; уточняет «Дополнения поправки 74»)

### Диагностика (1.5e)

- Обе ветки отказа `wire_document_sink` (`stage "factory"` и `stage "shape"`: сток без `append`, `class "NoAppend"`) ставят
  `sink_error`, счётный `layers.audit.sink` и счётный наблюдатель.
- Счётные функции берут `note_document_without_sink` из модуля `observability_wiring` при каждом вызове (тест подменяет это
  имя бросающей функцией). Перехват нужен внутри счётной функции: аудит (`observability_audit.py:355-359`) и
  `CommandManager._notify` ловят отказ сами, поэтому наблюдаемый признак — отсутствие `document_failed` и `document_error`
  в записи аудита и отсутствие строки `Command observer 'documents' failed`.
- На один отказ не больше одной строки лога. Есть `state` → строка журнала по ключу журнала. `state` нет (`policy`, `open`) →
  строка хранилища по ключу хранилища. Для `open` она заменяет «хранилище журнала %r не поднялось (…)» (`wiring.py:87`);
  строка журнала при сборке (`journal.py:441`) остаётся.
- Слова строки: для `read` и `open` — «… не удалось» («чтение не удалось», «открытие не удалось»), для остальных — «не удалась».
- Часы строки лога — через атрибут модуля: `Services.journal.journal.time.monotonic`; тест подменяет `journal.time` объектом
  с `time`, `monotonic`, `sleep`.
- `test_retention_policy.py:352`: `failed["b_garbage"] == "DatabaseError SQLITE_NOTADB"` (было `isidentifier()`; новое значение
  из двух слов его не проходит).

## Дополнения поправки 76 (2.1; догадки слепого тестера приняты лидом)

- Таблица панели — `QTableView` с `objectName` `journal_table_<name>`; строка состояния — `QLabel` `journal_status_<name>` с
  тем же текстом, что `status_text()`; при `""` метка пуста или скрыта.
- Тексты кнопок: `btn_refresh` — «Обновить», `btn_next` — «Дальше».
- Конструктор панели и `ObservabilityTabs` не зовёт у журнала ничего: ни `read`, ни `passport`, ни `journals`.
- Ячейка `ts` без числового значения → `""`; `repeats` у записи без этого поля или с `None` → `"1"`.

## Дополнения поправки 77 (1.6; ревью скрипта; уточняет «Дополнения поправки 69»)

- Прогон плеча негоден → цели вердикта этого плеча не печатаются как PASS: строка `НЕ СУДИТСЯ: годных N из M`.
- Серия негодна (разброс p99 `quiet` больше 10 мс) → вывода «защищает / не доказан» нет. Разброс считается по всем годным
  прогонам `quiet`, и A, и B, без требования пары.
- «Отдельный файл защищает» — доказано только если: наименьший по повторам p99 вердикта `same-file` больше наибольшего p99
  `load`, разность p99 пулов больше шума A/A и годных повторов обоих плеч не меньше двух. Печатаются оба диапазона.
- `storm`: цель `record` p99 проверяется отдельно для сценариев (а) и (б).
- Ноль годных прогонов плеча не отменяет строк потерь и сверки: они печатаются по тем прогонам, что были.
- Для Р73: `purge-lock` показывает только замок короче `busy_timeout`; замок длиннее этим замером не проверен.

## Дополнения поправки 78 (1.5f: часы возраста хранилища; заменяет П1, П2, П5, clock_accept_until и sweep_clock поправок 73 и 74; П3 в силе)

Основание — эскалация teamlead после двух кругов CHANGES REQUESTED стадии 0 (2026-11-29), решение лида. Заменяет в «Дополнениях
поправки 73» и «74», частях «Предохранитель уборки (1.5f)»: П1, П2, П5, «Явный `now`», «Снятие отказа П2», порт
`ISweepClock`, ключ `sweep_clock` и его шаг схемы, «Строку отказа», обе таблицы случаев, `stats()["storages"]` и ключи
`STATS_KEYS` `purge_clock_refused`, `ts_replaced`. П3 (73 и уточнение 74) — в силе без изменений. П4 — в задаче 1.5g (ниже).
Ключи `clock_skew_max_sec`, `clock_accept_until`, `sweep_clock`, поле `data["_ts_writer"]` и счётчик `ts_replaced` отменены.

Проба эскалации: исполняемая модель 17 случаев, оба набора правил (`model.py` и `design.md` агента в его scratchpad, отчёт
лиду 2026-11-29). Прежний текст удалял записи раньше срока в 7 случаях (до 715 из 972), новый — только в случае 2b ниже.

### Инвариант

1. **Возраст записи доказывается порядком, а не её `ts`.** Запись общего хранилища удаляется по сроку, только если
   контрольная точка этого хранилища `(age_k, pos_k)` говорит «все записи с `pos ≤ pos_k` уже были в файле, когда часы
   возраста показывали `age_k`», и `age_now − age_k ≥ срок`. `ts` записи для удаления по сроку не читается.
2. **Часы возраста не бегут быстрее доказанного времени.** Они растут только на время, подтверждённое монотонными часами
   ПК: без перезагрузки — на меньшее из (монотонные, стенные); через перезагрузку — на показание стенных часов, если оно от
   0 до `clock_gap_max_sec`. Иное время не засчитывается (0).

Следствие: ошибка часов ПК в любую сторону меняет только то, насколько позже удаляется запись. Раньше срока — в одном
случае: скачок стенных часов вперёд до `clock_gap_max_sec` ровно при перезагрузке ПК («Ограничения 1.0» ниже).

### Хранимое состояние, ключ, порт

- Таблица `journal_age` в файле общего хранилища: `("age" REAL PRIMARY KEY, "pos" INTEGER NOT NULL, "wall" REAL NOT NULL,
  "mono" REAL)`. Строка — контрольная точка. Строка с наибольшим `age` — состояние часов: `age` — часы возраста (с), `wall`,
  `mono` — `time.time()`, `time.monotonic()` процесса, поднявшего их последним; `mono` — `NULL` у точек посева. Только
  добавляется; `journal_meta` не меняется.
- Ключ конфига (только L1): `clock_gap_max_sec`, умолчание 5 184 000 (60 сут). Не число, `bool`, не конечное, < 0, `None` →
  умолчание и строка лога. Порог строки лога о расхождении — постоянная 3600 с, не ключ.
- Порт `IAgeClock` (runtime_checkable, `Services/journal/interfaces.py`; реализация — `DocumentStore`):
  - `age_clock() -> dict | None` — `{"age": float, "wall": float, "mono": float | None}` верхней точки; точек нет → `None`.
  - `advance_age_clock(age: float, wall: float, mono: float, /) -> float` — одна транзакция, первый оператор изменяющий:
    `top = max(age, верхний age)`; точка `(top, счётчик pos из journal_meta, wall, mono)`; точка с этим `age` есть → у неё
    заменяются `pos`, `wall`, `mono`. Точки с `age < top − 604 800` прореживаются до одной на сутки
    `CAST(age / 86400 AS INTEGER)` (остаётся наибольшая). Возврат — `top`.
  - `purge_aged(journal: str, *, before_age: float | None, keep_last: int | None) -> int` — `upto = MAX(pos)` точек с
    `age ≤ before_age`; удаляется `kind = journal AND pos ≤ upto` (`upto` нет или `before_age is None` — по сроку ничего),
    затем потолок `keep_last`, как в `purge`; отметка `purged:<журнал>` — как в `purge`.
- Шаг схемы `DocumentStore`, после нумерации `pos`: таблицы нет → создать. Таблица пуста и есть строки с `pos > 0` →
  посев одним оператором `INSERT … SELECT … WHERE NOT EXISTS (SELECT 1 FROM journal_age)`: бегущий максимум `ts` по `pos`
  (только конечные `ts > 0`), одна точка на сутки бегущего максимума — `(наибольший бегущий максимум, наибольший pos, wall =
  age, mono = NULL)`.

### Правило такта

`purge_expired()` без `now`: один отсчёт `w = time.time()`, `m = time.monotonic()` через атрибут модуля `time`
(`Services.journal.journal.time`). Для каждого общего хранилища с `IAgeClock`:

```
s = age_clock()            # бросил → по сроку не удаляется, keep_last действует, storage_errors.<имя>.op = "purge"
s is None  → age_now = w
иначе      → e_w = w − s.wall
             x = e_w                    если s.mono is None или m < s.mono   (ПК перезагружен)
                 min(m − s.mono, e_w)   иначе                                (та же загрузка)
             delta = x, если 0 ≤ x ≤ clock_gap_max_sec, иначе 0;  age_now = s.age + delta
журнал хранилища: срок r по П3 → purge_aged(имя, before_age = age_now − r, keep_last = потолок)
journal is None → advance_age_clock(age_now, w, m)   (бросил → строка лога, соседние хранилища убираются)
|e_w − delta| > 3600 → строка лога и clock_uncounted +1
```

- База процесса не нужна: состояние — в файле, монотонные часы общие для процессов ПК (проба 2026-11-29: Python 3.12.12,
  `time.get_clock_info("monotonic").implementation == "GetTickCount64()"`, показание дочернего процесса внутри окна родителя).
- Хранилища без `IAgeClock` (память, прочие): `older_than_ts = min(w, wall0 + (m − mono0)) − r`; `(wall0, mono0)` ставится
  при сборке `Journal` и не меняется.
- Явный `now` (`purge_expired(now=X)`): часы вызывающего — `purge(older_than_ts = X − r)` по `ts` у всех хранилищ;
  `age_clock` не читается, `advance_age_clock` не зовётся; П3 действует.
- `journal=`: то же вычисление и удаление; `advance_age_clock` не зовётся (не полный такт, `last_sweep_ts` тоже не меняется).
- `stats()["storages"][имя]` — пять ключей: `path`, `policy_rev`, `policy_current: bool`, `age: float | None` (верх после
  последнего полного такта процесса), `age_lag_sec: float | None` (`w − age` того такта). `STATS_KEYS` += `clock_uncounted`,
  `sweep_policy_mismatch`.
- Строка лога: `хранилище журнала %r: часы ПК разошлись с часами возраста на %+.1f сут — не засчитано`. Одна на событие:
  следующий такт считает от нового `wall`.

| Случай | Что происходит |
|---|---|
| скачок вперёд на ходу; процесс перезапущен в той же загрузке | засчитано меньшее (монотонные); удалено не раньше срока |
| часы позади при загрузке, затем исправлены (NTP) | разрыв отрицателен → 0; дальше — монотонные; удаление по `pos` |
| часы назад на ходу, затем исправлены | `ts` записей неверен, удаление по `pos` их не старит |
| простой ≤ 60 сут | засчитан; просроченное удаляется первым тактом |
| простой > 60 сут | не засчитан; записи живут дольше на длину простоя; оператор не нужен |
| срок укоротили намеренно | применяется с первого такта (точки уже есть) |
| `ts` писателя 0 или далеко от часов | на удаление из общего хранилища не влияет |

### Что делает оператор

Обязательных действий нет. `stats()["storages"][имя]["age_lag_sec"]`: большое положительное — время ПК не засчитано
(скачок вперёд, простой дольше 60 сут, сон); записи живут дольше. Отрицательное — часы ПК позади часов возраста
(батарейка): поставить верное время ПК; записи в безопасности и до этого.

### Ограничения 1.0 (дополнение 78)

- Скачок стенных часов вперёд до `clock_gap_max_sec` ровно при перезагрузке ПК (часы BIOS) засчитывается как простой:
  удаляются записи, которым до срока оставалось не больше скачка (модель: 587 из 1080 при сроке 30 сут). Без внешнего
  времени это не отличить от честного простоя; при сроках `system.yaml` (1 год, 10 лет) — до 16 % и до 1,6 % журнала.
- Сон, гибернация, быстрый запуск Windows: идёт ли в них `GetTickCount64`, не проверено. Стоит — время сна не засчитано
  (записи живут дольше); идёт — засчитано. Если Windows двигает его при выходе по неверным часам BIOS — ущерб как в первом
  пункте. Проба на ПК линии: `time.monotonic()` до и после выключения с быстрым запуском.
- Общие монотонные часы проверены только на Python 3.12 / Windows 10; Python 3.13 на Windows берёт `QueryPerformanceCounter`
  — перепроверить при переходе; Linux не проверялся. Файл хранилища с другого ПК (сетевой диск) — правило держится только на
  стенных часах и пределе 60 сут за шаг.
- Предел 60 сут — на каждый шаг, и в той же загрузке: полного такта хранилища не было дольше (файл недоступен) — это время не
  засчитано. Прошлая загрузка короче пути до первого такта новой — перезагрузка не видна, простой не засчитан.
- Разовой команды «засчитать простой дольше предела» в 1.0 нет (решение лида 2026-11-29).
- Записи, написанные при неверных часах, хранят неверный `ts`: чтение по окну времени их не находит; на удаление не влияет.
- Хранилище в памяти: после периода «часы позади» и исправления его записи удаляются раньше на длину периода.
- Посев один раз доверяет старым `ts` (как код до 1.5f): записи, написанные до 1.5f при часах позади, могут уйти раньше на
  длину того периода. Удаление позже срока до 1 такта, у записей старше 7 сут — до 1 сут (прореживание).

### П4 — в задаче 1.5g

Форма 73 без П5: число `ts` писателя вне `[time.time() − ts_past_max_sec, time.time() + ts_future_max_sec]` → в конверт
`ts = time.time()`, `bad_field_values` +1 (как у `ts` не числа, `journal.py:1029-1031`); исходное значение не хранится.
Умолчание обоих ключей `None` — правило выключено; негодное значение → умолчание и одна строка лога; `system.yaml` — 604 800
и 300 (1.5g п. 4). `verify` получает `ts` до замены.

### Защита (1.5a)

Список «только L1» (заменяет списки 73 и 74): `allow_protected_lowering`, `protected_floor`, `commands_floor`,
`clock_gap_max_sec`, `ts_past_max_sec`, `ts_future_max_sec`, `undeclared` — семь ключей.

### Литералы REDS 1.5f

Общая установка: `make_journal_sink`, общее SQL-хранилище во временном файле, `verdict` срок 2 592 000 с (30 сут), политика
`publish_policy(resolve_journal_config(...))` из того же конфига; часы — объект `Clock` (поля `wall`, `mono`, методы `time()`,
`monotonic()`, `sleep()`) вместо `Services.journal.journal.time`; «такт» = `purge_expired()`; «+N» — `wall` и `mono` вместе.

1. `test_forward_jump_while_running_keeps_rows` — такт; 8 записей; такт; +15 сут; такт; `wall` +20 сут, `mono` +3600; такт →
   `0`, записей 8, `stats()["clock_uncounted"] == 1`, `age_lag_sec == 1 728 000.0` (± 1), одна строка «не засчитано». Затем
   +16 сут; такт → `8`. Плечо 2 — журнал в памяти в том же процессе: после скачка удалено `0`.
2. `test_new_process_same_boot_after_jump` — первый журнал: такт, 8 записей, такт, +15 сут, такт, `close()`; `wall` +20 сут,
   `mono` +600; второй журнал, такт → `0`; `age` второго минус `age` первого `== 600.0` (± 0,1).
3. `test_reboot_gap_counted_up_to_limit` — 8 записей возраста 15 сут, `close()`; `mono = 60.0`, `wall` +21 сут; новый журнал,
   такт → `8`. Плечо 2, новый файл, `cap_rows: 5`, 8 записей возраста 15 сут: `mono = 60.0`, `wall` +61 сут → удалено `3`
   (только потолок), `age` не изменился, `clock_uncounted == 1`.
4. `test_clock_behind_then_fixed_never_ages_rows` — журнал при `mono = 1 000 000.0`, такт, `close()`; `mono = 60.0`, `wall =
   946 684 800.0`; новый журнал; 5 записей; через 180 с `wall` верное; такты каждый час 2 ч → `0`; +29 сут → `0`; +2 сут → `5`.
5. `test_writer_ts_not_used_for_age` — такт; `append` с `ts` `0.0`, сейчас − 400 сут, сейчас + 400 сут; такт → `0`; +31 сут;
   такт → `3`.
6. `test_explicit_now_and_narrowed_call_leave_age_clock` — такт; 4 записи; `purge_expired(now = сейчас + 400 сут)` → `4`;
   `age_clock()` до и после равны (dict целиком). +3600; `purge_expired(journal="verdict")` — `age_clock()` до и после
   равны; такт — `age` вырос на `3600.0`.
7. `test_deliberate_shortening_applies_first_sweep` — начальное `wall = 1 795 046 400.0`; срок 1 год; 60 раз: запись, такт,
   +1 сут; публикация 30 сут (новая ревизия), журнал пересобран из того же `resolve`; +3600; такт → `31`; остаются 29 новых.
8. `test_stale_policy_keeps_lengthened_retention` — сборка `audit` 2 года, в файле политика другой ревизии 1 год; запись,
   затем 11 раз +50 сут и такт: запись на месте, `sweep_policy_mismatch == 11`; КОНТРОЛЬ: процесс той же ревизии, тот же
   путь → удалено `1`, счётчик `0`.
9. `test_age_clock_port_and_seed` — `advance_age_clock(100.0, w, m)`, затем `(50.0, w2, m2)` → `age_clock()["age"] == 100.0`,
   тип `float`; два `DocumentStore` на одном файле в двух потоках с барьером (`200.0`, `300.0`) → `300.0`; новый файл, 200
   вызовов с `age` 0, 3600, …, 716 400 → точек `171`; файл 1.4 без таблицы, строки с `pos = 0` и `ts` [864 000.0, 432 000.0,
   950 400.0] → `pos` 1, 2, 3 по `ts`, точек 3, верхняя `age == 950 400.0`, `mono is None`.
10. `test_two_storages_independent_and_failure_isolated` — хранилища `a`, `b`; у `b` `age_clock()` бросает → `a` убрано по
   сроку, у `b` применён потолок, `age` у `a` вырос, такт не бросил, `storage_errors["b"]["op"] == "purge"`.

Литералы 7 и 9 посчитаны моделью эскалации, не кодом.

## Дополнения поправки 79 (1.6; ревью раунда 2; уточняет «Дополнения поправки 77»)

- «Отдельный файл защищает» — вывод только когда в плечах `load` и `same-file` нет ни одного негодного прогона; иначе
  «вывода нет: негодные прогоны N».
- Серия негодна → цели вердикта и `record` p99 всех плеч печатаются «НЕ СУДИТСЯ: серия негодна» с фактом по годным; потери и
  сверка печатаются как есть; код выхода не 0.
- Негодный прогон плеча → то же «НЕ СУДИТСЯ» и для его цели `record` p99.

## Дополнения поправки 80 (1.5c: арбитраж cto и ревью стадии 5; заменяет порядок публикации поправки 65)

Основание: отвергнутый рецепт с коротким сроком успевал удалить записи до восстановления политики (воспроизведено: запись
`verdict` возрастом 100 с удалена, политика после отката прежняя). Удаление необратимо, откат возвращает только настройку.

### Порядок публикации при смене топологии

1. До `super_apply` публикуется переходный конфиг `T` — копия нового `resolved`, где у каждого журнала поля `retention_sec` и
   `cap_rows` решены по отдельности (после разбора паспорта, как в `publish_policy`): новое `None` — остаётся; «прежнее»
   `None` или журнала в «прежней» нет → `None`; прежнее больше нового → прежнее; иначе значение рецепта не переписывается.
   `None` — самое широкое, `0` — самое узкое. Чистая функция `widen_policy(previous, new)` в `Services/journal/policy.py`;
   ревизию `T` считает сам `publish_policy`.
2. `success` истинен → публикуется точный новый `resolved`.
3. `success` не истинен или исключение → публикуется точная «прежняя».
4. «Прежняя» обновляется только после успеха и только если точная публикация вернула непустой `published` (находка 3 ревью:
   после успешной смены на рецепт без фабрики журнала откат был пуст).
5. Вход без раздела рецепта (не v3 и без `observability`: так шлют «Перезапустить» редактора и старая форма v2) журнал не
   меняет: и хук, и `_build_proc_dicts` берут последний применённый `resolved` (находка 2). Рецепт v3 без `observability` —
   по-прежнему слой приложения.
6. Процесс новой топологии, стартовавший внутри `super_apply`, видит `T` и не удаляет ничего, что хранит хоть одна из двух
   политик. Укорочение применяет следующий такт после точной публикации (в приложении — до 3600 с).

### Тесты (настоящие `publish_policy`, `make_journal_sink`, файл SQLite; уборка внутри `super_apply`)

- Меняются литералы (изменение контракта, разрешено исполнителю): `test_switch_failure_restores_previous_policy
  [no-previous-nothing-to-restore]` — внутри и после `{"audit": {"retention_sec": None, "cap_rows": None}, "device_command":
  {"retention_sec": None, "cap_rows": None}}`; `test_failed_switch_does_not_become_previous` —
  `[5000, 5000, 6000, 5000, 7000, 5000]` при непустом `published` подмены; `test_switch_publish_refusals_are_logged_and_
  apply_proceeds` — `[5000, 5000]`. Литералы — предсказание `cto` по чтению: расхождение назвать, а не подгонять.
- Новые: `test_rolled_back_switch_deletes_nothing` (L1 `verdict.retention_sec: 315360000`, запись `ts = now-100`, рецепт 1;
  плечи `rolled_back` и исключение → `purge_expired() == 0`, строк `verdict` 1, политика внутри и после
  `{"retention_sec": 315360000.0, "cap_rows": None}`); `test_rolled_back_switch_keeps_rows_over_new_cap` (`audit.cap_rows`
  10 → 1, три записи → 0 удалено, 3 строки, внутри `{"retention_sec": 1000.0, "cap_rows": 10}`);
  `test_successful_switch_shortens_on_next_sweep` (оба укорочения: внутри 0; после — `verdict {"retention_sec": 1.0,
  "cap_rows": None}`, `audit {"retention_sec": 1000.0, "cap_rows": 1}`, `rev == config_revision(resolved["config"])`,
  следующий такт 3, остаётся `{"audit": 1, "verdict": 0}`); `test_transitional_none_new_journal_and_lengthening` (L1
  `verdict` без срока; рецепт `verdict.retention_sec: 1` и новый `extra {retention_sec: 22, cap_rows: 2}` → внутри у обоих
  `None, None`, после успеха `extra {22.0, 2}`; рецепт `audit {retention_sec: 5000, cap_rows: 50}` → внутри `5000.0, 50`).
- Находки 2 и 3: смена на вход без раздела рецепта после рецепта с `audit` 5 лет → политика `audit` не меняется и у нового
  процесса те же `documents`; A успех → B успех (чужая фабрика) → C отказ → в файле политика A, а не C.
- Инъекция «точная новая публикуется до `super_apply`» → красные первые два новых теста.

### Что не защищено (1.0)

- Старт приложения: «прежней» нет, ошибочный рецепт при старте действует с первого такта (пол сроков — 1.5a).
- Смена `db_path`: `T` считается от запомненной «прежней», а не от политики в новом файле.
- Точная публикация после успеха не удалась: в файле остаётся `T`, укорочение ждёт.
- Живой `super_apply` с настоящими процессами и пульсом не прогонялся (окно смоделировано) — в живую приёмку.

## Дополнения поправки 81 (1.5e; догадки слепого тестера приняты лидом)

- Пустой `code`: строка лога кончается на `cause`, без хвостового пробела.
- Строки об отказе идут в логгеры `Services.*`; на один отказ записи — ровно одна строка.
- `sink_error` для ветки `factory` несёт `cause` и `code` из `describe_failure`; для `shape` — `cause == ""`, `code == ""`.
- Строка без стока: `плоскость не собрана (<class> <cause> <code>)`; пустые части не оставляют двойных и хвостовых пробелов.

## Дополнения поправки 82 (1.5e; отклонения исполнителя приняты лидом; уточняет поправку 81)

- `sink_error.cause` и `code` — атрибуты `failure_cause` и `failure_code` исключения фабрики (их несёт отказ хранилища по
  умолчанию); нет атрибутов → `""` (класс исключения уже в `class`). Фреймворк `Services` не импортирует.
- Счётчик `without_sink` увеличивается под замком: писателей несколько (плагин, аудит, поток команд).
- Строка «плоскость не собрана (…)» сохраняет хвост «, ключ observability.documents.factory».

## Дополнения поправки 83 (решения владельца 2026-11-29; стадия 0 задач 1.5g и 1.5a; задачи 1.5i, 1.5j, 1.5k, 1.5m)

Основание — `decisions.md`, «Поправка 83». Где пункт говорит «заменяет», действует он.

- Новые задачи (полный текст — после их стадии 0): 1.5i — уборка вне пульса, один хозяин общего хранилища, свой короткий
  срок ожидания у `sync` (число — из замера 1.6); гарантии поправок 78 (часы возраста, П3) и 80 (переходная политика)
  в силе. 1.5j — счётчик «в полёте на закрытии» отдельно от потерь; счёт `NullJournal` и отказов необъявленным именам
  виден в отчёте плоскости и в `status_report()`. 1.5m — спутник рецепта не меняет у защищённого журнала
  `documents.factory`, `storages.<его хранилище>`, `default_storage`, `protected_floor`; `observability.commands.observe: false`
  действует, но назван в отчёте плоскости и строкой лога.
- 1.5g (стадия 0): `system.yaml` (`undeclared: reject`, `ts_past_max_sec: 604800`, `ts_future_max_sec: 300`) и снимки сборки
  — задача 1.5k; литералы 1.5g — в её файле задачи.
- Окно 1.0: разделы «Команды приборов» и «Отказы команд», колонки из конфига; сортировка, фильтры, выгрузка — 2.2, 2.4
  после 1.0.
- Ограничение 1.0: после `close` по сроку запись, отданная хранилищу, может появиться в файле, хотя счётчик назвал её
  потерянной (С2) — до 1.5j.

### Защита (1.5a; стадия 0; замены рецензента приняты лидом дословно; заменяет форму пола поправок 66, 73 и список запретов рецепту)

Причины: запреты — владелец 2026-11-27/28; `queue`, `retry`, `storages` — через них записи теряются так же; «только L1» —
ключ, которым рецепт снимает защиту сам, не защита; маршруты — отказ защищённого прибора не уводится из защищённого журнала.

- Пол: `protected_floor[имя]` = `{retention_sec, cap_rows, storage, delivery, queue, retry, enabled: true, collapse_events,
  collapse_sec, exclude_ops}`, значения L1 как их примет сток (после разбора по полю; `collapse_events` без `admit`/`outcome`;
  `storage` — разрешённое имя). `protected` сверяется отдельно, вид `unprotect`.
- Рецепт при защищённых в L1: отличие `default_storage` или `storages.<s>` (s — хранилище защищённого) → L1, одна строка
  `{"journal": "", "field": "default_storage" | "storages.<s>", "layer": "recipe", "kind": "invalid"}`. Новое хранилище можно.
- `allow_protected_lowering` разрешает понижение и `retention_sec`, и `cap_rows`. `rejected_overrides` рецепта отбрасывается.
- Нет паспорта у имени из пола: строка `{"journal": n, "field": "", "layer": "process", "kind": "invalid"}`.
- `publish_policy`: одна WARNING на строку `config.rejected_overrides` (имя журнала и поле, без значений).

### Литералы
L1: фабрика стока; `default_storage: main`; `main`, `hot` — SQL во временной папке; `audit {storage: main, retention_sec:
31536000, cap_rows: 1000, protected: true}`; `device_command {storage: hot, delivery: queued, queue: 4096, retention_sec:
7776000, cap_rows: 500000, protected: true, collapse_events: [refuse], exclude_ops: [jog_hold]}`; `user_action`,
`command_refusal` — `{storage: hot, delivery: queued}`; `commands: {default: command_refusal}`. Строки — слой `recipe`.

1. lower: `audit {retention_sec: 2592000, cap_rows: 10}` → 31536000 и 1000; строки `audit/retention_sec/lower`,
   `audit/cap_rows/lower`; `policy_rejected == 2`; после `publish_policy` `policy()["journals"]["audit"] ==
   {"retention_sec": 31536000.0, "cap_rows": 1000}`.
2. unset: L1 `audit` без срока и потолка, рецепт `{315360000, 0}` → паспорт `None, None`, 2 строки `lower`. L1 срок 100,
   рецепт 0 → 100, `lower`; рецепт -1 → 100, `invalid`.
3. unprotect: `audit {protected: false, enabled: false}` → `True, True`; строки `protected/unprotect`, `enabled/disable`.
   `enabled: null` → `True`, `enabled/invalid`.
4. structure, каждое плечо отдельно, одна строка, L1 на месте: `journals.audit: null` → `audit/""`; `factory: "x:y"` →
   `""/factory`; `audit.storage: hot` → `audit/storage`; `default_storage: hot` → `""/default_storage`;
   `storages.main.factory: Services.journal.memory_storage:make` → `""/storages.main`; все `invalid`. КОНТРОЛЬ: новое
   `storages.extra` принято без строк.
5. old form: рецепт `{config: {retention_sec: {audit: 1}, db_path: other.db}}` → срок 31536000, `db_path` L1; строки
   `audit/retention_sec/lower`, `""/storages.main/invalid`.
6. поля: `device_command {collapse_events: [], collapse_sec: 3600, exclude_ops: [move], delivery: sync, queue: 1, retry: 0}`
   → паспорт собранного журнала `[refuse], 60.0, [jog_hold], queued, 4096, 3`; 6 строк `invalid`. КОНТРОЛЬ: те же у
   `user_action` применены.
7. raise: `audit {retention_sec: 315360000, cap_rows: 2000}` → в результате и в `passport("audit")` собранного журнала
   315360000 и 2000; `policy_rejected == 0`; ключа `rejected_overrides` в конфиге нет; `protected_floor["audit"] ==
   {retention_sec: 31536000.0, cap_rows: 1000, storage: main, delivery: sync, queue: 1024, retry: 3, enabled: true,
   collapse_events: [], collapse_sec: 60.0, exclude_ops: []}`. Плечо: L1 `allow_protected_lowering: true`, рецепт
   `{2592000, 10}` → паспорт 2592000, 10; `policy_rejected == 0`.
8. secret: `audit {retention_sec: 1, exclude_ops: [SECRET9137]}`, `storages.main.config.db_path: SECRET9137.db`; после
   `resolve`, `publish_policy`, сборки "SECRET9137" нет ни в логах, ни в `stats()["rejected_overrides"]`. КОНТРОЛЬ:
   `publish_policy` дал 3 WARNING с `retention_sec`, `exclude_ops`, `storages.main`.
9. only L1: семь ключей из рецепта (`allow_protected_lowering: true`, остальные — любое значение) → 7 строк
   `""/<ключ>/invalid`, значения L1. КОНТРОЛЬ: ключ в L1 разрешает срок и потолок, `protected: false` всё равно отвергнут.
10. routes, тег `device_command`: (а) рецепт `{x: ""}`, в L1 маршрута нет → запись в `device_command`; (б) L1 `{x:
    command_refusal}`, рецепт `{x: ""}` → в `command_refusal`; (в) L1 `{y: device_command}`, рецепт `{y: ""}` → значение L1,
    строка `device_command/commands.routes.y/disable`; (г) L1 `default: device_command`, рецепт `default: ""` → значение L1,
    поле `commands.default`. КОНТРОЛЬ: маршрут L1 для команды без тега действует.
    floor_reaches: рецепт `{journals.device_command.retention_sec: 1, commands.routes.x: command_refusal}` →
    `policy_rejected == 1`; отказ `x` с тегом: после `flush` 1 запись в `device_command`, 0 в `command_refusal`.
11. clamp без `resolve`: пол `verdict` = `{315360000.0, None, main, sync, 1024, 3, true, [], 60.0, []}`; паспорт `{storage:
    main, protected: true, enabled: false, exclude_ops: [x], collapse_events: [set], retention_sec: 1}` → `record > 0`;
    `enabled True, exclude_ops [], collapse_events [], retention_sec 315360000.0`; `policy_rejected == 4`, у 4 строк `layer ==
    "process"`. Плечо: паспорта нет → `passport("verdict")["protected"] is True`, `policy_rejected == 1`. КОНТРОЛЬ: без пола
    паспорт как дан.

## Дополнения поправки 84 (1.5e: ревью стадии 5, дефект показан запуском; заменяет часть «Когда строка пишется»)

- Слот повтора строки отказа — на пару «журнал и операция» (у хранилища — «хранилище и операция»), а не один на журнал.
  Ключ слота — `(cause, code)`. Строка — если ключ отличен от ключа прошлой строки этого слота, или ключ тот же и прошло не
  меньше 3600 с по `time.monotonic()`.
- Основание: 20 записей и 20 чтений вперемежку на одном затёртом файле дали 40 строк WARNING — срок 3600 с не действовал.
- Остальное из поправки 73/74 без изменений; новых ключей, счётчиков и полей нет.

## Дополнения поправки 85 (решение владельца 2026-11-29; задача 1.3f; дефект показан стендом)

- Команда, для которой нет обработчика, — тоже отказ: `CommandManager` сообщает наблюдателям фазу `refused` с
  `refused_by = "unknown_command"`. Заменяет часть 1.7 «неизвестная команда не даёт ни одной фазы».
- Отправитель сохраняется; внутренние рассылки записываются наравне с чужими вызовами и различаются по отправителю.
- Повторы схлопываются, как у прочих отказов. Решение владельца: записывать и помечать, а не отбрасывать.
- До кода стадия 0 решает: где ловить (писать, только когда ответ действительно «нет обработчика»), как поток разных имён не
  вытесняет настоящие отказы и не растит память, предел длины имени.
- ~~Приёмка 2.1 (строка в «Отказах команд» после вызова команды без обработчика) — после 1.3f.~~ Заменено поправкой 89:
  2.1 принимается сейчас на отказе `key_missing` известной команды; неизвестную команду проверяют 1.5k и 2.6.

## Дополнения поправки 86 (решение владельца 2026-11-29: группы и поиск записей; задачи 1.8, 1.8a, 1.8b; новая форма 1.3f)

Основание: `docs/reports/2026-11-29_journal-architecture-groups-fable.md` (вариант А: сортировщик внутри журнала) и
ответ владельца «на все да» на четыре вопроса: группа — путь любой глубины; при смене правил старые записи остаются в
старых группах, заголовки меняются сразу, пересортировка — после 1.0; неизвестные команды — отдельный журнал
(20 000 строк, 30 суток) со своим разделом окна; группы — в 1.0. Заменяет п. 5 стадии 0 задачи 1.3f (бюджет «32 разных
пары в час», строка `*`) и вопрос 2 поправки 85 («как поток разных имён не вытесняет настоящие отказы»).

### Три понятия

| Понятие | Отвечает на вопрос | Где задаётся |
|---|---|---|
| журнал | какой вид записи и как хранить: хранилище, срок, потолок, доставка, защита | паспорт `journals.<имя>` |
| группа | про что запись; путь через точку любой глубины | каталог `groups` и правила `classify` секции |
| раздел окна | что показать на экране | список разделов окна; виды (сохранённый запрос) — после 1.0 |

- Нужен другой срок, потолок, защита, доставка или хранилище — **новый журнал**. Различать записи по смыслу внутри одного
  вида — **группа**. Показать вместе записи нескольких журналов — **раздел окна** (вид, после 1.0).
- Шумный поток получает свой журнал со своим потолком, а не только свою группу: общий потолок вытесняет редкое. Потолков
  по группам нет.
- Слово «группа» у логгера (`logger_groups`) — ярлык набора источников, не группа записи; ключи журнала названы `groups`
  и `classify` внутри `observability.documents.config` и с логгером не смешиваются.

### Поле `group` (1.8)

- `EnvelopeV1.group: str = ""`, заголовок `"Группа"`, `ui_order=28`; объявляется после `data`. Полей конверта — 28,
  `v` остаётся 1 (поле с умолчанием, как раньше `node` и `repeats`). `group` попадает в `FILTER_KINDS` и `SORT_KINDS`
  сам (они выводятся из конверта, `storage_query.py:63-66`).
- Форма идентификатора (поправка 89 заменяет «буква любого алфавита»): сегменты через `.`; сегмент — непустой, только
  `[a-z0-9_]` (строчная латиница, цифры, `_`); вся строка не длиннее 128 знаков. Глубина отдельно не ограничена (слово
  владельца). `""` — «Без группы»; `None` нет. Годные: `device.robot.motion`, `a.b.c.d.e.f.g.h.i.j`. Негодные: `a..b`,
  `.a`, `a.`, `a b`, `a-b`, `Commands`, `ａ.ｂ`, сегменты кириллицей. Идентификатор английский; заголовок на экране — из
  каталога (решение владельца, поправка 88).
- Ставит библиотека. Писатель даёт только подсказку (ключ `group` у `record`, `append`, элемента пачки).
- В SQL — колонка `grp` (1.8a); в записи `read` поле называется `group`.

### Каталог и правила (`JournalSinkConfig`, 1.8)

- `groups: dict[Any, Any]` — `{идентификатор: {"title": str}}`; `classify: list[Any]` — правила по порядку. Оба с
  умолчанием пустые; ключи любые, брак считает журнал (как `commands`).
- Разбор — `Services/journal/classify.py`, чистая функция `build_table(groups, rules) -> Table` (кроме строк лога).
  Негодный элемент выбрасывается один: `group_rule_bad` +1 и одна строка WARNING только с именами типов или кодом
  причины (`bad_group_id`, `bad_title`, `bad_when`, `bad_field`, `bad_value`, `undeclared_group`). Сборка журнала не падает.
- Элемент каталога годен: ключ — идентификатор годной формы, значение — dict с `title` типа `str`. Предки не обязаны
  быть объявлены. Поправка 89: `title_i18n` — dict `язык → str` рядом с `title`, хранится в каталоге; негодный
  `title_i18n` отбрасывается один (`group_rule_bad` +1, код `bad_title_i18n`), элемент остаётся. Иной лишний ключ
  элемента — не брак: отбрасывается, `group_unknown_keys` +1 (как `passport_unknown_keys`).
- Правило годно: dict с ровно двумя ключами `when` и `group`; `when` — непустой dict; поле — из `CLASSIFY_FIELDS`;
  `group` — идентификатор из годного каталога.
- `CLASSIFY_FIELDS = ("journal", "process", "source", "event", "level", "subject", "subject_kind", "op", "outcome",
  "reason_code", "origin", "node")`. `data` и `group` в условии — брак `bad_field`.
- Условие поля: `str` — точное равенство; непустой список `str` — любое из; `str` с окончанием `.*` — поддерево по
  границе точки: `"config.*"` подходит к `config` и `config.reload`, но не к `configX`. Иное (`int`, пустой список,
  список с не-`str`, `"*"`, `".*"`) — брак `bad_value`. Регулярных выражений нет.
- Условия одного правила — «И». Побеждает первое подошедшее правило.

### Кто ставит группу и когда (1.8)

1. Первое подошедшее правило → его `group`.
2. Иначе подсказка писателя: `str` годной формы. Объявлена — как есть. Не объявлена — ближайший объявленный предок
   (`a.b.c` → `a.b` → `a`); предка нет — `""` и `group_hint_undeclared` +1. Не `str` или негодная форма — `""` и
   `bad_field_values` +1.
3. Иначе `""` и `unclassified` +1 у журнала.

- Место: в `_accept` (`journal.py:861` на `66e632d7c`) после `_check_author` и после окна `ts` 1.5g. Проверяющий автора
  видит подсказку писателя, не итог. Значит — до схлопывания и до очереди; пачка проходит то же место (`_accept_batch`
  зовёт `_accept`).
- `group` входит в ключ серии `_SERIES_KEY` (`journal.py:134`): записи разных групп не склеиваются в одну серию.
- Сбой сортировщика (исключение) — запись пишется с `group = ""`, `classify_failed` +1; строка WARNING с именем класса
  исключения — одна на журнал за жизнь журнала.
- Кэш итога правил: ключ — кортеж значений полей, названных хотя бы в одном правиле; подсказка в ключ не входит. Потолок
  4096 входов, при переполнении — полная очистка (приём `name_hierarchy.py:58`). Кэш живёт в объекте `Table` и меняется
  вместе с ним.
- Пустой каталог и пустые правила — обычный случай: все записи `""`, счёт `unclassified`.

### Смена правил

- Новые записи идут по новым правилам. Старые остаются как записаны. Смена секции меняет `config_rev`.
- Смена заголовка, добавление группы, смена порядка правил — старых записей не меняют. Заголовок живёт только в
  каталоге: переименование действует на все записи сразу.
- Пересортировка старых записей — команда `journal.regroup` после 1.0 (5.12), со следом в `audit`.
- Разные правила в разных процессах видны по `config_rev` в своде `journal op=journals`.

### Счётчики и каталог (1.8)

- `STATS_KEYS` += `group_rule_bad`, `group_hint_undeclared`, `classify_failed`. Счётчик журнала (рядом с `disabled`,
  `_counters`, `journal.py:1472` на `66e632d7c`) += `unclassified`.
- `journals()` (голова, `journal.py:1561-1568` на `66e632d7c`) += `"groups": {идентификатор: {"title": str}}` и
  `"classify": [{"when": {...}, "group": str}]` — после разбора, в порядке правил; `"commands"` += `"unknown": str`
  (ключ 1.3f). В голове — есть и при сбое сборки, dict и list, не proxy.

### Отбор `prefix` (1.8a)

- `FILTER_OPS = ("gte", "lte", "gt", "lt", "prefix")`. Форма: `{"where": {"group": {"prefix": "device.robot"}}}`.
- Смысл: значение равно `p` или начинается с `p + "."`. `p = ""` — все записи, в том числе `group = ""`.
- Только строковые поля и значение `str`; иначе `bad_query`. С другими операциями в одном dict — «И».
- Хранилище само выбирает способ: память — сравнение строк; SQLite — `(col = :p OR (col >= :p || '.' AND col < :p ||
  '/'))` при `p` не пустом. Хранилище, которое не умеет, не включает `prefix` в `capabilities()["filter_ops"]` и отвечает
  `unsupported`.
- `capabilities()["filter_ops"]` памяти и SQL — пять операций.

### Колонка `grp` и миграция (1.8a)

- `JOURNAL_COLUMNS` += `("grp", "text", "")` — последней, после `pos` (порядок — часть формата файла). Индекс
  `ix_documents_kind_grp_pos` по `("kind", "grp", "pos")`.
- Миграция — тем же шагом схемы: старые строки получают `grp = ''` и читаются с `group = ""`. Ничего не переписывается.
- Пока колонки нет, SQLite читает `"group"` в кавычках как строку `'group'` (проба лида 2026-11-29: `select "group" as
  "group", a from t` → `('group', 1)`, SQLite 3.50.4). Поэтому 1.8 и 1.8a сливаются в основную ветку журнала одним
  слиянием.

### Пробный разбор (1.8b; после 1.0 — поправка 89)

- `IJournal.classify(fields: dict, /) -> dict` — ничего не пишет, счётчиков не меняет. Ответ:
  `{"group": str, "by": "rule" | "hint" | "none", "rule": int | None, "hint": str, "config_rev": str}`. `rule` — номер
  правила в разобранной таблице (с 0). `hint` — подсказка после укорочения или `""`. Не dict — как `{}`.
- Команда `journal.classify` (`JournalClassifyParams`: `fields: dict`), область `process`; операция `classify` инструмента
  `journal` в `backend_ctl` (только чтение). `NullJournal.classify` — `{"group": "", "by": "none", "rule": None, "hint": "",
  "config_rev": ""}`.

### Неизвестная команда (1.3f; заменяет вопросы стадии 0 из поправки 85)

- Фаза `refused` с `refused_by = "unknown_command"` — только на пути без исполнителя, когда все три условия: имя —
  непустая `str`; `result["reason"] == f"No handler for key '{name}'"`; `dispatcher.get_handler_info(name) is None`.
  Порядок: текст, потом поиск; поиск под `try/except Exception` — сбой даёт «не знаем», ответ команды не меняется.
- У неизвестной команды только `refused`: `tag ""`, `result None`, `ok False`, `dur_ms 0.0`. Выключатель
  наблюдателей действует.
- Не неизвестна: известная команда со `strategy` в сообщении (ответ «No handler», обработчик есть), обработчик сам
  вернул тот же текст, `strategy: chain`, пустое имя.
- Ключ `commands.unknown: str` — журнал неизвестных команд. Порядок выбора цели для `unknown_command`: `routes[имя]`
  (`""`/`false` — не писать, `command_route_off` +1) → `unknown` (не пустая) → прежний путь (`tag` → `default`). Пусто или
  нет ключа — как `default`. Не `str` — брак `command_route_bad` +1. `publish_policy` проверяет и эту цель (`bad_routes`).
- Запись: `op = имя[:128]`, `origin = (sender or "system")[:128]`, `subject = ""` (в ключ серии не идёт), `data =
  {"refused_by": "unknown_command"}` плюс `"subject": subject[:128]` при непустой `str` и `"name_len": len(имя)` при длине
  больше 128. Прочие отказы не меняются.
- Журнал приложения (1.5k): `command_unknown` — `queued`, `queue: 1024`, `retention_sec: 2592000`, `cap_rows: 20000`,
  `collapse_events: [refuse]`, не защищён; раздел окна «Неизвестные команды».
- Пределы: команда, пришедшая через `process.command`, получает `origin = "system"` (сообщение без `sender`, чужая
  полоса); команды, снятые до `CommandManager`, не пишутся.

### Смысл `text` (только текст контракта в 1.0)

- `text` — слова через пробел. Запись подходит, если каждое слово есть как начало слова, без учёта регистра, в одном из
  полей `summary`, `reason`, `op`, `subject`, `source`, `reason_code`. Хранилище без этой способности — `unsupported`.
- Другие режимы (точная фраза, смысловой поиск) — новым ключом запроса, не изменением `text`.

### Что добавляется задачам после 1.0 (внести при их стадии 0)

- 2.2: дерево групп слева, щелчок — отбор `prefix`; щелчок по заголовку колонки шлёт `order` в хранилище; сортировка одной
  страницы — только при `unsupported`. Поправка 89: в 1.0 колонка «Группа» показывает заголовок из каталога, простой
  выбор группы — 2.1a; дерево — 2.2.
- 2.4: фильтры из `capabilities`; строка поиска — только если хранилище умеет `text`.
- 2.5: живой хвост через несколько хранилищ — по `pos` каждого хранилища; `ts` — только порядок внутри страницы.
- 3.4: права чтения — по паре «журнал + префикс группы»; каталог и правила защищённых журналов — только L1.
- 5.2, 5.4 (2.0): журналы `log`, `error`, `stats`; группа — правилом по `source` с окончанием `.*`.
- Новые направления без карточек: 2.9 виды окна (~0,5M), 5.11 текст в SQL — FTS5 `unicode61` (~0,6M), 5.12
  `journal.regroup` (~0,4M), 5.13 счёт по группам — способность `count` (~0,3M).

### Ограничения 1.0 (дополнение 86)

- Цена записи сегодня 40–57 мкс (замер Fable, один прогон, не 15 мкс из Д17); перемерить в 1.6.
- Между слиянием 1.3f и 1.5k неизвестные команды идут в `default` (`command_refusal`): ключ `commands.unknown` в
  `system.yaml` ставит 1.5k.
- Подсказка писателя проверяется только по форме и каталогу; кто какую группу вправе ставить — после 1.0 (3.4).

## Дополнения поправки 87 (1.5f: посев возраста и такт, вердикт CTO 2026-11-29)

Уточняют «Дополнения поправки 78». Основание — дефект, показанный запуском на `66e632d7c`: одна строка с `ts` из будущего
стирала свежие записи первым же тактом (`audit` 30 сут: строки возрастом 3 сут и 60 с удалены).

- **Шаг схемы.** Годная для посева строка: `pos > 0` и `0 < ts ≤ w_open`; `w_open = time.time()` через атрибут модуля
  `Services.documents.store.time`, один отсчёт на шаг схемы; то же условие с тем же `w_open` — в проверке «есть годные
  строки». Строка с `ts > w_open` в посев не входит вовсе, как строка с негодным `ts`. `age` верхней точки посева
  `≤ w_open`.
- **`advance_age_clock`.** `age <` верхнего → ничего не пишется (ни точки, ни `pos`, `wall`, `mono` верхней), возврат —
  верхний `age`; `age ==` верхнему → у верхней заменяются `pos`, `wall`, `mono`; иначе новая точка.
- **Правило такта.** Отсчёт начала такта — для хранилищ без `IAgeClock` и для `last_sweep_ts`. Для хранилища с
  `IAgeClock` отсчёт `w`, `m` берётся после возврата его `age_clock()`, один на хранилище за такт; шаг часов,
  `purge_aged`, `advance_age_clock`, `age_lag_sec` берут его.
- **Ограничения 1.0.** Часы ПК вперёд в момент посева и строка, написанная при них, удаляется, как до 1.5f. Укорочение
  срока рецептом не действует в процессе, пережившем смену топологии, до перезапуска; его применяет первый
  пересобранный процесс с этим хранилищем.

## Дополнения поправки 89 (решение владельца 2026-11-29 «да всё» по оценке Fable; уточняет и местами заменяет поправку 86)

Основание: `docs/reports/2026-11-29_journal-plan-eval-fable.md`. Замены в тексте поправки 86 сделаны на месте с пометкой
«поправка 89»: форма идентификатора, `title_i18n`, 1.8b после 1.0, колонка «Группа»; в поправке 85 — приёмка 2.1.

### Группа отвечает только «про что» (1.5k)

- «Что случилось» уже говорит журнал (`command_refusal`, `command_unknown`) и `reason_code`. Группа не повторяет их:
  групп «Отказы», «Неизвестные команды» нет; правила по `reason_code` и `event` в стартовом дереве нет.
- Порядок правил стартового дерева: сначала по `op` (о чём команда), последним — по журналу, только когда журнал сам
  говорит «про что» (`device_command` → `devices`). Запись, к которой не подошло ни одно правило, — «Без группы», счёт
  `unclassified`.

### Описание каталога и правила классами `data_schema` (1.8)

- `JournalGroup(SchemaBase)`: `title: str`, `title_i18n: dict[str, str]` (умолчание `{}`); `ClassifyRule(SchemaBase)`:
  `when: dict[str, Any]`, `group: str`. Оба — описание, а не фильтр (как `EnvelopeV1`): разбор остаётся в
  `classify.build_table`. Поля `groups` и `classify` секции помечены `FieldMeta(..., apply="live")` (как `columns`
  паспорта) — для 1.5d; в 1.0 смена — перезапуском.
- `STATS_KEYS` += `group_unknown_keys` (к трём ключам поправки 86).

### Языки и тексты экрана

- Всё, что окно показывает о записях (заголовки колонок, журналов, групп), приходит из `journals()` и паспорта. В записи
  — только идентификаторы и коды. `reason` и `summary` — пояснение на одном языке; смысл несёт `reason_code`.
- Надписи самого окна (кнопки, строки состояния, «Все группы») — код окна; другие языки — после 1.0.
- Известное исключение 1.0: заголовок `Время` колонки `ts` задан в коде окна (`journal_model.py:15`); его держит тест 2.1.
- Текст `reason` и `summary` уже записанных строк при смене языка не переводится.

### Выбор группы в окне (2.1a; вместо 1.8b в 1.0)

- В разделе журнала — выпадающий список: первым «Все группы», дальше группы каталога `journals()["groups"]` по
  идентификатору, заголовок с отступом в два пробела на каждый уровень ниже первого.
- Список заполняется на «Обновить» и активации раздела из того же вызова `journals()`, что даёт заголовки колонок
  (`journal_presenter.py:47`). Конструктор журнал не трогает: до первого чтения в списке одно «Все группы».
- Выбор группы `g` — новое чтение с первой страницы, `where {"group": {"prefix": g}}`; «Все группы» — без `where`.
  Выбранная группа пропала из каталога — выбор «Все группы».
- Ячейка колонки `group` — `title` из каталога; идентификатора нет в каталоге — идентификатор как есть; `""` — пусто.

### Слияние в `main` ступенями (каждое — по слову владельца, с полным прогоном фреймворка)

1. После приёмки 1.5f, 1.5g и 2.1: включённый журнал, предохранитель уборки, окно с «Отказами команд».
2. После 1.8 + 1.8a, 1.5k и 2.1a: группы, «Неизвестные команды», выбор группы.
3. Конец фаз 1 и 2: 2.6 и пересмотр CTO.
4. Фаза 4 — отдельной ступенью, когда откроется полоса Р2.

### Ограничения 1.0 (дополнение 89)

- Процесс, переживший смену схемы линии, держит старые правила групп до перезапуска; видно по `config_rev`.
- Заголовок раздела окна задан дважды: в списке разделов окна и в паспорте журнала; закрывается видами окна (2.9).
- Каталог и правила отдаются целиком на каждый `journals()`; потолка числа групп и правил нет.
- Смысл `text` (поправка 86) — предварительный: реализации нет ни в одном хранилище.

## Дополнения поправки 90 (1.8: стадия 0 — CHANGES REQUESTED; замены приняты лидом, разрешены владельцем 2026-11-30; уточняет и местами заменяет поправки 86 и 89)

Основание: `docs/reviews/2026-11-29_task-1.8-stage0.md`. Строки — по `81d603a42`. Где пункт говорит «заменяет», действует он.

### Проверяющий автора (1.8)

- Запрос `IAuthorVerifier.verify` несёт ключ `"group"`: `_check_author` кладёт `"group": envelope["group"]` — подсказку писателя, не итог. Все ключи запроса: `credential`, `author`, `origin`, `journal`, `event`, `op`, `subject`, `ts`, `group`.

### Фабрика секции (`wiring.make_journal_sink`, 1.8)

- Фабрика перечисляет поля `JournalSinkConfig` поимённо (`wiring.py:78-89`), поэтому без правки `groups` и `classify` до `Journal` не доходят.
- `config.get("groups", {})`, не dict → `{}`; `config.get("classify", [])`, не list → `[]`. На брак — строка WARNING с именем типа, без счётчика. Значения передаются без `_str_keys`.

### Счётчики (заменяет пункты 2 и 3 «Кто ставит группу» поправки 86 в части счёта)

- Нет ключа, `None`, `""` — подсказки нет, счётчиков подсказки нет. Иное не `str` → `""`, `bad_field_values` +1.
- `Table.assign` отдаёт только пару (группа, `by`). При `by == "none"` и непустой подсказке `h`: `is_group_id(h)` → `group_hint_undeclared` +1, иначе `bad_field_values` +1.
- `unclassified` +1 на каждый `_accept` с итогом `""`: и при негодной подсказке, и на повторе серии. При `classify_failed` — нет. Поле счётчика — в `_JournalState.__slots__`.
- Носитель числа для `group_unknown_keys` — атрибут `Table.unknown_keys: int`.

### Каталог в `journals()` (заменяет форму поправки 86)

- `groups`: `{идентификатор: {"title": str, "title_i18n": dict}}`. `title_i18n` есть всегда: `{}`, если его нет или он негоден (не dict, либо ключ или значение не `str`).
- `groups` и `classify` (вместе со списками в `when`) — свежие копии на каждый вызов.

### Идентификатор (уточняет форму поправки 86)

- Проверка: `fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)*")` и длина не больше 128. `re.match` с `$` не годится: он пропускает `"a\n"`.

### Горячий путь (уточняет кэш поправки 86)

- Кэш читается одним `cache.get(key)`.
- Значение ключевого поля длиннее 256 знаков — итог считается без кэша (4096 ключей с `subject` по 10 000 знаков — 39 МБ).
- Ключ строит `operator.itemgetter`; при пустых правилах он не строится.
- Потолок: в одном потоке входов не больше 4096; в двух потоках кэш не бросает и итоги верны.

### Литералы прежних тестов (`Services/journal/tests`; заменяет список карточки 1.8)

- `test_envelope_schema.py` :24, :168, :193, :200, :210 — 27 → 28, строка `group`.
- `storage_contract.py`: `_FILTER_FIELDS` :37 (+ `"group"`); dict в `test_missing_field_reads_envelope_default` :365 (+ `"group": ""`).
- `test_journal_hazards.py`: `top` :441 (четыре ключа `STATS_KEYS`), набор счётчиков журнала :468 (+ `"unclassified"`), :1619 (27 → 28).
- `test_command_routes.py` :367, :386, :413, :423, :437, :462 и `test_command_events_hazards.py:380` — + `"unknown"`.
- `test_write_contract.py:421` — + `"group"`; словари запроса в том же тесте (`:423-432`, `:437-446`) — + `"group": ""`.
- `backend_ctl/tests/test_journal_tools.py:615` не меняется: там подделка из `range(27)` (:562).

## Дополнения поправки 92 (решение владельца 2026-11-30: вход и отправитель команды; задача 1.3g; заменяет `origin = sender or "system"` в разделах 1.3c, 1.3f и в «Ограничениях 1.0» поправки 27)

### Смысл полей

- `origin` — каким входом пришла команда (или смена, о которой запись). `author` — кто отправил: человек из пропуска
  (3.3, после 1.0), иначе `sender` сообщения, иначе `""`. `author` не бывает `"system"`: пусто — «отправитель неизвестен».
- Оба поля — заявление отправителя. В 1.0 не проверяются: `author_check = ""`, `author_verified = False`.

### Словарь входов 1.0

| `origin` | Кто ставит | Когда |
|---|---|---|
| `gui` | `CommandSender` (`frontend_module`), аргумент `origin` (умолч. `"gui"`) | встроенный GUI и Пульт |
| `backend_ctl` | `SocketBridgeAdapter.on_inbound`: `setdefault("origin", имя канала)`; `journal.record` — литералом | сообщение из сокета без своей метки |
| `system` | `command_events.observe`, когда метки нет | процессы системы; сообщение без метки (консоль, `MessageAdapter`) |
| `line` | `robot_io` (4.2), ключ `origin` в сообщении команды хаба | задание с линии |
| `""` | — | запись не о команде (вердикт, строки старого файла); документ аудита с механизмом `command:*` |

- Значение вне словаря журнал пишет как есть (обрезка до 128 знаков): словарь — договор ставящих, не фильтр журнала.
  Новый вход (шлюз 2.0) ставит своё имя канала без правки журнала.

### Где поля едут в сообщении (Dict at Boundary)

- Было: `sender` (верх сообщения, `str`). Добавлено: `origin` (верх сообщения, `str`). В `data` поля не кладутся.
- `build_command_message(..., origin: str | None = None)`, `build_system_command_message(..., origin=None)`: задан —
  ключ `origin` сразу после `data`; не задан — форма прежняя байт в байт.
- `ctx` наблюдателя команд (раздел «Наблюдатель команд») += `"origin": str`: `message["origin"]`, не `str` → `""`.
- Пересылка `process.command` (`ProcessManager._handle_process_command`): внутреннее сообщение получает `sender` и
  `origin` внешнего конверта (только `str`); одноимённые ключи `data` остаются в `data`. `system.shutdown` — прежний
  `_sender` в `data` (ADR-PMM-041).
- Контракт команды сверяет `data` (`params_in_data`), поэтому `origin` верха не «лишний».
- Подделать может любой процесс системы (собирает dict сам) и любой клиент сокета с токеном (хост метку не перетирает; до 2.0 принято владельцем). Обработчик команды видит только `data`: ни `sender`, ни `origin` ему не приходят.

### Запись отказа (1.3c, 1.3f)

- `origin = (ctx["origin"] or "system")[:128]`, `author = ctx["sender"][:128]` у каждого отказа; у неизвестной
  команды прочие поля — как в поправке 85.
- `journal.record` (1.3a) без изменений: `origin="backend_ctl"`, `author=""`.
- Документ аудита — `data["mechanism"]` = прежний `origin`; `origin` = `""` у механизма
  `command:*`, иначе `"system"`. Запись кольца, `entries()`, строка лога и `introspect.observability` не меняются.

### Ключ серии, отбор, окно, старые строки

- Ключ серии не меняется: `origin` и `author` в нём уже есть. Отказы делятся так же, но по паре «вход, отправитель».
- `origin` и `author` уже в `filter` памяти и SQL; `CLASSIFY_FIELDS` (1.8) — без `author`.
- Окно: `author` в `columns` у `command_refusal` и `command_unknown` — задача 1.5k.
- Строки до слияния 1.3g есть только на стендах; значения пересекаются, отличать по `ts`. `v` не меняется.

## Дополнения поправки 93 (1.3g: стадия 0 — CHANGES REQUESTED; вариант A выбран владельцем 2026-11-30; уточняет поправку 92)

Основание: `docs/reviews/2026-11-30_task-1.3g-stage0.md`. Строки — по `e9a8a28c6`. Где пункт расходится с поправкой 92,
действует он.

### Отправитель через реле PM

- Команда окна в чужой процесс идёт так: `CommandSender._route_command` → `process.relay` (системная команда в PM,
  `command_sender.py:107-110`) → `_cmd_process_relay` (`process_manager_process.py:5058`) → `send_message` →
  `ProcessCommunication.send_to_process`, который ставит `sender = ProcessManager` (`process_communication.py:211`).
  `origin` внутреннего сообщения доезжает, отправитель — нет.
- `_cmd_process_relay` до `send_message` ставит ключ верха `author` = `inner["sender"]`, если это `str`; иначе снимает
  ключ `author`: чужое значение дальше не едет. `send_to_process`, адрес ответа и fence не меняются.
- Ключ верха `author` (`str`) — отправитель, когда `sender` переписал пересыльщик. Ставит его в 1.0 только реле PM.
  До 1.3g ключ верха `author` в сообщениях команд не используется (`git grep`, `e9a8a28c6`).

### `ctx` наблюдателя и запись отказа

- `ctx["sender"]` = `message["author"]`, если `str`; иначе `message["sender"]`, если `str`; иначе `""`. Имя ключа `ctx`
  прежнее. `ctx` — 10 ключей: прежние 9 и `origin`. Списки ключей — `command_module/interfaces.py:210`,
  `command_module/README.md:150`.
- Запись отказа: `origin = (ctx.get("origin") or "system")[:128]`, `author = (ctx.get("sender") or "")[:128]` — у
  `key_missing`, у отказа исполнителя и у неизвестной команды одинаково.
- Метку `gui` несут все четыре вызова билдера в `CommandSender` (`send_command`, `send_system_command`,
  `request_command`, `request_system_command`); у команды через реле — и конверт `process.relay`, и `inner_message`.

### Пределы 1.0 (дополняют поправку 92)

- Клиент сокета и любой процесс может положить свой ключ верха `author`: уровень доверия тот же, что у `sender`
  сегодня. Владелец принял до 2.0 непроверяемую метку входа (`origin`); про `author` его спросили отдельно после кода,
  ответ — в `decisions.md`. Роутер PM и сокет везут dict клиента как есть; реле PM чужой `author` в `inner_message`
  перетирает.
- `multiprocess_prototype/frontend/process.py:355` шлёт `system.shutdown` мимо `CommandSender`, без `origin`: запись —
  `system`.
- Процесс окна называется `gui` (`multiprocess_prototype/backend/launch.py:213`, `_PRESENTATION_PROCESS`): на стенде у кнопки окна `origin` и
  `author` совпадают (`gui`). Тесты берут другое имя, иначе перестановка полей не видна.
- Реле с целью `ProcessManager` и вложенным `process.command` (`CommandSender` так не шлёт, `command_sender.py:107`;
  собирается только руками) даёт `author = ProcessManager`.

## Дополнения поправки 94 (стадия 0 задач 1.8a и 1.5k: CHANGES REQUESTED; уточняет поправки 86, 89, 92)

### 1.8a

**DESIGN, уточнения.**
- П. 2: `prefix` при виде поля не `str` → `bad_query` (значение не `str` у строкового поля уже отсекает `_fits`);
  `detail` называет только имя поля (`_name(field)`), значения не несёт.
- П. 5: `_ENVELOPE_COLUMNS` исключает `pos` и `grp`; в `_sql_row`: `out["grp"] = row["group"]`.
- Номера строк (были по `66e632d7c`, сейчас по `c4e8ee713`): `FILTER_OPS` — `interfaces.py:148`; `_parse_where` —
  `storage_query.py:254-283`; `_condition` — `memory_storage.py:274`; `_sql_row` — `store.py:235-250`; `_select` — с
  `store.py:815`; `_schema_step` — с `:348`, циклы `:361-385`; литерал `filter_ops` — `storage_contract.py:557`.

**FILES += 8** `Services/journal/README.md` (операции `filter_ops` и смысл `prefix`, `:105-106`), **9**
`Services/documents/README.md` (число колонок `:151`, список индексов `:155`). Всего 9 путей.

**LITERALS.** `Services/documents/tests/test_journal_migration.py`: `_ENVELOPE_COLUMNS` (`:45-69`) +=
`"grp": ("TEXT", "")`; `_NEW_INDEXES` (`:70-75`) += `"ix_documents_kind_grp_pos"`; `:167` и `:509` — `29` → `30`.
Строитель файла из RED 4a колонки из обновлённого `_ENVELOPE_COLUMNS` не берёт.

**REDS (заменяют одноимённые карточки; 1, 4, 6 без изменений).**
- 2 test_prefix_on_other_string_fields — `source` `Plugins.hub`, `Plugins.hub.x`, `Plugins.hubX`:
  `prefix "Plugins.hub"` → 2. `source` `a_b`, `a_b.c`, `axb.c`, `A_B.c`: `prefix "a_b"` → ровно `a_b`, `a_b.c`.
  `source` `a`, `a.b`, `a.b.c`, `ab`, `""`: `{"source": {"prefix": "a", "lt": "a.b.c"}}` → ровно `a`, `a.b`.
- 3 test_prefix_bad_forms — `{"level_no": {"prefix": 1}}`, `{"ts": {"prefix": 1.0}}`, `{"level_no": {"prefix": "1"}}`,
  `{"author_verified": {"prefix": true}}`, `{"group": {"prefix": 5}}` → `bad_query`, `records == []`; при
  `{"level_no": {"prefix": 7731}}` строки `7731` нет в `error.detail`; `filter_ops` ==
  `["gt", "gte", "lt", "lte", "prefix"]`.
- 4a test_current_form_file_gets_grp_column — файл формы до 1.8a построен литералом через `sqlite3` (6 колонок,
  23 `ADD COLUMN`, `journal_meta` с `epoch` и `pos = 3`, четыре прежних индекса, 3 строки с `pos` 1..3), не сегодняшним
  писателем. После открытия: `epoch` и `pos` строк прежние; курсор `{"epoch": <та же>, "key": [1], "pos": 1}` читает
  записи 2 и 3 при `lost == false`; `group == ""`; `PRAGMA table_info` равен таблице свежего файла.
- 5 test_group_index_exists — на свежем и на мигрированном файле `PRAGMA index_info("ix_documents_kind_grp_pos")` →
  колонки `["kind", "grp", "pos"]`.
- 7 test_order_by_group_then_pos — группы по порядку записи `b, a, b, a, ""`, `limit 3`,
  `order [["group","asc"],["pos","desc"]]`; `summary` записей `1..5` по порядку записи: страницы `["5","4","2"]`, затем
  `["3","1"]`.
- 8 test_two_openers_migrate_once — к прежнему: исключения обоих потоков собраны в список, список пуст; оба потока
  завершились (`not t.is_alive()`); каждый из двух сторов пишет по одной записи и читает обе.

**Инъекции (заменяют список карточки; предсказания в коммите до прогона).** память без границы точки
(`startswith(p)`) → 1, 2 на памяти; SQL без границы (`expr < p || '/'` без равенства и `.`) → 1, 2 на SQL; убрано
правило вида поля → 3; `lt` отброшен при `prefix` → 2; `_sql_row` пишет `grp = ""` → 6, 7, 1 на SQL; без индекса → 5 и
`test_journal_migration`; индекс по `"group"` вместо `grp` → 5; `_FIELD_EXPR` без `group` → 4, 6, 7, 1 на SQL и три
сегодняшних красных `documents/tests`; `""` как `grp = ''` → 1; `grp` перед `pos` → 4a. Иное — находка.

**Предел.** Новый индекс не ускоряет `prefix` при порядке по `pos`: план SQLite берёт `ix_documents_kind_pos`; новый
индекс используется при `order by group` (проба на 20 000 строк без `ANALYZE`). Контракт это не нарушает.

### 1.5k

- П. 2: `columns` у `command_unknown` — `[ts, process, op, origin, author, repeats, group]` (поправка 92: `author`).
- П. 6: в diff снимков, в каждом блоке `documents` (13 и 9): новые ключи (`undeclared`, `ts_past_max_sec`,
  `ts_future_max_sec`, `groups`, `classify`, `commands.unknown`), журнал `command_unknown`, элемент `"group"` в конце
  `columns` у `device_command` и `command_refusal`, запятые перед добавленным. Иное — стоп, лиду.
- П. 7 (новый), `frontend/widgets/tabs/journals/tests/test_journal_panel.py`: в `make_journal` после копии секции —
  `cfg.pop("ts_past_max_sec", None)` и `cfg.pop("ts_future_max_sec", None)` (тесты пишут постоянное `_TS`; окно `ts`
  держат тесты 1.5g). `test_device_command_section_columns_from_yaml`: заголовки += `"Группа"`, строка += `"devices"`.
  `test_refusal_section_columns_from_yaml`: заголовки += `"Группа"`, строка += `""`.
  `test_journal_sections_follow_stats`: названия += `"Неизвестные команды"` последним. Другие проверки не менять.
  Без этого после правок карточки 6 красных из 23.
- RED `test_journal_panel_hazards.py::test_unknown_commands_section_present`: названия дерева —
  `["Логи","Ошибки","Статистика","Команды приборов","Отказы команд","Неизвестные команды"]` (литерал).
- RED (новый) `test_journal_launch_config.py::test_system_yaml_journal_parses_clean` — журнал из секции `system.yaml`
  на хранилищах в памяти; `stats()`: `group_rule_bad`, `group_unknown_keys`, `passport_unknown_keys`,
  `passport_bad_values`, `command_route_bad` равны 0; `journals()["commands"]["unknown"] == "command_unknown"`; записи с
  `op` `config.reload`, `routing.refresh`, `journal.read`, `robot_point_list` читаются с группами `system.config`,
  `system.routing`, `system.journal`, `devices`.
- ACCEPTANCE живого запуска: у каждого процесса `documents.declared == true`,
  `documents.journal.undeclared_rejected == 0`, `documents.journal.group_rule_bad == 0` (без `declared` ноль ничего не
  значит). В отчёт — число строк `command_unknown` через 60 с по `op` и `process`; строки `introspect.capabilities` от
  пробы готовности ProcessManager известны и не дефект. Там же S1–S3 стенда 1.3g
  (`docs/reports/2026-11-30_journal-13g-stand.md`: вход и отправитель из окна — своему процессу, чужому через реле,
  ProcessManager) и сверка C-139; обязательный пункт перед слиянием ступени 2.
- `get_all_devices` — имя без обработчика из логов стенда: группу получает его строка в `command_unknown`.

## Дополнения поправки 95 (2.1a: стадия 0 — CHANGES REQUESTED; замены приняты лидом, `amend` разрешён владельцем 2026-11-30)

Главнее DESIGN, REDS и инъекций карточки `tasks/2.1a.md`.

### Поведение

- `journals().get("groups", {})`: `NullJournal.journals()` отдаёт `{}`. Элемент не dict или без `str` `title` — пропуск.
- Отступ подписи — `"  " * id.count(".")`, даже если предок не объявлен. `group_titles` — заголовки без отступа.
- `refresh()`: после разбора каталога и ДО `_read` выбор вне каталога становится `None`. Вернулась группа в каталог —
  выбор остаётся `None`.
- `next_page` `journals()` не зовёт и шлёт тот же `where`, что первая страница.
- Список: сигнал `currentIndexChanged`. `set_group` и `refresh()` — внутри ОДНОГО вызываемого под `_load`. Смена во время
  чтения не меняет выбор presenter; `_show` внешнего чтения возвращает список к `view.group`.
- `_show` ставит пункт по `view.group` (`None` → индекс 0), перезаполнение под `blockSignals(True)`.
- Список стоит в layout панели над строкой состояния; `action_buttons()` не меняется.
- `set_columns(..., None)` равно `{}`.
- Выбор свой у каждого раздела; переход между разделами его не меняет.

### Красные тесты (замены; остальные — как в карточке)

- Tester выбирает пункт через `combo.setCurrentIndex(combo.findData(id))`; список находит
  `findChild(QComboBox, "journal_group_<name>")`.
- Фейк журнала: RED 5, 6, 7 — фейк с колонкой `group` в паспорте (настоящий журнал пишет подсказку вне каталога как
  `""`). RED 8 — фейк отдаёт `unsupported` только на запрос с `where`.
- RED 4: 150 записей `system` и записи `devices`, выбрана «Система»: «Дальше» → `where` `prefix system` и `after`, 50
  строк; затем «Приборы» → `where` `prefix devices`, без `after`.
- RED 6: перед «Обновить» каталог получил `cameras` «Камеры» (по идентификатору раньше `devices`) →
  `currentData() == "system"`, в запросе `prefix system`.
- RED 7: ещё `currentIndex() == 0` и текст «Все группы»; группа вернулась в каталог, ещё «Обновить» — выбор тот же «Все
  группы», `read` без `where`.
- RED 10: и пункт списка, и ячейка — «Приборы».
- RED 11 (`tests/test_journal_panel.py`, `test_device_command_section_columns_from_yaml`): в ячейке группы `"devices"` →
  `"Приборы"`. Этот файл добавляется в FILES, меняет только tester и только этот литерал.
  `test_refusal_section_columns_from_yaml` (`""`) не меняется.

### Тесты автора (в дополнение к карточке)

- Смена группы из `read`: выбор прежний, «Дальше» шлёт прежний `where`.

### Инъекции (список вместо карточного)

| Поломка | Ожидаемые красные |
|---|---|
| чтение каталога в конструкторе | 2 |
| курсор не сброшен при смене группы | 4 |
| `where` только на первой странице | 4 |
| `_read` без `where` при выбранной группе | 3, 4, 6, 8 |
| ячейка — идентификатор | 5, 10, 11 |
| выбор сохраняется по индексу | 6 |
| выбор не сброшен в presenter на пропавшей группе | 7 |
| `set_group` вне `_load` | тест автора |

### Живой пункт

Перед «Обновить»: `backend_ctl send_command devices robot_point_list {}` (как в `tasks/2.6.md`).
