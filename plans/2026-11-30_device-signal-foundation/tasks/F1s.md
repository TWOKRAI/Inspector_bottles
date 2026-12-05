# Task F1s: договор драйвера `safe_stop(deadline)` — прибор сам объявляет безопасную остановку

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`DeviceDriver` Protocol, `BaseDeviceDriver.safe_stop`)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** R215 (2.15c в `main`: `driver.py`, `park.py`), F1a (`spi.py` первым). Перед F1t, журналом 4.4 (`drivers/base.py`)
  и N7. Решение — `design.md` §8в (проект `cto`, «согласен» владельца 2026-11-30)

TASK: F1s — `safe_stop(deadline) -> dict | None` в договоре драйвера; база — `None`; робот v2 — park и ожидание своего итога до срока     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> you(REDS первыми, GREEN, break-injection) -> reviewer(concurrency)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 (отчёт лиду ≤ 5 строк): как `ParkMachine` (`park.py:62`) отдаёт итог по `seq` (`park_current_seq`, `driver.py:832`);
      есть ли у драйвера v1 (`robot_driver.py`) park с итогом — только запись в отчёт, v1 не правится.
  Д1. `spi.py`: в Protocol `DeviceDriver` — `safe_stop(self, deadline: float) -> dict | None` (`deadline` — абсолютный
      `time.monotonic()`). `None` — «безопасной остановки нет», хаб такой прибор пропускает.
  Д2. `drivers/base.py`: умолчание `safe_stop(self, deadline) -> None`. Не бросает.
  Д3. Робот v2 (`driver.py`, один метод без новых импортов — `no_god_files`; логика ожидания — в `park.py`): `park` и
      ожидание СВОЕГО итога до `deadline`. Ответ: итог `done` -> `{"status": "ok"}`; терминал `failed`/`aborted`/`link` ->
      `{"status": "error", "code": "<код словаря F3>", "message": <текст терминала>}`; срок вышел ->
      `{"status": "error", "code": "<код словаря F3>", "message": ...}` (park робота идёт дальше). Потребитель
      различает итоги по `code`; текст «срок вышел» — не литерал сравнения (вердикт `cto` 2026-12-05 §8). Какие коды
      взять или добавить в `health/codes.py` и в чьи FILES, лид решает до RED. Park уже идёт (park оператора) — присоединиться к его `seq`, как `robot_park_all`.
  Д4. Мгновенный стоп нового вида зовётся `stop` или `abort` (`PAUSE_OPS`, `drivers/base.py:35`); `halt` -> `TypeError` —
      строка в докстринг `safe_stop`, кода не трогать.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/spi.py` — Д1
  2. `Services/device_hub/drivers/base.py` — Д2, Д4
  3. `Services/device_hub/drivers/robot_driver_v2/driver.py` — Д3 (метод)
  4. `Services/device_hub/drivers/robot_driver_v2/park.py` — Д3 (ожидание итога)
  5. `Services/device_hub/tests/test_safe_stop_driver.py` — новый

REDS (predicted red tests, <= 10, `path::test_name`):
  - Services/device_hub/tests/test_safe_stop_driver.py::test_base_default_none · ::test_v2_done_ok
  - ::test_v2_deadline_srok_vyshel · ::test_v2_failed_terminal_error · ::test_v2_joins_running_park
  - ::test_protocol_has_safe_stop

ACCEPTANCE: база -> `None`; робот v2 на фейке клиента: park дошёл за 0,2 с при сроке 1,0 с -> `{"status": "ok"}`; park
  спит 3,0 с при сроке 1,0 с -> возврат < 1,2 с, `status` `error` и `code` из словаря F3 (текст не сравнивать);
  терминал `failed` -> `status` `error` и `code`; park оператора уже идёт -> вторая запись PARK на провод не уходит.
  Инъекции: ожидание без срока -> `test_v2_deadline_srok_vyshel`; новый park вместо присоединения -> `test_v2_joins_running_park`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Services/device_hub/tests/test_safe_stop_driver.py`

OUT OF SCOPE: команда хаба и `system.yaml` (F1t); `robot_park_all` (FREEZE); v1; новый хук framework (2.0)
TRAPS: park отвечает сразу, кончается позже — поэтому метод, а не данные; `driver.py` — `no_god_files`
HANDOFF IN: none
