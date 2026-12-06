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
  Шаг 0 — ответ лида (сверено по `kimi-servo` 2026-12-06, перепроверь одной строкой в отчёте): `ParkMachine` отдаёт итог по `seq`
      через `wait_terminal(seq, timeout_s)` (`park.py:147`) -> `driver.park_wait` (`driver.py:904`); номер идущего park —
      `driver.park_current_seq()` (`driver.py:894`); терминал — `{"state": "done"|"failed", "step", "reason", ...}`.
      У v1 (`robot_driver.py`) слова «park» нет — `safe_stop` у v1 остаётся базовым `None`, v1 не правится.
      Образец «park всем и присоединение к идущему park» — `Services/device_hub/manager.py:_park_all` (строки 855-935); F1s берёт
      из него ТОЛЬКО схему «call -> accepted? seq : TEXT_PARKING? park_current_seq : отказ -> park_wait(seq, до срока)», манагер не правится.
  Д1. `spi.py`: в Protocol `DeviceDriver` — `safe_stop(self, deadline: float) -> dict | None` (`deadline` — абсолютный
      `time.monotonic()`). `None` — «безопасной остановки нет», хаб такой прибор пропускает. Там же — словарь кодов ответа
      `SAFE_STOP_CODES: Mapping[str, str]` (`MappingProxyType`), ровно четыре кода (решение лида 2026-12-06; framework-таблица
      `FRAMEWORK_CODES` НЕ правится: приборные коды живут в слое Services и потребитель объединяет таблицы `merge_codes`):
        "device.safe_stop.park_failed" — "park завершился отказом, подробности в message";
        "device.safe_stop.deadline"    — "срок safe_stop вышел, park прибора идёт дальше";
        "device.safe_stop.refused"     — "park не принят прибором (не «уже идёт»)";
        "device.safe_stop.error"       — "safe_stop прервало исключение драйвера".
      Описания — эти русские фразы дословно. `status` ответа: `"ok"` или `"error"`; потребитель (F1t) различает исходы по `code`.
  Д2. `drivers/base.py`: умолчание `safe_stop(self, deadline) -> None`. Не бросает.
  Д3. Робот v2 — метод `safe_stop` в `driver.py` (≤ 12 строк, новых импортов нет — `no_god_files`) зовёт функцию из `park.py`
      `safe_stop_via_park(call, current_seq, wait, deadline)`: `call`, `current_seq`, `wait` — вызываемые, `deadline` — абсолютный
      `time.monotonic()`; функция берёт время сама (`import time` в `park.py` — один новый импорт в этом файле, он не «god»).
      Часы драйвера (`self._clock`, `FakeClock`) здесь НЕ годятся: `park_wait` ждёт реальное время. Метод передаёт
      `self.call`, `self.park_current_seq`, `self.park_wait`, `deadline`. Логика функции, по порядку:
        1) `reply = call("park", {"timeout_s": float(min(60, max(1, deadline - time.monotonic())))})`;
        2) `reply["accepted"] is True` -> `seq = reply["seq"]`; `reply["message"] == TEXT_PARKING` -> `seq = current_seq()`
           (присоединиться, вторая запись PARK на провод не уходит); иначе -> `{"status": "error", "code": "device.safe_stop.refused",
           "message": <reply.get("message")>}`;
        3) `value = wait(seq, max(0.0, deadline - time.monotonic()))` (срок park 1..60 с — границы `ops.py` `_PARK_TIMEOUT_MIN_S`/`_MAX_S`;
           park при коротком `deadline` идёт дальше своим сроком — ждём только до `deadline`);
        4) `value is None` -> `{"status": "error", "code": "device.safe_stop.deadline", "message": <любой непустой текст>}`;
           `value["state"] == "done"` -> `{"status": "ok"}`; иначе (`failed`) -> `{"status": "error",
           "code": "device.safe_stop.park_failed", "message": <value["reason"] или "">}`;
        5) любое исключение 1-4 -> `{"status": "error", "code": "device.safe_stop.error", "message": f"{type(exc).__name__}: {exc}"}`
           и запись в лог (`logger.exception`), наружу не бросает. Время ожидания — реальное (`park_wait` не двигает `FakeClock`).
      Текст «срок вышел» и тексты отказов — не литералы для сравнения (вердикт `cto` 2026-12-05 §8): тесты сверяют `code` и `status`.
  Д4. Мгновенный стоп нового вида зовётся `stop` или `abort` (`PAUSE_OPS`, `drivers/base.py:35`); `halt` -> `TypeError` —
      строка в докстринг `safe_stop`, кода не трогать.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/spi.py` — Д1 (Protocol и `SAFE_STOP_CODES`)
  2. `Services/device_hub/drivers/base.py` — Д2, Д4
  3. `Services/device_hub/drivers/robot_driver_v2/driver.py` — Д3 (метод)
  4. `Services/device_hub/drivers/robot_driver_v2/park.py` — Д3 (`safe_stop_via_park`)
  5. `Services/device_hub/tests/test_safe_stop_driver.py` — новый

REDS (predicted red tests, <= 10, `path::test_name`):
  - Services/device_hub/tests/test_safe_stop_driver.py::test_base_default_none · ::test_v2_done_ok
  - ::test_v2_deadline_srok_vyshel · ::test_v2_failed_terminal_error · ::test_v2_joins_running_park
  - ::test_protocol_has_safe_stop · ::test_safe_stop_codes_valid_and_mergeable (`is_valid_code` на каждом ключе; `merge_codes(FRAMEWORK_CODES, SAFE_STOP_CODES)` не бросает; ровно четыре ключа)
  - ::test_v2_refused_code · ::test_v2_exception_code_not_raised

ACCEPTANCE: база -> `None`; робот v2 на фейке клиента: park дошёл за 0,2 с при сроке 1,0 с -> `{"status": "ok"}`; park
  спит 3,0 с при сроке 1,0 с -> возврат < 1,2 с, `status` `error` и `code` из словаря F3 (текст не сравнивать);
  терминал `failed` -> `status` `error` и `code`; park оператора уже идёт -> вторая запись PARK на провод не уходит.
  Инъекции: ожидание без срока -> `test_v2_deadline_srok_vyshel`; новый park вместо присоединения -> `test_v2_joins_running_park`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Services/device_hub/tests/test_safe_stop_driver.py`

OUT OF SCOPE: команда хаба и `system.yaml` (F1t); `robot_park_all` (FREEZE); v1; новый хук framework (2.0)
TRAPS: park отвечает сразу, кончается позже — поэтому метод, а не данные; `driver.py` — `no_god_files`
HANDOFF IN: none
