# Синтез: условия, действия оператора и хаб приборов

> **Где расходится с вердиктом Fable 30.11 (`08-fable-verdict.md`), верен вердикт.**

- **Дата:** 2026-11-30. **Дерево:** `servo-215` (`b7969ad01`); журнал — `.claude/worktrees/journal` (`0769b2914`).
- **Режим:** только чтение, без запусков.
- **Пометки:** **[Ф]** — сверил сам в `файл:строка`; **[Отч NN]** — из отчёта NN, сам не сверял; **[П]** — предложение; **[О]** — оценка.

## 0. Коротко

1. **[Ф]** Путь «причина → шапка» уже общий и на framework: `readiness()` → оркестратор → heartbeat → PM → `system.run.reasons`.
   Он теряет всё, кроме `severity` и `reason` (`plugin_orchestrator.py:609-619, 631-634`).
2. **[П]** Новой шины не строить. Причину готовности расширить до **условия**: `code`, `subject` и `actions` (0–3 кнопки).
   У действия есть `target` — имя процесса. Политика по коду — в рецепте, под существующим ключом узла `readiness`.
3. **[Ф] Спорю с 01:** «действие только в своём процессе» закрывает 1 случай из 5 (§1).
4. **[Ф]** Из стандартов уже есть ConditionRefresh, StopReason (`last_fault`), AckDateTime. Не нужно сейчас: квитирование
   условий, shelving, приоритеты, правила «условие → авто-команда», права на бэкенде, журнал условий (§2).
5. **[П]** Все контракты — схемы `data_schema` (`SchemaBase`, `extra="forbid"`), через границу — `model_dump()` (§3a).
6. **[П]** Хаб уже на framework; `service_module` ему не основа (согласен с 02). Слово «серво» уходит из хаба в драйвер.
7. **Конфликт:** вердикт CTO 11-26 («нет нового механизма framework в 1.0», «таблица журнала в хабе») против просьбы владельца и
   утверждённого плана журнала (отдельный сервис). Нужно слово Fable (§9).

## 1. Что сверил сам и где спорю

| Утверждение | Откуда | Проверка | Вывод |
|---|---|---|---|
| Оркестратор срезает лишние ключи | 01 | `plugin_orchestrator.py:609-619` — только `severity`, `reason`; `:634` — 4 ключа | верно |
| PM пропускает лишние ключи | 01 | `run_state.py:89-97` — `dict(r)`; `health/schema.py:140` «лишние не запрещены» | верно; комментарий `schema.py:117` говорит «лишних нет» — спорит |
| Подпись push | 01 | `process_heartbeat.py:76-94` — `frozenset` кортежей | **новое:** `args` (dict) не хешируется → `TypeError`; в подпись — строка |
| Действие — своего процесса | 01 §4А | таблица ниже | **не согласен** |
| «Хаб владеет таблицей condition и не управляет приводами» | 04, правило 7 | условия сводит PM; хаб и есть владелец приборов | **не берём** |
| Уровни OK/WARN/ERROR/STALE | 04, правило 9 | NE 107 принят (`schema.py:126`) | **не берём** |
| «Ветки нужны» | 05 §1.2 | квитирования каждого условия нет | **не нужно** |
| Серво в драйвер — после 1.0 | 02 шаг 8 | 2.15b по спеке узнаёт причину по тексту (`tasks/2.15.md:52-55`) | **не согласен**: до 1.0 |

**Правило «только свой процесс» на описи:**

| Условие | Где | Лечение | Свой? |
|---|---|---|---|
| серво выключено | `devices` (`plugin.py:443-465`) [Ф] | `robot_servo` в `devices` | да |
| процесс не жив / перезапускается | PM про процесс X (`run_state.py:87-90`) [Ф] | `process.restart` в PM (`process_manager_process.py:1699, 1725`) [Ф] | нет |
| камера «занята» | процесс камеры [Отч 03] | `hik_release` в `devices`; так делает `camera_service/plugin.py:238-266` [Ф] | нет |
| задание отказано «включите серво» (C-104) | `robot_io` [Отч 03] | `robot_servo` в `devices` | нет |
| «нет диска» | `presence_watch` [Отч 03] | лента `vfd_run` в `devices` (спорно) | нет |

Значит, нужен `target` (требование A).

## 2. Дизайн на всём диапазоне

| Род | Сейчас | Предлагаю | Когда |
|---|---|---|---|
| Индикация | лист state + `ControlSpec monitor` (`controls.py:65-70`) [Ф] | так и оставить; индикация — **не** условие | есть |
| Предупреждение | `out_of_spec`, `maintenance` не блокируют (`schema.py:126-128`) | + `code`, `subject`, `actions` | до 1.0 |
| Блокирующая причина | START → `not_ready` с причинами | + кнопки | до 1.0 |
| Авария | блокирующая в `running` → `fault`; `last_fault` липкий | без изменений; `code` приедет в копии dict | есть |
| Подсказка с выбором | текст «— нажмите «Серво ВКЛ»» | `actions` ≤ 3. Без `DialogState`/`Respond`: условие уходит само, когда беда устранена | до 1.0 |
| Авто-действие | `on_run_start` драйвера по ключу рецепта (2.15d) | у владельца прибора. **Правил «условие → команда» не делать**: пуск и движение — только явной командой (принцип IEC 60204-1; клаузулы не проверены, 04 §5) | — |
| Квитирование и снятие | `system.run.ack`; `last_fault.acknowledged_at` (`process_manager_process.py:1137-1138`) [Ф] | хватает. Квитирование условий — нет (`standards.md` §9.5) | — |
| Поздний GUI | затравка `system.run.status` (`run_control.py:340-352`) + повтор подписки (`state_proxy.py:423`) [Ф] | `actions` едут в том же листе | есть |
| Первая причина останова | `last_fault` = причины такта входа в `fault`, липко (`process_manager_process.py:1145-1153`) [Ф] | с `code` это ID PackML; отдельной «первой» не надо | есть |
| Источник замолчал | PM «нет отчёта о готовности» (`run_state.py:91-94`), хаб «нет обновления связи» (`plugin.py:417-421`) [Ф] | + коды `liveness.stale`, `link.stale` | до 1.0 |
| Права | на бэкенде нет [Отч 01]; в GUI `AccessContext` | 1.0: кнопка — только на команду с меткой `metadata.operator_action`; уровень проверяет GUI. Бэкенд — фаза 3 журнала | после 1.0 |
| `run_locked_commands` | обёртка обработчика, ответ `error: running` (`plugins/base.py:1835-1846`) [Ф] | свой процесс — пометка `locked` у действия; чужой — цель откажет, шапка покажет отказ | до 1.0 |

## 3. Контракт условия [П]

Причина готовности с тремя необязательными ключами; старые 4 не меняются. Через границу — только `dict` встроенных типов.

```python
{
    "node": "devices.device_hub",          # ставит оркестратор
    "source": "readiness",                 # ставит оркестратор
    "severity": "failure",                 # NE 107, после политики узла
    "reason": "robot_main: серво выключено",  # текст человеку, ≤ 200
    "code": "servo.off",                   # НОВОЕ: стабильный ключ, [a-z0-9_.], ≤ 64
    "subject": "robot_main",               # НОВОЕ: про что, ≤ 64; = subject журнала
    "actions": [                           # НОВОЕ: 0..3, порядок = порядок кнопок
        {"label": "Серво ВКЛ", "target": "devices", "command": "robot_servo",
         "args": {"device_id": "robot_main", "on": True}},
    ],
}
```

- `target` — **имя процесса**, не канал Router. Нет ключа — процесс из `node`.
- `args` — только `str`/`int`/`float`/`bool`/`None`, глубина 1, ≤ 8 ключей. Иначе действие снимается, лог раз на серию.
- Форма — схема `Condition` на `data_schema` (§3a) для ребёнка и PM; `readiness_reason_is_valid` — обёртка над ней (FREEZE).
- Ссылка: свой процесс — оркестратор по `command_manager` (команда есть, метка есть, запертая ли). Чужой — GUI по каталогу
  (`CommandValidator.validate_action_command` [Отч 01]) до показа кнопки; при исполнении — `CommandManager` цели
  (неизвестная → отказ, журнал `command_unknown`).
- Кнопка шлёт обычную команду путём пульта (`on_action_command` [Отч 01]). Нового канала исполнения нет.
- Подпись push: `(node, severity, reason, code, command-ы)`; `args` — отсортированной строкой.

Рецепт — ключ узла `readiness` (сегодня `{hold_s, severity}`), новый подключ `codes`:

```yaml
- process_name: devices
  plugins:
    - plugin_name: device_hub
      config:
        readiness:
          codes:
            servo.off:
              running: out_of_spec          # степень в RUNNING; до пуска — степень источника
              text: "{subject}: серво выключено"
              actions:
                - {label: "Серво ВКЛ", command: robot_servo, args: {device_id: "{subject}", on: true}}
- process_name: cam_main                    # имена процесса и команды — пример, не сверены
  plugins:
    - plugin_name: camera_device
      config:
        readiness:
          codes:
            camera.busy:
              actions:
                - {label: "Освободить камеру", target: devices, command: hik_release, args: {}}
```

- `actions: []` выключает кнопки кода. Нет записи кода — действует то, что дал источник (драйвер знает свои команды).
- Подстановка — только `{subject}` в строках.
- `running:` заменяет `devices[].params.servo_off_running` (2.15a2; ветка не влита — без псевдонима). Правило «до пуска блокирует,
  в работе — по настройке» становится общим. **Проверить:** видит ли оркестратор «идёт `pause()`» так же, как хаб `_pausing`
  (`plugin.py:461`). Если нет — степень остаётся в драйвере, в рецепте только `text` и `actions`.

## 3a. Схемы на `data_schema` (требование владельца 11-30)

Что есть [Ф]: `SchemaBase` = Pydantic v2 + `SchemaMixin`, `validate_assignment`, `populate_by_name`; **`extra` не задан — неизвестный
ключ молча отбрасывается** (`schema_base.py:37, 56-60`). `FieldMeta`: `min/max` (проверяет валидатор базы), `access_level`, `apply`
live/restart/config (`field_meta.py:109, 313`), `enabled_if`. `SchemaRegistry.register(name, class)` (`schema_registry.py:66`).
`refusal_text(exc)` — текст отказа (`schema_mixin.py:354`). Граница — `model_dump()` / `model_validate()`; общих `to_dict/from_dict`
у `SchemaBase` нет. `VersionManager` — история документа, не миграция схем (`version_manager.py:60-286`). **`build_form_for_schema`
нет** (только комментарии `field_meta.py:197, 201, 267`); форма из схемы есть — `ParamsForm`
(`frontend_module/widgets/entity_editor/params_form.py:1-10, 63, 107`): плоские `bool/int/float/Literal/str`, вложенное — «неподдерживаемый
тип». Журнал уже на схеме: `EnvelopeV1(SchemaBase)` (`Services/journal/interfaces.py:30`, ветка журнала).

Пример [П, не запускал]:

```python
from typing import Literal
from pydantic import ConfigDict, Field
from multiprocess_framework.modules.data_schema_module import SchemaBase

Severity = Literal["failure", "check_function", "out_of_spec", "maintenance"]
Scalar = str | int | float | bool | None

class OperatorAction(SchemaBase):
    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str = Field(min_length=1, max_length=40)
    target: str = Field("", pattern=r"^[a-z0-9_]*$", max_length=64)  # процесс; "" — свой
    command: str = Field(pattern=r"^[a-z0-9_.]{1,64}$")
    args: dict[str, Scalar] = Field(default_factory=dict, max_length=8)

class Condition(SchemaBase):
    model_config = ConfigDict(extra="forbid", frozen=True)
    node: str
    source: str = "readiness"
    severity: Severity
    reason: str = Field(max_length=200)
    code: str = Field("", pattern=r"^[a-z0-9_.]{0,64}$")
    subject: str = Field("", max_length=64)
    actions: list[OperatorAction] = Field(default_factory=list, max_length=3)

class CodePolicy(SchemaBase):  # рецепт: readiness.codes.<code>
    model_config = ConfigDict(extra="forbid")
    running: Severity | None = None
    text: str | None = Field(None, max_length=200)
    actions: list[OperatorAction] | None = None  # [] — выключить кнопки
```

| Контракт | Схема | Где проверяется | Негодное или неизвестное | Закрывает? |
|---|---|---|---|---|
| Условие | `Condition` | оркестратор и монитор PM | условие → `failure` «неверная форма» (как сейчас); только действие → действие снято, условие осталось | да |
| Действие, `args` | `OperatorAction`; `args` — по схеме команды, если есть | оркестратор (свой), каталог GUI, допуск цели | кнопки нет; при исполнении — отказ `args_invalid` в журнал | да |
| Политика узла (`hold_s`, `severity`, `codes`) | `ReadinessPolicy` + `CodePolicy` | разбор раз на плагин (`plugin_orchestrator.py:587-597`) | `failure` `source: config` + `refusal_text` (правило 2.9) | да |
| `devices[].params` по виду | `RobotV2Params`, `VfdParams`… в `SchemaRegistry` по `kind`/`protocol`; `FieldMeta.apply` | реестр хаба: старт и `device_sync_set` | прибор не подключается, причина `<id>: params негодны: …` | да; **меняет** правило «ключ подстройки → WARNING» (`plugin_orchestrator.py:640-642`) |
| C-136 | — | `params_rev` = хеш `model_dump()` | `apply: live` — применить; `restart` — пересоздать драйвер | — |
| Команды хаба | модель аргументов у `OpSpec` вместо имён | один допуск | `refuse`, `reason_code: args_invalid` | да |
| Запись журнала | `EnvelopeV1` | библиотека журнала | `contract-v1.md` | не наш выбор |

Пробелы `data_schema` и цена закрытия [О]:
- `extra` не задан (`schema_base.py:56-60`) — `extra="forbid"` в новых схемах; базу не менять (134 файла-пользователя по атласу). XS.
- формы для вложенных моделей нет (`params_form.py:1-10`) — параметры по виду держать плоскими. S, если понадобится.
- миграции версий нет — ключи только добавлять необязательными. 0 сейчас.
- схемы аргументов команд плагинов нет в карточке (`builtin_commands.py:4143-4160` [Отч 01]) — хук плагина + типы в `OpSpec`. M.
- встроенные типы на границе: подкласс `str` пиклится ссылкой (`plugin_orchestrator.py:603-607`); сохраняет ли `model_dump()` `StrEnum` —
  не проверено. XS + тест.
- цена на снимке 2 Гц × ≤ 32 причины — замер; жду десятки мкс [О].

## 4. Журнал: как ложатся условия и действия

Что журнал **уже** запишет (план `plans/2026-11-27_journal-unified-service`, не влит) [Ф по документам]:
- отказ любой команды **до** обработчика — `command_refusal` (Д17, `design.md:448-468`); неизвестная — `command_unknown` (1.3f, 1.5k);
- фаза 4: хаб пишет `device_command` — `admit`, `outcome` с `ref_seq`, `refuse` с `reason_code` (4.1); `robot_io` даёт `origin`,
  `author`, `job_id` (4.2); события `link` (4.4).
- Значит, «Серво ВКЛ» из шапки даст `admit` + `outcome` с `origin: gui`. Записи «нажата кнопка» не нужно.

Что обязаны соблюдать условие и действие [П]:
- **один словарь кодов**: `code` условия = `reason_code` отказа = `reason_code` журнала; один файл;
- `subject` условия = `subject` журнала (id прибора);
- действие — обычная команда; в `args` — `origin` (позже `author`), как в 4.2.

Чего в 1.0 нет ни у нас, ни в плане журнала [Ф]:
- журнала `system.run.*`: появление, снятие, квитирование условий не хранятся (Д13 `design.md:380`; Out of scope: 2.0). Есть только
  `last_fault` в памяти PM;
- действий людей: журнал `user_action` объявлен, пишет его 5.5 — после 1.0 (страница v35, «Как будет в конце 1.0»);
- отказов **внутри** обработчика у не-хаба (`run_locked_commands`) — только при `observe: full`.

Порядок с работой по хабу [П]. 4.1 правит `_kind_call`/`_driver_call` хаба; 4.4 — `link` в хабе; 4.2 — `robot_io`. Тот же
`Plugins/hub/device_hub/plugin.py` правят 2.15 и вынос серво. Один писатель на файл:
1. словарь кодов — до 4.1 и до контракта;
2. 2.15c и 2.15f доводятся и вливаются;
3. контракт во framework (хаб не трогает) — параллельно с 4.1 + 4.4 у полосы журнала;
4. вынос серво в драйвер и кнопки (2.15b) — после 4.1;
5. 4.2.

**Страница и план журнала расходятся** [Ф]:
- счёт: план — «сделано 19, осталось 19» (бюджет `plan.md`), страница v35 — «принято 23 из 38». План отстаёт, правка через `amend`;
- фаза 4: план — «заблокирована полосой Р2», 4.1 «после веток Р2 в `main`»; страница — «когда откроется полоса «серво»». R2-S1 уже в
  `main` (`33793d801`). Реальный блок — файлы хаба не освобождены (handoff паузы 11-29). Посылка плана устарела.

## 5. Хаб приборов

**Назначение [П]:** headless-сервис framework, единственный владелец связи и жизни командных приборов (робот, ПЧ, Modbus, позже ПЛК).
Он принимает их команды через **один допуск** и пишет в **сервис журнала**; публикует состояние **одной схемой**; отдаёт **условия**
приборов (их формулирует драйвер); переводит приборы в безопасное состояние по run-state. Хаб — **не** сводка условий (это PM) и
**не** журнал.

Атлас (`python -m scripts.atlas card …`) [Ф]: у хаба публичного API 0; ядро снаружи импортирует только плагин. Открыты задачи
`system-run-state` (7), `robot-protocol-v2` (13) и **`device-tree-recipe` B2, E1, V1** — отчёты их не видели. B2
(`plans/device-tree-recipe.md:245`, R-10): `device_sync_set` поднимает мост раньше носителя — тот же `device_sync_set`, что у C-136.
`service_module`, `command_module` — нового нет; `control_panel` читают только 2 файла GUI; карточки `process_module/health` нет.

| Часть | Сейчас | После |
|---|---|---|
| Причины приборов | хаб знает серво (`plugin.py:443-501`) [Ф] | метод Protocol драйвера `conditions()`; хаб пересылает |
| Допуск | `_kind_call`/`_driver_call` на потоке приёма [Отч 02] | один допуск + журнал 4.1; I/O с потока приёма — после замера |
| Смена рецепта | `device_sync_set` шлёт GUI; C-136; B2 | шлёт оркестратор; `params_rev`; носитель раньше моста |
| Предметное, состояние | `robot_data`, `park_all`, `hik_*` [Отч 02]; два адреса блоков | после 1.0: в драйвер; `hik_*` заморозить; одна схема блока |

## 6. Стандарты: что берём

| Элемент | Что у нас (`файл:строка`) | Вывод | Почему |
|---|---|---|---|
| OPC UA ConditionId | кода нет, 2.15 по тексту (`tasks/2.15.md:52-55`) | **дополняет**: `code` + `subject` | текст меняется |
| OPC UA Severity 1–1000 | NE 107 (`schema.py:126`) | не берём | шкала принята |
| OPC UA Active / Retain | `reasons` = только активные (`run_state.py:95`) | уже есть | — |
| OPC UA Acknowledge | `system.run.ack`, `acknowledged_at` (PM `:1137-1138`) | есть для системы; для условий — не берём | §9.5 |
| OPC UA Confirmed, ветки, Shelving | нет | не берём | нет квитирования условий, нет потока аварий |
| OPC UA Dialog | текст «нажмите …» | **дополняет**: `actions` ≤ 3 | без `Respond` |
| OPC UA ConditionRefresh | `run_control.py:340-352` | уже есть | — |
| OPC UA UserExecutable | права только в GUI | **дополняет**: метка `operator_action`; пользователь — фаза 3 журнала | — |
| OPC UA сервер, Part 100 | нет; `devices.state.<id>.*` | **шлюз в 2.0**: `system.run.*` → PackML Status, условия → A&C | пути state уже под OPC UA |
| PackML состояния, команды | `run_state.py:35-45`; `system.run.start/stop/ack` | уже есть | принято 10-27 |
| PackML Alarm[]/Warning[] | `reasons`, `last_fault` | **дополняет**: `code` = ID, `reason` = Message, `severity` = Category | время даст журнал |
| PackML StopReason | `last_fault` (PM `:1145-1153`) | почти есть | набор такта, не одна |
| PackML Warning не стопорит; Aborted → Clear | `schema.py:128`; `fault` → `ack` | уже есть | — |
| PackML Held, UnitMode, Blocked/Starved, MaterialInterlock, счётчики | нет | не берём | исключено run-state `plan.md:39-42`; одна линия |
| PackML AlarmHistory | нет | **заменяет** сервис журнала | история — там |
| ROS 2 DiagnosticStatus | причина | идея `code`/`subject`; уровни не берём | — |
| ROS 2 STALE агрегатора | PM по `at` | уже есть | тот же принцип |
| ROS 2 aggregator по конфигу | группы журнала (1.8) | позже: группы условий по `subject` | 2.0 |
| ROS 2 worst-of, срочное ухудшение, lifecycle | `evaluate` + push 2.15f; хуки плагина | уже есть | — |
| ros2_control init / configure / activate | связь, серво, `on_run_start` | **дополняет**: словарь способностей драйвера (связь, питание, работа) | И2 |
| ros2_control controller_manager | хаб, `pause_all` параллельно | дополняет: хаб — владелец жизни приборов | совпадает с 02 |
| rclpy, DDS | Router + Dict at Boundary | не берём; ROS 2 — драйвер-мост в 2.0+ | лишний слой |

**Что может заменить:** внутри — ничего (Router и state_store легче DDS и OPC UA). Снаружи: OPC UA — шлюз SCADA; ROS 2 — драйвер в хабе.

## 7. Варианты

| | **А+ (рекомендую)** | Б: плоскость сигналов | В: действия у команд |
|---|---|---|---|
| Суть | условие с `actions` и `target`; политика по коду; схемы `data_schema` | листья `signals.*` + привязки рецепта | `metadata.operator_action`; рецепт: код → команда |
| Слои | 0 новых | +1 рядом с готовностью | 0, но две точки правды |
| Риск | тесты «ровно 4 ключа» | вечные листья; state_store — optional | рассинхрон рецепта и метаданных |

Отвергнуто ещё: «А-минимум» из 01 — 1 из 5 случаев; таблица условий с квитированием каждого — лишний слой. Из В берём метку.

## 8. Шаги [П, размеры О: XS < 30 строк, S < 150, M < 500, L > 500, без тестов]

**До 1.0**

| # | Шаг | Размер | Кто |
|---|---|---|---|
| 1 | Словарь кодов: условия, отказы, `reason_code` журнала — один файл | XS | лид + журнал |
| 2 | Framework: схемы `Condition`, `OperatorAction`, `ReadinessPolicy` (§3a), разбор в оркестраторе, подпись push, тесты «4 ключа» | M | Ф или «серво» |
| 3 | Метка `operator_action` у команд из действий | XS | владельцы команд |
| 4 | Хаб: условия из драйвера (Protocol), без `TEXT_SERVO_*` и `getattr` | S–M | «серво», после 4.1 |
| 5 | 2.15b: кнопки по `actions`, путь пульта, `locked` гасит | S–M | «серво» |
| 6 | `device_sync_set` из оркестратора + C-136 (`params` по виду схемой, `params_rev`) + B2 — одна задача | M | «серво» или Р2 |
| 7 | Журнал 4.1, 4.4, затем 4.2 | M (~1,14M токенов, план журнала) | журнал |
| 8 | Замер: мёртвый сокет + СТОП соседа; если ждёт — I/O с потока приёма | S + замер | Р2 |

**После 1.0:** действия у причин PM (`process.restart`); журнал условий (PM пишет появление, снятие, квитирование) по Д13; права на
бэкенде (фаза 3 журнала); схема `params` по виду (И5); вынос `robot_data`/`park_all`; карточка хаба; схема действия пульта во framework.

**2.0:** `DeviceOwner` на прибор (L); виды из конфига (M); одна схема блока камер и хаба (M); шлюз OPC UA (L); квитирование и shelving
условий — если появится поток аварий (M); мост ROS 2 (L).

## 9. Конфликты

| Что | Сторона 1 | Сторона 2 | Предложение |
|---|---|---|---|
| Механизм framework в 1.0 | CTO 11-26 (r2 `:11, 139, 264` [Отч 02]): контракт приборов в `Services/device_hub`, правок framework нет | владелец: универсально, на framework | А+ — не модуль и не контракт приборов, а 3 ключа существующего контракта готовности. Нужно слово Fable |
| Таблица журнала | r2 `:13, 174`: в хабе | план журнала 11-27: отдельный сервис, класс в хабе отвергнут (`design.md:29`) | в сервисе журнала, курсор через его API |
| `servo_off_running` | 2.15a2 | политика по коду | заменить до слияния 2.15 |

## 10. Решения владельца

1. Универсальные условия (А+) до 1.0? Цена [О]: 2–3 задачи сверх 2.15 и переделка части 2.15a2.
2. Действие может вести в другой процесс (`target`)? Совет: да.
3. До 3 кнопок у условия? Совет: да.
4. `servo_off_running` → `readiness.codes.servo.off.running`? Совет: да.
5. Журнал условий — после 1.0 (план журнала: 2.0)? Совет: после 1.0; в 1.0 — `last_fault`.
6. Права на бэкенде — после 1.0, в 1.0 — метка команды и уровень GUI? Совет: да.
7. Хаб освобождается под 4.1 + 4.4 до выноса серво? Совет: да.
8. «Домой» в «Работает» (handoff 11-29): предупреждение `robot.motion_blocked` с кнопкой «Серво ВКЛ» — вариант (а). Совет: да.
9. Неизвестный или негодный ключ `params` прибора — прибор не подключается (закрывает), вместо «WARNING и умолчание»? Совет: да.

## 11. Что оставил открытым / ненадёжно

- Ничего не запускал. «Новые ключи доходят до шапки» — по чтению; нужен лёгкий тест с `code`.
- Пример схем не запускал: `max_length` у `dict`, `frozen` вместе с `validate_assignment` базы, `StrEnum` в `model_dump()` — проверить.
- Учитывает ли `ParamsForm` `enabled_if` и `apply` — не смотрел дальше строки 107.
- Применит ли оркестратор `running:` так же точно, как хаб (`_pausing`), — не проверено.
- Камера «занята», «нет диска», отказ `robot_io`, `CommandValidator`, `on_action_command` — из отчётов 01 и 03.
- «Отказ `run_locked_commands` не попадёт в журнал» — по чтению `design.md:452-455`, `base.py:1835-1846`.
- Вердикт CTO 11-26 — в пересказе 02. `review.html` журнала не читал; страница v35 — выдержки. Размеры — оценка.
