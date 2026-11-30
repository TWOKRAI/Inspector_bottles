# Хаб: один стандартный интерфейс прибора и его настроек

- **Дата:** 2026-11-30. Работа только на чтение: код не менял, тесты и стенд не запускал. Дерево — `.claude/worktrees/servo-215` (`b7969ad01`).
- **Запрос:** настройки всех приборов из одного места, лёгкое подключение, один интерфейс для любого прибора через адаптер.
- **Метки:** **[Ф]** — факт, проверен чтением; **[Ч]** — вывод из кода; **[П]** — предложение. Продолжает `02-device-hub.md`.

## 1. Контракт драйвера сегодня

### 1.1 Что обязан иметь новый вид прибора [Ф]

**Protocol `DeviceDriver`** (`Services/device_hub/spi.py:103-141`):
- атрибуты: `kind`, `entry`, `protocol`, `desired_connected`, `reconnect_exhausted`, `stop_aware`, `transport`,
  `disconnect_pending`, `stop_unconfirmed`, `stop_unconfirmed_text`, `last_io`;
- методы: `is_connected`, `stats`, `connect`, `disconnect`, `tick(stop_event)`, `call(op, args)`, `reset_reconnect`,
  `request_disconnect`, `set_degraded`.

`StopAwareDriver` добавляет `request_stop(deadline)` (`spi.py:144-147`).

**Базовый класс `BaseDeviceDriver(BaseManager, ObservableMixin)`** (`drivers/base.py:40`):
- даёт умолчания для всего списка, а ещё `OP_SPECS`, `pause_action`, `RECONNECT_THROTTLE_S`, `snapshot`, `_record_ok/_err`
  (`base.py:62-74,190-273`);
- конструктор — `(entry, protocol=None, *, clock, sleep)` (`base.py:76-89`);
- `__init_subclass__` громко отказывает классу, у которого не совпадают `stop_aware` и `request_stop`, или классу
  с негодным `pause_action` (`base.py:118-156`).

**Наследование обязательно, утиной типизации нет.** Строка таблицы видов отказывает любому классу, который не подкласс
`BaseDeviceDriver` (`kinds.py:80-86`). Значит, «чужой» драйвер обязан тянуть за собой `BaseManager` и `ObservableMixin`
фреймворка.

**Операции.** Каждая операция описана `OpSpec(name, description, args_schema, needs_link, executor, immediate)`
(`spi.py:45-61`). Из `OP_SPECS` класса генерируются команды `<prefix>_<op>` (`kinds.py:104-125`; `plugin.py:1473-1528`).
`args_schema` — только кортеж имён для описания, типов и границ в нём нет (`spi.py:53`). Общей команды
`device_call {device_id, op, args}` нет (`plugin.py:171-195`): операцию без `OpSpec` снаружи не вызвать. Исключение —
регистры, через `device_read`/`device_write`.

**Сборка.** Строка `DeviceKind(kind, drivers{protocol: класс}, prefix, data_ops, build)` (`kinds.py:62-78`). `build`
получает `DriverContext(publish, spawn, robot_store, options, resolve_device)` (`kinds.py:43-50`). В общем контексте
лежит `robot_store` — хранилище конкретного прибора.

**Транспорт.** Закрытый `if/elif` по трём видам: `tcp`, `rtu`, `bridge`. Мост допускает только носителя `kind=robot`
(`transports.py:8-9,41-50`).

**Запись реестра.** `DeviceEntry(id, name, kind, protocol, transport: dict, params: dict, enabled, auto_connect, origin)`
(`registry/entry.py:41-49`).

### 1.2 Что читается мимо Protocol [Ф]

Менеджер — `pause_action`, `OP_SPECS` (`manager.py:361,390`); плагин — `servo_state()`, `on_run_start()`, `entry.params`
(`plugin.py:453,480,569,804`); ПЧ — `mode`/`drawing`/`busy` носителя (`vfd_driver.py:375-389`). База сама называет серво
и запуск «вне Protocol SPI» (`base.py:221-240`); тексты серво — в плагине (`plugin.py:65-66`).

### 1.3 Сколько файлов править, чтобы добавить прибор [Ч, подсчёт чтением]

- обязательно: драйвер `drivers/<x>_driver.py`; строка вида и импорт в `kinds.py:23-30,162-171`; тест и
  `_OTHER_DRIVER_TESTS` в `tests/test_no_private_driver_state.py:34` (иначе сторож красный);
- по случаю: общий каталог в `spi.py`; карта Modbus `Services/<svc>/protocols/<name>.yaml` (ищется **только** там,
  `Services/modbus/core/protocol_file.py:426-429`); новый транспорт в `transports.py`;
- GUI: пакет `frontend/widgets/tabs/services/<kind>/` и строка `_sections.py:415-427`; умолчания формы по `kind`
  (`devices_common/device_form.py:158,196`).

Итого: **2 файла** минимум (драйвер и `kinds.py`), чтобы прибор был доступен командами через `backend_ctl`.
**6–8 файлов** — с тестами и своей вкладкой. Плагин хаба и менеджер не правятся (ADR-DH-012; README `:66-68`).

Вне дерева есть один путь — подкласс плагина с `device_kinds = (*DEFAULT_KINDS, строка)` (README `:68-70`). Но процесс
`devices` в `base.yaml:31` указывает класс `Plugins.hub.device_hub.plugin.DeviceHubPlugin`. Подкласс требует правки
топологии prototype.

## 2. Как сегодня читают, правят, проверяют и применяют настройки прибора

**Источники настроек: пять мест, четыре формы** [Ф]:

- **Рецепт `devices:`** — сырые `dict`, схемы нет (`domain/entities/recipe.py:126-128,195-201`); пишет GUI «Добавить»
  через `RecipeDevicesStore` (`devices_common/add_page.py:1-13`).
- **Реестр `devices.yaml`** — `DeviceEntry`, `params: dict` без схемы (`registry/entry.py:46`); правят `device_upsert*`,
  `device_sync_set`.
- **`entry.params`** — каждый разбирает сам: ПЧ `VfdConfig.from_dict` (`vfd_driver.py:74,122`), робот v2
  `ClientV2Config.from_dict` и `params.get` (`robot_driver_v2/driver.py:184-237`), плагин — `conn_stale_s`,
  `tick_fails_limit`, `servo_off_running` (`plugin.py:480,804-822`). В GUI — текст YAML/JSON, проверка только синтаксиса
  (`device_form.py:206-212,299-313`).
- **Карта регистров YAML** — `RegisterMeta` (`label`, `unit`, `min`, `max`, `hint`; `gd20_direct.yaml:11-27`), в GUI через
  `device_describe` (`manager.py:931-954`); только Modbus.
- **Параметры робота v2** — свой файл и схема (`param_bounds`, `PARAM_ID`; `robot_driver_v2/params.py:43-45`), команды
  `robot_param_set/param_apply` (`spi.py:230-234`).

**Применение** [Ф]: драйвер читает `params` в конструкторе, воркер — раз при старте (`plugin.py:804-822`); смена рецепта
драйвер не обновляет (`manager.py:1058-1063`, C-136, `defects.md:427`). Нет `params_rev`, признака «нужно
переподключение» и ответа «применено / отвергнуто». Общего места настроек нет [Ч]: вкладки на вид (`_sections.py:415-427`).

## 3. Что уже дают соседние контракты

| Контракт | Что даёт | Где |
|---|---|---|
| **Ядро камер `Services/camera_device`** (план `device-common-base`) | `DevicePort(Protocol)`: `open`, `get/set/describe_param(Binding)`, `execute`, кадры, `close` (`interface.py:223-307`); настройки — `SchemaBase`+`FieldMeta` (`registers_base.py:29`); `Binding` поле → узел вендора (`interface.py:55-66`); `ParamInfo` — границы от прибора (`:70-77`); `build_plan`, `check_bindings` (`params.py:75-105`); `drain_link_events` (`interface.py:317-323`) | **лучший образец**: схема + привязки + применение |
| `data_schema_module` | `SchemaBase` + `FieldMeta(label, unit, min, max, readonly, enabled_if, ui_group)`; GUI строит форму из `FieldMeta` | язык схемы настроек внутри фреймворка |
| `robot_comm`, `vfd_comm`, `hikvision_camera` | клиенты протоколов и SDK (`VfdConfig.from_dict` — `vfd_comm/core/config.py:15,37`); `service.py` — карточки без связи (`robot_comm/service.py:1-6`) | библиотеки, не контракт прибора |
| отчёт r2, вердикт CTO (`docs/reports/2026-11-26_robot-device-architecture.md:161-166,225,232`, ветка `r2-device-arch`) | 4 части: связь, желаемое с `params_rev`, журнал, один публикатор; DLL — отдельным процессом; виды из конфига — 2.0 | рамка для п. 5 |

**Пробел** [Ч]: у камер есть схема настроек, но нет допуска команд; у хаба наоборот (осознанно: вариант 2 CTO).

## 4. Что мешает подключить чужой прибор через адаптер или плагин

1. **Наследование фреймворка обязательно** — подкласс `BaseDeviceDriver` (`kinds.py:83-84`). [Ф]
2. **Нет обнаружения видов:** `DEFAULT_KINDS` — константа с прямыми импортами (`kinds.py:23-30,162-171`); `entry_points`
   в проекте нет (grep пуст); `discovery.plugin_paths` ищет плагины процессов, не виды (`system.yaml:331-335`). [Ф]
3. **Слои:** `Services → Plugins` запрещено (`.sentrux/rules.toml:139-141`), менеджер не импортирует драйвер из
   `Plugins/`. Законный путь — строку вида собирает `Plugins/hub` и подаёт `DeviceManager(kinds=…)` (`manager.py:106`). [Ф]
4. **Протоколы — только `Services/*/protocols`** (`protocol_file.py:427`); **транспорты — закрытый список**, мост —
   только робот (`transports.py:8-9,41-50`). [Ф]
5. **Нет общей команды и схемы аргументов** операции (`spi.py:53`); **нет схемы настроек** и ответа о применении. [Ф]
6. **Способности вне Protocol** (серво, `on_run_start`, `mode`/`drawing`) — через `getattr`, тексты — в плагине. [Ф]
7. **Изоляции нет:** зависание DLL задевает соседей, крах процесса снимает все приборы (ADR-PH-001). [Ч]
8. **Один неизвестный `kind` в `devices.yaml` гасит весь реестр** (`manager.py:160-161`) — главный риск для чужих
   пакетов. [Ф]

## 5. Предложение: минимальный стандартный интерфейс [П]

### 5.1 Контракт: словари на границе, только stdlib, без классов фреймворка

Файл `Services/device_hub/adapter.py` (слой Services, по правилу «Dict at Boundary»):

```python
from typing import Protocol, runtime_checkable

@runtime_checkable
class DeviceAdapter(Protocol):
    """Чужой прибор. Только dict и простые типы; ни одного импорта фреймворка."""

    def describe(self) -> dict:
        """{kind, vendor, model, version,
            settings: {поле: {type, label, unit, min, max, enum, default, apply: live|reconnect}},
            ops: [{name, args: {имя: {type, required, min, max}}, needs_link, immediate}],
            status: {поле: {type, unit}}, capabilities: [safe_state, servo, ...]}"""

    def connect(self, settings: dict) -> None: ...      # бросает при отказе; текст — причина
    def disconnect(self) -> None: ...
    def link(self) -> dict: ...                         # {state: up|down|connecting|failed, reason}
    def poll(self) -> dict | None: ...                  # блок состояния по схеме status
    def apply_settings(self, values: dict) -> dict: ... # {applied: [...], rejected: {поле: причина}, reconnect: bool}
    def call(self, op: str, args: dict) -> dict: ...    # {status: ok|error, reason_code?, ...}
    def safe_state(self, level: str) -> dict: ...       # пауза и стоп: level = pause|stop; {status, ...}
```

**Сторона хаба — одна обёртка `AdapterDriver(BaseDeviceDriver)`:** `describe()["ops"]` → `OP_SPECS`, `settings` → схема
для `device_describe`, `link()` → `is_connected`/`conn`, `poll()` → `tick`, `safe_state` → `pause_action`/`request_stop`.
Супервизор, такт, допуск, журнал и готовность работают с ней без правок; чужой код наследования не видит.

**Новые общие команды хаба:**
- `device_call {device_id, op, args}` — допуск проверяет аргументы по схеме из `describe`;
- `device_settings_get {device_id}` → `{values, schema, rev}`;
- `device_settings_set {device_id, values, rev}` → проверка по схеме, затем `apply_settings`, ответ
  `{applied, rejected, reconnect, rev}`.

Так работа с настройками любого прибора идёт из одного места, и GUI строит форму по схеме, как сегодня по `FieldMeta`.

**Внутри фреймворка схему пишут `SchemaBase` + `FieldMeta`** (`data_schema_module`). Обёртка переводит `FieldMeta` в
словарь `settings` и обратно. Привязку поля к узлу вендора берём из камер: `Binding`.

### 5.2 Скелет адаптера (чужой Modbus-датчик)

```python
# Plugins/devices/acme_sensor/adapter.py — фреймворк не импортируется
import socket

class AcmeSensorAdapter:
    _sock = None

    def describe(self) -> dict:
        return {"kind": "acme_sensor", "settings": {
                    "host": {"type": "str", "apply": "reconnect"},
                    "period_ms": {"type": "int", "min": 50, "max": 5000, "unit": "мс", "apply": "live"}},
                "ops": [{"name": "zero", "args": {}}], "status": {"temp_c": {"type": "float"}}}

    def connect(self, s: dict) -> None: self._sock = socket.create_connection((s["host"], 502), 1.0)
    def disconnect(self) -> None: self._sock = None
    def link(self) -> dict: return {"state": "up" if self._sock else "down"}
    def poll(self) -> dict | None: return {"temp_c": 21.5}
    def apply_settings(self, v: dict) -> dict: return {"applied": ["period_ms"], "rejected": {}, "reconnect": "host" in v}
    def call(self, op: str, args: dict) -> dict: return {"status": "ok" if op == "zero" else "error"}
    def safe_state(self, level: str) -> dict: return {"status": "ok"}
```

Подключение — одна строка конфига вида (вместо правки `kinds.py`). Её собирает слой `Plugins/hub` и подаёт
`DeviceManager(kinds=…)`. Это не нарушает `Services → Plugins`:

```yaml
device_kinds:
  - {kind: acme_sensor, adapter: "Plugins.devices.acme_sensor.adapter:AcmeSensorAdapter", host: inproc}
```

### 5.3 Варианты размещения адаптера

| Вариант | Как | За | Против |
|---|---|---|---|
| **A. В процессе `devices`** | класс грузится по строке конфига | ноль IPC, все механизмы хаба сразу | сбой DLL задевает всех (ADR-PH-001); только Python |
| **B. Отдельный процесс фреймворка** | процесс из рецепта с тем же адаптером; в хабе `RemoteAdapterDriver` по роутеру | изоляция, перезапуск; совпадает с CTO «DLL — отдельным процессом» (r2 `:232`) | IPC 0,2–2 мс (ADR-DH-001); прокси жив, прибор нет; второй дом состояния |
| **C. Вне фреймворка** | `RemoteAdapterDriver` по TCP, JSON, те же 7 методов | любой язык | свой протокол: версия, доступ, таймауты |

**Выбор** [П]: сначала A; B и C — транспорты того же контракта, когда появится прибор с DLL (иначе два контракта).

### 5.4 Что делать до 1.0 и после

| Когда | Шаг | Размер (оценка) |
|---|---|---|
| **1.0** | нового кода нет (CTO: без нового модуля и правок framework, r2 `:11,264`); C-136 через `params_rev` (r2 `:164`); контракт — черновик ADR для CTO | S + текст |
| после 1.0 | `adapter.py`, `AdapterDriver`, `device_call`, `device_settings_get/set`, схема из `FieldMeta`; неизвестный вид — в карантин, не пустой реестр; общая вкладка настроек по схеме | M + M |
| 2.0 | виды из конфига (r2 `:225`); `RemoteAdapterDriver` (B, C); схема настроек вместе с ядром камер | M–L |

**Не делать** [П]: класс-бог для камер и приборов (вариант 1 CTO отвергнут, r2 `:135`); кадры и SHM в контракте; B/C до A;
загрузку адаптера из `Services/device_hub` напрямую (только через `Plugins/hub`).

## 6. Реестр команд и шаблоны (идея владельца) — факты

**Провод робота v2 уже декларативен** [Ф]:
- `Services/robot_comm/protocols/delta_v2.yaml` — «единственный источник контракта». В нём регистры (`:17`) и
  `opcodes:` (`:532`), например `SERVO: {code: 0x41, argc: 1, busy: deny, args: [{name: on, type: u16}], result: instant}`
  (`:541`).
- `codegen.py:1-8` порождает из него `core/protocol_v2.py`: `OP` (`:62,71`) и `OP_SPEC` (`:78,253`), с пометкой
  «СГЕНЕРИРОВАНО… не править руками» (`:1-2`). Ещё он порождает `core/params_v2.py` и Lua-блок прошивки между маркерами.
- Запись на провод — один общий метод `RobotClientV2.cmd(op, args)`: одна транзакция mailbox, проверка `argc` по `OP_SPEC`
  (`client_v2.py:564-567`).
- У v1 своя карта: `delta_universal3.yaml` и python-карты, источник истины — python (ADR-DH-005).

**Над проводом — ручные слои** [Ф]: метод клиента `servo()` → `cmd("SERVO", [1|0])` (`client_v2.py:995-997`); операция
драйвера `_op_servo` (`robot_driver_v2/ops.py:152`) и строка `OPS["servo"]` (`ops.py:333-347`); описание
`OpSpec(name="servo", args_schema=("on",))` (`spi.py:213`). Из `OpSpec` генерируется команда хаба `robot_servo`.

**Команд хаба 77:** 59 из каталогов `OpSpec`, 18 вручную в `commands` плагина (README `:52-63`; `plugin.py:171-195`).
Каталоги: `ROBOT_V2_OPS` 20, `ROBOT_V1_OPS` 27, `ROBOT_DATA_OPS` 12, `VFD_OPS` 5 (`spi.py:182,262,371,457`).

**Что даёт фреймворк** [Ф]:
- **`CommandManager`:** `register_command(name, handler, metadata, tags, strategy)`, `get_command_info`, `get_commands`
  (`command_module/interfaces.py:50-60,122`; `core/command_manager.py:518`). Хаб кладёт в `metadata` `description`, `args`
  (список имён), `executor`, `key_from` (`plugin.py:338-371`). Из этого `backend_ctl` генерирует
  `docs/contracts/CAPABILITIES.yaml` (шапка `:1-3`).
- **`message_module`:** `build_command_message(target, command, args)` (`builders/command_envelopes.py:20`);
  `MessageContractRegistry` — ключ → Pydantic-схема с `params_in_data` для параметров команды (`contracts/registry.py:46-64,92`).
  **Вне модуля ни одной регистрации контракта нет** (grep `MessageContract(` вне тестов — 0): схемы аргументов команд хаба
  не проверяет никто.
- **Шаблонов команд с переменными нет.** Ближе всего пульт: `ControlSpec.target_command` + фиксированные `command_args`
  + значение контрола под `value_arg` (`Services/control_panel/controls.py:71-76,134-142`). В рецепте:
  `{target_command: vfd_set_freq, value_arg: freq_hz, command_args: {device_id: vfd_belt}}`
  (`recipes/hikvision_letter_robot.yaml:462-465`).

**Что правят руками для одной команды робота.** Пример — коммит `cf9e2038b` (`robot_calib_belt/frame/tools`), 15 файлов
[Ф, `git show --stat`]:
- код: `robot_driver_v2/ops.py`, `params.py`, `texts.py`, `kinds.py`, `robot_data_ops.py`, `spi.py`;
- тесты: 7 файлов, среди них счётчики команд в `test_op_commands.py` и `test_spi_contract.py`, и сторож
  `test_no_private_driver_state.py`;
- контракт: `docs/contracts/CAPABILITIES.yaml` и `.md` (генерируются).

Для команды с новым опкодом прошивки добавляются ещё [Ч]: строка `opcodes:` в `delta_v2.yaml` и перегенерация, метод
клиента `client_v2.py`, обработка в симуляторе `server/sim_core_v2.py`. Если нужна кнопка — ещё презентер или виджет GUI
либо строка пульта в рецепте. Руками дублируются три вещи:
- имя операции — в `OPS`, `OpSpec` и методе клиента;
- имена аргументов — в `args_schema`, проверке `args.py` и `args:` YAML;
- описание — в `OpSpec.description` и `info` YAML.

## Что оставил открытым / ненадёжно

- Ничего не запускал; подсчёт файлов (п. 1.3, 6) — чтением; `combo.py`, `master_detail.py` не читал.
- П. 6: файл Lua-прошивки v2 и вызов `robot_servo` в GUI grep не нашёл.
- Позволяют ли правила sentrux импорт `Plugins → Plugins` (обёртка в `Plugins/hub` грузит `Plugins/devices/*`), не сверял:
  читал только строки `Services → Plugins` (`.sentrux/rules.toml:139-141`).
- Варианты B и C не прототипированы. Цена IPC взята из ADR-DH-001 (0,2–2 мс), не замерял.
- Форма `describe()` и словарь `link.state` — эскиз. Словарь связи r2 требует выбрать до кода
  (`down|connecting|up|lost|reconnecting|failed|closing` против `off/up/lost/idle` у камер). Я взял урезанный набор —
  это нужно согласовать.
- Как сочетать `apply_settings` с файлом параметров робота v2 (своя схема, `param_bounds`), не прорабатывал. Возможно,
  робот останется на своих командах `param_*`.
- Строки отчёта r2 — из ветки `r2-device-arch`, которой нет в `main`. План `camera-device-service` не открывал: по плану
  `device-common-base` он заменён (SUPERSEDED).
