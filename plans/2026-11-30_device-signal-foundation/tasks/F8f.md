# Task F8f: путь framework — плагин регистрирует контракт своей команды

- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (хук `command_options`: ключ `contract`)
- **Gate:** `pre_report_gate.py`
- **Состояние на 13.12.2026** — в main `ef9c9f7a8`, ADR-PM-075. Входное IPC-ревью относится к `10754053a`. Новые тесты покрывают недопустимое имя, расположение параметров, недоступность реестра, запасную регистрацию и проекцию результата. Сквозная проверка объявлений хаба остаётся в P5a.
- **Dependencies:** F1c (общий `plugins/base.py` — один писатель). F8 и первая пара используют результат F8f. В `builtin_commands.py` менять только проекцию каталога по Д5. `command_manager.py` не меняется.

TASK: F8f — `command_options()` плагина может вернуть Pydantic-модель параметров; она попадает в реестр контрактов и в `params_schema`     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> you(INTERFACE+REDS, GREEN, break-injection) -> reviewer(IPC)

DESIGN (decided by the lead — you type it, you do not derive it):
  Д1. `process_module/plugins/base.py` — место, где `command_options` идёт в `register_command(**opts)` (`:1851-1864` по
      карте кода): ключ `contract` (подкласс `BaseModel`) вынимается из `opts` ДО `register_command` и регистрируется
      `services.contract_registry.register(name, model, params_in_data=True)`. Ключ `contract` — в `_COMMAND_OPTION_KEYS`
      (`plugins/base.py:42`, иначе он уходит в «неизвестные опции»). Использовать существующий реестр, при наличии `router_manager` и отсутствии реестра создать его один раз при первой необходимости.
      Недоступен — WARNING один раз на плагин, команда регистрируется как прежде. Пустое или нестроковое имя пропустить с ERROR до диспетчера. Повтор модели с `params_in_data=True` допустим, другая модель или расположение данных — конфликт до регистрации. После отказа обеих регистраций контракт не ставить.
  Уточнение (вердикт `cto` 2026-12-05 §7): `services` в `services.contract_registry` — объект сервисов процесса
      (`IProcessServices`); реестр контрактов — объект ядра (`message_module/contracts/registry.py`), **не слой
      `Services/`**. Задача из `Services/` ничего не импортирует.
  Д2. Сохранить путь параметров `introspect.capabilities`. `builtin_commands.py::_cmd_introspect_capabilities` берёт `params_schema` из реестра.
  Д3. Проверка по проводу остаётся «warn» (`message_module/DECISIONS.md:124`); отказ по аргументам — у владельца команды (F8).
  Д4. ADR в `process_module/DECISIONS.md`: одна форма типов аргументов — `params_schema` (12 §3.5 п.2); `OpSpec.args_schema`
      и `metadata["args"]` — описание для человека, FREEZE.

  Д5. Дополнение ORDER 0.4 к исходной версии `10754053a`. В `_cmd_introspect_capabilities` явно отобразить
      опциональное `metadata.operation` по [SIG-IO](../signals-io.md) рядом с `params_schema`. Передавать
      разрешённые сериализуемые поля по значению. Не передавать callback, тип модели или произвольную
      метаинформацию. Старые команды выдают прежнюю форму. Ни одной проверки имени прибора.
      У запасной регистрации без исполнителя убрать `operation`, оставить прочую метаинформацию и `expects_full_message`. Схема параметров строится из зарегистрированной модели.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_framework/modules/process_module/plugins/base.py` — Д1
  2. `multiprocess_framework/modules/process_module/tests/test_plugin_command_contract.py` — новый
  3. `multiprocess_framework/modules/process_module/{DECISIONS,README}.md` — Д4 и границы F8f
  4. `multiprocess_framework/modules/process_module/commands/builtin_commands.py` — Д5, тест в файле 2

REDS (predicted red tests, <= 10, `path::test_name`):
  - .../test_plugin_command_contract.py::test_contract_reaches_capabilities_params_schema
  - ::test_no_registry_warns_once_command_works · ::test_same_model_twice_ok · ::test_other_model_conflict_raises
  - ::test_contract_key_not_passed_to_register_command
  - ::test_async_operation_exposed_with_schema · ::test_legacy_without_operation_unchanged
  - ::test_sync_operation_exports_no_private_metadata · ::test_failed_fallback_cannot_install_contract_or_advertise_operation

ACCEPTANCE: плагин с командой `pump_start` и `command_options -> {"contract": PumpStart}` (`speed: float`, обязательное) ->
  `introspect.capabilities` этого процесса: `params_schema == [{"name": "speed", "type": "float", "required": true}]`
  (форма `params_schema_of`, сверить с `command_contracts.py:591-599`); `register_command` не получил ключ `contract`.
  Процесс на настоящих `ProcessModule` + `router_manager` (не заглушка services): тот же `params_schema`.
  Для `sort_bin` отдать `operation.mode=async`, `key=ticket` и объявленный шаблон пути, для sync
  не выдумывать ключ. У старой команды без метаданных дополнительных полей нет.
  Инъекция: не вынимать `contract` -> `test_contract_key_not_passed_to_register_command`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/process_module/tests/test_plugin_command_contract.py multiprocess_framework/modules/process_module/tests/test_plugin_command_options.py`

OUT OF SCOPE: хаб и его 7 операций (F8); строгая проверка по проводу; `backend_ctl`
TRAPS: запрет «в работе» по имени команды (`plugins/base.py` `run_locked_commands`, рядом) не трогать
HANDOFF IN: none
