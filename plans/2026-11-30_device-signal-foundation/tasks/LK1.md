# Task LK1 — общий словарь связи `LinkState` (в отчёте 10 — W2)

**APPROVED 14.12.2026** · [результаты](LK1.result.md) · `098cc7298`

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** new-lite (`process_module/health/link_state.py`)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F3 (словарь, куда идут коды `link.*`); F8f (общий `process_module/DECISIONS.md` — один писатель). ДО журнала 4.4 (поправка 92: «4.4 ждёт общий словарь связи»). Имя `W2-…` занято планом камер

TASK: LK1 — один закрытый набор состояний связи для хаба и камер + коды условий связи     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> you(шаг 0, INTERFACE+REDS, GREEN) -> reviewer -> журнал 4.4 (потребитель)

FACTS:
<!-- atlas:facts a31ac34 -->
- Промежуточное состояние хаба — `git grep -n "disconnecting" -- Plugins/hub/device_hub/plugin.py` → `self._set_conn(dev_id, "disconnecting")`
- Словарь камеры — `git grep -n "self._link =" -- Services/camera_device/session.py` → `up | idle | silent | lost | off`
<!-- /atlas:facts -->

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 от 14.12. Хаб публикует также `disconnecting` через `_set_conn` и `DeviceManager`.
  По [решению 39](../../queue/decisions.md) оставляем его шестым состоянием. У камеры источником
  служит `session.link()["state"]`. Отдельные `session.state` и `LinkEvent` имеют другие значения.
  Д1. В ядре только `LinkState(StrEnum)` и `translate_link_state`. Неизвестный вход даёт `ERROR`.
      Таблицы переводов и функции принадлежат [сервисам](LK1.developer.md). На проводе строка `state.value`.
      [Схема, сценарии и соответствия](../../../docs/diagrams/device-architecture/link-state.html).
  Д2. (изменено вердиктом `cto` 2026-12-05 §7: без второй таблицы) Коды условий связи `link.down`, `link.error`,
      `link.failed`, `link.stale` добавляются в единый словарь F3 — `FRAMEWORK_CODES`
      (`process_module/health/codes.py`). Отдельной таблицы `LINK_CODES` нет; их берут N7 (хаб) и камеры.
  Д3. ADR в `process_module/DECISIONS.md`: словарь, правило «журнал 4.4 пишет `data.from`/`data.to` значениями `LinkState`»,
      камеры переходят в 2.0 (план `device-common-base`).

FILES (ядро):
  1. multiprocess_framework/modules/process_module/health/link_state.py
  2. multiprocess_framework/modules/process_module/tests/test_link_state.py
  3. multiprocess_framework/modules/process_module/DECISIONS.md
  4. multiprocess_framework/modules/process_module/health/codes.py
  5. multiprocess_framework/modules/process_module/tests/test_condition_codes.py

REDS (predicted red tests, <= 10, `path::test_name`):
  - multiprocess_framework/modules/process_module/tests/test_link_state.py::test_link_states_exact
  - multiprocess_framework/modules/process_module/tests/test_link_state.py::test_unknown_is_error
  - multiprocess_framework/modules/process_module/tests/test_link_state.py::test_link_codes_in_framework_dictionary

ACCEPTANCE: `[s.value for s in LinkState]` = `["down", "connecting", "up", "error", "failed", "disconnecting"]`; `from_hub_conn("disconnected")`
  = `"down"`, `("failed")` = `"failed"`, `("zzz")` = `"error"`; `link.down`, `link.error`, `link.failed`, `link.stale` есть в `FRAMEWORK_CODES`.
  Инъекции `failed -> error` и `disconnecting -> down` в памяти обнаружены `test_hub_conn_mapping` 14.12.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/process_module/tests/test_link_state.py multiprocess_framework/modules/process_module/tests/test_condition_codes.py Services/device_hub/tests/test_link_state.py Services/camera_device/tests/test_link_state.py`

OUT OF SCOPE: перевод хаба и камер на словарь (N7 — хаб; камеры — 2.0); журнал 4.4; `health/__init__.py` (экспорт — в N7)
TRAPS: имя `W2` в планах камер занято — в коммитах и ADR писать `LK1`
HANDOFF IN: none
