# Карта кода: основание конструктора приборов и сигналов

- **Дата:** 2026-11-30. Только чтение: код не менял, тесты и стенд не запускал.
- **База:** `main` `fdd9c7f05`. Ветка 2.15 — `feat/run-state-2-15-servo-ready` `20720713c` (дерево `servo-215`),
  merge-base с `main` — `55c1bf164` (2026-11-29). С того места в `main` 343 коммита, в ветке 30.
- **Вход:** `docs/handoffs/2026-11-30_device-foundation.md`, `12-fable2-verdict.md` §5 (главный), `10-foundation.md` §E.
- **Строки:** `путь:строка` — по `main`, если не сказано «ветка». Отчёты 10 и 12 цитируют строки ветки `servo-215`;
  в `main` они сдвинуты (таблица в §6).
- **Числа** (счёт файлов, ссылок) — из `git grep` по `main`.

## 0. Инструменты: что дало каждое

| Инструмент | Итог | Что дал |
|---|---|---|
| serena (`initial_instructions`, `get_symbols_overview`, `find_referencing_symbols`) | работает, **неполно** | обзор `plugin.py`, `spi.py`; ссылки на `_safe_call` (13 мест), `PreStopStep`, `ReadinessReasonKey`. По `OpSpec` вернула ссылки **только внутри `spi.py`**; `git grep` даёт ещё 3 рабочих файла (`plugin.py`, `drivers/base.py`, `kinds.py`) и 8 тестов. Межфайловые ссылки serena здесь не годятся как счёт. `find_implementations` не звал: у `DeviceDriver` (Protocol) реализаций нет по наследованию, только утиная типизация |
| atlas (`docs/atlas/INDEX.md`, `python -m scripts.atlas card`) | работает | открытые задачи по модулям: `services/device_hub` — `device-tree-recipe` (B2, E1, V1), `robot-protocol-v2` (13 задач); `plugins/hub` — `device-tree-recipe` (B2, E1, V1); `services/camera_device` — `camera-device-service` (23). Импортёры: `services/device_hub` — 22 файла (21 тест), `plugins/hub` — 20 (14 тестов). Планы `2026-10-27_system-run-state` и `2026-11-26_device-common-base` атлас к хабу **не привязал** (подсказка, не факт) |
| graphify (`graph_stats`, `get_node`, `get_neighbors`) | работает | граф `graphify-out/graph.json` от **2026-11-29 15:12** (60 462 узла). После него в `main` код менял только журнал (1.5f/1.5g) — файлов основания это не касается. `OpSpec` — 15 рёбер, совпадает с `git grep`; `readiness_reasons_are_valid` — единственный потребитель `process_monitor.normalize_leaf` (`:92`). Имена сообществ («device_hub/manager.py») — только подсказка |
| sentrux MCP (`scan`, `health`, `dsm`, `test_gaps`) | работает частично | `quality_signal` 6873, узкое место `depth`; `acyclicity` raw 0 (циклов нет); DSM «all dependencies flow downward», над диагональю 0. `test_gaps` на бесплатном уровне отдал только итоги (8435 исходных файлов, 1210 с тестами), **списка файлов нет** |
| sentrux CLI `sentrux check .` | работает | 43 правила; **границы слоёв зелёные**. Одно нарушение `no_god_files`: `robot_driver_v2/ops.py` (fan-out 17), `robot_driver_v2/driver.py` (16), `tests/test_r2s1d_hazards.py` (17) |
| qex (`get_indexing_status`, `search_code`) | работает, индекс устарел частично | `last_indexed` 2026-11-29T15:51Z. Нашёл `_kind_call` (строки совпадают с `main`), `params_schema_of` — по индексу `:536`, в `main` `:591` (файл менялся журналом). Поиск «код условия, словарь кодов» дал только тестовые `readiness()` с двумя ключами: словаря кодов в коде нет |
| `docs/maps/*.md` | прочитан список | 9 карт; про хаб и условия карты нет. Касаются: `keyed-executor-tools.md` (F1), `recipe-switch.md` (F6, F7а), `pm-lifecycle-commands.md` (F5). Содержимое не читал (бюджет) |

## 1. Карта по задачам

Формат: **файлы и символы** → **интерфейс сейчас** → **кто ссылается** → **тесты** → **риски**.

### F1 — СТОП не ждёт чужой прибор (10 §2.2, вариант A)

- `Plugins/hub/device_hub/plugin.py:325-358` `DeviceHubPlugin.command_options(command_name) -> dict` — сейчас
  `executor`/`key_from` только при `spec.executor`; `robot_park_all` — `executor: device_io, targets: "all"` (`:334-344`).
  Вызывает рамка: `process_module/plugins/base.py:1851-1864` (`command_options` → `register_command(**opts)`).
- `plugin.py:1206-1221` `cmd_robot_park_all` / `_park_all` — проверка «есть исполнитель» через `get_command_info`.
- `Services/device_hub/manager.py:768` `DeviceManager.robot_park_all(args, *, should_stop)` — обход роботов по `id`,
  отправка `park` **последовательно**, одно общее ожидание (докстринг `:768-800`). `manager.py:729-747` `call` — общего
  замка нет (подтверждаю чтением).
- `Services/device_hub/drivers/vfd_driver.py:215` `call`, `:252` `_op_stop`, `:366-375` `_is_draw_locked` (читает
  `mode`/`drawing` носителя без замка).
- `multiprocess_framework/modules/worker_module/keyed_executor.py:86` `KeyedExecutor(…, max_pending=64)` (`:110`),
  `submit` `:165`; отказ `executor_busy` (`:16`, `:49`). Новый `max_pending_per_key` (вариант 3а) — здесь.
- `multiprocess_prototype/backend/topology/base.yaml:35-38` `device_io {max_workers: 4, max_pending: 64}`; новый
  `device_stop` — тут же.
- `command_module/core/command_manager.py:400` `handle_command` → `executor.submit` (`:436-467`): вариант A его **не
  трогает** (10 §4) — правильно, файл занят журналом 1.7.
- **Кто ссылается:** `KeyedExecutor` — 17 файлов (3 рабочих: `keyed_executor.py`, `executor_manager.py`,
  `interfaces.py`; 14 тестов). `command_options` — 11 файлов (4 рабочих). `robot_park_all` — 7+ тестов.
- **Тесты:** `Plugins/hub/device_hub/tests/test_robot_park_all_command.py`, `test_robot_park_all_plugin_acceptance.py`,
  `test_op_commands.py` (счётчики каталога — ожидаемые правки), `test_spi_hazards.py`, `test_t53r2_stop_*`,
  `Services/device_hub/tests/test_r2s1d_hazards.py`, `process_manager_module/tests/test_blueprint_executors.py`,
  `test_run_submit_refus*`. **Пробел:** теста «зависший прибор A не держит B» нет (10 §2.4 — новые).
- **Риск:** порядок команд между приборами перестаёт быть общим (гонка `vfd_run` ↔ рисование, `vfd_driver.py:366-375`).

### F2 — умолчание `servo_off_running: stop`, рецепты букв — `warning` явно

- **Только в ветке.** В `main` ключа `servo_off_running` нет ни в одном файле (`git grep` 0).
- Ветка: `plugin.py:485-500` `_read_servo_off_running(dev_id, value) -> bool`: `None` и `"warning"` → `False`
  (`out_of_spec`), `"stop"` → `True`, прочее → `True` + WARNING. Правка F2 — ветка `None` → `True`.
  Читает его `_register_servo` (ветка `:468-483`), применяет `_servo_reason` (ветка `:443-466`).
- Рецепты букв: `multiprocess_prototype/recipes/hikvision_letter_robot.yaml`, `letter_angle_inspect.yaml`,
  `letter_robot_sim.yaml` (+ фикстура `recipes/tests/fixtures/letter_robot_sim_pre_c30.yaml`). Ключа нет ни в одном
  (в ветке тоже).
- Второе место с тем же правилом: ветка `Services/device_hub/drivers/robot_driver_v2/driver.py:288` (комментарий
  «как `servo_off_running`»).
- **Тесты:** только ветка: `Plugins/hub/device_hub/tests/test_readiness_servo.py`, `test_readiness_servo_hazards.py` —
  ожидают нынешнее умолчание; правятся вместе с F2.
- **Риск:** без F2 при слиянии 2.15 умолчание framework = выбор приложения (вердикт §5).

### F3 — словарь кодов (грамматика + общие коды во framework, коды приборов у драйвера)

- Нового файла пока нет. Место по вердикту — `multiprocess_framework/modules/process_module/health/` (там же
  `schema.py:100-132`: `ReadinessReasonKey`, `READINESS_REASON_KEYS`, шкала NE 107).
- Коды приборов — у драйвера: `Services/device_hub/drivers/base.py:40` `BaseDeviceDriver` (рядом `OP_SPECS` `:62`,
  `pause_action` `:65`) или в `spi.py`.
- Потребители кода (будущие): журнал 4.1 `reason_code` (ветка журнала `Services/journal/command_events.py:140`
  `journal.record(..., reason_code=refused_by, ...)` — у журнала уже есть своё поле `reason_code`).
- **Тесты:** нет. Нужен контракт-тест уникальности (10 §E).
- **Риск слоя:** коды приборов во framework = framework знает приборы (принцип 1). Держать только грамматику и
  общие коды.

### F4 — `code` и `subject` в причине; PM копирует известные ключи (поправка §3.5 п. 3)

Цепочка причины сегодня (прочёл сам):
1. Плагин: `readiness(ctx) -> list[dict]` — хаб отдаёт только `severity`, `reason` (`plugin.py:378-421`).
2. Ребёнок: `process_module/generic/plugin_orchestrator.py:557-584` `_readiness_reasons` → `_canonical_items`
   (`:597-620`) оставляет **только пару `(severity, reason)`** → `_reason(node, severity, reason, source)` (`:632-634`)
   строит ровно четыре ключа. **`code`/`subject` от плагина сегодня срезаются здесь, у ребёнка.**
3. Ребёнок: `process_module/heartbeat/process_heartbeat.py:77-100` `_readiness_signature` — подпись
   `(paused, ready, {(node, severity)})`; F4 «`code` в подписи push» — здесь.
4. PM: `process_manager_module/monitor/process_monitor.py:78-92` `normalize_leaf` → `readiness_reasons_are_valid`
   (`health/schema.py:153-159`) → `readiness_reason_is_valid` (`:135-150`): **лишние ключи разрешены** (`:140`).
5. PM: `process_manager_process.py:1328-1360` `_readiness_leaves`/`_readiness_view`/`_evaluate_run_readiness`,
   `:1652` `_publish_readiness_leaves`; `run_state.py` (10 цитирует `:89-97`, не сверял).
- **Кто ссылается:** `readiness_reasons_are_valid` — 3 файла (`schema.py`, `process_monitor.py`, комментарий в
  `plugin_orchestrator.py:45`); `ReadinessReasonKey` — 1 файл (только `schema.py`; serena и `git grep` сходятся).
  Хуков `readiness()` у плагинов много (тесты: `Services/camera_device/tests/test_readiness.py`,
  `Services/code_reader/...`, `Plugins/io/otel_export/...`): F4 добавляет необязательные ключи — им правки не нужны.
- **Тесты:** `process_manager_module/tests/test_monitor_leaf_reason_fields.py`, `test_monitor_bad_readiness_leaf.py`,
  `test_run_state*.py`; `process_module/tests/test_readiness_policy.py`, `test_requires_unmet_reason.py`. Прямого теста
  `_readiness_signature` в `main` нет (по имени 0); в ветке — `test_heartbeat_warning_push*.py`,
  `test_heartbeat_readiness_push*.py`.
- **Риск:** политика `apply_policy` (`plugin_orchestrator.py:581-583`) работает над парами `(severity, reason)` —
  добавление ключей меняет её вход.

### N7 — условия из драйвера (один метод «мои условия»; плагин хаба только собирает)

- Договор: `Services/device_hub/spi.py:103-141` `DeviceDriver(Protocol)` — метода условий нет. Умолчание —
  `drivers/base.py:40` `BaseDeviceDriver`.
- Ветка уже добавила две «способности вне Protocol» в `drivers/base.py`: `servo_on_start: bool`, `servo_state()`,
  `on_run_start()` (ветка `+19` строк). N7 обобщает `servo_state()` → «мои условия».
- Плагин: `readiness` (`plugin.py:378-421`; в ветке `:391-442`), ветка `_servo_reason` (`:443-466`),
  `_register_servo`, словари `_servo_drivers`/`_servo_run_stop` (ветка `:229-234`).
- Драйвер серво: ветка `Services/device_hub/drivers/robot_driver_v2/state.py` (+106), `driver.py` (+48).
- **Кто ссылается:** `_servo_reason` и `servo_state` — только ветка и её тесты (`Services/device_hub/tests/test_servo_state*.py`,
  `Plugins/hub/device_hub/tests/test_readiness_servo*.py`).
- **Риск:** `robot_driver_v2/driver.py` уже god-файл (fan-out 16 > 15, `sentrux check`); новые импорты туда
  углубят нарушение.

### N8 — действие фазы как данные (к 2.15d), по образцу `pause_action`

- Образец: `drivers/base.py:34` `PAUSE_OPS`, `:65` `pause_action: ClassVar[tuple[str, dict] | None]`, проверка
  `_check_pause_action` `:136-153` (из `__init_subclass__` `:115-133`). Потребитель — `manager.py:278` `pause_all`.
- Ветка: `servo_on_start` и `on_run_start()` — как раз «флаг под серво», которого N8 велит избежать. Правка 2.15d
  заменяет их данными `(фаза, операция, аргументы)`. Потребитель в плагине — ветка `resume` (`:550-…`).
- **Тесты:** `pause_action` — 10 файлов (4 теста); ветка `test_resume_run_start.py`.

### N1 — «откуда пришла команда» (соседняя полоса; только как сосед)

- `command_module/core/command_manager.py:699-705` — `sender` из сообщения уходит в контекст наблюдателя.
- Ветка журнала: `Services/journal/command_events.py:131` `origin = ctx.get("sender") or "system"` — подтверждаю
  цитату 12 §5.
- Полоса журнала правит `process_manager_process.py` (1.3g) и `command_manager.py` (ветка журнала +38 строк).
- Пересечения с основанием: F6 (тот же `process_manager_process.py`), F5 (`origin` у `CommandRef`, 4.2).

### F7а — C-136 + синхронизация приборов от оркестратора

- `plugin.py:1013-…` `cmd_device_sync_set(data)`; `:971` `cmd_device_upsert`, `:983` `cmd_device_upsert_many`.
- `multiprocess_framework/modules/recipe/service.py:393-407` `activate` → `_apply_topology({topology_dict, recipe_path})`;
  `device_sync_set` **не шлёт** (подтверждаю чтением). Манифест — после применения (`:403-406`).
- `multiprocess_prototype/backend/recipe_format_hook.py` (`to_topology`, 10 цитирует `:71-72`).
- GUI-отправитель: `multiprocess_prototype/frontend/bridge/process_manager_proxy.py:98` `{"topology_dict": source}` без
  `recipe_path`.
- **Тесты:** `device_sync_set` — 5 тестов хаба (`test_device_hub_plugin.py`, `test_op_commands.py`,
  `test_readiness_pause*_hazards.py`, `test_spi_commands_acceptance.py`). Теста «смена рецепта из `backend_ctl`
  синхронизирует приборы» нет.
- Соседний план: `device-tree-recipe` (B2, E1, V1 открыты, атлас) — те же файлы хаба.

### F7б — схемы настроек по виду, отказ на неизвестный ключ, миграция, поле версии

- `Services/device_hub/registry/entry.py:26-90` `DeviceEntry` (dataclass, не Pydantic): `transport`, `params: dict`,
  `auto_connect`; `_validate` `:55-61` проверяет только `id` и `transport.type` из `VALID_TRANSPORT_TYPES`
  `{"tcp","rtu","bridge"}` (`:19`). `params` не проверяются.
- `manager.py:554` `upsert`, `:931` `describe`.
- `Services/device_hub/kinds.py:62` `DeviceKind`, `:104` `command_sources`; импортирует все драйверы (`:23-28`).
- `Services/vfd_comm/core/config.py` (10 §E), ветка `robot_driver_v2/driver.py`.
- Рецепты: три рецепта букв (F2) + все с `devices:`.
- **Кто ссылается:** `DeviceEntry` — 67 файлов (50 тестов) — самый широкий радиус основания.
- **Тесты:** `Services/device_hub/tests/test_entry.py`, `test_transports.py`, хаб `test_recipe_params_reach_driver_acceptance.py`,
  `test_robot_v2_params_acceptance.py`; GUI `devices_common/tests/test_edit_keeps_settings.py`. Поле версии формата:
  `git grep` по `schema_version|format_version|registry_version` в `Services/device_hub` и `recipe` — не проверял
  повторно (12 §9 говорит 0).

### F9 — `_safe_call` не считает `status: error` успехом

- `plugin.py:887-906` `_safe_call(fn, *args, **kwargs) -> dict`: `commands_ok += 1` (`:891-892`) **до** взгляда на
  `result["status"]`. `manager.call` (`manager.py:735-745`) и `_park_all` (`plugin.py:1220`) возвращают
  `{"status": "error"}` без исключения → считаются успехом. **Подтверждаю.**
- **Кто ссылается:** 13 мест в `plugin.py` (serena; `git grep -w _safe_call` — 2 файла: `plugin.py` и тест).
- **Тесты:** `commands_ok` упоминают `test_device_hub_plugin.py`, `test_op_commands.py`; проверяют ли они ветку
  «ответ `error` без исключения» — не читал. Делается внутри журнала 4.1.

### N6 — запись ADR: путь в дереве состояния = адрес показания

- Только документ. Кандидаты: `multiprocess_framework/modules/state_store_module/DECISIONS.md` или
  `Services/device_hub/DECISIONS.md` (ADR-DH-*) + `python -m scripts.sync` (правило 8 корневого `CLAUDE.md`).
- Пути показаний хаба: докстринг `plugin.py:12` (`devices.state.<id>.conn`); пульт читает их по строке
  (`Services/control_panel/controls.py:65-71`, `state_path`). Потребителей путей по строке `git grep` не считал.

### F8 с поправкой — типы аргументов → `params_schema`

- Описание сегодня: `spi.py:53` `OpSpec.args_schema: tuple[str, ...]` («?» — необязательный, «только описание»);
  в каталог идёт `metadata["args"]` (`plugin.py:352-353`).
- `params_schema` сегодня наполняет **только** реестр контрактов: `process_module/commands/builtin_commands.py:1054-1073`
  (`contract_registry.get(name)` → `params_schema_of`), реестр заполняют лишь `BUILTIN_COMMAND_CONTRACTS`
  (`builtin_commands.py:4358-4368`). Регистраций из `Services`/`Plugins`/прототипа — 0 (`git grep`).
- `params_schema_of` — `command_contracts.py:591-599` (форма `name/type/required`).
- Потребители: `backend_ctl/command_validate.py:82`, `backend_ctl/capability_render.py:144-152`,
  `backend_ctl/dump_capabilities.py:58-60`.
- Семь операций (10 §E): `robot_servo` (`spi.py:213`), `robot_park`, `robot_stop`, `robot_enqueue_job` (`_ENQUEUE_JOB`
  `:163-167`), `vfd_run` (`:459`), `vfd_set_freq` (`:461`), `vfd_stop` (`:462`).
- **Значит:** F8 — не только `spi.py`. Нужен путь «плагин регистрирует контракт команды» в
  `process_module/plugins/base.py` (регистрация `:1774-1808`, `:1851-1864`) или в `command_options` → реестр. Это
  framework-правка.
- **Тесты:** `process_module/tests/test_command_contracts.py`, `test_plugin_command_options.py`,
  `backend_ctl/tests/test_capabilities.py`, `test_capability_render.py`, `test_phase_e_trust.py`; хаб — `test_op_commands.py`,
  `test_spi_commands_acceptance.py` (счёт каталога).
- Сосед: запрет «в работе» по имени команды — `plugins/base.py:1774-1808` (`run_locked_commands`).

### F5 — `CommandRef` (одна форма ссылки на команду; режется первым)

- `process_manager_module/process/pre_stop.py:50-67` `PreStopStep(BaseModel)`: `process`, `command`, `args`,
  `timeout_s`; `parse_pre_stop` `:85`, `run_pre_stop_step` `:116`. FREEZE-обёртка по 10.
- `Services/control_panel/controls.py:61-76` — вторая форма: `target_process`, `target_command`, `command_args`,
  `value_arg`.
- **Кто ссылается:** `PreStopStep` — 7 файлов (2 рабочих: `pre_stop.py`, `process_manager_process.py:57, 991, 1008`;
  5 тестов). serena и `git grep` сходятся.
- **Тесты:** `process_manager_module/tests/test_pre_stop_contract.py`, прототип `backend/config/tests/test_shutdown_section*.py`.

### F6 — таблица условий по коду в PM (режется первым)

- PM: `process_manager_process.py:243` `__init__`, `:314` `_has_last`, `:319-331` ключи работы (один раз),
  `:867` `parse_pre_stop`, `:2557` `_cmd_topology_apply` (гейт `:2566`).
- Сборка `orchestrator_config` — **две дороги**:
  1. прототип `multiprocess_prototype/backend/launch.py:806-835` (`pre_stop` `:812`, `run_gate`, `RUN_CONFIG_KEYS`,
     `orchestrator_observability_config(...)`);
  2. framework `multiprocess_framework/modules/app_module/builder.py:380-395` (generic-дорога Task 5.13: тот же
     `orchestrator_observability_config`, `pre_stop`/`run_gate` здесь нет).
- Схема: `multiprocess_prototype/backend/config/schemas.py:225` `SystemConfig(RunConfig)`.
- **Тесты:** `process_manager_module/tests/test_run_commands.py`, `test_run_state*.py`, `test_run_autostart.py`;
  `topology/tests/test_apply_topology*.py`. Тестов на таблицу условий нет (новая).

### W2 — общий словарь связи (`LinkState`)

- Класса `LinkState` нет (`git grep` 0). Два словаря сегодня:
  - хаб `conn`: `disconnected | connecting | connected | error | failed` (`plugin.py:78-84`, `:584`, `:603`, `:620-624`,
    `:742-747`); докстринг `plugin.py:12` перечисляет четыре — без `failed`;
  - камеры: `Services/camera_device/interface.py:21` `LinkEvent = Literal["disconnected", "other"]`;
    `plugin_base.py:115` `_FAILED = {"busy","not_found","error","lost"}`, блок `link` (`:781`, `:789-792`, `_LINK_OFF` `:117`).
- Потребитель — журнал 4.4 (`tasks/4.4.md:18` по 10, не сверял).
- **Коллизия имён:** в плане `plans/2026-11-26_device-common-base` id `W2-…` уже заняты (бывший
  `multicam-observability`). В новом плане дать W2 другое имя.

## 2. Общие файлы (= два писателя одновременно нельзя)

| Файл | Задачи основания | Чужие работы на том же файле |
|---|---|---|
| `Plugins/hub/device_hub/plugin.py` | F1, F2, F3/F4 (причины хаба), N7, N8, F7а, F7б, F8, F9 | 2.15a2/c/f (ветка, +173), 2.15b/d/e, журнал 4.1, 4.4; `device-tree-recipe` B2/E1/V1 |
| `Services/device_hub/spi.py` | F8, N7 (Protocol), F3 (коды приборов, если здесь) | `robot-protocol-v2` (13 открытых задач по атласу) |
| `Services/device_hub/drivers/base.py` | N7, N8, F3 | 2.15 (ветка, +19), 2.15d |
| `Services/device_hub/manager.py` | F1 (park всем), F7а/F7б (`upsert`, `describe`) | `robot-protocol-v2` |
| `Services/device_hub/drivers/robot_driver_v2/driver.py` | N7, F7б (схема настроек робота) | 2.15 (ветка, +48); god-файл |
| `Services/device_hub/registry/entry.py` | F7б | — |
| `Services/device_hub/drivers/vfd_driver.py` | F1 (стоп со сроком) | — |
| `multiprocess_prototype/backend/topology/base.yaml` | F1 (`device_stop`) | любые правки исполнителей |
| `multiprocess_framework/modules/worker_module/keyed_executor.py` | F1 (вариант 3а) | `pipeline-live-control` (атлас: 5 задач по `worker_module`) |
| `process_module/health/schema.py` (+ новый файл кодов) | F3, F4 | — |
| `process_module/generic/plugin_orchestrator.py` | F4 | — |
| `process_module/heartbeat/process_heartbeat.py` | F4 (подпись) | **2.15f (ветка, −49/+…)** |
| `process_manager_module/monitor/process_monitor.py` | F4 | — |
| `process_manager_module/process/process_manager_process.py` | F6, F5 (`pre_stop`) | **журнал 1.3g (N1)** |
| `process_manager_module/process/pre_stop.py` | F5 | — |
| `multiprocess_prototype/backend/launch.py` | F6 | — |
| `multiprocess_framework/modules/app_module/builder.py` | F6 | — |
| `multiprocess_prototype/backend/config/schemas.py` | F6, F7б (если версия формата там) | — |
| `multiprocess_framework/modules/recipe/service.py` | F7а (`device_sync_set`), F6 (`conditions` в `topology_dict`) | — |
| `multiprocess_prototype/backend/recipe_format_hook.py` | F6, F7а | — |
| рецепты букв (3 `yaml`) | F2, F7б (миграция) | — |
| `process_module/plugins/base.py` | F8 (путь контракта плагина), W5 | `run_locked_commands` 2.7d |
| `process_module/commands/builtin_commands.py` | F8 (источник `params_schema`) | журнал (в `main` +257 строк с merge-base) |
| `command_module/core/command_manager.py` | F8 (если допуск здесь), N1 | **журнал 1.7 (ветка журнала +38)** |
| `Services/control_panel/controls.py` | F5 | — |

Выводы для порядка: `plugin.py` хаба — узкое горло (9 задач основания + журнал + 2.15). F3+F4 и F6 с хабом файлов не
делят, кроме причин в `readiness` хаба (их можно отложить до окна «хаб возвращается»). F4 и 2.15f делят
`process_heartbeat.py` — F4 после слияния 2.15f.

## 3. Тесты: что есть и где пробел

| Задача | Есть | Пробел |
|---|---|---|
| F1 | park_all (2 файла хаба + 1 в `Services`), `test_spi_hazards.py`, стоп R2 (`test_t53r2_stop_*`, `test_r2s1d_hazards.py`), исполнитель (14 тестов `KeyedExecutor`) | «A завис — B идёт», потолок на прибор, стоп ПЧ со сроком на мосте |
| F2 | ветка `test_readiness_servo*.py` | явное `warning` в рецептах букв |
| F3 | — | контракт-тест уникальности кодов |
| F4 | PM `test_monitor_leaf_reason_fields.py`, `test_monitor_bad_readiness_leaf.py`; ребёнок `test_readiness_policy.py` | `code`/`subject` проходят оркестратор; старый PM + новый ключ; подпись push по `code` (в `main` теста подписи нет) |
| N7 | ветка `test_servo_state*.py`, `test_readiness_servo*.py` | второй сигнал (не серво) без правки плагина |
| N8 | `pause_action` (4 теста), ветка `test_resume_run_start.py` | действие фазы как данные |
| F7а | 5 тестов `device_sync_set` | смена рецепта через `recipe.activate` синхронизирует приборы; путь GUI без `recipe_path` |
| F7б | `test_entry.py`, `test_transports.py`, `test_recipe_params_reach_driver_acceptance.py` | опечатка в `params` — отказ; миграция рецептов |
| F8 | `test_command_contracts.py`, `backend_ctl` (3 файла), `test_plugin_command_options.py` | `params_schema` у команды плагина; мусорный аргумент не доходит до драйвера |
| F9 | `commands_ok` в 2 тестах (содержимое не читал) | `status: error` без исключения → `commands_err` |
| F5 | `test_pre_stop_contract.py`, `test_shutdown_section*.py` | — (новая схема) |
| F6 | тесты работы PM, `test_apply_topology*` | таблица условий: две дороги сборки, два отправителя `topology.apply` |
| W2, N6 | — | документ/решение |

`sentrux test_gaps` списка файлов не дал (бесплатный уровень): пробелы выше — по `git grep` имён, не по покрытию.

## 4. Слои и циклы

- `sentrux check .`: границы слоёв зелёные; циклов нет (`acyclicity` raw 0, DSM над диагональю 0).
- F3: держать во framework только грамматику и общие коды; коды приборов — в `Services` (иначе framework знает
  приборы).
- F8: путь «контракт команды плагина» — во framework (`process_module`), описание операций — в `Services`.
  Направление `Services → framework` разрешено. Плагин хаба не должен импортировать `multiprocess_prototype.*` (ADR-120).
- F6: схема `SystemConfig` — в прототипе, PM — во framework. Framework читает только dict `conditions` (Dict at
  Boundary); схему проверки держать во framework, иначе вторая копия на generic-дороге (`app_module/builder.py`).
- N7/F7б: `robot_driver_v2/driver.py` и `ops.py` уже нарушают `no_god_files` (fan-out 16 и 17). Новые импорты туда
  ухудшат метрику; лучше выносить схему настроек в отдельный модуль.
- 2.0 (`kinds.py` из конфига, `Services → Plugins` запрещено) — вне основания.

## 5. Пересечение `main` и ветки 2.15

- С merge-base `55c1bf164` `main` **не менял** `Plugins/hub/` и `Services/device_hub/` — правки ветки там лягут без
  текстового конфликта.
- `process_module/heartbeat/process_heartbeat.py` и его тесты менялись **только в ветке** (2.15f).
- `main` менял framework там, где ветка не писала: `command_manager.py` (+269), `builtin_commands.py` (+257),
  `command_contracts.py` (+59), `observability_wiring.py` (+209), `interfaces.py` команд (+53) — журнал, ступень 1.
  Текстовых конфликтов нет; **смысловые возможны**: тесты ветки шли на старом framework (наблюдатель команд в
  `handle_command`). Перед инъекциями 2.15c/f — перенос ветки на `main` и прогон.
- Ветка журнала `feat/journal-unified-service` (25 коммитов поверх `main`): `command_manager.py` (+38),
  `Services/journal/command_events.py`, `Plugins/control/robot_control/plugin.py`. С основанием делит
  `command_manager.py` (F8 при допуске там, N1).

## 6. Где отчёты расходятся с кодом (доказательства)

1. **F4: срезает ребёнок, а не PM.** 12 §3.5 п. 3 боится, что старый PM отвергнет причину с новым ключом. В `main`
   PM лишние ключи принимает: `health/schema.py:140` «Лишние ключи не запрещены». Срезает оркестратор ребёнка:
   `plugin_orchestrator.py:614-618` берёт только `severity`, `reason`, `:632-634` строит ровно 4 ключа. 10 §E пишет
   «оркестратор пропускает» — это правка, а не текущее свойство. Опасность «старый PM отвергнет» появится, только если
   F4 введёт `extra="forbid"`; поправку 12 (копировать известные ключи) держать.
2. **F8: «`params_schema` держат камеры» (12 §3.5 п. 2) — неверно для `main`.** `Services/camera_device/commands.py:5-7`
   прямо пишет: модели разбирает сам обработчик, framework `data` не валидирует «до Task 1.3». Реестр контрактов
   заполняют только `BUILTIN_COMMAND_CONTRACTS` (`builtin_commands.py:4358-4368`); регистраций из
   `Services`/`Plugins` — 0. Следствие: F8 требует framework-пути контракта команды плагина; размер S в `spi.py` занижен.
3. **F6: дорога сборки конфига PM не одна.** 10 §3 называет только `launch.py`. Есть вторая —
   `app_module/builder.py:380-395` (generic-дорога). Таблица условий только в `launch.py` не дойдёт до приложений на
   `GenericProcessManagerApp`.
4. **F2: правка только в ветке.** 12 §5 цитирует `plugin.py:492-493` как будто это код — это ветка `servo-215`
   (в ветке `:485-500`). В `main` ключа нет; F2 нельзя делать до слияния 2.15a2.
5. **Строки ветки против `main`** (сдвиг, не ошибка): `command_options` 338-371 → `main` 325-358; `_safe_call`
   1018-1028 → 887-906; `_kind_call` 1063-1077 → 932-948; `launch.py:780-815` → `main` 806-835.
6. **W2: хаб пишет `failed`, докстринг его не знает.** `plugin.py:12` — четыре значения, код пишет и `failed`
   (`:83`, `:406`). Для словаря связи считать пять значений хаба.
7. **Подтверждено чтением:** F9 (`plugin.py:891-892`), «у `manager.call` общего замка нет» (`manager.py:729-747`),
   `max_pending: 64` (`keyed_executor.py:110`, `base.yaml:38`), `recipe.activate` не шлёт `device_sync_set`
   (`service.py:393-407`), GUI шлёт `topology.apply` без `recipe_path` (`process_manager_proxy.py:98`),
   `origin = sender` в журнале (ветка журнала `command_events.py:131`), закрытый список транспортов (`entry.py:19`).

## 7. Что оставил открытым / ненадёжно

- Тесты не запускал; «тест покрывает X» — по имени символа в файле, не по чтению ассертов (F9, F1 особенно).
- `run_state.py:89-97`, `tasks/4.4.md:18`, `recipe_format_hook.py:71-72`, `drivers/base.py:246-266` — цитаты отчётов,
  не сверял.
- Карты `docs/maps/keyed-executor-tools.md`, `recipe-switch.md`, `pm-lifecycle-commands.md` не читал.
- serena: межфайловые ссылки неполные (по `OpSpec` — только свой файл). Радиус взят из `git grep` (счёт файлов),
  поимённо не перечислен для `DeviceEntry` (67 файлов) и `get_command_info` (34).
- `sentrux test_gaps` дал только итог; файлового списка пробелов нет.
- Поле версии формата: собственный поиск не повторял, опираюсь на 12 §9.
- Что GUI кладёт в `source` для `topology.apply` (ловушка 1 из 10 §3) — не проверял.
- Ветку на `main` не переносил; смысловые конфликты с журналом (§5) — предположение.
- Индекс qex частично устарел (сдвиг строк в `command_contracts.py`); граф graphify — от 2026-11-29 15:12.
