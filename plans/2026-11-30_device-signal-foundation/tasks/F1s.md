# Task F1s: договор драйвера `safe_stop(deadline)` — прибор сам объявляет безопасную остановку

- **Level:** Senior · **Assignee:** внешний исполнитель (Kimi) по этому файлу; проверка — Claude (reviewer) <!-- lint-language: allow -->
- **Module contract:** public-api-change (`DeviceDriver` Protocol, `BaseDeviceDriver.safe_stop`)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** R215 (2.15c в `main`: `driver.py`, `park.py`), F1a (`spi.py` первым). Перед F1t, журналом 4.4 (`drivers/base.py`)
  и N7. Решение — `design.md` §8в (проект `cto`, «согласен» владельца 2026-11-30)

**Круг 2 (2026-12-07, после ревью):** Д1 Post и Д3 шаги 0, 1, 3 исправлены; прежние строки велели park истекать вместе
с `safe_stop` и обещали возврат к сроку, которого синхронный приём park не держит. Вердикт —
`docs/handoffs/2026-12-07_kimi-f1s-verdict.md`.

TASK: F1s — `safe_stop(deadline) -> dict | None` в договоре драйвера; база — `None`; робот v2 — park и ожидание своего итога до срока     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: executor (внешний)
CHAIN: lead(DESIGN) -> blind tester (acceptance, отдельное дерево, до кода) -> you(REDS из теста слепого + твои hazard-тесты, GREEN, предсказания инъекций ДО прогона) -> матрица инъекций (прогон агентом) -> reviewer(concurrency)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 — ответ лида (сверено по `kimi-servo` 2026-12-06, перепроверь одной строкой в отчёте): `ParkMachine` отдаёт итог по `seq`
      через `wait_terminal(seq, timeout_s)` (`park.py:147`) -> `driver.park_wait` (`driver.py:904`); номер идущего park —
      `driver.park_current_seq()` (`driver.py:894`); терминал — `{"state": "done"|"failed", "step", "reason", ...}`.
      У v1 (`robot_driver.py`) слова «park» нет — `safe_stop` у v1 остаётся базовым `None`, v1 не правится.
      Образец «park всем и присоединение к идущему park» — `Services/device_hub/manager.py:_park_all` (строки 860-867 — схема call/accepted/TEXT_PARKING/отказ; сам метод 825-925); F1s берёт
      из него ТОЛЬКО схему «call -> accepted? seq : TEXT_PARKING? park_current_seq : отказ -> park_wait(seq, до срока)», манагер не правится.
  Д1. `spi.py`: в Protocol `DeviceDriver` — `safe_stop(self, deadline: float) -> dict | None` (`deadline` — абсолютный
      `time.monotonic()`). `None` — «безопасной остановки нет», хаб такой прибор пропускает.
      Pre (в докстринг): `deadline` — абсолютный `time.monotonic()`, может быть <= now; зовёт поток исполнителя, не тик и не под
      замками драйвера (как `park_wait`, `driver.py:907-909`). Post: `None`, либо dict со `status` в {"ok","error"}; при `error` —
      `code` из `SAFE_STOP_CODES`; возврат не позже `deadline` плюс время приёма park
      (приём синхронный, сроком не ограничен; общий срок держит вызывающий своим потоком — F1t); не бросает. Импорты `spi.py`: `Mapping` — в
      существующую строку `from collections.abc import ...`, `from types import MappingProxyType` — новая строка (stdlib, `test_spi_imports_only_stdlib` пройдёт);
      `SAFE_STOP_CODES` — в докстринг «Public API» и в `__all__`. Там же — словарь кодов ответа
      `SAFE_STOP_CODES: Mapping[str, str]` (`MappingProxyType`), ровно четыре кода (решение лида 2026-12-06; framework-таблица
      `FRAMEWORK_CODES` НЕ правится: приборные коды живут в слое Services и потребитель объединяет таблицы `merge_codes`):
        "device.safe_stop.park_failed" — "park завершился отказом, подробности в message";
        "device.safe_stop.deadline"    — "срок safe_stop вышел, park прибора идёт дальше";
        "device.safe_stop.refused"     — "park не принят прибором (не «уже идёт»)";
        "device.safe_stop.error"       — "safe_stop прервало исключение драйвера".
      Описания — эти русские фразы дословно. `status` ответа: `"ok"` или `"error"`; потребитель (F1t) различает исходы по `code`.
  Д2. `drivers/base.py`: умолчание `safe_stop(self, deadline) -> None`. Не бросает; тот же Pre/Post в докстринге.
  Д3. Робот v2 — метод `safe_stop` в `driver.py` (≤ 12 строк; единственное добавление импорта в `driver.py` — имя `safe_stop_via_park` в существующую строку `from ...park import ParkMachine`, новый модуль-источник не появляется — `no_god_files`) зовёт функцию из `park.py`
      `safe_stop_via_park(call, current_seq, wait, deadline)`: `call`, `current_seq`, `wait` — вызываемые, `deadline` — абсолютный
      `time.monotonic()`; функция берёт время сама (`import time` и имя `TEXT_PARKING` в существующий блок `from ...texts import (...)` — оба в `park.py`, он не «god»). Функция блокирующая: докстринг говорит «не из тика и не под `_mlock`, как `wait_terminal`»; имя — в докстринг «Public API:» и в `__all__` файла.
      Часы драйвера (`self._clock`, `FakeClock`) здесь НЕ годятся: `park_wait` ждёт реальное время. Метод передаёт
      `self.call`, `self.park_current_seq`, `self.park_wait`, `deadline`. Логика функции, по порядку:
        0) решение лида: если `not deadline > time.monotonic()` (срок вышел, равен, `NaN`, `-inf`) — park НЕ зовём (хаб уже отказался ждать; ход робота после срока не нужен), возвращаем `{"status": "error", "code": "device.safe_stop.deadline", "message": <непустой текст>}`;
        1) `reply = call("park", {})` — срок park свой (`params.park_timeout_s`, иначе 30 с), от `deadline` не зависит;
        2) `reply.get("accepted") is True` -> `seq = reply["seq"]`; `reply.get("message") == TEXT_PARKING` -> `seq = current_seq()`
           (присоединиться, вторая запись PARK на провод не уходит); иначе -> `{"status": "error", "code": "device.safe_stop.refused",
           "message": str(reply.get("message"))}`;
        3) `value = wait(seq, min(60.0, max(0.0, deadline - time.monotonic())))` — остаток считается ПОСЛЕ приёма; `+inf` не
           доходит до `wait`; park при коротком `deadline` идёт дальше своим сроком — ждём только до `deadline`;
        4) `value is None` -> `{"status": "error", "code": "device.safe_stop.deadline", "message": <любой непустой текст>}`;
           `value["state"] == "done"` -> `{"status": "ok"}`; иначе (`failed`) -> `{"status": "error",
           "code": "device.safe_stop.park_failed", "message": <value["reason"] или "">}`;
        5) любое исключение 1-4 -> `{"status": "error", "code": "device.safe_stop.error", "message": f"{type(exc).__name__}: {exc}"}`
           и запись в лог (`logger.exception`), наружу не бросает. Время ожидания — реальное (`park_wait` не двигает `FakeClock`).
      Текст «срок вышел» и тексты отказов — не литералы для сравнения (вердикт `cto` 2026-12-05 §8): тесты сверяют `code` и `status`.
  Д4. Строка в докстринг `safe_stop` (кода не трогать): мгновенный стоп нового вида зовётся `stop` или `abort` (`PAUSE_OPS`,
      `drivers/base.py:37`); `pause_action` с другим именем (`halt`) -> `TypeError` (`base.py:152-153`).
  Д5. Документы: `Services/device_hub/README.md` (строки ~38-40: члены Protocol и умолчания базы) — добавить `safe_stop` и `SAFE_STOP_CODES`.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/spi.py` — Д1 (Protocol и `SAFE_STOP_CODES`)
  2. `Services/device_hub/drivers/base.py` — Д2, Д4
  3. `Services/device_hub/drivers/robot_driver_v2/driver.py` — Д3 (метод)
  4. `Services/device_hub/drivers/robot_driver_v2/park.py` — Д3 (`safe_stop_via_park`)
  5. `Services/device_hub/tests/test_safe_stop_driver.py` — новый
  6. `Services/device_hub/tests/test_spi_contract.py` — в множество `test_protocol_member_list` (строки ~484-508) вписать `"safe_stop"` (после `"set_degraded"`); иначе тест краснеет
  7. `Services/device_hub/README.md` — Д5
  8. `Services/device_hub/tests/test_no_private_driver_state.py` — `_SCANNED_FILES` 94 -> 96 (два новых тестовых файла;
     пропущено в круге 1, правит лид)

REDS (predicted red tests; потолок 12 — решение лида, у F1s тест на настоящем драйвере и три исхода срока; `path::test_name`):
  - Services/device_hub/tests/test_safe_stop_driver.py::test_base_default_none · ::test_safe_stop_codes_exact (`set(SAFE_STOP_CODES)` равно
    четырём литералам Д1 и описания дословно; `is_valid_code` на каждом ключе; `merge_codes(FRAMEWORK_CODES, SAFE_STOP_CODES)` не бросает)
  - ::test_v2_done_ok · ::test_v2_deadline_code · ::test_v2_failed_terminal_error · ::test_v2_refused_code · ::test_v2_exception_code_not_raised
  - ::test_v2_joins_running_park (присоединение; плюс случай «park оператора уже закрыт, `current_seq` -> 7, `wait(7)` -> терминал сразу»)
  - ::test_v2_park_args_empty (в `call("park")` ушло `{}` при любом сроке) · ::test_v2_deadline_in_past_no_call (шаг 0: `call` не вызван, `code == "device.safe_stop.deadline"`)
  - ::test_v2_real_driver_joins_operator_park (настоящий `RobotDriverV2`, по образцу `_real()`/`E2eRig` из `test_robot_v2_park_all.py:430-457`: park оператора идёт -> `safe_stop` присоединился)
  - Services/device_hub/tests/test_spi_contract.py::test_protocol_member_list (правка файла 6; без неё красный)

ACCEPTANCE (литералы; значение «код» не берётся из проверяемого кода, `code` сравнивается со строкой):
  база -> `None`; тесты на подставных вызываемых (лямбды, записывающие аргументы `call` и `wait`): `wait` вернул терминал `done` ->
  `{"status": "ok"}`; `wait` вернул `None` -> `status == "error"`, `code == "device.safe_stop.deadline"`; терминал `failed` ->
  `code == "device.safe_stop.park_failed"`; `call("park")` отказал текстом `"драйвер робота останавливается"` (не `TEXT_PARKING`) ->
  `code == "device.safe_stop.refused"`; `call` бросил `RuntimeError` -> `code == "device.safe_stop.error"` и метод не бросил;
  `call` ответил `TEXT_PARKING` -> `current_seq` вызван, `wait` вызван с этим `seq`, второго `call("park")` нет.
  Тест на настоящем `RobotDriverV2` (тик гонит `pulse(drv.tick, 0.05)` как в образце): оператор сделал `call("park")` -> `seq = N`;
  `safe_stop(now + 1.0)` -> `call("park")` ровно один раз (ответ оператора), `drv.park_current_seq() == N` (нового `seq` нет),
  после тика `{"status": "ok"}`; второй сценарий — без тика park не кончается -> возврат не позже `deadline + 0,3 с`, `code == "device.safe_stop.deadline"`.
  Блокирующие вызовы в тестах — в daemon-потоке с `join`-сроком.
  Инъекции (предсказания — лид до прогона): ожидание без срока -> `test_v2_deadline_code`; удалить ветку `TEXT_PARKING` ->
  `test_v2_joins_running_park` и `test_v2_real_driver_joins_operator_park`, а `test_v2_refused_code` остаётся зелёным; вернуть в
  `call("park")` остаток срока -> `test_v2_park_args_empty`; убрать шаг 0 -> `test_v2_deadline_in_past_no_call`; убрать `except` ->
  `test_v2_exception_code_not_raised`; убрать ветку отказа -> `test_v2_refused_code`; убрать `"safe_stop"` из Protocol ->
  `test_protocol_member_list`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Services/device_hub/tests/test_safe_stop_driver.py Services/device_hub/tests/test_spi_contract.py`

OUT OF SCOPE: команда хаба и `system.yaml` (F1t; фильтр «только подключённые роботы» — тоже F1t, как `_park_all`, `manager.py:846`: `safe_stop` не проверяет `is_connected`); `park`, `manager.py`, `plugin.py`, `FRAMEWORK_CODES`; `robot_park_all` (FREEZE); v1; новый хук framework (2.0)
TRAPS: park отвечает сразу, кончается позже — поэтому метод, а не данные; `driver.py` — `no_god_files`
HANDOFF IN: none
