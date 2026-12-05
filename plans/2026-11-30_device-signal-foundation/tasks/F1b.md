# Task F1b: `vfd_stop` на мосте — замок носителя со сроком, честное «стоп не подтверждён»

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** impl-only
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F1a (ждёт вердикта `cto` по СТОП; общий файл теста). Шаг 0 — до кода; код — к стенду. ДО журнала 4.1. Дефект C-138, путь 3 (10 §2.1)

TASK: F1b — `10-foundation.md` §2.2 п.4: стоп ПЧ через мост не ждёт транзакцию носителя дольше 0,2 с     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> you(шаг 0, REDS, GREEN, break-injection) -> reviewer(concurrency)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 (до правки, отчёт лиду ≤ 10 строк): какой замок держит транспорт носителя-моста (`Services/device_hub/drivers/vfd_driver.py`
  `_carrier` `:357`, транспорт `transports.py`, `ModbusDevice` в `Services/modbus`) и держит ли он всю транзакцию mailbox
  или одну посылку (10 §7 — не проверено). Если замок не в FILES — стоп, лиду.
  Д1. Стоп ПЧ на мосте: попытка взять замок транспорта со сроком 0,2 с (`acquire(timeout=0.2)`). Взял — прежняя запись.
      Не взял — флаг «стоп запрошен» (такт ПЧ пишет стоп первым, как только транспорт свободен) и ответ
      `{"status": "error", "code": "stop_unconfirmed", ...}` — неподтверждённый стоп НЕ успех (решение владельца
      2026-12-06, вопрос 6; вердикт `cto` §8): `pause_all` считает его отказом, пауза не подтверждается до записи стопа
      тактом. `self.stop_unconfirmed = True`, `stop_unconfirmed_text` =
      `ПЧ <id>: стоп не подтверждён — мост занят`. Поля уже в базе (`drivers/base.py`, `stop_unconfirmed*`).
  Д2. Прямой транспорт (`tcp`/`rtu`) — без изменений.
  Д3. Пока стоит флаг «стоп запрошен», `run` и `set_freq` отказаны: `{"status": "error", "message": "ПЧ <id>: стоп не
      подтверждён — пуск отклонён"}`; такт снимает флаг ПОСЛЕ записи стопа (иначе отложенный стоп срежет более поздний
      пуск — рассуждение `cto`, кода нет).

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/drivers/vfd_driver.py` — Д1
  2. `Services/device_hub/tests/test_vfd_stop_bridge_busy.py` — новый
  3. `Plugins/hub/device_hub/tests/test_stop_not_blocked.py` — один тест п.5 10 §2.4 (файл F1a)
  4. `Services/device_hub/drivers/base.py` — бриф ссылается на поля `stop_unconfirmed*` этого файла (вердикт `cto` §7);
     общий файл с F1s и N7 — один писатель по порядку
  Код `stop_unconfirmed` в словаре F3 (`health/codes.py`) и его место в FILES — решение лида до RED.

REDS (predicted red tests, <= 10, `path::test_name`):
  - Services/device_hub/tests/test_vfd_stop_bridge_busy.py::test_stop_answers_fast_unconfirmed
  - ::test_stop_written_first_when_bridge_frees · ::test_direct_transport_unchanged
  - ::test_run_refused_while_stop_pending · ::test_flag_cleared_after_stop_written
  - Plugins/hub/device_hub/tests/test_stop_not_blocked.py::test_vfd_stop_via_busy_bridge

ACCEPTANCE: транспорт носителя держит замок 3,0 с -> `vfd_stop` ответил < 0,5 с с `status: error`,
  `code: stop_unconfirmed`; `pause_all` в это время даёт по этому прибору `status: error`, пауза процесса не
  подтверждена, пока такт не записал стоп; после
  освобождения замка первая запись такта ПЧ — стоп (порядок записей в фейке транспорта); прямой ПЧ — ответ прежний; `vfd_run` при флаге — отказ с литералом Д3; после записи стопа тактом `vfd_run` принят.
  Инъекции: убрать срок замка -> `test_stop_answers_fast_unconfirmed`; не ставить флаг -> `test_stop_written_first_when_bridge_frees`;
  не отказывать `run` при флаге (Д3) -> `test_run_refused_while_stop_pending`; не снимать флаг после записи стопа ->
  `test_flag_cleared_after_stop_written`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Services/device_hub/tests/test_vfd_stop_bridge_busy.py Plugins/hub/device_hub/tests/test_stop_not_blocked.py`

OUT OF SCOPE: прошивка; аппаратный стоп; C-129 (отложен владельцем)
TRAPS: лежит носитель-мост — ПЧ с ПК не остановить: это физика, ответ обязан честно сказать «не подтверждён» (10 §2.2)
HANDOFF IN: none
