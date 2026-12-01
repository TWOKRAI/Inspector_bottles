# Команды `journal.*` и MCP

Карта членов `IJournal` на команды, ответы команд, след в `audit`, инструменты `journal` и `journal_admin` в `backend_ctl`. Плоскость `journal` в событиях - `read.md`.

## Карта команд и области

Источник: поправки 2, 13, 14.

- `JOURNAL_COMMAND_MAP` (член `IJournal` → команда): `read`→`journal.read`; `journals`, `passport`, `capabilities`→`journal.journals`;
  `stats`, `dropped`→`introspect.observability`; `flush`→`journal.flush`; `purge_expired`→`journal.purge`;
  `reconfigure`→`config.reload`; `record`, `append`→`journal.record`. `JOURNAL_COMMAND_EXCLUSIONS`: `append_records` (пачка для
  кода со своим потоком), `close`, `bind_process` (только фреймворк), `command_observer` (зовёт только фреймворк).
- `JOURNAL_COMMAND_SCOPES`: `storage` (общее хранилище: отвечает любой один процесс) — `journal.purge`; `by_storage` (`storage`
  при `capabilities.shared`, иначе `process`) — `journal.read`; `process` (каждый процесс) — `journal.journals`,
  `journal.flush`, `journal.record`, `introspect.observability`, `config.reload`.
Константы (`interfaces.py`): `JOURNAL_COMMAND_MAP: dict[str, str]` — член → команда;
`JOURNAL_COMMAND_EXCLUSIONS: dict[str, str]` — член → причина (текст тест не проверяет);
`JOURNAL_COMMAND_SCOPES: dict[str, str]` — команда → `"storage" | "by_storage" | "process"`.

## Общий ответ и порядок отказов

Источник: поправки 2, 18, 60.

- Ответ каждой команды `journal.*`: `{"status": "ok"|"error", "process", "boot", "config_rev", ...}`; отказы `reason`:
  `journal_not_wired`, `journal_failed` (+ `_process_warn`), `bad_page` (страница не dict), `bad_params`, `unsupported`, `protected`,
  `undeclared`, `not_written`.
**Три ключа.** Каждый ответ `journal.*`, включая `journal.read` и все отказы, несёт `process`, `boot`, `config_rev`.
Значения — из `sink.stats()`; недоступны (стока или `stats` нет, бросил, не `dict`, значение не `str`) → `process` = имя
процесса, `boot` и `config_rev` = `""`. Сбой `stats` не меняет `status`.
**Порядок отказов** (`{"status": "error", "reason": …}` + три ключа): стока нет → `journal_not_wired`; у стока нет метода →
`unsupported`; негодные аргументы → `bad_params` (метод не зовётся); затем `undeclared`, `protected`; исключение →
`journal_failed` + `_process_warn`.
- Чужой тип аргумента отклоняет общий разбор параметров фреймворка в своей форме (`{"success": False, ...}`); `bad_params`
  и три ключа относятся к тому, что дошло до обработчика.
- Признак журнала у стока процесса — вызываемый `journals`. `DocumentStore` без него — хранилище, а не журнал, хотя с 1.4 у
  него есть `read`.
- Проверки на настоящем `Journal` живут в `Services/journal/tests`: тесты фреймворка `Services` не загружают.
> Спорное место: см. `questions.md`, В1.

## Формы команд

Источник: поправки 2, 18, 60.

- `journal.journals {}`; `journal.flush {"timeout": 0<t≤5, умолч. 2.0}`; `journal.purge {"journal": str}` →
  `purge_expired(journal=имя)`; `journal.record {"journal", "event"="diag", "summary"=""}` →
  `record(..., origin="backend_ctl")`; журнал не объявлен паспортом (`journals()[имя]["declared"]` ложно или имени нет) →
  `undeclared`; `protected` → отказ (вторая линия: `_` закрыт в журнале). Хвост — `journal.read` с `after`.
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
- Сток без `journals` или `purge_expired` → `journal.purge` отвечает `unsupported` (его старый `purge_expired(now=None)` имени
  журнала не принимает).
- Запись `journal.record` несёт `origin="backend_ctl"`, `author=""`.

## Команда `journal.read`

Источник: поправки 8, 12, 22, 26, 49, 60.

- Регистрация — `_register_journal_commands()` через `self._typed`; параметры `JournalReadParams` (`extra="forbid"`):
  `journal: Optional[Union[str, List[str]]] = None`; `where: Optional[Dict[str, Any]]`; `since`, `until`: `Optional[float]`; `text`,
  `after`: `Optional[str]`; `order: Optional[List[Any]]`; `fields: Optional[List[str]]`; `limit: Optional[int]`; все `= None`.
  Чужой тип → `{"success": False, "process", "command": "journal.read", "reason": str}` (разбор фреймворка). Без `journal`
  команда сама не отказывает: `status="ok"`, `error.code="bad_query"` от журнала.
- В `read` уходят аргументы без ключа `correlation_id`; прочие ключи не отбираются (неизвестный отклоняет журнал, `bad_query`).
- Успех — `{**page, "status": "ok"}`, в том числе при `page["error"] != None`. Отказ — `status="error"` и `reason`: нет вызываемого `read`
  или `journals` → `journal_not_wired`; бросил → `journal_failed`; не dict → `bad_page`.
- Страница идёт через `_boundary_safe(page, max_depth=40)`; предел 4 прочих команд не меняется (`max_depth` — необязательный
  параметр, умолчание `_BOUNDARY_MAX_DEPTH`).
- Сток без `read` или без `journals` → `journal.read` отвечает `journal_not_wired`: чтения мимо журнала нет (в нём права
  1.1f, предел страницы, паспорта).
- Отказ `denied` отдаётся как любая страница с ошибкой (`read.md`).
- Регистрация — кортежем таблицы метода `_register_journal_commands` (прямой `register_command` краснит
  `test_command_contract_oracle.py`). В `_wired()` файла `test_command_param_types.py` добавляется
  `bc._register_journal_commands()`. Автор обязан тестом показать: обычная полная регистрация `BuiltinCommands` даёт
  команду `journal.read` (забытый вызов не краснил ни одного теста).

## След в `audit`

Источник: поправки 2, 18, 66, 92.

**След в `audit`.** Пишут `journal.purge` и `journal.record` на исходах: успех,
`undeclared`, `protected`, `not_written`, `journal_failed`. Не пишут на `journal_not_wired`, `unsupported`, `bad_params`.
Вызов: `process_observability_layers(svc).audit.record("journal", origin="command:<команда>", key=<журнал>, ok=…,
error=<reason при отказе>, op=<команда>)`. Действие `"journal"` входит в `ACTIONS`, и такие записи **не схлопываются**: два
одинаковых вызова — две записи кольца и два документа `kind="audit"`.
- След `config.reload` секции `documents` — тем же писателем аудита наблюдаемости (задача 1.5b, `after-1.0.md`).
- Документ аудита — `data["mechanism"]` = механизм (`command:<команда>` и т. п.); поле `origin` = `""` у механизма
  `command:*`, иначе `"system"`. Запись кольца, `entries()`, строка лога и `introspect.observability` не меняются.

## Инструменты `backend_ctl`

Источник: поправки 2, 29, 31.

**MCP `backend_ctl` (1.3b).** Инструмент `journal` (класс `read`): `op` ∈ `journals, read, stats`; `journal_admin` (класс `write`,
аудит): `op` ∈ `flush, purge, record`. Настройка — существующий `config_reload_verified`. Команды `process`-области — всем
процессам из `capabilities`; свод по процессам `{"by_process": {имя: ответ}, "missing": [имя]}`, без суммы.
**Аргументы.** `journal`: `op` (обяз.; `journals`, `read`, `stats`), `process`, `journal`, `where`, `since`, `until`,
`text`, `after`, `order`, `limit`, `timeout`. `journal_admin`: `op` (обяз.; `flush`, `purge`, `record`), `journal`,
`event`, `summary`, `process`, `flush_timeout`, `timeout`. `full` — общий ключ инструментов. В `data` команды идут только
переданные и не-`None` параметры самой команды; `op`, `process`, `timeout`, `full` не идут. `timeout` — ожидание ответа;
`flush_timeout` уходит в `journal.flush` как `timeout`, ожидание тогда не меньше `flush_timeout + 2`. `process` — имя,
список имён или `"all"`. Отказ инструмента: `{"success": False, "error": <текст без значений аргументов>}`.
**Таблица `OPS`** (`op` → команда, область): `journals`→(`journal.journals`, `process`); `read`→(`journal.read`,
`by_storage`); `stats`→(`introspect.observability`, `process`); `flush`→(`journal.flush`, `process`); `purge`→
(`journal.purge`, `storage`); `record`→(`journal.record`, `process`).

## Свод (`journals`, `stats`, `flush`, `record`)

Источник: поправки 29, 31, 33.

Ожидаемые — `list(driver.capabilities().processes)`, суженные
`process`. Ответ `{"success": not missing, "by_process": {...}, "missing": [...]}`: запись есть на КАЖДОЕ ожидаемое имя
(имя вне топологии → `{"success": False, "error": "not_in_topology"}`). `missing` — имена с неуспешным ответом: для
`journal.*` `status != "ok"`; для `stats` `success is not True`, нет `documents.journal` или в нём `error`. Пустой список
ожидаемых → `{"success": False, "error": "список процессов пуст", "by_process": {}, "missing": []}`. Суммы нет.
- `process`: имя, которого нет в `capabilities()`, не выпадает: запись `not_in_topology`, имя в `missing`, ему не шлют.
  `[]` — тот же отказ, что пустой список ожидаемых. Узоров нет: строка — это имя. `process` сужает и обход `purge`.
- `record` — свод: `process` обязателен (имя, список или `"all"`).
- Список процессов взять неоткуда (молчит карточка `ProcessManager`, топология не получена) → отказ свода и `purge`
  `{"success": False, "error": "топология не получена", "by_process": {}, "missing": []}`, команда никому не уходит.
  `read` это не касается.
- Раздача не получила топологию (пустой `batch["topology"]`) → запись процесса `error: "topology_unavailable"`, а не
  `not_in_topology`; `purge` с такой записью идёт к следующему процессу.
- `process: []` — отказ до первого обращения к бэкенду.

## `read` и изменяющие операции

Источник: поправки 29, 31, 33.

**`read`** — не свод: `process` обязателен, одно имя; нет его, список или `"all"` → отказ без IPC; ответ — страница этого
процесса как есть. Курсор `after` принадлежит паре (процесс, журнал). Без `limit` уходит `limit=20`.
- `read`: имя с `*`, `?`, `[` → отказ без IPC; прочее имя не проверяется, ответ как есть.
**Изменяющие.** `purge` и `record` без непустого `journal` → отказ без IPC. `record`: `process` обязателен. `purge`:
процессы по порядку ожидаемых, до первого ответа, который не timeout, не `journal_not_wired`, не `unsupported` и не
«нет обработчика команды»; форма та же, `by_process` — только спрошенные. У хранилища в памяти (`shared=False`) уборка
одного процесса память других не трогает.
- `purge`: дошёл до пригодного ответа и он `ok` → `success True`, `missing []` (пропущенные процессы — только в
  `by_process`). Иначе `success False`, `missing` — все спрошенные. Имя вне топологии пропускается, обход идёт дальше.
- `flush_timeout`: диапазон проверяет команда; не число → отказ инструмента без IPC.
- Описание инструмента `journal` предупреждает: при `_truncated` у `read` по `next` не идти, повторить с меньшим
  `limit` или `full`.

## Размер ответа и подсказки обзора

Источник: поправки 29, 31, 32.

**Размер ответа.** Без `full`: `journals` — на процесс `{status, boot, config_rev, journals: [объявленные имена]}`;
`stats` — только `success`, `process`, `documents`, а числовые ключи со значением 0 внутри `documents` опущены (`bool`
остаются). Имена процессов и `missing` читаются при 8 процессах с полными каталогами. `_UNCAPPED_TOOLS` не меняется.
- Неуспешная запись свода не сжимается. Это запись без успешного ответа процесса (timeout, отказ, `not_in_topology`). Ответ
  `stats`, успешный на проводе, но попавший в `missing` (нет `documents.journal`), сжимается как обычный: иначе 8 таких
  процессов не помещаются в ответ, а до 1.5 так выглядит живая система.
- `documents.journal == {}` — то же, что нет ключа (`Journal.stats()` отдаёт `{}` при своём сбое): процесс в `missing`.
**Подсказки обзора.** Источник — уже полученный `introspect.observability`: `documents.dropped`,
`documents.journal.journals.<имя>.lost_sink` и `.dropped_queue`, `documents.journal.verifier_failed`,
`documents.journal.sweep_without_policy` (нет — 0). Хоть один > 0 → ровно одна подсказка на процесс
`{"kind": "journal_loss", "process", "detail": "lost_sink[audit]=3, …"}`. Нет ключа `journal` и `dropped` 0 — тишина.
`documents.journal == {"error": …}` → `{"kind": "journal_stats_failed", "process", "detail": …}`.
- Подсказки: `journal_stats_failed` и `journal_loss` независимы (у процесса могут быть обе). `detail` у `journal_loss` —
  `имя=N` или `имя[журнал]=N` через `", "`.
