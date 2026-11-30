# Task F1c: команды класса «стоп» — `preempts` в `CommandManager` (правило П-СТОП)

- **Level:** Senior+ · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`register_command(preempts=…)`, ключ `preempt_repeat` в `ctx` наблюдателя)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F1k. Перед F1p, F1a. Журнал 1.3g ждать не нужно (ответ полосы журнала 2026-11-30): ключ `ctx`
  `preempt_repeat` создаёт F1c, малый конфликт со сборкой `ctx` 1.3g (`:725-731`) разрешает журнал. `plugins/base.py`: F1c → F1p → F8f

TASK: F1c — механизм П-СТОП во framework: снять ждущие команды прибора, выполнить стоп, повторить его после исполняемой     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо по ACCEPTANCE) -> you(GREEN, хазард-тесты, break-injection) -> reviewer(concurrency, IPC)

DESIGN (decided by the lead — you type it, you do not derive it):
  Д1. `register_command(..., preempts: str | None = None)`: имя исполнителя процесса, чьи ждущие операции снимаются.
      Требует ровно одно из `key_from` / `targets="all"`; собственный исполнитель команды необязателен («вне очереди» —
      поток приёма). Правило «`key_from` без `executor` — ошибка» (`:346-347`) снимается только при `preempts`. Нет
      исполнителя с таким именем ИЛИ у него нет вызываемого `cancel_pending` (адаптеры PM) -> отказ регистрации с причиной.
  Д2. `handle_command` (порядок — п.6 П-СТОП): (а) `cancelled, running = ex.cancel_pending(key)`, ключ — из `key_from`
      данных или `None` при `targets="all"`; (б) обработчик — как без `preempts`, ответ отправителю байт в байт прежний;
      (в) только при `key_from` и «занято» (второй элемент, F1k Д2) — повтор `ex.submit(..., sticky="stop:" + <имя
      команды>)` того же сообщения с тем же ключом (вопрос 10 владельцу: имя `"stop"`, если «только последнюю»); ответ
      повтора отправителю не идёт: `preempted` (заменён более поздним повтором той же команды) — молча, прочий не-`ok` —
      WARNING. `targets="all"` — `cancel_pending(None)`, повторы не снимает, своего повтора нет.
  Д3. Наблюдатель: в `ctx` ключ `preempt_repeat: bool` (`True` только у повтора; не `origin`, `sender`, `author`,
      `refused_by`); список ключей — в `interfaces.py` и `README.md`; снятые — фаза `refused`,
      `refused_by = "preempted"` (код F3).
  Д4. `plugins/base.py`: `preempts` в `_COMMAND_OPTION_KEYS` (`:42`); регистрация с опциями отказана -> без них и ОДНА
      строка ERROR (сегодня INFO, `:1892`).
  Д6. Регистрация с `preempts` кладёт `metadata["preempts"] = <имя исполнителя>` — по нему хаб проверяет защиту (F1a Д7).
  Д5. ADR `command_module/DECISIONS.md`: правило П-СТОП (`design.md` §8); принцип «стоп важнее связанного пуска»
      (IEC 60204-1, по памяти — номер пункта не цитировать).

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_framework/modules/command_module/core/command_manager.py` — Д1–Д3
  2. `multiprocess_framework/modules/process_module/plugins/base.py` — Д4
  3. `multiprocess_framework/modules/command_module/tests/test_preempt_stop.py` — новый
  4. `multiprocess_framework/modules/command_module/DECISIONS.md` — Д5
  5. `multiprocess_framework/modules/command_module/README.md` — состав `ctx` (`:148-150`): новый ключ
  6. `multiprocess_framework/modules/command_module/interfaces.py` — список ключей `ctx` (`~:210`): новый ключ
  LITERALS: тесты наблюдателя с точным составом `ctx` (`test_command_observer*.py`) — перечень в отчёт

REDS (predicted red tests, <= 10, `path::test_name`):
  - .../test_preempt_stop.py::test_rule1_waiting_preempted · ::test_rule2_running_then_repeat · ::test_rule3_after_stop_runs
  - ::test_rule5_stop_reply_unchanged · ::test_rule6_cancel_before_handler
  - ::test_rule7_idle_one_stop · ::test_targets_all_no_repeat · ::test_ctx_preempt_repeat · ::test_refused_options_log_error
  - ::test_repeat_over_global_ceiling (п.4 «другие приборы» — в `test_rule1_waiting_preempted`: оба B `ok`)

ACCEPTANCE (настоящие `CommandManager`, `KeyedExecutor`; литералы — зонды `cto`, правило `design.md` §8):
  1. медленные A и B исполняются; ждут `run` A, `status` A, `status` B; `stop` A -> провод A `['stop','status','stop']`,
     лента остановлена; `run` A и `status` A -> `{"success": False, "error": "preempted"}` по одному разу, обработчик не
     вызван; оба B — `ok`; снято 2
  2. `run` A взят рабочим, на провод не вышел -> `['stop:A','run:A','stop:A']`; `run`, поданный после `stop` ->
     `['stop:A','run:A','stop:A','run:A']`; пустая очередь -> `['stop:A']`
  3. обработчик `stop` с хвостом 0,3 с: снятие ПОСЛЕ обработчика даёт `['stop','status','run']` и ленту RUNNING (так не
     должно быть); ДО -> `['stop','status','stop']`
  4. ответ `stop` — байт в байт как без `preempts`; `stop` не получает `executor_busy` и `preempted` (поток приёма)
  5. `targets="all"`: снято всё ждущее, повтора нет
  6. `ctx`: первый прогон `stop` — `preempt_repeat` `False`, повтор — `True`; снятые — `refused`, `refused_by == "preempted"`
  7. отказ опций -> ровно одна строка ERROR
  8. `max_workers=2, max_pending=2`, очередь занята ключом B (исполняется медленная B, ждут две B), СТОП A при исполняемом
     `run` A -> `['stop:A','run:A','stop:A']`; ответ СТОП прежний; WARNING нет
  9. `get_command_info("stop")["metadata"]["preempts"] == <имя исполнителя>`
  Инъекции: убрать снятие -> 1; убрать повтор -> 2 (взят рабочим); снятие после обработчика -> 3; повтор без метки -> 6; повтор без
  `sticky` -> 8.

Из вердикта `cto` (круг 3), настоящие `CommandManager` и `KeyedExecutor`:
  10. `move` D исполняется; `stop` D, `clear_queue` D -> `['stop','clear_queue','move','stop','clear_queue']` (ответ
      владельца «только последнюю» -> `['stop','clear_queue','move','clear_queue']`)
  11. `run` A исполняется; `stop` A; команда `targets="all"` с `preempts`, обработчик пишет `park` в провод R -> A
      `['stop','run','stop']`, R `['park']`, WARNING нет
  12. пять `stop` D при исполняемой `move` -> `['stop','stop','stop','stop','stop','move','stop']`, WARNING нет
  13. `max_workers=1`: `move` D исполняется, ждёт медленная B; `park` D; `move` дошёл, рабочий занят B; `stop` D;
      отпустить B -> `['park','move','stop','park','stop']`
  Инъекции: повтор обычной записью -> 11; имя без команды -> 10; повтор только при «исполняется» -> 13.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/command_module/tests multiprocess_framework/modules/worker_module/tests`

OUT OF SCOPE: хаб (F1a); писатель журнала (4.1); проход паузы `system.run.stop` и аварии (F1p, П-ПАУЗА)
TRAPS: зонды `cto` (scratchpad `cto_stop_rule*.py`, `cto_stop_order.py`, хвост `cto_pause_rule.py`) — прототипы, не код; команды
  из нескольких потоков — опровергатель (`design.md` §9); не вернувшаяся операция — повтора нет
  Из ревью кода F1k (кругов 2), для стадии 0 F1c: `cancel_pending` может выбросить `BaseException` из чужого `reply` —
  стоп-обработчик всё равно выполняется (и повтор ставится); вызов ждёт все ответы `preempted` на потоке приёма —
  медленный `reply` задерживает СТОП; стоп из `action` того же исполнителя выполнит повтор на месте, а не в очереди.
HANDOFF IN: none
