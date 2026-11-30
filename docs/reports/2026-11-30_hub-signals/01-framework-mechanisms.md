# Механизмы framework для универсального «сигнал → индикация → действие»

**Дата:** 2026-11-30 · **Дерево:** `.claude/worktrees/servo-215`, HEAD `b7969ad01` · **Режим:** только чтение.
**Источники:** код (Grep/Read по servo-215), атлас (`docs/atlas/INDEX.md`, `python -m scripts.atlas card`),
`docs/maps/framework-core.md`, README/DECISIONS модулей. qex проиндексирован 2026-11-29T15:51Z по основному дереву
(без этой ветки) и graphify — использованы как подсказка; каждое число и строка ниже сверены в servo-215.

Требование владельца: действие серво должно быть универсальным, надёжным, легко передаваться между сервисами
через механизмы framework, масштабироваться на много сигналов разного рода (от индикации до действия), всё —
на конфиге и в рецепте.

Пометки: **[факт]** — проверено в коде с `файл:строка`; **[предложение]** — моё, не проверено запуском.

---

## 1. Короткий итог

- **[факт]** Цепочка доставки причины уже общая и не знает про серво: `readiness()` плагина → оркестратор →
  снимок → heartbeat (внеочередной при смене, 2.15f) → монитор PM → `run_state.evaluate` → `system.run.reasons`
  и листья `system.run.*` в state_store → шапка GUI.
- **[факт]** Узкое место одно: оркестратор оставляет от причины ровно две строки плагина (`severity`, `reason`) и
  сам добавляет `node`, `source`. Любой лишний ключ (код, действие) срезается
  (`process_module/generic/plugin_orchestrator.py:600-634`). Дальше PM лишние ключи **пропускает**
  (`process_manager_module/process/run_state.py:97` — `dict(r)`), а схема их **разрешает**
  (`process_module/health/schema.py:140` — «лишние ключи не запрещены»).
- **[факт]** Декларативное «индикация + действие в рецепте» уже есть, но не в framework: `ControlSpec` пульта
  (`Services/control_panel/controls.py:34-76`): `source: monitor` (путь state_store) и `source: action`
  (`target_process`, `target_command`, `command_args`, `value_arg`). Кнопка «Серво ВКЛ» пульта рецепта
  сделана именно так (`multiprocess_prototype/recipes/letter_robot_sim.yaml:466`).
- **[факт]** Команды уже несут метаданные (`description`, `tags`, `args`, `executor`) и видны снаружи карточкой
  `introspect.capabilities` (`process_module/commands/builtin_commands.py:840-919`). Схема параметров в карточке —
  только у встроенных команд; у команд плагинов её нет.
- **[факт]** Проверки прав на стороне бэкенда у команд нет: ни `command_module`, ни `dispatch_module` не знают
  `access_level`/`permission` (поиск пуст). Права есть только в GUI (`frontend_module/managers/access_context.py`).
- **Рекомендация [предложение]:** вариант А — расширить причину готовности стабильным `code` и необязательной
  ссылкой на действие `action` = зарегистрированная команда того же процесса; проверку ссылки делает оркестратор;
  рецепт может переопределить действие ключом узла рядом с уже существующей политикой `readiness: {hold_s, severity}`.
  Чистая индикация (не причина) — через `ControlSpec monitor`, который уже есть. Подробности — §4.

---

## 2. Инвентарь: что есть и подходит ли

Колонка «Годится»: **берём** — переиспользовать как есть; **расширить** — нужна правка; **не то** — с причиной.

### 2.1 Готовность и health (process_module/health, оркестратор, heartbeat)

| Что | Где [факт] | Кто пользуется | Годится |
|---|---|---|---|
| Контракт причины: ключи `node, severity, reason, source`; шкала NE 107 `failure, check_function, out_of_spec, maintenance`; блокируют `failure`, `check_function`; текст ≤ 200; ≤ 32 причин | `health/schema.py:100-132` | плагины через хук, PM-монитор | **расширить**: добавить необязательные `code`, `action` в контракт |
| Проверка формы — одна функция для отправителя и получателя; лишние ключи разрешены | `health/schema.py:135-158`; монитор PM — `process_manager_module/monitor/process_monitor.py:19, 92` | ребёнок и PM | **берём**; добавить проверку формы `code`/`action` сюда же |
| Хук `readiness(ctx) -> list[dict]`: быстро, без IO и замков, не бросает | `process_module/plugins/base.py:1574-1597` | хаб, камеры и др. | **берём** |
| Оркестратор: `_canonical_items` берёт только `(severity, reason)`; `_reason` собирает ровно 4 ключа | `generic/plugin_orchestrator.py:600-622, 631-634` | все процессы с плагинами | **расширить** — это единственная точка, где теряются код и действие |
| Политика узла из рецепта `readiness: {hold_s, severity}` (удержание, переназначение степени) | `plugin_orchestrator.py:578-597`; ADR-PM-061 | рецепт → `ctx.config` | **берём как образец**: тот же ключ узла — место для переопределения действий |
| Причины конфига: негодный `run_locked_commands` → `failure`, `source: config` | `plugin_orchestrator.py:546-555`, `plugins/base.py:43-45` | все плагины | **берём** как образец «ошибка конфига = причина» |
| Подпись heartbeat для внеочередной отправки: `(paused, ready, {(node, severity, reason)})` | `heartbeat/process_heartbeat.py:76-94` | 2.15f | **расширить**: смена `code`/`action` без смены текста иначе ждёт регулярного такта |
| `HealthReporter` (`ctx.health`): здоровье процесса `ok / degraded / failed`, лист `processes.<name>.health` | `health/schema.py:37-53`, `health/state.py:619`, `plugins/base.py:211` | процессы | **не то**: это живучесть процесса, не сигнал оператору; смешивать — второй словарь степеней |

### 2.2 PM: сбор и машина работы (process_manager_module)

| Что | Где [факт] | Годится |
|---|---|---|
| `run_state.evaluate` — чистая функция; причины процесса копируются `dict(r)`, лишние ключи проходят | `process/run_state.py:97, 108-` | **берём** без правки |
| PM сам добавляет причины живучести (`процесс не жив`, `нет отчёта`, `перезапускается`) | `run_state.py:85-100` | **берём**; у них действия нет (или PM-команда `process.restart` — решать отдельно) |
| Команды `system.run.status/start/stop/ack`, класс R; отказ START несёт `reasons` | README `process_manager_module/README.md:522-538`; регистрация `process/process_manager_process.py:1729-1738` | **берём**: действие причины доезжает и в ответ отказа START |
| Листья `system.run.<ключ>` (8 ключей, в т.ч. `reasons`) — только изменившиеся | README `:575-580`; `run_state.py:237` | **берём** |
| `run_locked_commands` (ключ плагина): в `running` команда отказана `{"error": "running"}` | `plugins/base.py:1774-1849`; ADR-PM-062 (`process_module/DECISIONS.md:4449`) | **берём**; оркестратор может пометить действие «в работе недоступно», если команда в запертом списке |
| `process.relay` — доставить команду в цель через PM | README `:602` | **берём** для действий, где отправитель не знает живой адрес цели |
| `AlertRule` — правила алертов поверх событий супервизора, степени `critical/warning/info`, антидребезг; набор `DEFAULT_RULES` в коде | `process_manager_module/core/alert_rules.py:42-64, 90-` | **не то** для оператора: только события супервизора, правила в коде, свой словарь степеней |

### 2.3 Команды (command_module, plugins/base.py)

| Что | Где [факт] | Годится |
|---|---|---|
| `register_command(name, handler, metadata, tags, executor, key_from, targets)` | `command_module/core/command_manager.py:205-298` | **берём** |
| `get_commands`, `get_command_info`, `get_commands_by_tag`, `update_command_metadata/tags` | `command_module/interfaces.py:112-176` | **берём**: тег/метка «можно вешать на кнопку» — без новой сущности |
| Авторегистрация команд плагина из `commands = {имя: метод}`; хук `command_options` (белый список `executor, key_from, targets, metadata`) | `plugins/base.py:1761-1894` | **берём** |
| Хаб строит команды из `OpSpec` драйверов (`description`, `args_schema` — только имена, `executor`, `immediate`) | `Services/device_hub/spi.py:44-100`; `Plugins/hub/device_hub/plugin.py:338-371` | **расширить**: `args_schema` — подпись, не схема |
| Карточка процесса `introspect.capabilities`: команды `{name, description, tags, params_schema?}`, регистры, обработчики роутера | `process_module/commands/builtin_commands.py:840-919` | **берём** как каталог для проверки ссылок на действие |
| Схема параметров (`MessageContractRegistry`) наполняется только для встроенных команд | `builtin_commands.py:4143-4160`; `command_contracts.py:1-25, 370` | **расширить**: дать плагину регистрировать Pydantic-схему параметров своей команды |
| Права на команду на бэкенде | поиск `access_level\|permission` в `command_module`, `dispatch_module` — пусто | **пробел** (см. §3) |

### 2.4 Сообщения и роутер (message_module, router_module)

| Что | Где [факт] | Годится |
|---|---|---|
| `Message(SchemaBase)`, `MessageAdapter`; Dict at Boundary | атлас `INDEX.md:47-49`; карта `framework-core.md:58` | **берём** без правки |
| `MessageContractRegistry` + warn-middleware, `FW_CONTRACTS_STRICT=1` — отбрасывать кривой `data` | `message_module/contracts/registry.py:92-148`; `DECISIONS.md:126-133` | **берём** для проверки аргументов действия (после расширения на плагины) |
| `RouterManager`: доставка по имени процесса (`targets`), каналы — отдельно (`FieldRouting.channel`) | карта `framework-core.md:51`; глоссарий `ROUTING_GLOSSARY.md` | **берём**: действие адресуется процессом из `node`, канал не нужен |

### 2.5 Состояние (state_store_module)

| Что | Где [факт] | Годится |
|---|---|---|
| Дерево состояния, glob-подписки (`cameras.*.config.*`) | `state_store_module/interfaces.py:244-256`; `core/subscription_manager.py:220-241`; `proxy/state_proxy.py:401` | **берём**: GUI уже получает `system.run.*` подпиской (`multiprocess_prototype/frontend/widgets/chrome/run_control.py:40, 354`) |
| Лист готовности процесса `processes.<name>.readiness` | `health/schema.py:85-88, 172-177` | **берём** |
| `ctx.state_proxy` в контексте плагина | `plugins/base.py:1231` | **берём** для чистой индикации (значение в дереве), если нужен свой лист |

### 2.6 События, журнал, undo (event_module, actions_module, журнал)

| Что | Где [факт] | Годится |
|---|---|---|
| `event_module.EventBus` — синхронная типизированная шина фактов **внутри процесса** | `event_module/README.md:1-25` | **не то** для межпроцессного сигнала; внутри GUI — можно, но не нужно |
| `actions_module.ActionBus` — undo/redo **правок регистров GUI** (`forward_patch` / `backward_patch`, coalescing), журнал через `IActionLogWriter` | `actions_module/README.md:1-25`; `bus.py:58-453` | **не то**: команду железу («Серво ВКЛ») не откатить патчем; годится позже только для журнала действий GUI (решение владельца «Журнал: действия GUI и откат» — после 1.0) |
| `ctx.write_event(kind, summary, decisive, **fields)` — одна широкая строка лога (BUSINESS/INFO) | `plugins/base.py:433-482` | **берём** для записи «действие выполнено/отказано» до прихода журнала |
| Единый сервис журнала (`IJournal`; разделы «Команды приборов», «Отказы команд») | план `plans/2026-11-27_journal-unified-service/plan.md` в дереве `.claude/worktrees/journal`, **в `main` не влит** | **берём позже**: отказ любой команды с причиной уже в его целях (цель 7) |
| Кнопка «Сброс аварии» в шапке framework | `frontend_module/widgets/chrome/app_header/widget.py:145-147` (`TODO`) | заготовка, не механизм |

### 2.7 Конфиг, рецепт, схемы (data_schema, config, recipe, registers, frontend)

| Что | Где [факт] | Годится |
|---|---|---|
| `FieldMeta`: `description`, `unit`, `min/max`, `access_level`, `readonly`, `hidden`, `ui_group`, `ui_order`, `rules`, `apply: live/restart/config`, `enabled_if` | `data_schema_module/core/field_meta.py:175-217` | **берём** для схемы `params` устройства по виду (И5): `apply` прямо отвечает на C-136 |
| Конфиг плагина = словарь узла рецепта (`ctx.config`); `config_class()` / `register_class` → регистры, live-правка из GUI | `plugins/base.py:1420-1489` | **берём** |
| `devices[]` рецепта → `recipe_devices` в конфиг хаба при запуске | `multiprocess_prototype/backend/launch.py:596-610` | **расширить**: сейчас `params` без схемы; при смене рецепта не применяются (C-136, `plans/queue/defects.md:427` основной папки, не закоммичено) |
| `ControlSpec` пульта: `monitor` (путь state_store, `value_key`) и `action` (`target_process`, `target_plugin_index`, `target_command`, `command_args`, `value_arg`) | `Services/control_panel/controls.py:20-76`; исполнитель GUI `.../control_panel/presenter.py:66-96` | **берём как образец схемы**; лежит в `Services`, исполняет GUI прототипа |
| GUI: `on_action_command(plugin, command, args)` → `CommandValidator.validate_action_command` (плагин и команда есть в каталоге) → `CommandCatalog.resolve_action_command` (плагин → процессы) | `multiprocess_prototype/frontend/bridge/topology_bridge.py:230-262`; `frontend_module/bridge/command_validator.py:116-135`; `multiprocess_prototype/frontend/bridge/command_catalog.py:287-299` | **берём**: шапка шлёт действие тем же путём, что пульт |
| `AccessContext` (уровень, permissions, роль) — только GUI | `frontend_module/managers/access_context.py`; `Services/auth/security/permissions.py:40` | **берём** в GUI; на бэкенде не действует |

### 2.8 Сервисы (service_module)

| Что | Где [факт] | Годится |
|---|---|---|
| `ServiceRegistry` (`@register_service`, 11 классов вне тестов), `scanner.discover`, `ServiceHost` — команды `service.list/status/start/stop/restart` в PM | `service_module/README.md:1-30`; `host.py:1-30`; хост в прототипе — `multiprocess_prototype/orchestrator.py:102-111` | **не то** для сигналов: это каталог долгоживущих объектов со своим жизненным циклом. Хаб — плагин процесса `devices`; запись в реестр сервисов дала бы второго владельца жизненного цикла (против решения «один scope-владелец») и не дала бы ни доставки причин, ни действий |

### 2.9 Контекст плагина

**[факт]** `PluginContext` (`plugins/base.py:101`) даёт плагину `config`, `command_manager`, `worker_manager`,
`router_manager`, `state_proxy`, `health`, `write_document`, `write_event`, `flight_dump`, метрики. graphify:
`PluginContext` — второй по связности узел графа (296 рёбер), `ProcessModulePlugin` — 209, `SchemaBase` — 330.
Значит, расширение контракта плагина — самая «дешёвая» точка для всех плагинов сразу: правка в одном месте.

---

## 3. Пробелы — чего нет

1. **Причина без кода и действия.** Шапка может узнать причину только по тексту (контракт 2.15 —
   `plans/2026-10-27_system-run-state/tasks/2.15.md:54-57`). Оркестратор срезает лишние ключи (§2.1).
2. **Подпись heartbeat** не видит смену кода/действия при том же тексте (`process_heartbeat.py:93`).
3. **Нет общего правила «какую команду можно вешать на кнопку».** Ни тега, ни метаданных, ни проверки, что
   команда зарегистрирована в том процессе, куда её пошлют. Сегодня проверяет только GUI по своему каталогу.
4. **Нет прав на команды на бэкенде.** `backend_ctl`, пульт и шапка шлют одно и то же без проверки роли.
5. **Нет схемы параметров у команд плагинов** в карточке `introspect.capabilities` (§2.3); `OpSpec.args_schema` —
   только имена.
6. **`params` устройства без схемы**, разбор руками, после смены рецепта не применяются (C-136).
7. **Способности драйвера вне Protocol:** `servo_state`, `on_run_start` зовутся через `getattr`
   (`Plugins/hub/device_hub/plugin.py:453, 569`), хотя `spi.py:1-10` объявляет цель «явный контракт вместо
   `getattr`».
8. **Хаб знает серво по имени:** тексты `TEXT_SERVO_*` и кэш `_servo_drivers` (`plugin.py:65-66, 229-233`) —
   частная вставка, расходится с ADR-DH-015 (вывод handoff, сам ADR я не открывал).
9. **Три словаря степеней:** NE 107 (`health/schema.py:126`), `AlertRule` `critical/warning/info`
   (`alert_rules.py:38`), `HealthStatus` `ok/degraded/failed` (`health/schema.py:40-42`). Для оператора нужен один.
10. **Журнала действий оператора нет в `main`**; `write_event` — только строка лога.
11. **Метка кнопки и текст причины — в коде плагина** (русские литералы), рецепт их не переопределяет.

---

## 4. Варианты устройства [предложение]

Общее для всех вариантов (из принципов владельца):
- автоматическое действие (`servo_on_start: true`) живёт на бэкенде — в драйвере через `on_run_start`, по ключу
  рецепта; GUI только показывает и шлёт команду оператора (принцип 6);
- через границу процесса — только `dict` встроенных типов (как уже делает `_canonical_items`, `plugin_orchestrator.py:603-607`);
- действие = **имя уже зарегистрированной команды** + аргументы-примитивы; нового канала исполнения нет.

### Вариант А — причина несёт `code` и `action` (рекомендую)

Что меняется:
1. `health/schema.py`: необязательные ключи причины `code: str` (стабильный, `[a-z0-9_.]`, ≤ 64) и
   `action: {command: str, args: dict, label: str}`; `readiness_reason_is_valid` проверяет их форму.
2. Оркестратор: `_canonical_items` пропускает `code` и `action` встроенных типов; проверяет, что
   `action.command` есть в `ctx.command_manager.get_command_info()` этого процесса (иначе действие снимается,
   строка лога один раз на серию — как `_log_readiness_once`); если команда в `run_locked_commands` — помечает
   `action.locked_in_running: true`. Процесс берётся из `node`, отдельное поле не нужно.
3. Heartbeat: подпись включает `code` и `action.command` (2.15f).
4. PM — без правки (`run_state.py:97` уже копирует dict).
5. Рецепт: под уже существующим ключом узла `readiness` — `actions: {<code>: {label, command, args} | null}`
   переопределяет или выключает действие причины (тот же разбор, что `parse_policy`, `plugin_orchestrator.py:587-597`).
6. GUI шапка: кнопка для любой причины с `action`; отправка — `on_action_command` (как пульт); текст не разбирает.
7. Хаб: драйвер отдаёт свои причины методом базового класса (`reasons()` в Protocol SPI), хаб пересылает; слово
   «серво» уходит из хаба в драйвер робота.

Плюсы: один новый уровень данных в существующей цепочке, ноль новых процессов/каналов/подписок; степени NE 107 и
блокировка START работают как сейчас; действие видно и в `system.run.start` → отказ `not_ready` → `reasons`;
`backend_ctl` видит то же. Тестируется на одной функции контракта.
Минусы: покрывает только сигналы, которые являются причинами готовности; чистая индикация (лента идёт, счётчик)
сюда не входит — для неё остаётся `ControlSpec monitor`. Контракт причины растёт (сейчас «ровно 4 ключа» —
`plugin_orchestrator.py:633`, тесты на это есть: `process_manager_module/tests/test_monitor_leaf_reason_fields.py`).

### Вариант Б — отдельная плоскость «сигналов» в дереве + привязки в рецепте

Плагин публикует `signals.<процесс>.<плагин>.<code> = {active, severity, value, at}` (новое API `ctx.signal(...)`
поверх `state_proxy`); рецепт объявляет привязки `{signal, show: header|pult, action}` схемой, поднятой из
`ControlSpec` в framework; GUI подписывается glob-ом; причины готовности становятся одним видом сигнала.

Плюсы: одна модель для индикации и действия любого рода; масштаб «много сигналов» — естественный.
Минусы: новый слой (дерево, API, схема привязок, второй путь рядом с готовностью, пока причины не переведены);
нужен владелец публикации и уборки листьев (умерший плагин оставляет «вечный» сигнал — тот же класс дефекта, что
описан у метрик `plugins/base.py:1730-1737`); state_store — модуль яруса optional (`framework-core.md:54`), а
готовность обязана работать и без него. Противоречит «меньше слоёв» при той же функциональности на 1.0.

### Вариант В — каталог операторских действий в метаданных команд

Команда регистрируется с `metadata.operator_action = {label, confirm, allowed_states}` (уже поддержано
`register_command(metadata=...)`); причина несёт только `code`; привязка `code → команда` — в рецепте; GUI ищет
действие в карточке `introspect.capabilities`.

Плюсы: правило «что можно вешать на кнопку» — на стороне команды, в одном месте; карточка уже есть.
Минусы: GUI на каждую причину ходит во вторую справку (карточка процесса), две точки правды (рецепт и
метаданные), рассинхрон после смены рецепта; больше движущихся частей, чем в А.

### Рекомендация

**А как ядро + из В — метка команды.** То есть: `code` и `action` в причине (А, п. 1–7) и обязательная метка
`metadata.operator_action: true` (или тег `operator`) у команды, на которую можно ссылаться; оркестратор принимает
действие только на помеченную зарегистрированную команду своего процесса. Это закрывает «какие команды разрешено
вешать на кнопку» без нового реестра. Индикацию состояния без причины оставить на `ControlSpec monitor`; в 2.0
поднять общую часть `ControlSpec` (`monitor`, `action`) в framework как одну схему ссылки на действие, чтобы
пульт и шапка читали одну форму. Права на бэкенде (пробел 4) и схемы параметров команд плагинов (пробел 5) —
отдельные задачи; для 1.0 их можно не делать, если кнопка шлёт только помеченные команды.

Как это соотносится с вопросами handoff (`docs/handoffs/2026-11-29_servo-215-pause.md:40-48`):
- действие в причине или реестр — в причине, реестр не нужен (метка в метаданных команды);
- PackML/NE 107 — шкала степеней не меняется, `code` — это «причина», `action` — подсказка оператору;
- какие команды — только помеченные и зарегистрированные в процессе узла причины;
- `run_locked_commands` — оркестратор помечает действие, GUI прячет или гасит кнопку в `running`;
- `service_module` хабу не нужен (§2.8).

---

## 5. Что оставил открытым / ненадёжно

- **Ничего не запускал.** Все выводы — чтение кода; «лишние ключи проходят PM» — по `run_state.py:97` и
  `schema.py:140`, а не по прогону. Перед решением — проверка на одной причине с лишним ключом (light-тест).
- **ADR-DH-015** («плагин видов и протоколов не знает») — взял из handoff, сам ADR не открывал.
- **`build_form_for_schema`** упомянут в `field_meta.py:197, 201, 267`, но определения функции с этим именем
  поиском `def build_form_for_schema` я не нашёл — генерация формы из схемы может жить под другим именем.
- **qex и graphify** — по основному дереву на 2026-11-29; ветка servo-215 в индексе отсутствует. Числа graphify
  (рёбра) — подсказка, не замер.
- **Строки `plugin.py` хаба** сняты в servo-215; в `main` они другие.
- **Права на бэкенде:** вывод «нет» — по пустому поиску в двух модулях; проверка прав могла бы жить в
  middleware роутера — роутер на `permission` я не искал.
- **`AlertRule`:** правила из рецепта не нашёл, видел только `DEFAULT_RULES` в коде; полный поиск по прототипу
  не делал.
- **Журнал (`IJournal`)** — читал только шапку плана в дереве `journal`; его контракт `contract-v1.md` не открывал;
  совместимость записи «действие оператора» с его разделами не проверена.
- **Объём варианта А** (сколько тестов контракта «ровно 4 ключа» придётся поправить) не считал.
