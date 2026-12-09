# Task F7b: схемы настроек по виду, отказ на неизвестный ключ, `format_version`, проверка чистой функцией

- **Level:** Senior+ · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`DeviceDriver`: схема настроек вида)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F7a, F7c (хаб). Вопрос владельцу 2 (`plan.md`) — до старта; без ответа «да» — только WARNING вместо отказа
- **12 §5:** F7б вместе с N4 (поле версии) и N5 (проверка чистой функцией)

TASK: F7b — опечатка в настройках прибора видна до подключения, а не молчит     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо) -> you(GREEN, break-injection) -> reviewer

DESIGN (decided by the lead — you type it, you do not derive it):
  Д1. `drivers/base.py`: `PARAMS_SCHEMA: ClassVar[type[BaseModel] | None] = None` (Pydantic, `extra="forbid"` — это конфиг,
      который пишет человек; по проводу правило другое, 12 §3.5 п.3). Робот v2 и ПЧ объявляют свои модели по таблице
      шага 0 F7c; прочие виды — `None` (проверки нет, как сейчас).
  Д2. Чистая функция `Services/device_hub/registry/check.py::check_entry(entry_dict, kinds) -> list[dict]` — элемент
      `{"device": id, "key": путь, "problem": "unknown_key" | "bad_value", "text": str}`; не бросает, без ввода-вывода.
  Д3. `DeviceManager.upsert` / подключение: `unknown_key` в записи из РЕЦЕПТА (`origin: recipe:*`) или из команды
      `device_upsert` -> прибор не подключается; причину отдаёт `readiness()` хаба (`plugin.py`):
      `{"code": "config.invalid", "subject": id, "reason": "<id>: неизвестный ключ настроек <key>"}`. Запись из файла
      реестра `data/devices.yaml` (сохраняет `upsert`, F7c его не мигрирует) -> только WARNING, прибор подключается.
      Критерий — ПУТЬ ПРИХОДА записи, не `origin` (запись в файле хранит `origin: recipe:*`): строго — запись пришла в
      `device_sync_set` или `device_upsert` (аргумент `strict=True` у вызова проверки); мягко — прочитана из файла при
      старте (загрузка реестра). Запись из файла, потом пришедшая в `device_sync_set`, — строго.
      `bad_value` известного ключа -> одна WARNING и умолчание (ключи безопасности закрывают, правило 2.7d M1).
  Д4. Поле версии формата и опечатка верхнего ключа записи — задача F7d (другие файлы).
  **Одно правило для F7b и F7d (решение 32; вердикт `cto` 2026-12-05 §7):** неизвестный ключ в записи из рецепта — отказ
  подключения; в записи из старого файла реестра — WARNING.
      `device_upsert` — строгий путь, как в Д3.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/registry/check.py` — новый (Д2)
  2. `Services/device_hub/drivers/base.py` — Д1
  3. `Services/device_hub/manager.py` — Д3
  4. `Services/device_hub/drivers/robot_driver_v2/params_model.py` — новый, модель v2
  5. `Services/device_hub/drivers/robot_driver_v2/driver.py` — одна строка `PARAMS_SCHEMA = RobotV2Params` и её импорт
  6. `Services/device_hub/tests/test_params_check.py` — новый
  7. `Plugins/hub/device_hub/plugin.py` — причина `config.invalid` в `readiness()` (Д3)
BRIEF-OVERRIDE: 7 путей; лид делит бриф на два прохода того же автора: пп. 1–6 и пп. 6–7.
  Модель ПЧ — `Services/vfd_comm/core/config.py` уже есть? (10 §E): если годна — ссылка, иначе стоп и лиду.

REDS (predicted red tests, <= 10, `path::test_name`):
  - Services/device_hub/tests/test_params_check.py::test_unknown_param_key_refuses_connect
  - ::test_bad_value_warns_and_defaults · ::test_check_entry_is_pure · ::test_kind_without_schema_unchanged
  - ::test_old_registry_file_unknown_key_only_warns · ::test_readiness_reports_config_invalid

ACCEPTANCE: `upsert` робота v2 с `params {servo_off_runing: "stop"}` -> прибор не подключён, причина `config.invalid`,
  текст `robot_main: неизвестный ключ настроек servo_off_runing`; `check_entry` на той же записи -> один элемент
  `problem == "unknown_key"`; старый `devices.yaml` с `word_order` у робота v2 -> загружен, прибор подключён, одна WARNING;
  та же запись в файле с `origin: recipe:letters` -> тоже подключён, одна WARNING; она же в `device_sync_set` -> отказ.
  Инъекции: `extra="ignore"` -> первый тест; `check_entry` пишет в реестр -> `test_check_entry_is_pure`; строгость по
  `origin` вместо пути прихода -> `test_old_registry_file_unknown_key_only_warns`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh heavy <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Services/device_hub/tests Plugins/hub/device_hub/tests`

OUT OF SCOPE: команда «проверить без применения» (2.0); форма настроек в GUI; открытый список транспортов (2.0)
TRAPS: `driver.py` уже нарушает `no_god_files` (fan-out 16): ровно один новый импорт, `sentrux check .` — без нового нарушения
HANDOFF IN: none
