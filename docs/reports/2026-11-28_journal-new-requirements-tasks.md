# Черновик задач по требованиям владельца R1 и R2 (2026-11-28; для поправки 46)

Две задачи: `tasks/1.3e.md` (R1) и `tasks/1.1f.md` (R2). Разделитель `---` — граница файлов. Литералы — `draft-req-contract.md`.

---

# Task 1.3e: маршрут отказов команд — какая команда в какой журнал, журнал по умолчанию, счётчики

- **Level:** Senior · **Assignee:** tester (RED, слепо); developer (GREEN) <!-- lint-language: allow -->
- **Module contract:** public-api-change (`Services/journal`: поле `JournalSinkConfig.commands`, ключи `stats()` `command_route_off`, `command_route_bad`, ключ каталога `journals()["commands"]`); фреймворк не меняется
- **Dependencies:** 1.2 (отбор `where` в памяти), 1.3c, 1.4 (общий `wiring.py`), 1.1f (общие `interfaces.py`, `journal.py`; строго после). Коду 1.1c не нужна: умолчание кода — не писать; журнал по умолчанию включает 1.5 после 1.1c
- **Gate:** `red_gate.py` после RED; `pre_report_gate.py` после GREEN; `sentrux check .` — 0 новых нарушений слоёв
- **Atlas:** паспорт `services/journal`; после задачи `python -m scripts.atlas check`: 0 новых blocking

TASK: 1.3e — отказ любой команды до обработчика идёт в журнал по таблице настройки; фреймворк не правится     PLAN: plans/2026-11-27_journal-unified-service/plan.md
ROLE: tester
CHAIN: reviewer(стадия 0) -> tester(RED, слепо) -> developer(GREEN, break-injection) -> reviewer(sonnet, concurrency)

DESIGN (решено лидом):
  0. Литералы — `contract-v1.md` «Маршрут отказов команд (1.3e)». Слово владельца — `decisions.md`, поправка 45.
  1. `wiring.py`: `config["commands"]` → `JournalSinkConfig.commands` (dict, иначе `{}` и строка лога без значения — как `node`,
     `wiring.py:52-55`). Сегодня `make_journal_sink` берёт ключи поимённо (`:56-62`): без этого пункта таблица до журнала не дойдёт.
  2. `interfaces.py`: поле `JournalSinkConfig.commands: dict[str, Any] = {}`; `STATS_KEYS` += `command_route_off`, `command_route_bad`.
  3. `command_events.py::build_routes(raw) -> Routes` — чистая функция, её зовёт `Journal.__init__`. Разбор по строке: битая
     строка выбрасывается одна (`command_route_bad` +1, лог без значения). `Routes` неизменяем (`default: str`,
     `routes: MappingProxyType`); `Journal` держит ссылку и заменяет её целиком (1.5a).
  4. Выбор журнала в `observe` (фаза `refused`): `routes[command]` → непустой `str` `tag` → `default` → нет. «Не писать» →
     `command_route_off` +1. Ничего нет → `command_untagged` +1 (смысл 1.3c).
  5. Цель годна, только если журнал объявлен паспортом и `delivery == "queued"`; правило поправки 34 переходит из 4.1 сюда, для
     `tag` тоже. Имя на `_`, не `str`, необъявленный, `sync` → записи нет, `command_route_bad` +1, WARNING раз на имя цели.
     Выключен (`enabled`) — как в 1.3c. Запись — как в 1.3c, без изменений полей.
  6. `journals()["commands"] = {"default": str, "routes": {команда: журнал | ""}}` — действующая таблица после разбора.
  Отвергнуто: таблица в `observability.commands` фреймворка (фреймворк узнал бы журналы; правка горячего пути 1.7); тормоз
  частоты в наблюдателе (второй механизм рядом с 1.1c); приставки и узоры имён (аддитивно позже, если команд станет много).

BRIEF-OVERRIDE: кроме списка — по одной-две строки в сторожах автора: `Services/journal/tests/test_journal_hazards.py` (набор
`STATS_KEYS`); `Services/journal/tests/test_command_events_hazards.py:53-61` (`tag` не `str`: `command_route_bad` 1, `bad_records`
0) и `:80` (необъявленный `tag`: `command_route_bad` 1, `unknown_journal_writes` 0). Это правка по решению лида (правило поправки
34), не ослабление теста.
FILES:
  1. `Services/journal/interfaces.py`
  2. `Services/journal/journal.py` — ссылка на `Routes`, счётчики, ключ каталога, проверка цели
  3. `Services/journal/command_events.py` — `build_routes`, выбор журнала
  4. `Services/journal/wiring.py` — п. 1
  5. `Services/journal/tests/test_command_routes.py` — новый (tester; настоящие `CommandManager` и `Journal`)

REDS (<= 10, `path::test_name`):
  - test_command_routes.py::test_untagged_refusal_goes_to_default_journal (через `make_journal_sink`, не конструктор)
  - ::test_route_beats_tag_and_tag_beats_default
  - ::test_route_off_not_written_counted (`""` и `False`; положительный контроль в том же тесте)
  - ::test_bad_target_not_written_counted (необъявленный, `sync`, имя на `_`; через маршрут и через `tag`)
  - ::test_bad_route_entry_drops_only_itself (ключ не `str`, значение `5`, `True`, `None`; соседние строки работают; в логе нет значения)
  - ::test_no_commands_section_keeps_1_3c (нет секции → `command_untagged` +1, записи нет)
  - ::test_catalog_shows_effective_routes
  - ::test_filter_refusals_by_op_and_reason (`read` с `where` `{"op": …}` и `{"reason_code": …}` по журналу по умолчанию)

ACCEPTANCE: lead runs TESTS — REDS, тесты 1.3c и сторожа зелёные; `git diff --stat <база> -- multiprocess_framework` пуст (горячий путь 1.7 не тронут); паспорта в тестах — `delivery: queued`
  - [ ] инъекции: `tag` сильнее маршрута → красный `test_route_beats_tag_and_tag_beats_default`; без проверки `queued` → красный `test_bad_target_not_written_counted`; `False` не «не писать» → красный `test_route_off_not_written_counted`; `wiring.py` не передаёт `commands` → красный `test_untagged_refusal_goes_to_default_journal`

TESTS (из корня дерева; `<main>` = `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles`): `PYTHONUTF8=1 PYTHONPATH="$(git rev-parse --show-toplevel)" bash <main>/scripts/machine_gate.sh light <session> <main>/.venv/Scripts/python.exe -m pytest -q --tb=short -p no:cacheprovider <файлы поимённо>` — 5 из FILES, `test_command_events.py`, `test_command_events_hazards.py`, `test_journal_hazards.py`, `test_wiring_slice.py`.

OUT OF SCOPE: `system.yaml` (паспорт `command_refusal` и `commands.default` — 1.5, после 1.1c); горячая смена таблицы (1.5a); раздел окна (2.1); схлопывание (1.1c); отказ из обработчика (`success: False`); команды, снятые фильтром роутера; фаза `finished`; приставки имён.
TRAPS: наблюдатель на потоке отказа (отказ исполнителя — на потоке `submit`/`request_stop`, `command_manager.py:485-500`): никакого ввода-вывода кроме `record`, ни одного замка вокруг выбора — ссылка на `Routes` читается без замка. YAML 1.1: `off`/`no` → `False`. Тест «записи нет» — с положительным контролем (правило 1.3c). Новые имена в тестах импортировать внутри тестов.
HANDOFF IN: none

---

# Task 1.1f: место под права чтения — код `denied`, ключ `credential`, одна дверь чтения

- **Level:** Middle+ · **Assignee:** developer (REDS первыми) <!-- lint-language: allow -->
- **Module contract:** public-api-change (`Services/journal/interfaces.py`: `ERROR_DENIED`, `QUERY_KEYS` += `credential`, `IJournal.journals(q=None)`)
- **Dependencies:** 1.2 в дереве (хранилище в памяти сверяет ключи с `QUERY_KEYS`). Общие с 1.1c и 1.3e файлы — строго по очереди
- **Gate:** `pre_report_gate.py`; стадии 0 и слепого tester нет: DESIGN — одни литералы, цепочка Д47
- **Atlas:** паспорт `services/journal`; после задачи `python -m scripts.atlas check`: 0 новых blocking

TASK: 1.1f — зарезервировать место под права чтения так, чтобы права после 1.0 (3.4) не меняли формат и не переписывали вызывающих; поведение 1.0 прежнее (читать можно всем)     PLAN: plans/2026-11-27_journal-unified-service/plan.md
ROLE: developer
CHAIN: developer(REDS до правки `src`, break-injection) -> reviewer(sonnet, express)

DESIGN (решено лидом):
  0. Литералы — `contract-v1.md` «Место под права чтения (1.1f)». Образец места — порт автора 1.1a, но без порта: у чтения
     нет сохраняемого следа, порт и проверка добавляются в 3.4 без смены формата.
  1. `interfaces.py`: `ERROR_DENIED = "denied"` рядом с `ERROR_*`; `QUERY_KEYS` += `"credential"` (последним);
     `IJournal.journals(self, q: dict | None = None, /) -> dict` — docstring: `q` несёт только `credential`, в 1.0 не читается.
  2. `journal.py::_read`: `credential` снимается с копии запроса до `storage.read` всегда — хранилище ключа не видит; в страницу,
     `detail`, лог не идёт. `journals(q=None)`: `q` принимается и не читается. `NullJournal.journals(q=None)` → `{}`.
  3. Больше ничего: ни порта, ни настройки, ни счётчиков (это 3.4).
  Отвергнуто: порт `IReadGuard` и `read_guard` сейчас (+~0.3M; код без пользователя до 3.4); проверка в обработчике команды
  (окно читает `current_journal().read` в своём процессе мимо команд, 2.1 п. 1); проверка в хранилище (своя в каждом адаптере).

FILES:
  1. `Services/journal/interfaces.py`
  2. `Services/journal/journal.py`
  3. `Services/journal/tests/test_read_reservation.py` — новый (developer)

REDS (<= 10, `path::test_name`):
  - test_read_reservation.py::test_denied_code_and_credential_key_literals (`ERROR_DENIED == "denied"`, `"credential" in QUERY_KEYS`)
  - ::test_credential_not_passed_to_storage (хранилище-шпион: в его `q` ключа нет; запрос вызывающего не изменён)
  - ::test_credential_not_echoed_nor_logged (страница и `caplog`: ни ключа, ни значения-маркера)
  - ::test_read_with_credential_same_page_as_without
  - ::test_journals_accepts_q_and_null_journal_too

ACCEPTANCE: lead runs TESTS — REDS и `Services/journal/tests` зелёные; поведение без `credential` побитно прежнее
  - [ ] инъекции: не снимать `credential` → красный `test_credential_not_passed_to_storage` (шпион видит ключ); снимать с запроса вызывающего, не с копии → красный тот же тест (запрос вызывающего изменён)

TESTS (из корня дерева): `PYTHONUTF8=1 PYTHONPATH="$(git rev-parse --show-toplevel)" bash <main>/scripts/machine_gate.sh light <session> <main>/.venv/Scripts/python.exe -m pytest -q --tb=short -p no:cacheprovider Services/journal/tests/test_read_reservation.py Services/journal/tests/test_journal_contract.py Services/journal/tests/test_memory_storage_contract.py Services/journal/tests/test_journal_hazards.py`

OUT OF SCOPE: порт проверки и роли (`Services/auth`, 3.4 после 1.0); `credential` в `JournalReadParams` и параметры `journal.journals` (аддитивно с 3.1 п. 4); тексты окна (2.1, 2.4); `backend_ctl`; права на запись, уборку, `stats`.
TRAPS: значение `credential` — объект вызывающего: не `str()`, не копировать, не класть в лог. Сторож границ 1.2 держит одну дверь: чтение хранилища в обход `Journal` не добавлять. SQL-хранилище (1.4) ключа не увидит — журнал снимает его раньше.
HANDOFF IN: none
