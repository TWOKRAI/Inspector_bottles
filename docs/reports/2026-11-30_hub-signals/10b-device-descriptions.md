# Описание прибора: схема и три заполненных примера

- **Дата:** 2026-11-30. Только чтение: код не менял, ничего не запускал. Дерево `servo-215` (`b7969ad01`).
- **Метки:** **[Ф]** — прочёл сам, рядом `файл:строка`; **[О]** — из отчётов 02, 08, 09; **[П]** — предложение.
- К отчёту `10-foundation.md`, задача A.

## 1. Схема описания [П, не запускал]

Язык — `data_schema`: `SchemaBase` + `FieldMeta`. У `SchemaBase` `extra` не задан, лишний ключ молча теряется
(`schema_base.py:56-60` [Ф]; Fable проверил запуском, 08 §1 п. 4). Поэтому у каждой новой схемы `extra="forbid"`.

Главное решение: **настройки прибора — не поля описания, а ссылки на классы `SchemaBase` в `SchemaRegistry`**.
`FieldMeta` уже несёт подпись, единицы, границы, `apply`, `enabled_if`, `ui_group` (`field_meta.py:175-316` [Ф]).
Второй язык описания полей не нужен: словарь `settings` из отчёта 09 §5.1 — это `FieldMeta.to_dict()`
(`field_meta.py:438-470` [Ф]).

```python
# Services/device_hub/description.py — слой Services (контракт приборов в 1.0 — в хабе, вердикт CTO 11-26)
from typing import Annotated, Literal
from pydantic import ConfigDict, Field
from multiprocess_framework.modules.data_schema_module import SchemaBase

STRICT = ConfigDict(extra="forbid", frozen=True)
Code = Annotated[str, Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)+$", max_length=64)]
Severity = Literal["failure", "check_function", "out_of_spec", "maintenance"]   # NE 107, как schema.py:126
LinkState = Literal["down", "connecting", "up", "lost", "failed"]             # общий словарь; выбрать до 4.4

class Identity(SchemaBase):
    model_config = STRICT
    kind: str                      # robot | vfd | camera | modbus
    protocol: str                  # delta_v2 | gd20_bridge | mvs
    vendor: str = ""
    model: str = ""
    contract_version: int = 1      # якорь набора pytest соответствия (08 §2)

class LinkSpec(SchemaBase):
    model_config = STRICT
    transports: tuple[Literal["tcp", "rtu", "bridge", "sdk"], ...]
    carrier_kinds: tuple[str, ...] = ()           # для bridge: чей транспорт нужен
    states: dict[str, LinkState]                  # свой словарь прибора -> общий
    connect_powers_on: Literal["never", "by_setting"] = "never"

class SettingsSpec(SchemaBase):
    model_config = STRICT
    schemas: tuple[str, ...]       # имена в SchemaRegistry, по владельцу: хаб -> вид -> протокол
    device_resident: str = ""      # параметры, которые живут в приборе: своя ревизия и своя операция применения

class Operation(SchemaBase):
    model_config = STRICT
    name: str
    args: str = ""                 # имя модели аргументов в SchemaRegistry; "" — без аргументов
    needs_link: bool = True
    immediate: bool = False        # класс СТОП: никогда не в очередь
    run_locked: bool = False       # запрет в RUNNING (сегодня run_locked_commands, plugins/base.py:1835-1846 [О])
    operator: bool = False         # можно ставить в CommandRef кнопки
    wire: str = ""                 # опкод файла протокола, если операция 1:1; "" — многошаговая, это код драйвера

class ConditionSpec(SchemaBase):
    model_config = STRICT
    code: Code                     # subject всегда = id прибора
    severity: Severity             # до пуска
    running: Severity | None = None  # в RUNNING; None — как до пуска
    text: str = Field(max_length=200)  # подстановка только {subject}

class SafeStateSpec(SchemaBase):
    model_config = STRICT
    pause: str                     # значение BaseDeviceDriver.pause_action (drivers/base.py:118-156 [О])
    stop_levels: tuple[str, ...] = ()
    park: bool = False             # основная остановка «домой» есть

class DeviceDescription(SchemaBase):
    model_config = STRICT
    identity: Identity
    owner: Literal["device_hub", "camera_device"]   # кто исполняет описание
    link: LinkSpec
    settings: SettingsSpec
    operations: tuple[Operation, ...]
    status_schema: str = ""        # схема блока состояния; в 1.0 пусто (одной схемы блока нет)
    conditions: tuple[ConditionSpec, ...] = ()
    safe_state: SafeStateSpec
```

- Описание — атрибут класса драйвера (`DESCRIPTION`), данные, а не конфиг рецепта. Рецепт несёт **значения** настроек.
- Команды хаба (`<prefix>_<op>`) по-прежнему строит `command_table`; `Operation` — это `OpSpec` (`spi.py:45-61` [Ф]) плюс
  `args`, `run_locked`, `operator`, `wire`. Контракт-тест: таблица из описаний = нынешние 77 команд.
- Кнопок в описании нет: действия лечения — таблица `conditions.<code>` в PM (вердикт 08 §2).

## 2. Робот Delta v2 (`robot_main`)

Источники [Ф]: рецепт `recipes/hikvision_letter_robot.yaml` (раздел `devices`); драйвер `robot_driver_v2/driver.py:162-240`;
клиент `robot_comm/core/client_v2.py:168-200`; каталог `spi.py:182-262`; провод `robot_comm/protocols/delta_v2.yaml:532-546`.

```yaml
identity: {kind: robot, protocol: delta_v2, vendor: Delta, model: "", contract_version: 1}
owner: device_hub
link:
  transports: [tcp]
  states: {disconnected: down, connecting: connecting, connected: up, lost: lost, exhausted: failed}  # имена слева — эскиз
  connect_powers_on: by_setting        # on_connect.servo, умолчание — выключить (driver.py:271-281)
settings:
  schemas: [DeviceHubSettingsV1, RobotV2SettingsV1, ClientV2ConfigV1]
  device_resident: RobotV2ParamsV1     # robot_params + config_epoch; param_set / param_apply с base_rev (params.py:43-45 [О])
operations:                            # 20 операций; показаны те, что идут в кнопки и в СТОП
  - {name: servo, args: RobotServoArgsV1, operator: true, wire: SERVO}        # SERVO: argc 1, u16 (delta_v2.yaml:541)
  - {name: stop, args: RobotStopArgsV1, immediate: true, needs_link: false}   # level SOFT|HARD|HALT
  - {name: park, args: RobotParkArgsV1, immediate: true, operator: true}      # многошаговая: ParkMachine, код
  - {name: enqueue_job, args: RobotJobArgsV1}                                 # очередь заданий, код
  - {name: program_abort, immediate: true}
  - {name: jog_hold, args: RobotJogHoldArgsV1, immediate: true}               # «мёртвая рука», код
  # ещё 14: jog_release, jog_step, do_set, point_capture, param_set, param_apply, program_run,
  #         draw_polyline, calib_belt, exchange_log_get/set, get_telemetry, return_job, abort
status_schema: ""                      # devices.state.<id>.{conn,status,stats,last_error,io_peek,park,program}
conditions:
  - {code: servo.off,     severity: failure, running: failure, text: "{subject}: серво выключено"}  # рецепт букв: running out_of_spec явно
  - {code: servo.locked,  severity: failure, text: "{subject}: серво заблокировано"}
  - {code: link.down,     severity: failure, text: "{subject}: не подключено"}
  - {code: link.stale,    severity: failure, text: "{subject}: нет обновления связи"}
safe_state: {pause: "<pause_action драйвера>", stop_levels: [SOFT, HARD, HALT], park: true}
```

Значения настроек из рецепта букв, разложенные по схемам [Ф]:

| Ключ рецепта | Кто читает | Схема | Вывод |
|---|---|---|---|
| `max_reconnect_attempts: 0` | `drivers/base.py:111` | `DeviceHubSettingsV1` | ложится |
| `poll_interval_s`, `conn_stale_s`, `tick_fails_limit` (нет в рецепте) | `plugin.py:805-819` | `DeviceHubSettingsV1` | ложится |
| `servo_off_running`, `servo_off_on_stop`, `on_connect`, `park_timeout_s`, `job_queue_maxlen`, `pick_lead_mm`, `draw_*` (7), `exchange_log` | `plugin.py:481`; `driver.py:192-237`; `ops.py:232`; `programs.py:223-229` | `RobotV2SettingsV1` | ложится; `on_connect.do` и `exchange_log` — вложенные словари, формы `ParamsForm` для них нет (06 §3a) |
| `res_timeout_s`, `done_timeout_s`, `longest_gap_s`, `round_step`, … | `ClientV2Config.from_dict` (`client_v2.py:168-200`, уже `extra="forbid"`, `frozen`) | `ClientV2ConfigV1` | ложится: это уже Pydantic-модель |
| **`word_order`, `feed_poll_s`, `telemetry_interval_s`** | **только драйвер v1** (`robot_driver.py:98-99, 995`) | — | **не ложится:** у робота v2 это мёртвые ключи. С `extra="forbid"` и решением «неизвестный ключ → прибор не подключается» (08 §6 п. 4) робот рецепта букв **не подключится**. Нужна миграция рецепта в той же задаче |

**Что ложится:** личность, транспорт, настройки (три класса по владельцу), флаги операций, коды условий, признаки
безопасного состояния.
**Что не ложится:** параметры, живущие в контроллере (`robot_params`, ревизия `base_rev`, применение `param_apply` класса
reinit) — это отдельная модель «параметры прибора», как узлы камеры. В описании — только ссылка `device_resident`.
**Что остаётся кодом:** park, задания и возвраты, рисование, калибровка ленты, jog с «мёртвой рукой», защёлка стопа,
отложенное «серво ВЫКЛ», журнал обмена. Признак `wire` годится только операциям 1:1 с опкодом (servo, do_set, stop).

## 3. ПЧ INVT GD20 через мост робота (`vfd_belt`)

Источники [Ф]: тот же рецепт; `drivers/vfd_driver.py:60-80, 366-392`; `vfd_comm/core/config.py:10-40`; `transports.py:95-137`;
каталог `spi.py:457-465`.

```yaml
identity: {kind: vfd, protocol: gd20_bridge, vendor: INVT, model: GD20, contract_version: 1}
owner: device_hub
link:
  transports: [bridge, tcp, rtu]
  carrier_kinds: [robot]               # transports.py:121-126: мостом может быть только robot
  states: {carrier_down: down, connected: up, bridge_stale: lost}   # эскиз; своей связи нет, она у носителя
  connect_powers_on: never
settings:
  schemas: [DeviceHubSettingsV1, VfdSettingsV1]
  device_resident: ""                  # регистры по карте gd20 (RegisterMeta: label, unit, min, max) — device_read/write
operations:
  - {name: run, args: VfdRunArgsV1, operator: true, run_locked: false}   # freq_hz ≤ freq_max_hz — граница из настроек
  - {name: set_freq, args: VfdFreqArgsV1, operator: true}
  - {name: stop, immediate: true, operator: true}
  - {name: reset_fault, operator: true}
  - {name: get_status}
conditions:
  - {code: link.stale, severity: failure, text: "{subject}: мост ПЧ молчит"}   # stale_polls_limit
  - {code: vfd.fault,  severity: failure, text: "{subject}: авария ПЧ"}         # эскиз: код аварии GD20 не сверял
safe_state: {pause: "<pause_action ПЧ: стоп ленты>", stop_levels: [], park: false}
```

| Ключ рецепта | Кто читает | Вывод |
|---|---|---|
| `freq_max_hz`, `default_freq_hz`, `stale_polls_limit` | `VfdConfig.from_dict` — `dataclass`, **лишние ключи молча отбрасывает, границ нет** (`config.py:10-40`) | ложится после перевода `VfdConfig` в `SchemaBase` с `min/max`; `le_field` даст `default_freq_hz ≤ freq_max_hz` |
| `max_reconnect_attempts` | `drivers/base.py:111` | ложится |
| **`poll_interval_s: 0.5`** | **два читателя с разными умолчаниями:** период такта хаба (`plugin.py:805`, умолчание 0,5) и фоновый опрос ПЧ (`vfd_driver.py:73`, умолчание 0,0 — опрос выключен, чтобы не отнимать цикл Motion у робота) | **не ложится:** в одной схеме у поля одно значение. Развести на `tick_interval_s` (хаб) и `poll_interval_s` (ПЧ) или записать, что это одно и то же. Без решения схема закрепит двусмысленность |

**Что ложится:** личность, карта регистров, настройки, 5 операций, флаг `immediate` у стопа.
**Что не ложится:** связь. У ПЧ через мост нет своего подключения: состояние связи и замок транспорта — у носителя
(ADR-DH-002). Описанию нужен признак зависимости (`carrier_kinds`) и правило «носитель лёг → зависимые в degraded».
Граница `freq_hz` зависит от настройки `freq_max_hz`: `le_field` работает только внутри одной модели
(`schema_base.py:73-80`), а аргумент операции и настройка — разные модели. Это проверка кодом.
**Что остаётся кодом:** замок на время рисования (`_is_draw_locked` читает `mode`/`drawing` носителя через `getattr`,
`vfd_driver.py:366-375`), пропуск опроса при занятом роботе, память последней частоты.

## 4. Камера Hikvision (`camera_0`, сервис камер)

Источники [Ф]: `Services/hikvision_camera/plugin/registers.py`; `driver.py:65-80`; `Services/camera_device/registers_base.py`;
`interface.py:54-77, 222-313`; `params.py:75-121`; `commands.py`; `plugin_base.py:236-247, 471-502`.

```yaml
identity: {kind: camera, protocol: mvs, vendor: Hikvision, model: "<из DeviceInfo.model>", contract_version: 1}
owner: camera_device                   # исполняет ядро камер в своём процессе, не хаб
link:
  transports: [sdk]
  states: {idle: down, closed: down, opening: connecting, grabbing: up, stopping: up, lost: lost,
           busy: failed, not_found: failed, error: failed}   # registers_base.py:211
  connect_powers_on: never
settings:
  schemas: [HikvisionCameraRegistersV1]  # уже SchemaBase + FieldMeta: apply, enabled_if, ui_group (registers.py:16-110)
  device_resident: "BINDINGS"            # поле -> узел GenICam (driver.py:69-80); границы от прибора — ParamInfo
operations:                              # аргументы уже Pydantic (commands.py): TakeDeviceArgs, ReleaseDeviceArgs, ApplyParamsArgs
  - {name: take_device, args: TakeDeviceArgs, needs_link: false, operator: true}
  - {name: release_device, args: ReleaseDeviceArgs, needs_link: false, operator: true}
  - {name: apply_params, args: ApplyParamsArgs}
  - {name: describe_params}
  - {name: trigger_software, wire: TriggerSoftware}
  - {name: list_devices, needs_link: false}
conditions:                              # тексты-литералы readiness() (plugin_base.py:483-502)
  - {code: camera.opening,   severity: check_function, text: "камера открывается"}
  - {code: camera.lost,      severity: failure, text: "связь с камерой потеряна, переподключение"}
  - {code: camera.busy,      severity: failure, text: "камера занята"}          # лечение hik_release — в процессе devices
  - {code: camera.not_found, severity: failure, text: "камера не найдена"}
  - {code: camera.stopped,   severity: check_function, text: "камера не запущена"}
safe_state: {pause: "<пауза плагина; run_gated: false в рецепте букв>", stop_levels: [], park: false}
```

**Что ложится:** почти всё, и лучше, чем у хаба: настройки уже на `SchemaBase` с `apply`, привязки `Binding`, план записи
`build_plan` и `check_bindings` (`params.py:75-121`), типы аргументов команд.
**Что не ложится:**
- **исполнитель.** Описание исполняет ядро `camera_device` в процессе камеры, на потоке-владельце сеанса
  (`interface.py:224`). Хаб камерой не владеет (план камер, 02 §6.2). «Один исполнитель в хабе» для камеры неверно;
- **регистр смешивает трёх владельцев:** узлы прибора (`exposure_*`, `gain*`, `trigger_*`, `packet_*`), сеанс
  (`timeout_ms`, `watchdog_s`, `reconnect*`, `link_silence_s`), кадр для конвейера (`resolution_*`, `resize_mode`,
  `source_queue_frames` — слот SHM). Последние к прибору не относятся. Их место — вне описания прибора, рядом с потоком кадров;
- **`apply`**: `restart` у камеры значит «перезапуск процесса» (ADR-DS-011, `field_meta.py:105-109`). Прибору хаба нужно
  «пересоздать драйвер / переподключить». Набор `APPLY_MODES` закрыт — нужно решение: новый режим `reconnect` или
  толкование `restart` = «перезапуск владельца прибора»;
- **состояние** — регистр с `readonly`-полями (`device_state`, `frames`), адрес `processes.<p>.state.plugins.<name>`, а
  не `devices.state.<id>` (02 §4.3). Одной схемы блока нет.
**Что остаётся кодом:** сеанс (открытие, переподключение, сторож), выбор прибора по подсети (`select_device`), кадры,
дебайер и ресайз, «триггер без кадра».

## 5. Итог: держится ли «одно описание»

| Раздел | Робот v2 | ПЧ через мост | Камера | Держится? |
|---|---|---|---|---|
| Личность | да | да | да | **да** |
| Связь | да | только через носителя | свой словарь состояний | **да как форма**, нужен общий словарь и признак зависимости |
| Настройки | 3 класса + параметры контроллера | 2 класса; ключ с двумя смыслами | 1 класс, три владельца внутри | **да как ссылки на схемы**, нет как «одна плоская схема» |
| Операции | флаги да, поведение — код | да | да, типы уже есть | **да** |
| Состояние | схемы нет | схемы нет | регистр, другой адрес | **нет** в 1.0 |
| Условия | да | да | да | **да** |
| Безопасное состояние | флаги да | да | частично | **да** |
| Исполнитель | хаб | хаб | `camera_device` | **нет**: два исполнителя |

**Вывод.** Одна **форма** описания держится для всех трёх. «Одно описание + один исполнитель в хабе» в полном смысле не
держится: (1) у камеры свой исполнитель; (2) настройки одного прибора — 2–4 схемы по владельцу, плюс параметры, живущие в
самом приборе; (3) схемы блока состояния нет ни у кого; (4) многошаговое поведение (park, задания, рисование, замок ПЧ,
сеанс камеры) остаётся кодом драйвера — описание его только называет. Реальные рецепты сегодня **не пройдут** строгую
схему без миграции: мёртвые ключи v1 у робота v2, двусмысленный `poll_interval_s` у ПЧ.

## 6. Пробелы `data_schema` для описаний

| Пробел | Где | Цена (оценка) |
|---|---|---|
| `extra` по умолчанию теряет ключ | `schema_base.py:56-60` | XS: `extra="forbid"` в каждой новой схеме; базу не трогать |
| нет режима `apply` «переподключить» | `field_meta.py:105-109` (`APPLY_MODES`) | XS + ADR-DS: решение владельца framework |
| нет формы для вложенных моделей | `ParamsForm` (06 §3a) | S, если понадобится; пока держать настройки плоскими |
| граница аргумента из настройки другой модели | `le_field` только внутри модели (`schema_base.py:76-80`) | код драйвера; правило-данные — 2.0 |
| граница от прибора в момент работы | `ParamInfo` камеры (`interface.py:70-77`) | у камеры есть; у хаба — `device_describe` по карте регистров |

## 7. Что оставил открытым / ненадёжно

- Схему не запускал: `frozen` вместе с `validate_assignment` базы, `dict[str, LinkState]` в `model_dump()` — проверить.
- Имена состояний связи слева в `states` — эскиз: словарь `conn` хаба и r2 (`down|connecting|up|lost|reconnecting|failed|closing`)
  не сверял; выбрать до 4.4.
- `pause_action` робота и ПЧ, коды аварии GD20, полный список 20 операций робота с аргументами — не выписывал.
- Что `word_order`/`feed_poll_s`/`telemetry_interval_s` не читает v2 — по `git grep` в `Services/device_hub` и
  `Plugins/hub`; другие читатели `entry.params` вне этих путей не искал.
- Имена моделей аргументов (`RobotServoArgsV1` и др.) — предложение; их нет в коде.
