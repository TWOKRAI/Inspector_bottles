# Диагностика

Счётчики, `last_error`, строки лога об отказе, несобранная плоскость, статус сервиса, живая приёмка. Замер 1.6 и ADR пакета - `limits.md`.

## `STATS_KEYS` и счётчики журналов

Источник: основа; поправки 2, 13, 27, 49, 54, 66, 74, 78, 86, 89.

- `STATS_KEYS` = `process, boot, journals, storages, unknown_journal_writes, reserved_rejected, passport_unknown_keys,
  bad_records, bad_field_values, last_sweep_ts`.

Добавлены к `STATS_KEYS` (смысл - в названном файле):

| Ключи | Где смысл |
|---|---|
| `data_normalized` | `envelope.md` |
| `rejected_overrides` | `protection.md` |
| `config_rev` | `config.md` |
| `passport_bad_values` | `config.md`, `write.md` |
| `verifier_failed` | `protection.md` |
| `sweep_without_policy`, `sweep_policy_mismatch`, `clock_uncounted` | `retention.md` |
| `policy_rejected`, `reconfigure_applied`, `reconfigure_rejected` | `protection.md`, `after-1.0.md` |
| `command_untagged`, `command_route_off`, `command_route_bad` | `commands.md` |
| `storage_errors` | этот файл, «Последняя ошибка» |
| `undeclared_rejected` | `write.md` |
| `group_rule_bad`, `group_hint_undeclared`, `classify_failed`, `group_unknown_keys` | `groups.md` |

- `journals.<имя>`: `delivery, accepted, written, dropped_queue, lost_sink, retried, queue_depth, disabled, rejected_closed`,
  `inflight_on_close` (1.5j, «Сводка потерь»).
  Журналы паспорта есть в `stats()` с начала, прочие — с первого обращения на запись.
- Ещё у `journals.<имя>`: `collapsed` (`write.md`), `last_error` и `purged` (этот файл), `unclassified` (`groups.md`).

## Отказ хранилища: `StorageFailure` и `describe_failure`

Источник: поправки 73, 74.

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

## Последняя ошибка: `last_error`

Источник: поправки 73, 74.

- `last_error` = `None` или `{"op": "write"|"read"|"purge"|"policy", "cause": str, "code": str, "ts": float}` (`ts` —
  `time.time()` отказа). Место у журнала: `stats()["journals"][имя]["last_error"]`.
  Успех `last_error` не сбрасывает (это «последняя ошибка», а не «состояние»).
  `op` бывает и `open`.
- Последняя ошибка хранилища — в `stats()["storage_errors"][имя]` (`last_error` или `None`, по ключу на каждое хранилище
  конфига; ключ `STATS_KEYS`), а не в `stats()["storages"][имя]`.
- `policy`: `op="policy"` ставит только такт уборки (`_sweep_policy`); `_policy_rev` в `stats()` `last_error` не пишет. Строка
  `хранилище журнала %r: политика не удалась: <cause> <code>` заменяет `_warn_policy_once` для отказа `policy()`.
- Несобранное не-default хранилище: `make_journal_sink` отдаёт `Journal` ошибки сборки хранилищ; `storage_errors.<имя> =
  {op: "open", cause, code, ts}`; `read` журнала на нём — `error.detail = "<cause> <code>"` (в тестах текст `detail` этого случая не сверяется: `grep` по `Services/journal/tests`, `backend_ctl/tests`, `process_module/tests` — 0).
- `publish_policy`: `failed[имя] = f"{cause} {code}".strip()` из `describe_failure` (было имя класса, `policy.py:187, 197`). То же —
  строки лога `journal.py:1052` (чтение) и `:1278` (закрытие хранилища).
- `read` с отказом хранилища: `error.detail = f"{cause} {code}".strip()`.
- `stats()["journals"][имя]["purged"]` — сумма возвратов `storage.purge` этого журнала с начала жизни журнала.
- `_note_failure` строку не печатает: возвращает её или `None`; печатает зовущий вне замков (в `_store` — через `deferred`,
  `journal.py:698-699, 937-939`). `describe_failure` и `_note_failure` не бросают (атрибуты чужого исключения — в `try`).
  Счётчики потерь (`lost_sink` и др.) растут до диагностики.
- Короткий возврат `write_batch` без исключения → `last_error` `{op: "write", cause: "ShortWrite", code: ""}`, строка по
  общему правилу. `_require_port` в `store.py:343-347` бросает
  `StorageFailure` с `failure_cause = "NoPort"`.

## Строка лога об отказе

Источник: поправки 74, 75, 81, 84.

- `op` — `write`, `read`, `purge`, `policy`, `open`. В строке лога слово: `write` → «запись», `read` → «чтение», `purge` →
  «уборка», `policy` → «политика», `open` → «открытие». Форма: `журнал %r: <слово> не удалась: <cause> <code>`; у хранилища —
  `хранилище журнала %r: <слово> не удалась: <cause> <code>`.
- Слот повтора строки отказа — на пару «журнал и операция» (у хранилища — «хранилище и операция»), а не один на журнал.
  Ключ слота — `(cause, code)`. Строка — если ключ отличен от ключа прошлой строки этого слота, или ключ тот же и прошло не
  меньше 3600 с по `time.monotonic()`.
- Сравнение и отметка — под `_stats_lock`. На пути успеха никакой работы.
- На один отказ не больше одной строки лога. Есть `state` → строка журнала по ключу журнала. `state` нет (`policy`, `open`) →
  строка хранилища по ключу хранилища. Для `open` она заменяет «хранилище журнала %r не поднялось (…)» (`wiring.py:87`);
  строка журнала при сборке (`journal.py:441`) остаётся.
- Слова строки: для `read` и `open` — «… не удалось» («чтение не удалось», «открытие не удалось»), для остальных — «не удалась».
- Часы строки лога — через атрибут модуля: `Services.journal.journal.time.monotonic`; тест подменяет `journal.time` объектом
  с `time`, `monotonic`, `sleep`.
- Пустой `code`: строка лога кончается на `cause`, без хвостового пробела.
- Строки об отказе идут в логгеры `Services.*`; на один отказ записи — ровно одна строка.

## Несобранное хранилище и политика

Источник: поправки 74, 75.

- Литералы тестов: стенд — `_WiringSvc` (`process_module/tests/test_journal_seam.py:40`); конфиг —
  `{"factory": "Services.journal.wiring:make_journal_sink", "config": {"default_storage": "main", "storages": {"main":
  {"factory": "Services.documents.wiring:make_journal_storage", "config": {"db_path": <файл>}}}, "journals": {"verdict":
  {"delivery": "sync"}}}}`. Мусорный файл: фабрика бросает `sqlalchemy` `DatabaseError`, `orig.sqlite_errorname ==
  "SQLITE_NOTADB"` (проба стадии 0); `sink_error.class == "DatabaseError"`. Затёртый на ходу заголовок → `detail ==
  "DatabaseError SQLITE_NOTADB"` (проба стадии 0).

## Плоскость объявлена, но не собрана

Источник: поправки 73, 74, 75, 81, 82.

- Ключ `"sink_error"` в `document_plane_report(svc)["documents"]` — только после отказа: `{"stage": "factory" | "shape", "class": str, "cause": str, "code": str, "ts": float}`; `class` — имя
  класса исключения (`stage="shape"` — `"NoAppend"`), `cause`/`code` — атрибуты `failure_cause`/`failure_code` по
  образцам, иначе `""`. Без отказа ключей нет: прежние сверки отчёта литералом не меняются.
- Потери записи без плоскости — `documents.without_sink` (`plugins/base.py:392-400`). Записи в `NullJournal` считаются
  туда же счётчиком процесса — «Сводка потерь (задача 1.5j)» (поправка 101 отменила прежнее «`NullJournal` не меняется»).
- Пока `sink_error` есть, строка
  `note_document_without_sink` говорит «плоскость не собрана (<class> <cause> <code>)» вместо «плоскость не объявлена».
- Пути записи в журнал, который не собран (проверено чтением кода, HEAD `bd2fd9ec0`): (1) `write_document` плагина →
  `note_document_without_sink`, счётчик `without_sink`; (2) команды `journal.*` → отказ `journal_not_wired`
  (`builtin_commands.py:759-763, 798-801`); (3) `journal_of`/`current_journal` → `NullJournal`, возврат 0/`False`; вне
  `Services/journal` их не зовёт никто; (4) аудит наблюдаемости: `layers.audit.sink` ставится только у собранного стока
  (`observability_wiring.py:1376`), без него запись остаётся в кольце аудита и строках лога, в `without_sink` не считается
  (внутренние счётчики модуля аудита не проверялись); (5) отказы команд: наблюдатель подписывается только у собранного
  стока (`observability_wiring.py:1364-1366`), без него отказ не пишется и не считается.
- Пути (4) и (5): только когда плоскость объявлена, но не собрана (`sink_error` есть), каждая запись аудита,
  которая ушла бы в сток, и каждый отказ команды, который получил бы наблюдатель, дают +1 `documents.without_sink` через
  `note_document_without_sink` (род `audit` или `command_refused`; источник — `source` аудита или имя команды). Механизм —
  в той же ветке отказа `wire_document_sink`: `layers.audit.sink` = счётная функция (возвращает `None`, поэтому запись
  аудита не получает `document_failed`) и счётный наблюдатель `add_observer(_COMMAND_OBSERVER_NAME, …)`, считающий только
  фазу `refused` (`command_manager.py:697`: `received`/`finished` идут лишь в режиме `full`). Исключение счёта ловится
  внутри: аудит и ответ команды не меняются. Плоскость собрана или не объявлена — ни функции, ни наблюдателя, работы нет.
  Новых счётчиков и ключей нет.
- Обе ветки отказа `wire_document_sink` (`stage "factory"` и `stage "shape"`: сток без `append`, `class "NoAppend"`) ставят
  `sink_error`, счётный `layers.audit.sink` и счётный наблюдатель.
- Счётные функции берут `note_document_without_sink` из модуля `observability_wiring` при каждом вызове (тест подменяет это
  имя бросающей функцией). Перехват нужен внутри счётной функции: аудит (`observability_audit.py:355-359`) и
  `CommandManager._notify` ловят отказ сами, поэтому наблюдаемый признак — отсутствие `document_failed` и `document_error`
  в записи аудита и отсутствие строки `Command observer 'documents' failed`.
- `sink_error` для ветки `factory` несёт `cause` и `code` из `describe_failure`; для `shape` — `cause == ""`, `code == ""`.
- Строка без стока: `плоскость не собрана (<class> <cause> <code>)`; пустые части не оставляют двойных и хвостовых пробелов.
- `sink_error.cause` и `code` — атрибуты `failure_cause` и `failure_code` исключения фабрики (их несёт отказ хранилища по
  умолчанию); нет атрибутов → `""` (класс исключения уже в `class`). Фреймворк `Services` не импортирует.
- Счётчик `without_sink` увеличивается под замком: писателей несколько (плагин, аудит, поток команд).
- Строка «плоскость не собрана (…)» сохраняет хвост «, ключ observability.documents.factory».

## Литералы тестов диагностики

Источник: поправки 74, 75.

- `test_retention_policy.py:352`: `failed["b_garbage"] == "DatabaseError SQLITE_NOTADB"` (было `isidentifier()`; новое значение
  из двух слов его не проходит).

## Статус сервиса: `status_report()` и `JournalService.get_status()`

Источник: поправки 46, 47, 55.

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
- `stats()` вернул `{}`: счётчики, `process`, `boot`, `config_rev` остаются 0 и `""`, исключений нет, прочие ключи — по состоянию журнала; `summary` не называет ни чисел, ни
  процесса: открытый журнал — `пишет: счётчики недоступны`, закрытый — `не пишет: журнал процесса закрыт`.

## Сводка потерь (задача 1.5j)

Источник: поправка 83; стадия 0 задачи 1.5j (2026-12-01, круг 2; прототип `scratchpad/d15j/proto2.py`).

**`BatchDrainWorker`** (общий: журнал, `store_tap`, логгер, `otel_export`).
- Корзины `counters()` и `get_info()` не пересекаются: `written`, `sink_failed` — как сейчас; `lost_on_close` — стоку не
  отдано (остаток
  канала; взятое потоком, но не отданное стоку), `<counter_name>` — вытеснение и запись после закрытия, новая
  `inflight_on_close` — отдано стоку, ответа к сроку `close` нет.
- `_push`: перед каждым куском под `_progress` — брошено → выход без счёта (остаток уже счёл `close`); иначе кусок
  помечен «отдан» (`_handed_items += n`). После брошенности сток не зовётся. Ответ по куску — одной секцией `_progress`:
  до брошенности — `written`/`sink_failed`, снять с полёта; после — `inflight_on_close −= n`, `written += принято`,
  `sink_failed += n − принято` (исключение — весь кусок). `finally` в `_push` решает нерешённое как `sink_failed`
  (после брошенности — только отданный кусок). Голос — вне замков; после брошенности голоса нет.
- `_drain_inline` берёт записи через `_take_batch` (отмечает полёт).
- `close` из кадра собственного стока (свой `_drain_inline`) очередь сам не сливает: остаток канала — `lost_on_close`.
- Отказ `Thread.start` у потока дренажа — не исключение пишущему. `_thread` ставится только поднятому потоку;
  принятая запись остаётся в очереди (`write` → `success`, `record` → `seq`), её пишут `flush`/`close` в своём потоке.
  Повтор старта — на записи, не чаще 1 с. Голос `batch_drain.<имя>.thread` — окном, вне замков. Новых корзин нет.
- `close(timeout)`: ждёт до срока чужой полёт — `_inflight_items` минус НЕРЕШЁННАЯ часть пачки, взятой этим же потоком
  (не вся пачка): `close` из стока или из своего `_drain_inline` себя не ждёт. Затем ВСЕГДА секция `_progress`: `_abandoned = True`; отданное → `inflight_on_close`; взятое
  и не отданное плюс остаток канала → `lost_on_close`; полёт обнулён. Счётчики — под `_counters_lock` внутри неё; порядок
  `_progress` → `_counters_lock`, обратного нет.
- `totals()` = `(written, sink_failed + lost_on_close + inflight_on_close + <counter_name>)`: второе — «не подтверждено
  записанным»; числа `close()` на закрытии у всех пользователей прежние; поздний ответ переносит запись в первое число.
  Всегда: принято = сумма пяти корзин + очередь + полёт.

**Журнал.** `stats()["journals"][имя]["inflight_on_close"]` — из воркера (у `sync` и без воркера — 0); `lost_sink` у
`queued` = `sink_failed + lost_on_close` воркера плюс свой. `Journal.dropped` — формула прежняя. `close()`/`flush()` —
`{"written","lost","pending"}`, `pending = accepted − written − lost` включает в полёте.

**`otel_export`** (`plugin.py`). `_queue_snapshot()` += `"inflight_on_close"`. `_drain_on_stop` и `_flush_queue` берут исход
из двух снимков `counters()`: дожато = Δ`written`, потеряно = Δ(`sink_failed + lost_on_close + <counter_name>`) — не убывает;
в полёте K = `counters()["inflight_on_close"]` после (в `FlushOutcome` K не добавляется). Строка останова: `otel flush: N
дожато, M потеряно` при K = 0, иначе `otel flush: N дожато, M потеряно, K в полёте на закрытии`. Обе строки идут уровнем
WARNING при M > 0 или K > 0. Во второй строке число после `)` = M + K (всё, что не дожато к сроку); при K > 0 за ним
`, из них в полёте K`. Докстринги `Services/otel_export/interfaces.py:136`, `:240` — новая форма строки.

**Несобранный журнал.**
- Фреймворк, `observability_wiring.py`: счётчик процесса под `_DOCS_WITHOUT_SINK_LOCK`.
  `note_unwired_journal_write(journal: str = "", count: int = 1) -> None`: `count <= 0` — ничего; иначе прибавить; первый
  раз за процесс — одна строка WARNING: флаг «сказано» ставится под замком ДО строки, строка — вне замка, логгер
  `FallbackLogger(__name__)` (`multiprocess_framework.modules._fallback`): `[documents] запись в журнал %r некуда: журнал процесса не сшит — дальше
  считаем молча, счётчик introspect.observability -> documents.without_sink`; имя — только `str`, до 64 символов, иначе
  `""`. `reset_unwired_journal_writes() -> None` обнуляет счёт и флаг строки. Не бросают.
- `document_plane_report(svc)["documents"]["without_sink"]` = счётчик svc + счётчик процесса. Нового ключа нет; MCP
  `journal op=stats` — тот же ключ (`_drop_zeros`). `wire_document_sink`, `unwire_document_sink`,
  `note_document_without_sink` не меняются.
- `NullJournal(*, on_drop=None)`: `_drop` зовёт `on_drop(journal, count)` вне `_lock`, исключение ловит. `_NULL` строится с
  `on_drop` = ленивый вызов `note_unwired_journal_write`. `journal` — имя из `record`; у `append`, `append_records` — `""`.
- `reset_current_journal()` обнуляет `_NULL.dropped` и зовёт `reset_unwired_journal_writes()`.

**`status_report()`** (девять ключей прежние). `lost` во всех ветках включает `_NULL.dropped`.
- Не сшит: `lost = _NULL.dropped`; при 0 `summary` прежний, иначе `не пишет: журнал процесса не сшит, потеряно N`.
- Сшит: `lost = journal.dropped + stats()["undeclared_rejected"] + _NULL.dropped`; форма `summary` прежняя.
- Закрыт: сумма `inflight_on_close` N > 0 → `не пишет: журнал процесса «p1» закрыт; в полёте на закрытии N`; при 0 прежний.
- `Journal.dropped` отказы необъявленным не включает (1.5g); в отчёте плоскости — `documents.journal.undeclared_rejected`.

## Литералы тестов 1.5j

Источник: стадия 0 задачи 1.5j, круг 2. `M` = `{"default_storage": "mem", "storages": {"mem": {"factory":
"Services.journal.memory_storage:make", "config": {}}}}`. Стоп-сток: каждый вызов ждёт свой `Event` (до 30 с), возвращает
длину; второй вид — бросает `RuntimeError`. «Сток вошёл» — ожидание вызова, 5 с. Блокирующее — в daemon-потоке с `join`. Файл Р6–Р9 — autouse-фикстура
`reset_current_journal()` до и после теста.
Воркер: `BatchDrainWorker(сток, 1000, counter_name="dropped", flush_interval_sec=5.0)` (будят порог `batch_size` и `flush(0)`).
- Р1. 50 записей, `flush(0)`, сток вошёл, `close(0.5)` → `(0, 50)`; `inflight_on_close 50`, `lost_on_close 0`. Отпустить,
  ждать поток 5 с → `inflight_on_close 0`, `written 50`, `totals() == (50, 0)`.
- Р2. `batch_size=10`: 1 запись, `flush(0)`, сток вошёл; ещё 25; отпустить только первый вызов; сток вошёл с 10;
  `close(0.3)` → `written 1`, `inflight_on_close 10`, `lost_on_close 15`, вызовы стока `[1, 10]`; отпустить → поток кончился за 2 с, вызовы стока `[1, 10]`,
  `written 11`, `totals() == (11, 15)`. HEAD: `lost_on_close 25`, `written 1` и после отпуска.
- Р3. Сток второго вида, 50 записей, `flush(0)`, `close(0.3)`, отпустить → `sink_failed 50`, `inflight_on_close 0`,
  `totals() == (0, 50)`.
- Р4. 1500 повторов, `sys.setswitchinterval(1e-6)` (вернуть в `finally`): сток `len`, `capacity 64`, `batch_size=1`,
  `flush_interval_sec=0.0005`, 3 записи, `close(timeout=0)`, ждать поток 2 с → `sum(totals()) == 3` и `written` = числу
  записей в стоке в каждом повторе. HEAD: 348 из 1500 больше 3; прототип: 0.
- Р5. `worker._ensure_thread = lambda: None`; 4 записи; `flush(0)` в daemon-потоке, сток вошёл; `close(0.3)` → `(0, 4)`,
  `inflight_on_close 4`; отпустить → `written 4`, `inflight_on_close 0`. HEAD: `close` → `(0, 0)`.
- Р6. Журнал `M` + `"journals": {"verdict": {"delivery": "queued", "queue": 1000}}`; хранилище — обёртка `MemoryStorage`
  (фабрика `f"{__name__}:make_blocking"`), `write_batch` ждёт `Event` и пишет в своё, `close()` ничего не закрывает.
  `bind_process("p1")`, 50 × `record("verdict", "x")`, `flush(0)`, сток вошёл с 50; `close(2.0)` → `{"written": 0, "lost": 0,
  "pending": 50}`; `verdict`: `accepted 50`, `written 0`, `lost_sink 0`, `inflight_on_close 50`; `dropped 0`; `summary ==
  "не пишет: журнал процесса «p1» закрыт; в полёте на закрытии 50"`. Отпустить → `written 50`, `inflight_on_close 0`.
  Контроль: `close()` обёртки закрывает `MemoryStorage` → после отпуска (ждать до 5 с) `written 0`, `lost_sink 50`,
  `inflight_on_close 0`.
- Р7. `reset_current_journal()`. Стенд `_WiringSvc` (`process_module/tests/test_journal_seam.py:40`), конфиг «Несобранное
  хранилище», мусорный файл: `wire_document_sink(svc) is None`; 5 × `current_journal().record("verdict", "x")` →
  `without_sink == 5`, `sink_error.class == "DatabaseError"`; `status_report()["lost"] == 5`, `summary == "не пишет:
  журнал процесса не сшит, потеряно 5"`. Затем `reset_current_journal()`; 5 записей ДО сшивки второго svc с годным
  файлом; сшить → `status_report()["lost"] == 5`, `without_sink` второго `== 5`; ещё 5 записей → те же 5.
- Р8. Не сшит: 2 × `current_journal().record("a", "e")` → `lost 2`; `reset_current_journal()` → `lost 0`, `summary ==
  "не пишет: журнал процесса не сшит"`. `NullJournal()` без `on_drop`: 3 записи → его `dropped 3`, `lost` 0.
- Р9. Журнал `M` + `"undeclared": "reject"`, `"journals": {"verdict": {"delivery": "sync"}}`, `bind_process("p1")`:
  2 × `record("verdict", "x")`, 3 × `record("verdcit", "x")` → `undeclared_rejected 3`, `dropped 0`; `status_report()`:
  `written 2`, `lost 3`, `summary == "пишет: процесс «p1», записано 2, потеряно 3"`.
- Р10. `otel_export`, стенд `test_f2_task24_acceptance.py`: `_boot` (не `_boot_blocked_with_pilot`) с `{"endpoint":
  "http://127.0.0.1:4318/v1/logs", "flush_timeout_ms": 200}`; отправка ждёт `Event`; 4 записи ОДНИМ конвертом; останов →
  `_queue_snapshot()["inflight_on_close"] == 4`, `lost_on_close 0`; строка `otel flush: 0 дожато, 0 потеряно, 4 в полёте на
  закрытии`; обе строки уровня warning; вторая: `не дожато за 0.2 с) 4, из них в полёте 4`. HEAD: `lost_on_close 4`,
  строка `… 4 потеряно`.
- Прежние тесты с новыми литералами. `test_batch_drain_close_race.py::test_close_zero_timeout_counts_every_accepted_record`:
  крюк на `_counters_lock` остаётся — `release.set()`, ждать возврат стока, `drain_thread.join(0.2)`; `outcome == (0, 4)`,
  после потока `totals() == (1, 3)`. `test_journal_hazards.py::test_close_with_frozen_queued_storage_returns_and_counts_lost`:
  `{"written": 0, "lost": 0, "pending": 3}`, `lost_sink 0`, `inflight_on_close 3`; `:470-489` — ключ
  `inflight_on_close` в наборе.
- Инъекции (предсказания лида): брошенное в `lost_on_close` → Р1, Р2, Р3, Р6; ответ после брошенности не считается →
  Р1, Р3, Р6; брошенность вне секции → Р4; «отдан» без проверки → Р2; `_drain_inline` без полёта → Р5; `_NULL` без
  `on_drop` или счётчик процесса вне отчёта → Р7; `status_report` без `_NULL.dropped` → Р7, Р8, без
  `undeclared_rejected` → Р9; `reset_current_journal` не обнуляет → Р8; `_queue_snapshot` без ключа → Р10.
- Щуп `test_close_with_frozen_queued_storage_returns_and_counts_lost` отпускает замороженную запись явно, после сверки
  (его `HazardStorage.close()` отпускал её раньше и гонялся со сверкой); затем `(written, lost_sink,
  inflight_on_close) == (3, 0, 0)` (поправка 101).

## Живая приёмка 1.5c

Источник: поправки 73, 74.

Сим, временная папка базы, запуск через `run.py` (`BackendHarness` зовёт `build()` напрямую — политики там нет). До первого
живого запуска на настоящем `data/` — копия `data/documents.db` (миграция только добавляет; первая уборка — по политике).
1. `introspect.observability` у `ProcessManager` и у процесса топологии: одинаковые `storages.path` и `policy_rev`;
   `journal.process` равен имени своего процесса.
2. Строка отчёта: как конфиг доходит до PM и GUI (путь:строка).
3. У обоих `storages.<main|hot>.policy_rev == config_rev`. Не равны — путь:строка, где конфиг процесса расходится с
   `resolved` (вход П3 задачи 1.5f; не блок).
4. Через 60 с работы у каждого процесса `unknown_journal_writes` — число; больше 0 — имена с `declared: False` из
   `journals()` в отчёт (их надо объявить до `undeclared: reject`).
5. Чужой `BEGIN IMMEDIATE` на `documents.db` 8 с, за это время хотя бы один вердикт: MCP `journal op=stats` →
   `documents.journal.journals.verdict.last_error` — `cause == "OperationalError"`, `code == "SQLITE_BUSY"`; в логе процесса
   одна строка «запись не удалась» с этой причиной; после снятия замка новых строк нет.
6. Второй запуск с мусорным `documents.db`: `documents.sink_error` — `stage == "factory"`, `code == "SQLITE_NOTADB"`; после
   записи вердикта `documents.without_sink > 0`, строка без стока говорит «плоскость не собрана»; старт процесса не упал.

## Живой показ в приёмке 2.6

Источник: поправка 49.

- Отказ команды без `observe_tag` виден в «Отказах команд» и отбирается по `op`.
