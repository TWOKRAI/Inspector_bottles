# Task F1k: `KeyedExecutor` — потолок ждущих на ключ, снятие ждущих `cancel_pending`, служебная запись `sticky`

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`KeyedExecutor`, протокол `OrderedExecutor`, `ExecutorSpec`)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** 0.1 (для F1k — стадия 0 этой задачи); вердикты `cto` 2026-11-30: П-СТОП (`design.md` §8, круг 3 —
  `reports/F1k.review-r1.md`), П-ПАУЗА (§8а). Перед F1c, F1p

TASK: F1k — три механизма исполнителя, основа правила П-СТОП (C-138)     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо по ACCEPTANCE) -> you(GREEN, хазард-тесты, break-injection) -> reviewer(concurrency)
BRIEF-OVERRIDE: 7 путей — README модуля и отдельный файл хазард-тестов обязательны при смене публичного API.

## DESIGN (decided by the lead — you type it, you do not derive it)

«Обычная запись» — поставленная без `sticky`; «служебная» — со `sticky`.

  Д1. Потолок на ключ. `max_pending_per_key: int | None = None` в `KeyedExecutor.__init__`; `< 1` -> `ValueError`
      `KeyedExecutor '<name>': max_pending_per_key должен быть >= 1` (значение в текст не кладётся). Счёт — словарь
      «строка ключа -> число ждущих записей, чей ключ её содержит». Отказ `executor_busy`, если хотя бы для одной строки
      ключа новой обычной записи счётчик `>=` потолка; проверка после общего потолка. Записи `key=None` в счёт не входят
      и потолком по ключу не ограничены. Исполнение на месте (`inline_if_idle`, повторный вход) не считается. Свой
      WARNING (раз до опустевшей очереди): потолок и имя операции, без значения ключа. Счётчик меняется под замком в
      каждом месте, где запись входит в `_pending` или покидает его: постановка, `_take_runnable_locked`,
      `_drain_locked`, `cancel_pending`, замена по имени (Д6). Причина: один прибор не занимает всю общую очередь (F1a).
  Д2. `cancel_pending(key) -> tuple[int, bool]`; `key`, не равный `None`, приводится `frozenset(key)`. Под
      замком исполнителя: снять все ЖДУЩИЕ ОБЫЧНЫЕ записи, чей ключ пересекается с `key`, поправить счётчики,
      `_busy_warned=False` при пустой очереди, `notify_all`, прочитать «занято». Вне замка — на вызывающем потоке, до
      возврата, в порядке подачи — каждой снятой `reply({"success": False, "error": PREEMPTED})` ровно один раз (инвариант
      `_reject_all` при `BaseException` сохранить: параметр `error` появляется только у `_reject_all`). Служебные записи не снимаются и в
      первый элемент не входят — ни по ключу, ни при `None`. Обычные `key=None` по ключу не снимаются;
      `cancel_pending(None)` снимает все обычные, и `key=None`. «Занято»: для ключа — исполняется запись с пересекающимся
      ключом или запись `key=None`, ИЛИ ждёт служебная запись с ключом, пересекающимся с `key` (служебная `key=None` не в
      счёт); для `None` — исполняется хоть что-то ИЛИ ждёт хоть одна служебная. После `request_stop` не бросает.
      Подача из `reply` снятой — обычная постановка, этим вызовом не снимается и не исполняется на месте, даже когда
      `cancel_pending` вызван из `action` этого исполнителя (то же для `reply` заменённой служебной). Вложенная операция,
      исполняемая на месте, в «занято» входит: при `serial=True` или родителе `None` её ключ бывает вне ключа родителя.
      Порядок между `preempted` снятой и ответом исполняемой того же ключа не гарантирован. `BaseException` из `reply`
      заменённой служебной выходит из `submit`, новая запись уже принята. `PREEMPTED = "preempted"` рядом с `EXECUTOR_BUSY`
      (`:50`), в `__all__`. Причина: П-СТОП п.1; «занято» со служебной — зонд `cto`: без этого последним на проводе
      оказывается не стоп.
  Д3. Протокол `OrderedExecutor` (`worker_module/interfaces.py`): метод `cancel_pending` с тем же контрактом и параметр
      `sticky` у `submit`; в Post `submit` — отказ по потолку на ключ и ответ `preempted`. Причина: F1c и F1p знают
      только протокол (ADR-WRK-005).
  Д4. `executor_manager.py::ExecutorSpec`: `max_pending_per_key: int | None = Field(default=None, ge=1)` и
      `preempt_on_pause: bool = False` (метка для прохода паузы F1p). `_create` передаёт потолок в конструктор. Оба
      ключа — в `describe()` каждого СОЗДАННОГО исполнителя (`kind="keyed"`); запись `registered` без изменений
      (`test_executor_manager_hazards.py` сравнивает её целиком). Причина: по `describe()` хаб проверяет защиту СТОП.
  Д5. Без новых вызовов поведение прежнее: существующие тесты `worker_module` проходят без правок.
  Д6. `submit(..., *, sticky: str | None = None)` — служебная запись (повтор СТОП F1c, барьер паузы F1p). При `sticky`:
      (1) принимается мимо `max_pending` и `max_pending_per_key`; закрытие и `should_reject` действуют как прежде
      (`system_stopping`); (2) под тем же замком ждущая запись с тем же `sticky` и РАВНЫМ ключом снимается, вне замка ей
      `reply({"success": False, "error": "preempted"})` ровно один раз; новая встаёт в хвост; (3) `cancel_pending` её не
      снимает; `request_stop` и `should_reject` снимают, как любую; (4) счётчики ждущих её учитывают. `inline_if_idle`
      при `sticky` не действует (всегда в очередь); повторный вход из `action` — как сегодня, на месте. Ответ заменённой — на вызывающем потоке, вне замка, до возврата
      `submit`. При исполнении на месте `sticky` игнорируется, замены по имени нет. Причина: повтор
      СТОП не вправе пропасть от чужого СТОП или паузы (вердикт `cto`, круг 3).

## FILES (complete list — nothing else; need another file -> stop and ask the lead)

  1. `multiprocess_framework/modules/worker_module/keyed_executor.py` — Д1, Д2, Д6
  2. `multiprocess_framework/modules/worker_module/interfaces.py` — Д3
  3. `multiprocess_framework/modules/worker_module/executor_manager.py` — Д4
  4. `multiprocess_framework/modules/worker_module/tests/test_keyed_executor_preempt.py` — слепой тестер; не править
  5. `multiprocess_framework/modules/worker_module/tests/test_keyed_executor_preempt_hazards.py` — автор
  6. `multiprocess_framework/modules/worker_module/DECISIONS.md` — абзац «Дополнение (F1k)» внутри ADR-WRK-005, без нового
     заголовка `## ADR-…`: `preempted` уходит раньше ответа исполняемой того же ключа; служебная запись допускает
     `len(pending) > max_pending`; кто вправе ставить `sticky`
  7. `multiprocess_framework/modules/worker_module/README.md` — таблица API, правила потолков, `ExecutorSpec`, `describe()`

## REDS (`test_keyed_executor_preempt.py::`)

  test_per_key_cap_refuses_only_that_key (A1) ·
  test_cancel_removes_key_only (A2: возврат и «следующая принята»; A3, A4) ·
  test_cancel_replies_once_preempted (A2: ответы по разу и действия снятых не вызваны; A8) · test_none_key_and_cancel_all (A5, A6, A7, A9) ·
  test_sticky_over_ceilings (B1, B2) · test_sticky_survives_cancel (B3, B4, B5) · test_sticky_replaces_same_name (B6) ·
  test_busy_counts_waiting_sticky (B7) · test_close_paths_drop_sticky_and_counters (C1, C2) · test_config_and_describe (C3, C4)

## ACCEPTANCE

Только публичный API: `KeyedExecutor(name, worker_manager=…, …)`, `submit`, `cancel_pending`, `request_stop`,
`shutdown`; `WorkerManager(manager_name=…, process=None).initialize()/shutdown()`;
`ExecutorManager(name, worker_manager=…).initialize()/create/get/describe/shutdown`; `ExecutorSpec`
(`worker_module.executor_manager`). Ключи — `frozenset`. «Исполняется» = тест дождался события, выставленного
из `action`, и держит `action` на втором событии. «Принят» = `submit` вернул `True`, `reply` не звался. «Провод» — список,
в который пишут `action`. Любое ожидание — со сроком.

A. Потолок и снятие
  - A1. `max_workers=1, max_pending=64, max_pending_per_key=3`: исполняется A; из 4 подач на A три приняты, 4-я -> `False`,
    reply `{"success": False, "error": "executor_busy"}`; подача на B принята. Всё освобождено и исполнено -> снова
    блокер A и 3 на A приняты.
  - A2. Состояние A1 до освобождения (ждут 3×A и 1×B): `cancel_pending({"A"}) == (3, True)`; к возврату три reply
    `{"success": False, "error": "preempted"}` по разу; следующая подача на A принята; после освобождения действия трёх
    снятых не вызваны, действие B вызвано один раз.
  - A3. `max_workers=2`, исполняется только B: `cancel_pending({"A"}) == (0, False)`.
  - A4. `max_workers=1, max_pending_per_key=1`, исполняется Z, ждёт `{A,B}`: подача `{B}` -> `executor_busy`, подача `{C}`
    принята; `cancel_pending({"A"}) == (1, False)`; подача `{B}` принята.
  - A5. Исполняется B, ждёт X с `key=None`: `cancel_pending({"A"}) == (0, False)`, reply X не звался;
    `cancel_pending(None) == (1, True)`, X получил `preempted`. `max_pending_per_key=1`: две подачи `key=None` при блокере
    приняты обе.
  - A6. Пусто: `cancel_pending({"A"}) == (0, False)` и `cancel_pending(None) == (0, False)`.
  - A7. `max_workers=1`; одна исполняется, две обычные и одна служебная ждут: `cancel_pending(None) == (2, True)`, повторно `(0, True)`.
  - A8. Исполняется A, ждут две обычные на A; reply первой бросает `RuntimeError`: `cancel_pending({"A"})` возвращает `(2, True)`, исключение не
    выходит, второй reply получил `preempted` один раз.
  - A9. Исполняется запись `key=None`: `cancel_pending({"A"}) == (0, True)`.
B. Служебная запись
  - B1. `max_workers=2, max_pending=2`: исполняются `run` A (после события пишет `run:A`) и медленная B, ждут две B.
    `cancel_pending({"A"}) == (0, True)`; тест сам пишет `stop:A`; подача stop A без `sticky` -> `executor_busy`; с
    `sticky="stop"` принята; обычная подача A после неё -> `executor_busy`; после освобождения провод A
    `["stop:A", "run:A", "stop:A"]`.
  - B2. `max_pending_per_key=1`, `max_workers=1`, исполняется A: служебная `"s1"` на A принята; обычная A ->
    `executor_busy` (служебная учтена); служебная `"s2"` на A принята.
  - B3. `max_workers=4`; `run` на A исполняется; `cancel_pending({"A"}) == (0, True)`; `submit(stop, A, r,
    sticky="stop:stop")` принят; `cancel_pending(None) == (0, True)`; освобождение -> провод `["run", "stop"]`, `r`
    получил итог один раз.
  - B4. `move` на D исполняется; служебные `"s1"` (пишет `stop`) и `"s2"` (пишет `clear_queue`) на D;
    `cancel_pending({"D"}) == (0, True)`; освобождение -> `["move", "stop", "clear_queue"]`.
  - B5. D исполняется, ждёт служебная с `key=None`: `cancel_pending({"A"}) == (0, False)`,
    `cancel_pending(None) == (0, True)`; после освобождения `cancel_pending(None)` опрашивается со сроком 2 с и становится
    `(0, False)`.
  - B6. `move` на D исполняется; служебные по порядку `"a"` (пишет `a1`), `"b"` (`b1`), `"a"` (`a2`), все на D: reply
    первой `"a"` — ровно один `{"success": False, "error": "preempted"}`; освобождение -> `["move", "b1", "a2"]`. До освобождения `move` подача `"a"` на ключе E не заменяет ждущие на D: их `reply` этим не звались, провод D после
    освобождения прежний.
  - B7. `max_workers=1`; `move` на D исполняется; обычная `slowB` на B ждёт; служебная `"p"` на D (пишет `park`);
    освободить `move`, дождаться взятия `slowB`; `cancel_pending({"D"}) == (0, True)`, `cancel_pending({"C"}) == (0, False)`,
    `cancel_pending(None) == (0, True)`; освободить -> провод D `["move", "park"]`.
C. Закрытие и конфиг
  - C1. `max_workers=2, max_pending_per_key=1`, `should_reject` управляется тестом; исполняется A, ждут обычная A (принята)
    и служебная на A (`sticky="s"`, принята): `should_reject` -> `True` -> обе ждущие в пределах 3 с получают
    `system_stopping`; затем `False` -> подача на A принята (счётчик очищен).
  - C2. После `request_stop` подача со `sticky` -> `False`, reply `system_stopping`; то же после `shutdown`.
  - C3. `KeyedExecutor(…, max_pending_per_key=0)` -> `ValueError`, в тексте нет подстроки `получено`;
    `ExecutorSpec(max_pending_per_key=0)` -> `pydantic.ValidationError`; `manager.create("x", {"max_pending_per_key": 0})`
    -> `ValueError`.
  - C4. `manager.create("io", {"max_workers": 1, "max_pending_per_key": 1, "preempt_on_pause": True})`: в
    `describe()["executors"]["io"]` `preempt_on_pause is True`, `max_pending_per_key == 1`; у `create("d", {})` — `False` и
    `None`; на `"io"` при блокере A и одной ждущей A (принята) следующая -> `executor_busy`.

## Хазард-тесты автора (обязательны, слепой тест это не держит)

  `BaseException` из `reply` внутри `cancel_pending`: остальные снятые всё равно получают ответ; «занято» для
  `cancel_pending(None)` при одной только ждущей служебной (через публичный API почти не наблюдаемо — тест или
  письменное «не проверяем»); подача со `sticky` изнутри `action` того же исполнителя.

## Инъекции (предсказания лида; набор — по файлу тестера)

  | # | Поломка | Красные |
  |---|---|---|
  | J1 | снятие не уменьшает счётчик | test_cancel_removes_key_only |
  | J2 | взятие в работу не уменьшает счётчик | per_key_cap_refuses_only_that_key, cancel_removes_key_only, cancel_replies_once_preempted, close_paths…, config_and_describe |
  | J3 | «занято» считает любую исполняемую, а не по ключу | cancel_removes_key_only, none_key_and_cancel_all, sticky_survives_cancel, busy_counts_waiting_sticky |
  | J4 | `reply` уходит, запись остаётся в `_pending` (счётчик уменьшен) | cancel_replies_once_preempted, none_key_and_cancel_all |
  | J5 | снятие по ключу задевает `key=None` | test_none_key_and_cancel_all |
  | J6 | служебная не обходит общий потолок | test_sticky_over_ceilings |
  | J7 | `cancel_pending(None)` снимает служебные | sticky_survives_cancel, none_key_and_cancel_all, busy_counts_waiting_sticky |
  | J8 | снятие по ключу снимает служебные | sticky_survives_cancel, busy_counts_waiting_sticky |
  | J9 | нет замены по имени | test_sticky_replaces_same_name |
  | J10 | замена на месте, а не в хвост | test_sticky_replaces_same_name |
  | J11 | «занято» без ждущих служебных | test_busy_counts_waiting_sticky |
  | J12 | `_drain_locked` не чистит счётчик | test_close_paths_drop_sticky_and_counters |

  Служебную запись держат и другие тесты (B1, A7): лишний красный сверх предсказания — находка, назвать.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/worker_module/tests`

OUT OF SCOPE: `CommandManager` (F1c); проход паузы (F1p); хаб (F1a); адаптеры `_LifecycleSubmit` и `_TransitionGate` в
`process_manager_process.py` (они не получают `cancel_pending`: F1c обязана отказывать регистрации `preempts` на таком
исполнителе)
TRAPS: «никогда не блокирует» (docstring модуля) — отказ, не ожидание; ответы снятым — вне замка исполнителя (иначе
взаимная блокировка с отправителем, который ждёт ответ под своим замком); тест, который может зависнуть, — вызов в
daemon-потоке со сроком `join`
HANDOFF IN: none
