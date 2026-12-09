# Task F1t: одна команда безопасной остановки `device_safe_stop_all` вместо `robot_park_all` в «Стоп»

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (новая команда хаба; шаг `pre_stop` в `system.yaml`)
- **Gate:** `pre_report_gate.py`; в точке 1б, стенд S1 — полный «Стоп» через общую команду
- **Dependencies:** F1a (`plugin.py`, исполнитель `device_stop`), F1s (`safe_stop`), F1g (`CommandManager.stopped_after`,
  `command_manager.py:524`; есть в `feat/kimi-servo`, в `main` не влит). Перед F1b (`plugin.py`) и F1o. Решение —
  `design.md` §8в
- **Стадия 0 пройдена 2026-12-08** (CHANGES REQUESTED, все правки внесены в этот текст).
- **Слепая приёмка готова:** `adeb90cfd`, ветка `tests/f1t-blind`, файл
  `Plugins/hub/device_hub/tests/test_safe_stop_all_blind_acceptance.py` (45 случаев; на дереве без F1t 39 failed, 6 passed).
  Исполнитель берёт его cherry-pick и не правит.

TASK: F1t — `device_safe_stop_all {timeout_s?}` зовёт `safe_stop` всех подключённых приборов параллельно с общим сроком; шаг `pre_stop` в `system.yaml` зовёт её     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо, отдельное дерево) -> you(GREEN, hazard-тесты, break-injection) -> reviewer(concurrency)

DESIGN (decided by the lead — you type it, you do not derive it):
  Что уже проверено (стадия 0), не перепроверять:
    PM судит отказ шага по полю `success` конверта (`process/pre_stop.py:182`), а роутер выводит его из ответа обработчика:
    `status == "error"` -> `False` (`router_manager.py:108-127`). Отказ шага -> одна WARNING PM «ошибка ответа», пауза идёт;
    поприборный ответ PM выбрасывает.
  Д1. `manager.py`: `DeviceManager.safe_stop_all(timeout_s: object = 30.0, *, stopped: Callable[[str], bool] = lambda _id: False,
      should_stop: Callable[[], bool] = lambda: False) -> dict`. Не бросает.
      `timeout_s` — `bool`, не число или вне `[1, 32]` (в том числе NaN) -> `{"status": "error", "message": "timeout_s: число от 1 до 32"}`,
      приборы не тронуты. `should_stop()` истинен на входе -> `{"status": "error", "message": "идёт остановка хаба"}`;
      стал истинен в ожидании -> срок ответа `min(deadline, now + 0.5)`.
      Один `deadline = monotonic() + timeout_s`. Берутся приборы с драйвером и `is_connected` (как `manager.py:845-846`);
      неподключённых в `devices` нет; приборов нет -> `{"status": "ok", "devices": {}}`.
  Д1б. Исход прибора D, в потоке этого прибора, по порядку:
      `stopped(D)` истинен -> `{"status": "skipped", "reason": "stopped"}`, `safe_stop` не зовётся;
      `safe_stop(deadline)` вернул `None` -> `{"status": "skipped", "reason": "no_safe_stop"}`;
      dict со `status` `ok` или `error` -> как есть;
      исключение (из `safe_stop` или `stopped`), не dict, другой `status` -> `{"status": "error", "code": "device.safe_stop.error",
      "message": <тип исключения или "негодный ответ">}`;
      поток не вернулся к сроку -> `{"status": "error", "code": "device.safe_stop.deadline", "message": <непустой>}`.
      Коды — из `SAFE_STOP_CODES` (`spi.py`). Поздний итог потока возвращённый ответ не меняет.
  Д1в. Общий итог: `status == "error"`, если есть запись `error` или `skipped/stopped`; иначе `"ok"`. Ключа `success` нет.
      При `error`: `message` и `error` — оба `"безопасная остановка не выполнена: <id>, <id>"`; на каждый такой прибор одна
      WARNING с id и кодом или причиной (PM пишет только «ошибка ответа»).
  Д1а. Общий у `pause_all` и `safe_stop_all` — ОДИН внутренний запуск потоков и ожидание до срока (вердикт `cto` 2026-12-05 §4,
      §8). Учёт занятых приборов — свой у каждой операции: `safe_stop_all` не читает и не пишет `_pause_inflight`; зависший
      `safe_stop` прибора A не мешает паузе слать ему `stop`. Поведение `pause_all` не меняется. У `safe_stop_all` нет `spawn`
      или `spawn` отказал -> драйвер НЕ зовётся (по очереди звать нельзя), запись `error`, код `device.safe_stop.error`.
      Тело `robot_park_all` не трогать.
  Д2. Хаб `plugin.py`: строка в `commands`; метод `cmd_device_safe_stop_all(message)`, аргументы — `message["data"]`.
      Опции регистрации: `executor "device_stop"`, `targets "all"`, `preempts "device_io"`, `expects_full_message True`,
      `metadata` с `description` и `args ["timeout_s?"]`. `stopped = lambda d: ctx.command_manager.stopped_after(message,
      "device_io", d)`; `should_stop = lambda: self._shutting_down`. Нет исполнителя в metadata (образец `plugin.py:1467-1469`)
      -> `{"status": "error", "message": "device_safe_stop_all: нет исполнителя device_stop"}`, приборы не тронуты (без
      сторожа обработчик занял бы поток приёма до 30 с). Имя команды — в `stop_commands` у `_check_stop_protection`.
  Д2а. Framework (находка слепого тестера, воспроизведена): хук `command_options` отбрасывает `expects_full_message` —
      ключа нет в `_COMMAND_OPTION_KEYS` (`process_module/plugins/base.py:42`). Добавить ключ в белый список и в докстринг хука
      (~:1875). В запасной регистрации (исполнитель не принят, `_register_command_with_options`) сохранять `metadata` И
      `expects_full_message`: это свойство сигнатуры обработчика, а не исполнителя. Плагин чинить обходом нельзя.
  Д3. `system.yaml` (шаг `pre_stop`, строка ~388) -> `{process: devices, command: device_safe_stop_all, args: {}, timeout_s: 35}`;
      комментарий над шагом переписать. `robot_park_all` остаётся зарегистрированной, тело — FREEZE.
  Д4. Порядок «Стоп» в PM не меняется: шаг `pre_stop` -> снятие `run_event` -> проход П-ПАУЗА. Настраиваемый порядок — F1o.
  Д5. ADR-DH в `Plugins/hub/device_hub/DECISIONS.md`; в нём строкой: срок хаба 30 с, park берёт свой `params.park_timeout_s`
      (1..60): меньшее значение теперь действует, большее по-прежнему обрежет проход паузы.

ЧТО ВИДИТ ОПЕРАТОР (записать в `Services/device_hub/README.md`, поведение не менять):
  - Робот не дошёл к сроку, `refused`, `park_failed`: проход паузы шлёт `stop SOFT` и отменяет park. Замер на sim v2
    (3 из 3): park принят без тика -> домой не едет; ход домой уже идёт -> доезжает, серво остаётся включённым.
    На настоящем роботе не проверено (стенд S1). Робот на уже законченном park пауза не трогает по итогу: x дома, серво off.
  - До задачи N7 на экране нет сообщения «робот не дошёл домой», только WARNING в журнале.
  - Робот без связи при «Стоп» — не ошибка (как сегодня `skipped not_connected`).

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/manager.py` — Д1, Д1а, Д1б, Д1в
  2. `Plugins/hub/device_hub/plugin.py` — Д2
  3. `multiprocess_prototype/backend/config/system.yaml` — Д3
  4. `Plugins/hub/device_hub/tests/test_safe_stop_all.py` — новый, исполнителя
  5. `Plugins/hub/device_hub/DECISIONS.md` — Д5
  Литералы чужих тестов (команд стало на одну больше; список получен поиском, не прогоном — при другом красном стоп и вопрос):
  6. `Plugins/hub/device_hub/tests/test_op_commands.py` (~72-73: 77 -> 78 и ручные имена)
  7. `Plugins/hub/device_hub/tests/test_spi_commands_acceptance.py` (~79 список; ~478: 77 -> 78; ~607-608: 18 -> 19, 11 -> 12)
  8. `Plugins/hub/device_hub/tests/test_robot_v2_commands_acceptance.py` (~427)
  9. `Services/device_hub/tests/test_spi_contract.py` (~323, 339, 423: 77 -> 78; ~340: 78 -> 79)
  10. `Services/device_hub/tests/test_no_private_driver_state.py` (`_SCANNED_FILES` 96 -> число с учётом двух новых файлов:
      слепого и исполнителя; строка-комментарий по образцу)
  11. `multiprocess_prototype/backend/config/tests/test_shutdown_section.py` (~26)
  12. `multiprocess_prototype/backend/tests/test_launch_pre_stop.py` (~64)
  13. `multiprocess_prototype/backend/tests/snapshots/hikvision_letter_robot.build.json`, `phone_sketch.build.json`
  Framework (Д2а):
  13а. `multiprocess_framework/modules/process_module/plugins/base.py`
  13б. `multiprocess_framework/modules/process_module/tests/test_plugin_command_options.py` (новые тесты в этот файл)
  13в. `multiprocess_framework/modules/process_module/README.md` (~1034) и `DECISIONS.md` (~4230, дописка к тому же ADR)
  Документы:
  14. `multiprocess_prototype/backend/config/README.md` (~52), `Services/device_hub/README.md`,
      `docs/contracts/CAPABILITIES.md` и `.yaml` (перегенерировать, а не править руками; нет способа -> сказать лиду)

REDS (predicted red tests, `path::test_name`; файл `Plugins/hub/device_hub/tests/test_safe_stop_all.py`):
  - ::test_literals_a_b_p1_g1 · ::test_reply_under_1_5s · ::test_total_status · ::test_t1_t2_t3_stop_after_accept
  - ::test_timeout_s_validation · ::test_pause_reaches_device_with_hanging_safe_stop · ::test_exception_does_not_break_neighbours
  - ::test_registered_device_stop_targets_all · ::test_no_executor_guard · ::test_waiting_device_io_preempted
  - ::test_system_yaml_step
  - framework `test_plugin_command_options.py`: опция `expects_full_message` доходит до `register_command`; в запасной
    регистрации она сохраняется вместе с `metadata`

ACCEPTANCE (литералы; тексты `message` у `code`-записей не сравнивать):
  Приборы — двойники, наследники `BaseDeviceDriver`, через `register_driver_factory` после `configure` плагина (менеджер
  создаётся внутри него). Id в реестре строчные (`a`, `b`, `d`): `DeviceEntry.id` — slug. A и B вида `robot`
  (`safe_stop` у A спит 3,0 с, у B сразу `{"status": "ok"}`), `p1` — вида ПЧ (`safe_stop` -> `None`), `g1` — вида `gate`,
  его `safe_stop` пишет на свой провод `close` и отвечает `ok`.
  1. `device_safe_stop_all {timeout_s: 1.0}`: `devices.B == {"status": "ok"}`; `devices.A["status"] == "error"` и
     `devices.A["code"] == "device.safe_stop.deadline"`; `devices.p1 == {"status": "skipped", "reason": "no_safe_stop"}`;
     `devices.g1 == {"status": "ok"}`, провод `g1` — `["close"]`; общий `status == "error"`, `A` есть в `message`, `B` нет;
     от вызова до ответа < 1,5 с.
  2. Без прибора A: общий `status == "ok"` (`p1` с `no_safe_stop` успех не портит).
  3. Порядок со СТОП прибора D (двойник робота; `safe_stop` пишет `park`, СТОП пишет `stop`):
     T1: `safe_stop` другого прибора A держит 1,0 с; общая t=0, вторая общая t=0,1, `robot_stop D` t=0,3 -> провод D
     `["park", "stop"]`, во втором ответе `devices.D == {"status": "skipped", "reason": "stopped"}`, `status == "error"`.
     T2: рабочий `device_stop` занят; общая принята и ждёт, `robot_stop D`, отпустить -> провод D `["stop"]`,
     `devices.D` — `skipped/stopped`, `status == "error"`.
     T3: `robot_stop D`, затем общая -> провод D `["stop", "park"]`.
  4. `timeout_s` из `0.5`, `33`, `True`, `"5"`, `float("nan")` -> `{"status": "error", "message": "timeout_s: число от 1 до 32"}`,
     вызовов `safe_stop` — 0.
  5. Пока поток `safe_stop` прибора A ещё висит, `pause_all` даёт для A `{"status": "ok", "op": "stop"}` (у двойника A есть
     `pause_action`).
  6. Двойник, бросивший `RuntimeError` -> его `code == "device.safe_stop.error"`, соседи `ok`.
  7. Ждущий `vfd_run` в `device_io` получает `{"success": False, "error": "preempted"}`; `run` на проводе `p1` нет.
  8. Нет исполнителя `device_stop` -> `{"status": "error", "message": "device_safe_stop_all: нет исполнителя device_stop"}`,
     вызовов `safe_stop` — 0 (сторож срабатывает раньше, чем код читает
     `message["data"]`).
  9. `get_command_info("device_safe_stop_all")["metadata"]["executor"] == "device_stop"`; `yaml.safe_load` `system.yaml` ->
     шаг `pre_stop` с `command == "device_safe_stop_all"` и `timeout_s == 35`.
  `g1` проходит без строки `gate` в `plugin.py`, `manager.py`, `system.yaml` — это проверяет ревьюер по диффу, не тест.
  Блокирующие вызовы — в daemon-потоке со сроком `join`.
  Инъекции (предсказания лида до прогона): вернуть «только роботы v2» -> `g1`; убрать общий срок -> тест 1,5 с; убрать вопрос
  `stopped` -> T1, T2; общий `_pause_inflight` -> тест паузы; итог только по `error` -> T1; убрать `expects_full_message` ->
  T1, T2; убрать сторожа исполнителя -> `test_no_executor_guard`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Plugins/hub/device_hub/tests`;
  кроме того — `Services/device_hub/tests` (heavy, окно) и файлы 11-12 списка FILES.

REPORT: `docs/reports/kimi-2026-12-04/servo/F1t-final.md` по-русски, простыми словами: числа прогонов, таблица инъекций
  «предсказано / наблюдено», раздел «Что оставил открытым».

OUT OF SCOPE: договор драйвера (F1s); тело `robot_park_all`; хук framework (2.0); порядок приборов внутри стадии (владелец:
  двух стадий хватает); экран «робот не дошёл домой» (N7; обещание `design.md` §8 п.8 закрывается там)
TRAPS: приём park у робота синхронный и может выйти за `deadline` (замер 6 с при сроке 1 с) — ответ в срок держит только
  `join` по общему сроку; `device_stop` имеет один рабочий (`base.yaml:38`): идущий `robot_park_all` задержит общую
  команду; обрыв связи между фильтром `is_connected` и вызовом — годен любой `error` с кодом из `SAFE_STOP_CODES`
HANDOFF IN: стенд S1 — проверить на настоящем роботе, доезжает ли ход домой после `stop SOFT`
