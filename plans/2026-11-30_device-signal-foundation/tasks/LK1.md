# Task LK1: общий словарь связи `LinkState` (в отчёте 10 — W2)

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** new-lite (`process_module/health/link_state.py`)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F3 (словарь, куда идут коды `link.*`); F8f (общий `process_module/DECISIONS.md` — один писатель). ДО журнала 4.4 (поправка 92: «4.4 ждёт общий словарь связи»). Имя `W2-…` занято планом камер

TASK: LK1 — один закрытый набор состояний связи для хаба и камер + коды условий связи     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> you(шаг 0, INTERFACE+REDS, GREEN) -> reviewer -> журнал 4.4 (потребитель)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 (отчёт лиду ≤ 10 строк, до правки): сверить словари по коду — хаб `conn`: `disconnected|connecting|connected|
  error|failed` (`Plugins/hub/device_hub/plugin.py:78-84`, `:406`; докстринг `:12` без `failed`); камеры —
  `Services/camera_device/interface.py:21`, `plugin_base.py:115-117`, `:781-792`. Расхождение с этим списком — стоп, лиду.
  Д1. `link_state.py` (stdlib): `class LinkState(StrEnum)`: `DOWN = "down"`, `CONNECTING = "connecting"`, `UP = "up"`,
      `ERROR = "error"`, `FAILED = "failed"` (сдались до ручного «Подключить»). Таблицы перевода — чистые функции:
      `from_hub_conn(str) -> LinkState` (`disconnected->down`, `connected->up`, прочие — одноимённые; неизвестное -> `ERROR`),
      `from_camera_link(str) -> LinkState` (по шагу 0). Значения на проводе — строки (Dict at Boundary).
  Д2. (изменено вердиктом `cto` 2026-12-05 §7: без второй таблицы) Коды условий связи `link.down`, `link.error`,
      `link.failed`, `link.stale` добавляются в единый словарь F3 — `FRAMEWORK_CODES`
      (`process_module/health/codes.py`). Отдельной таблицы `LINK_CODES` нет; их берут N7 (хаб) и камеры.
  Д3. ADR в `process_module/DECISIONS.md`: словарь, правило «журнал 4.4 пишет `data.from`/`data.to` значениями `LinkState`»,
      камеры переходят в 2.0 (план `device-common-base`).

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_framework/modules/process_module/health/link_state.py` — новый
  2. `multiprocess_framework/modules/process_module/tests/test_link_state.py` — новый
  3. `multiprocess_framework/modules/process_module/DECISIONS.md` — Д3
  4. `multiprocess_framework/modules/process_module/health/codes.py` — Д2
  LITERALS: тесты, считающие коды словаря F3 (`test_condition_codes.py`), — перечень прогоном до правки

REDS (predicted red tests, <= 10, `path::test_name`):
  - .../test_link_state.py::test_five_states_exact · ::test_hub_conn_mapping · ::test_camera_mapping
  - ::test_unknown_is_error · ::test_link_codes_in_framework_dictionary

ACCEPTANCE: `[s.value for s in LinkState]` = `["down", "connecting", "up", "error", "failed"]`; `from_hub_conn("disconnected")`
  = `"down"`, `("failed")` = `"failed"`, `("zzz")` = `"error"`; `link.down`, `link.error`, `link.failed`, `link.stale` есть в `FRAMEWORK_CODES`.
  Инъекция: `failed -> error` в переводе хаба -> `test_hub_conn_mapping`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/process_module/tests/test_link_state.py`

OUT OF SCOPE: перевод хаба и камер на словарь (N7 — хаб; камеры — 2.0); журнал 4.4; `health/__init__.py` (экспорт — в N7)
TRAPS: имя `W2` в планах камер занято — в коммитах и ADR писать `LK1`
HANDOFF IN: none
