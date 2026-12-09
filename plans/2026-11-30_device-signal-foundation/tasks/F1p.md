# Task F1p: проход паузы по правилу П-ПАУЗА — снять ждущие команды приборов при «Стоп» и аварии

- **Level:** Senior+ · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`_do_pause(ctx, *, commit=True)`, сверка `PluginOrchestrator`)
- **Gate:** `pre_report_gate.py`; без F1p точку 1б не вливать (дефект «команда после аварийной паузы», `plan.md`)
- **Dependencies:** F1k, F1c; R215 (2.15f правит `plugin_orchestrator.py` первой). Перед F1a (хаб ставит метку) и F4
  (общий оркестратор). `plugins/base.py`: F1c → F1p → F8f. Правило — `design.md` §8а (вердикт `cto`, круг 2)

> **2026-12-06: CHANGES REQUESTED** (ревью `servo-f1.md`, вердикт `cto` 2026-12-05). Переделка — [`F1p-R.md`](F1p-R.md).
> Д2, Д3, Д5 и источник меченых исполнителей в Д1 (`describe()`) **заменены**; барьера и двух захватов нет. Д4
> (сигнатура `_do_pause`) действует, дополнен в F1p-R. Литералы R1–R7 на проводе действуют, остальное — по F1p-R.

TASK: F1p — переход RUNNING -> PAUSED процесса снимает ждущие команды исполнителей с меткой `preempt_on_pause`; пауза подтверждена только проходом, при снятии которого ничего не исполнялось     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо по R1–R5) -> you(шаг 0, GREEN, хазард-тесты, break-injection) -> reviewer(concurrency)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 (≤ 10 строк лиду; «нет» в (а) или (б) — стоп): (а) снимается ли `run_event` при аварии (путь PM до `clear()`, `cto`
      не трассировал); (б) плагины процесса хаба (`base.yaml:30-34`, рецепты) и можно ли звать их `pause()` дважды;
      (в) как оркестратор достаёт менеджер исполнителей (слот `executors`, ADR-PM-055).
  Д1. Где: `plugin_orchestrator.py::reconcile_run_event` (`:408-445` `main`). Проход паузы — один на процесс, перед обходом
      плагинов, когда хоть одному плагину `pause` положен. Меченые исполнители — `describe()` менеджера с
      `preempt_on_pause: True`; нет меченых — поведение прежнее байт в байт.
  Д2. Захват 1 (под `_reconcile_lock`): `t0`; каждому меченому `cancel_pending(None)` -> `running` = ИЛИ флагов «занято» (исполняется ИЛИ ждёт служебная запись; F1k Д2,
      флаг читается под замком исполнителя); затем `_apply_hook(..., pause=True)` каждому положенному плагину с
      `commit = not running`. Если `running`: барьер `submit(noop, key=None, reply=lambda _result: event.set(), sticky="pause")` каждому
      меченому (F1k Д6), ожидание до `t0 + _PAUSE_PASS_S` (`= 1.8`). Дождались — «второй проход сейчас»; нет — отказ в
      `_hook_failures` (повтор через 1,0 с, `:51`), текст `pause: пауза не подтверждена — команда прибора ещё исполняется`.
  Д3. Захват 2 (следующий такт сверки, 0,05 с): снова снятие и хук; `running` ложно -> `commit=True`, плагин `PAUSED`
      (подтверждено); истинно -> отказ как в Д2 (повтора внутри прохода больше нет). Каждый захват ≤ 1,8 с < 2,0 с
      (`_SHUTDOWN_LOCK_SEC`); расчёт — `design.md` §8а. Цель сменилась на «работу» между захватами — второго прохода нет.
  Д4. `plugins/base.py::_do_pause(ctx, *, commit: bool = True)`: хук зовётся всегда; `PAUSED` — только при `commit` и прежнем
      `RUNNING` (`:1685-1689`). Прочие вызовы — без аргумента, поведение прежнее.
  Д5. Барьер, не дождавшийся срока, остаётся в очереди; барьер следующего прохода заменяет его по имени `"pause"`
      (`preempted` идёт прежнему, которого никто не ждёт). Приёмка из вердикта `cto` (круг 3): R6 — вид `gate` без
      `pause_action`: `gate_open` G исполняется 0,5 с, `gate_close` G, «Стоп» -> `['close','open','close']`, подтверждено;
      R7 — `vfd_run` A, `vfd_stop` A, «Стоп» -> `['stop','stop','run','stop','stop']`. ОТКРЫТО (стадия 0 F1p): при висящем
      приборе ждущий барьер `key=None` не даёт начать команды соседних приборов (зонд `cto`) — если после неподтверждённой
      паузы цель сменится на «работу», это запрёт все приборы; вариант — опрос «занято» до срока вместо барьера.
  Для стадии 0 F1p (ревью F1k, круг 2): `reply` барьера сработает и на `system_stopping` — ответ барьера проверять, а не
      считать его концом исполнявшегося; служебная запись всегда встаёт в очередь, на месте не исполняется (F1c Д7).
  Д6. ADR в `process_module/DECISIONS.md`: П-ПАУЗА, два захвата, опровергатели 5–8 (`design.md` §9).

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_framework/modules/process_module/generic/plugin_orchestrator.py` — Д1–Д3, Д5
  2. `multiprocess_framework/modules/process_module/plugins/base.py` — Д4
  3. `multiprocess_framework/modules/process_module/plugins/interfaces.py` — только если шаг 0 (в) требует метод доступа к исполнителям
  4. `multiprocess_framework/modules/process_module/tests/test_pause_preempt.py` — новый
  5. `multiprocess_framework/modules/process_module/DECISIONS.md` — Д6
  LITERALS: тесты сверки с точным числом вызовов `pause()` (`test_run_watcher*.py`) — перечень прогоном до правки, в отчёт

REDS (predicted red tests, <= 10, `path::test_name`):
  - multiprocess_framework/modules/process_module/tests/test_pause_preempt.py::test_r1_running_run_repeat_stop
  - ::test_r2_run_after_park_preempted · ::test_r3_fault_waiting_run_preempted · ::test_r4_hung_not_confirmed_then_retry
  - ::test_r5_idle_one_pass · ::test_unmarked_executor_untouched · ::test_each_lock_hold_under_2s
  - ::test_between_passes_cancelled_by_second · ::test_no_marked_executor_unchanged

ACCEPTANCE: настоящие `PluginOrchestrator`, `CommandManager`, `KeyedExecutor`, `DeviceManager.pause_all`; фейк — драйвер
  ПЧ, пишет «провод»; раскладка зонда `cto_pause_rule.py`; литералы — `design.md` §8а.
  R1 `vfd_run` исполняется (фейк 0,5 с) + системный «Стоп» -> `['stop','run','stop']`, лента остановлена, ответ `run` `ok`.
  R2 `vfd_get_status` (1,0 с), `robot_park_all` (в системе — `device_safe_stop_all`, F1t), затем `vfd_run`, до паузы -> `['stop','get_status','stop']`, `run`:
     `{"success": False, "error": "preempted"}`.
  R3 авария без `pre_stop`: `vfd_get_status` (1,0 с) и ждущий `vfd_run` -> `['stop','get_status','stop']`, `run`: `preempted`.
  R4 `vfd_get_status` 2,6 с -> первый проход: провод `['stop']`, не подтверждён, `failure` в снимке; повтор через 1 с ->
     `['stop','get_status','stop']`, подтверждён, `PAUSED`.
  R5 пустая очередь -> `['stop']`, один проход, `PAUSED` в том же такте.
  6. исполнитель без метки: ждущая команда исполнена; 7. каждый захват `_reconcile_lock` < 2,0 с (замер в тесте, R1 и R4).
  Инъекции (предсказание): убрать снятие -> R2, R3; убрать второй проход -> R1; `commit=True` при `running` -> R4.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/process_module/tests/test_pause_preempt.py multiprocess_framework/modules/process_module/tests/test_run_watcher_hazards.py`

OUT OF SCOPE: хаб (метка — F1a); `_PAUSE_BUDGET_S` хаба; PM и путь аварии (только шаг 0)
TRAPS: зонды `cto` — прототипы, не код; команда, взятая рабочим между захватами, -> отказ и повтор через 1 с (п.4, не дефект);
  «предыдущий стоп ещё идёт» у хаба -> отказ прохода (опровергатель 7)
HANDOFF IN: none
