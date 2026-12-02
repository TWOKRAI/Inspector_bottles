# Task F1t: одна команда безопасной остановки `device_safe_stop_all` вместо `robot_park_all` в «Стоп»

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (новая команда хаба; шаг `pre_stop` в `system.yaml`)
- **Gate:** `pre_report_gate.py`; в точке 1б, стенд S1 — полный «Стоп» через общую команду
- **Dependencies:** F1a (`plugin.py`, исполнитель `device_stop`), F1s (`safe_stop`). Перед F1b (`plugin.py`). Решение — `design.md` §8в

TASK: F1t — `device_safe_stop_all {timeout_s?}` зовёт `safe_stop` всех подключённых приборов параллельно с общим сроком; `system.yaml:367` зовёт её     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо) -> you(шаг 0, GREEN, break-injection) -> reviewer(concurrency)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 (отчёт лиду ≤ 10 строк, `cto` не проверял): (а) считает ли `_pre_stop_step_outcome` (`process_manager_process.py:1008`)
      ответ `status: error` отказом шага; (б) тело `robot_park_all` (`manager.py:768-817`) — что из него переиспользуется
      (присоединение к park); (в) пропускает ли `pause_all` уже запаркованного робота.
  Д1. `manager.py`: `DeviceManager.safe_stop_all(timeout_s: float) -> dict` — `safe_stop(deadline)` всех подключённых
      параллельно, один `deadline = monotonic() + timeout_s`. Ответ — ОДНА форма:
      `{"status": "ok" | "error", "devices": {<id>: R}}`, R = ответ `safe_stop`, или
      `{"status": "skipped", "reason": "no_safe_stop"}` (вернул `None`), или `{"status": "error", "message": "срок вышел"}`
      (поток не вернулся к сроку). `status` верхний — `ok`, если у всех `ok`/`skipped`. Не бросает.
  Д2. Хаб `plugin.py`: команда `device_safe_stop_all {timeout_s?}` (умолчание 30, проверка `[1, 32]` как у `robot_park_all`);
      регистрация `{"executor": "device_stop", "targets": "all", "preempts": "device_io"}`; входит в проверку защиты F1a Д8.
  Д3. `system.yaml:367` -> `{process: devices, command: device_safe_stop_all, args: {}, timeout_s: 35}`. `robot_park_all`
      остаётся зарегистрированной, тело — FREEZE.
  Д4. Порядок «Стоп» не меняется в PM: шаг `pre_stop` (снимает ждущие `device_io` при допуске, повтора нет) -> снятие
      `run_event` -> проход П-ПАУЗА (F1p). Отказ шага — WARNING PM, пауза идёт (проверить шагом 0 (а)).

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/manager.py` — Д1
  2. `Plugins/hub/device_hub/plugin.py` — Д2
  3. `multiprocess_prototype/backend/config/system.yaml` — Д3
  4. `Plugins/hub/device_hub/tests/test_safe_stop_all.py` — новый
  5. `Plugins/hub/device_hub/DECISIONS.md` — ADR-DH: общая безопасная остановка

REDS (predicted red tests, <= 10, `path::test_name`):
  - Plugins/hub/device_hub/tests/test_safe_stop_all.py::test_literals_a_b_p1_g1 · ::test_reply_under_1_5s
  - ::test_registered_device_stop_targets_all · ::test_gate_kind_zero_diff · ::test_system_yaml_step
  - ::test_waiting_device_io_preempted

ACCEPTANCE: A, B — робот v2 (A спит в `safe_stop` 3,0 с), `p1` — ПЧ, `g1` — фейк вида `gate`, `safe_stop` пишет `close`;
  `device_safe_stop_all {timeout_s: 1.0}` -> `devices.B == {"status": "ok"}`; `devices.A == {"status": "error",
  "message": "срок вышел"}`; `devices.p1 == {"status": "skipped", "reason": "no_safe_stop"}`; `devices.g1` ok, провод
  `['close']`; ответ < 1,5 с; для `gate` правок в `system.yaml`, `plugin.py` хаба и PM — 0. Ждущий `vfd_run` в `device_io` ->
  `preempted`. `get_command_info("device_safe_stop_all")["metadata"]["executor"] == "device_stop"`. `yaml.safe_load`
  `system.yaml` -> шаг `pre_stop` с `command == "device_safe_stop_all"`.
  Инъекции: вернуть «только роботы v2» -> `test_literals_a_b_p1_g1` (`g1`); убрать общий срок -> `test_reply_under_1_5s` (A).

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Plugins/hub/device_hub/tests`

OUT OF SCOPE: договор драйвера (F1s); тело `robot_park_all`; хук framework (2.0); порядок приборов внутри стадии (владелец: двух стадий хватает)
TRAPS: робот не дошёл домой виден только в ответе шага и в логе, пока N7 не даст причину `park.failed`
ИЗ ВЕРДИКТА `cto` 2026-12-01 (владелец согласен), учесть на стадии 0: `safe_stop_all` перед `safe_stop` каждого
  прибора спрашивает механизм F1g «был ли СТОП этого прибора после приёма общей команды»; тогда в ответе
  `{"status": "skipped", "reason": "stopped"}`, и это НЕ успех: «робот не дошёл домой». Литералы T1–T3 —
  `reports/F1c.cto-park-all.md`.
HANDOFF IN: none
