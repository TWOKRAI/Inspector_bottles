# Task F1k: `KeyedExecutor` — потолок ждущих на ключ и снятие ждущих `cancel_pending`

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`KeyedExecutor`, протокол `OrderedExecutor`, `ExecutorSpec`)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** 0.1; вердикты `cto` 2026-11-30 — П-СТОП (`design.md` §8) и П-ПАУЗА (§8а, круг 2). Перед F1c, F1p

TASK: F1k — `max_pending_per_key` и `cancel_pending(key)` — основа правила П-СТОП     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> you(REDS первыми, GREEN, хазард-тесты, break-injection) -> reviewer(concurrency)

DESIGN (decided by the lead — you type it, you do not derive it):
  Д1. `worker_module/keyed_executor.py`: `max_pending_per_key: int | None = None` в `__init__` (`:110`); `< 1` -> `ValueError`.
      В `submit` после общего потолка (`:217`): число ЖДУЩИХ записей с пересекающимся ключом `>=` потолка -> тот же отказ
      `executor_busy`. Счёт — словарь «ключ -> число ждущих», правка при постановке, взятии и снятии.
  Д2. `cancel_pending(key, *, error: str = PREEMPTED) -> tuple[int, bool]`: под замком исполнителя снять все ЖДУЩИЕ записи,
      чей ключ пересекается с `key`, и прочитать «ключ исполняется сейчас»; вне замка — каждой снятой `reply({"success":
      False, "error": error})` ровно один раз. Записи `key=None` (все ключи) по ключу не снимаются; `cancel_pending(None)`
      снимает все ждущие (и `key=None`), второй элемент — «исполняется хоть что-то» (`bool` активных под тем же замком). Константа `PREEMPTED = "preempted"` рядом с `executor_busy` (`:49`).
  Д3. Протокол `OrderedExecutor` (`worker_module/interfaces.py`) — метод `cancel_pending` с тем же контрактом.
  Д4. `executor_manager.py::ExecutorSpec` (`:47-59`): `max_pending_per_key: int | None = Field(default=None, ge=1)` и
      `preempt_on_pause: bool = False` (П-ПАУЗА: исполнитель, чьи ждущие снимает проход паузы, F1p); оба — в `describe()`
      (`:235`) у каждого исполнителя: по ним хаб проверяет защиту СТОП (F1a Д8), `backend_ctl` видит метку.
  Д5. Без новых вызовов поведение прежнее (все тесты `worker_module` без правок).
  Д6. `submit(..., *, ceiling_exempt: bool = False)`: `True` — запись принимается мимо `max_pending` и
      `max_pending_per_key` (повтор СТОП F1c, барьер паузы F1p); отказ только у закрытого исполнителя — прежний
      `system_stopping`. Счётчики ждущих запись учитывают, как обычную.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_framework/modules/worker_module/keyed_executor.py` — Д1, Д2
  2. `multiprocess_framework/modules/worker_module/interfaces.py` — Д3
  3. `multiprocess_framework/modules/worker_module/executor_manager.py` — Д4
  4. `multiprocess_framework/modules/worker_module/tests/test_keyed_executor_preempt.py` — новый
  5. `multiprocess_framework/modules/worker_module/DECISIONS.md` — ADR (дополнение ADR-WRK-005)

REDS (predicted red tests, <= 10, `path::test_name`):
  - .../test_keyed_executor_preempt.py::test_per_key_cap_refuses_only_that_key · ::test_other_key_admitted_while_one_key_full
  - ::test_cancel_returns_count_and_running · ::test_cancel_replies_once_preempted · ::test_cancel_frees_per_key_slot
  - ::test_none_key_entry_not_cancelled_by_key · ::test_cancel_none_cancels_all · ::test_idle_cancel_is_zero_false
  - ::test_spec_passes_per_key_cap · ::test_exempt_submit_over_both_ceilings · ::test_describe_has_preempt_on_pause

ACCEPTANCE (литералы):
  - `max_workers=1, max_pending=64, max_pending_per_key=3`; операция `"A"` исполняется (ждёт событие), поданы ещё 4 на `"A"`:
    3 приняты, 4-я -> `{"success": False, "error": "executor_busy"}`; подача на `"B"` принята
  - потолок 3 на ключ заполнен -> `cancel_pending({"A"}) == (3, True)`, три ответа `{"success": False, "error": "preempted"}`,
    каждый ровно один раз; следующая подача на `"A"` принята
  - ждущая запись `key=None` и `cancel_pending({"A"})` -> запись `None` не снята; `cancel_pending(None)` -> снято всё ждущее
  - нечего снимать, ничего не исполняется -> `(0, False)`; `ExecutorSpec(max_pending_per_key=0)` -> ошибка проверки
  - `cancel_pending(None)` при одной исполняемой и двух ждущих -> `(2, True)`
  - `max_workers=2, max_pending=2`: исполняются `run` A и медленная B, ждут две B (очередь полна); `cancel_pending({"A"})`,
    затем `submit(stop A, ceiling_exempt=True)` -> принят; провод `['stop:A','run:A','stop:A']` (зонд `cto_pause_rule.py`, N7a);
    без `ceiling_exempt` -> `executor_busy`. После `shutdown` -> `system_stopping` и при `ceiling_exempt`
  - `describe()` исполнителя из `ExecutorSpec(preempt_on_pause=True)` содержит `"preempt_on_pause": True`
  Инъекции: снятие без уменьшения счётчика -> `test_cancel_frees_per_key_slot`; двойной ответ -> `test_cancel_replies_once_preempted`;
  снятие по ключу задевает `None` -> `test_none_key_entry_not_cancelled_by_key`; `ceiling_exempt` не обходит общий потолок ->
  `test_exempt_submit_over_both_ceilings`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/worker_module/tests`

OUT OF SCOPE: `CommandManager` (F1c); проход паузы (F1p); хаб (F1a)
TRAPS: «никогда не блокирует» (`:16`) — отказ, не ожидание; ответы снятым — вне замка исполнителя (иначе взаимная блокировка
  с отправителем, который ждёт ответ под своим замком)
HANDOFF IN: none
