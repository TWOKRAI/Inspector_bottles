# Task F8f: путь framework — плагин регистрирует контракт своей команды

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (хук `command_options`: ключ `contract`)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F1c (общий `plugins/base.py` — один писатель). Параллельно F3. Нужна F8 (хаб). Не трогает файлы журнала (`builtin_commands.py`, `command_manager.py`)

TASK: F8f — `command_options()` плагина может вернуть Pydantic-модель параметров; она попадает в реестр контрактов и в `params_schema`     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> you(INTERFACE+REDS, GREEN, break-injection) -> reviewer(IPC)

DESIGN (decided by the lead — you type it, you do not derive it):
  Д1. `process_module/plugins/base.py` — место, где `command_options` идёт в `register_command(**opts)` (`:1851-1864` по
      карте кода): ключ `contract` (подкласс `BaseModel`) вынимается из `opts` ДО `register_command` и регистрируется
      `services.contract_registry.register(name, model, params_in_data=True)`. Ключ `contract` — в `_COMMAND_OPTION_KEYS`
      (`plugins/base.py:42`, иначе он уходит в «неизвестные опции»). Реестр создаётся только при `router_manager`
      (`builtin_commands.py:4343-4356`): нет реестра — WARNING один раз, команда регистрируется как прежде. Повтор того же ключа с той же моделью — без ошибки; с другой — ошибка регистрации плагина.
  Уточнение (вердикт `cto` 2026-12-05 §7): `services` в `services.contract_registry` — объект сервисов процесса
      (`IProcessServices`); реестр контрактов — объект ядра (`message_module/contracts/registry.py`), **не слой
      `Services/`**. Задача из `Services/` ничего не импортирует.
  Д2. `introspect.capabilities` ничего не правит: `builtin_commands.py:1054-1073` уже берёт `params_schema` из реестра.
  Д3. Проверка по проводу остаётся «warn» (`message_module/DECISIONS.md:124`); отказ по аргументам — у владельца команды (F8).
  Д4. ADR в `process_module/DECISIONS.md`: одна форма типов аргументов — `params_schema` (12 §3.5 п.2); `OpSpec.args_schema`
      и `metadata["args"]` — описание для человека, FREEZE.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_framework/modules/process_module/plugins/base.py` — Д1
  2. `multiprocess_framework/modules/process_module/tests/test_plugin_command_contract.py` — новый
  3. `multiprocess_framework/modules/process_module/DECISIONS.md` — Д4

REDS (predicted red tests, <= 10, `path::test_name`):
  - .../test_plugin_command_contract.py::test_contract_reaches_capabilities_params_schema
  - ::test_no_registry_warns_once_command_works · ::test_same_model_twice_ok · ::test_other_model_conflict_raises
  - ::test_contract_key_not_passed_to_register_command

ACCEPTANCE: плагин с командой `pump_start` и `command_options -> {"contract": PumpStart}` (`speed: float`, обязательное) ->
  `introspect.capabilities` этого процесса: `params_schema == [{"name": "speed", "type": "number", "required": true}]`
  (форма `params_schema_of`, сверить с `command_contracts.py:591-599`); `register_command` не получил ключ `contract`.
  Процесс на настоящих `ProcessModule` + `router_manager` (не заглушка services): тот же `params_schema`.
  Инъекция: не вынимать `contract` -> `test_contract_key_not_passed_to_register_command`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/process_module/tests/test_plugin_command_contract.py multiprocess_framework/modules/process_module/tests/test_plugin_command_options.py`

OUT OF SCOPE: хаб и его 7 операций (F8); строгая проверка по проводу; `backend_ctl`
TRAPS: запрет «в работе» по имени команды (`plugins/base.py` `run_locked_commands`, рядом) не трогать
HANDOFF IN: none
