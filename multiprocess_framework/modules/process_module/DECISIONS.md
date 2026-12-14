# process_module — Архитектурные решения

> Ссылки: [`../../DECISIONS.md`](../../DECISIONS.md) (ADR-008 Dict at Boundary)

## ADR-PM-001 (was ADR-163): Dual Communication API (send_message vs send)

**Статус:** принято
**Дата:** 2026-04-09
**Контекст:** `ProcessModule` предоставляет два стиля IPC: `send_message(target, message)` → `bool` (наследие простого API) и `send(message)` → `Dict` с полями статуса (расширенный путь через `ProcessCommunication`). Потребители и тесты используют оба контракта.
**Решение:** Сохранить оба. Не унифицировать в один метод — разные сигнатуры возврата отражают разный уровень детализации (успех/неуспех vs структурированный ответ).
**Последствия:** Дублирование точек входа документируется; новый код может предпочитать `send`/`receive` при необходимости метаданных.

## ADR-PM-002 (was ADR-164): ISharedResources Protocol для DI

**Статус:** принято
**Дата:** 2026-04-09
**Контекст:** `ProcessModule` должен работать с очередями, реестром процессов и памятью без жёсткой зависимости от конкретного класса `SharedResourcesManager`.
**Решение:** Конструктор принимает `Optional[ISharedResources]`; доступ к полям через protocol и `getattr` там, где контракт расширяемый.
**Последствия:** Нет циклического импорта `process_module` → `shared_resources_module` на уровне типов ядра; моки в тестах упрощаются.

## ADR-PM-003 (was ADR-165): Удаление backward-compat shim `state/process_state_registry.py`

**Статус:** принято
**Дата:** 2026-04-09
**Контекст:** В `process_module/state/` лежал тонкий реэкспорт `ProcessStateRegistry` из `shared_resources_module`. Grep не выявил внешних импортёров этого пути; каноничный реестр — в SRM.
**Решение:** Удалить файл; `ProcessStateRegistry` импортировать из `shared_resources_module`. Сохранить `process_data.py` (используется, в т.ч. TYPE_CHECKING в других модулях).
**Последствия:** Меньше дублирования путей импорта; при старых импортах из `process_module.state` — миграция на SRM.

## ADR-PM-004 (was ADR-166): Декомпозиция `ProcessManagers.initialize()` на pipeline

**Статус:** принято
**Дата:** 2026-04-09
**Контекст:** Монолитный `initialize()` (~200+ LOC) смешивал создание семи менеджеров, регистрацию в ObservableMixin, адаптеры и связь с `event_manager`.
**Решение:** Вынести шаги в `_create_*_manager`, `_register_all_managers`, `_attach_all_adapters`, `_connect_event_manager`; публичный `initialize()` остаётся единой точкой входа. Lazy imports остаются внутри соответствующих методов.
**Последствия:** Читаемость и изоляция изменений по одному менеджеру; поведение и порядок инициализации неизменны.

## ADR-PM-005 (was ADR-166a): Реализация `_init_configuration` / `_init_queues` в ProcessLifecycle + делегаты на ProcessModule

**Статус:** принято
**Дата:** 2026-04-09
**Контекст:** Логика инициализации конфигурации и очередей вызывается только из `ProcessLifecycle.initialize()`. Unit-тесты подменяют `process._init_configuration` / `process._init_queues` на `Mock`.
**Решение:** Тело методов — в `ProcessLifecycle._init_configuration` / `_init_queues`; на `ProcessModule` — однострочные делегаты `self._lifecycle._init_*()`. `ProcessLifecycle.initialize()` вызывает `self.process._init_configuration()` и `self.process._init_queues()`, чтобы моки и хуки на экземпляре процесса продолжали работать.
**Последствия:** Нет дублирования логики; точка расширения для тестов остаётся на `ProcessModule`.

## ADR-PM-006 (was ADR-167): `importlib.import_module` для динамической загрузки воркеров

**Статус:** принято
**Дата:** 2026-04-09
**Контекст:** `_create_workers_from_config` использовал `__import__(module_path, fromlist=[...])` для загрузки класса воркера по строке пути.
**Решение:** Заменить на `importlib.import_module(module_path)` и `getattr` для класса — идиоматичный API, проще сопровождать.
**Последствия:** Эквивалентная семантика для обычных модулей; поведение для edge-case имён пакетов предсказуемее для читателя кода.

---

## ADR-PM-007: Plugin composition через IProcessServices Protocol

**Статус:** принято
**Дата:** 2026-05-08
**Контекст:** `GenericProcess` наследовал `ProcessModule` для добавления plugin lifecycle. `PluginContext` получал весь `ProcessModule` напрямую. Контракт между plugin-системой и процессом был неявным (duck typing): плагины зависели от конкретного класса, что делало изолированное тестирование невозможным без запуска полного процесса.
**Решение:**
- `IProcessServices` Protocol — явный контракт (structural subtyping, zero runtime cost) между plugin-системой и `ProcessModule`: только то, что плагинам действительно нужно
- `PluginOrchestrator` — composition class, управляет plugin lifecycle (load → configure → start → shutdown) через `IProcessServices`
- `ProcessModule` нативно поддерживает плагины: при наличии `config["plugins"]` создаёт `PluginOrchestrator` внутри себя
- `PluginContext` принимает `IProcessServices` вместо `ProcessModule`
- `MockProcessServices` — лёгкий мок для изолированного тестирования плагинов без запуска процесса

**Отклонённые альтернативы:**

A. **Оставить наследование (GenericProcess → ProcessModule)** — плагины через override методов
- Плюсы: минимальные изменения
- Минусы: неявный контракт, невозможно тестировать плагины изолированно, наследование как механизм расширения поведения — анти-паттерн

B. **Отдельный PluginProcess рядом с ProcessModule** — новый класс параллельно
- Плюсы: нет изменений в ProcessModule
- Минусы: два универсальных класса процессов вместо одного, дублирование lifecycle-кода

**Последствия:**
- `GenericProcess` deprecated — тонкий shim (404 → 155 LOC) для backward-compat, будет удалён
- Плагины тестируются без `ProcessModule` через `MockProcessServices` (206 тестов — все green)
- Новый composition pattern: `heartbeat`, `commands`, `orchestrator` — все через `IProcessServices`
- Присоединение будущих composition class к `ProcessModule` следует тому же паттерну

---

## ADR-PM-008: ProcessModule как единственный универсальный класс процесса

**Статус:** принято
**Дата:** 2026-05-08
**Контекст:** На момент рефакторинга 9 классов наследовали `ProcessModule` (`CameraProcess`, `GuiProcess`, `GenericProcess` и др.). Каждый добавлял поведение через наследование, что приводило к размытию ответственностей и усложнению тестирования. Архитектурная цель — один универсальный класс процесса, поведение которого определяется конфигурацией, а не иерархией классов.
**Решение:** `ProcessModule` — единственный класс процесса в фреймворке. Поведение определяется конфигурацией (`plugins`, `workers`) и composition classes, не наследованием. Единственный легитимный наследник — `ProcessManagerProcess` (оркестратор со специальным «god mode» доступом к системным ресурсам).

**Отклонённые альтернативы:**

A. **Специализированные подклассы** (CameraProcess, GuiProcess, etc.)
- Плюсы: явная типизация, понятное именование
- Минусы: размножение классов при добавлении новых сценариев, жёсткая иерархия не позволяет комбинировать поведения

B. **Mixin-наследование** (ProcessModule + CameraMixin + PluginMixin)
- Плюсы: гибкость комбинирования
- Минусы: MRO-проблемы, неочевидный порядок инициализации, сложность тестирования

**Последствия:**
- Миграция прикладных процессов (`CameraProcess` → `ProcessModule` + `CameraServicePlugin`) — future work
- `GenericProcess` → deprecated shim → будет удалён после миграции прикладного кода
- Data pipeline (`DataReceiver`, `PipelineExecutor`), пока живущий в `GenericProcess`, станет `DataPipelinePlugin` — future work
- Прикладной код (`multiprocess_prototype/`) не обязан следовать этому правилу — запрет касается только фреймворка

---

## ADR-PM-009: Return-based composition (ManagersBundle)

**Статус:** принято
**Дата:** 2026-05-09

**Контекст:** Composition-объекты (`ProcessManagers`, `ProcessLifecycle`) напрямую мутировали атрибуты `ProcessModule` (`self.process.worker_manager = ...`). Это нарушало SRP — composition-объект знал внутреннее устройство хоста и осуществлял побочные эффекты, что усложняло тестирование и делало граница ответственности размытой.

**Решение:**
1. `ProcessManagers.create_all()` возвращает `ManagersBundle` dataclass вместо записи в `self.process.*`
2. `ProcessLifecycle.init_configuration()` / `init_queues()` возвращают `tuple` вместо записи в атрибуты
3. `ProcessModule.initialize()` стал оркестратором — сам вызывает шаги и присваивает атрибуты через `_apply_managers_bundle()`
4. `ProcessLifecycle.initialize()` удалён — оркестрация переехала в `ProcessModule`, делегаты остались
5. `IProcessCommunication` стал Protocol (structural typing) вместо ABC

**Принцип:** «Read — don't write» — composition-объекты ЧИТАЮТ из хоста (через properties), но НЕ ПИШУТ в его атрибуты. Запись осуществляется исключительно хостом через return-values.

**Последствия:**
- Добавление нового менеджера: одно поле в `ManagersBundle` + одна строка в `_apply_managers_bundle()` (было: изменения в 3+ файлах)
- Тесты: имена методов `_init_configuration()` / `_init_queues()` сохранены на `ProcessModule` → моки продолжают работать
- `ProcessManagerProcess.initialize()` → `super().initialize()` chain сохранён
- Composition class теперь предсказуемо работают: input = конфиг, output = структурированные данные, побочные эффекты = отсутствуют

## ADR-PM-010: health-примитив наблюдаемости отказов (`ctx.health`)

**Статус:** принято
**Дата:** 2026-07-07
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф2 Task 2.1)

**Контекст:** Плагины проглатывали ошибки (`try/except: pass`, breaker без счётчика) — отказ железа/соседа был невидим в state-дереве и через driver. Ф2 вводит примитив наблюдаемости, на который волны C (2.4/2.5, ~30 сайтов) и breaker (2.2) будут опираться, поэтому контракт путей важнее сиюминутной реализации.

**Решение:**
1. **Единый на процесс `HealthState`** (аккумулятор: `errors`-счётчик, `last_error`, `status`, `degraded_reason`) живёт на объекте процесса как приватный `_health_state` — тем же приёмом, что `_state_proxy`. И `ctx.health` (PluginContext), и `ProcessHeartbeat` достают ОДИН инстанс через `services`.
2. **`ctx.health` = `HealthReporter`** — фасад, который плагин видит через PluginContext (ADR-120): `report_error(exc, context, throttle)` / `set_status` / `degraded`. Плагин не знает о `HealthState`/публикации.
3. **Схема путей — контракт** (`health/schema.py`): `processes.<name>.health.{status,errors,last_error,degraded_reason,updated_at}`. Стережёт контракт-тест — менять дословно дорого (30 сайтов волн C).
4. **Публикация — через существующий heartbeat self-publish** (тот же канал, что телеметрия fps/latency), НЕ новый IPC-канал. Rate-limit двухуровневый: state — по такту heartbeat (публикуем только `take_dirty`), лог — окно `throttle` на пару (тип, context). Счётчик `errors` инкрементится ВСЕГДА (честность для breaker 2.2).
5. **Откат в лог-only** (`INSPECTOR_HEALTH_LOG_ONLY`): report_error/set_status только логируют, state-дерево не трогают — путь отката заложен в дизайн по требованию плана.
6. **Диагностический хук** `health.report` / `health.status` в BuiltinCommands — детерминированная проверка канала наблюдаемости через driver (acceptance), инструмент отладки для агентов.

**Отклонения от плана:** добавлен диагностический `health.report`/`health.status` (в наброске не был) — нужен как детерминированный live-триггер acceptance «ошибка видна через driver» без ожидания реального отказа железа; регенерирован `docs/contracts/CAPABILITIES.yaml` (новые команды во всех процессах).

**Последствия:**
- Волны C 2.4/2.5 — one-liner `ctx.health.report_error(...)` на сайт; breaker 2.2 инкрементит от того же счётчика.
- Здоровье процесса видно в state-дереве и через `backend_ctl` без единого клика в GUI.
- Reversible: yes (флаг лог-only / не звать report_error). Risk: low — аддитивно, прод-путь не меняется, health не критичен для работы процесса (все ошибки публикации гасятся).

## ADR-PM-011: честный circuit breaker поверх health (подряд-ошибки → degraded)

**Статус:** принято
**Дата:** 2026-07-07
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф2 Task 2.2), ADR-PM-010

**Контекст:** Существовавшие breaker-механики не видели ошибок, проглоченных плагинами (`try/except` + report-less), — процесс мог бесконечно крутить горячий цикл отказов, оставаясь «ok» в state-дереве. Ф2.1 дал честный счётчик (`errors` инкрементится на КАЖДЫЙ `report_error`) — breaker обязан кормиться от него же.

**Решение:**
1. **`CircuitBreaker`** (`health/breaker.py`): состояния `closed`/`open`/`half_open`, подряд-счётчик отказов, ОТДЕЛЬНЫЙ от кумулятивного `errors` (тот монотонный). `record_failure()` → open по `fail_threshold`; `record_success()` → сброс/закрытие; `poll()` → пассивное восстановление по тишине (`cooldown_sec`): open → half_open → closed. Два пути восстановления осознанно: явный успех — для loop-раннеров, тишина — для сайтов, умеющих только `report_error`.
2. **Интеграция в `HealthState`**: каждый `report_error` кормит breaker; переход в open → `set_status(degraded, "breaker open: …")`. Деградацию снимает ТОЛЬКО breaker-owned восстановление (`_breaker_owns_degraded`) — чужой явный `degraded`/`failed` не затирается.
   *Владение дополнено ADR-PM-058 (C-66): флаг заменён заявками владельцев, закрытие breaker снимает только свою заявку.*
3. **Контракт-поле `health.breaker`** (`closed|open|half_open`) — аддитивно, В КОНЦЕ `HEALTH_FIELDS` (порядок прежних пяти неизменен, дампы стабильны); heartbeat зовёт `poll()` на такте перед публикацией — пассивное восстановление попадает в снапшот.
4. **produce()-breaker в `SourceProducer`**: подряд-фейлы `produce()` кормят тот же счётчик; при открытом breaker источник спит `breaker_backoff_sec` вместо горячего цикла ошибок.
5. **Пороги** — env `INSPECTOR_HEALTH_BREAKER_THRESHOLD` (дефолт 5) / `INSPECTOR_HEALTH_BREAKER_COOLDOWN` (дефолт 30с); clock инъектируется (детерминизм тестов).

**Acceptance (live, harness):** 5 подряд `health.report` → в state-дереве `health.breaker=open` + `health.status=degraded` + `degraded_reason` с «breaker» (`test_breaker_opens_and_degrades_after_n_consecutive_errors`).

**Последствия:**
- Волны C (2.4/2.5): сайтам достаточно `report_error` — breaker и деградация приезжают бесплатно.
- Уроки инцидента: два инстанса агента в одном дереве (стойло+реанимация) — примитив и интеграцию писали параллельно; выжило благодаря «коммить каждый шаг». Правило: перед реанимацией агента проверять, не ожил ли оригинал.
- Reversible: yes — лог-only переключатель Ф2.1 гасит и breaker-эффекты (state не трогается). Risk: low — аддитивное поле контракта, дефолты консервативны.

## ADR-PM-012: payload-валидатор PluginRunner по Port-декларациям + оживление validate_chain

**Статус:** принято
**Дата:** 2026-07-11
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф4 Task 4.3), ADR-PM-006/007 (Port/GStreamer-модель)

**Контекст:** `Port`/`are_ports_compatible` (`plugins/port.py`) описывали контракт входов/выходов плагина статически (декларация в `inputs`/`outputs`), но НИЧЕГО не сверяло фактические `items` на границе плагина с этой декларацией в рантайме — рассинхрон обнаруживался только по косвенным симптомам (KeyError глубже в цепочке). Отдельно `validate_chain()` (детальная диагностика внутрипроцессной линейной цепочки) висел 0 прод-вызовов (C-4, ревью-находка) — реэкспортировался в `plugins/__init__.py`, но никогда не звался; межпроцессные Wire уже проверялись через `are_ports_compatible` в `SystemBlueprint.check()`, а внутрипроцессная цепочка — только однопарным `_is_covered_by_auto_wiring` (bool, без детального сообщения). Инвариант Ф4.2 зафиксировал: «после трека G (hot-path) data-plane валидируется только 4.3» — это единственная задача, которой разрешено трогать data-plane границу плагина.

**Решение:**
1. **`validate_items_against_ports(plugin_name, direction, ports, items)`** (`plugins/port.py`) — новая dev-only функция: для каждого НЕ-optional порта проверяет присутствие его поля (`port.name`) в каждом item. Пустой `items` — не ошибка (легитимный «ничего не нашли»). НЕ проверяет dtype/shape в рантайме — это осталось статической декларацией контракта, а не runtime-типизацией данных (расширение — вне объёма 4.3). Несоответствие → `PortValidationError(ValueError)` с именем плагина/direction/порта/индекса item.
2. **`PluginRunner`** (`generic/plugin_runner.py`) — единственная точка вызова `plugin.process()`/`produce()` в data-plane (см. модульный docstring раннера) — получил флаг `validate_ports` (constructor kwarg, default `None` → читает `os.environ["FW_PORT_VALIDATE"]` один раз при инициализации, не на каждый вызов). `call_process`: input-check ДО `plugin.process()`, output-check ПОСЛЕ — только если `plugin.enabled` (bypass не проверяется — прошедшие насквозь items принадлежат upstream-контракту, не этому плагину). `call_produce`: только output-check (у источника нет входа). Ошибка валидатора пробрасывается как и исключение самого плагина — НЕ ловится/не глушится раннером (та же error-policy, что и раньше).
3. **OFF по умолчанию — ноль оверхеда в prod:** флаг читается ОДИН раз в `__init__`, на hot path (`call_process`/`call_produce`) — единственная проверка `if self._validate_ports:` (bool-attribute lookup), при `False` код валидатора не выполняется вообще. Прод-путь (`FW_PORT_VALIDATE` не установлен) бит-в-бит идентичен коду до 4.3 — подтверждено характеризационным прогоном `phone_sketch`/`hikvision_letter_robot` (см. п.5) и юнит-тестами `test_port_validate_off_by_default_*`.
4. **`validate_chain` оживлён в `SystemBlueprint.check()`** (`generic/blueprint.py`) — единственная точка сборки внутрипроцессной линейной цепочки плагинов (тот же метод уже валидирует межпроцессные Wire). Для каждого процесса строится `(plugin_name, inputs, outputs)` по позиции; **inputs, уже покрытые explicit Wire (`wired_inputs`), исключаются** из проверки — иначе fan-in (второй вход плагина приходит НЕ от предыдущего по цепочке, а явным межпроцессным Wire) давал бы ложные срабатывания. Ошибки `validate_chain` ДОПОЛНЯЮТ (не заменяют) существующий generic-цикл «Вход '{addr}' не подключен» — оба могут сработать на одном и том же адресе (детальное сообщение + generic), дублирование осознанно принято ради нулевого риска регрессии старого сообщения (ни один существующий тест не проверял точное множество ошибок `check()`).
5. **Regression-guard на живых рецептах:** `phone_sketch.yaml`/`hikvision_letter_robot.yaml` (два «живых» рецепта, план запрещает ломать) прогнаны через `unwrap_recipe → normalize_blueprint → SystemBlueprint.check()` до/после изменения — множество ошибок ИДЕНТИЧНО (3 и 6 pre-existing Wire/generic-ошибок соответственно, ни одной новой `validate_chain`-ошибки формата «X → Y: вход ... несовместим»).

**Отклонения от плана:** нет.

**Последствия:**
- `FW_PORT_VALIDATE=1` в dev/CI ловит рассинхрон декларации портов и фактических items прямо на границе плагина (было — падало глубже по цепочке с непрозрачным KeyError).
- `validate_chain` больше не мёртвый код (C-4 закрыта) — несовместимая внутрипроцессная линейная цепочка (auto-wiring) теперь даёт человекочитаемую ошибку («X → Y: вход 'Z' (dtype shape) несовместим с выходами [...]») уже на сборке чертежа, а не в рантайме.
- Reversible: yes (флаг off, `validate_chain`-блок в `check()` можно откатить отдельным коммитом без побочных эффектов — он только ДОБАВЛЯЕТ строки в `errors`). Risk: low — аддитивно, прод-путь (флаг off) не изменился, hot-path не тронут за пределами одной bool-проверки на вызов (инвариант Ф4: hot-path трогается только в Ф7 — здесь он именно ЧИТАЕТСЯ проверкой флага, не переписывается).

## ADR-PM-013: статический манифест плагина (VERSION/API_VERSION/REQUIRES) + канонизация category + boot fail-fast

**Статус:** принято
**Дата:** 2026-07-11
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф4 Task 4.4), plans/current-path/review-2026-07-11.md (находки C-1/C-2/C-3), plans/current-path/architecture-10-of-10.md §5

**Контекст:** У плагина не было статического манифеста, читаемого БЕЗ импорта кода и без живого бэкенда (образец — VS Code `package.json` / Home Assistant `manifest.json`) — только runtime-интроспекция уже поднятого процесса (C-1). Отдельно `category` была свободной строкой: аудит 51 плагина показал 10 фактических значений (`processing`×34, `rendering`×3, `output`×3, `io`×3, `utility`×2, `source`×2, `sink`/`hub`/`filter`/`calibration`×1) против 3 задекларированных в докстринге `base.py:230` (C-2), без какой-либо валидации при регистрации. И `PluginContext` собирает менеджеры через тихие `getattr(services, "X", None)` (`base.py:85-123`) — недостающий менеджер («плагин ожидает `worker_manager`, процесс его не поднял») всплывал поздним немым `AttributeError` внутри `configure()`/`start()` плагина, а не на границе оркестратора (C-3).

**Решение:**
1. **Манифест-поля на `ProcessModulePlugin`** (`plugins/base.py`): `VERSION: ClassVar[str] = "0.0.0"` (semver плагина), `API_VERSION: ClassVar[str] = PLUGIN_API_VERSION` (semver контракта плагин↔фреймворк, НЕ версия плагина), `REQUIRES: ClassVar[tuple[str, ...]] = ()` (декларация зависимостей). Все три — обратно совместимые дефолты; существующие 51 плагин работают без единой правки. `PLUGIN_API_VERSION = "1.0"` — константа текущего контракта, заведена в новом `plugins/manifest.py` (не в `base.py`, чтобы не смешивать «определение контракта» и «класс, который ему следует»).
2. **`PluginCategory(str, Enum)`** (`plugins/manifest.py`) — канонический словарь из 11 значений, выровненный с доменными папками `Plugins/*`: `source/processing/render/io/sink/hub/control/filter/calibration/runtime/utility`. `str`-подмешивание — категория остаётся сравнимой/хэшируемой как обычная строка везде, где сейчас читается `entry.category`/`plugin.category` (GUI-каталог, `is_source`, фильтры) — ни один из потребителей не правился. `CATEGORY_LEGACY_ALIASES = {"rendering": "render", "output": "sink"}` — покрывает ровно 6 живых плагинов (`contour_draw`/`overlay_draw`/`circle_draw` → render; `database`/`frame_saver`/`telemetry_sink` → sink, терминальные писатели). Сами файлы плагинов НЕ правились (там остался явный классовый атрибут `category = "rendering"|"output"` — это ДОПУСТИМОЕ расхождение между `cls.category`/`plugin.category` (инстанс, легаси-строка) и `PluginEntry.category` в каталоге (канонизировано) — расхождение живёт только у этих 6 плагинов, задокументировано в докстринге `base.py`).
3. **`canonicalize_category()` — единственная точка канонизации**, вызывается ВНУТРИ `_PluginRegistry.register()` (не в декораторе — так канонизируются И прямые вызовы `.register()`, напр. в тестах, И `@register_plugin`). Неканоничное (не входит ни в `PluginCategory`, ни в алиасы) значение — громкий `logger.warning(...)`, НЕ отказ (Принцип №1: регистрация плагина не должна падать из-за таксономии). `register_plugin()` декоратор берёт `cls.category` из `entry.category` (уже канонизированной), а не из «сырого» аргумента — иначе классовый атрибут разошёлся бы с записью каталога. `_PluginRegistry.register()` теперь возвращает `PluginEntry` (было `None`) — аддитивное расширение сигнатуры, оба существующих вызывающих (декоратор, `test_blueprint_chain_validation.py`) return-значение не используют.
4. **`check_requires(ctx, requires)`** (`plugins/manifest.py`) — валидирует три формата REQUIRES: `"shm"` (`ctx.memory_manager is not None`), `"manager:<attr>"` (`getattr(ctx, attr, None) is not None`, напр. `manager:worker_manager`), `"service:<name>"` (`getattr(ctx.services, name, None) is not None` — задел под менеджеры, которые плагин вешает на `services` в `configure_managers()`, напр. будущий `self._services.sql_manager = ...`; на дату ADR — 0 живых потребителей этого конкретного вида, инфраструктура на будущее). Неопознанный формат REQUIRES-строки тоже считается неудовлетворённым требованием (не игнорируется молча — опечатка в декларации плагина не должна тихо проходить проверку).
5. **Boot-проверки в `PluginOrchestrator.boot()`** (`generic/plugin_orchestrator.py`, Фаза 1, ДО `plugin._do_configure(ctx)`) — асимметричная строгость:
   - **`API_VERSION` mismatch по major** → `services.log_warning(...)`, boot ПРОДОЛЖАЕТСЯ (план: «boot mismatch → WARNING») — несовместимость контракта вероятна, но не гарантирована, отказ был бы слишком грубым инструментом.
   - **`REQUIRES` не удовлетворены** → `services.log_error(...)` с именем плагина и точным списком отсутствующего, плагин ПРОПУСКАЕТСЯ (`continue`, не добавляется в `self._plugins`/`self._contexts`, `configure()`/`start()` не вызываются) — ТА ЖЕ строгость, что уже существовала у провала самого `configure()` (см. `except Exception` в той же Фазе 1): skip/loud, процесс жив. Осознанно строже, чем API_VERSION — недостающий `getattr(ctx, X, None)` гарантированно уронит плагин на первом обращении, откладывать точку отказа некуда.
6. **`introspect.plugins` обогащён полем `manifest`** (`commands/builtin_commands.py`) — АДДИТИВНО, рядом с уже существующим `plugins` (name → category, контракт-тест `test_introspect_commands.py::TestIntrospectPlugins` не тронут): `manifest[name] = {category, version, api_version, requires}` — runtime-зеркало статического манифеста. `docs/contracts/CAPABILITIES.yaml` не перегенерирован — драйв-скрипт `--check` показывает дрейф, ИДЕНТИЧНЫЙ дрейфу на чистом `main` до этой задачи (проверено `git stash` + повторный прогон) — payload-поля команд в дамп не входят (только name/description/tags), регенерация не требуется.
7. **Пилоты (2 из 3, разных доменов)**: `capture` (source) → `VERSION="1.0.0"`, `REQUIRES=("manager:command_manager",)` (без CommandManager start/stop-команды не регистрируются — источник без пультового управления); `robot_io` (io) → `VERSION="2.0.0"`, `REQUIRES=("manager:worker_manager",)` (`job_forwarder`-воркер создаётся в `start()` через `ctx.worker_manager.create_worker(...)` — без него задания копятся в deque и никогда не форвардятся, тихий deadlock). `crop` (processing) → только `VERSION="1.0.0"`, `REQUIRES=()` — демонстрирует минимальный манифест (плагин без framework-зависимостей). REQUIRES у обоих REQUIRES-несущих пилотов заведомо удовлетворены в реальном boot (используемые менеджеры действительно нужны этим плагинам для функционирования) — регрессии на живых рецептах не создаёт.

**Остаток (сознательно не сделано в этой задаче):**
- **Версия рецепта при save** (п.5 расширенного скоупа) — исследован save-путь; НЕ тронут: канонизация формата рецепта идёт параллельно в задаче 4.8 (другой агент, тот же файл-класс области), трогать сейчас — гарантированный конфликт зон. Остаётся открытым пунктом для 4.8 или отдельной задачи после её закрытия.
- **GUI category-карты** (`multiprocess_prototype/frontend/widgets/tabs/pipeline/graph/constants.py::CATEGORY_COLORS`, `.../plugins/presenter.py::CATEGORY_TITLES`) всё ещё keyed по легаси-строкам `"rendering"`/`"output"` — после канонизации 6 плагинов в каталоге (`entry.category`) их цвет/заголовок в GUI будет молча падать на дефолт (`"utility"`/сырое имя категории), т.к. GUI это НЕ `entry.category` напрямую матчит один-в-один с `cls.category` инстанса (который у этих 6 плагинов остаётся легаси — см. п.2) — риск косметический (не функциональный), файлы вне листа задачи 4.4, не тронуты.
- **Симметрия ресурсов SHM** (C-5, contract-тест «выделено в configure() — освобождено в shutdown()») и **entry-points discovery** (C-7) — отдельные находки ревью, не входят в объём 4.4 (см. таблицу находок C-1..C-8).

**Отклонения от плана:** план (`plan.md` Ф4.4) формулировал задачу короче («version/api_version/requires... boot mismatch → WARNING»); реализация расширена ревью 2026-07-11 (Master plan В1) до полного контура C-1/C-2/C-3 — канонический Enum категорий и fail-fast REQUIRES не были в исходной формулировке плана, добавлены по расширенному скоупу задания.

**Последствия:**
- Статический манифест плагина теперь читаем без импорта кода (класс-уровневые `VERSION`/`API_VERSION`/`REQUIRES`) и без живого бэкенда, runtime-зеркало — через `introspect.plugins.manifest`.
- Таксономия категорий канонична и валидируется на регистрации; легаси-значения (`rendering`/`output`) прозрачно маппятся без правки плагинов.
- Недостающая зависимость плагина (`manager:`/`service:`/`shm`) ловится на boot с именем плагина и точным описанием нехватки — вместо позднего немого `AttributeError`.
- Reversible: yes — все три поля манифеста и boot-проверки чисто аддитивны (дефолты не меняют поведение немаркированных плагинов); канонизация category — единственное изменение с наблюдаемым эффектом (текст в `introspect.plugins`/GUI-каталоге для 6 плагинов), обратимо удалением `CATEGORY_LEGACY_ALIASES`-записей. Risk: low — REQUIRES объявлены только на 2 пилотах с заведомо удовлетворёнными зависимостями, hot-path (`process()`/`produce()`) не тронут, boot-проверки — O(len(REQUIRES)) на плагин при старте процесса, не на кадр.

## ADR-PM-014: frame_trace вынесен из `ProcessModulePlugin.__init_subclass__` в `PluginOrchestrator.boot()` (C6 рычаг 2)

**Статус:** принято
**Дата:** 2026-07-11
**Refs:** plans/2026-07-06_constructor-master/c6-pipeline-engine-design.md §4, plans/current-path/review-2026-07-11.md (находка C-6)

**Контекст:** `ProcessModulePlugin.__init_subclass__` оборачивал `process`/`produce` в `frame_trace.traced` на этапе ОБЪЯВЛЕНИЯ класса, импортируя `..generic.frame_trace`. Это создавало жёсткую связь фундамент-плагина (`plugins/base.py`) → inspection-домен (`generic/`) для КАЖДОГО плагина любого будущего приложения — ещё до того, как плагин выбрал категорию. Проблема архитектурная (домен в фундаменте), не производительность (`traced` дёшев при выключенном флаге).

**Разведка (Variant A vs B, §7 Q2):** grep тестов на `.process._traced`/`.produce._traced` без бута — единственные потребители `_traced` это `frame_trace.py` (сеттер) и `plugins/base.py` (снятый чек); тесты (`test_frame_trace.py`) используют `@frame_trace.traced` на функции НАПРЯМУЮ, ни один не полагается на авто-обёртку в момент объявления подкласса `ProcessModulePlugin`. → нулевой риск регресса поведения при переходе на boot-время.

**Решение (Variant A):**
1. `plugins/base.py`: `__init_subclass__` УДАЛЁН целиком (единственное, что он делал — frame_trace-обёртка). База плагина больше НЕ импортирует `generic.frame_trace` — связь фундамент→домен снята.
2. `frame_trace.install_tracing(cls)` — новый публичный хелпер: тот же loop (`process`/`produce`, guard `_traced` idempotency), что был в `__init_subclass__`.
3. `PluginOrchestrator.boot()` вызывает `frame_trace.install_tracing(type(plugin))` рядом с установкой `plugin._trace_node` — оркестратор уже владеет lifecycle-моментом бута и уже трогает trace-related атрибут (`plugin_orchestrator.py:132`), это легитимный дом инструментовки (в отличие от `plugins/base.py`).

**Отклонения от дизайна:** нет. Дизайн рекомендовал Variant A, разведка подтвердила безопасность.

**Rejected:** Variant B (opt-in hook-реестр в `__init_subclass__`) — отвергнут: оставлял бы обёртку на class-время (неявная инвариант «`generic` импортирован до объявления плагина»), при том что разведка показала — class-время vs boot-время не наблюдается ни одним тестом, значит более простой Variant A без нового реестра предпочтителен.

**Последствия:**
- `plugins/base.py` — чистая механика (state machine, PluginContext, порты), не знает про `generic`.
- Обёртка ставится на бутe (idempotent-guard `_traced` защищает от двойной обёртки при бутe одного класса в двух процессах) — даже точнее по времени: плагин, импортированный но не забученный, не оборачивается зря.
- Reversible: yes — вернуть `__init_subclass__` тривиально. Risk: low — поведение (обёртка process/produce при `INSPECTOR_FRAME_TRACE`) идентично, сдвинут только МОМЕНТ установки (class-декл → boot), не наблюдаемый тестами; hot-path не тронут.

## ADR-PM-015: PipelineExecutor исполняет processing-цепочку через ChainRunnable (C6d инкремент 1)

**Статус:** принято
**Дата:** 2026-07-13
**Refs:** plans/2026-07-06_constructor-master/c6-pipeline-engine-design.md §5(d) инкремент 1, plans/2026-07-06_constructor-master/plan.md (C6d)

**Контекст:** `PipelineExecutor._execute_chain` был плоским собственным sequential-loop по `list[ProcessModulePlugin]` — дублировал роль исполнителя, при том что `chain_module` (`ChainRunnable`) — механизм последовательного прохода шагов — «дремал» с 0 живых потребителей (аудит D4/D2, дизайн §1.5). C6d делает `chain_module` живым исполнителем processing-цепочки одного процесса, не размазывая по нему breaker/IPC.

**Решение:**
1. Типизация `chain_module` обобщена `frame: np.ndarray` → `payload: Any` (`ChainRunnable.execute`, `IRunnableChain`, `ChainResult.frame`) — тело duck-typed, не тронуто; contract processing-pipeline (`list[dict]` items) прогоняется тем же исполнителем.
2. Новый мост `PluginOperationStep` (`IExecutionStep`, дом — `process_module/generic/`) делегирует СТРОГО через `PluginRunner.call_process` (io-debug/FW_PORT_VALIDATE не отключаются — риск №2 дизайна §6, контракт-тест); сам ловит исключение → тег `not_inspected` + `on_fail`-репорт; `on_error` шага всегда `skip`.
3. Вся breaker-семантика (consecutive_fails/bypass/auto_reset/critical→suspect) остаётся в `PipelineExecutor`, `chain_module/core/error_policy.py` НЕ тронут (0 изменений). Критический bypassed плагин ПОДМЕНЯЕТСЯ на позиции лёгким `SuspectTagStep` (точная per-position семантика — тег на items, существующих в момент прохода), некритический — выбрасывается из шагов.
4. Активные шаги мемоизируются (dirty-флаг, инвалидация в `_on_plugin_fail`/`_check_auto_reset`) — 0 пересборок в стабильном breaker-окне.
5. Скоуп — строго Инкремент 1. Инкремент 2 (`DagRunnable`/`ParallelChainRunnable` для intra-process ветвления) — ВНЕ скоупа (нет живого потребителя, анти-карго-культ, дизайн §5(d)).

**Перф (микробенч old list-loop vs chain-based):** фиксированный overhead `ChainRunnable.execute` ~2µs/батч (ChainContext+ChainResult+per-step hasattr, тело chain.py менять нельзя). Пустые синтетические плагины: −45…−67% throughput (worst case машинерии); реальная работа звена: 50µs/звено −1.25%, 200µs −0.36%, 1ms −0.03%. Кроссовер под 5% — уже при мизерной работе; на настоящих CV-плагинах регресс FPS <1.3%. Дизайн §6 предвидел (мерить на рецептах, откат к list-loop только при реальном регрессе). Прод-рецепты headless не бутятся — реалистичный synthetic-work бенч = прокси recipe-FPS.

**Rejected:** держать все плагины шагами и фильтровать bypass ВНУТРИ шага (чтение `is_bypassed` в шаге) — отвергнуто: breaker-семантика утекла бы в chain-слой. Ранняя реализация «фильтр bypassed до сборки + suspect-тег upfront» — отвергнута ревью (Fable HIGH): upfront-тег терял позицию (downstream-плагин перезаписывал статус; замена списка теряла тег) — доказано 2 RED-тестами, исправлено `SuspectTagStep`-на-позиции.

**Последствия:**
- `chain_module` — живой исполнитель processing-цепочки (acceptance C6 «живой пайплайн через chain»); DAG/parallel доступны, НЕ подключены.
- `run_loop`/`_send_results`/`bind_queue`/метрики/IPC НЕ переехали в chain_module; `SourceProducer` не тронут; hot-path (SHM/seqlock/per-frame Message) не тронут.
- Reversible: yes — откат к прямому list-loop локален в `_execute_chain`. Risk: medium (перф, см. выше; смягчён — реальный регресс FPS <1.3%).


## ADR-PM-016: телеметрийный тик в контракте (`publish.tick_sec`) — вариант (а), heartbeat-сообщение по счётчику времени

**Статус:** принято
**Дата:** 2026-07-16
**Refs:** plans/telemetry-coherence-remediation.md (Task 1.2), ADR-PM-010/PC 1.2 (publisher-gate), telemetry-publish-control.md (finding D)

**Контекст:** Частота публикации телеметрии де-факто задавалась `heartbeat_interval=5.0` — читался ОДИН раз в `ProcessHeartbeat.start()`, `reconfigure_telemetry` его не трогал. Верхняя ступень частотной лестницы (finding D ревью Fable): publisher `interval_sec < 5с` — тихий no-op, «поднять частоту» нельзя ни одной ручкой control-plane. `TelemetryGate` per-метрика rate-limit был доминирован захардкоженным 5с-тиком воркера.

**Решение — вариант (а)** (из двух в плане): heartbeat-воркер тикает по `min(heartbeat_interval, tick_sec)`; телеметрия публикуется КАЖДЫЙ тик (per-метрика rate-limit держит `TelemetryGate`), а heartbeat-СООБЩЕНИЕ к `ProcessManager` + хозяйственные self-publish'ы (health/observability/GC) — по расписанию liveness (`_heartbeat_due`: прошло >= `heartbeat_interval` с прошлой отправки, порог с запасом `tick/2` против джиттера). `TelemetryPublishConfig.tick_sec: float | None = None` (None → `heartbeat_interval`, backward-compat). `_telemetry_tick()`/`_heartbeat_due()` читаются каждую итерацию `_loop` → рантайм-смена `tick_sec` через `reconfigure_telemetry` подхватывается на следующем тике. Валидация: метрика с `interval_sec < min(heartbeat_interval, tick_sec)` → WARNING «частота ограничена тиком» (было тихим no-op). Clock инъектируется в `ProcessHeartbeat` и прокидывается в `TelemetryGate` — детерминированные fake-clock тесты каденции.

**Rejected — вариант (б)** (отдельный воркер `telemetry_publisher` со своим `stop_event.wait(tick_sec)`): отвергнут — второй воркер = второй lifecycle + дубль `get_all_workers_status()` + необходимость делить health/observability/GC между двумя циклами (какой контур «хозяйничает»). Вариант (а) — один воркер, один снимок воркеров за тик, инвариант liveness провозится ЯВНОЙ time-gate проверкой (heartbeat-сообщение бит-в-бит раз в `heartbeat_interval`), меньше слоёв (предпочтение владельца).

**Критический инвариант:** частота heartbeat-СООБЩЕНИЙ к `ProcessMonitor` (liveness) НЕ меняется телеметрийным тиком — иначе ложные «process dead». Провозится `_heartbeat_due` (при `tick_sec=None` → `tick >= interval` → каждый тик = heartbeat-такт, бит-в-бит) и покрыт acceptance-тестом (`test_telemetry_tick.py`: `tick_sec=0.5` → телеметрия 20/10с ~ 2 Гц, heartbeat 2/10с ~ 0.2 Гц).

**Последствия:**
- Частота телеметрии управляется контрактом (boot + runtime `telemetry.reconfigure`), а не хардкодом — finding D закрыт (верхняя ступень лестницы стала управляемой).
- health/observability/GC остаются на каденции `heartbeat_interval` (сгруппированы с heartbeat-сообщением) — их частота НЕ меняется при подъёме телеметрийного тика (нет scope-creep).
- Reversible: yes — `tick_sec=None` возвращает прежнее поведение целиком; откат правки локален в `heartbeat/`.
- Risk: low — liveness-инвариант под тестом; backward-compat (tick_sec=None) характеризован; `GATED_METRICS` из configs не выносился (цикл-риск Task 2.3 не тронут — `capped_metrics` живёт в heartbeat-слое, где оба импорта уже есть).

## ADR-PM-017: центральный троттл — IPC-предохранитель, publisher-gate — единственный авторитет частоты

**Статус:** принято
**Дата:** 2026-07-16
**Refs:** plans/telemetry-coherence-remediation.md (Task 1.3 + Task 1.4 Amendment), ADR-PM-016 (тик публикации), telemetry-publish-control.md (residual #6, finding D вторая половина)

**Контекст:** Частотная лестница телеметрии имела ДВА авторитета с равными дефолтами: publisher-gate процесса (`telemetry.publish`, per-метрика `interval_sec`, дефолт 1.0с) и центральный `ThrottleMiddleware` оркестратора (`_default_throttle_rules`, fps/latency/… = 1.0с). Поднятие частоты метрики через publisher (напр. `interval_sec=0.2`) МОЛЧА гасилось второй ступенью: троттл 1.0с > 0.2с → апдейты придерживались, эффективная частота в дереве StateStore не росла (residual #6 — «две плоскости с равными дефолтами каскадируют»; вторая половина finding D — «поднять частоту нельзя ни одной ручкой control-plane»). Central-троттл, задуманный как IPC-страховка (не перегружать StateStore/IPC), де-факто стал вторым авторитетом каденции.

**Решение:** Central-троттл понижен до роли ЧИСТОГО IPC-предохранителя от СБОЙНОГО публикатора; единственный авторитет частоты — publisher-gate. Два механизма:
1. **Дефолт заведомо мягче тика** (`manager_setup._default_throttle_rules`): все дефолт-правила на единый мягкий `_SAFETY_INTERVAL_SEC = _MIN_PUBLISHER_INTERVAL_SEC (0.1с) × _THROTTLE_SAFETY_MULTIPLIER (0.5) = 0.05с` — заведомо НИЖЕ минимального осмысленного интервала публикации. Легитимное поднятие частоты через publisher доходит до дерева без среза; троттл срабатывает лишь на публикатор, шлющий БЫСТРЕЕ собственной декларации (реальный сбой, потолок ≈20 Гц). Прежние жёсткие 1.0/2.0/5.0с (совпадавшие с publisher-дефолтом) убраны.
2. **«No silent caps» при явном конфликте** (`telemetry_reload.detect_throttle_caps`, вызывается в `ProcessManagerProcess._cmd_telemetry_broadcast`): если оператор ВРУЧНУЮ задал строгое central-правило и поднимает publisher-частоту НИЖЕ него, троттл срезал бы поднятие → вместо тихого среза возвращается явный флаг `capped_by_throttle: {metric: {publisher_interval_sec, throttle_interval_sec}}`. Инициатор (backend_ctl/GUI) видит потолок и осознанно ослабляет central-правило (`telemetry_set plane=throttle`). Сопоставление метрика→central-правило — по СУФФИКСУ паттерна (`processes.**.state.fps` → метрика `fps`), чтобы framework не хардкодил layout дерева прототипа.

**Rejected — auto-relax** (автоматически ослаблять central-правило под publisher-дельту через `update_rule`): отвергнут. (1) Прячет страховку: publisher МОЛЧА переписал бы операторский предохранитель — сбойный публикатор, декларирующий крошечный `interval_sec`, авто-снял бы защиту, ровно ту, ради которой троттл сохранён (Out of scope Task 1.3: «не удалять центральный троттл — остаётся IPC-страховкой»). (2) Молча отменяет ОСОЗНАННУЮ операторскую настройку строгого правила. `capped_by_throttle` держит обе плоскости authoritative-и-видимыми: страховка нетронута, конфликт виден. Дефолт-мягкость (механизм 1) уже обеспечивает «частота реально растёт» в дефолтном сценарии (главный acceptance) без жертвы страховкой — auto-relax не нужен для этого.

**Критический инвариант (оба пути + дефолт-сценарий):** central-троттл НИКОГДА не отменяет молча
поднятие частоты — ни на fan-out-пути (`telemetry.broadcast`, `process="all"`), ни на адресном
per-process (Task 1.4, см. Amendment ниже). Оба идут транзитом через PM (держатель central-
троттла), поэтому на обоих `detect_throttle_caps` работает: либо дефолт мягче публикатора (частота
растёт), либо оператор получает `capped_by_throttle` (видит потолок). Ни одного тихого no-op.

**Последствия:**
- Publisher-gate — единственный авторитет каденции; троттл лишь страхует от runaway (residual #6 закрыт **не полностью — см. амендмент ниже**).

**Амендмент (2026-08-07, Ф8.2 → ADR-SS-021):** формулировка «residual #6 закрыт» была верна для
ДЕФОЛТОВ и неверна для механизма. Механизм 1 (дефолт мягче публикатора) снял каскад в дефолтном
сценарии, но сам троттл продолжал резать по РАЗНОСТИ показаний часов, поэтому публикатор,
работающий ровно на пределе ручного central-правила, терял половину записей — и терял молча,
потому что механизм 2 (`detect_throttle_caps`) сравнивает строго `>` и на равных интервалах не
срабатывает. Закрыто в `ThrottleMiddleware`: допуск считается по фиксированной сетке
`floor(now / interval)`. **`detect_throttle_caps` при этом не менялся** — после правки зоны
ответственности перестали перекрываться: сетка отвечает за `T ≤ P`, детектор за `T > P`.
Расширение условия детектора (`>=` или порог с запасом) рассмотрено и отвергнуто — обоснование
и замеры в ADR-SS-021.
- Дефолт-троттл больше не режет current-рецепты (публикуют на 5с-тике — 0.05с предохранитель им не мешает; характеризация в `test_integration.py`).
- Reversible: yes — значения дефолтов и helper локальны; откат тривиален. Risk: low — сквозной store-gate тест доказывает рост частоты; `detect_throttle_caps` read-only (троттл не мутирует).

**Amendment (Task 1.4, 2026-07-17) — Known-gap закрыт, вариант (а) «перехват в PM»:** адресный
per-process `telemetry.reconfigure` больше НЕ уходит от driver'а ребёнку напрямую — он тоже идёт
транзитом через PM: `driver.telemetry_reconfigure(process=X)` → `telemetry.broadcast` c
`data["target"]=X`. PM детектит `capped_by_throttle` СВОИМ `resolve_store_throttle(self)` (тем же,
что на broadcast-пути) и форвардит `publish` ОДНОМУ ребёнку через `_send_child_command`
(`comm.send_to_process`); `throttle`-плоскость применяется центрально (троттл оркестратор-глобален,
`target` её не касается). Прежний прямой driver→child путь ретрополнен — на нём cap был
принципиально не детектируем (`resolve_store_throttle` на ребёнке всегда `None`). **Trade-off:**
адресный путь стал fire-and-forward — per-child `applied` больше не возвращается (охват `reached`
0/1 вместо него), т.к. синхронный сбор ответа ребёнка в хендлере PM заблокировал бы
message_processor (тот же дедлок, что в `driver.capabilities`). Факт применения смотреть по
`effective_hz` в дереве. **Rejected — вариант (б) «явный отказ»** (адресный raise возвращает
error «используй process=all»): отвергнут — не разблокировал бы per-process крутилку Фазы 4 (она
как раз про адресное поднятие частоты одному процессу), ради которой Task 1.4 и делалась.

## ADR-PM-018: Управляемая публикация телеметрии — errors always-on, logs/stats/telemetry управляемо у источника

**Статус:** принято
**Дата:** 2026-07-17
**Refs:** plans/telemetry-publish-control.md, ADR-PM-016, ADR-PM-017, ADR-CRM-006

**Контекст:** Владелец хотел задавать частоту публикации per-параметр/группу и вкл/выкл, менять это
в рантайме (конфиг ИЛИ backend_ctl), управляя «через statistics manager», чтобы не грузить систему.
Разведка (`telemetry-publish-control.md`, Context) вскрыла три факта: (1) существовавший per-путь
троттл (`build_throttle_rules`) был de-facto no-op на телеметрию — `ThrottleMiddleware.before_merge`
не был переопределён, а телеметрия едет через `proxy.merge` (heartbeat self-publish), не `before_set`;
(2) телеметрия НЕ идёт через `StatsManager` — тот пишет в локальные каналы, remote-транспорта в
дерево StateStore у него нет (см. docs/claude/memory/_archive/project_telemetry_self_publish.md) — публикация fps/latency/hz
всегда шла self-publish'ом из heartbeat; (3) следовательно «управлять через stats manager» не может
означать «пустить данные через stats manager» — это дублировало бы уже работающий канал доставки;
управлять нужно было ДРУГИМ — плоскостью конфигурации, размещённой рядом со stats/observability-
настройками, а данные оставить на heartbeat-канале.

**Решение:**
1. **Принцип:** ошибки — всегда (always-on, не конфигурируются); логи/статистика/телеметрия —
   управляемо (вкл/выкл + частота), декларативно из конфига, у ИСТОЧНИКА данных (publisher-gate внутри
   heartbeat, не в отдельном стоке), изменяемо в рантайме тем же путём, что и boot.
2. **Разделение «плоскость управления» vs «канал данных»:** тумблеры/частота живут в
   stats/observability-конфигурационной плоскости (`TelemetryPublishConfig`, framework schema), но
   сами данные телеметрии по-прежнему едут heartbeat self-publish'ом (`build_worker_telemetry` →
   `proxy.merge`) — НЕ через `StatsManager`-транспорт, которого для этого не существует.
3. **Framework-first:** контракт `TelemetryPublishConfig`, publisher-gate (`TelemetryGate` в
   `heartbeat/telemetry.py`), рантайм-команды (`config.reload`, backend_ctl `telemetry.reconfigure`/
   `telemetry.set`/`telemetry.broadcast`) и fan-out — целиком во `process_module`/`state_store_module`/
   `process_manager_module`/`backend_ctl`. Прототип задаёт только значения (`system.yaml`/рецепт) и
   GUI-контролы (Task 4.1) — управляемую публикацию получает даром.
4. **Две плоскости троттла, одна главная:** publisher-gate (per-process, ГЛАВНЫЙ рычаг — что считать/
   публиковать и как часто) + центральный `ThrottleMiddleware` (оркестратор, вторая линия — IPC-
   страховка от сбойного публикатора). Роли не симметричны и не заменяют друг друга.

**Связь с ADR-PM-016/017 (не дублируется здесь):** ADR-PM-016 развёл частоту heartbeat-СООБЩЕНИЯ
(liveness, неизменна) и частоту телеметрийного ТИКА (`publish.tick_sec`, управляема). ADR-PM-017
понизил центральный троттл до роли чистого IPC-предохранителя (дефолт заведомо мягче любого
осмысленного publisher-интервала) и сделал publisher-gate единственным авторитетом каденции, добавив
явную видимость конфликта (`capped_by_throttle`) вместо тихого среза; Amendment Task 1.4 закрыл
адресный per-process путь тем же механизмом через ProcessManager.

**Известный residual (сознательный known-gap, не закрыт этим ADR):** две плоскости троттла с равными
дефолтами каскадируют — центральный троттл как НЕЗАВИСИМЫЙ потолок поверх publisher-gate может молча
отменить попытку ПОДНЯТЬ частоту через publisher при равных интервалах, плюс двойное прореживание
искажает эффективную частоту на фазовом рассогласовании двух `monotonic`-часов. ADR-PM-017 смягчил
дефолтный сценарий (дефолт-троттл 0.05с — заведомо ниже публикаторского), но при РУЧНОМ строгом
central-правиле остаточный каскад возможен; текущая мера — не автоматическое разрешение конфликта, а
ВИДИМОСТЬ (`capped_by_throttle` прокидывается до backend_ctl/GUI, Task 3.2/4.1) и явная фиксация в
docstring `telemetry_set`: троттл = ceiling, publisher = floor-внутри-ceiling. Направление фикса на
будущее (вне объёма этой задачи): при активном publisher-gate на метрику ослаблять/снимать
соответствующее central-правило для НЕЁ, делая publisher единственным авторитетом без исключений —
не сделано, т.к. требует связывать per-метрика publisher-состояние с central-правилами по glob-паттерну
(риск скрытой сложности ради редкого ручного кейса).

**ЗАКРЫТО 2026-08-07 — ADR-SS-021, и не тем способом, который здесь предсказан.** Три поправки
к абзацу выше, каждая воспроизведена запуском:

1. **Заявленная мера не покрывала названный случай.** Абзац называет каскад «при равных
   интервалах» и объявляет действующей мерой видимость через `capped_by_throttle`. Но
   `detect_throttle_caps` сравнивает строго (`throttle > publisher`) — ровно при равенстве
   флага НЕТ. Документация обещала сторож, которого в этом случае не существовало.
2. **Причина названа неверно.** «Фазовое рассогласование двух `monotonic`-часов» — часы здесь
   ОДНИ (`ThrottleMiddleware._now`). Настоящая причина: скользящее окно меряет РАЗНОСТЬ двух
   показаний и потому зависит от их разрешения, а `time.monotonic` на Windows —
   `GetTickCount64()` с шагом 15.625 мс. Промежуток 50 мс читается как 46.875 мс → запись
   отбрасывается. Замер: 33 из 60 при `T == P`, 60 из 60 при `T == 0.9P`.
3. **Направление фикса выбрано другое.** Предложенный здесь путь (ослаблять central-правило
   под активный publisher-gate) отвергнут вместе с `auto-relax` из ADR-PM-017 — он прячет
   операторскую страховку. Вместо этого исправлен сам механизм окна: троттл считает окна
   фиксированной сетки, а не разности. Тогда предохранитель прозрачен для трафика на своём
   пределе и ниже, а детектор остаётся строгим и отвечает только за `T > P`. Зоны перестали
   перекрываться — дыра на стыке исчезла вместе с перекрытием, а не была заклеена третьей
   редакцией предупреждения.

Плоскостей по-прежнему две, и это НЕ два авторитета одной величины: publisher задаёт каденцию,
троттл ограничивает потолок IPC. Подробности, замеры и отвергнутые альтернативы — ADR-SS-021.

**Последствия:**
- Архитектурные изменения: framework получил полный контур управляемой публикации — schema →
  publisher-gate → hot-reload → backend_ctl-команды → fan-out; любое приложение на фреймворке получает
  это бесплатно, задавая лишь значения.
- Миграция: не требуется — все механизмы аддитивны с backward-compat дефолтами (отсутствие секции
  `telemetry` → прежнее поведение целиком, `tick_sec=None` → прежний heartbeat-тик).
- Ограничения: errors остаются неконфигурируемыми (always-on) — ни один путь конфигурации не должен
  получить возможность выключить error-репортинг; central-троттл не заменяет publisher-gate как primary
  control и не должен обрастать per-метрика логикой (это утекло бы обратно в publisher-плоскость).
- Известные риски: residual двух плоскостей троттла (см. выше); рантайм-дельта телеметрии теряется при
  hot-swap рецепта (пересозданный процесс берёт boot-конфиг) — задокументировано в плане как отдельный
  low-priority follow-up, не решается этим ADR.

## ADR-PM-019: Оптовый ключ рецепта не адресует оркестратора; имя оркестратора — константа цепочки слоёв

**Статус:** принято
**Дата:** 2026-07-29
**Refs:** plans/observability-unified-routing.md (Task 5.13), ADR-CRM-006, ADR-PM-016

**Контекст:** Оркестратор (`ProcessManager`) поднимался на голых дефолтах L0 — `INFO` и
`log_directory=None` — при `system.yaml`, говорящем `WARNING`. Корень оказался общим у двух симптомов
(«дети WARNING, PM INFO» и пустой каталог логов у PM): ассемблер раскладывает слои в
`proc_dict["managers"]` только ДОЧЕРНИМ процессам, а bundle оркестратора ключа `managers` не несёт
вовсе (`spawner`). Воспроизводилось без рецепта, одним `system.yaml`.

Починив доставку, пришлось ответить на вопрос, которого до этого не существовало: **действует ли
`defaults:` рецепта на оркестратора?** Рецепт описывает КОНВЕЙЕР, а оркестратор — не его звено:
он живёт дольше рецепта, переживает switch и обслуживает все конвейеры по очереди. Оптовый ключ,
задуманный как «накрыть все процессы обработки», накрыл бы заодно и того, кто этими процессами
управляет — включая случай, где оператор ставит `DEBUG` на конвейер и получает `DEBUG` в журнале
оркестратора, где его никто не ждёт.

**Решение:**
1. **`defaults:` (и его короткая форма — ключи прямо в секции) на оркестратора НЕ действуют.**
   Единственный способ адресовать его из рецепта — назвать поимённо в
   `observability.processes.ProcessManager`. Объём исключения — весь `defaults` целиком, включая
   не-глушащие ключи: правило «оптовое не для оркестратора» должно быть одним, а не списком исключений
   из исключения.
2. **Правило живёт ВНУТРИ `resolve_recipe_section`**, а не параметром у вызывающих. Call-sites пять,
   и три из них исполняются внутри процесса (boot, `config.reload`, конверт switch'а) — параметр
   у вызывающих дал бы `effective`, зависящий от того, какой путь стрелял последним. Аварийный выход
   есть и он явный: `include_defaults=True` возвращает прежнюю семантику.
3. **Асимметрия наблюдаема снаружи:** `introspect.observability` отдаёт `layers.recipe_defaults_applied`
   (`False` у оркестратора, `True` у остальных), и флаг вычисляется той же функцией, что и резолв.
   Иначе «почему у меня не DEBUG» осталось бы без ответа, а расхождение флага с поведением — возможным.
4. **Имя оркестратора — константа `ORCHESTRATOR_PROCESS_NAME`** в `configs/observability_layers.py`
   (самый нижний модуль, которому имя нужно; обратное направление дало бы цикл
   `process_module` ← `process_manager_module`). Она покрывает цепочку «спавн + слои», где имя раньше
   было тремя расходящимися литералами. Адресные дефолты `StateProxy`/`RouterManager.relay_hub`/
   GUI-моста НЕ сводятся к ней сознательно: там имя — контракт АДРЕСАЦИИ, независимый от контракта
   сборки, и одна константа связала бы два несвязанных решения.

**Rejected — «оптовое действует, а PM исключается фильтром глушащих ключей»:** отвергнуто — превращает
одно правило в список (какой ключ считать глушащим?), и список расходится с реальностью на первом же
новом ключе схемы.
**Rejected — «параметр `include_defaults` обязателен у каждого вызывающего»:** отвергнуто — см. п.2,
даёт `effective`, зависящий от порядка вызовов.
**Rejected — «отдельная секция `observability.orchestrator:`»:** отвергнуто — вторая форма записи для
того же смысла; `processes.<имя>` уже существует и работает, а новая секция потребовала бы своего
резолва, своего провенанса и своей ветки в спутнике.

**Последствия:**
- Приложение на фреймворке получает предсказуемый журнал оркестратора из `system.yaml` без единой
  строки кода; рецепт может поднять оркестратору уровень, но только назвав его.
- Ограничение: процесс, названный `ProcessManager` и НЕ являющийся оркестратором, получит исключение.
  Это цена спецслучая по имени, принятая сознательно: имя уже входит в дисковый контракт
  (`observability.persist` пишет спутник по `svc.name`), и структурного признака «я оркестратор»
  на момент резолва секции не существует.
- Миграция не требуется: рецепты без `processes.ProcessManager` меняют поведение только в ту сторону,
  где оркестратор перестаёт молча наследовать конвейерный `defaults`.

## ADR-PM-020: Молчащие слои наблюдаемости не дают повода трогать менеджеры

**Статус:** принято
**Дата:** 2026-07-29
**Refs:** plans/observability-unified-routing.md (ревью Task 5.13), ADR-PM-019, ADR-CRM-006

**Контекст:** Финальное ревью 5.13 нашло одно правило, живущее тремя редакциями. `expand_observability({})`
возвращает не пустой словарь, а ПОЛНЫЙ набор дефолтов L0. Наложенный на готовую секцию менеджеров, он
затирает то, что пришло другим путём и слоями не описано. Три адресата обходились с этим по-разному:

* generic-дорога (`assemble_proc_dicts`) проверяла молчание слоёв и секцию не трогала;
* прикладная (`BlueprintAssembler`) накладывала безусловно — у процесса с молчащими слоями появлялась
  секция `managers`, целиком собранная из дефолтов L0;
* пересборка на boot (`_apply_boot_observability_layers`, ADR-PM-019) читала «секция менеджеров пуста»
  как «менеджеры не настроены» — что не следует: во фреймворке-конструкторе встройщик вправе собрать
  `LoggerManager` программно и секции не заводить.

Расхождение было латентным ровно потому, что в прототипе `system.yaml` всегда несёт секцию
`observability`, а значит слои никогда не молчат.

**Решение:**
1. **Молчание слоёв означает «решает нижний», а не «сбросить к дефолтам».** Предикат один —
   `layers_are_silent(layers)`; продакшн-адресатов **два** — общий шов раскладки `apply_layers_to_proc_dict` (обе дороги сборки) и пересборка на boot, и оба спрашивают его. (Было записано «три» — по числу дорог ДО их сведения в один шов; сверено с кодом 2026-08-02.)
2. **Раскладка «слои → менеджеры» — один шов `apply_layers_to_proc_dict`** на обе дороги сборки. При
   молчащих слоях proc_dict не мутируется вовсе. Цена нарушения — не «лишний ключ»: к моменту вызова
   секция `managers` уже собрана `managers_from_log_dir` (каталог логов, пути файлов, уровень из
   `INSPECTOR_LOG_LEVEL`), и наложение `expand_observability({})` молча возвращает уровень из
   окружения к дефолту L0. Проверено литералом в страж-тесте, а не рассуждением.
3. **Пересборка на boot требует ДВУХ условий:** секция менеджеров пуста И слои непусты. Первое без
   второго тихо отменяло бы программную настройку встройщика.
4. **Отказ чтения секции менеджеров слышен.** Он выбирает консервативную ветку (пересборку не делать),
   то есть меняет поведение — проглоченный молча, оставлял бы процесс на дефолтах L0 без причины
   в журнале.

**Rejected — «свести две дороги сборки в одну»:** отвергнуто — прикладная несёт app-специфику
(per-category defaults, telemetry), которой generic не знает; сводить надо было не дороги, а ОБЩЕЕ
правило. Паритет раскладки закреплён стражем `test_assembly_roads_agree` в тестах прототипа (фреймворку
запрещено импортировать прототип, поэтому сверка живёт на нижнем слое).

**Последствия:**
- Встройщик фреймворка может настроить менеджеры программно и не заводить секцию конфига — его решение
  переживёт boot.
- Ограничение: `layers_are_silent` судит по РЕЗОЛВУ слоёв. Слой, задающий ключ значением, равным
  дефолту L0, молчащим не считается — и это правильно: «задано явно» и «не задано» различимы в
  провенансе, и различие сохраняется.

## ADR-PM-021: Спутник рецепта не входит в базу слоя L2 — только поверх неё

**Статус:** принято
**Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md (сквозное ревью Ф5, блокер ФР-3 / находка X2-1),
ADR-PM-019, ADR-PM-020

**Контекст:** Слой L2 процесса собирается из двух источников — БАЗЫ (долька самого рецепта, её кладут
ассемблеры в `proc_dict["config"]["observability_override"]`) и спутника рецепта
(`<recipe>.observability.yaml`, machine-owned, его пишет `observability.persist`). Task 5.13 свела
«спутник поверх рецепта» к шву `merge_companion_over` и позвала его из трёх мест ПРИКЛАДНОЙ дороги:
boot (`launch.py`), пересборка switch'а (`orchestrator_hooks`), конверт switch'а
(`_recipe_layer_payload`). Все три мержили спутник в СЕКЦИЮ рецепта — то есть в базу, и до резолва по
именам. Generic-дорога (`app_module.SystemBuilder`) спутника не мержила вовсе.

Асимметрия наблюдалась только на снятом ключе. Слой заменяется целиком, а база — нет: она живёт в
конфиге процесса и переживает пересборки. Значит ключ, снятый оператором из спутника, на прикладной
дороге оставался в базе НАВСЕГДА, а на generic честно возвращался к значению рецепта. Пока спутник жив,
обе дороги дают одинаковый результат — поэтому дефект не имел симптома. Комментарий в
`builtin_commands` («спутник сюда не пишется намеренно — иначе снятый из него ключ въехал бы в базу и
не исчез бы уже никогда») описывал ровно этот инвариант, и он был нарушен на главной прод-дороге.

Вторым, тихим следствием секционной гранулярности было нарушение самого правила «спутник сверху»:
`defaults` спутника проигрывал `processes[<имя>]` рецепта, потому что мерж шёл ДО резолва.

**Решение:**
1. **База слоя L2 не содержит спутника ни на одной дороге.** Ассемблеры, конверт switch'а и
   `orchestrator_observability_config` работают с сырой секцией РЕЦЕПТА. Контракт
   `orchestrator_observability_config` («секция, уже смерженная со спутником») отменён и переписан.
2. **Наложение спутника — один шов `observability_companion.compose_over_base`,** и он исполняется
   ПОСЛЕДНИМ у каждого потребителя: у ребёнка на старте (`_apply_boot_observability_layers`) и в ветке
   switch'а/refresh `config.reload`, у оркестратора — в `_compose_own_recipe_layer`. Гранулярность —
   уже разрешённая per-process долька с обеих сторон, поэтому направление «спутник сверху» держится и
   для `defaults` спутника.
3. **Секционный шов `merge_companion_over` удалён.** Оставленный без вызовов, он был бы приглашением
   повторить дефект: его семантика — ровно то, чего делать нельзя.
4. **Громкий отказ на битом спутнике остаётся ровно в одной точке — `SystemBuilder.build()` прототипа**
   (читает файл и не глушит исключение). Каждый процесс дальше обязан ошибку проглотить в журнал:
   падать на старте из-за спутника ему нельзя, а switch не имеет права ронять живую систему.
5. **Нормализация пустой секции конверта названа явно.** `None` («рецепт переехал, слой не трогать») и
   `{}` («новый рецепт молчит» → снять прежний слой) различаются у получателя; прежде нормализацию
   делал `merge_companion_over` побочным эффектом.

**Rejected — «домержить спутник и на generic-дороге» (сойтись в другую сторону):** отвергнуто — это
починило бы паритет и закрепило дефект: снятый ключ перестал бы исчезать у всех. Паритет здесь не цель,
а следствие правильного правила.

**Rejected — «оставить `merge_companion_over` под стражами, но без вызовов»:** отвергнуто — мёртвая
публичная функция, чья семантика и есть дефект. Её юнит-тесты переписаны на `compose_over_base`.

**Последствия:**
- Ключ, снятый из спутника, возвращает значение рецепта на ОБЕИХ дорогах и на всех трёх путях
  (boot, switch, live-refresh). Пока спутник жив, действующий слой не изменился ни на бит.
- `defaults`, дописанный в спутник руками, теперь побеждает `processes[<имя>]` рецепта — как и
  заявляло правило «спутник новее». Прежнее поведение прикладной дороги было обратным.
- Ограничение (резидуал, вне ФР-3): L2-watcher оркестратора применяет ФАЙЛ СПУТНИКА как весь слой L2
  (`make_observability_on_reload` с `layer=recipe`), то есть на правку спутника оркестратор теряет
  собственную дольку рецепта. Дефект предсуществующий и от базы не зависит.

---

## ADR-PM-022: Ссылки без приёмника проверяются в шве сборки слоя L2, а не у каждой дороги

**Статус:** принято
**Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md (сквозное ревью Ф5, блокер ФР-2 / находка C-4-1),
Task 5.5, ADR-PM-021

**Контекст:** Task 5.5 завела проверку ссылок наблюдаемости, за которыми нет приёмника
(`unknown_observability_refs`): `channels: {messages_fil: {enabled: false}}` адресует канал, которого
нет, и до 5.5 стоил ровно ничего. Проверка была написана ВНУТРИ ветки `config.reload`, там же, где
считался каталог известных имён и формировалась громкая строка. Тем самым она стала свойством ОДНОЙ
дороги, а не свойством слоя.

Тело в слой L2 кладут пять дорог. Проверены были две — inline-ручка оператора (отказ) и файл L1
(громко). Три остальные молчали: конверт switch'а, перечитка спутника по команде
(`observability_recipe_reload`) и подхват спутника на boot. Живое репро: конверт switch'а с опечаткой
`messages_fil` → `success=true`, `unknown_refs` в ответе нет, громких строк ноль.

Замыкала круг связка с `observability.persist`. Пульт сохраняет слой сессии в спутник; ключ на СНЯТЫЙ
канал там законен (снятый приёмник остаётся в конфиге, и `{enabled: true}` про него — возврат, а не
опечатка), но ключ на НЕСУЩЕСТВУЮЩИЙ канал сохраняется ровно так же. На следующем старте он въезжает
тихой дорогой — опечатка, увековеченная машиной в machine-owned файле, который человек не читает.

**Решение:**
1. **Правило — одно, и оно в `observability_refs`:** `unknown_refs_for(svc, section)` (каталог имён
   живого процесса + сироты) и `report_unknown_refs(svc, section, source=...)` (то же плюс громкая
   строка). У вызывающего остаётся только выбор политики, не расчёт.
2. **Точка вызова для живого процесса — шов сборки слоя, `compose_recipe_layer`.** Ровно три дороги
   кладут тело в L2 у процесса, и все три собирают это тело ею: конверт switch'а, перечитка спутника,
   boot. Функция возвращает третьим значением сироты, то есть собрать слой L2, не узнав про них,
   больше нельзя. Оркестратор идёт мимо (база у него из конверта, а не из конфига — см. ADR-PM-021),
   поэтому в `_compose_own_recipe_layer` то же правило зовётся явно.
3. **Политика по дорогам не меняется:** отказывает ровно inline-ручка (имя написано руками, узнать об
   опечатке через час по отсутствию логов дороже, чем сейчас). Все остальные применяют остальное и
   говорят вслух: отказ на них означал бы, что опечатка в machine-owned спутнике валит switch рецепта
   или старт процесса.
4. **Пустой каталог = молчание, а не «всё сироты».** Каталога нет у процесса, которому менеджеров не
   собирали вовсе (тот же случай, что стережёт `layers_are_silent`, ADR-PM-020); сравнение с пустым
   множеством объявило бы опечаткой каждое имя подряд.

**Rejected — «позвать проверку в каждой из трёх веток»:** отвергнуто. Именно так и появился ФР-2:
проверка стояла там, где её написали, и следующая дорога оказалась тихой. Три вызова стали бы четырьмя
на первой же правке, и одна снова была бы забыта.

**Rejected — «проверять внутри `replace_layer` / `apply_observability_layers`»:** отвергнуто. Оба
исполняются на КАЖДОЙ пересборке (её вызывает любая ручка оператора), а слой с опечаткой живёт до
следующего switch'а: одна и та же строка печаталась бы снова и снова, и громкость выродилась бы в фон.
Проверка принадлежит появлению нового тела, а не его применению.

**Rejected — «проверять в `compose_over_base` (шов ещё глубже)»:** отвергнуто. Функция чистая и
каталога имён не имеет; чтобы его получить, пришлось бы протаскивать его параметром через всех
вызывающих — то есть вернуться к «правило у каждой дороги», только длиннее.

**Последствия:**
- Опечатка в спутнике или в дольке рецепта громкая на всех дорогах: у детей — строкой и полем
  `unknown_refs` в ответе `config.reload`, на boot — строкой (отвечать некому), у оркестратора —
  строкой в его журнале.
- Имя, названное однажды, попадает в каталог процесса (`каталог = реестр ∪ конфиг`) и на следующей
  перечитке уже своё — то есть канал-сирота называется один раз на инкарнацию процесса. Свойство
  предсуществующее и одинаковое на всех дорогах; закреплено тестом, потому что иначе читается как
  отказ проверки.
- Ограничение (резидуал, тот же, что назван в ADR-PM-021): L2-watcher оркестратора применяет файл
  спутника к своим менеджерам напрямую (`make_observability_on_reload` с `layer=recipe`), мимо шва
  сборки, — эта дорога остаётся тихой у одного PM. Детям та же правка приезжает рассылкой
  `observability_recipe_reload`, то есть громкой; опечатка не теряется, но названа будет не тем, кто
  применил её первым.

## ADR-PM-023: Пустой словарь в слое наблюдаемости = ВЛАДЕНИЕ, единым примитивом resolve и provenance

**Статус:** принято
**Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md (решение владельца на гейте Ф5, Г3;
корзина 2 п.6 / находка A-A4-1), docs/reviews/2026-08-01_f5-cross-review.md, ADR-CRM-006,
Task 5.12

**Контекст:** секция наблюдаемости живёт в четырёх слоях (L0 код → L1 приложение → L2 рецепт
→ L3 сессия), и отсутствие ключа на слое означает наследование нижнего (модель 5.12).
Пустой словарь `{}` под ключом трактовался ДВУМЯ несогласованными способами:

- `resolve` накладывал слои каноническим `deep_merge`, где вложенный `{}` рекурсирует в
  `if not overlay: return base` — то есть no-op, нижний слой побеждает;
- `flatten_section` (на нём стоит `provenance`) считает `{}` ЛИСТОМ — слой владеет.

Итог (A-A4-1, воспроизведено): рецепт с `scopes: {}` поверх `system.yaml` со `scopes.SYSTEM.*` —
`resolve` отдавал scopes из приложения, а `provenance` называл владельцем рецепт. Оператор,
спросив «чей это ключ», получал имя файла, правка которого ничего не меняла.

**Решение владельца (критерий «архитектурно лучше и эффективнее»):** `{}` = **владение**.
Правило целиком: **нет ключа → наследую нижний; ключ есть, что бы в нём ни лежало
(скаляр, список, `{}`, `null`) → владею.** Способ сказать «наследую» в модели уже есть — отсутствие
ключа; если `{}` значил бы то же, было бы два способа сказать одно и ни одного, чтобы сказать
«здесь пусто, и это моё решение» (законная настройка «в этом рецепте приёмников нет»).

**Реализация — ОДИН примитив различения на всю плоскость слоёв (требование владельца):**
1. `layer_merge` (замена `deep_merge` в `resolve`) отличается от канона ровно одним: рекурсия
   только в НЕПУСТОЙ словарь поверх словаря; пустой/скаляр/список/`null` — заменяет (владеет).
   Верхнеуровневый пустой слой по-прежнему наследует (`layers_are_silent`, ADR-PM-020): пустой
   namespace нельзя объявить владением, владеть в нём нечем.
2. `provenance` считается ТЕМ ЖЕ обходом (`_overlay_owner` зеркалит `layer_merge`, листья —
   `(слой, источник)`), а не независимым плющением каждого слоя. Иначе починка одного `resolve`
   создала бы НОВОЕ расхождение: провенанс продолжал бы приписывать затенённый `{}`-ом ключ
   нижнему слою. Теперь resolve и объяснение делят примитив и разойтись не могут.

**Rejected — «глобальный sentinel `MISSING` через канонический `deep_merge`»:** отвергнуто.
`deep_merge` — общий примитив всего проекта (далеко за пределами слоёв); менять его семантику
`{}`/`null` глобально опасно и вне задачи. Плоскости слоёв нужен СВОЙ merge в любом случае
(правило Г3 отличается от канона), поэтому примитив локален для слоёв, а различение «есть
ключ ↔ нет ключа» выражается присутствием ключа (`in`), а не отдельным объектом-часовым.

**Rejected — реализовать в правиле литеральное `null → наследую`:** отвергнуто в этой правке.
Ни `flatten_section`, ни `deep_merge` сегодня так `null` не трактуют (оба — «владеет/лист»), а
слоистая телеметрия требует `publish: null → выключить gate` (ADR соседней правки A-A1-1,
«различим от отсутствия»). Реализация `null→наследую` в `resolve` заставила бы гейт никогда не
видеть `None` → потребовала бы телеметрийного исключения, то есть two-rule split — ровно то, что
Г3 устраняет. Действующее правило «ключ есть → владею» покрывает и `{}`, и `null` согласованно.

**Последствия:**
- `scopes: {}` (и любой `{}`) на верхнем слое перекрывает нижний пустым; `resolve` и `provenance`
  согласованы поkey. Непустой словарь по-прежнему мержится адресно (сосед по ключу не гибнет).
- Отсутствие ключа — единственный способ наследовать; `null` наследованием НЕ является (владеет
  значением `null`). **Поправка 2026-08-02 (ревью корзины 2, находка Ф-8):** формулировка
  решения выше сама себе противоречила — в ней стояло «нет ключа **или `null`** → наследую»,
  тогда как отвергнутая альтернатива и это следствие говорят обратное, и обратное же реализовано.
  Противоречие в ADR опаснее его отсутствия: читатель верит первой строке, а система живёт по
  третьей. Формулировка приведена к реализации.
- Тесты: `test_observability_empty_dict_ownership.py` (8), 5 слом-инъекций по прогнозу, включая
  «истинный откат примитива» (обе стороны сразу) — согласованность resolve↔provenance доказана
  тем, что её слом валит и то, и другое.

---

## ADR-PM-024: непрозрачный лист непрозрачен на ЛЮБОЙ глубине сброса, а не только на точном пути

**Статус:** принято · **Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md, docs/reviews/2026-08-01_f5-cross-review.md (находка A-A1-2 + R3b, корзина 2 п.4), `configs/observability_layers.py::_reset_keys_unrecorded` / `session_set` / `_reject_path_inside_opaque`

**Контекст — воскрешение 5.10.g на соседней развилке.** Task 5.10.g объявила
`telemetry.throttle` непрозрачным листом: он хранит правила ПЛОСКИМ словарём, где
имена-паттерны сами содержат точки (`processes.**.state.fps`). Перечислять его по
точкам нельзя — отчёт назвал бы ключи, которых в namespace не существует. Защита была
поставлена на ТОЧНЫЙ путь (`path in OPAQUE_LAYER_PATHS`), а сброс РОДИТЕЛЬСКОЙ ветки —
`config.reload {"observability_reset": ["telemetry"]}` → `session_reset_keys("telemetry")` —
спускался ниже и разрезал лист. Репро: `removed = ('telemetry.throttle.processes.**.state.fps',)`
в отчёте оператору И в записи аудита. Класс — «дефект починен на одном пути из трёх»:
правило было названо, но реализовано у одной развилки из двух.

**Решение.**

1. **Резка ветки узнаёт лист по АБСОЛЮТНОМУ имени.** `flatten_section` получает полный
   префикс пути, поэтому, спускаясь от `telemetry` к `telemetry.throttle`, видит лист как
   один атомарный ключ на любой глубине. Непрозрачность стала свойством ключа, а не
   свойством способа, которым до него дошли.
2. **Вход внутрь листа — громкий отказ (R3b).** `session_set` с дотированным путём
   ВНУТРЬ листа заводил бы в слое вложенное дерево РЯДОМ с настоящим правилом — ровно та
   порча, ради которой лист и объявлен непрозрачным. Production-вызывающих такого пути
   нет (операторские команды кладут дельту троттла листом целиком), но грабля латентна.
   Строгое `startswith(opaque + ".")`: владеть листом целиком по-прежнему можно, запрещён
   только спуск глубже него.

**Отвергнуто.** Перечислять содержимое листа с экранированием точек в именах: это
корень S1 (экранирование плоского namespace), он шире одной находки и стоит дороже —
припаркован как был. Здесь закрыт симптом там, где он воспроизводится, без расширения
скоупа.

**Границы.** Непрозрачность по-прежнему держится списком `OPAQUE_LAYER_PATHS` — то есть
остаётся локальным спецслучаем, а не общим правилом языка путей. Ревью назвало это
оправданной ценой; настоящее лечение — S1.

**Доказательство.** 11 тестов: сброс родителя атомарен в отчёте и в аудите; лист
действительно снят, а не только переименован в отчёте; смешанная ветка перечисляет
`publish` по листьям и держит `throttle` целиком ОДНОЙ операцией; обычная ветка
перечисляется как раньше (регресс); возврат по сроку тоже атомарен; страж R3b с
контрастом «владеть целиком можно» и «после отказа лист не испорчен».

**Слом-инъекции: 2 из 2 совпали — со второго прогона, и расхождение первого записано.**
IA1 (резка ветки не знает абсолютного имени листа) убивает 4 теста, IA2 (страж входа
снят) — 2. Прогноз для IA1 был на 5: я ошибочно ждал смерти
`test_expire_due_of_the_opaque_leaf_is_atomic`. Он выжил, и это верно — `expire_due`
идёт по ТОЧНОМУ истёкшему ключу `telemetry.throttle`, попадает в прежнюю проверку
`path in OPAQUE_LAYER_PATHS` и до спуска по ветке не доходит. То есть этот тест —
регресс 5.10.g, а гарантию настоящего ADR он не сторожит; сторожат четыре остальных.
Ошибка прогноза в безопасную сторону, но записана: молча подогнанное ожидание
превращает инъекцию в ритуал.

**Откат.** Поведение меняется в одну сторону: отчёт и аудит называют лист вместо
несуществующих ключей; `session_set` внутрь листа теперь падает вместо тихой порчи.
Reversible: yes.

---

## ADR-PM-025: подряд идущие одинаковые записи аудита схлопываются в одну со счётчиком

**Статус:** принято · **Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md, docs/reviews/2026-08-01_f5-cross-review.md (находка A-A6-1, корзина 2 п.5; закрывает резидуал A3 задачи 5.9), `configs/observability_audit.py::record` / `_same_condition`, `managers/observability_ttl.py::sweep_session_ttl`

**Контекст — залипший отказ прятал истину.** Подметальщик TTL повторяет попытку
пересборки каждый такт (~5 с) и каждый писал свою запись аудита. Кольцо на 100 записей
выедалось за ~8.3 минуты. `session_reverts` и `ttl_report` — выборки из ТОГО ЖЕ кольца,
поэтому в инциденте становились невидимы и авто-возвраты, и авторство ключей: **следствие
вытесняло причину** ровно тогда, когда причина нужнее всего. Репро ревьюера: 1 настоящий
возврат + 100 повторов → `reverts total: 100, real(ok) visible: 0, ACTION_SET visible: 0`.

**Решение.**

1. **Схлопывание живёт в `record`, то есть у единственного писателя** (ADR-PM-016, «один
   писатель аудита»). Любой повторяющийся писатель получает правило даром; будь оно у
   подметальщика, второй такой источник завёл бы вторую копию.
2. **Схлопываются только ПОДРЯД идущие записи.** Разбавленные чужой записью — не одно
   длящееся условие, а история; слить их значило бы переставить её.
3. **Сравниваются ВСЕ поля, кроме принадлежащих самому аудиту** (`seq`, `ts`, `repeats`,
   `last_ts`, `log_failed`). Перечень «значимых» полей пришлось бы держать в аудите — то
   есть аудит знал бы про поля своих писателей, и первое же новое поле схлопывалось бы
   молча. Полное сравнение ошибается в безопасную сторону: лишнее различие схлопывание
   просто прекращает.
4. **Держим ПЕРВОЕ вхождение** (когда условие началось — для длящегося отказа информативно
   именно это) плюс `repeats` и `last_ts`.
5. **`seq` на схлопывании НЕ растёт.** На нём держится `dropped() = seq − len(ring)`:
   посчитай повтор новой записью — и счётчик отрапортовал бы вытеснение, которого не было,
   то есть соврал бы ровно там, где заведён, чтобы не врать.
6. **Подметальщик перестал писать собственную отметку времени.** Поле `at` дублировало
   `ts` самого аудита и делало каждый такт уникальным — схлопывание не сработало бы ни
   разу. Читателей у `at` не было ни одного (проверено grep'ом по репозиторию): снятие
   дубля, а не потеря.

**Цена, названная вслух.** Повтор не пишет строку в журнал процесса — он и есть тот поток
строк, ради которого схлопывание заведено. Первое вхождение объявлено громко; то, что
условие ещё держится, видно счётчиком `repeats` в readback'е `introspect.observability`.
Оператор, читающий ТОЛЬКО журнал, увидит начало отказа и не увидит, что он длится.

**Отвергнуто.** Увеличить кольцо: отодвигает переполнение, но не лечит — залипшее условие
выест любой размер. Отдельное кольцо для отказов: два кольца отвечали бы на один вопрос
по-разному, а вытеснение вернулось бы внутрь нового.

**Доказательство.** 8 юнит-тестов аудита (включая контроли на пере-схлопывание: чужая
запись между повторами прекращает его; другой текст отказа — другое условие; две РАЗНЫЕ
правки одного ключа не слипаются) + 2 теста на ПРОДАКШН-пути через настоящий
`sweep_session_ttl`. Продакшн-путь показал точнее ожидания: отказов остаётся **два**, и это
правильно — первый такт несёт истёкшие ключи («снятие не доехало»), повторы идут с пустыми
(«пересобрать всё ещё не удаётся»), это разные факты. **4/4 слом-инъекции совпали**;
прогноз IB3 поправлен после первого прогона с разбором (частичное схлопывание оставляет
~51 запись, кольцо не переполняется, и два теста про вытеснение остаются зелёными — они
сторожат вытеснение, а не правило). Инъекция IB4 (вернуть `at` подметальщику) убивает
ровно два продакшн-теста при живых юнит-тестах — доказательство, что они проверяют
продакшн-путь, а не обвязку.

**Откат.** Аддитивно: два новых поля в записи (`repeats`, `last_ts`). Reversible: yes.

---

## ADR-PM-026: машинный контекст переопределяется только ЯВНЫМ ключом — правило доведено до уровня ключа

**Статус:** принято · **Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md, docs/reviews/2026-08-01_f5-cross-review.md (находка A-A4-2, корзина 2 п.7), ADR-PM-020, `configs/observability_config.py::expand_observability`

**Контекст.** ADR-PM-020 объявил: «молчание слоёв означает „решает нижний“, а не „сбросить
к дефолтам L0“». Но молчание проверялось у СЕКЦИИ целиком (`layers_are_silent`), а внутри
секции правило было реализовано ровно для одного ключа — `log_directory` эмитится, только
если задан явно. `default_level` эмитился ВСЕГДА. Следствие: одного ключа `channels.*` в
любом слое хватало, чтобы секция перестала быть молчащей, материализованный дефолт L0
`INFO` лёг поверх уровня из `INSPECTOR_LOG_LEVEL` — а он к этому моменту уже стоял в базе
(`managers_from_log_dir`). Репро: `merged default_level: INFO (base was DEBUG)`. Класс —
тот же, что ловит вся корзина: правило названо, но живёт на одной развилке из двух.

**Решение.** `default_level` эмитится по тому же правилу, что и `log_directory`: только
когда ключ пришёл явно. «Явно» здесь не выводится из значения — у уровня нет свободного
`None`, каким располагает каталог, — поэтому спрашивается `model_fields_set`: приезжал ли
ключ вообще. Значение, СОВПАВШЕЕ с дефолтом L0, остаётся явным: намерение оператора,
написавшего `INFO` поверх `DEBUG` из окружения, — не то же самое, что молчание (то же
основание, что в ограничении ADR-PM-020).

**Границы, названные честно.** Правило доведено до уровня ключа только для `log_level`.
`errors.level` и `stats.log_level` эмитятся по-прежнему безусловно — и это пока не дефект,
а факт: машинного источника (env) у них нет, `managers_from_log_dir` их не выставляет,
затирать нечего. Появится env-источник — правило придётся распространить, и тогда
разумнее сделать его общим для всей раскладки, а не третьей копией.

**Отвергнуто.** Сделать дефолт `log_level` равным `None` в модели и резолвить ниже: это
меняет тип публичного поля конфига и его читают в нескольких местах — цена больше вопроса.
`model_fields_set` даёт ровно то различие, которого не хватало, и не трогает контракт.

**Доказательство.** 5 тестов: отсутствующий ключ не эмитится; явный доезжает; явный,
равный дефолту L0, считается явным; репро ревьюера на продакшн-форме (overlay поверх базы
из окружения) — уровень выживает; пара к нему — слой, который действительно задаёт
уровень, побеждает. **IC1 (эмитить всегда) убивает ровно 2** — совпало с прогнозом.
**IC2 (не эмитить никогда) убивает 12 при прогнозе 6:** шесть сверх ожидания — стражи
«явный уровень обязан доехать до менеджеров» в тестах verified-смены и раскладки слоёв;
я перечислял утверждения только в двух файлах. Ошибка прогноза в безопасную сторону
(гарантия охраняется шире, чем я знал), записана, а не подогнана.

**Откат.** Поведение меняется в одну сторону: частичный слой перестаёт затирать уровень,
пришедший другим путём. Reversible: yes.


## ADR-PM-027: Каталог метрик наполняется объявлениями, а не литералом (Ф8.1)

**Дата:** 2026-08-06 · **Статус:** принято

**Контекст.** Метрики publisher-gate перечислял кортеж-литерал
`GATED_METRICS = ("fps", "latency_ms", "effective_hz", "cycle_duration_ms", "shm")`
в `configs/telemetry_publish_config.py`. Завести метрику значило править файл
фреймворка — то есть конструктор требовал правки конструктора. Кортеж при этом жил на
два слоя ниже вычисления, и связь «строка каталога ↔ величина» держалась только
совпадением имени.

**Решение.** Метрика объявляется ТАМ, ГДЕ СЧИТАЕТСЯ: `declare_metric()` рядом с кодом.
Четыре собирает `heartbeat/telemetry.py`, `shm` — `process_heartbeat.py`. Каталог
отдаёт `gated_metrics()`.

**Функция, а не константа-снимок.** Реестр наполняется импортом, и снимок, взятый на
импорте `configs/`, застал бы только тех производителей, кто успел импортироваться
раньше, — каталог зависел бы от порядка импортов, ровно от чего реестр и защищает.

**Порядок — сортированный.** Каталог уезжает в readback пульта и в шаблон строк вкладки
«Процессы»; порядок, зависящий от порядка импортов, переставлял бы строки интерфейса от
запуска к запуску.

**Пустой каталог означает «судить не по чему», а не «известных нет».** Пока каталог был
литералом, он существовал всегда; теперь процесс, не считающий телеметрию, видит его
пустым законно. Без этой ветки `unknown_metrics()` объявлял бы опечаткой КАЖДЫЙ ключ.
Ветка не прикрывает настоящий промах — как только импортирован хоть один производитель,
неизвестный ключ снова слышен, и это стережёт отдельный тест.

**Правила-дефолта у метрики нет намеренно.** У лог-источника он есть, потому что модуль
знает про себя «я болтливый». Метрика такого знания не несёт: как часто её публиковать —
решение того, кто собирает систему, и оно живёт в `telemetry.publish` рецепта.

**Резидуал, названный вслух.** GUI строит строки контролов из ИМПОРТА производителей, а
не из readback `introspect_telemetry(process).gated_metrics`. Пять метрик фреймворка
доезжают (GUI импортирует их сам), а метрика, объявленная только в бэкенд-процессе,
строки не получит. До Ф8.1 каталог был литералом и такой развилки не существовало.

**Живая проверка.** `introspect_telemetry("seg").gated_metrics` на прогоне 2026-08-06
вернул все пять имён отсортированными — собранные объявлениями, без литерала.

## ADR-PM-028: Второе правило допуска — плоскость документов, адресуемая конфигом (Ф8.5, итог фазы Ф8)

**Дата:** 2026-08-09 · **Статус:** принято
**Refs:** [plans/observability-unified-routing.md](../../../plans/observability-unified-routing.md) (Task 8.5, 8.4-ADR),
[ADR-CRM-013](../channel_routing_module/DECISIONS.md) (допуск гейтится severity),
[ADR-SS-021](../state_store_module/DECISIONS.md) (троттл считает окна),
[ADR-PM-025](#adr-pm-025-подряд-идущие-одинаковые-записи-аудита-схлопываются-в-одну-со-счётчиком) (схлопывание аудита)

**Контекст.** Долговечное хранилище фреймворка принимало запись по ОДНОМУ правилу — по
важности (`tap` с `min_level="ERROR"`). Правило работает для диагностики и неверно для
записи, чья ценность важностью не выражается: «кто и когда сменил настройку» пишется на
INFO, «деталь N признана браком» — тоже. Такие записи либо не доезжали вовсе (ADR-CRM-013,
воспроизведено), либо жили в ротируемом журнале и умирали за дни вместе с диагностикой.

**Решение — второе правило допуска, выраженное СТРУКТУРНО.** У документа свой приёмник
(`IDocumentSink`, один метод `append(dict) -> bool`) и свой срок хранения per-kind по
ВРЕМЕНИ. Попадание в него от уровня не зависит вовсе — фильтра, который надо не забыть
настроить, здесь нет. Правило одно на оба рода записей: аудит и вердикты — два клиента
одного механизма, а не две дороги.

**Адресация реализации — строкой из конфига, а не импортом.** Фреймворк не имеет права
импортировать `Services` (правило слоёв 9), а живой сток ему нужен: аудит рождается внутри
его процесса. Поэтому конфиг несёт `observability.documents.factory` — import-path, который
фреймворк резолвит `importlib` и зовёт с dict'ом. Канон не новый: так же грузятся класс
процесса (`class_loader`), оркестратор (`orchestrator_class_path`) и приёмники логгера
(`register_sink_factory`). Проверка результата — СТРУКТУРНАЯ (`callable(obj.append)`), а не
`isinstance` протокола: импортировать протокол значило бы отменить всю развилку.

Отвергнуто: generic пер-процессный хук старта (слой ради одного клиента, против ADR-APP-006);
`ServiceRegistry` (хранит классы, а не экземпляры — живой сток из него не достать); переезд
плоскости во фреймворк (втащил бы SQL-стек против правила слоёв).

**Ключ читается из РАЗРЕШЁННЫХ СЛОЁВ, а не отдельным полем `proc_dict`.** Секция
`observability` уже едет к процессу целиком обеими дорогами сборки — boot и switch. Свой
плоский ключ пришлось бы класть в ДВУХ конструкторах ассемблера, и забытый второй дал бы
«дефект на одном пути из трёх»: после горячей смены рецепта плоскость молча исчезала бы.
Побочная выгода — ключ настраивается рецептом (L2) и командой (L3) наравне с уровнем лога.

**Config-owned sink vs runtime-owned подписка — разные вещи, и это решение, а не аналогия.**
Плоскость документов сшивается КОНФИГОМ на старте процесса и живёт, пока живёт процесс:
её адресат — хранилище, у неё нет отправителя, которому можно отказать, и терять её нечем,
кроме отказа БД. Live-хвост наблюдаемости (Ф5.20b, брокер 5.11) — наоборот, RUNTIME-владение:
подписчик приходит и уходит командой, его tap'ы именованы по подписчику и снимаются при
отписке. Слить их в один механизм соблазнительно и неверно: подписка обязана переживать
исчезновение подписчика, а сток — нет; подписка держит порог, у стока порога нет по
построению. Отсюда и разные точки снятия: `unwire_document_sink` зовётся на teardown
процесса, `unwire_observability_forward` — на каждой отписке.

**Сток есть у КАЖДОГО процесса, а не только у пилота hub'а.** Смена конфигурации приходит
куда угодно, поэтому аудит есть везде; hub — только у `worker_module`. Сшивка документов
вынесена из-под условия `hub is not None` осознанно и закреплена тестом на настоящем
`ProcessModule` без воркеров.

**Отказ фабрики — громкий, но не фатальный.** Процесс стартует без плоскости и пишет
WARNING с АДРЕСОМ КЛЮЧА. Молчаливый `sink is None` неотличим от «плоскость не настроена»,
то есть ровно класс «проглоченный сбой», которым фаза и занималась. Правило применено ко
ВСЕМ точкам отказа — их две (не резолвится / резолвится, но не сток); первую редакцию с
адресом в одной из двух нашёл независимый tester.

> **ОТМЕНЕНО 2026-12-02 (ADR-PM-069):** абзац ниже об уборке на такте heartbeat и о том, что своего потока не заводится.
> Уборка идёт на потоке `documents-sweep-<имя>`; пульс её не зовёт. Остальное в этом ADR в силе.

**Уборка живёт на такте heartbeat, не в своём потоке.** Такт уже идёт в каждом процессе и
уже несёт три хозяйственных дела; четвёртое стоит одного `if`, а поток стоил бы ещё одной
процедуры остановки ради операции раз в час. Срок следующей уборки ставится ДО самой
уборки: иначе отказ БД не обновлял бы дедлайн и превращался бы в поход в неё каждый такт —
сбой стал бы источником нагрузки на то, что уже сломано.

**Цена названа числами.** `append` зовётся СИНХРОННО из пути смены конфигурации. Под
конкуренцией 6 процессов-писателей: медиана 3.6 мс, p95 82 мс, max 928 мс, потерь 0 из 300
(замер воспроизведён дважды). Столько может занять `config.reload`. Терпимо потому, что
документы редки; писателя-посредника поэтому не заводится. Появится клиент с частотой выше
единиц в секунду — бюджет пересчитать.

**Что осталось за границей решения.** (1) Вердикты как второй клиент — задача 8.7; дорога
для них уже есть (`svc.document_sink`), перенос истории `action_log` — решение владельца.
(2) Соответствие словаря OTel остаётся ЗАЯВЛЕННЫМ, а не доказанным: единственная проверка
внешним потребителем (`Services/otel_export`, 8.6) отложена решением владельца 2026-08-06 —
возвращать её имеет смысл, когда появится настоящий приёмник OTLP, а не стенд ради теста.
(3) Неизменяемость документа (хэш-цепочка) — до появления регуляторного требования.

**Живая проверка (webcam_sketch, 2026-08-09).** `config.reload` с `log_level: DEBUG` на
дочернем процессе `seg` и на оркестраторе `ProcessManager` — обе формы доставки конфига;
четыре документа в `data/documents.db`, каждый называет процесс-источник. `journal_mode`
живого файла = `wal`. Рестарт `seg` (pid 24816 → 21168) документы пережили: «когда и где
включили DEBUG» отвечается ЗАПРОСОМ к плоскости, а не grep'ом по журналу. Ротация логов
документ не трогает структурно — файл БД лежит вне каталога логов.

## ADR-PM-029: Вердикт — второй клиент плоскости; дорога приложения это `ctx.write_document` (Ф8.7)

**Дата:** 2026-08-09 · **Статус:** принято
**Refs:** [plans/observability-unified-routing.md](../../../plans/observability-unified-routing.md) (Task 8.7),
[ADR-PM-028](#adr-pm-028-второе-правило-допуска--плоскость-документов-адресуемая-конфигом-ф85-итог-фазы-ф8) (сама плоскость),
[ADR-CRM-013](../channel_routing_module/DECISIONS.md) (допуск гейтится severity)

**Контекст.** Пока клиент один, «плоскость документов» неотличима от «аудит пишет в свою
таблицу»: механизм и его единственное применение выглядят одинаково. Вердикт о качестве
изделия — второй род с другим сроком (десять лет против года), другим писателем (плагин
приложения, а не фреймворк) и другой частотой (событие линии, а не смена конфигурации).

**Решение — одна дорога, `PluginContext.write_document(kind, summary, /, **fields)`.**
Второго механизма не заводится: сток остаётся один на процесс (`svc.document_sink`,
сшивает `wire_document_sink`), а приложение получает к нему доступ через тот же фасад,
которым уже пользуется для логов и health. Заведи приложение свой стор — писателей на файл
стало бы вдвое больше, и «один писатель на процесс» перестало бы быть правдой.

**Четыре решения, принятые по ходу.**

1. **`kind` и `summary` — позиционные (`/`), а не обычные параметры.** Прикладной словарь
   неизвестного состава — обычный способ звать эту дорогу (`write_document(KIND, s,
   **payload)`). С обычными параметрами ключ `kind` в нагрузке давал бы `TypeError`
   «got multiple values», то есть вердикт терялся бы ИСКЛЮЧЕНИЕМ на линии — хуже подмены,
   от которой защита (конверт кладётся после `**fields`) и ставилась. Найдено собственным
   тестом конверта: защита была верной, а её обход — недостижимым. `source`/`ts` оставлены
   именованными: одноимённый ключ нагрузки означает ровно их.
2. **Сборка конверта — внутри `try`.** `float(ts)` применяется к значению, пришедшему от
   приложения. Мусор в нём обязан стоить документа, а не линии.
3. **Отсутствие плоскости и отказ записи отвечают ОДИНАКОВО (`False`).** Разные формы
   отказа заставили бы клиента знать, в каком контексте он живёт. Различие возвращено там,
   где оно наблюдаемо: у ненастроенной плоскости отказов не бывает вовсе, а у настроенной
   каждый посчитан стоком (`dropped`) и назван строкой журнала.
4. **`SubPluginContext` получает `write_document` полем, а не наследованием.** Своей
   плоскости у вложенного контекста нет и быть не должно — сток это ресурс процесса.
   Дефолт отказывает; родитель пробрасывает свою дорогу явно. Без поля sub-плагин падал бы
   `AttributeError` в момент вынесения вердикта, то есть на самом дорогом пути.

**Вердикт пишется на ФРОНТЕ решения, а не на каждом кадре брака.** Дефектное изделие видно
детектору десятки кадров подряд, а `append` синхронный (медиана 3.6 мс, max 928 мс) при
бюджете кадра 16–40 мс на 25–60 FPS. Документ на каждый кадр остановил бы линию и дал бы
вместо одного решения десятки строк об одном и том же. Живой прогон подтвердил цену
буквально: **95 кадров брака → 1 документ**.

**Чего у вердикта честно нет.** Идентификатора изделия: конвейер его не несёт. `reject_seq`
— порядковый номер отбраковки в этом запуске процесса, а не номер детали, и живёт он
столько же, сколько процесс. Per-part traceability уровня MES требует внешнего
идентификатора и в объём задачи не входила. Поэтому «вердикт о качестве» здесь означает
«решение линии с порогом, по которому оно вынесено», а не «паспорт детали».

**Живая проверка (inspection_full, 2026-08-09).** 3163 инспекции, 95 отбраковок,
`verdicts_written=1`, `verdicts_unwritten=0` — через `get_stats`, то есть путь наружу
существует. В `data/documents.db` рядом с четырьмя документами аудита лежит один
`kind=verdict` с `source=robot_control` и порогом решения в payload; после смерти всех
процессов он на месте. Дефект рецепта, вскрытый этим же прогоном: маршрута
`processor→inspector` на уровне процессов не существовало при объявленном проводе портов —
`RobotControlPlugin.process` не вызывался НИ РАЗУ (`total_inspected=0` при 1772 принятых
сообщениях), и об этом никто не говорил ни строчкой.

---

## ADR-PM-030: `log_error` — строка, `health.report_error` — инцидент; вторая половина сделана правдой (C2)

**Дата:** 2026-08-09 · **Статус:** принято · **Основание:** major-1 приёмочного ревью
2026-08-09, план `plans/observability-review-remediation.md` (Task C2)

### Контекст

У плагина три дороги, которые на call-site выглядят взаимозаменяемо:
`ctx.log_error(str)`, `ctx.health.report_error(exc)` и — у фреймворковых менеджеров —
`_track_error(exc)`. Ревью считало, что первая ведёт в logger-маршрут (верно), а в файлы
`critical/errors/warnings` ведёт вторая.

**Прогон опроверг вторую половину.** `backend_ctl/probes/probe_c2_error_route.py` поднимает
настоящие `LoggerManager` и `ErrorManager` в свежий каталог и ищет маркеры по всем файлам:

```
ctx.log_error            → ['system.log']
ctx.health.report_error  → ['system.log']      ← НЕ плоскость ошибок
services.track_error     → ['errors.log']
```

`HealthState.report_error` писал через `services.log_warning` (см. `_resolve_log`), то есть
уходил в плоскость логов. Единственной дорогой в плоскость ошибок оставался `_track_error`,
которого у `PluginContext` нет вовсе. Итог: **плагин не мог попасть в плоскость ошибок
никак**, а `report_error` было названием без обязательства — ровно класс «названный
механизм ≠ обязательство».

### Решение

Вариант «б» задачи C2 — фасад разводит намерения ЯВНО, — но со второй половиной,
приведённой в соответствие с именем:

| Разъём | Смысл | Куда едет |
|---|---|---|
| `ctx.log_debug/info/warning/error/critical(str)` | диагностическая **строка** | плоскость логов |
| `ctx.health.report_error(exc, context=…)` | **инцидент** | плоскость ошибок **+** дросселированная строка в журнал **+** счётчик health/breaker |
| `ctx.write_document(kind, …)` | **решение** (вердикт, аудит) | плоскость документов |

`HealthState` получил зависимость `track` (резолв — `services.track_error` /
`_track_error`, тем же приёмом, что `log`). Инцидент отдаётся плоскости ошибок **под тем
же дросселем**, что и строка журнала (`throttle`, дефолт 5 с на пару «тип исключения +
контекст»), а счётчик health считает ВСЕ вызовы — число не теряется.

### Отвергнуто

- **Вариант «а» — дублировать `ctx.log_error` в error-маршрут.** Диагностическая строка
  («парсер не понял кадр») стала бы инцидентом, и плоскость ошибок, которая сегодня пуста,
  превратилась бы в копию `system.log`. Смысл отдельной плоскости — «инцидент», а не
  «строка с уровнем ERROR».
- **Отдавать инцидент без дросселя.** Проглоченное исключение в горячем цикле — типовой
  сайт `report_error`; «пишем каждое» сделало бы журнал инцидентов потоком. Честность
  числа обеспечивает счётчик, а не одна запись на вызов.
- **Переименовать `ctx.log_error`.** Правка call-sites плагинов вне скоупа задачи, а
  проксирование имён (`__getattr__`) превращает опечатку в молчаливый no-op (ADR-PM-029,
  тот же довод, что у явной пятёрки `log_*`).

### Последствия

- Плоскость ошибок перестаёт быть пустой по построению: `errors.log` начинает получать
  инциденты плагинов. Объём — дросселированный, но **ретеншен корневых файлов плоскости
  ошибок остаётся слепой зоной** (задача D5 плана), и это названо здесь, а не обнаружено
  потом.
- Тесты судят **маршрут** (какая плоскость приняла), а не имя вызванного метода:
  `modules/process_module/tests/test_error_route.py`, дубли плоскостей — РАЗНЫЕ объекты,
  иначе маршрут неразличим.
- Прогон-доказательство остаётся в репозитории и перезапускается:
  `python -m backend_ctl.probes.probe_c2_error_route`.

### Дополнение (Task 1.3c, Р-9/Р-10, владелец, 2026-09-01): страховка снята — дорога плагина уже починена

**ADR не отменяется — исполняется.** До этой правки на 46 живых сайтах (Task 1.3b, вердикт
report_error) страховка «`_log_error` и `report_error`/`_track_error` рядом на всякий случай»
держалась КАК ПРИВЫЧКА: сайт, не доверяя одному коннектору, звал оба. Довод исчез, а привычка
осталась — Task 1.3c закрывает именно её, машинно.

**Хронология — причина обратная тому, что писала первая редакция этого дополнения.**
Ревью (второй раунд Task 1.3c, находка M6) указало: причинность в первой редакции была
задом наперёд, и это проверено `git log`/`git show` независимо от слов ревьюера (числа не
приняты на слово):

1. **Фреймворковая дорога `_track_error` работала ВСЕГДА, включая до C2.** Прогон
   `probe_c2_error_route`, приведённый выше в этом же ADR, показывает это прямо:
   `services.track_error → ['errors.log']`. Из 19 пар, снятых Task 1.3b (`1619de79`), **12**
   были именно `_track_error` — их парность с `_log_error` не объясняется маршрутом: он не
   был сломан ни разу.
2. **2026-07-07, волна C** (`1ce288fc`/`d8d912ad`/`f617d568`) добавила **32** строки
   `report_error(` в плагинах и **ноль** строк `log_error(` тронула. То есть инцидентную
   дорогу ПРИСТАВИЛИ к уже стоявшей диагностической, а не заменили ею сломанную. Мотив —
   дословно из сообщений всех трёх коммитов: «breaker кормится только report_error —
   проглоченные ошибки без отчёта невидимы для health-плоскости». Про то, что
   `ctx.health.report_error` в тот момент сама никуда, кроме `system.log`, не доезжала, в
   коммитах волны C — ни слова: находка C2 сделана МЕСЯЦЕМ позже.
3. **2026-08-09, C2** (major-1 приёмочного ревью) обнаружил задним числом, что дорога
   ИМЕННО ПЛАГИНОВ (`ctx.health.report_error`) физически не доезжала до плоскости ошибок —
   прогон `probe_c2_error_route`: `ctx.health.report_error → ['system.log']`. С момента
   добавления волной C и до этой находки пара `_log_error` + `report_error` на ПЛАГИННЫХ
   сайтах была (пусть и непреднамеренно) единственным способом оставить след об инциденте —
   но это следствие обнаруженной задним числом поломки, а не причина, по которой пара была
   заведена. C2 маршрут починил (таблица «Разъём → Куда едет» выше).
4. **Task 1.3b (2026-08-31..09-01)** убрала саму пару на боевых сайтах, заменив ручную
   связку `should_voice → _log_error → _track_error` одним вызовом `report_error` (факт и
   голос — одной дверью, :meth:`ObservableMixin.report_error`). Страховка после C2 не
   защищала ни от чего — дорога одна, и она несёт оба обязательства сама; между C2
   (2026-08-09) и 1.3b (2026-08-31) пара стояла уже БЕЗ действующей причины, по инерции.

**Довод «компенсация сломанного маршрута» — сужен на плагинные сайты явно.** Он объясняет,
почему пара `ctx.health.report_error` + `ctx.log_error` была (задним числом) небесполезна в
окне между волной C и C2 — но не объясняет ни её появление (мотив волны C — breaker, не
маршрут), ни фреймворковые пары `_track_error` + `_log_error` (12 из 19, маршрут `_track_error`
не ломался никогда; настоящий мотив ИХ парности этим коммитом не установлен и здесь не
домысливается).

**Правило закреплено машинно (не документом).**

* Единица правила — ВЕТКА исполнения, не функция (**Р-10**). Разводят: `if.body`/`if.orelse`,
  каждый `except` одного `try` (свой, и отдельный от тела `try`), сегменты «до»/«после» раннего
  `return`/`raise`/`continue`/`break`. НЕ разводят: тело `try`, тело `with`, тело цикла,
  `else`/`finally` у `try`, `else` у цикла — поток идёт сквозь них, это одна ветка.
* **Whitelist отсутствует (Р-9).** Нарушение либо снято переносом на `report_error`, либо
  остаётся красным — исключений по имени/файлу нет.
* **Граница — тело определения самого разъёма**, `ObservableMixin.report_error`
  (`base_manager/mixins/observable_mixin.py`), структурно: (файл, класс, метод), а не
  «пропустить файл». Это не whitelist: правило про САЙТЫ вызова, а место, где обе дороги
  РЕАЛИЗОВАНЫ (факт синхронно, голос под `try`), сайтом не является.
* **Страж** — `multiprocess_framework/modules/tests/test_one_connector_per_point.py`
  (AST, все 4 слоя: `multiprocess_framework`/`Services`/`Plugins`/`multiprocess_prototype`).

## ADR-PM-031: имя ключа наблюдаемости судится на границе слоя — но только у ручки оператора

**Статус:** принято
**Дата:** 2026-08-12
**Refs:** plans/observability-roadmap.md (задача 5.4), docs/reviews/2026-08-12_observability-acceptance-f2.md
(находки Н-C/Н-D), ADR-PM-022, мерило 2 плана

**Контекст:** до этой задачи `validate_layer_section` судила ЗНАЧЕНИЯ объявленных ключей, а ИМЕНА
отдавала вердикту `config.reload` (`unknown_keys` → `verdict=failed`). Довод был записан в её
докстринге и звучал разумно: «второй предохранитель на то же место сделал бы неизвестным, который
из них держит». Приёмка F2 показала цену этого разделения на живом стенде:

```
config.reload {"observability": {"logger": {"default_level": "DEBUG"}}}
→ success=true
  session_keys=['logger.default_level']    # лёг в L3 и съел срок
  effective.logger.default_level='INFO'    # и НЕ действует
  verified={'verdict': 'failed', 'unknown_keys': ['logger.default_level']}
```

Ответ противоречил себе: верхнеуровневый `success` и вложенный вердикт в одном payload говорили
разное, а оператор читает `success`. Мерило 2 плана требует буквально: «`success` ⇔ валидно,
сохранено, действует; мусор любого рода (значение, тип, **ключ**) — адресный отказ».

**Решение:**

1. Имена судит тот же страж границы (`unknown_section_keys` внутри `validate_layer_section`), и
   отказывает он **только у слоя `session`** — то есть у ручки оператора: `config.reload` inline и
   `session_set`. Это не второй предохранитель на то же место: значение и имя — разные свойства, и
   держит их одна функция в одной точке.
2. Файл, рецепт, спутник и конверт switch'а **не отвергаются**. Политика и довод — те же, что у
   ссылок без приёмника (ADR-PM-022): отказ означал бы, что опечатка в спутнике валит switch рецепта
   или старт процесса. Их голос — запись аудита `unknown_keys` (кладёт `replace_layer` — одно место
   на все пять файловых дорог) и строка журнала «ВНЕ КОНТРАКТА (ключ есть, эффекта нет)».
3. Механизм ОДИН на две дороги: `observability_verified` теперь зовёт ту же `unknown_section_keys`,
   а не свою копию round-trip'а. Две копии разошлись бы на первом же новом поле схемы, и
   «неизвестный ключ» значило бы разное на границе и в вердикте.

**Отвергнутые варианты:**

- **Отказывать на всех слоях.** Симметрично и заманчиво, но опечатка в machine-owned спутнике
  (его пишет `observability.persist`) валила бы switch рецепта — то есть цена ошибки оператора
  переносилась бы на конвейер. Инъекция I2 проверяет, что этого нет.
- **Оставить имена вердикту и лишь громче показать `verified`.** Не закрывает мерило 2: ключ всё
  равно оседает в L3, съедает срок и не действует, а `success` продолжает означать «команда не
  упала». Разница «команда сломалась» / «команда ничего не изменила» сохранена иначе: отказ вообще
  не несёт `verified` — применять было нечего.
- **Своя таблица известных имён.** Разошлась бы со схемой на первом новом поле; round-trip через ту
  же схему, из которой считается раскладка, разойтись не может по построению.

**Названная цена и две ловушки механизма** (обе воспроизведены ДО правки и обе давали ложное «имя
незнакомо» ещё в вердикте 5.7 — то есть с отказом на границе стали бы отказом ЗАКОННОЙ правке):

- ключ `telemetry` схема наблюдаемости не знает вовсе (его содержимое судит
  `validate_telemetry_section`) — снимается до сверки. Пробел покрытия на файловой двери вскрыла
  инъекция I3: там сверщик получает тело СЫРЫМ, и без снятия объявил бы «вне контракта» каждый путь
  телеметрии;
- имя скоупа схема приводит к верхнему регистру (`scopes.system` → `SYSTEM`). Правило вынесено в
  `canonical_scope_keys` и зовётся из ОБОИХ мест (схема и сверщик), а не копируется.
- Живая цена ручки: `enable_batching` и соседи (снятые ключи батчинга) через ручку оператора теперь
  получают отказ, а не `emergency_log`-предупреждение. Для файла поведение прежнее.

**Последствия:**

- `unknown_keys` в вердикте остаётся достижимым — но только с файловой дороги, где отказа нет. Слой
  вердикта не стал мёртвым: инъекция I1 краснит 17 тестов, I7 (своя копия расчёта) — 3.
- Доказательства перезапускаются: `multiprocess_framework/modules/process_module/tests/test_layer_unknown_keys.py`
  (132 зелёных на предмете) и живой зонд `python -m backend_ctl.probes.probe_5_4_unknown_key_live`
  (22 проверки на двух адресатах: ребёнок через дорогу ПМ→роутер→процесс и сам оркестратор).
  Зонд снят красным под инъекцией I1 на боевом стенде: 14 красных из 22, ровно предсказанных.
- Прогон против боевых конфигов показал **0 ключей вне контракта** в `system.yaml` и во всех 17
  рецептах, то есть новый голос молчит на здоровой системе, а не шумит.


## ADR-PM-032: прицельная подписка на хвост сильнее оптовой, и намерение едет на проводе

**Статус:** принято
**Дата:** 2026-08-12
**Refs:** plans/observability-roadmap.md (задача 5.6), docs/reviews/2026-08-12_observability-acceptance-f2-round2.md
(блокер Н2-1, находка Н2-2), ADR-PMM-024, мерило 1 плана

**Контекст.** Подписка на живой хвост — форвардер на каждом процессе, per-subscriber. Оптовую
команду (`observability.tail.subscribe_all`) брокер оркестратора разворачивает в те же самые адресные
`observability.tail.subscribe`, поэтому процесс не мог отличить «оператор просит ЭТОТ процесс на INFO»
от «оператор просит ВСЕХ на WARNING». Побеждала последняя воля — молча:

```
subscribe(camera_0, INFO)     -> 31 запись {info}
subscribe_all(WARNING)        -> 0 записей info, {error: 6}
обратный порядок              -> 35 записей {info}       # то есть дело в порядке, а не в правиле
манифест export_subscriptions -> продолжает обещать INFO
```

Зеркальная половина (Н2-2): оптовое СНЯТИЕ (`unwatch` драйвера ходит `untail_all`) сносило прицельную
подписку, которой не создавало — воспроизведено с профилем, ни разу не включённым: 28 записей → 28.

**Решение владельца 2026-08-12 — объединение** по мерилу 1 («подписчик с level=INFO получает INFO от
каждого процесса»). Реализовано двумя частями:

1. **Намерение едет на проводе:** брокер помечает свою раздачу `scope="all"` (и подписку, и снятие, и
   адресный replay свежей инкарнации — брокер по построению держит только оптовые намерения).
   Поле объявлено в контрактах команд: при `extra="forbid"` незаявленный ключ дал бы
   `contract_violation` на каждой раздаче, а под `FW_CONTRACTS_STRICT=1` — молча дропнутое сообщение.
2. **Процесс помнит, чем задан порог** (`_observability_tail_intents`: уровень + `targeted`).
   Оптовая раздача не понижает прицельный порог и ГОВОРИТ об этом (`kept_level` / `ignored_level` /
   `reason`); оптовое снятие не трогает прицельную подписку (`removed=False`, `kept_targeted=True`).
   Понизить или снять прицельную можно тем же жестом, которым её задавали, — прицельной командой.

**Отвергнутые варианты.**

- **«Берём самый громкий порог всегда» (min по уровням).** Проще на вид, но ломает зеркально:
  оператор перестаёт уметь сделать тише тем же жестом, каким сделал громче. Пара-тест на это стоит.
- **«Последняя воля побеждает, но ГРОМКО»** (только назвать смену уровня в ответе и в манифесте).
  Вдвое дешевле, лечит молчание — но не лечит мерило 1: подписчик, объявивший INFO, продолжал бы
  получать WARNING. Названо владельцу как вариант и отвергнуто им.
- **«Одна дверь»: отклонять второго клиента** (рекомендация припаркованного плана
  `backend-ctl-review-remediation` Task 3.2) — отвергнута тем же разбором, что в ADR-PMM-026:
  ломает HTTP-мультиклиент и саму приёмку.

**Названная цена.** Атрибут намерений объявлен на уровне КЛАССА (как `document_sink`): процесс
собирают не только через `__init__` (оркестратор, тестовые стенды через `__new__`), и объявление
только в конструкторе давало бы `AttributeError` вместо работы — это вскрылось прогоном, а не чтением.
Мутаций на месте нет ни одной (только атомарный rebind), поэтому общий классовый словарь не может
стать общим состоянием двух процессов.

**Последствия.**

- Доказательства перезапускаются: `python -m backend_ctl.probes.probe_5_6_subscription_union_live`
  (6 проверок; INFO-записи 25 → 51 → 77 сквозь оптовую WARNING и оптовое снятие, при том что
  прицельное понижение и прицельное снятие гасят их насмерть) + 8 юнитов.
- **Инъекция K4 вскрыла вакуум:** снятие чтения `scope` в хендлере не красило НИ ОДНОГО теста —
  механизм был покрыт, маркер брокера покрыт, а шов между ними нет. Блокер мог вернуться молча;
  страж шва добавлен (`test_scope_all_on_the_wire_reaches_the_process_as_wholesale`).
- Побочно закрыт корень находки Н2-6: «флейк» проверки I4 зонда 5.5 был этим самым дефектом —
  `unwatch()` глушил прицельный хвост, который I4 и мерила.

## ADR-PM-033: stats-разъём плагина — четвёрка `StatsManager` дословно, и ни одного нового написания

**Статус:** принято
**Дата:** 2026-08-12
**Refs:** plans/telemetry-stage6.md (задача 1.1, этап 6 roadmap), вход C1/Ф8.3 (решение Р-2в),
ADR-PM-029 (дорога документов — образец порта), Н-6/Н-9 (уроки суб-контекста и объявления порта)

**Контекст.** Плоскость stats существовала целиком, кроме одного: **эмитента**. `StatsManager` с
окном агрегации, дорога `KIND_STATS` из hub'а в стор и хвост, вкладка «Статистика» — всё живое, а в
`IProcessServices`/`PluginContext` stats-методов не было ни одного, и 0 из ~30 плагинов могли отдать
бизнес-число. Мерило этапа 6 — «плагин отдаёт бизнес-метрику тем же жестом, что лог».

**Решение.** Узкий протокол `IPluginStatsManager` (четвёрка `record_metric`/`gauge`/`record_timing`/
`histogram`), порт `stats_manager` в `IProcessServices`, четыре метода на `PluginContext` и
`SubPluginContext`. Три вещи решены явно:

1. **Сигнатуры дословны `StatsManager`, включая единицы.** Не стиль: имя `record_metric` уже живёт в
   проекте с ДВУМЯ противоположными смыслами — у `StatsManager`/`ObservableMixin` это counter, у
   `ObservabilityHub._emit_stat` — **gauge, то есть перезапись**. Третье написание сделало бы
   расхождение вопросом времени. Совпадение сторожит не `isinstance` (у `runtime_checkable`-протокола
   он проверяет только имена и перестановку аргументов пропустил бы молча), а контракт-тест по
   `inspect.signature` против настоящего менеджера.
2. **Единица `record_timing` — СЕКУНДЫ.** Соблазн миллисекунд назван здесь потому, что тестом он не
   падает: агрегат собрался бы, а границы бакетов задачи 2.2 сложили бы все кадровые тайминги в
   первый бакет — p95 стал бы константой при зелёном прогоне. Судится числом, где единицы расходятся
   в тысячу раз (1/60 с), и читается из настоящего `StatsManager`.
3. **Ненастроенная плоскость слышима.** Возврата у метрики нет (сигнатура дословна), поэтому счётчик
   `stats.without_plane` + однократный WARNING с именем метрики и источником — её ЕДИНСТВЕННЫЙ канал
   наблюдаемости. Число выходит наружу секцией `stats` команды `introspect.observability`: у
   документов рядом есть `False`, здесь его нет, и «тихо вернули» было бы полной слепотой.

**Штамп источника.** Метрика автоматически получает тег `plugin` по имени плагина (явный тег
call-site выигрывает — та же лесенка, что у `module=` в логах). Без него две серии `frames_processed`
разных плагинов одного процесса сливаются в одну, и разошедшиеся числа выглядят как одно
правдоподобное.

**Отвергнутые варианты.**

- **Пятый аргумент `metric_type="counter"`** вместо четырёх методов — тот же выбор в двух написаниях;
  ровно так и разошлось значение имени `record_metric`. Сторожится тестом «в сигнатурах нет
  `metric_type`».
- **Второй алиас порта** (`ctx.stats`, отдельный атрибут процесса) — два имени одной дороги. Порт —
  существующий `stats_manager` процесса.
- **Писать из фасада прямо в `ObservabilityHub`**, минуя окно, — шторм стора: метрика на кадр при
  30 fps даёт строку на эмиссию, агрегация теряется. Дорога доставки — задача 2.1, и она идёт через
  снапшот окна.
- **Проксирование `__getattr__`** вместо явной четвёрки — делает ЛЮБОЕ имя существующим, то есть
  превращает опечатку в молчаливый no-op (довод уже записан у пятёрки `log_*`).

**Названная цена — числом.** Фасад добавляет **0.31–0.38 мкс** к прямому вызову менеджера с тем же
тегом (замер `TestTheCostOfTheHotPath`, 20 000 повторов, gc выключен на окно, вперемежку). Для
сравнения: отклонённая запись лога — 0.26–0.35 мкс. Отдельно измерено и названо: сам **тег** стоит
+1.15 мкс внутри `StatsManager` (мерено прямым вызовом, без фасада) — это работа с тегами в
`_merged_tags`/`_ensure_record`, не в разъёме, и она — вход для пределов задачи 2.2, а не долг 1.1.

**Последствия.**

- 33 теста (`tests/test_plugin_stats_road.py`), 10 инъекций с предсказанием: 9 совпали точно, №1
  («порт снят из протокола») дала 6 красных вместо предсказанных 2 — переименование свойства завело
  в протокол НОВОГО члена, и три проверки `isinstance` покраснели по артефакту инъекции, а не по
  сломанной гарантии. Инъекция была грубее задуманного; предсказанные два красных при этом сработали.
- Дубль `MockStatsManager` умеет отказывать (`raises=`): дубль-всегда-успех сделал бы путь «сбой
  учёта» непроверяемым, а различить его можно только по тому, что фасад сказал в журнал.
- Доставка `kind=stats` в стор и хвост здесь **не делается** — это задача 2.1 плана.

**Находка независимого тестера (42 теста от критериев приёмки, без диффа) — и она подтверждает
правило.** Заглушки `SubPluginContext` без родителя были поставлены ОДНОЙ функцией
`_noop_stat(name, value=1, tags=None)` с доводом «сигнатуры совпадают по форме». Довод неверен: у
`StatsManager` параметр таймингов зовётся `duration`, а у `gauge`/`histogram` значение обязательно и
дефолта не имеет. Плагин, звавший по эталонной сигнатуре, получал:

```
SubPluginContext().record_timing("frame", duration=0.016)
TypeError: _noop_stat() got an unexpected keyword argument 'duration'
```

То есть заглушка, поставленная РАДИ безопасности вызова без родителя, сама роняла линию. Тест автора
рядом звал заглушку **позиционно** и оставался зелёным — он подтверждал согласие автора с
собственной моделью, а не с контрактом. Исправлено четырьмя заглушками с дословными сигнатурами;
добавлены два стража (оракул сигнатур поверх дефолтов суб-контекста + вызов именованными
аргументами), инъекция «вернуть прежнюю форму» красит 4 теста поимённо — 2 авторских и 2 тестера.

---

## ADR-PM-034: под-секция телеметрии без исполнителя — отказ у ручки оператора, голос у файла

**Статус:** принято
**Дата:** 2026-08-14
**Refs:** plans/telemetry-stage6.md (задача 3.1, Ф3), ADR-PM-031 (прецедент «разный ответ по месту»),
ADR-PM-022 (ссылки без приёмника), `managers/observability_reload.py::telemetry_unaddressable`

**Контекст.** У секции `telemetry` две под-секции с РАЗНЫМИ исполнителями: `publish` применяет
`ProcessHeartbeat` (есть у каждого процесса), `throttle` — центральный `ThrottleMiddleware`, который
живёт только на оркестраторе (`resolve_store_throttle` отдаёт не-None лишь там). Присланная обычному
ребёнку под-секция `throttle` вела себя так:

```
camera_0 ← telemetry.reconfigure {"throttle": {"a.b": 1.0}}
→ success=true                       # оператор читает «команда прошла»
  applied={"throttle": false}        # …а применения не было
  session_keys=['telemetry.throttle']# слот L3 занят, дефолтный срок 300 с тикает
  правило не действует никогда
```

Ровно тот же класс, что закрыла ADR-PM-031 для имён ключей: `success` означал «команда не упала», а
не «сохранено и действует». Мерило то же — `success` ⇔ валидно, сохранено, действует.

**Решение.**

1. **Отказ ставится у ДВЕРИ сессии на адресате, и ответ разный по месту** — та же политика и тот же
   довод, что у ADR-PM-031 и ADR-PM-022:
   - `source == "inline"` (ручка оператора: `telemetry.reconfigure`, `config.reload` с inline-секцией)
     → `success=false`, `reason` называет АДРЕС («…адресуйте под-секцию процессу ProcessManager»),
     поле `telemetry_no_receiver`, и всё это **до первой записи в слой**;
   - **файл** (`config.reload` с `path` / `observability_config_path`) → применить остальное и
     сказать вслух (`telemetry_no_receiver` в ответе + строка журнала). Отказ здесь валил бы
     `config.reload` у КАЖДОГО ребёнка из-за строки `telemetry.throttle` в общем `system.yaml`, где
     она совершенно законна: её адресат — оркестратор, а читают файл все.
   - **рецепт / switch / L1-watcher голоса НЕ получили** — см. «Известный долг» ниже. Первая
     редакция этого ADR перечисляла их здесь наравне с файлом; ревью воспроизвело обратное, и
     формулировка сужена до дорог, которые страж действительно закрывает.
2. **Отказ целый, а не частичный.** Приехали обе под-секции, применима одна → отказ целиком.
   Частичное применение оставило бы состояние, изменённое командой, которая ответила «отказ»:
   откатывать нечего, и оператор не знает, что уехало. «Состояние не изменилось» обязано быть
   правдой без оговорок — иначе inline-половина правила не стоит ничего.
3. **Владение плоскостью захватывает тот, кто применил.** `layers.throttle_owned = True` переехало
   ЗА проверку получателя в `_apply_throttle_from_layers`. Прежде владение бралось по одному факту
   «в слое лежит dict», то есть раньше, чем выяснялось, что применять некому. Флаг ЛИПКИЙ: захватив
   его, слои владеют плоскостью навсегда, и истечение срока начинало бы «возвращать к загрузочным
   правилам» на процессе, где правил не было. Честный текст ответа этого не чинит — слот остался бы
   занятым, поэтому правка обязана была тронуть само присвоение.
4. **Место стража — дверь, а не применение.** Через ДВЕРИ КОМАНД телеметрия въезжает в слой тремя
   путями: `telemetry.reconfigure` и `config.reload` с одной телеметрией идут через
   `_apply_telemetry_section`, а `config.reload` с секцией `observability` рядом зовёт
   `_merge_telemetry_layer` напрямую, мимо неё. (Всего дорог в слой больше трёх — остальные
   перечислены в «Известном долге»; страж закрывает командные.)
   Страж внутри `_apply_telemetry_section` закрыл бы
   две дороги из трёх, и «отказ зависит от того, приехала ли рядом секция observability» воскрес бы
   там же, где уже воскресала проверка `telemetry_mode` (замечание 2 ревью 5.10). Поэтому проверка
   стоит рядом с `validate_telemetry_section` — там, где секция окончательно собрана (inline либо
   файл + per-process overlay) и где ещё ничего не записано.

**Ветка `publish` при `heartbeat is None` — покрыта тем же правилом, а не объявлена недостижимой.**
`_apply_telemetry_from_layers` возвращает `applied or None`, то есть при отсутствии heartbeat publish
тоже молча не применяется. В проде heartbeat строится безусловно (`process_module.py:973`), и на этом
основании ветку можно было бы объявить мёртвой — но воспроизведения «heartbeat не бывает None» у нас
нет, а `_heartbeat = None` уже используется как легитимное состояние сервиса в тестовых харнессах
(`test_observability_ttl._Svc`). Аргумент «в конструкторе создаётся безусловно» — это чтение кода
конструктора, а не наблюдаемое поведение обработчика команды, и он перестанет быть верным в тот день,
когда heartbeat станет опциональным (например, у процесса без телеметрии вовсе). Поэтому симметрия
сделана буквальной: нет исполнителя — не успех, для обеих под-секций одинаково. Цена решения названа:
на процессе без heartbeat команда `telemetry.reconfigure {"publish": …}` теперь отказывает, тогда как
раньше отвечала `success=true` ни с чем.

**Известный долг: рецепт, switch и L1-watcher въезжают в слой молча.** Найдено ревью задачи, с
воспроизведением, и записано здесь, а не замолчано. Кроме командных дорог, телеметрия попадает в слой
ещё через `replace_layer(LAYER_RECIPE)` из конверта switch'а, через перечитку спутника
(`observability_recipe_reload`) и через `replace_layer(LAYER_APP)` L1-watcher'а. Там голоса нет:

```
camera_0 ← config.reload {"observability_recipe": {"defaults": {"telemetry": {"throttle": {"a.b": 7.0}}}},
                          "observability_recipe_path": "…"}
→ success=true, telemetry_applied={'throttle': False}
  telemetry_no_receiver — поля НЕТ,  _log_error — пусто,  throttle_owned=False
```

Поведение не ухудшилось (прежний ответ `applied.throttle=False` на этой дороге сохранён), поэтому
долг, а не регрессия. Цена реальная: `defaults` рецепта по решению Р1 ИСКЛЮЧАЕТ оркестратора, то есть
`defaults.telemetry.throttle` доедет ровно до процессов, которые применить его не могут, и ни до
одного, который может. Закрывать это следует ОДНИМ местом — `_apply_telemetry_from_layers`, где
сходятся все дороги, — а не четвёртой копией стража у четвёртой двери; отдельной задачей, потому что
у watcher'а нет ответа, куда положить голос, и ему нужен свой носитель (запись аудита с `applied`).

**Отвергнутые варианты.**

- **Оставить `applied={"throttle": false}` и лишь громче документировать.** Не закрывает мерило:
  ключ всё равно оседает в L3, съедает срок и не действует, а `success` продолжает означать
  «команда не упала». Ровно тот довод, по которому этот вариант отвергнут в ADR-PM-031.
- **Отказывать на всех дорогах, включая файловую.** Симметрично, но строка `telemetry.throttle` в
  общем `system.yaml` валила бы `config.reload` на каждом ребёнке — цена конфигурации, законной для
  оркестратора, переносилась бы на всех соседей.
- **Проверять получателя внутри `_apply_telemetry_section` (единая точка применения).** Короче на
  один вызов, но закрывает две дороги из трёх: третья (`config.reload` с секцией observability)
  вливает телеметрию в слой мимо неё. Пара `test_reload_with_observability_alongside_still_refuses`
  краснеет именно при таком размещении.
- **Частичное применение с голосом на inline-двери.** Отвергнуто в п.2: команда, ответившая
  «отказ», не имеет права оставить половину применённой.

**Проверено.** Приёмка независимого тестера — `tests/test_telemetry_no_receiver_acceptance.py`
(9 тестов, до правки 5 красных / 4 зелёных, после — 9 зелёных; файл автором не правился). Опасности
механизма — `tests/test_telemetry_no_receiver_hazards.py` (14 тестов). Две инъекции с предсказанием,
обе совпали поимённо: снятие стражей у дверей → 8 красных из 14 (6 зелёных — три контроля
«получатель есть» и три проверки чистого резолвера); возврат прежнего порядка присвоения
`throttle_owned` → ровно 1 красный
(`test_telemetry_layers::test_file_road_does_not_capture_ownership_without_a_receiver`).
Корпус `process_module`: 1939 собрано / 1934 прошло до правки → 1954 собрано / 1954 прошло после.
Весь фреймворк: 8062 passed, 8 skipped.

Отдельно — восемь инъекций владельца по корпусу из 4 файлов (база 60 собрано / 60 зелёных),
предсказания записаны до прогонов, шесть первых совпали поимённо: снять inline-отказ у
`telemetry.reconfigure` → 10; снять его у `config.reload` → 4; вернуть прежний порядок
`throttle_owned` → 1; убрать голос на файловой дороге → 1; обезличить адрес в `reason` → 3;
отказывать и на файловой дороге → 1. Седьмая (срок ставится всем ключам сессии) предсказание
НЕ подтвердила — покраснел не авторский `test_refusal_neither_refreshes_nor_drops_a_neighbours_ttl`,
а существующий `test_merge_does_not_extend_the_deadline_of_foreign_keys`; восьмая (пара «страж снят
+ срок всем ключам») показала, что авторский тест не вакуумен, а сторожит КОМПОЗИЦИЮ и краснеет
только от двух изломов сразу. Разбор записан в его докстринге, тест оставлен.

Живая приёмка — `backend_ctl/probes/probe_3_1_no_receiver_live.py` (11 проверок, контрольная пара
`camera_0` / `ProcessManager`). Зелёный на стенде; под инъекцией «оба стража двери сняты» с
перезапуском `camera_0` — 6 красных (P1, P1b, P2, P3, P3b, P6), ровно предсказанные. До правки на
том же стенде: `camera_0` → `success=true, applied.throttle=false, ttl_sec=300.0,
survives_reload=true`; после — `success=false` с адресом и `session_keys` без `telemetry.throttle`.

## ADR-PM-035: опрос уровней — расширение существующей команды, а не пятнадцатая

**Статус:** принято
**Дата:** 2026-08-14
**Refs:** plans/telemetry-stage6.md (задача 3.2, Ф3, развилка РТ-3), ADR-PM-018 (publisher-гейт),
ADR-136 (read-model телеметрии у потребителя), ADR-PM-016 (`tick_sec` — частота публикации),
`heartbeat/process_heartbeat.py::current_levels_snapshot`, `heartbeat/telemetry.py::build_router_shm_telemetry`

**Контекст.** Уровни («сколько СЕЙЧАС»: fps, latency_ms, частота воркера) процесс считает на
каждый тик и **отдаёт только push'ем** в дерево состояния. Пока publisher-гейт открыт, числа
видны; закрой его — и единственный способ узнать значение исчезает вместе с трафиком. Требование
владельца формулирует это прямо: «любая телеметрия должна работать при опросе… а до этого — просто
записывать у себя в памяти, в самом процессе». Первая половина уже была правдой (сборщик считает
на каждый тик), вторая — нет: спросить процесс было нечем.

Закрытое окно GUI при этом даёт ноль наблюдателей и полный push-трафик — это и есть цена, ради
которой заводится опрос (главный приз меряется в 3.3).

**Решение.**

1. **Расширить `introspect.telemetry` двумя секциями — `levels` и `snapshot_ts` — вместо новой
   команды `telemetry.pull`** (развилка РТ-3, вариант (а)). Имя `telemetry.pull` чище, но это
   +1 команда к четырнадцати существующим против правила Б.1 «телеметрия не заводит новой двери»,
   и обе команды отвечали бы про одну подсистему разным адресом. Секции уже существующей команды
   отвечают «что публикуется» — «сколько сейчас» встаёт рядом естественно. Цена варианта (б)
   записана и остаётся доступной, если (а) окажется тесным.

2. **Снимок собирается ТЕМ ЖЕ сборщиком, что тик публикации, с `allowed_metrics=None`.**
   Publisher-гейт — про push, а не про то, что процесс знает о себе. Обратное («опрос показывает
   только разрешённое к публикации») сделало бы поле бесполезным ровно в том случае, ради
   которого оно заводится: гейт закрыт, трафика нет, числа нужны.

3. **Сборка живёт одним методом — `ProcessHeartbeat.current_levels_snapshot()`**, рядом с
   `current_telemetry_publish` / `current_unknown_metrics`; команда остаётся тонкой обёрткой,
   как и обещал её докстринг. Второй дороги к сборщику не заводится: разойдись push и poll —
   «опрос отдаёт то же, что push» стало бы ложью, видимой только на стенде.

4. **`snapshot_ts` — wall-clock (`time.time()`, эпоха), не `time.monotonic()`, и он измеряет
   возраст ОТВЕТА, а не возраст чисел.** Первая редакция этого ADR обещала здесь, что поле даёт
   потребителю отличить «свежо» от «процесс завис». **Это было неверно, и найдено ревью
   воспроизведением** (`CycleMetricsRecorder`, 20 циклов по 47 мс, затем воркер остановлен
   полностью):

   ```
   опрос #1: snapshot_ts=1786706886.811  state={'fps': 21.0, 'latency_ms': 47.7}
   опрос #2: snapshot_ts=1786706890.812  state={'fps': 21.0, 'latency_ms': 47.7}   (+4.00 с)
   числа идентичны после 4 с полного простоя; status воркера — 'running'
   ```

   Штамп идёт, числа стоят. Хуже: зависни процесс целиком — ответа не будет вовсе, то есть ровно
   в том случае, ради которого поле якобы заводилось, оно не доезжает. Вырожденный случай той же
   природы: без heartbeat'а ответ несёт `levels=None` И свежий `snapshot_ts`.

   Что поле даёт на самом деле и за чем оставлено: **возраст ответа** — «когда собран ЭТОТ
   ответ». Этого хватает, чтобы отличить свежий ответ от показанного из кэша потребителя и
   упорядочить ответы между собой. Эпоха, а не monotonic: monotonic одного процесса с часами
   потребителя несравним в принципе (точка отсчёта произвольная и своя у каждого процесса), тот
   же выбор и по той же причине уже сделан для `timestamp` heartbeat-сообщения. **Отвергнуто:**
   `time.monotonic()` — потребителю пришлось бы держать историю опросов, то есть заводить у себя
   состояние ради поля, отвечающего одним запросом. **Цена названа:** перевод системных часов
   назад делает поле убывающим. Приёмка тестера сторожит «не убывает», а не «строго растёт», —
   при разрешении часов Windows ~15.6 мс строгий рост между двумя быстрыми опросами и так не был
   бы сигналом.

   **Признак свежести САМИХ ЧИСЕЛ — отдельное поле: per-worker `cycles`** (счётчик завершённых
   циклов `CycleMetricsRecorder`). Взят потому, что оказался бесплатен: `WorkerManager.get_worker_status`
   уже подмешивает его наверх статуса воркера (`worker_manager.py:329-335`), то есть он лежит в том
   же снимке — ни нового механизма, ни второго обхода, одно чтение `w.get("cycles")`. Счётчик стоит
   → числа протухли; растёт → живые. Судить по ПАРЕ (`snapshot_ts`, `cycles`), а не по штампу:
   один маркер врёт (урок «вердикт по одному маркеру»). В push `cycles` НЕ идёт (флаг
   `include_cycles`, по умолчанию выключен): это не уровень «для глаз», а нужда опрашивающего, и
   лист на каждого воркера каждый тик ради неё дерево не получит. Асимметрия односторонняя —
   push остаётся ПОДМНОЖЕСТВОМ опроса, поэтому «числа опроса совпадают с числами push» не
   нарушено (приёмка п.5 и проверяет подмножество).

5. **Группа `shm` входит в `levels`.** На боевом процессе с router'ом тик публикует
   `processes.<name>.state.shm.*`; не отдавай их опрос — свойство «опрос отдаёт то же, что push»
   оказалось бы ложным именно на стенде и **невидимым в юнит-тестах**, где `router is None`.
   Чтение `router.get_stats()` ничего не мутирует. Список из тринадцати счётчиков выехал из
   публикатора в общий `build_router_shm_telemetry` — иначе добавленный счётчик появлялся бы у
   push и молча отсутствовал у опроса. У публикатора осталась ПОЛИТИКА: «все нули → не грузим
   дерево»; у опроса те же нули — показание «кадрового пути нет / всё чисто». Разные ответы на
   одни данные намеренны и проверяются порознь
   (`tests/test_telemetry_levels_poll_hazards.py::TestShmTravelsWithThePoll`).

6. **Округление до одного знака (`round(x, 1)`) действует и на опросе** — как следствие общего
   сборщика, а не по недосмотру. Снимок — вид уровней для глаз, а не измерительный прибор;
   расхождение push и poll в последнем знаке стоило бы дороже потерянной точности. Полную
   точность, если понадобится, заводить отдельным решением и на обеих дорогах сразу.

**Что осталось прежним.** Публикация уровней остаётся дефолтом (развилка РТ-2 отложена до живых
чисел 3.3 — флип только парой маркеров ON/OFF). Фронты (`status`, ошибки, переходы) идут push'ем
и мимо гейта, как и раньше. Опрос **не пишет в дерево и не двигает расписание гейта**: снимок не
зовёт `due_metrics()`, поэтому наблюдение не съедает слот метрики у следующего тика — соблазн
позвать `due_metrics()` «чтобы push и poll совпали» отвергнут именно поэтому, и оба свойства
сторожатся (расписание гейта + тик после серии опросов).

**Цена опроса: узкий аксессор вместо полного `get_stats()` (ревью-блокер 1).** Первая редакция
звала ради тринадцати int'ов полный `RouterManager.get_stats()`, который строит `channel_routes`,
`message_handler_list`, `channels` и берёт `_stats_lock`. «Read-only» не значит «дёшево», и цена
не была названа. A/B на живом стенде (15 вызовов, медианы; `camera_0` — новый код, `seg` — старый,
контроль на той же машине в ту же минуту):

| процесс | команда | медиана, мс |
|---|---|---|
| camera_0 | `introspect.telemetry` (с `levels`) | **56.25** |
| seg | `introspect.telemetry` (без `levels`) | 11.05 |
| camera_0 | `introspect.status` (пол транспорта) | 11.00 |
| camera_0 | `introspect.router_stats` | 64.13 |

Весь прирост опроса — цена `get_stats()`. Ревью независимо намерило интерференцию: шторм опросов
21.7/с просадил боевой fps `camera_0` с 21.31 до 19.73 Гц (−7.4 %), после прекращения шторма
восстановилось до 21.28. Задача 3.3 подключает опрос на восемь процессов — при 1 Гц это было бы
≈360 мс/с процессорного времени до того, как GUI что-либо нарисует.

**Результат правки — те же 15 вызовов, потом контрольный замер N=41 интерливом** (интерлив,
чтобы дрейф стенда бил по всем пробам поровну; `camera_0` перезапущен на новый код, pid 7884 → 38032):

| проба | до правки | после правки |
|---|---|---|
| `camera_0` `introspect.telemetry` (с `levels`) | **65.73 мс** | **11.13 мс** |
| `camera_0` `introspect.status` (пол транспорта) | 10.99 мс | 11.00 мс |
| `seg` `introspect.telemetry` (без `levels`, старый код) | 11.08 мс | 11.11 мс |
| `camera_0` `introspect.router_stats` (полный `get_stats`, не трогали) | 54.64 мс | 43.82 мс |

Опрос уровней стал **неотличим от пола транспорта**: 11.13 против 11.00 мс у пустейшей команды
процесса, то есть +0.13 мс за все уровни. Было +54.7 мс. Полный `get_stats()` остался дорогим —
его никто не удешевлял, и `introspect.router_stats` честно продолжает столько стоить.

**Интерференция ушла — повторён замер ревью.** Шторм опросов **80.4/с** (вчетверо плотнее
ревьюшных 21.7/с): fps `camera_0` под штормом 21.38 против 21.34 без шторма (**+0.2 %**), после
шторма 21.25. До правки ревью намерило −7.4 % при 21.7 опр/с.

**Решение:** `RouterManager.get_shm_stats()` — узкий аксессор ровно на эти тринадцать чисел
(суммы по frame-middleware, дешёвые property `queue_registry`, один ключ `_stats` под замком),
без сборки маршрутов/хендлеров/каналов. Приём не новый: `queue_data_evicted` уже брался дешёвым
property мимо полного `get_stats()`. `build_router_shm_telemetry` предпочитает узкий путь, полный
`get_stats()` остаётся фолбэком для router'ов без аксессора (duck-typing). **Выигрыш достаётся и
push-тику**, который платил те же ~45 мс на каждом такте heartbeat'а. Чтобы узкий и полный пути не
разошлись, `get_stats()` splice'ит результат аксессора к себе (`**self.get_shm_stats()`) — точка
вычисления одна, эквивалентность сторожит `router_module/tests/test_shm_stats_narrow.py`.

**Как мерить «ноль трафика» на стенде, чтобы не прочесть результат наоборот (важно для РТ-2).**
Закрытый гейт НЕ обнуляет число IPC-сообщений публикации: `status` воркеров идёт **мимо гейта**
(always-on, ADR-PM-018), поэтому тик по-прежнему шлёт один `proxy.merge` на
`processes.<name>` каждый тик — с одними статусами и без единого числа. Воспроизведено:
гейт с `enabled=False` на всех пяти метриках каталога, два тика → 2 merge'а по пути
`processes.camera_0`, полезной нагрузки в них нет.

Обнуляется другое — **дельты** `state.changed`: `TreeStore.set` возвращает `None` на неизменившемся
значении, и `merge` их не порождает. Воспроизведено на `TreeStore`: первый merge
`{"workers":{"w0":{"status":"running"}}}` → 1 дельта, второй и третий тем же значением → 0 дельт,
смена статуса на `stopped` → снова 1. То есть критерий приёмки «счёт `state.changed` по
телеметрийным путям за окно = 0» достижим и осмыслен, а «ноль IPC-сообщений» — нет, и мерить
надо именно дельты. Полное обнуление сообщений потребовало бы вывести `status` из тика, то есть
тронуть инвариант фронтов — вне задачи 3.2 и против §0 спеки.

**Резидуал, найденный живым стендом (2026-08-14).** `levels` — это то, что собирает
телеметрийный тик, а НЕ весь `processes.<name>.state` дерева. На живом `camera_0` рядом с
`fps` / `latency_ms` / `shm.*` лежат ещё **восемь** ключей: `status`, `pid`, `frame_count`,
`error`, `uptime`, `drops`, `paused`, `frozen`. Всего в живом `processes.camera_0.state`
одиннадцать ключей, опрос отдаёт три. Их пишут ДРУГИЕ публикаторы (bootstrap состояния и
прикладные процессы прототипа). Список полный намеренно: он — вход развилки 3.3, и неполный
вход дал бы неполное решение. Потребитель,
который сегодня берёт `uptime` из дерева (а он в `DEFAULT_TRACKED_SUFFIXES` read-model), опросом
его не получит. Для 3.3 это выбор из двух и он НЕ сделан здесь: либо GUI продолжает брать эти
поля push'ем, либо их эмитенты въезжают в тот же сборщик. Флип дефолта публикации (РТ-2) до
закрытия этого пункта означал бы молчаливую потерю `uptime` во вкладке.

Тот же стенд дал и подтверждение п.5: `camera_0` публикует `state.shm.boundary_crossings = 77749`
— ненулевой счётчик, ежетиково уезжающий push'ем. Исключи опрос `shm` — и расхождение push/poll
было бы реальным с первого же боевого запуска, оставаясь невидимым в юнит-тестах (`router is None`).

**Известная ловушка каталога (не дефект, но кусается при проверках).** `gated_metrics()`
наполняется **побочным эффектом импорта**: `declare_metric` стоит на уровне модулей
`heartbeat/telemetry.py` (четыре метрики) и `heartbeat/process_heartbeat.py` (`shm`). Импорт
`gated_metrics` из `configs/telemetry_publish_config.py` в изолированном скрипте, не затянувшем
эти модули, отдаёт неполный каталог — `['shm']` или пусто. Проверять каталог только там, где
цепочка импортов заведомо полна (найдено независимым тестером Task 3.2 характеризацией).

## ADR-PM-036: широкая запись — жест плагина поверх существующего носителя, с живым хозяином отбора

**Статус:** принято
**Дата:** 2026-08-16
**Refs:** plans/telemetry-stage6.md (задача 4.1, Ф4, развилка РТ-4 и решения Р4.1-1…Р4.1-12),
ADR-PM-029 (`ctx.write_document` — дорога вердикта), ADR-PM-033 (stats-четвёрка),
ADR-PM-028 (плоскость документов), `plugins/base.py::PluginContext.write_event`,
`managers/observability_wiring.py::WideEventSelector`

**Контекст.** «Почему изделие N забраковано» собирается по россыпи записей: вердикт-документ в
одном месте, счётчики в другом, спаны кадра в третьем, строки журнала в четвёртом. Ингредиенты
уже есть — `trace_id` в каждой записи (Ф7 G.6), спаны при `MULTIPROCESS_FRAME_TRACE`,
вердикт-документ Ф8.7. Не хватало сборки в ОДНУ запись.

**Решение.**

1. **Носитель — существующая пятёрка `log_*`, нового порта записи нет** (РТ-4, вариант (а)).
   `LoggerCore.info` — это уже `LogScope.BUSINESS` + `INFO`, то есть носитель существует целиком.
   Документ-на-единицу отклонён ценой `append` в SQLite (медиана 3.6 мс, max 928 мс — бюджет
   редкого события, не потока); `kind=stats` отклонён по смыслу: широкая запись — факт о единице,
   а не агрегат за окно.

2. **`trace_id` едет В ТЕКСТЕ записи**, а не только в `extra`. Полнотекстовый индекс стора
   построен по `message`/`module`/`process` и в `extra` не смотрит (тот же довод, что у
   `snapshot_message`). Структурно — да, но текст обязателен: иначе запись находится фильтром по
   виду и никогда по следу, то есть ровно на вопрос, ради которого она едет в стор, ответа нет.
   Форма постоянна (`event <род>: <суть> trace=<след>`) даже при пустом следе — переменная
   сломала бы поиск по образцу.

3. **Отбор — свой (`WideEventSelector`), а не `RateSampler`.** Дроссель логгера ключует пару
   «уровень + текст»; у широкой записи текст свой у каждой единицы, и на таком ключе он не
   задросселировал бы ничего. Ключ отбора здесь — РОД единицы (`kind`), лесенка — `first_n`, далее
   каждая `every_mth`-я. `decisive=True` идёт мимо отбора всегда и считается ОТДЕЛЬНО: считай мы
   фронты общим счётчиком, «каждая третья» означала бы разное в спокойную минуту и под серией
   отбраковок.

4. **Ноль здесь означает «выключено», в отличие от одноимённых ручек логгера.** У
   `sampling_every_mth` стоит `min=1` (ноль дал бы деление на ноль на горячем пути), у
   `events.every_mth` ноль штатен и означает «после первых N не проходит ничего». Ловушка названа
   и в схеме, и в докстринге селектора, и тестом, сверяющим оба поведения рядом: одинаковые слова
   с противоположным смыслом нуля — готовый источник неверного вывода.

5. **Отключённость имеет ОДНО исполнение.** Процесс без сшивки (`event_selector is None`) ведёт
   себя ровно как настроенный селектор с дефолтом `0/0`: фронты пишутся, поток нет. Разъедься эти
   два случая — «поток молчит» означало бы разное на соседних процессах.

6. **Карта родов насыщаема.** `kind` кладёт приложение, и род, собранный из данных, превратил бы
   карту в утечку. После 64 родов новые считаются общим бакетом, факт виден числом
   `kinds_saturated`. Форма взята у детектора незнакомых групп логгера — там насыщаемость уже
   названа обязательной.

7. **Прикладное поле с именем параметра НОСИТЕЛЯ стоит записи, но не линии — и исход сверяется
   ДВУМЯ способами.** Конверт после `**fields` защищает `event`/`trace_id`/`spans`, позиционные
   `kind`/`summary` — род записи, но имя `message`/`msg`/`scope`/`level` принадлежит чужой
   сигнатуре, и позиционность фасада от него не спасает. Одного `except` при этом НЕ ХВАТАЕТ, и
   это воспроизведено на реальном `LoggerManager` строками с диска (ревью 4.1):
   `ObservableMixin._call_manager` ловит исключение менеджера У СЕБЯ и считает его в
   `manager_call_failures` — поэтому `scope`/`level` давали `write_event=True` при нуле строк и
   нулевом `refused`, то есть молчащую потерю. Теперь после вызова сверяется счётчик носителя
   (`carrier_failures`), и инвариант `refused` («`selected` минус `refused` равно числу строк»)
   верен для всех четырёх имён. Цена сверки платится только на записях, ПРОШЕДШИХ отбор.
   Показание счётчика суммарное по паре `logger.info`, поэтому `refused` — верхняя оценка:
   отказ соседнего потока в окне между снятиями будет приписан сюда. Обратная ошибка (потеря,
   которую никто не считает) хуже, и выбор сделан в её пользу осознанно.

8. **Штамп источника — тоже конверт.** `module` в перечень опасных имён не входит: он не
   отказывает, а тихо уводил запись под чужое имя (`_stamped` ставит `partial(log_fn, module=…)`,
   а keyword на call-site партиал перебивает без ошибки). Портилась при этом колонка, по которой
   строится FTS-поиск, — то есть ровно та дорога, ради которой `trace_id` кладётся в текст.
   Штамп кладётся ПОСЛЕ `**fields`; при пустом имени ключ снимается, и действует умолчание
   носителя. Перечень опасных имён живёт в ОДНОЙ копии (докстринг `PluginContext.write_event`):
   их было две, они разошлись, и обе ошибочно перечисляли `module`.

**Четыре вопроса фреймворка-конструктора (§3.6 спеки).**

* **Универсальность.** Механизм не знает ни одного имени из `multiprocess_prototype` / `Plugins`:
  `kind`, `summary`, `unit` и поля — целиком от приложения; в `observability_wiring.py` и
  `plugins/base.py` нет ни импорта, ни литерала из верхних слоёв. Судится импортами, а не
  намерением: единственный эмитент (`RobotControlPlugin`) живёт в `Plugins/` и зовёт фасад.
* **Отключаемость.** Процесс без сшивки селектора работает названным поведением, а не
  `AttributeError` (п.5); процесс без плоскости логов теряет запись со счётчиком и голосом, а не
  с исключением. Ярус механизма — тот же, что у `process_module`.
* **Единообразие.** Дорога та же, что у `log_*`, `health`, `write_document` и stats-четвёрки:
  `IProcessServices` → `PluginContext` → `SubPluginContext`, порт объявлен вместе с атрибутом
  класса ОДНОЙ правкой (урок 4.2), заглушка вложенного контекста дословна сигнатуре (урок четырёх
  заглушек 1.1), проброс — в единственном перечислении дорог (урок Н-6).
* **Меньше слоёв.** Новых слоёв два и оба снимают названное: селектор — потому что существующий
  дроссель на этом ключе не работает (п.3); секция `events` — в ТОЙ ЖЕ `observability`, пятой
  двери конфига не заводится (правило Б.1), `TELEMETRY_SUBSECTIONS` не расширяется. Второго
  механизма замера спанов нет — `MULTIPROCESS_FRAME_TRACE` остаётся единственным, а его
  выключенность НАЗВАНА в самой записи (`spans: "off"`), потому что «не мерили» и «мерили, спанов
  нет» — разные факты.

**Цена — числами живого стенда** (`inspection_full`, 7 процессов, 21.3 единицы/с, 2026-08-16):

* **476 Б на запись** (min 475, max 476, n=483). При `every_mth=9` это **8 548 строк/ч =
  3.88 МиБ/ч** — **вдвое выше ориентира гейта этапа** (≤ ~2 МиБ/ч на 8 процессов). В ориентир
  укладываются два режима: дефолт `0/0` (поток не пишется, идут только фронты) либо прореживание
  **не чаще ~1/18** (2 МиБ/ч ÷ 476 Б ≈ 4 400 записей/ч при 76 700 единицах/ч). Это не запрет, а
  цена, которую оператор обязан видеть до того, как откроет поток;
* **фасад при закрытом отборе — 661 нс/вызов**: прорежённая запись действительно не платит ни за
  сборку текста, ни за импорт `frame_trace` (проверено, не заявлено);
* **эмитент платит больше и без потолка.** `RobotControlPlugin` собирает нагрузку ДО обращения к
  фасаду, поэтому цена растёт с числом дефектов на кадре: **2.14 мкс при 1, 3.79 при 10, 19.0 при
  100, 74.2 мкс при 500**. Потолка у этой работы нет — при шумной маске и
  `max_detections_for_reject=0` число блобов ничем не ограничено. На темпе стенда это ~0.005% CPU,
  то есть не блокер; но «фасад дёшев» и «вызов дёшев» — разные утверждения, и второе неверно.
  Гейт у ИСТОЧНИКА (не собирать нагрузку, пока отбор закрыт) остаётся доступным улучшением с
  названной ценой — его не делаем, пока живой темп не потребует.

**Материализация дефолта проверена, а не предположена.** Секция `events` появляется в
`sys_config.observability` (полный дамп `ObservabilityConfig` у оркестратора) — ровно там же, где
уже материализованы `channels`, `sampling_*`, `session_ttl_sec`, `commands` и остальные дефолты.
В СЛОЙ (`observability_app`, L1) она НЕ попадает: сверено по golden-снапшоту сборки обоих живых
рецептов. Поэтому урок «материализованный дефолт перебивает нижние слои» здесь не применяется —
перебивать нечего, ключ в бухгалтерию слоёв не въезжает. Сторожит это тот же снапшот: попади
`events` в `observability_app`, тест сборки покраснеет.

**Последствия.** У плагина появляется третий разъём наблюдаемости рядом с `write_document` и
stats-четвёркой; ручки `observability.events.{first_n,every_mth}` идут дорогой трёх точек (схема →
сшивка/пересборка → readback живого селектора в `introspect.observability -> events`). Контекст,
собранный вручную (тестовые дубли), обязан нести `write_event` — как уже обязан нести
`write_document`.

## ADR-PM-037: flight recorder — кольцо ЗАПИСЕЙ процесса, выгружаемое жестом плагина

**Статус:** принято
**Дата:** 2026-08-16
**Refs:** plans/telemetry-stage6.md (задача 5.1, Ф5, развилка РТ-5 и решения Р5.1-1…Р5.1-14),
ADR-PM-036 (широкая запись — предыдущий разъём той же дороги), ADR-PM-029 (`ctx.write_document`),
задача 2.9 (`MemoryChannel` и `read_sink_tail`),
`managers/observability_flight.py::FlightRecorder`, `plugins/base.py::PluginContext.flight_dump`

**Контекст.** Широкая запись (ADR-PM-036) отвечает «что было с ЭТОЙ единицей». Она не отвечает на
соседний вопрос — «что происходило в процессе ВОКРУГ момента брака»: соседние единицы, служебные
строки, отказы, из-за которых решение и получилось таким. Ингредиенты для ответа уже лежали
готовыми: кольцо последних записей в памяти процесса (`MemoryChannel`, 2.9) с ретроспективным
чтением `observability.sink.tail`, и триггер — фронт pass→reject, где уже пишется вердикт-документ
Ф8.7 (95 кадров брака → 1 срабатывание). Не хватало ровно двух вещей: выгрузки кольца в файл и
вызова этой выгрузки от прикладного события.

**Решение.**

1. **Триггер — явный `ctx.flight_dump(reason)`, а не авто-хук на вердикт-документ** (РТ-5,
   вариант (а), решение владельца). Связка «документ рода `verdict` — значит дамп» неочевидна и
   неуправляема: у приложения бывают вердикты, дампа не требующие, а выключить магию можно было бы
   только перестав писать документ. Жест такой же явный, как `write_document` и `write_event`, и
   стоит рядом с ними в `PluginContext`.

2. **Кольцо читается СУЩЕСТВУЮЩЕЙ дорогой** — `ChannelRoutingManager.read_sink_tail(sink, limit)`
   у `logger_manager`. В процессный реестр колец (`log_channel._memory_rings`) рекордер не лезет:
   реестр — внутренность канала, по этой же дороге уже ходит команда `observability.sink.tail`, и
   второй способ прочитать одно кольцо разошёлся бы с первым молча. Новых колец не заводится ни
   одного.

3. **Путь дампа резолвится дорогой ФАЙЛОВ ЖУРНАЛА** — `<база>/<процесс>/flight/<ts>_<reason>.jsonl`,
   через `log_paths.process_log_directory` и `resolve_log_file_path`. Вычисление базы вынесено из
   `LoggerCore._resolved_file_path` в функцию: у него появился второй клиент, а скопированная
   тройка строк разошлась бы на первой же правке приоритета каталогов — и дампы легли бы не туда,
   где их ищут, без единой ошибки. Относительный путь от cwd запрещён замером, а не вкусом: он уже
   стоил проекту 467 МиБ в дереве репозитория (урок 3.3).

4. **Выключенность имеет ОДИН адрес** (Р5.1-5). Соблазн выразить её вторым способом («нет
   memory-канала в конфиге») отвергнут: два независимых способа быть выключенным дают класс, где
   оператор гасит один, а действует другой. Процесс без сшивки отвечает ТЕМ ЖЕ отказом, что
   настроенный рекордер с `enabled=False`.

5. **Отказов ТРИ класса, и они не слипаются**: `refused_disabled` (ручка
   `observability.flight.enabled`, лечится конфигом), `refused_no_ring` (приёмник не объявлен, или
   не `type: memory`, или не смаршрутизирован — лечится конфигом кольца), `refused_failed` (кольцо
   прочитано, файл не написан — лечится машиной). Спека называла два; третий добавлен потому, что
   молчаливый `return False` на отказе диска — ровно класс «проглоченный сбой», ради которого фаза
   и затевалась, а отправлять оператора править ключ, который в порядке, хуже, чем завести
   четвёртое число. У каждого свой счётчик и свой однократный голос с адресом.

6. **Формат — JSONL, шапка первой строкой.** Шапка несёт причину, процесс, источник, поля
   вызывающего (прежде всего `trace_id` единицы) и СНИМОК КОЛЬЦА (`capacity`/`size`/`written`/
   `evicted`). Без снимка счёт записей нечитаем: «в дампе 12 записей, потому что столько было» и
   «потому что 488 вытеснено» — разные факты. Сериализация с `default=str`; отказ ОДНОЙ записи
   оставляет на её месте строку-заглушку с индексом (`flight_record_unreadable`) и не стоит дампа
   целиком, потому что `extra` держит ссылки на произвольные объекты вызывающего. Отказ
   сериализации ШАПКИ снимает прикладные поля и называет причину в ней же — дамп без шапки
   нечитаем.

7. **Ретеншен — по числу ФАЙЛОВ, голос на КАЖДОЕ вытеснение** (INFO, с именем удалённого файла).
   Это обратно правилу однократного голоса у отказов, и разница названа: отказ повторяется на
   каждом такте линии, а вытеснение так же редко, как сам дамп, — молчаливое удаление улики хуже
   строки в журнале. `keep=0` означает «без предела» (уже написанная в проекте форма, ср.
   `log_line_max_bytes`, `max_series`). Порядок — по имени файла: метка времени фиксированной
   ширины, лексикографический порядок равен хронологическому.

8. **Порядок вызова у эмитента несущий**: `write_event(decisive=True)`, затем `write_document`,
   затем `flight_dump`. Кольцо снимается В МОМЕНТ вызова, поэтому дамп, позванный раньше широкой
   записи, её не содержит — и пункт приёмки «в дампе wide event бракованной единицы» был бы
   зелёным на пустом месте (кольцо-то непустое). Свойство сторожится тестом по СОДЕРЖИМОМУ файла,
   а не порядком строк в исходнике.

9. **Секреты не получают обходную дорогу — но их у дампа было ДВЕ, и это найдено и закрыто
   отдельной задачей (S-2, Ф6), а не этой.** ТЕЛО дампа секретов не несёт по построению: кольцо
   кормится ПОСЛЕ цепочки процессоров (`_run_processors` стоит до раздачи по каналам), то есть
   `SecretRedactor` отработал раньше кольца, и дамп своей дороги записи для тела не заводит.
   **Первая редакция этого пункта останавливалась здесь и была неполной.** `reason` и `fields` —
   прикладные строки из `ctx.flight_dump(reason, **fields)` — редактору не показывались НИКОГДА:
   до S-2 секрет из `reason` был виден в ИМЕНИ ФАЙЛА (`reason_slug` — санитайзер для файловой
   системы, а не для секретов, он режет небезопасные символы) без открытия файла, а из
   `reason`/`fields` — в ШАПКЕ (`_write` клал их в `_dumps` напрямую, минуя редактор). Найдено
   приёмкой (`test_flight_manifest_redaction_acceptance.py`, воспроизведение —
   `flight_dump("token=SECRET_R", token="SECRET_F")`), закрыто одной редакцией на входе
   `FlightRecorder.dump()`: `redaction.redact_text(reason)` и `redaction.redact_mapping(fields)` —
   теперь публичные функции `logger_module`, та же реализация правил, что у `SecretRedactor`, а не
   вторая копия набора имён. Путь и шапка получают ОДНО отредактированное значение `reason`, не
   два независимых (второй, независимой редакции для имени файла в модуле нет). Сторож судит ФАЙЛ
   ДАМПА целиком — путь, шапку и тело, — а не только кольцо.

**Граница с чужим одноимённым механизмом (Р5.1-13).** В репозитории уже живут две вещи, которые
зовут «flight recorder», и следующий читатель склеит их по имени, если не написать:

| Механизм | Что кольцует | Где стоит | Кто читает |
|---|---|---|---|
| `backend_ctl record_*` | ТЕЛЕМЕТРИЮ системы | снаружи процесса | оператор, offline-реплей |
| `telemetry_readmodel.export_history` | ТЕЛЕМЕТРИЮ уровней дерева | снаружи процесса | оператор, offline-реплей |
| **ADR-PM-037** | **ЗАПИСИ одного процесса** | **внутри процесса** | сам процесс, по триггеру |

Первые два отвечают на «как менялись показания», этот — на «что процесс писал вокруг момента X».
И ни один из трёх не кольцует ПИКСЕЛИ: изображения кадров едут своими механизмами (copy_out,
датасет), и видеорегистратором это не станет.

**Четыре вопроса фреймворка-конструктора (§3.6 спеки).**

* **Универсальность.** Механизм не знает ни одного имени из `multiprocess_prototype` и `Plugins`:
  `reason` и поля шапки целиком от приложения, имя кольца — из конфига. В `observability_flight.py`
  нет ни импорта, ни литерала из верхних слоёв; судится импортами, а не намерением. Единственный
  эмитент (`RobotControlPlugin`) живёт в `Plugins/` и зовёт фасад.
* **Отключаемость.** Дефолт — выключено, и выключенный механизм не создаёт ни файлов, ни каталога.
  Процесс без сшивки работает названным поведением, а не `AttributeError`; процесс без кольца
  получает отказ со счётчиком и голосом, а не исключение. Отказ дампа не меняет решения линии
  (Р5.1-14). Ярус механизма — тот же, что у `process_module`.
* **Единообразие.** Дорога та же, что у `log_*`, `health`, `write_document`, `write_event` и
  stats-четвёрки: `IProcessServices` — `PluginContext` — `SubPluginContext`. Порт объявлен вместе с
  атрибутом класса ОДНОЙ правкой (урок 4.2), заглушка вложенного контекста дословна сигнатуре
  (урок четырёх заглушек 1.1 плюс урок 4.1-И8 про позиционно-only параметр), проброс — в
  единственном перечислении дорог `from_parent` (урок Н-6). Ручка идёт дорогой трёх точек и
  подключена на ВСЕХ дорогах пересборки (находка 1 задачи 4.1).
* **Меньше слоёв.** Новый слой ровно один — сам рекордер, и он держит только политику и
  бухгалтерию: кольцо принадлежит логгеру, каталог — плоскости логов, чтение и резолв пути —
  существующим функциям. Секция `flight` живёт в ТОЙ ЖЕ `observability`, пятой двери конфига не
  заводится (правило Б.1), `TELEMETRY_SUBSECTIONS` не расширяется. Второго кольца, второго формата
  и второго способа читать кольцо не появилось.

**Дороги пересборки — ШЕСТЬ, а не пять.** Спека называла пять (`config.reload`,
`make_observability_on_reload`, `start_observability_watcher`, оба watcher'а оркестратора, возврат
по TTL); шестая — `_reset_observability_sessions` оркестратора на switch рецепта
(`process_manager_process.py`). Она подключена вместе с остальными: пропусти её — и на switch
политика дампа держалась бы на снятой правке, тогда как readback честно отвечал бы «сессия пуста».

**Цена — числом** (Windows, 500 записей в кольце, файл 142 КБ, 284 Б на запись): медиана
**2.96 мс**, min 2.65, p95 3.17, max 3.24; с включённым ретеншеном (`keep=5`) медиана 3.32 мс,
max 6.65 мс. Это бюджет РЕДКОГО события: фронт вердикта на живом стенде — единицы срабатываний
против тысяч единиц работы. На кадре 25 FPS (бюджет 40 мс) один дамп занял бы около 8% бюджета, и
именно поэтому триггер стоит на ФРОНТЕ, а не на кадре брака.

**Последствия.** У плагина появляется четвёртый разъём наблюдаемости; контекст, собранный вручную
(тестовые дубли), обязан нести `flight_dump` — как уже обязан нести `write_document` и
`write_event`. Каталог `flight/` появляется в дереве логов только у процессов с включённым
рекордером. Рецепт стенда `inspection_full.yaml` объявляет кольцо ТОЛЬКО на `inspector` (форма
`processes:` без `defaults:`): кольцо на каждом процессе — это 500 записей на семь процессов
задаром.

**Правка S-5 (Ф6, 2026-08-17): дефолт «выключено» жил в ЧЕТЫРЁХ копиях, а не в одной.**
Сквозное ревью этапа 6 нашло, что ветка «секции `observability.flight` нет вообще»
в `_flight_knobs` возвращала захардкоженный литерал `(False, "", 5, 0)`, минуя
`ObservabilityFlightConfig.model_validate` целиком; тот же литерал был продублирован ещё в
двух местах (вызов `wire_flight_recorder`, fallback `apply_flight_recorder`). Инъекция «секции
нет → считаем включённым» проходила мимо всех трёх копий: 76 passed, ноль красных, при этом
механизм НАЧИНАЛ писать улики на диск у процесса, который их не заказывал. Правка: «секции
нет» стало равнозначно `section = {}`, и единственный путь — `ObservabilityFlightConfig.model_validate(section)`
(единый источник — `_flight_default_knobs()`, читает `ObservabilityFlightConfig()` живьём).
Патч дефолта схемы теперь долетает до ОБЕИХ дорог (стартовая сшивка и пересборка) одним и тем
же путём. Цена дополнительного экземпляра схемы, замерено (`timeit`, 20000 вызовов):
**≈1.7–1.8 мкс/вызов** — вызывается один раз на старт процесса и один раз на `config.reload`,
не на кадр, лишним предохранителем не заводился.

**Правка S-6 (Ф6, 2026-08-17): голос «уже сказали» не сбрасывался никогда.** `_WARNED_DISABLED_ATTR`
/ `_WARNED_NO_RING_ATTR` / `_WARNED_FAILED_ATTR` ставились один раз на процесс и не снимались
до конца жизни процесса — воспроизведено приёмкой: опечатка в `sink` → голос; починили → дамп
проходит; НОВАЯ опечатка → отказ засчитан счётчиком, а новых слов в журнале уже не было. Правка
не трогает `FlightRecorder.configure()`/`apply_flight_recorder` (у рекордера сознательно нет
ссылки на процесс — см. докстринг класса, и протаскивать `svc` туда ради этого не пришлось):
«уже сказали» хранится ТРОЙКОЙ атрибутов флаг+четвёрка-ручек рядом с каждым из трёх флагов
(`_WARNED_*_KNOBS_ATTR`), и `_say_once` сравнивает ТЕКУЩУЮ четвёрку `knobs` (снятую в момент
вызова `FlightRecorder.dump()`, где `svc` и так под рукой) с меткой прошлого голоса — совпали,
молчим; разошлись хоть по одной из четырёх ручек (не обязательно `sink`) — метка устарела, голос
звучит заново. Пересборка С ТЕМИ ЖЕ значениями метку не меняет, поэтому спама не даёт; серия
отказов подряд без смены настроек по-прежнему даёт РОВНО ОДИН голос (свойство, которое правка не
имеет права сломать). Три флага независимы друг от друга: устаревание метки одного класса не
порождает голос другого.

---

## ADR-PM-038: уровень плагина едет сборщиком тика, а не прямой записью в дерево

**[ОТМЕНЕНО 2026-08-23 (Ф1 плана `observation-port`), см. дополнение :2563 ниже]**

**Статус:** принято
**Дата:** 2026-08-16
**Refs:** plans/telemetry-stage6.md (Task 3.5, решения Р3.5-1…Р3.5-15, K-8), ADR-PM-017
(троттл — предохранитель, не авторитет частоты), ADR-PM-018 (publisher-gate), ADR-PM-035 (пакетный
опрос уровней, `levels`), ADR-136 (read-model телеметрии), Ф8.1 (`observability_declarations` —
реестр объявлений), E6/Task 5.7 (один merge вместо 3W+2 set),
`heartbeat/telemetry.py::build_plugin_levels`, `plugins/base.py::PluginContext.publish_metric`

**Редакции.** Первая (2026-08-16, коммит `2de8b540`) дала плагину разъём, но разрешала спор двух
писателей за один лист **порядком двух merge**. Ревью нашло блокер, и владелец потребовал не
латать, а пересмотреть подход. Разделы «Владение стережётся при публикации», «Один merge на тик»,
«Две величины — два имени» и «Свежесть жизненным циклом» ниже — вторая редакция (Р3.5-11…Р3.5-15);
снятые решения первой редакции названы поимённо, а не вычеркнуты молча.

**Контекст.** Publisher-gate (ADR-PM-018) обещает: закрыл окно — нет трафика уровней. Опрос
(ADR-PM-035) обещает: закрытое окно не ослепляет вкладку. Живой замер 2026-08-16 показал, что оба
обещания держатся только для метрик, которые считает сам фреймворк. Гейт `camera_0` был закрыт на
`fps`, `latency_ms`, `shm` (readback `gate_active: true`, `resolved.enabled: false` по всем трём);
за окно **41.1 с** чисто-тиковые `latency_ms` и `shm.boundary_crossings` дали **0** дельт, а путь
`state.fps` — **35** (0.85/с) от источника `camera_0`. Ноль засчитан только потому, что рядом было
ненулевое: контроль отличает «гейт сработал» от «измеритель не подключён».

Причина: у пути `state.fps` **два писателя**. Второй — `CapturePlugin`, он пишет
`state_proxy.merge("processes.<p>.state", {...})` напрямую, минуя сборщик тика, гейт и опрос.
Таких прямых писателей **на момент этого замера — восемь**, считая сам `CapturePlugin`. Число
относится к диагностике ДО решения, а не к HEAD: решение ниже (Р3.5-13) переводит уровни
`CapturePlugin` на `declare_metric`/`publish_metric`, и на HEAD остаётся **семь** немигрированных
писателей уровней (реестр с причинами — `README.md` модуля, то же число в `STATUS.md`). Фронты
`CapturePlugin` (`status`/`paused`/`frozen`) продолжают идти прямой записью — легитимно, см.
«Не удаляется». Цифру 8 здесь не правим на 7: она обосновывает необходимость самого решения,
и стереть её значило бы стереть повод.

**Ред. 2026-08-18 (ревью, блокер Б2): числа `~0.6/с`, `16 %` и `84 %` ниже СНЯТЫ — они не
выводятся из собственной итемизации задачи, а не переписаны молча.** Разбор той же строки
исчерпывающий: `35 + 40 + 83 = 158` дельт за 41.1 с = **3.84/с** (слагаемого `0.6` в нём нет).
Ошибка — в атрибуции `frame_count` (40 дельт, 0.97/с): его объявляет и публикует **плагин
захвата** (`ctx.declare_metric("frame_count")`, `Plugins/sources/capture/plugin.py:104`) дорогой
`ctx.publish_metric`, то есть ПОД ГЕЙТОМ, а не `ProcessMonitor` — в нём слова `frame_count` нет
вовсе (grep → 0 совпадений); он публикует `uptime` (`process_monitor.py:465`), `status`,
`supervisor.*`. Честная доля «плагинная дорога + ПМ» = `(0.85 + 2.02) / 3.84` = **74.7 %**, не
84 % — вывод «гейт не владеет большинством трафика» устоял, число под ним — нет. Выводимая
НИЖНЯЯ граница флипа — **не менее 25 %** (доля `frame_count`); верхняя из этого замера не
извлекается — гейтовая доля самого `fps` в нём уже была подавлена (гейт стоял закрытым). Полный
разбор с итоговой таблицей — `plans/telemetry-stage6.md` (Task 3.3, поправка к предсказаниям
С2/С4/С5, «Вторая правка той же поправки»).

**Решение — вариант (г): плагин ОБЪЯВЛЯЕТ уровень и ОТДАЁТ значение; собирает, гейтит и отдаёт
опросом фреймворк.**

* `ctx.declare_metric(имя)` — объявление через **существующий** реестр
  `observability_declarations` (плоскость `KIND_METRIC`), владелец = имя плагина;
* `ctx.publish_metric(имя, значение)` — текущее значение в процессное хранилище `PluginLevels`;
* `ProcessHeartbeat._publish_telemetry_to_tree` кладёт его в
  `processes.<процесс>.state.<имя>` на том же тике и под тем же `TelemetryGate`;
* `current_levels_snapshot` (опрос) собирает его **тем же** `build_plugin_levels`.

Порт `plugin_levels` объявлен в `IProcessServices` ОДНОЙ правкой с атрибутом класса
`ProcessModule` (урок 4.2), заглушки `SubPluginContext` дословны сигнатурам и добавлены **обе
сразу** в единственное перечисление дорог `from_parent` (урок Н-6).

**Почему не (а) «эмитенты въезжают в общий сборщик тика».** Неисполнима целиком: сборщик живёт В
ПРОЦЕССЕ, а `uptime`/`status`/`pid` — знание **ProcessManager'а** о ЧУЖОМ процессе, вычисленное из
его собственного `first_seen`. Процесс не знает точки отсчёта ПМ и отдать её не может ни одним
механизмом.

**Почему не (б) «остаются push'ем как фронты».** Честна для `status`/`error`/`pid`, но не для
уровней захвата: они текут по тику, и оставить их вне гейта значило бы оставить пункт 2 гейта
этапа («закрытое окно = ноль трафика уровней») невыполнимым по построению. Измерение показало, что
болезнь не в покрытии опроса, а в негейтируемой второй дороге.

**Граница названа: `uptime`/`status`/`pid` принадлежат ПМ.** Они не въезжают в снимок процесса — и
это ГРАНИЦА, а не долг. Цель §0 читается честно как «ноль трафика уровней, **которыми владеет
процесс**». `uptime` при этом крупнейший источник дельт (83 из 158 на `camera_0`), и это названо
числом, а не замолчано. Отдельно: `state.pid` живьём `None` у всех семи процессов — ключ мёртв, и
«опрос его не отдаёт» не долг опроса.

**Соседство `record_metric` и `publish_metric` — названо намеренно.** Имена похожи, плоскости
разные, и это ровно тот класс ловушки, на котором §Ф1 уже обжигался (`record_metric` у
`ObservableMixin` — counter, у `ObservabilityHub._emit_stat` — gauge):

| Разъём | Плоскость | Что означает | Где оседает |
|---|---|---|---|
| `ctx.record_metric` / `gauge` / `record_timing` / `histogram` | stats (дорога 2, задача 1.1) | вклад в **агрегат за окно** + история | `StatsManager` → стор |
| `ctx.publish_metric` | дерево состояния (дорога 1, эта задача) | **текущее значение**, перезапись | `processes.<p>.state.<имя>` |

Обе дороги остаются: величина может быть нужна и как «сколько сейчас» на карточке, и как «сколько
за смену» в истории. Сводить их в одну — унификация по букве.

**Три следствия, принятые с открытыми глазами.**

1. **Имя, которым публикатор не владеет, не публикуется НИКОГДА и об этом говорится.** Отбор
   идёт по владению (см. раздел «Владение стережётся при публикации»), а не по членству в общем
   каталоге. `ProcessHeartbeat` называет отсеянное имя WARNING'ом ОДИН раз, и в голосе три
   участника: имя, публикатор и владелец (либо «не объявлено никем»). Три участника, а не один,
   потому что «я опечатался в имени» и «это имя не моё» — разные диагнозы с разными действиями.
   Ругаемся на ТИКЕ, а не в `publish_metric`: на момент публикации порядок «объявил → отдал» ещё
   не устоялся (плагин вправе отдать стартовое значение раньше объявления в том же `configure`),
   а на момент тика — уже.
2. **Имя-дубль не разрешается — он отбрасывается.** Прежняя редакция объявляла политику наложения
   («порядок несущий», «плагин побеждает»); она снята целиком, см. ниже.
3. **Опрос гейту не подчиняется, push подчиняется.** Асимметрия унаследована от ADR-PM-035 и
   намеренна: гейт про трафик, а не про то, что процесс знает о себе. Именно она делает флип РТ-2
   возможным — закрытое окно даёт ноль в дереве и живые числа вкладке.

**Что мигрировано.** Ровно один писатель — `Plugins/sources/capture`. Его уровни едут
разъёмом под именами `capture_fps` / `frame_count` / `drops`; фронты
(запущен/приостановлен/заморожен) остаются прямой записью: собранный тиком «уровень», который между
сменами состояния не обновляется, был бы хуже прямой записи. Остальные семь писателей — реестр с
причинами в `README.md`, без правок кода.

**Четыре вопроса фреймворка-конструктора (§3.6 спеки).**

* **Универсальность.** Механизм не знает ни одного прикладного имени: каталог наполняется
  объявлениями плагинов, сборщик работает над снимком «имя → значение». Судится **положительным**
  свойством, а не грепом: плагин объявляет `zzz_made_up_level` — имя, которого нет нигде в
  репозитории, — и оно доезжает и в дерево, и в опрос (`test_plugin_levels_hazards.py`). Механизм
  с зашитым списком имён провалит этот тест по построению. Отрицательный grep отвергнут владельцем
  плана: он не отличает докстринг от кода и даёт ложные срабатывания на законных `frame_counter`
  (пример в докстринге `plugins/base.py`) и `frame_stale_drops` (счётчик SHM).
* **Отключаемость.** Хранилище создаётся лениво, на первой отдаче значения; у процесса без
  телеметрии значение просто никто не читает — это и есть отключённость. Сервисы, не принимающие
  порт (иммутабельный дубль), дают названный no-op с ОДНИМ голосом, а не `AttributeError`.
  Исключений `publish_metric` не бросает ни при какой конфигурации: уровень не имеет права ронять
  линию. Гейт остаётся единственным рычагом «не грузить»: выключил метрику — ни merge, ни дельты.
* **Единообразие.** Дорога та же, что у `log_*`, `health`, `write_document`, `write_event`,
  `flight_dump` и stats-четвёрки: `IProcessServices` → `PluginContext` → `SubPluginContext`. Порт
  объявлен вместе с атрибутом класса, обе заглушки вложенного контекста дословны сигнатурам, обе
  дороги внесены в единственное перечисление `from_parent`.
* **Меньше слоёв.** Второго реестра не заведено (Р3.5-2): имя объявляется тем же
  `declare_metric`, который уже открыл `GATED_METRICS` — один словарь с составным ключом на три
  плоскости. Второго способа посчитать те же величины тоже нет: `build_plugin_levels` один на push
  и на опрос. Новых команд ноль (`introspect.telemetry` расширена, не продублирована). Новый слой
  ровно один — хранилище `PluginLevels`, и оно держит «имя → (значение, публикатор)» под локом;
  лок нужен не ради атомарности присваивания, а потому что копия растущего словаря без него
  поднимает `RuntimeError` (писатель — поток воркера, читатель — поток heartbeat, третий —
  поток остановки плагина). Вторая редакция при этом **сняла больше, чем добавила**: три merge
  тика схлопнулись в один, политика наложения удалена целиком, отбор по каталогу ЗАМЕНЁН (не
  дополнен) проверкой владельца.

**Последствия.** У плагина появляется пятый разъём наблюдаемости; контекст, собранный вручную,
обязан нести `declare_metric`/`publish_metric` — как уже обязан нести `write_event` и `flight_dump`.
Два плагина ОДНОГО процесса, объявившие одно имя, получают `ValueError` на `configure` — громко и
намеренно: тихий выбор «побеждает последний» сделал бы показание функцией порядка импортов.
`forget_declarations` получила точечную форму (`names=...`): восстановление реестра повторным
объявлением подменяет ВЛАДЕЛЬЦА и превращает законный reload соседа в отказ — со второй редакции
это уже не гигиена, а корректность: подменённый владелец ломает сам отбор.

---

### Вторая редакция (2026-08-16): владение стережётся при публикации

**[ОТМЕНЕНО 2026-08-23 (Ф1 плана `observation-port`), см. дополнение :2563 ниже]**

**Блокер, из-за которого редакция понадобилась — воспроизведён запуском, не выведен.** Продовое
правило троттла `processes.**.state.fps: 0.05` пропускает одну запись на путь за окно. Оба merge
тика приходили в **0.5 мс** друг от друга, а сетка `time.monotonic` на Windows — **15.6 мс**, то
есть оба прихода читали один таймстамп и попадали в одно окно ВСЕГДА. Агрегат шёл первым,
плагинный `fps` вырезался вторым: merge №2 возвращал `proceed=True` с `payload={'frame_count': 40,
'drops': 0}` и **без** `rejection_reason` — потерю не видел даже отправитель. Контроль: тот же
merge без агрегата в окне проходит с `fps`; разнос на +0.051 с проходит. Наблюдаемое следствие:
оператор при остановленном захвате видел **21.4** (частота цикла воркера) вместо **0.0**. До
миграции записи разносило по фазе случайно, поэтому дефект был перемежающимся.

**Диагноз независимого разбора:** инвариант «один лист — одно значение — один владелец» существовал
только на этапе ОБЪЯВЛЕНИЯ и не действовал на этапе ПУБЛИКАЦИИ; разрешение конфликта было
делегировано транспорту (порядок прибытия + окно троттла), у которого нет для этой роли ни
семантики, ни голоса.

**Р3.5-11. Владение стережётся при публикации.** `PluginLevels` ключуется **парой
`(имя, публикатор)`**; `build_plugin_levels` берёт лист, только если объявленный владелец имени
равен публикатору, остальные претенденты на то же имя уходят в отсев — каждый своей тройкой.

**Ключ — пара, а не имя, и это найдено инъекцией, а не рассуждением** (2026-08-17). Первая
редакция этой правки ключевала хранилище ОДНИМ именем и клала рядом публикатора. Инъекция И1
(«вернуть отбор по членству в каталоге») дала **ноль** красных на обоих тестах П1 и на авторском
тесте имени-дубля: все трое сторожили имя ФРЕЙМВОРКА (`fps`), а его в дереве защищает не владение,
а fail-safe порядок сборки — уровни плагинов ложатся первыми, агрегат накрывает их сверху в том же
dict'е. По этому следу написан тест на случай, где страховки нет по построению: **сосед пишет в имя,
объявленное ДРУГИМ ПЛАГИНОМ** (оба уровня едут одним проходом `_collect_plugin_levels`, в один
словарь). Он вскрыл дефект хуже ожидаемого:

```
plugin_a.declare_metric("shared_gauge"); plugin_a.publish_metric("shared_gauge", 11.0)
plugin_b.publish_metric("shared_gauge", 99.0)      # чужое имя, объявления нет
тик -> дерево: shared_gauge = None                 (ожидалось 11.0)
```

Публикация соседа **затирала ячейку владельца**, сборщик отбрасывал затёртое по несовпадению
владельца — и лист исчезал целиком. Перехватчик не мог подменить чужое число, но мог его
**уничтожить**, и хватало одной опечатки в имени у соседнего плагина. Прямое нарушение П1 («в
дереве по этому пути остаётся значение владельца») и тот же класс, который задача чинит: конфликт
разрешало не владение, а порядок — теперь порядок вызовов `publish_metric`. Ключ-пара убирает
причину: запись владельца физически не может быть затёрта чужой.

Проверять владение прямо в `publish_metric` — отвергнуто: сломалось бы уже зафиксированное
поведение «отдал до объявления» (`test_publishing_before_declaring_keeps_the_value_and_says_it_once`),
на момент публикации объявления законно ещё нет. Ключ-пара сохраняет и его.

Голос дедуплицируется тоже **по паре**: дедуп по имени молча проглатывал бы перехватчика,
появившегося ПОЗЖЕ первого (ленивый импорт, hot-apply рецепта) — про имя «уже сказано», хотя
сказано было про другого виновника. Это тоже промах предсказания, а не догадка: инъекция «дедуп
по имени» сперва дала ноль красных, потому что первый тест сажал обоих перехватчиков в один тик,
где множество названных ещё пусто; тест переписан на разнесение по тикам. Владельца реестр знал всегда (на нём стоит отказ `_declare` второму объявителю), но
наружу не отдавал — добавлена `observability_declarations.metric_owners()`, зеркало
`declared_sources()`. Прежний отбор «имя есть в `declared_metrics()`» **заменён**, а не дополнен:
он отвечал на вопрос «такое имя кто-нибудь объявлял», и этого хватало ровно до второго писателя.
Гейтируемость сохраняется даром — лист, чей владелец совпал с публикатором, объявлен по построению
проверки, а `TelemetryGate` обходит тот же каталог.

Владелец вычисляется в ОДНОМ месте — `PluginContext._metric_owner()`, — и им пользуются все три
дороги: объявление, публикация, снятие. Выражение писалось бы одинаково во всех трёх, и разойдись
они хоть в одном звене, уровень либо не поехал бы, либо не снялся бы на остановке.

**Р3.5-12. Один merge на тик.** `_publish_metrics_to_tree`, `_publish_router_shm_stats_to_tree` и
`_publish_plugin_levels_to_tree` схлопнуты в `_publish_telemetry_to_tree`: воркеры + агрегат +
`shm` + уровни плагинов в ОДНОМ payload под `processes.<name>`. Это возврат к собственному принципу
системы (E6/Task 5.7, «один merge вместо 3W+2 set»), который первая редакция нарушила. Троттлу
больше нечего арбитрировать — не по договорённости, а потому что арбитрировать больше нечего;
побочно 3 IPC-сообщения на тик → 1.

Три ловушки объединения обработаны явно и сторожатся тестами поимённо:

1. ранний выход `not workers` жил в воркерном публикаторе и глотал только воркерные листья —
   `shm` и уровни ехали своими merge. В объединённой сборке он проглотил бы всё, поэтому его нет;
2. политика «все счётчики `shm` нулевые → не грузим дерево» — политика ПУБЛИКАТОРА, и она уцелела
   внутри общей сборки, а не исчезла вместе со снятым методом;
3. данных нет вовсе → НОЛЬ вызовов merge, а не пустой merge.

**Порядок наложения внутри payload — fail-safe, а не политика.** Уровни плагинов кладутся ПЕРВЫМИ,
агрегат фреймворка — поверх. Спор за имя до сборки не доходит: его снимает проверка владельца.

Насколько порядок страхует — **измерено, а не заявлено** (ревью З1). Прежняя формулировка обещала
«виден будет уровень фреймворка, а не подменённый»; инъекция «отбор по каталогу вместо владения»
показала, что порядок спасает **1 случай из 5** и только когда агрегат есть на том же тике:
`fps` при живом воркере — спас (`8.0`); `fps` без воркеров, `latency_ms` без замера латентности,
`effective_hz`, `shm` при нулевых счётчиках — **не спас** (`99.0` доехало, у `shm` скаляром на
месте поддерева). Честная формулировка узкая: порядок страхует `fps`/`latency_ms` при наличии
агрегата, и ничего больше. Единственный настоящий предохранитель — проверка владельца. Прежняя редакция имела ОБРАТНЫЙ порядок и называла его несущей политикой («плагин
побеждает»); политика снята целиком — и сама, и её зеркала в докстрингах `current_levels_snapshot`
и `CapturePlugin._publish_levels`. Она и не работала: троттл вырезал лист молча.

**Р3.5-13/Р3.5-15. Две величины — два имени.** Коллизия была не только в доставке, но и в МОДЕЛИ
ДАННЫХ: под `fps` ехали `max(effective_hz)` по running-воркерам (частота ЦИКЛА) и измеренная
частота захвата камеры.
**[Устарело 2026-11-21 (Task 0.8, ADR-PM-063): `fps` фреймворка больше НЕ `max(effective_hz)` по
running-воркерам. Это `effective_hz` самой медленной отработавшей стадии (пара с её `latency_ms`),
воркеры `stopped`/`completed` в пару не входят, листья могут быть `None`. Довод ниже про два разных
физических смысла остаётся верным: `capture_fps` по-прежнему отдельное имя.]** Даже при идеальной доставке лист осциллировал бы. `fps` остаётся именем
фреймворка; `CapturePlugin` объявляет и публикует **`capture_fps`** — имя называет и величину, и
владельца. Отвергнуты: `measured_fps` («измеренный кем?»), `frame_rate` (коллизия по смыслу с
настроенным `cam.actual.fps`, который пишет `camera_service`), `cam_fps` (коллизия с поддеревом
`cam.*` ДРУГОГО плагина).

Прикладной слой: glob троттла, подписи графика процесса, подпись метрики системного дашборда
(`_system_dashboard.py` — найдена грепом при исполнении, в разборе названа не была). Метка `fps`
во всех местах стала «Циклов/с»: иначе задача сняла бы ложь метки с карточки и перенесла её на
график. Схема стока и `ALLOWED_METRICS` НЕ тронуты — неизвестный лист `state.*` уезжает в
JSON-колонку `extra` (`Plugins/io/telemetry_sink/plugin.py:221-226`), то есть `capture_fps`
персистится сам, без миграции.

**Где показывается `capture_fps` — поправка владельца 2026-08-17.** Первая реализация дала ему
слот «Кадров/с» на карточке процесса (вердикт арбитра). Владелец это отменил: карточка —
generic-виджет, `_METRIC_KEYS` константа на ВСЕ процессы, и прикладное понятие «кадры» в
универсальном месте даёт вечный прочерк шести процессам из семи, а следующий домен принёс бы
«Изделий/с». Правило: **карточка показывает то, чем владеет фреймворк**. Измеренная частота
переехала в секцию «Камера (actual)» инспектора строкой «FPS (измеренный):» рядом с «FPS (по
драйверу):» (`cap.get`); подписи разведены, потому что иначе одна ложь менялась бы на другую.
Попутно исправлена посылка постановки: `camera_service` и `capture` **никогда** не живут в одном
процессе (проверено по всем 14 рецептам) — гейт секции расширен с `== "camera_service"` до
`in {"camera_service", "capture"}`, иначе новая строка была бы мертва во всех рецептах.

**Ступенька в исторической серии названа.** В колонке `fps` у `camera_0` до 2026-08-16 лежит
измеренная частота захвата (~12.5), после — частота цикла воркера (~21.4). Миграция данных не
делается намеренно: смена смысла — дефект только когда она не названа. Первоклассная колонка для
`capture_fps` — строкой в QUEUE с адресом (`schemas.py` + `ALLOWED_METRICS` + `list_range`), по
образцу вычеркнутого `state.pid`.

**Р3.5-14. Свежесть жизненным циклом.** `PluginLevels.retract(owner)` зовёт ФРЕЙМВОРК в
`ProcessModulePlugin._do_shutdown`, в блоке `finally` вокруг пользовательского `shutdown`.
Автоматика, а не «каждый плагин зовёт сам»: свойство, которое держится на памяти автора плагина,
свойством не является. TTL и штампов свежести на листьях не заведено. Снимается ПУБЛИКАЦИЯ, не
объявление: поднятый заново плагин объявится тем же владельцем (это не конфликт), а забытое
объявление восстанавливать было бы некому.

**Н1 (ревью, 2026-08-17): «уровень мёртвого исчезает» было НЕПРАВДОЙ, и правда стоила ещё одной
записи в дерево.** `retract` снимал публикацию — payload следующего тика становился чист, — а лист
в дереве жил вечно с последним значением:

```
plugin_a: probe_level = 12.5 -> тик -> _do_shutdown (retract снял 1) -> тик
payload тика 1 : {'state': {'probe_level': 12.5}}
payload тика 2 : merge не отправлен вовсе          <- payload чист, как и обещано
ДЕРЕВО         : processes.pa.state = {'probe_level': 12.5}   <- живёт вечно
```

Живьём свойство держалось лишь тем, что `CapturePlugin` сам публикует `0.0` в своём `shutdown`, —
то есть ровно «на памяти автора плагина», чего механизм обещал не допускать. Теперь `retract`
откладывает имя, и ближайшие тики говорят дереву `None` — **ограниченное число раз**
(`PluginLevels.pending_retractions` / `confirm_retracted`, см. поправку S-1 ниже: первая редакция
говорила ровно один раз, и это была вторая неправда на том же шве).

Развилка решена в пользу «сделать свойство настоящим», но НЕ новой дорогой записи:

| Вариант | Почему не он |
|---|---|
| Переписать утверждение честно («лист держит последнее значение») | оставляет оператора с показанием мёртвого плагина и возвращает гарантию на память авторов плагинов — то, что задача и убирала |
| `state.delete` на снятые имена | у `StateProxy` метода `delete` **нет** (есть только `handle_state_delete` на менеджере) — это новая публичная дорога записи в чужом модуле, с отдельными вопросами «кто владелец удаления», «под гейтом ли», «что видит подписчик». Цена не окупается: живой источник снятия сегодня один — teardown процесса. Названный апгрейд, а не отказ навсегда. **[Апгрейд состоялся 2026-08-23: `StateProxy.delete` заведён Task 2.1, снятие поддерева писателя зовёт его из тика (Ф2, Task 2.2). Строка читается как история развилки, а не как факт о коде.]** |
| `None` тем же merge (**принято**) | та же дорога, тот же владелец, то же сообщение; потребители уже готовы — VM-сеттер карточки рисует «—» на нечисловом, сток пишет NULL. Разница названа: ключ листа остаётся, значение становится «нет показания» |

Снятие идёт **вне гейта**, как `status` воркеров: гейт управляет ЧАСТОТОЙ уровня, а снятие —
однократный факт. Пропусти его гейт — и у выключенной метрики лист остался бы навсегда с мёртвым
числом, то есть гейт порождал бы ту самую ложь, которую снятие убирает. Живое значение на том же
тике побеждает отложенное снятие (плагин мог быть поднят заново).

**Граница, которую Н1 не закрывает и которая теперь названа:** живая дорога `stop_capture`
`_do_shutdown` НЕ зовёт — плагин остаётся `RUNNING`, и его уровни обязаны продолжать течь. То, что
`CapturePlugin` публикует там `0.0`, — не костыль, а плагин, сообщающий собственное состояние; это
его работа, а не подмена механизма. Механизм отвечает за ОСТАНОВЛЕННЫЙ плагин.

**Ссылка на прецедент `throttle.prune` при `state.delete` снята как неверная:** `prune` существует,
но `state.delete` на `processes.<name>` не зовёт НИКТО во фреймворке и прототипе (проверено грепом
2026-08-17). Прецедента не было — было намерение в докстринге соседнего модуля.
**[Устарело 2026-08-23: вызывающий появился — тик heartbeat'а шлёт `state.delete` на
`processes.<p>.state.plugins.<писатель>` (Ф2, Task 2.2), и `throttle.prune` на этой дороге теперь
работает не в вакууме. Проверка грепом 2026-08-17 была верна на своём коммите.]**

**S-1 (сквозное ревью этапа 6, 2026-08-17): «один раз» означало «навсегда, если не доехало».**
Н1 сделала снятие настоящим, но отдала имя РОВНО ОДИН раз и вычеркнула его **до** попытки
отправить. `proxy.merge` обёрнут в `except Exception`, значит любой отказ доставки — исключение
или тихая потеря сообщения на транспорте — хоронил снятие безвозвратно:

```
retract -> тик: take_retracted() вычеркнул 'probe_level'
              -> proxy.merge(...) БРОСИЛ (или сообщение потерялось)
              -> except: залогировали и пошли дальше
следующий тик : payload чист, имени в хранилище больше нет
ДЕРЕВО        : processes.pa.state = {'probe_level': 12.5}   <- мёртвое число, навсегда
```

Это был **единственный payload тика, не восстанавливающий себя сам**: все прочие уровни
переотправляются каждым тиком, и потеря одного сообщения им ничем не грозит. Асимметрию видно
только на отказной дороге — то есть там, где показания как раз и важны.

Форма починки:

* `_retracted` — не множество, а `dict[str, int]`: имя → сколько **успешных** утверждений дереву
  ему ещё должны. `retract` ставит `RETRACTION_REASSERT_TICKS = 3` (присваивание, не сумма:
  повторное снятие даёт полный запас, а не копит долг);
* `pending_retractions()` — чтение **без дренажа**, возвращает копию имён;
* `confirm_retracted(names)` — списание, зовётся публикатором **после** `merge`, вернувшегося без
  исключения, и только для имён, реально попавших в payload;
* провалившийся такт запас **не расходует** — иначе три провала подряд съели бы его целиком, и
  починка «повторяем на случай потери» не чинила бы ровно свой случай;
* `publish(name, owner)` убирает имя целиком: плагин, поднятый заново, не получает `None` вдогонку.

**Прежний довод против повтора остаётся верным и ничего не запрещает.** Он был против
БЕСКОНЕЧНОГО повтора: «показания нет» — не уровень, и вечная дельта на мёртвый путь есть ровно тот
трафик, который задача убирала. Здесь повтор конечен и тратится только на успехах.

**Цена названа числом.** Плагин с N уровнями при остановке добавляет N ключей в секцию `state` на 3
такта — 3N лишних листьев суммарно, потом ноль. Это событие **teardown'а, а не установившийся
режим**: в стабильно работающем процессе множество пусто и цена ровно нулевая.

Почему 3, а не «пока не подтвердят»: подтверждения о доставке у этой дороги нет вовсе — `merge`
асинхронен, и «без исключения» означает «положили в очередь», а не «дерево приняло». Конечный запас
покрывает потерю одного сообщения и не превращает снятие в вечный уровень.

**Обновлённый тест назван поимённо, а не удалён:**
`test_plugin_levels_hazards.py::TestRetractedLevelLeavesTheTree::test_the_notice_goes_out_once_not_every_tick`
→ `test_the_notice_stops_after_the_bounded_reassertion`. Он пинил верное утверждение неверного
контракта; исходную опасность («нет показания» стало вечным уровнем) он держит по-прежнему, просто
предел теперь 3, а не 1. Добавлена и нижняя граница: без неё тест был бы зелёным и на реализации,
которая не шлёт снятие вовсе.

**Н2 (ревью): исключение в пользовательском `shutdown` оставляло уровни навсегда.** Снятие стояло
ПОСЛЕ незавёрнутого `self.shutdown(ctx)`. Плагин, чей `shutdown` бросил, оставлял уровни в
хранилище: `STOPPED` не наступал, оркестратор бросок логировал и шёл дальше, три следующих тика
публиковали `{'state': {'boom_level': 7.7}}`. Симптом «камера остановлена, а частота идёт»
воскресал ровно на отказной дороге — там, где диагностика нужнее всего. Снятие переехало в
`finally`; бросок по-прежнему уходит наружу и `STOPPED` не наступает.

**Н3 (ревью): точка в имени уровня — теперь отказ, а не резидуал.** Объединение трёх merge в один
сделало достижимыми ОБЕ ветки резолва точки в `TreeStore._merge_recursive`: на первом тике ключ
ложится дословно (`state['a.b.c']`), со второго дифф отдаёт per-leaf дельту с путём
`…state.a.b.c`, и она резолвится как вложенный путь. Обе встречаются в одном узле:

```
ПРЕЖНИЙ (3 merge): state = {'fps': 8.1, 'a': {'b': {'c': 2.0}}}
НОВЫЙ   (1 merge): state = {'a.b.c': 1.0, 'fps': 8.1, 'a': {'b': {'c': 2.0}}}
                            ^^^^^^^^^^^ заморожен на первом тике, голоса нет
```

Вечно-мёртвого двойника добавила ИМЕННО эта задача — значит она его и закрывает.
`ctx.declare_metric` отказывает на точке (`ValueError` с годным именем в тексте). Одного guard'а
достаточно: имя, которое нельзя объявить, до дерева не доходит — его отвергает проверка владения.
Плоскость stats точечные имена принимает и дальше (`capture.fps`): там имя путём дерева не
становится.

**Отвергнуто с причиной.**

| Вариант | Почему нет |
|---|---|
| Узаконить наложение порядком | узаконивает гонку; на Windows-часах фаза внутри тика недостоверна (15.6 мс против 0.5 мс между merge) |
| Научить троттл приоритетам или ключу «(путь, источник)» | троттл стал бы вторым авторитетом частоты — откат ADR-PM-017. При таком ключе обе записи прошли бы, но в дереве всё равно одно значение: победил бы последний |
| Снять правила троттла со `state.*` | убирает предохранитель от runaway-публикатора, владения не лечит |
| Штамп свежести на каждом листе | удваивает дерево ради того, что даёт lifecycle-хук |
| Убрать агрегатный `fps` фреймворка | потеря универсального уровня ради одного приложения |
| «Просто снять дубль» (предложение ревью) | ход правильный, но частный: без Р3.5-11 следующий плагин снова опубликует в чужое имя, без Р3.5-12 следующая пара merge снова будет арбитрироваться троттлом. Как одиночная правка — лечение симптома со сроком годности |
| Первоклассная колонка БД под `capture_fps` | миграция схемы + вторая серия графика + whitelist — вторая задача под видом первой; потребителя колонки никто не доказал |
| Не давать `capture_fps` слота на карточке | секция «Камера (actual)» показывает НАСТРОЕННЫЙ fps (`cap.get`, пишет `camera_service`), а не измеренный — измеренная частота не была бы видна в GUI нигде, то есть лист без единого читателя |

**Названный риск, проверенный прогоном.** Один укрупнённый merge вместо трёх мог бы слить per-leaf
дельты подписок. Проверено на настоящем `StateStoreManager` + `SubscriptionManager` +
`DeltaDispatcher`: один merge из десяти листьев даёт подписчику `processes.camX.state.**` тот же
набор per-leaf дельт, что три раздельных merge с той же разбивкой
(`test_plugin_levels_ownership_acceptance.py::TestP10`).

**Резидуал закрыт, а не унаследован.** Точечное имя уровня было записано резидуалом; ревью
показало, что после объединения merge это уже не резидуал, а вечно-мёртвый лист-двойник, который
добавила эта задача. Закрыт отказом в `declare_metric` — см. Н3 выше.

### Пределы и формы, названные ревью (З2, З3, мелкое)

**З2 — предел голоса есть, предела хранилища нет.** 5000 публикаций в необъявленные имена от
одного плагина давали ОДНУ строку WARNING длиной **289 107 символов** — голос сам стал инцидентом
(прежний формат дал бы ~60 КБ, то есть новый формат подорожал впятеро). Голос обрезан по 10
записям с хвостом «…и ещё M»: назвать виновника достаточно, воспроизводить его вход не нужно.
merge при этом 0 и второй тик молчит — это было верно и осталось.

Потолок `PluginLevels` назван вслух: **предела нет**, он равен |объявленных имён × публикаторов|
(было |имён|). Тот же прогон дал 5000 записей в хранилище и 5000 пар в `_warned_rejected_levels`.
Это **runaway-плагин, а не режим работы**: имя уровня пишут руками рядом с вычислением, генерировать
их незачем. Кап не заводится, пока такого писателя нет — завести его значило бы решать, какой
уровень выбросить, не имея ни одного случая для правила. Помечено `ponytail:` в обоих местах.

**З3 — боевая форма merge даёт на первом тике ОДНУ грубую дельту.** Приёмочный П10 мержит прямо в
`processes.<p>.state` и потому измеряет per-leaf всегда; тик шлёт `merge("processes.<p>",
{"state": {...}})` — на уровень выше. Измерено на настоящем `StateStoreManager`:

```
тик 1: ['processes.P.state']                                    parts=3
тик 2: ['processes.P.state.capture_fps', 'processes.P.state.fps'] parts=4
```

Следствие названо: сток телеметрии берёт только `len(parts) >= 4`
(`Plugins/io/telemetry_sink/plugin.py`), поэтому **первый тик после старта процесса он пропускает
целиком**. Раньше это касалось `fps`/`latency_ms` (они и так ехали под `processes.<p>`), а группа
`shm` мержилась ГЛУБЖЕ (`…state.shm`) и была per-leaf с первого тика — теперь она едет вместе с
остальными. Один тик, не поток; покрыто тестом боевой формы.

**Живое подтверждение «две РАЗНЫЕ величины» получено на ОСТАНОВКЕ захвата**, а не на расхождении
при работе: `capture_fps: 0.0` против `fps: 21.4`. На стенде источник — симулятор, привязанный к
тому же циклу воркера, поэтому при работе оба дают 21.3, и расхождение там не наблюдаемо. Разными
величины делает не разница чисел на стенде, а разное определение (частота цикла против прочитанных
кадров) — и именно оно проявляется, когда захват встал, а воркер тикает.

**`PluginLevels.snapshot()` — контракт с приёмочным набором, а не мёртвый путь.** Боевых
вызывающих у него нет: сборщик читает `publications()` (ему нужен публикатор). `snapshot()`
отвечает на «какие сейчас значения» без вопроса «чьи», и этим пользуется независимая приёмка П8,
судящая «что плагин отдал» без обращения к внутренностям владения. Решение: **оставить как
тестовый/диагностический аксессор и назвать это в докстринге** — удалить его значило бы заставить
приёмочный тест читать пары и тем самым пинить внутреннюю форму хранилища, чего он делать не
должен. Оспоренное имя в проекции схлопывается, и это тоже названо: проекция ничего не решает.

**Дополнение 2026-08-19 (Ф0 Task 0.2 плана `plans/observation-port/plan.md`): владение — это ещё
и право СНЯТЬ лист, а не только право его занять.** Текст выше не переписан: вторая редакция
поставила арбитра владения на ПУБЛИКАЦИЮ и на сборку, но снятие оставила поимённым, без
владельца. Ревью S-8 нашло четыре живых дефекта одного корня, независимая приёмка их
воспроизвела (`test_plugin_levels_defect_quartet_acceptance.py`), и все четыре — про то, что
решение «чей это лист» принималось в трёх местах по трём правилам.

Что измерено ДО ремонта:

* **Д1.** Самозванец публикует в объявленное, но ещё не публиковавшееся имя владельца и штатно
  уходит → в дереве появляется лист `{'quartet_d1_level': None}`. Значение самозванца (999) не
  просачивалось никогда — а вот надгробие от него легло, и имени, у которого показания никогда не
  было, дерево стало приписывать «показания нет».
* **Д2'.** Гейт активен (`default_interval_sec` 5 с при шаге тика 1 с). Владелец опубликовал `10`
  на тике 1; перехватчик, имени не объявлявший, публикует в то же имя и уходит; на тике 2
  `due_metrics` пуст → лист владельца становится `None`. Без гейта дефект НЕ виден: сборщик кладёт
  свежее значение владельца поверх надгробия и маскирует его. То есть симптом появляется ровно там,
  где гейт работает как задумано.
* **Д3.** Владелец снял метрику, самозванец продолжает публиковать в это имя → снятие не доехало
  **ни разу за 3 тика** (весь запас `RETRACTION_REASSERT_TICKS`), потому что чужая публикация
  отменяла запас по имени. Контроль без самозванца: снятие доезжает первым же тиком.
* **Д4, вторая половина (проводка).** `PluginOrchestrator.plugins` — реестр для shutdown
  (инвариант H-2: плагин с упавшим `configure()` остаётся в списках, иначе некому освободить уже
  захваченный ресурс). `GenericProcess._init_data_pipeline` читал его как «живые плагины»: в
  реестре `create_worker` стояло `['source_producer_hazard_bad_source',
  'source_producer_hazard_good_source']`, и `SourceProducer.run_loop` звал `produce()` у плагина в
  IDLE — **7 вызовов за 0.2 с**, у плагина, чей `configure()` не отработал.

Решение — четыре точки, ни одного нового механизма:

1. `PluginLevels.retract` откладывает снятие ТОЛЬКО для имён, где уходящий — объявленный владелец.
   Его публикации в чужие имена по-прежнему удаляются (это его записи), но надгробие на чужой лист
   он не кладёт. Диагональ «перехватчик уходит, владелец жив» теперь разобрана в докстринге, а не
   только упомянута.
2. `PluginLevels.publish` отменяет отложенное снятие ТОЛЬКО когда публикует владелец имени.
   Случай «отдал ДО объявления» не задет и разобран явно: владельца на тот момент нет, значит и
   отмены нет, а отменять там нечего по построению — в `_retracted` попадают только объявленные
   имена своего владельца. Само значение, как и прежде, сохраняется безусловно.
3. «Живое побеждает» в тике heartbeat сверяется с ДО-гейтовым владельческим срезом, а не с
   пост-гейтовым payload'ом. Лист, который гейт придержал на этом тике, показание ИМЕЕТ. Второго
   сборщика и второго прохода по хранилищу это не стоило: гейт в `build_plugin_levels` — чистый
   фильтр имени ПОСЛЕ отбора по владению, поэтому тик собирает срез один раз без гейта и
   фильтрует его на месте (Р3.5-12 «один merge за тик» не тронут). Равенство двух дорог сторожит
   авторский тест — иначе расхождение push/poll было бы видно только на стенде.
4. Фаза 2 оркестратора зовёт `_do_start` только для плагинов в READY, а проводка данных создаёт
   рабочий поток только **источникам** в RUNNING. H-2 сохраняется буквально: не поднявшийся
   остаётся в `_plugins`/`_contexts` ради shutdown — он просто не стартует и не получает воркер
   (стало **1** воркер вместо 2), и каждое такое исключение проговаривается в журнал поимённо.
   Раньше защита срабатывала этажом ниже (`_do_start` требует READY), ценой лживой строки журнала
   «start() в состоянии idle» на каждый упавший плагин: отказ `configure()` выглядел вторым,
   независимым отказом старта.

   **Формулировка «упал configure» была узкой** (ревью, итерация 1): `_do_start` ставит RUNNING
   ПОСЛЕ вызова `start(ctx)` (`plugins/base.py::_do_start`), поэтому фильтр отсекает и плагин,
   чей **`start()`** бросил (он остаётся в READY). Верное условие — «не дошёл до RUNNING»,
   независимо от того, на каком из двух шагов отказал.

   **Фильтр стоит ТОЛЬКО на источниках, и это граница, а не экономия** (блокер ревью, итерация 1).
   Первая редакция правки фильтровала список ДО разделения на source/processing и тем снимала
   механизм фреймворка: у processing-плагина позиция в списке — штатная дорога предохранителя.
   `PipelineExecutor._build_active_steps` ставит `SuspectTagStep` НА ПОЗИЦИЮ критического
   bypassed-плагина, а `PluginOperationStep` тегирует `inspection_status="not_inspected"`.
   Воспроизведено (боевой boot, критический processing-плагин с падающим `configure`,
   `error_max_consecutive_fails=1`): с широким фильтром `PipelineExecutor._plugins =
   ['passthrough']`, на выходе `{'bottle_id': 2, 'frame': 'f'}` — `inspection_status`
   ОТСУТСТВУЕТ; со списком оркестратора `_plugins = ['critical_inspector', 'passthrough']`,
   проход 1 → `inspection_status: 'not_inspected'`, проход 2 → `'suspect'`. То есть батч уезжал
   молча, как будто инспекция была. Сегодня латентно (`error_critical_plugins` в прод-конфигах не
   выставлен, читателей `inspection_status` вне фреймворка нет), но снятый механизм фреймворка —
   ровно тот случай, ради которого правило framework-first и написано.

**Отвергнуто: проверка состояния плагина внутри `SourceProducer.run_loop`.** Она сделала бы
зелёным приёмочный тест `test_d4_source_producer_still_calls_produce_without_state_gate`, но
контракт исполнителя («дали плагин — зову produce») запинен двумя боевыми тестами
(`test_cycle_metrics.py::test_source_producer_reports_hz` гоняет цикл на плагине в IDLE,
`test_frame_log_correlation.py::test_source_records_carry_the_freshly_born_trace` — на утином
объекте БЕЗ атрибута `state`, для которого проверка стала бы молчаливой дырой). Решение «кому
нельзя работать» принимается на проводке, где известна причина; тот тест помечен
`xfail(strict=True)` с указанием, что именно проверено, а остаток занесён в `plans/QUEUE.md` как
S-31 (перенести решение о годности в единый шов вызова `PluginRunner`).

**Цена вопроса «чьё это имя» на горячем пути названа числом** (ревью, итерация 1). Правка 2
спрашивает владение в КАЖДОМ `publish`, а `publish` зовут потоки воркеров. Замер (20 000 вызовов
`PluginLevels.publish`): база до правки **0.27 мкс/вызов**; через `metric_owners()` (копия среза
реестра под процессным локом) — **1.14** при 3 объявленных метриках, **4.52** при 50, **33.35**
при 500, то есть линейно по реестру. Заведено точечное чтение `metric_owner(name)` в
`observability_declarations` (одно обращение к словарю под тем же локом, без копии) — после него
**0.57 / 0.59 / 0.59 мкс** на тех же 3 / 50 / 500 объявлениях: зависимость от размера реестра
снята, остаток над базой — один lookup и захват лока. `retract` по-прежнему берёт всю карту
(`metric_owners()`): он редкий, и точечная функция обошлась бы ему дороже.

**Живая ручка «выключить плагин» в проде ЕСТЬ, но снятия не порождает** (уточнение ревью):
`PluginOrchestrator.set_enabled` проверяется только в `PluginRunner.call_process`, состояния
плагина не меняет и `_do_shutdown` не зовёт. Вывод «снятию не на чем доехать» в силе — неточной
была посылка «ручки нет вовсе».

**Побочная находка ремонта: авторский тест пинил дефект как контракт.**
`test_plugin_level_retraction_hazards.py::test_a_live_value_from_ANOTHER_publisher_also_cancels_by_name`
утверждал «отмена идёт по ИМЕНИ, кто бы ни публиковал», с верным доводом («лист в дереве один») и
неверным выводом. Тест перевёрнут, а не удалён, и причина названа в его докстринге. Там же
вскрылось второе: пять тестов того же файла работали с НЕОБЪЯВЛЕННЫМИ именами, то есть на входе,
которого у механизма больше нет, а ещё пять при этом оставались зелёными ВАКУУМНО (при пустом
`_retracted` любое отрицание истинно). Файл получил явную предпосылку — объявление имён фикстурой.

**Счёт починки вакуума был завышен и исправлен ревью (итерация 1): предпосылку получили все пять,
но ЯКОРЬ — сначала только два.** Предпосылка возвращает тесту вход, но не делает его способным
покраснеть: под инъекцией «`retract` перестал откладывать» три теста
(`test_over_confirming_does_not_drive_the_counter_negative`,
`test_a_live_value_removes_the_name_entirely`, `test_confirming_an_unknown_name_is_silent`)
оставались зелёными, потому что все их assert'ы — отрицания. Каждому добавлен якорь
существования в том же тесте (`pending_retractions() == {"probe"}` до отрицания); потоковый
получил `max_seen > 1` — «словарь запасов реально рос во время чтения».

**Снято уверенное объяснение без воспроизведения.** Докстринг потокового теста утверждал, что
`set(self._retracted)` под вставкой из другого потока поднимает `RuntimeError` и тем ловит снятый
лок. Измерено инъекцией «лок снят»: **10 из 10** прогонов зелёные в обеих редакциях — в CPython
3.12 `set(d)` идёт одной C-итерацией под GIL. Объяснение заменено на то, что тест сторожит на
самом деле (три роли ходят по хранилищу одновременно, ни одна не падает, множество непусто).

### ADR-PM-038 — дополнение по Ф1 «порта наблюдений» (2026-08-20, Task 1.2): владение = путь, арбитраж удалён целиком

**Статус раздела «Владение стережётся при публикации» и всего, что к нему привязано (Р3.5-11,
голос про самозванца, парный ключ, `metric_owners()`, поимённое снятие) — ОТМЕНЁН этим
дополнением.** Формулировки «Правило второе: публикуй в СВОЁ имя» и «Хранилище ключуется парой
`(имя, публикатор)`», которыми README.md модуля до 2026-08-20 описывал вторую редакцию, относятся
к УДАЛЁННОМУ механизму — README правится этим же коммитом.

**Контекст.** Вторая редакция (выше, Р3.5-11…Р3.5-15) закрыла конкретный блокер — публикация
соседа затирала ячейку владельца, — но не закрыла класс. Разбор `plans/observation-port/plan.md`
§1 (досье S-8, 2026-08-19) насчитал у плоскости уровней **шесть уникальных машин**: каталог
владения, парный ключ, арбитр owner==publisher, поимённое снятие с запасом переутверждений, голос
про самозванца — которых нет ни у одного из 27 модулей фреймворка. Решение «чей это лист»
принималось в ТРЁХ местах по ТРЁМ правилам (объявление, публикация, снятие), и это разночтение
дало четыре живых дефекта одного корня (A1, A2, B, отмена снятия чужой публикацией — разобраны
дополнением 2026-08-19 выше). Арбитраж лечил симптомы на границе трёх правил; корень — сама идея,
что ИМЯ является адресом, за который можно спорить.

**Решение владельца (2026-08-19, дословно): «Тоже самое как сделано для общения —
router_manager, command_manager, channel_routing_module и тп. Использовать готовые модули и
инструменты по максимуму… сделать один порт наблюдений».** Из него выведен принцип конструкции:
**владение = путь.** Каждый писатель публикует только в своё поддерево — ровно как воркеры уже
публикуют в `workers.<w>.*`, а health-репортер подписывает записи своим контекстом
(`process_module/health/state.py:422-431`). Уровень плагина теперь адресуется путём
`processes.<процесс>.state.plugins.<писатель>.<имя>` (`heartbeat/telemetry.py::PLUGINS_SUBTREE_KEY`,
`PluginLevels`), а не парой `(имя, публикатор)`. Два плагина, объявившие одинаковое имя метрики,
дают ДВА РАЗНЫХ листа дерева (`plugins.a.fps` и `plugins.b.fps`) — спорить за имя стало
**синтаксически невозможно**: конфликт не разрешается проверкой, а перестаёт быть достижимым
состоянием, потому что писатель — сегмент пути, а не значение поля.

**Почему не «починить парный ключ дальше» (отвергнутая альтернатива).** Вторая редакция уже была
починкой того же рода — с парного ключа на дедуп по паре, на конечный запас переутверждений — и
каждая починка закрывала один найденный дефект, оставляя класс живым (S-8 насчитал четвёртый
дефект того же корня уже ПОСЛЕ второй редакции, дополнение 2026-08-19). Очередная починка сузила
бы вероятность, но не убрала бы сам вопрос «чей это лист», который и порождает класс. Отвергнуто
владельцем как лечение симптома.

**Что удалено поимённо** (полная инвентаризация — `plans/observation-port/plan.md` §9, блок Ф1;
Task 1.1 того же плана — инвентарь читателей ДО удаления):

1. **Арбитр owner==publisher** — сверка объявленного владельца имени с публикатором при сборке
   дерева (`build_plugin_levels`, ветка `owner is None or owner != publisher` прежней редакции).
   Сборщик стал чистой проекцией хранилища `writer → {имя → значение}` в поддерево
   `{"plugins": {писатель: {имя: значение}}}` — второго прохода с отбором нет.
2. **Ключ-пара `(имя, публикатор)`** в `PluginLevels._values` — заменён на двухуровневый
   `писатель → {имя → значение}` (путь ownership, `heartbeat/telemetry.py::PluginLevels`).
3. **`observability_declarations.metric_owners()` и точечный `metric_owner(name)`** — сняты
   вместе с каталожным владением метрик. У метрик (`KIND_METRIC`) второе объявление того же имени
   стало идемпотентным no-op (`observability_declarations.py::_declare`); у лог-источников
   (`KIND_LOG_SOURCE`) отказ `ValueError` НЕ снят и остаётся намеренно — имя лог-источника
   по-прежнему адрес правила, а имя метрики адресом быть перестало (расхождение объяснено в
   шапке `observability_declarations.py`).
4. **Голос про самозванца и дедуп-множество** — `_warn_rejected_levels` /
   `_warned_rejected_levels` (`process_heartbeat.py`). Отсеивать больше нечего: недекларированная
   публикация едет легально под дефолтным правилом гейта (`TelemetryGate.due_metrics`, параметр
   `extra` — гейт тотален и по каталогу, и по факту наличия листа в хранилище).
5. **Поимённое снятие**: `_retracted`, `pending_retractions()`, `confirm_retracted()`,
   `RETRACTION_REASSERT_TICKS`, `None`-надгробия (`telemetry.py`, `process_heartbeat.py`) —
   вырезаны ВМЕСТЕ с арбитражем, а не подравнены под новую форму. Причина не косметическая:
   Ф0-фильтр снятия стоял на `metric_owners()` (удалённом п.3), а писатель надгробий клал плоское
   `state[имя] = None` со стражем `if name not in state` — во вложенной форме этот страж ВСЕГДА
   истинен для плагинных имён, и надгробие легло бы на ПЛОСКИЙ путь при живом писателе (форма-дефект
   A1, найден при планировании, до кода). Интерим-механизма не заводилось: замена — снятие
   ПОДДЕРЕВОМ писателя (`PluginLevels.retract(writer)` = `pop(writer)`) целиком, а полное удаление
   узла дерева (`state.delete`) приходит вторым шагом той же неделимой поставки (Ф2 плана); между
   Ф1 и Ф2 механизма именного снятия в дереве нет вовсе — фазы не разделяются на промежуточный
   релиз намеренно (§ «Ф1 и Ф2 — одна неделимая поставка», решение владельца по итогам ревью
   плана, блокер Б2).

**Что осталось не тронутым.** Каталог имён `declared_metrics()`/`gated_metrics()` жив — им
по-прежнему резолвит правила `TelemetryPublishConfig` publisher-gate и строит авто-строки GUI;
`declare_metric` теперь каталожная запись, а не право на имя (`observability_declarations.py`,
`plugins/base.py::PluginContext.declare_metric`). Гейт продолжает матчить по ИМЕНИ ЛИСТА
(суффиксу), а не по пути дерева — существующие правила конфига `telemetry.publish.metrics.<имя>`
действуют без миграции; glob-язык по пути (`processes.*.state.plugins.*.fps`) — предмет
следующей фазы (Ф4), не этого дополнения.

**Открытая точка в имени, которую Ф1 сама завела и сама закрыла.** Путь листа собирается
конкатенацией писателя и имени; точка в любом из двух сегментов резолвится по-разному до и после
появления узла (тот же класс, что Н3 у второй редакции выше) и оставляет вечно-мёртвый
лист-двойник. До Ф1 точечное имя не пропускал арбитр — после Ф1 арбитра нет, и пропускать
некому. Закрыто явным guard'ом на СВОЁМ такте (`plugins/base.py`, рядом с `publish_metric`):
имя или писатель с точкой не публикуется, WARNING один раз на пару.

**Последствия.** Класс «спор двух писателей за один лист» больше не чинится инвариантом — он
структурно недостижим: писатель определяет путь построением ключа, а не проверкой. Цена — лист
плагинной метрики теперь на сегмент глубже (`state.plugins.<писатель>.<имя>` вместо
`state.<имя>`); все читатели плоского пути мигрируют отдельно (`plan.md`, Task 1.4). Reversible:
нет без ревёрта Ф1 целиком — снятие возвращается в Ф2 тем же принципом (поддерево, не имя), и
интерим-формы у пары фаз не существует.

### Дополнение (Ф2, Task 2.2, 2026-08-23): снятие доведено до дерева — по писателю, с конечным запасом

Вторая половина неделимой поставки исполнена: обещание «уровень мёртвого писателя исчезает»
стало настоящим не в хранилище, а в ДЕРЕВЕ.

- **Адрес снятия — писатель, а не имя.** `retract(writer)` записывает уход в ведомость
  `PluginLevels._departed` с запасом `DEPARTED_DELETE_BUDGET = 3`; тик
  (`ProcessHeartbeat._delete_departed_subtrees`) шлёт
  `proxy.delete("processes.<p>.state.plugins.<писатель>")`. Имя листа в этой дороге не
  участвует нигде — форма-дефект A1 («надгробие на чужой лист при живом писателе») не
  выразима: ключ ведомости и ключ значений — один и тот же сегмент пути.
- **`None` как «показания нет» удалён из мира.** Нет писателя — нет узла. Потребители,
  рисовавшие «—» на нечисловом, рисуют то же на отсутствии (проверено Task 1.4).
- **Запас конечен и тратится ТОЛЬКО на успехе вызова.** «Успех» на этой дороге означает
  ровно «вызов вернулся без исключения»: `StateProxy.delete` — fire-and-forget,
  `_send` ловит ошибку транспорта сам, ответа обработчика отправитель не видит. Отсюда обе
  половины решения: повторять (тихая потеря ниже по стеку иначе хоронит снятие) и
  ограничивать повтор числом (подтверждать не о что, «до подтверждения» означало бы
  «каждый тик до конца жизни процесса», то есть цену по времени вместо цены по событию).
  Исключение запаса не стоит — сообщение из процесса не вышло.
- **Порядок внутри тика — часть механизма, а не оформление.** Снятие стоит ДО сборки
  уровней и ДО раннего выхода «нечего слать». Инъекция «снятие в конец тика, под ранний
  выход» красит 8 тестов, из них приёмочный С1 — ровно случай «ушёл последний писатель
  процесса, публиковать больше нечего».
- **Названная цена.** Прокси, чей `delete` падает КАЖДЫЙ раз, держит писателя в ведомости
  бессрочно и стоит одной пойманной попытки за тик; ограничитель — число писателей, не
  время. Воспроизведено тестом (`test_writer_retraction_hazards.py`, класс про исключение:
  пять отказов подряд, снятие состоялось на шестом тике после «починки транспорта»).
- **Что НЕ входит:** снятие фреймворковых агрегатов (`fps` при исчезновении воркеров) живёт
  по старым правилам — отдельная тема, в этот план не входит.

Reversible: yes — ревёрт возвращает состояние Ф1 (лист живёт в дереве после остановки
плагина), новых полей в контрактах сообщений не заведено; дорога `state.delete` существует
независимо (Task 2.1, `state_store_module`).

## ADR-PM-039: `default_enabled` — глобальный выключатель publisher-gate одним полем

**Статус:** принято
**Дата:** 2026-08-18
**Refs:** plans/telemetry-stage6.md (самопроверка Task 3.5, пункт «НЕ СДЕЛАНО. Пара маркеров
ON/OFF для флипа РТ-2», строки ~1497-1518), ADR-PM-018 (publisher-gate), ADR-PM-038 (уровень
плагина — тот же гейт, тот же каталог `gated_metrics()`), `configs/telemetry_publish_config.py`
(`TelemetryPublishConfig.resolve`), `backend/assembly/assembler.py::BlueprintAssembler.
_resolve_telemetry` (слияние global/per-process)

**Контекст.** Самопроверка Task 3.5 назвала щель поимённо: «Погасить push конфигом сегодня
НЕЧЕМ: `TelemetryPublishConfig.resolve` для метрики без правила возвращает `(True,
default_interval_sec)` … а в `TelemetrySection` глобального выключателя нет — есть только
`publish.metrics` и `throttle`. Значит «выключить» = перечислить ВЕСЬ каталог поимённо». Каталог —
per-process (5 имён у процесса без `capture`, 8 — с ним, ADR-PM-038) и растёт молча на каждом
`declare_metric` при импорте плагина/производителя. Явный список («каждой из восьми метрик
`enabled: false`») верен ровно для текущего состава каталога и протухает без единого голоса при
следующем `declare_metric` — то есть решение «через явные правила» не масштабируется, а не просто
неудобно. Флип РТ-2 (план `telemetry-stage6.md`) требует пары маркеров ON/OFF для ВКЛАДКИ, и ON-
половина («погасить push, вкладка остаётся живой опросом») не выполнима честно, пока «погасить»
физически нечем выразить одной ручкой.

**Решение.** Одно новое поле `TelemetryPublishConfig.default_enabled: bool = True`. Отвечает на
вопрос «что делать с метрикой, для которой в `metrics` нет правила» — ровно тот вопрос, на который
`resolve()` уже отвечал, только раньше ответ был зашит литералом `True`. `resolve()` меняется на
одну строку: `rule is None → return (self.default_enabled, self.default_interval_sec)`.
`default_enabled=False` переворачивает секцию в белый список: неизвестная метрика выключена, пока
её явно не включит `metrics[<имя>].enabled=true` (точечный opt-in остаётся рабочим — он идёт через
ветку с найденным правилом, `default_enabled` её не касается).

**Дефолт `True` — не косметика, а условие обратной совместимости.** Каждый существующий процесс,
где секция `telemetry.publish` уже задана (даже пустым `{}`), обязан продолжать публиковать всё —
иначе добавление поля само стало бы флипом РТ-2 явочным порядком, без пары маркеров ON/OFF и без
живых чисел, которых требует гейт этапа 6.

**Слияние с рецептом сохраняет глобальный `default_enabled` без специального кода.**
`BlueprintAssembler._resolve_telemetry` (`assembler.py:206-226`) сливает глобальную секцию
(конструктор) и per-process `blueprint.processes[].telemetry` через `deep_merge` — рекурсивный
merge ПО КЛЮЧУ, а не замену секции целиком (`multiprocess_framework...data_schema_module.
deep_merge`, тот же символ, что и в `assembler.py`). Рецепт, переопределяющий только `metrics`
(частый случай — точечный `opt-in`/`opt-out` одной метрики), НЕ стирает глобальный
`default_enabled`, потому что не упоминает этот ключ вовсе, и рекурсия трогает только ключи,
реально присутствующие в overlay. Явно заданный per-process `default_enabled` по тем же правилам
ПОБЕЖДАЕТ глобальный (overlay сильнее base при конфликте) — процесс волен переопределить флип для
себя одного. Проверено тестом, воспроизводящим ровно эту форму вызова (framework не имеет права
импортировать prototype, R2 — тест не ввозит сам `BlueprintAssembler`, а гоняет `deep_merge` той же
формой, какой пользуется сборщик): `test_telemetry_default_enabled_hazards.py::
TestBlueprintMergePreservesGlobalDefaultEnabled`.

**Обратная совместимость трёхзначна, а не двузначна — и это названо явно, чтобы не слиплось в
рефакторинге.** «Секции `telemetry` нет вовсе» и «`default_enabled=False`» звучат похоже
(«метрики не идут»), но физически противоположны. `_build_telemetry_gate()`: нет секции/нет
`publish` → `None` (гейта нет, легаси-путь). `_loop` (`process_heartbeat.py:165`):
`allowed_metrics = gate.due_metrics() if gate is not None else None`. У `build_worker_telemetry.
_ok()` (`heartbeat/telemetry.py`) `None` значит «всё разрешено», пустое множество — «ничего не
разрешено». `default_enabled=False` строит АКТИВНЫЙ гейт, чей `due_metrics()` пуст → в `_loop` это
`allowed_metrics=set()`, не `None`. Рефакторинг вида «`if not allowed_metrics: allowed_metrics =
None`» (интуитивно безобидный — оба состояния falsy) превратил бы `default_enabled=False` в
тихий no-op. Названная опасность закреплена тестом, наблюдающим не только `due_metrics()`, но и
итоговый payload `build_worker_telemetry` для одного и того же снимка воркера под обоими режимами:
`TestNoGateIsNotTheSameAsDefaultEnabledFalse::test_downstream_payload_is_opposite_not_merely_absent`.

**Отвергнуто с причиной.**

| Вариант | Почему нет |
|---|---|
| Явно перечислить `enabled: false` на каждую метрику каталога (рецепт из самопроверки Task 3.5) | верно ровно для текущего состава каталога; протухает без голоса на первом же новом `declare_metric` — ровно проблема, которую задача закрывает, а не решение |
| Глобальный флаг ВНЕ `TelemetryPublishConfig` (например `telemetry.enabled: bool` рядом с `publish`) | развело бы решение «публиковать ли неизвестную метрику» на ДВА источника правды (новый флаг снаружи + `resolve()` внутри); `resolve()` — единственное место, где это решение принимается сегодня, второй адрес для того же вопроса — тот же класс расхождения, что уже чинили Router/канал (`ROUTING_GLOSSARY.md`) |
| `default_enabled` без изменения дефолта (например `False` по умолчанию) | ломает КАЖДЫЙ процесс с уже заданной (даже пустой) секцией `telemetry.publish` — не расширение контракта, а breaking change без причины |

**Флип РТ-2 этой задачей НЕ выполняется** — `system.yaml` остаётся с закомментированным блоком
`telemetry`, флаг нигде не выставлен `false`. Задача делает флип ВЫРАЗИМЫМ одной ручкой; сам флип
(с парой маркеров ON/OFF для вкладки и живыми числами трафика) — предмет отдельного шага, как и
было решено владельцем при старте 3.5 (порядок «3.5 → флип РТ-2 → гейт этапа», не пересмотрен).

**Ред. 2026-08-18 (ревью, блокер Б1): рантайм-правка в дефолтном режиме `replace` молча СНИМАЕТ
флип.** Воспроизведено на боевых `ProcessHeartbeat._build_telemetry_gate` + `apply_telemetry_reconfigure`:
boot `telemetry.publish = {default_enabled: false, metrics: {fps: {enabled: true}}}` даёт
`due_metrics=['fps']`; `telemetry.reconfigure` БЕЗ ключа `telemetry_mode` (дефолт команды —
`"replace"`, `builtin_commands.py:2279`) с телом `{"publish": {"metrics": {"fps": {...}}}}` —
не упоминающим `default_enabled` — возвращает поле к схемному дефолту `true` и расширяет каталог
разрешённых метрик с одной (`fps`) до всех пяти фреймворковых. **Семантика `replace` сама по себе
корректна и не меняется** (полная замена секции — контракт Task 5.10.f) — ломается посылка ЭТОЙ
ручки: `default_enabled`, поставленный boot-конфигом, не переживает точечную правку СОСЕДНЕЙ
метрики в режиме по умолчанию, потому что тело точечной правки не обязано (и обычно не будет)
повторять `default_enabled` — отсутствующий в присланном dict ключ берёт схемный дефолт, а не
текущее значение гейта. Голоса при этом нет: `apply_telemetry_reconfigure` возвращает
`{"publish": true}`, отказа нет, `default_enabled` в ответе не отражается. Контроль
`telemetry_mode: merge` держит флип (`due_metrics` остаётся `['fps']`) — практическое правило:
флип, поставленный `default_enabled=false`, переживает только точечные (`merge`) правки; `replace`
без явного `default_enabled` в теле возвращает схемный дефолт. Закреплено тестом
`test_telemetry_default_enabled_hazards.py::TestReplaceModeDropsDefaultEnabledSilently`.

## ADR-PM-040: Исполнение флипа РТ-2 — `default_enabled: false` в боевом `system.yaml`

**Статус:** принято
**Дата:** 2026-08-18
**Refs:** ADR-PM-039 (ручка `default_enabled` — эта запись её не повторяет, только
исполнение), `plans/telemetry-stage6.md` (Task РТ-2), `multiprocess_prototype/backend/
config/system.yaml` (боевой конфиг), `multiprocess_framework/modules/process_module/
tests/test_rt2_config_flip_acceptance.py` (независимая приёмка A4-A6),
`multiprocess_prototype/backend/tests/test_rt2_config_flip_acceptance.py` (A1-A3)

**Контекст.** ADR-PM-039 сделала флип РТ-2 выразимым одним полем, но сама секция
`telemetry.publish` в боевом `system.yaml` оставалась закомментированной целиком — гейта
не было вовсе (легаси-путь, `allowed_metrics=None` в `_loop`). Эта запись — про исполнение
того шага: механизм (`resolve()`, слияние с рецептом, трёхзначная обратная совместимость)
не меняется и здесь не повторяется, см. ADR-PM-039.

**Решение.** Секция `telemetry.publish` раскомментирована:

```yaml
telemetry:
  publish:
    default_enabled: false
    default_interval_sec: 1.0
    metrics: {}
```

Флип полный, не частичный (решение владельца, 2026-08-18): `metrics` пуст, белого списка
нет ни для одной метрики — push уровней в дерево StateStore выключен целиком, GUI живёт
опросом (`TelemetryPoller`, 1/с). Подсекция `telemetry.throttle` НЕ тронута и остаётся
закомментированной — центральный троттл продолжает получать полный дефолтный набор из
**восьми** правил (`_default_throttle_rules`, `manager_setup.py:48-63`); закомментированный
пример throttle содержит только три, и его раскомментирование было бы ОТДЕЛЬНЫМ решением,
которое эта задача не принимает.

**Измерено на живом стенде** (сравнение `introspect.telemetry` до/после на одном прогоне):

- трафик плоскости уровней целиком: 20.90 → 16.56 дельт/с (−20.8 %);
- по путям, которыми владеет гейт: 5.00/с → **0.00/с**, ноль держался **122.6 с подряд**
  при ненулевом контроле в том же потоке измерения (`uptime` 15.9/с, `io_peek` 13.3/с) —
  контроль исключает «замер попал в паузу публикации», гасит именно гейт;
- гаснет **32** пути, остаётся **24**; в гаснущие попадает производная
  `system.health.avg_fps` — её нет ни в одном каталоге `gated_metrics()` процесса (сама
  метрика не декларируется `declare_metric`, она считается из уже собранных уровней);
- опрос покрывает всё гасимое: для процесса с плагином захвата каталог — восемь имён, все
  восемь присутствуют в `introspect.telemetry` → `levels` (шесть под `state.*`: `fps`,
  `capture_fps`, `latency_ms`, `frame_count`, `drops`, `shm`; два под `workers.<w>.*`:
  `effective_hz`, `cycle_duration_ms`) — флип не создаёт слепых пятен для GUI.

**Отвергнуто.** Частичный флип (белый список из части каталога — например, оставить
`fps`/`shm` включёнными явным правилом) — тот же аргумент, которым ADR-PM-039 отвергла
явное перечисление: список пришлось бы синхронизировать с каталогом, который растёт молча
на каждом новом `declare_metric`. Владелец выбрал `metrics: {}` — не потому что
перечисление невозможно, а потому что оно снова протухло бы без голоса.

---

## ADR-PM-041: Политика порта наблюдений — в секцию `observability`, `telemetry.publish` остаётся ИМЕНОВАННЫМ источником

**Статус:** принято
**Дата:** 2026-08-25
**Refs:** plans/observation-port/plan.md (Ф4, задача 4.1, шаги 1/3/7 и блок решения владельца
2026-08-25 — вариант «в»), ADR-PM-018 (publisher-gate), ADR-PM-039/040 (`default_enabled` и
боевой флип РТ-2), ADR-PM-038 (владение = путь), `configs/observation_policy.py`,
`configs/observability_config.py` (поле `observation`), `managers/observability_reload.py`
(`apply_observation_policy`)

**Контекст.** Ф1 развела листья плагинов и агрегат фреймворка по РАЗНЫМ путям
(`processes.<P>.state.plugins.<писатель>.<имя>` против `processes.<P>.state.<имя>`), но решение
«поедет ли метрика» осталось по ИМЕНИ ЛИСТА: `TelemetryPublishConfig.resolve` смотрит
`metrics.<суффикс>`, а `TelemetryGate.due_metrics` отдавал ОДНО множество имён обоим сборщикам
(тик `_loop` в `heartbeat/process_heartbeat.py`). Следствие воспроизводится за пять строк: правило
про плагинный `fps` неизбежно задевает фреймворковый `fps`, потому что общий у них ровно ключ
решения. Адресовать одну плоскость, не задев другую, было невыразимо в принципе.

**Решение.**

1. **Ключи политики — в секцию `observability`, поле `observation`** (`ObservationPolicyConfig`),
   в тех же четырёх слоях L0-L1-L2-L3, что и логи, и через ту же единственную точку раскладки
   `apply_observability_layers`. Пятая дверь конфига не открывается — прецедент и довод те же,
   что у `documents` (Ф8.5), `events` (Ф4) и `flight` (Ф5): это не параметр менеджера, а
   политика, у которой есть свой живой получатель, поэтому в `expand_observability` она не
   раскладывается.
2. **`telemetry.publish` не становится второй дверью и не удаляется**: её читает ТА ЖЕ сборка как
   ИМЕНОВАННЫЙ источник (`ObservationPolicy(config, legacy)`), а провенанс называет её вслух
   литералом `whitelist` и адресом `telemetry.publish`. Прод-конфиги работают без правок:
   вне поддерева порта решение принимает по-прежнему она (deny-by-default + белый список), и
   правило `metrics.fps` продолжает действовать на `processes.<P>.state.fps` буквально.
3. **Срок жизни легаси-чтения — до Ф5 плана `observation-port`, и это НЕ «навсегда» и НЕ
   «до следующего релиза».** Ф5 сводит числа к одному писателю (порт = `LoggerCore` плоскости
   метрик); пока у чисел ДВЕ пишущие дороги, у частоты обязаны быть два описания, и снять одно
   из них сейчас значило бы отменить настройку боевого `system.yaml` без замены. Условие снятия
   названо проверяемо: легаси-чтение уходит, когда `processes.<P>.state.<имя>` перестанет быть
   отдельной пишущей дорогой. До тех пор двойное чтение — часть контракта, а не долг
   «когда-нибудь», и его цена названа ниже.

**Срок пересмотрен задачей 2.12 плана `observability-closure` (2026-09-03), потому что прежний
якорь МОЛЧА ИСТЁК.** Формулировка выше («до Ф5 плана `observation-port`») к этому дню уже
недействительна: Ф0–Ф5 плана `observation-port` **закрыты**, а легаси-чтение по-прежнему в дереве
(`process_module/configs/observation_policy.py`: `LEGACY_SOURCE_NAME = "telemetry.publish"`,
`SOURCE_LEGACY`, `_translate_legacy_rules` — живы и вызываются). Срок прошёл, и никто этого не
заметил: фазовый якорь не подаёт сигнала в момент истечения, он просто перестаёт быть правдой.
Это ровно тот класс, ради которого правило «условие снятия обязано быть проверяемым» и заводилось,
применённый к самому условию снятия.

Что действует теперь — три записи, из которых побеждает **сработавшая первой**:

1. **Проверяемое условие (главное, не изменилось):** легаси-чтение уходит, когда
   `processes.<P>.state.<имя>` перестанет быть отдельной пишущей дорогой. Это по-прежнему
   единственное условие, снятие по которому безопасно.
2. **Жёсткий верхний предел:** не позже, чем `plans/observability-closure/plan.md` получит фазу
   **Ф6**. Сегодня плана Ф6 нет (фаз ровно шесть файлов, Ф0–Ф5), так что предел ещё не наступил;
   в момент появления Ф6 легаси-чтение обязано либо уйти, либо получить НОВОЕ решение владельца с
   новым сроком — молчаливое продление запрещено.
3. **Календарная дата — открытый вопрос владельца** (`docs/claude/OPEN_QUESTIONS.md`). Пункты 1 и 2
   не требуют его ответа и действуют без него; дата нужна на случай, когда условие 1 не наступит,
   а фаза Ф6 не появится — тогда без неё срок опять истечёт молча.

**Цена двойной записи названа вслух:** тот же срок описан ещё и в `plan.md` (строка таблицы
«`telemetry.publish` | вторая политика | адаптер → правила | паритетный тест; снятие через фазу
после Ф5»), причём там Ф5 — фаза ДРУГОГО плана (`observability-closure`), а здесь была Ф5 плана
`observation-port`. Две записи одного факта уже разошлись именно так, и это часть причины, по
которой первый якорь истёк незамеченным.
4. **Умолчание переворачивается ПО ПОДДЕРЕВУ (вариант «в», решение владельца 2026-08-25).**
   Дефолтное правило `processes.*.state.plugins.**` разрешает плоскость порта под ЯВНОЙ частотой
   значением (`observation.subtree_interval_sec`, дефолт 1.0 с). Предохранитель не исчезает и не
   подразумевается — им становится это значение, и оно измеримо: сторож
   `TestDefaultSubtreeFrequencyIsObservable` и сторож возврата по сроку краснеют от инъекции
   «дефолт поддерева отдаёт интервал 0.0» (матрица инъекций 4.1, заплата **P5**, 4 красных в коридоре 2–4; здесь стояло «P4» — номер был неверен, P4 это «rules_matched_nothing → []»).

**Цена, названная вслух.** В одной секции живут ДВА разных умолчания: внутри поддерева порта —
allow-by-default, вне его — deny-by-default с белым списком. Поэтому провенанс обязан называть
источник решения (три литерала: `subtree_default` / `whitelist` / `rule`) — без него оператор не
отличает «разрешено дефолтом» от «разрешено руками», и переворот с пульта не виден вовсе.

**Граница цены, поставленная владельцем 2026-08-25 (ревью Ф4, блокер Б1).** Согласие было на два
умолчания, а НЕ на «умолчание перебивает явное заявление оператора». Порядок разрешения получил
старший разряд — ступень явности (ADR-PM-042): запись `telemetry.publish.metrics.<имя>`
перекрывает дефолт поддерева, зонтичное `default_enabled` — нет. Практическое следствие для
боевого конфига: `metrics.fps: {enabled: false}` снова глушит И плагинный `fps` (первая редакция
этого ADR утверждала обратное — «теперь глушит только фреймворковый»; утверждение отменено), а
метрика, которой в `metrics` нет вовсе, по-прежнему едет по дефолту поддерева — критерий М1 цел.
Изменение наблюдаемого поведения боевого конфига всё же есть, но другое: метрика, которой в
`metrics` НЕТ вовсе, теперь едет по дефолту поддерева, и это перевело сторожа Ф1
`TestProdGateRulesWorkUnedited` из «новое имя отсеяно» в «новое имя едет» (тот же литерал,
другой знак).

**Цена ступени, названная ревью (итерация 2) и проверенная на боевой секции.** Запись
`metrics.<имя>` матчится по ИМЕНИ через ВСЁ поддерево порта, поэтому она перекрывает дефолт
поддерева не только по `enabled`, но и по ЧАСТОТЕ. При боевом белом списке `{fps, latency_ms}`
оператор, задавший `observation.subtree_interval_sec: 0.2`, ускорит `…plugins.capture.drops`
(0.2, `subtree_default`) и НЕ ускорит `…plugins.capture.fps` и `…plugins.capture.latency_ms`
(остаются 1.0, `whitelist`) — при том что оба сверщика потолков назовут `0.2` так, будто она
управляет всем поддеревом. Это зеркало блокера Б1 и сознательная цена решения владельца, а не
дефект. Выход выразим существующим языком: адресовать такие листья правилом по ПУТИ
(`observation.rules` — ступень 3, перекрывает запись имени). Пришпилено литералами `1.0`/`0.2`
в `tests/test_observation_policy_review_f4.py`.

**Названный потолок.** Политика консультируется только там, где гейт СОБРАН, то есть при наличии
секции `telemetry.publish`. У процесса без неё гейта нет вовсе (`_build_telemetry_gate` даёт
`None`, всё публикуется каждый тик) — как и до Ф4; дефолтная частота поддерева там не действует.
Это паритет, а не защита: заводить гейт там, где его не было, значило бы менять частоту
публикации у процессов, которые про телеметрию ничего не настраивали.

**Набор правил — непрозрачный лист слоёв** (`OPAQUE_LAYER_PATHS`, путь `observation.rules`).
Довод дословно тот же, что у `telemetry.throttle`: ключи набора — glob-паттерны, точки в них
часть ИМЕНИ, а бухгалтерия слоёв режет путь по точкам; без непрозрачности срок ставился бы ключу
`observation.rules.processes.*.state.plugins.*.fps.interval_sec`, а подметальщик искал бы его
обходом дерева и не нашёл — возврат объявлялся бы и не случался. Цена: срок и слой-владелец один
на ВЕСЬ набор, а не на правило. Сторож — `test_rule_set_is_one_opaque_leaf_so_its_deadline_can_be_swept`.

**Отвергнуто.**

- *Своя секция `telemetry.observation` рядом с `publish`/`throttle`* — пятая дверь конфига со
  своим набором слоёв, своим сроком и своим провенансом; план запрещает это прямым правилом, а
  практика Task 5.10.f уже показала, чего стоит вторая плоскость в чужом namespace.
- *Снять `telemetry.publish` целиком и мигрировать боевой конфиг сразу* — миграция путей вне
  задачи 4.1, и до Ф5 у фреймворковой плоскости остаётся собственная пишущая дорога, которой
  нужен собственный гейт.
- *Разрешить поддерево порта БЕЗ явной частоты (просто `enabled: true`)* — предохранитель,
  который нельзя измерить, предохранителем не является; это прямое условие владельца из
  формулировки (а), перенесённое в (в) без ослабления.

**Дополнение (Ф2, задача 2.5, m11, 2026-09-01) — легаси переведён в правила, провенанс переименован.**

Пункт 2 выше («провенанс называет её вслух литералом `whitelist`») устарел буквально: литерал
`whitelist` не называл АДРЕС источника и не различал именованную запись `metrics.<имя>` от
зонтика `default_enabled` — обе ступени (`TIER_LEGACY_ENTRY`, `TIER_UMBRELLA`) отвечали одним и
тем же словом. Задача 2.5 меняет ДВЕ вещи, не трогая порядок ступеней ADR-PM-042 и не трогая
поведение (паритетный тест на боевом `system.yaml`, 8 путей, литералы «до» = «после»,
`tests/test_observation_policy_task25_legacy_adapter.py::TestLegacyParityAcrossEightMetrics`):

1. **Провенанс** — `SOURCE_WHITELIST` снят, обе легаси-ступени говорят `SOURCE_LEGACY`
   (`"legacy:telemetry.publish"`, `configs/observation_policy.py`). Развилка задания («умолчание
   расширяет `subtree_enabled` на весь `**` и становится ЕДИНСТВЕННЫМ программным дефолтом» против
   «умолчание перестаёт быть отдельно НАЗВАННОЙ веткой, не меняя охват») решена в пользу ВТОРОГО:
   расширение охвата воспроизвело бы капкан, от которого паритетный тест и сторожит (умолчание
   `default_enabled` поднялось бы на ступень ≥ `TIER_SUBTREE_DEFAULT` и погасило бы
   `capture_fps`/`frame_count`/`drops`, живущие сегодня дефолтом поддерева порта), а выигрыш —
   только косметическая единственность.
2. **Легаси — вход, переводимый в `observation.rules` при загрузке** (`_translate_legacy_rules`),
   а не отдельная резолв-ветка со своим литералом. Перевод виден в `ObservationPolicy.config.rules`
   ТОЛЬКО в bootstrap-состоянии (конструктор получил буквальный `config=None` при живом `legacy` —
   ровно то, что делает `ProcessHeartbeat._make_gate` на самой первой сборке гейта). Граница
   узкая НАМЕРЕННО: `ProcessHeartbeat.apply_observation_policy` сравнивает
   `live.config.model_dump()` со свежим `ObservationPolicyConfig.from_dict(section)`, чтобы
   ПРОПУСТИТЬ пересборку гейта на `config.reload`, который операторскую секцию не менял; подмешай
   легаси в `.config` БЕЗУСЛОВНО — и это сравнение расходилось бы на КАЖДОМ `config.reload` любого
   процесса с активным `telemetry.publish` (то есть почти всегда — см. `system.yaml`), сбрасывая
   расписание порта без реальной причины. `apply_observation_policy` и
   `_resolve_observation_policy` НИКОГДА не передают буквальный `None`, поэтому оптимизация не
   задета. Ступень резолва (`TIER_RULE`) от bootstrap-перевода тоже не страдает: паттерны
   `**`/`**.<имя>` фильтруются из рабочего набора БЕЗУСЛОВНО (`_is_legacy_reserved_pattern`), в том
   числе когда `.config` кормится обратно как `config=` при повторной пересборке (`_make_gate`
   зовётся на каждую `telemetry.reconfigure`) — без фильтра зонтик резолвился бы на ступени
   `TIER_RULE`, воспроизводя тот же капкан на ВТОРОМ вызове (воспроизведено на
   `test_telemetry_reconfigure.py::test_live_enable_to_disable`).

**Срок снятия легаси-чтения — уточнён.** Пункт 3 (условие «когда `processes.<P>.state.<имя>`
перестанет быть отдельной пишущей дорогой») остаётся ФУНКЦИОНАЛЬНЫМ критерием и не отменяется —
Ф5 плана `observation-port` его не закрыла (то условие — про плоскость УРОВНЕЙ, а не чисел; Ф2.1
плана `observability-closure` сняла легаси только с плоскости ЧИСЕЛ). К функциональному условию
добавлена АДМИНИСТРАТИВНАЯ дата: **не раньше фазы, СЛЕДУЮЩЕЙ за Ф5 плана `observability-closure`**
(решение владельца, передано через оркестратора задачи 2.5, 2026-09-01) — то есть не в Ф5 самой
(фаза документов и переприёмки, не удаления кода) и не сразу после её закрытия, а фазой позже,
чтобы миграция успела осесть. Конкретное имя этой фазы на 2026-09-01 не существует — `plan.md`
заканчивается на Ф5; владельцу предстоит либо продлить план, либо назвать фазу при следующей
декомпозиции. Это уже более конкретное обязательство, чем прежнее «до Ф5 `observation-port`» (та
фаза давно закрыта, а легаси всё ещё живо — теперь известно, что именно для плоскости уровней) —
открытый пункт зафиксирован здесь, а не потерян.

**Дополнение (Ф2, задача 2.11, Р-11, 2026-09-03) — дефолт поддерева перестал заявлять частоту, сужение голоса снято.**

Пункт 4 выше («умолчание переворачивается по поддереву... дефолт поддерева разрешён под ЯВНОЙ
частотой значением, дефолт `1.0` с») устарел числом и по факту создавал риск: `heartbeat_interval_sec`
по умолчанию — `5.0` с, а `1.0` с был БЕЗУСЛОВНО быстрее его — предохранитель, недостижимый ни при
какой конфигурации такта по умолчанию. Следствие, найденное задачей 2.3 (M9): сверка «что ограничено
тиком» видела поддерево зажатым на КАЖДОМ чистом боевом дефолте, ещё до единой операторской правки, и
голос `_warn_capped_metrics` был вынужден СУЗИТЬ свой охват именно из-за этого столкновения (см.
докстринг метода до этой правки) — иначе кричал бы про предохранитель, которого оператор не трогал,
на каждом старте процесса.

**Решение владельца (Р-11, `plans/observability-closure/plan.md` §4):** не подгонять числа (например,
поднять дефолт до значения, заведомо большего дефолтного такта), а снять столкновение у источника —
`DEFAULT_SUBTREE_INTERVAL_SEC = 0.0`, «не чаще такта, без дополнительного троттла». Поддерево порта
под чистым дефолтом больше не заявляет частоты вовсе: сравнивать её с тактом стало не о чем, и
сужение шага 2 задачи 2.3 снято ЦЕЛИКОМ — политика порта передаётся в `capped_metrics`/
`_warn_capped_metrics` в ОБЕИХ ветках `tick_sec`, без исключения. Явное правило оператора (ненулевой
`interval_sec`, в том числе явно заданный `subtree_interval_sec`) по-прежнему упирается в такт и
по-прежнему звучит в обеих ветках — сужение снято только для НЕЗАЯВЛЕННОЙ частоты, не для
операторской.

**Механизм, а не только число.** Нулевой интервал сам по себе не «частота быстрее любой другой» — он
означает «частота не заявлена», и предохранитель частоты (`TelemetryGate._grant`, `capped_metrics`)
обязан различать эти два факта явно, а не молчаливой арифметикой `0 < такт`: короткое замыкание
`interval <= 0.0` (тем же приёмом, что уже стоит у `NumbersGate.allow`) не даёт `PathSchedule`/
`_next_due` заводить запись на путь, который ничего не просил, а сверка «ограничено тиком»
(`capped_metrics`, обе половины — каталог имён и `cap_candidates`) считает `0 < interval < тик`, а не
`interval < тик`: ноль не «зажат», он не заявлен.

Практическое следствие для боевого конфига: три пути, которые раньше решались дефолтом поддерева со
«своей» частотой `1.0` с (`capture_fps`/`frame_count`/`drops` — см. паритетный тест задачи 2.5),
теперь получают `0.0` — по-прежнему `enabled=True`, но без заявленной частоты; readback
(`effective_interval_sec`) продолжает честно показывать достижимую частоту как `max(0.0, такт)`.

**Цена решения, названная числом (находка 4 ревью Task 2.11, воспроизведена дважды — ревьюером и
координатором независимо).** Предохранитель не ослаблен, а **снят**: он больше не ограничивает
ничего сверх такта. При быстром такте это видно прямо. Замер — окно 2.0 с, `tick_sec = 0.2`, один
лист плагина, операторских правил нет:

| `subtree_interval_sec` | выдач за окно | записей в `_next_due` |
|---|---|---|
| `1.0` (до Р-11) | **3** | 1 |
| `0.0` (после Р-11) | **11** | 0 |

Сегодняшний бой этим не задет: `tick_sec` в `multiprocess_prototype/backend/config/system.yaml` не
задан вовсе, такт — `heartbeat_interval_sec` = 5.0 с, и при нём оба варианта дают ОДИН темп (`max(1.0,
5.0) == max(0.0, 5.0)`). Но при любом `tick_sec < 1.0` всё поддерево `processes.*.state.plugins.**`
поедет на такте. Это осознанная часть Р-11 («не чаще такта» — и есть заявленное поведение), а не
недосмотр: частота поддерева, если она нужна, выражается ЯВНЫМ правилом оператора, и такое правило
по-прежнему упирается в такт и по-прежнему звучит голосом. Число приведено здесь потому, что
«Out of scope» той же задачи отвергает обратную правку ценой «×5 IPC», а эта сторона той же валюты
до ревью посчитана не была.

Пункт про цену ступени («запись `metrics.<имя>` матчится по ИМЕНИ через ВСЁ поддерево и перекрывает
дефолт поддерева не только по `enabled`, но и по ЧАСТОТЕ») не отменяется — он про ПОРЯДОК ступеней
(ADR-PM-042), а не про конкретное значение дефолта, и продолжает действовать буквально: у боевого
белого списка `subtree_interval_sec` по-прежнему не ускоряет и не замедляет листья, чьи имена
попали в `metrics`.

---

## ADR-PM-042: Порядок при пересечении glob-правил порта — ЯВНОСТЬ, затем longest-prefix; расхождение с `_central_rule_for_metric` намеренное

**Статус:** принято
**Дата:** 2026-08-25
**Refs:** plans/observation-port/plan.md (Ф4, задача 4.1, шаг 6), ADR-PM-041,
ADR-PM-017 («publisher-gate — единственный авторитет частоты, троттл — предохранитель»),
`configs/observation_policy.py::pattern_specificity`,
`managers/telemetry_reload.py::_central_rule_for_metric`,
`logger_module/core/name_hierarchy.py` (образец однозначности longest-prefix)

**Контекст.** В проекте ДВА места разрешают пересечение правил на одном пространстве
glob-паттернов, и до этой записи они ответили бы на один и тот же вопрос по-разному:

* `_central_rule_for_metric` (центральный store-троттл) берёт **строжайшее** правило —
  максимальный интервал, `0` (полная блокировка) строже любого;
* политика порта (эта задача) берёт **более ЯВНОЕ, а при равной явности — точнее адресованное**
  (ред. 2026-08-25; в первой редакции здесь стоял один longest-prefix — это и было дефектом, см. ниже).

Проверено чтением: longest-prefix в плоскости телеметрии до Ф4 не исполнял НИКТО — план ссылался
на него как на образец из `logger_module`, но здесь его не было.

**Решение (ред. 2026-08-25 по блокеру Б1 ревью Ф4 — решение владельца).** Ключ разрешения —
`resolution_key(ступень явности, число литеральных сегментов, число сегментов, сам паттерн)`,
максимум выигрывает. Ступеней четыре, сверху вниз:

1. `TIER_RULE` — явное правило оператора по пути (`observation.rules`);
2. `TIER_LEGACY_ENTRY` — ЯВНАЯ запись легаси-белого-списка `telemetry.publish.metrics.<имя>`
   (участвует как `**.имя`, то есть старые правила валидны буквально);
3. `TIER_SUBTREE_DEFAULT` — дефолтное правило поддерева порта;
4. `TIER_UMBRELLA` — зонтичные умолчания: `default_enabled` легаси-секции и «легаси-секции нет
   вовсе» (`ungated`).

Внутри ОДНОЙ ступени спор решает специфичность — `pattern_specificity`. Третья её ступень (сам
паттерн строкой) не украшение: без неё два одинаково специфичных правила разрешались бы порядком
ключей словаря, то есть порядком строк в YAML, и «одинаковый конфиг — одинаковое поведение»
переставало бы выполняться молча.

**Почему явность СТАРШЕ специфичности.** Первая редакция этой записи объявляла, что старые
правила «проигрывают любому правилу по пути», а дефолт поддерева — «обычная запись того же
множества (3 литерала), поэтому явное правило оператора перекрывает его ПОРЯДКОМ». Оба
утверждения были неполны, и второе — неверно про умолчания: у дефолта поддерева
(`processes.*.state.plugins.**`) три литеральных сегмента, у суффиксной формы `**.fps` — один,
поэтому по чистой специфичности ДЕФОЛТ выигрывал у ЗАПИСИ ОПЕРАТОРА. Воспроизведение (ревью Ф4):
при `{"default_enabled": false, "metrics": {"fps": {"enabled": false}}}` путь
`processes.cam1.state.plugins.capture.fps` резолвился `enabled=true`, источник `subtree_default`.
Живое следствие на стенде: `telemetry.broadcast` с `{metrics: {frame_count: {enabled: false,
interval_sec: 20}}}` принят, `introspect.telemetry.resolved` показал `enabled: false`, а лист
продолжал шагать 4.3/5.0/5.0/5.0 с — то есть чекбокс и частота ПЛАГИННЫХ строк пульта не делали
ничего. Владелец согласился на «два умолчания в одной секции» (ADR-PM-041), но НЕ на «умолчание
перебивает явное заявление оператора».

Критерий М1 при этом цел и это НЕ следствие удачи: у НОВОЙ метрики записи в `metrics` нет вовсе,
поэтому легаси отвечает зонтиком (`TIER_UMBRELLA`), а зонтик младше дефолта поддерева — метрика
плагина по-прежнему едет при нулевых правках конфига. Обе половины стоят ПАРОЙ в одном тесте
(`test_observation_policy_review_f4.py::TestExplicitOperatorEntryBeatsADefault`).

**Порядок живёт в КЛЮЧЕ, а не в ветках.** `resolution_key` — одна функция, и ступень передаётся
в неё каждой веткой `resolve`. Спрятанный в условие частный случай («если это дефолт, то…»)
перестал бы быть проверяемым одним местом и разъехался бы на первой же правке; сторож
`test_the_order_lives_in_one_key_not_in_branches` сравнивает ступени напрямую.

**Почему НЕ «строжайшее», как у соседа.** У соседа роль другая, и она названа в ADR-PM-017:
центральный троттл — предохранитель IPC от сбойного публикатора, а не авторитет частоты. Для
предохранителя «выбрать строжайшее» — безопасный ответ по умолчанию. Здесь же правило — ЗАЯВКА
ОПЕРАТОРА, и «строжайшее» сделало бы точечную правку невыразимой: широкое правило поддерева
(`processes.*.state.plugins.**: 10.0`) навсегда перебивало бы точечное
(`processes.*.state.plugins.capture.fps: 0.5`), то есть чем аккуратнее адресовался оператор, тем
меньше это значило бы. Расхождение закреплено сторожем
`TestOverlappingRulesResolveByLongestPrefix::test_narrow_rule_wins_over_wide_one_even_when_it_is_looser`
с литеральным ожиданием `0.5` — при выборе «строжайшего» там стояло бы `10.0`.

**Два способа сопоставления у сверщика потолков — тоже следствие этого решения** (ред. по
находке З1 ревью Ф4). `detect_throttle_caps` судит правило порта по ПУТИ пересечением глобов
(`_globs_intersect`), а ключ `telemetry.publish.metrics.<имя>` — по суффиксу
(`_central_rule_for_metric`). Это не разнобой, а разный ВХОД: ключ `metrics.<имя>` — это ИМЯ, и
что оно значит в дереве, знает только прикладной слой (framework обязан остаться generic); ключ
правила порта — сам ПУТЬ на языке того же матчера, что и central-правила, и сравнивать их
напрямую единственно честно. Измерено на прежней редакции, где обе половины шли по суффиксу:
`…plugins.*.fps` судилось, а `…plugins.capture.*`, `…plugins.**` и ДЕФОЛТ ПОДДЕРЕВА возвращали
пусто МОЛЧА — «no silent caps» не действовало ровно для назначенного предохранителя.

**Почему НЕ унифицируем сейчас.** Унификация означала бы менять поведение центрального троттла —
единственного IPC-предохранителя системы, живущего на оркестраторе и разделяемого ВСЕМИ
процессами, — ради стилевой однородности, в задаче, которая про плоскость порта. Цена ошибки
несимметрична: ослабший предохранитель виден только под нагрузкой на стенде. Условие для
унификации названо: она уместна тогда, когда у троттла появится собственный провенанс «какое
правило сработало» (сегодня его нет — см. потолок `_central_rule_for_metric`: функция не
проверяет, матчит ли выбранный паттерн живое дерево), потому что до тех пор смена его порядка
разрешения ненаблюдаема снаружи.

**Отвергнуто.**

- *Строжайшее правило и здесь* — см. выше: делает точечную правку невыразимой.
- *Первое совпавшее (порядок словаря)* — зависимость от порядка строк в YAML; инъекция
  «специфичность игнорируется» (заплата **P2** матрицы Ф4/4.1 — здесь стояло «P3», номер был
  неверен) краснит ровно на этом. Оговорка из самой матрицы: краснеют ДВА теста порядка из
  предсказанных 3–5, потому что при плоской специфичности побеждает первый предложенный
  кандидат, а правила оператора предлагаются первыми, — часть свойства выживала случайно.
  Со ступенями явности этот случайный запас исчез: порядок предложения больше не участвует в
  сравнении вовсе.
- *Унификация обоих мест в одну функцию в этой задаче* — меняет поведение общесистемного
  предохранителя ради однородности; вынесено условием, а не «когда-нибудь».

**Дополнение (Ф2, задача 2.5, 2026-09-01) — ступени и порядок не изменились.**

Задача 2.5 переводит легаси-секцию в правила при сборке (см. дополнение к ADR-PM-041), но НЕ
трогает саму лестницу ступеней или `resolution_key`: `TIER_LEGACY_ENTRY`/`TIER_UMBRELLA`
по-прежнему ступени 2 и 0, `_decide()` предлагает их ТЕМ ЖЕ кодом, что и до задачи (изменился
только литерал `source`, не тир и не паттерн). Единственная НОВАЯ забота — правила ступени
`TIER_RULE` обязаны видеть ТОЛЬКО правила оператора: `ObservationPolicy.config` (источник
`.rules` для readback'а) в bootstrap-состоянии содержит переведённые легаси-паттерны
(`**`/`**.<имя>`), а этот же объект кормится ОБРАТНО в конструктор как операторский аргумент при
каждой пересборке гейта (`ProcessHeartbeat._make_gate` — общая точка сборки на все три дороги,
ADR-PM-041). Без фильтра `_is_legacy_reserved_pattern` эти паттерны просочились бы в рабочий набор
правил на ступени `TIER_RULE` — на ДВЕ ступени выше `TIER_UMBRELLA`, — и порядок «явность, затем
longest-prefix» продолжал бы формально выполняться, но НАД неверным входом: зонтик легаси-умолчания
обгонял бы дефолт поддерева порта, воспроизводя капкан Б1 в новой форме. Фильтр — граница ВХОДА
в лестницу ступеней, а не поправка к самой лестнице.

## ADR-PM-043: `_safe_get_manager` различает отказ резолва и отсутствие слота маркером, не `None` (Ф5-добор, блокер З6)

**Статус:** принято
**Дата:** 2026-08-26
**Refs:** plans/observation-port/plan.md (Ф5-добор по синхронному ревью, блокер З6, побочная
находка сквозного теста), ADR-SM-014 (S2 — заводит `_safe_get_manager`, откуда растёт этот
дефект), ADR-SM-015 (`statistics_module`, тот же класс дефекта у резолвера ПОРТА, а не счётчиков)

**Контекст.** ADR-SM-014 (S2) уже вводил `_safe_get_manager` затем, чтобы диагностическая
команда `introspect.observability` не падала из-за латентного дефекта соседнего процесса —
`ProcessManagerProcess.get_manager` вызываем, но БРОСАЕТ (`AttributeError: … no attribute
'_registry'`). Первая редакция глушила это исключение в `None`. Ревью Ф5-добора нашло, что
глушение работало БУКВАЛЬНО — отказ действительно не падал наружу — но ценой стало то, что
секция `observation` пропадала из ответа команды ЦЕЛИКОМ, неотличимо от «у процесса такого
слота нет и не должно быть» (законное «менеджера нет» — держатель без `get_manager` или слот,
отдавший `None`). Воспроизведено:

    вход:     services, чей get_manager бросает AttributeError
    выход:    observability_counters(...).keys() == []          — «плоскости нет»
    контроль: services, чей get_stats бросает →
              {'observation': {'error': "RuntimeError(...)"}}

То есть правка, чинившая падение команды, взамен сделала отказ соседнего процесса невидимым —
ровно тот класс дефекта, ради которого весь план `observation-port` заведён (диагностика не
имеет права молчать о том, что сама не может ответить).

**Побочная находка того же ревью, тем же признаком.** Резолвер ступени 1 плоскости УРОВНЕЙ
(`observation_port()` в `statistics_module/observation/observation_manager.py`) резолвит слот
через ГОЛЫЙ `get_manager(OBSERVATION_SLOT)` — без защиты, которую здесь уже получил путь
СЧЁТЧИКОВ. Найдено сквозным тестом блокера З6 (не тестом ЭТОГО модуля) — исправление той же
причины на плоскости уровней сделано в `statistics_module` (см. ADR-SM-015), не здесь: это не
разнобой, а разные владельцы двух путей одного резолва.

**Решение.** `_safe_get_manager` возвращает не `None`, а новый маркер `_ManagerLookupFailed`
(`commands/builtin_commands.py`) — объект с `get_stats()`, который БРОСАЕТ `RuntimeError` с
причиной отказа резолва внутри. Он въезжает в СУЩЕСТВУЮЩУЮ дорогу отказа `_plane_counters`
(та уже ловит исключение `get_stats()` сломанного менеджера и отдаёт `{"error": repr(exc)}`) —
вместо того чтобы заводить второй, параллельный словарь причин этажом выше. `None` сохранён
РОВНО за «менеджера нет» — семантика не изменилась для тех, у кого слота действительно нет.

Отклонено:

- *Пробрасывать исключение из `_safe_get_manager` наружу необработанным* — вернуло бы исходный
  дефект, который чинил S2: диагностическая команда падает из-за состояния СОСЕДНЕГО процесса.
- *Отдельный признак/поле «резолв не удался» рядом с `None`, читаемое вызывающим до похода в
  `get_stats()`* — второй контракт для одного и того же факта; маркер с бросающим `get_stats()`
  переиспользует контракт, который `_plane_counters` уже умеет разбирать, и не требует правки
  вызывающего кода вовсе (проверено — `_plane_counters` менять не пришлось).

**Следствие.** `PLANE_COUNTER_KEYS` (`managers/observability_reload.py`) получил ещё одно имя —
`numbers_dropped_no_sink` — рядом с `numbers_delivered`: без него секция `observation` живого
процесса могла бы отдать только половину пары-различителя (ADR-SM-015), то есть спросить «жива
ли плоскость чисел» у боевого процесса было бы нечем. Это отдельное приращение списка от
шести/пяти имён S2 (см. `STATUS.md`, запись S2) — тот список закрывал другую находку того же
дня, этот — Ф5-добор.

**Три состояния судятся тестом отдельно, не выводятся друг из друга:** «менеджер отвечает» /
«менеджера нет» (`None`, законно) / «резолв сломан» (`_ManagerLookupFailed`, отказ с причиной).
Сторож, знающий только про отказ, зелен и у реализации, которая рисует секцию `observation`
ВСЕГДА — в том числе процессу, у которого порта нет и не должно быть; отдельный тест на
«менеджера нет» ловит именно это.

---

## ADR-PM-044: одна сборка конфига менеджеров — на рождение И на пересборку (Task 1.2, 2026-08-31)

**Статус:** принято
**Дата:** 2026-08-31
**Refs:** plans/observability-closure/phase-1-invisible-failures.md (Task 1.2), находка ревью M14,
ADR-PM-020 (молчание слоёв), Task 2.3 / `test_managers_config_at_creation.py` (та же болезнь, другой ключ)

### Находка (живой стенд, 2026-08-31)

У `ProcessManager` на чистом старте `introspect.observability(...).counters.logger
.unresolved_channel_records == 12` — разбивка `{'system_file': 6, 'messages_file': 6}`. Трассы всех
двенадцати (снято временным зондом в `_count_unresolved_channel`) легли в ОДНО окно — между
`logger.initialize()` и пересборкой на boot:

| # | Кто эмитировал |
|---|---|
| 1 | `LoggerCore.initialize` → «LoggerManager initialized» |
| 2 | `RouterManager.initialize` |
| 3 | `StatsManager.initialize` |
| 4 | `ChannelRoutingManager.initialize` порта наблюдений |
| 5–6 | `StatsAdapter.setup` (две строки) |

Каждая — BUSINESS-скоуп, то есть два приёмника: `system_file` + `messages_file`. 6 × 2 = 12.

### Причина — не в логгере, а в ДВУХ дорогах к одному конфигу

* **рождение** (`ProcessManagers._managers_config_for_creation`) собирало голым
  `expand_observability(layers.resolve())`;
* **пересборка на boot/reload** — `merge_managers(base_managers_payload(), expanded)`.

`expand_observability` эмитит **частичный** словарь каналов — только названные слоем (в конфиге
прототипа `gui_file` / `trace_file` / `busy_file`). Pydantic на `LoggerManagerConfig` заменяет
словарь каналов **целиком**, а `scopes` при этом остаются дефолтом схемы и ведут в `system_file` /
`messages_file`. Родившийся менеджер получал конфиг, внутренне противоречивый: маршрут называет
приёмники, которых в его реестре нет. Пересборка секундой позже собирала правильно — потери
прекращались, и потому дефект выглядел «дюжиной записей на старте», а не сломанным маршрутом.

**Дети тем же не болели:** их секцию собирает ассемблер через `apply_layers_to_proc_dict`, где
частичное накладывается на непустой `proc_dict["managers"]`. Симптом достаётся ровно тому, у кого
секции нет вовсе, — оркестратору (и любому процессу, поднятому мимо ассемблера). Признак
структурный, не «имя равно ProcessManager», — тот же довод, что в ADR-PM-020.

### Решение

Сборка вынесена в `observability_reload.compose_managers_payload(resolved, log_dir=None)` и зовётся
из ОБЕИХ точек. Родиться и пересобраться теперь нельзя по-разному: расходиться нечему. Плюс
снята мёртвая проводка — `_rebuild_and_apply` больше не принимает `deep_merge` / `merge_managers`
параметрами.

**Почему не «чинить в логгере» (мержить каналы с дефолтом внутри `LoggerManagerConfig`).**
Отвергнуто: это меняет семантику Pydantic-поля для ВСЕХ вызывающих, и тогда «убрать канал из
набора» перестало бы быть выразимым вовсе. Дефект был в сборке конфига, и лечится в сборке.

**Почему не «буферизовать ранние записи до появления каналов».** План допускал и эту форму. Она
лечит симптом: записи доехали бы, а конфиг остался бы противоречивым — и следующая его копия
сломала бы что-то ещё. Ранний буфер в проекте уже есть (`std_facade._EARLY`) и решает ДРУГУЮ
задачу — записи до появления менеджера вообще.

### Инъекция (предсказание записано до прогона)

Сборка при рождении возвращена к `expand_observability(layers.resolve())` — **4 красных**
(предсказано 4): два стража конфига рождения + оба живых теста на стенде из девяти процессов.

### Итерация 1 ревью (2026-08-31): одна сборка — но база у неё считалась дважды

**Общей была `managers_from_log_dir`, а АРГУМЕНТ ей давали две разные функции (F4).** То есть
класс, который это решение объявляет закрытым, оставался открытым на полшага правее. Замер при
пустом окружении:

    LAUNCHER base (default_log_base_directory) = C:\...\Temp\multiprocess_framework\logs
    PROCESS  base (resolve_base_log_dir)       = logs

Два дерева на один запуск. Причина — не «две копии одной мысли», а пережиток: задача 3.3 сняла
материализованный дефолт `"logs"` у `ProcessLaunchConfig._resolve_log_dir` (он уводил логи в дерево
репозитория; каталог дорос до 467 МиБ), но `observability_reload.resolve_base_log_dir` осталась со
строкой — и при этом её docstring утверждал «тот же резолв, что на boot». Утверждение было ложным с
того самого дня и молчало об этом.

Правка: последним рубежом у `resolve_base_log_dir` стоит `default_log_base_directory()`, лаунчер
резолвит базу той же функцией. Страж — `TestOneBaseForTheWholeRun` (пустое окружение — единственный
режим, где рубежи вообще различимы). Ограничение стража названо: он охраняет СОГЛАСИЕ двух
резолверов, а не то, какой из них зовёт лаунчер, — когда они согласны, вторую половину наблюдать
нечем.

**«ObservabilityConfig отверг бы ключ `telemetry`» — неправда (F5).** Проверено:

    extra policy = None            # то есть pydantic-дефолт "ignore"
    telemetry is a declared field: False
    WITH telemetry key -> OK, keys: ['command', 'error', 'logger', 'stats']

Инъекция «снять `resolved.pop(TELEMETRY_KEY)` на пути рождения» — 0 красных (предсказание ревью
тоже 0). Утверждение снято из обоих мест; `pop` оставлен, но с честной причиной: он держит ОДНУ
форму аргумента у обоих вызывающих `compose_managers_payload`, а не защищает от отказа, которого
нет.

Отсюда находка крупнее самого `pop`, не записанная прежде нигде: **`ObservabilityConfig`
проглатывает ЛЮБОЙ незнакомый ключ молча**, значит опечатка в секции `observability` рецепта
исчезает без единого слова. `extra="forbid"` это закрыло бы — но это смена контракта для всех
вызывающих, и мимоходом её не делают: вопрос вынесен владельцу
(`docs/claude/OPEN_QUESTIONS.md`).

**Названный промах первой редакции стража.** Первый вариант `test_every_routed_channel_is_declared`
читал `scopes` прямо из СЛОВАРЯ и под этой же инъекцией остался ЗЕЛЁНЫМ: при старой сборке ключа
`scopes` в словаре нет вовсе — маршрут приезжает дефолтом схемы, и тест видел «маршрут ничего не
называет». Объектив исправлен на `LoggerManagerConfig.model_validate(...)` — ту же схему, через
которую пройдёт менеджер. Промах пойман инъекцией, а не чтением.

---

### ADR-PM-045 — расщепление общего дросселя health: факт всегда, голос по окну (2026-08-31, Task 1.3a)

**Контекст.** `HealthState.report_error` вызывала `_safe_track` (запись в плоскость ошибок)
ВНУТРИ ветки `if should_log:`, под собственным окном `DEFAULT_THROTTLE = 5.0` на пару
(тип исключения, `context`). Комментарий рядом объяснял это прямо: «дроссель общий с логом
намеренно: у плоскости ошибок своего нет». Своего окна тогда действительно не было — механизм
`logger_module/core/windowed_voice.py` появился только в Task 1.4.

Цена измерена: **5 повторов одного отказа из пяти потоков → 1 запись в плоскости ошибок из
пяти**. Четыре теряются целиком — вместе со своей трассой, своим адресом потока и своими
полями. Счётчик `errors` при этом рос на все пять и создавал видимость, что потеря
компенсирована числом; на самом деле число отвечает на вопрос «сколько», а потерян был ответ
на «где именно и почему».

**Решение (три части).**

1. **Факт не дросселируется никогда.** `_safe_track` вышел из-под ветки голоса и идёт на
   каждое вхождение. Окно управляет только ГОЛОСОМ — строкой `[health] …` в журнале;
   следующий голос называет число подавленных с прошлой записи (`compose_voice_text`).
2. **Своего окна у `HealthState` больше нет.** `DEFAULT_THROTTLE` и карта `_last_log_ts`
   **удалены**, а не выключены; окно берётся у общего механизма. `HealthState` не
   `ObservableMixin` (он получает `log`/`track` колбэками), поэтому держит **собственный**
   `WindowedVoices` прямым импортом из `logger_module.core.windowed_voice`. Собственный, а не
   процессный `process_voices()`: ключ `"RuntimeError|grab_frame"` у двух `HealthState` в одном
   интерпретаторе — два разных события, и общий держатель заглушил бы второе первым.
3. **Дедуп ПУТЕЙ, а не повторов.** У инцидента две дороги (факт в плоскость ошибок и голос в
   журнал), и до правки обе клали в `ObservabilityStore` по строке. Плоскость ошибок штампует
   свои записи `origin=error_manager` (`ErrorManager.track_error`), тот же маркер ставит
   выпускающий голос о уже записанном факте; `StoreTapChannel` пропускает такие записи, **если
   не висит сам на плоскости ошибок** (`owns_error_plane`). В файлы журнала голос идёт как
   прежде — дедуп касается только истории стора.

   **Правка ревью (2026-08-31): маркер — утверждение о ЧУЖОЙ строке, и обе его половины
   теперь чем-то держатся.** Первая редакция ставила маркер безусловно, а истинность
   утверждения зависела от конфигурации. Замер ревью на процессе **без ErrorManager** (секции
   `error` в конфиге нет → `_create_error_manager` вернул `None`): контроль (есть EM) — 1 строка
   стора, опыт (нет EM) — **0**, инцидент исчезал целиком; до Task 1.3a на той же раскладке он
   был виден. Половины разведены:
   * *«факт уехал»* — `_safe_track` теперь **возвращает** этот признак (дороги нет / приёмник
     бросил → маркера нет), и голос несёт маркер только по нему;
   * *«стор его получит»* — `wire_observability_store` вычисляет владельца маркированных строк
     **по тому, кто реально встал**: обычно error-tap, а если его нет — владение берёт
     логгер-tap. Владелец ровно один, и он есть, пока встал хоть один tap.

   Раскладку самой находки чинит ВТОРАЯ половина, и это стоит знать: `_safe_track` там всё
   равно отвечает `True`, потому что `_resolve_track` находит приватный
   `ObservableMixin._track_error` — он есть у любого процесса и молча ничего не делает при
   пустом слоте `error`. Признак `recorded` закрывает две другие дыры (`track=None`;
   приёмник бросил), но один находку НЕ закрывает.

   **Предупреждение расширено.** Прежнее срабатывало только на НУЛЕ tap'ов, и раскладка «есть
   logger-tap, нет error-tap» — та самая — проходила его молча. Решение и оба текста вынесены
   к проводке (`error_plane_store_warning`), у вызывающего осталось три строки без условия.

**Порядок — часть контракта.** Всё, что здесь названо ФАКТОМ, стоит **до** `take()`, а не
после, как в иллюстрации задачи: решение о голосе принимает чужой механизм, и его отказ не
имеет права стоить факта. Сторож — `test_health_fact_voice_hazards.py::TestFactIsRecordedBeforeTheVoiceDecision`
(держатель окон, отказывающий на `take`; факт при этом уже в плоскости).

**Правка ревью (2026-08-31): фактов ТРИ, а не два.** Первая редакция подняла над голосом
только `_safe_track`, а подряд-счётчик `breaker.record_failure()` оставила НИЖЕ — при том что
и `PluginContext.health`, и этот ADR перечисляют breaker среди того, что делает
`report_error`. Замер ревью, 5 вхождений одного отказа: контроль (обычный держатель окон) —
`errors=5, плоскость=5, status=degraded, breaker=open`; опыт (держатель бросает на `take()`) —
`errors=5, плоскость=5, status=ok, breaker=closed`, то есть статус не деградировал бы
**никогда**. Блок breaker перенесён выше решения о голосе. Бросок наружу при этом **оставлен**:
перехват стоит у вызывающего (`logger_module/core/process_hooks.py` ловит `BaseException`,
поднимает `hook_delivery_failures`, пишет `emergency_log`), то есть он становится ПОСЧИТАННОЙ
потерей доставки, а не вторым исключением поверх первого; проглоти его `report_error` сам —
потеря стала бы невидимой. Сторож переписан на ПОЛНОТУ вызова (факт + продвижение breaker
ровно на одно вхождение + отсутствие голоса), а не на форму отказа: прежний держался на
`pytest.raises` и обесточивался любым `try/except`, а сама перестановка не красила из 142
сторожей ни одного.

**Правка ревью: `str(exc)` — тоже чужой код.** «Факт учитывается ВСЕГДА» опровергалось
исключением с самодельным бросающим `__str__`: строка стояла первой в `report_error`, до лока
и до `_safe_track`, и наружу уходил `ValueError` при `errors=0` и нуле записей плоскости.
Обёрнуто в `_safe_message` (заглушка называет причину). Оставшийся незакрытый вход назван в
докстринге прямо — `str(context)`.

**Отвергнуто.**
* **Группировка повторов на пути записи** — воспроизводит ровно тот дефект, который задача
  чинит: у второго вхождения своя трасса и свои поля, и группа их выбросит. Группы — это
  `GROUP BY` на чтении.
* **Штамп `origin` у каждого вызывающего** вместо входной двери плоскости — маркер описывает
  ДОРОГУ, и вызывающий не имеет права его забыть; два `setdefault` в двух файлах разошлись бы
  молча (тот же класс, что Н-14).
* **Дефолт `owns_error_plane=True`** — забытый флаг тогда давал бы дубль; выбран дефолт,
  при котором забывчивость даёт пропуск, а не удвоение. Правка ревью сохранила дефолт и
  сместила вопрос: флаг больше не раздаётся константой по роли, а вычисляется проводкой из
  того, кто реально встал, — «ровно один владелец» стало свойством места, а не соглашения.
* **Чинить находку Major 1 одним признаком `recorded`** (как предлагал бриф) — на раскладке
  находки он равен `True`, и одна эта правка не изменила бы ничего: 0 строк остались бы нулём.
  Проверено запуском, не рассуждением.
* **Глушить бросок держателя окон внутри `report_error`** — сделало бы потерю доставки
  невидимой; счётчик `hook_delivery_failures` у вызывающего перестал бы что-либо значить.
* **Общий клок у `HealthState` и окна** — у первого он настенный (метка `last_error.ts`), у
  второго монотонный. Смешать их значит позволить переводу часов назад удлинить окно.

**Цена и остатки.**
* `HealthState.clock` больше НЕ двигает окно голоса — это две разные оси времени. Тестам окна
  нужен `voices=WindowedVoices(clock=…)`; `WindowedVoices` получил параметр `clock`
  (дефолт `None` → `time.monotonic` в момент вызова, чтобы не ломать `monkeypatch`).
* Диагностическая команда `health.report(level=…)` продолжает эмитить собственную строку рядом
  с `report_error` — она лишь помечена маркером, чтобы не дать третью строку в стор. Это
  ВТОРОЙ разъём в одной функции, и AST-страж Task 1.3c его найдёт: настоящее закрытие —
  снятие второй эмиссии, а не маркер.
* Пер-ключевого счётчика подавлений по-прежнему нет (осознанный компромисс Task 1.4): «кто
  именно молчал» по readback не спросить, число живёт только в тексте голоса.

---

### ADR-PM-046 — `stats.enabled` = ПЛОСКОСТЬ чисел; прежний смысл переехал в `stats.log_snapshots` (2026-09-01, Task 2.1)

**Статус:** принято
**Дата:** 2026-09-01
**Refs:** plans/observability-closure/phase-2-one-policy.md (Ф2, задача 2.1, шаг 2; развилка Р-3,
вариант «а» — решение владельца), plans/observability-closure/plan.md §11 п.1,
`configs/observability_config.py::ObservabilityStatsConfig`,
`statistics_module/core/stats_manager.py::_apply_metric`,
`configs/observation_policy.py::STATS_SUBTREE_PATTERN`

**Контекст.** До Ф2 у плоскости ЧИСЕЛ не было политики вовсе. Единственной ручкой был
`observability.stats.enabled`, и делал он ровно одно: включал/выключал лог-канал снапшотов
(`expand_observability` → `enable_logging`). «Зажать одну шумную метрику одного процесса» было
невыразимо — оператор мог только погасить журнал целиком, при этом числа продолжали копиться в
окне и ехать в hub. Задача 2.1 приводит на числа тот же язык glob-правил по пути, что уже
действует на уровнях, и вместе с ним встаёт вопрос: что теперь означает бинарный `enabled`.

**Решение (владелец, развилка Р-3, вариант «а»).** `stats.enabled` означает ПЛОСКОСТЬ: `false` —
числа не собираются вовсе (окно пустое, каналы молчат, счётчик `numbers_policy_dropped` растёт,
readback отвечает `plane_disabled: true`). Прежний смысл переехал в НОВЫЙ ключ
`stats.log_snapshots` с дефолтом `true` — поэтому конфиг со старым `enabled: true` ведёт себя
дословно как раньше.

**Это единственная смена поведения существующего ключа во всей фазе Ф2**, и митигация к ней
принята вся, а не наполовину:

1. **Паритетный тест на БОЕВОМ конфиге прототипа** (`test_f2_numbers_policy_hazards.py`,
   `TestParityOnTheProductionConfig`) — читает настоящий `system.yaml`, а не пересказ, и держит
   отдельный тест-контроль, доказывающий, что он не зелен вхолостую. Сегодняшний файл несёт
   `stats.enabled: true` (строка 149), поэтому проверяется И вариант со старым `false`: на
   `true→true` смена смысла тривиально незаметна, и тест только на этом файле не доказывал бы
   ничего.
2. **Эта запись.**
3. **Громкий голос** при чтении старого `enabled: false` — `emergency_log` тем же жестом, что
   `REMOVED_BATCHING_KEYS`, с прямым указанием замены (`enabled: true, log_snapshots: false`).
   Голос звучит на КАЖДОЕ чтение конфига, а не один раз за жизнь процесса: процессный флаг «уже
   предупреждали» сделал бы громкость зависимой от того, кто прочитал конфиг раньше, — первый
   читатель съедал бы предупреждение, и следующий `config.reload` с тем же ключом молчал бы.
   Чтений конфига единицы (boot и каждый reload), фона это не создаёт.

**Где стоит гейт плоскости и почему именно там.** В `StatsManager._apply_metric` — в ШВЕ, куда
сходятся ОБЕ дороги сбора: прямая (порт не подключён) и tap-колбэк порта `_on_port_record`, через
который приходят и числа плагинов, пишущих в порт мимо менеджера. В фасаде (`record_metric` и три
его брата) получилось бы четыре копии одного правила и дырка ровно на плагинной дороге; только на
приёме порта — портless-менеджер (тесты соседних модулей, standalone) плоскость бы не выключал.
Названная цена: при подключённом порте выключенная плоскость всё равно оплачивает дорогу
«фасад → порт → раздача tap'ам» и гасится уже в шве.

**Дорога ключа — ЧЕТЫРЕ точки, и все четыре обязательны.** Схема фасада
(`ObservabilityStatsConfig.enabled`) → `expand_observability` (строка `"enabled": cfg.stats.enabled`)
→ `StatsManagerConfig.enabled` → живое поле менеджера + readback `plane_disabled`. Третья точка
не косметика: `ProcessManagers._create_stats_manager` копирует ключи фасада через `hasattr`, и
ключ, которого нет в `StatsManagerConfig`, отбрасывается МОЛЧА — ручка выглядела бы работающей и
не делала бы ничего. Тот же дефект в этой секции ловили трижды (`flush_interval` Ф6.х.8,
`log_line_max_bytes` 3.4, `max_series` 2.2).

**Смежное решение той же задачи: легаси-секция `telemetry.publish` к ЧИСЛАМ не применяется.**
Не вкусовщина, а воспроизведение. В боевом `system.yaml` она работает белым списком
(`default_enabled: false`, строка 277), а её правила суффиксные (`**.<лист>`). Пусти её в
разрешение путей `processes.<P>.stats.<имя>` — и зонтик `**` ответил бы `enabled=False` на КАЖДУЮ
метрику каждого процесса: плоскость чисел умерла бы молча в момент попадания задачи в main, при
зелёной приёмке (она строит политику с `legacy=None`). Поэтому у плоскости чисел свой замыкающий
дефолт `STATS_SUBTREE_PATTERN = "processes.*.stats.**"` (enabled, интервал `0.0`), а легаси
остаётся тем, чем была — publisher-гейтом плоскости УРОВНЕЙ. Правила оператора
(`observation.rules`) при этом действуют на обе плоскости одинаково: язык один, умолчания разные.
Побочный эффект того же разведения: метрика с именем `fps`, записанная как ЧИСЛО, не наследует
`interval_sec: 1.0` из белого списка уровней — иначе сумма за секунду складывалась бы из одного
слагаемого.

**Отвергнутые альтернативы.**
* **Оставить `enabled` лог-каналом и завести отдельный `stats.plane_enabled`** — два похожих
  булевых ключа в одной секции, из которых один почти всегда `true`; оператор читал бы их как
  синонимы. Владелец выбрал переезд смысла с миграцией, а не третий ключ.
* **Отказ (`raise`) при чтении старого `enabled: false`** — честнее по форме, дороже по существу:
  боевой стенд встал бы колом из-за строки, у которой сменился смысл. Тот же довод, по которому
  `REMOVED_BATCHING_KEYS` предупреждает, а не роняет.
* **Гейт плоскости в фасаде `record_metric`** — дешевле на выключенной плоскости, но четыре
  копии правила и дырка на дороге плагина (см. выше).
* **Дефолтный `interval_sec > 0` у чисел** — число это СОБЫТИЕ (каждый вызов значим для суммы и
  p95), тиком его схлопнуть нельзя, и дефолтный троттл означал бы молчаливую потерю слагаемых.
  Частота у чисел выражается только ЯВНЫМ правилом оператора.

**Цена и остатки.**
* Существующий тест `test_observability_config.py::test_stats_dict_validates` держал прежний
  контракт и покраснел ровно на этой смене — переписан на новый, с обеими половинами
  (плоскость доезжает; лог-канал остаётся включённым).
* **Бенч шага 5 задачи НЕ взят и это не скрыто:** цену решения задаёт `ObservationPolicy.resolve`,
  который на каждое число проходит правила и строит `PolicyDecision`. Замер соло, три прогона:
  выключенная правилом метрика 14.836 / 13.844 / 6.985 мкс на вызов при цели ≤ 0.5 мкс; включённая
  при живой политике 27.113 / 26.449 / 12.017 мкс против 11.511 / 11.626 / 5.062 мкс без политики
  (то есть «включённая без изменений» тоже не выполнено — она дороже в 2.3 раза). Машина в этих
  трёх прогонах показала двукратный разброс абсолютных чисел, устойчиво только ОТНОШЕНИЕ.
  Лечится это задачей 2.4 той же фазы (мемоизация `(path) → PolicyDecision`), и до неё правка
  на живой стенд идти не должна.

### ADR-PM-047 — схема без мёртвых и без-схемных ключей: `history` — под-секция, `errors.enabled` гасит менеджер (2026-09-02, Task 2.2)

**Статус:** принято
**Дата:** 2026-09-02
**Refs:** plans/observability-closure/phase-2-one-policy.md (Ф2, задача 2.2), plan.md §3,
`configs/observability_config.py::ObservabilityHistoryConfig`/`expand_observability`,
`managers/observability_wiring.py::resolve_history_store_settings`,
`managers/observability_reload.py::IDENTITY_SECTION_KEYS`/`observability_effective`/`observability_verified`,
`core/process_module.py::_wire_observability_hub`

**Контекст.** Инвентарь независимого тестера (AST + грепом) на 46 листовых полях
`ObservabilityConfig` нашёл: (1) `history` — механизм живой (`resolve_history_policy`), но секции
НЕТ в схеме, читается строковым путём мимо round-trip, и `history.level` отвергался операторской
дверью (`config.reload` inline) как незнакомый ключ (сверка задачи 5.4); (2) `errors.enabled`
существует в схеме с 2026-xx (дефолт `True`) и НЕ ЧИТАЕТСЯ НИГДЕ — `ErrorManager` создаётся
всегда, ключ не делает ничего; (3) readback называет поле логгера `groups`, схема — `logger_groups`
— тождественное сравнение вердикта не находит свой путь; (4) `session_ttl_sec`, `retention_*`,
`compress_rotated`, `channels.*.enabled`, `errors.include_stacktrace`, `commands.log_success`
эмитятся (или должны эмитироваться) фасадом, но readback их не отдаёт — `config_reload_verified`
отвечает `unverifiable` на каждой правке, не отличая «не проверено» от «проверено».

**Решение 1 — `history`.** Заведена `ObservabilityHistoryConfig` (enabled/level/max_rows/
max_age_sec/purge_interval_sec/db_path), поле `history` добавлено в `ObservabilityConfig` и в
`IDENTITY_SECTION_KEYS` (идёт мимо `expand_observability`, как `events`/`flight`/`voices` — у стора
нет менеджера, в поля которого секцию надо переводить). `DEFAULT_HISTORY_*` в
`observability_wiring.py` теперь ЧИТАЮТ схему атрибутом (`ObservabilityConfig().history.<field>`),
а не дублируют числа вторым литералом. `enabled`/`db_path` — новая пара полей, которой раньше не
было НИГДЕ (стор поднимался всегда, путь к БД был только машинным дефолтом); читает их
`resolve_history_store_settings` в `_wire_observability_hub`, гейтуя подъём стора и передавая
`db_path` в `wire_observability_store`.

**Решение 2 — `errors.enabled` (развилка задачи, вариант «а»).** Ключ ЧИТАЕТСЯ:
`expand_observability` гейтует раскладку плоскости ошибок — `False` даёт ПУСТОЙ `error`-словарь, и
`_create_error_manager` (`managers_config.get("error", {})` непуст) не создаёт менеджер той же
дорогой, что и процесс без секции `error` вовсе. Довод: плоскость ошибок реальна, и «выключить её»
— осмысленное операторское желание; вариант «б» (снять ключ из схемы с жалобой, как
`REMOVED_BATCHING_KEYS`) отвергнут — он отбирает у оператора ручку, которая по имени обещает
существовать, ради упрощения, которое не требовалось ни одним живым сценарием.

**Остаток, названный честно.** Читается ТОЛЬКО судьба `ErrorManager`; readback `error.enabled:
false` и явный маркер «инцидент идёт в логгер» — НЕ реализованы (задача этого не требует ни одним
пунктом приёмки: тест держит дизъюнкцию «гейт ИЛИ жалоба», и гейта достаточно). Дорога инцидента
БЕЗ `ErrorManager` уже существует независимо от этой задачи (`ProcessModule._install_process_hooks`
+ `HealthState.report_error` → `_safe_log` пишет голосом в журнал через health), но БЕЗ маркера
«плоскость ошибок операторски выключена» — отличить «нет ErrorManager, потому что оператор так
решил» от «нет ErrorManager, потому что секции не было в конфиге вовсе» по одному этому логу
нельзя. Если понадобится различать — отдельная задача, а не молчаливое расширение этой.

**Решение 3 — readback.** `observability_effective`: `groups` → `logger_groups` (имя схемы);
добавлены `retention_days`/`retention_total_mb`/`compress_rotated`/`retention_sweep_interval_sec`
(из живого `logger.config`), `channels.<имя>.enabled` (из живого `logger.config.channels`),
`error.include_stacktrace` (приватный `error._include_stacktrace` — у `error.config` его нет: он
становится `LoggerManagerConfig` внутри `ErrorManager` и теряет это поле). Добавлены три НОВЫХ
параметра функции: `command` (readback `commands.log_success` из приватного
`command._log_success_enabled`), `session_ttl_sec` (число, готовое вызывающим —
`layers.effective_session_ttl()`), `history` (словарь, готовый вызывающим —
`resolve_history_policy(svc)`). `observability_verified` получил identity-путь для скаляра
`session_ttl_sec` (та же корзина логики, что у `heartbeat_interval_sec`, но без своего резолвера —
значение приходит от вызывающего).

**Живая находка попутно.** `observability.commands.log_success` эмитился фасадом с самого начала
(`expand_observability`), но НИКОГДА не доставлялся до живого `CommandManager` на пересборке —
третьей точки дороги не было вовсе (`_rebuild_and_apply` не принимала `command`). Правка легла бы в
слой, была бы видна в провенансе и не действовала — тот же класс дефекта, что уже трижды ловили у
`events`/`flight`/`voices` (ADR-PM-036/037, Task 1.4). Закрыто той же третьей точкой: `command`
параметром в `apply_observability_layers`/`_rebuild_and_apply`, вызывающий —
`CommandManager.set_log_success_enabled`.

**Открытый хвост (не в этой задаче).** `stats.enabled` (Task 2.1) не покрыт верификатором —
`config_reload_verified` отвечает `unverifiable`, `checked: 0` при живом эффекте (найдено стендом
2026-09-01). Требует живого `StatsManager` в харнессе readback'а (территория Task 2.1/стенда, не
схемы) — см. `plans/observability-closure/stand-phase-2.md` и раздел «что осталось незакрытым» в
коммите этой задачи.

**Остаток по `history` — был назван, а не закрыт; закрыт добором 2026-09-02.** Приёмка задачи
(пункт 1) требует ЖИВОГО эффекта: «`config_reload_verified(history.level=WARNING)` → `confirmed`;
стор перестаёт принимать INFO (пара до/после по счётчику строк)». Задача 2.2 взяла только первую
половину — `history.level`/`max_rows`/`max_age_sec`/`purge_interval_sec` читались readback'ом и
пересчитывался кэш `svc._observability_history_policy`, но живой порог `StoreTapChannel`
(`wire_observability_store(..., min_level=…)`) выставлялся РОВНО ОДИН РАЗ на подъёме, и
`history.level=WARNING` давал `confirmed` readback (честный) при сторе, продолжающем принимать INFO
до рестарта — ложный `confirmed`, а не `unverifiable`.

Закрыто добором: `reapply_observability_store_level(store, error_manager, logger_manager, process,
min_level)` (`observability_wiring.py`) и его общее тело с подъёмом — `_attach_store_taps` (тот же
цикл `mgr.add_tap(StoreTapChannel(...), min_level=…, name=tap_name)`, что раньше жил только внутри
`wire_observability_store`). `_cmd_config_reload` зовёт её ПОСЛЕ пересборки слоёв, когда и только
когда `resolve_history_policy(svc)["level"]` реально сменился (сравнение со старым кэшем) — вызов на
каждый `config.reload`, не тронувший `history`, был бы работой без наблюдаемого эффекта.

**Форма, а не `remove_tap`+`add_tap`.** `add_tap` идемпотентен ПО ИМЕНИ
(`ChannelRoutingManager._tap_sinks[tap_name] = (channel, threshold)` — присваивание словаря по
существующему ключу, без изменения размера) — переустановка порога зовёт `add_tap` СНОВА с новым
`StoreTapChannel` и ТЕМ ЖЕ `tap_name`, без предварительного `remove_tap`. Опасность, которую задача
2.2 назвала и не проверила («что если два `config.reload` гонятся за одним тапом»), закрыта в двух
частях, разного веса:
* **окно «tap отсутствует»** (запись, попавшая между `pop` и следующим `[...] =`, увидела бы ноль
  tap'ов и потерялась бы молча) — закрыто СТРУКТУРНО: `remove_tap` в пути переустановки не зовётся
  вовсе, что доказано детерминированным тестом-шпионом
  (`test_observability_store_wiring.py::TestReapplyStoreLevel::
  test_reapply_never_calls_remove_tap_no_absence_window`), а не гонкой по удаче таймингов;
* **краш итерации** (`RuntimeError` на изменение словаря во время чужой итерации) — потоковый
  стресс (`TestReapplyStoreLevelRace`, реальный `LoggerManager`, несколько эмиттеров ×
  переустановщиков) не уронил исключения НИ РАЗУ — но, честно, ручная проверка тем же стрессом
  (`sys.setswitchinterval(0.00001)`, 2000×8 итераций) НЕ уронила исключение и на инъекции,
  воспроизводящей отвергнутый `remove_tap`+`add_tap` — судя по всему, `list(dict.values())` в
  CPython не отдаёт GIL посреди своего C-вызова, и это наблюдение об интерпретаторе, а не гарантия.
  Довод против `remove_tap` держится на первом пункте (окно потери записи, доказано структурно), а
  не на этом отрицательном результате потокового стресса.

**Гонка двух `config.reload` — потенциальные ИСТОЧНИКИ есть, но применение УЖЕ сериализовано
`layers.lock`.** Отправители правда разные потоки: IPC-путь (backend_ctl, ProcessManager-хаб, любой
отправитель через `RouterManager`) идёт через единственный потребитель `router_manager.receive()` —
воркер `message_processor` (`process_module/threads/system_threads.py::_message_processing_loop`); а
`ConsoleAdapter.setup()` (интерактив, `console.interactive=True`, «God Mode» уровня 3, **дефолт
`False`** — `console_module/configs/console_config.py`) вешает `cmd_mgr.handle_command` НАПРЯМУЮ на
callback входного потока `ConsoleInput-{name}` (`console_manager.py::enable_input`), МИМО роутера.
Но `_cmd_config_reload` держит `with layers.lock:` (`ObservabilityLayers._lock`, `threading.RLock`,
`observability_layers.py:405`) на ВСЁ время пересборки — как `apply_observability_layers`, так и
добавленный этой правкой `reapply_observability_store_level` живут ВНУТРИ этого `with` (строки
1968–2250 `builtin_commands.py` на момент правки). Докстринг `ObservabilityLayers.lock` называет
причину прямо: «держится и на время пересборки» — «пересборка читает слои и применяет результат
двумя шагами, и две пересборки внахлёст могут закончиться тем, что последней применится СТАРШАЯ по
времени чтения». Значит два `config.reload` на ОДНОМ процессе — с консоли и по IPC одновременно —
СЕРИАЛИЗОВАНЫ уже существующим (не этой задачей заведённым) механизмом. Проверено не только чтением:
`test_f2_task22_history_store_level_reapply.py::TestConcurrentConfigReloadsAreSerializedByLayersLock`
гоняет ДВА РЕАЛЬНЫХ потока с `threading.Barrier` (синхронный старт) на РАЗНЫЕ уровни (`WARNING`
против `ERROR`) через настоящий `handle_command` — 0 исключений на 5 прогонах подряд, финальный
порог ОБОИХ менеджеров (`error`/`logger`) согласован и равен ОДНОМУ из двух запрошенных уровней, не
смеси. Выбор формы (`add_tap`-only, без `remove_tap`) при этом НЕ полагается на `layers.lock`: он
защищает от гонки МЕЖДУ двумя ВЫЗОВАМИ команды, а не от чтения `_tap_sinks` ГОРЯЧИМ ПУТЁМ эмиссии
(`_emit_to_taps`), которое не берёт лок вовсе и остаётся защищённым структурно (см. докстринг
`reapply_observability_store_level`).

Живой пары до/после по счётчику строк через РЕАЛЬНЫЙ вход `config.reload` (не вызов механизма
напрямую) —
`test_f2_task22_history_store_level_reapply.py::TestHistoryLevelReappliesLiveOnConfigReload`.
`enabled`/`db_path` по-прежнему читаются только на `_wire_observability_hub` — задача 2.2 (и этот
добор) их не берёт, см. докстринг `resolve_history_store_settings`; «стор появился/исчез на лету» —
отдельная задача.

**Отвергнутые альтернативы.**
* **`errors.enabled` снимается из схемы (вариант «б»)** — см. «Решение 2» выше.
* **Полная readback-симметрия `history`/`command`/`session_ttl_sec` и в `introspect.observability`**
  — не сделана: `_cmd_introspect_observability` уже несёт `history` отдельной секцией
  (`_history_report()`), и дублировать её внутри `effective` без запроса приёмки — расширение
  задачи, не её требование. `commands.log_success`/`session_ttl_sec` в `introspect.observability`
  тоже не добавлены по той же причине.

### ADR-PM-048 — совет автору ключа не повторяется дорогой без автора: `ttl-sweeper` молчит про ADR-PM-046 (2026-09-08, Task 4.11, вердикт CTO)

**Контекст.** Task 4.11 перенесла предупреждение ADR-PM-046 (смена смысла `stats.enabled`) со
стадии разбора на шов пересборки — `compose_managers_payload`. Цель формулировалась как «звучит
раз на ДЕЙСТВИЕ, а не N раз на разбор». Ревью и вердикт CTO показали, что цель на этом шве
достижима не полностью, и вскрыли **ложное утверждение в докстринге**: он называл функцию
«ЕДИНСТВЕННОЙ, что зовётся РОВНО один раз на действие оператора».

**Факт, из которого всё следует.** `_voice_repurposed_stats_enabled` — предикат СОСТОЯНИЯ
(`resolved["stats"]["enabled"] is False`), поставленный на шов пересборки. Такой голос считает
**пересборки**, а не действия. Он равен «раз на действие» ровно до тех пор, пока у каждой
пересборки есть автор.

**Дорог пересборки шесть, посчитано грепом:** рождение менеджеров (`process_managers.py:160`,
без `origin`); `boot:layers` / `boot:companion`; `watcher:app` / `watcher:recipe`;
`command:config.reload` / `switch:broadcast`; `switch:<reason>`; **`ttl-sweeper`**. Автора нет
только у последней — это говорит сам модуль (`observability_ttl.py:43-44`: «единственный
источник смен, за которым не стоит человек»).

**Воспроизведено (зонды CTO, настоящий `LoggerManager`, чтение из `system.log`):**

- окно 2.0 с; L1 `stats.enabled: false` → 1 строка. Истёк ПОСТОРОННИЙ ключ L3 (`log_level`) →
  свип внутри окна: строк +0, `windowed_suppressed` 0→1. Затем один настоящий `config.reload`
  за окном → «(подавлено с прошлой записи: **1**)». **Эта единица — таймер:** оператор не делал
  ничего, а читает «одно ваше действие проглочено»;
- окно 0.5 с; L3 `stats.enabled: true` поверх L1 `false` → применение молчит (resolved=true).
  Истёк сам `stats.enabled` → свип даёт **две** строки WARNING: ADR-PM-046 и «TTL истёк — …
  возвращены к нижнему слою: stats.enabled»;
- окно 0.2 с; сломанный `error_manager.reconfigure` → `rebuild_pending=True`, три такта
  (1 expire + 2 retry) → **3** строки ADR-PM-046. Голос стоит ДО `reconfigure`, поэтому на
  залипшем отказе он звучит на каждом такте, в котором окно открыто.

**Решение: голос молчит, когда `origin` пересборки — `ttl-sweeper`.** Гейт по `origin`, а не по
чему-либо ещё: это единственный факт, отличающий свип, и аудит им уже пользуется.

**Довод — не «таймер менее важен», а адресат.** Текст голоса есть совет ТОМУ, КТО ПОСТАВИЛ КЛЮЧ
(«замените на `enabled: true, log_snapshots: false`»). Свип перепрофилированный ключ не вводит:
`false`, который он применяет, пришёл из L1/L2 и уже прозвучал тогда, когда этот слой применял
его автор. Свип лишь снимает то, что ключ маскировало, — и об ЭТОМ у него есть собственный голос
`_announce_revert` (WARNING, с именем истёкшего ключа, третий зонд его и показал). Дорога не
молчит; она перестаёт повторять чужой совет.

Довод отвергнутого варианта (а) — «оператору стоит узнать, что настройка вернулась к `false`» —
**верен, и его уже исполняет `_announce_revert`**. Цена (а) воспроизведена: число «подавлено»
становится суммой двух разнородных величин без признака, какая из них какая.

**Названная цена принятого решения (не замолчана).** Если L3-правка `stats.enabled: true`
маскировала `false` из L1 в момент применения L1 (голоса тогда не было), а потом истекла — совет
не прозвучит до следующего boot. Дом подсказки — `_announce_revert`, единственное место, где
известно, ЧТО именно истекло. Это долг с домом, а не условие закрытия: оператор всё равно
получает «stats.enabled возвращён к нижнему слою», а boot переголосит.

**Третий вариант, рассмотренный и отвергнутый — (в): голос на ПЕРЕХОДЕ действующего значения, а
не на состоянии.** Семантически чище всего: свип с посторонним ключом молчал бы сам, свип,
вернувший `false`, голосил бы сам — без гейта по `origin` вовсе. Отвергнут, потому что ломает
принятый критерий «три reload → подавлено 2» (стало бы 0), требует памяти о прошлом действующем
значении и является редизайном, а не волной 1. Если после этого решения число продолжит удивлять
— это следующая форма, и её дом — Task 4.9 (`KnobManager`), где у ручки появится состояние.

**Что НЕ решается этим ADR.** Трёхстадийность `config.reload` (сознательное решение B2/Task 5.7).
Контракт `emergency_log`. Дорога рождения менеджеров остаётся без `origin` — там различать не с
чем, рождение однозначно.

**Сторожа.** `test_f4_task411_ttl_sweeper_is_silent.py` — набор написан НЕЗАВИСИМЫМ тестером
вслепую, в worktree на коммите до реализации, по критериям приёмки: 4 красных до правки
(критерии «свип молчит», «повтор молчит», «таймер не в числе подавленных») и 7 зелёных на
критерии «авторские дороги продолжают голосить» — последнее и есть контроль достижимости, без
которого ноль в первых трёх ничего бы не значил.

---

### ADR-PM-049 — `StateProxy` заводит фреймворковый `GenericProcess`, а не прототипный `GenericProcessApp` (2026-09-21, line-sim Task 2.0, вердикт CTO)

**Статус:** принято. **Отменяет** примечание к `GenericProcessApp` в
`plans/2026-07-06_constructor-master/app-template-idea.md` §3.1 («только `app_module`,
иначе новое runtime-ребро process→state_store») и пункт 4 «Открытых вопросов» §7 того же
файла («РЕШЕНО: строго `app_module`»). Сам файл не правится — отмена живёт здесь.
Связано: ADR-APP-006 (`GenericProcessManagerApp._setup_state_store` — серверная половина,
store поднимается только при непустом посеве), ADR-APP-007 (дефолтный посев
`{"processes": {...}}` у generic-дороги — store есть у любого generic-приложения).

**Контекст.** Клиент дерева состояния в процессе создавал только прототипный
`GenericProcessApp`. У generic-приложений (`apps/line_sim`, `examples/minimal_app`), чей
`process_class` — голый `GenericProcess`, `ctx.state_proxy` был `None`, а heartbeat молчал о
`processes.<p>.health`/`state` (оба пути гейтятся `getattr(self._services, "_state_proxy", None)`).
Механизм был заперт в прототипе; по правилу «запертое выделяется, не копируется» он переезжает.

**Решение.**
- `GenericProcess._init_custom_managers()` (шаг 6 `initialize()`) создаёт `StateProxy(process_name,
  router=router_manager, server_target="ProcessManager", logger=self.logger_manager)`, зовёт
  `initialize()` и регистрирует `state.changed` — **до** `super()._init_custom_managers()`
  (оркестратор кладёт `_state_proxy` в `PluginContext` внутри super-вызова) и до старта
  message_processor (шаг 7).
- Прокси из конструктора (`state_proxy=...`) имеет приоритет: свой не создаётся, обработчик
  регистрирует шаг 10 `_init_state_proxy`. Свой прокси в `self.state_proxy` **не** кладётся —
  иначе шаг 10 регистрирует второй раз, а дубликат в `ExactMatchStrategy` проигрывает молча.
- Нет `router_manager` → прокси нет. Флага «выключить прокси» нет (YAGNI).
- `GenericProcess.shutdown()`: `proxy.shutdown()` (шлёт `state.unsubscribe_all`) до базового
  shutdown, пока роутер жив.
- `GenericProcessApp` — пустой подкласс, исторический адрес ~116 ссылок `process_class` в YAML.

**Почему довод отменяемого решения устарел.** Runtime-рёбра `process_module → state_store_module`
уже есть (`managers/telemetry_reload.py:28`, `configs/observation_policy.py:80`), обратного ребра
нет — цикла не возникает. Вариант `app_module` требовал бы нового класса-процесса и правки
`process_class` в YAML обоих generic-приложений.

**Store-less режим (зафиксирован как ТЕКУЩЕЕ поведение, не норма).** Приложение с явным
`state_bootstrap → {}` store не получает (ADR-APP-006), но прокси у процессов есть: `set`/merge
heartbeat уходят в PM без обработчика (fire-and-forget), `get` вне приёмного потока досиживает
таймаут и отдаёт default, процесс живёт. Пиновка — `test_generic_process_state_proxy.py::
test_storeless_mode_get_returns_default_and_process_lives`.

**Контракт реентерабельности.** Синхронный `get`/`subscribe(sync=True)` из message-handler на
приёмном потоке роутера бросает `RouterReentrantRequestError` — это контракт, не глотать. Кэш
держит dict-значение листьями, поэтому `get` узла-поддерева всегда идёт в IPC; фоновый поток,
который приёмный поток *ждёт* через `join`, тоже зависает до таймаута (ответ разбирает тот же
приёмный поток) — измерено на фикстуре Task 2.0.

**Отвергнуто.** `app_module` как дом класса (см. выше); опция конфигурации для отключения прокси
(ни одному приложению не нужна).

**Сторожа.** Независимая приёмка тестера (`test_generic_process_state_proxy_acceptance.py`,
`apps/line_sim/tests/test_state_proxy_live.py`) + hazard-тесты автора
(`test_generic_process_state_proxy.py`: порядок относительно шага 7, одна регистрация по счёту
вызовов dispatcher'а, приоритет конструкторного прокси, слот логгера, порядок останова,
`router_manager is None`, store-less режим).

### ADR-PM-050 — CPU процесса по тактам с частотой из реестра, замер каждый тик; время транспорта по штампу `perf_counter_ns` (2026-09-30, Task 4.5)

**Контекст.** Цель владельца (`docs/claude/memory/project_capacity_planning_goal.md`) — знать требования к
мощности: из каких стадий складывается задержка кадра и чем упирается процесс. Для этого нужны два
постоянно включённых показания, которых не было: **сколько ядер занимает процесс** (один процесс ≈ 1 ядро —
упор в GIL/код, все ядра — упор в железо) и **сколько кадр идёт между процессами**. Вместе с
`queue_wait_ms` (ожидание в `chain_queue`) и `plugin_ms` (сам `process()`/`produce()`) они дают атрибуцию
задержки по стадиям. Поля и их границы — `README.md` модуля, раздел «Наблюдаемость пути кадра».

**Решение.**
1. **CPU** — `heartbeat/cpu_clock.py`: `QueryProcessCycleTime` (число тактов всех потоков процесса) ÷ частота
   из реестра `HARDWARE\DESCRIPTION\System\CentralProcessor\0\~MHz`, прочитанная один раз. `cores` =
   ΔCPU-секунд / Δстенного времени между тиками. Вне Windows и при любом сбое ctypes/реестра —
   `time.process_time()`; путь виден в `method` (`cycles` | `process_time`).
2. **Замер — на каждом тике heartbeat, безусловно**; гейт `telemetry.publish` решает только, попадёт ли
   `state.cpu` в дерево. `sample()` зовёт один тик, опрос читает `last_cpu_cores` и окно не сдвигает.
3. **Транспорт** — отправитель (`SourceProducer`, `PipelineExecutor`) кладёт в item
   `_t_sent_ns = time.perf_counter_ns()` всегда (не под `FW_FRAME_TRACE`); `DataReceiver` вынимает штамп
   (`pop`, даже испорченный — ключ не должен уйти дальше по цепочке) и ведёт EMA α = 0.1 `transport_ms`.
   В число входят отправка, межпроцессная очередь data, unpickle и SHM-restore.

**Отвергнуто.**
* **`psutil.Process.cpu_times()`.** На Windows он тик-сэмплирует планировщик (шаг ~15.6 мс); на коротких
  окнах врал на порядки, нагрузку прятал или множил примерно в сто раз (так записано в docstring
  `cpu_clock.py`; собственного замера в 4.5 не делалось). Нужны измеренные ядра, а не оценка по тикам.
* **Калибровка частоты busy-циклом при старте.** Под нагрузкой стенда в Task 4.6 она дала 2.76 ГГц против
  3.10 ГГц по реестру (−12 %): калибровка запускалась как раз «не в покое». Константа из реестра на
  этой машине точнее. В коде калибровки нет: при отсутствии ключа или сбое выбирается `process_time`.
* **`time.time()` для транспорта.** Шаг 15.6 мс на Windows при типичном транспорте в единицы миллисекунд.
  `perf_counter_ns` на Windows общесистемный, поэтому штамп родителя сопоставим с часами потомка (дельта
  родитель/потомок 0.6–0.8 мс, замер лида).
* **Замер CPU под тем же гейтом, что публикация.** Первая редакция ставила `sample()` внутрь
  `if "cpu" in allowed_metrics`. Боевой конфиг прототипа держит `default_enabled: false` с метриками
  `fps`/`latency_ms` — `sample()` не вызывался никогда: `last_cpu_cores` после четырёх тиков — `None`,
  `introspect.status` отдавал `cores: None` при растущих `seconds_total` (ревью 4.5, находка 1). Гейт —
  про push, знание процесса о себе от него не зависит (та же логика, что у `current_levels_snapshot`,
  вызывающего сборщик с `allowed_metrics=None`). Цена: один ctypes-вызов на тик.
* **Общий синглтон `process_clock()` как окно дельты.** Он переносил бы окно между экземплярами heartbeat и
  делал «первый тик без cpu» зависимым от порядка тестов. Окно — у каждого `ProcessHeartbeat`
  (`CpuClock()`), синглтон остался для `seconds_total` в `introspect.status`.

**Последствия и границы.**
* `transport_ms` включает ожидание во входящей mp-очереди, пока приём блокирован backpressure'ом `chain_queue`: рост вместе с `queue_wait_ms` = упор в исполнитель получателя, а не в транспорт (ревью итерации 2, N1).
* Каталог метрик фреймворка: 5 → 10 имён (`queue_wait_ms`, `pacer_late`, `cpu`, `plugin_ms`,
  `transport_ms`); стражи каталога обновлены литералами.
* **`~MHz` проверена только на i5-12500H (3110 МГц).** На AMD и серверных процессорах значение реестра
  может не совпадать с частотой, в которой считает `QueryProcessCycleTime`; там `cores` нужно сверять
  отдельно, прежде чем ему верить. Сверка не сделана.
* Штамп транспорта проверен на Windows; на других ОС сопоставимость часов родителя и потомка в 4.5 не
  измерялась.
* EMA (`queue_wait_ms`, `transport_ms`, `plugin_ms`) держат последнее значение без трафика; свежесть — по
  `cycles` воркера, не по `snapshot_ts`.
* `plugin_ms` ключуется именем плагина: одноимённые экземпляры сливаются в одну EMA.
* Сумма `transport_ms + queue_wait_ms + plugin_ms` — атрибуция по стадиям; её сходимость с измеренной
  задержкой кадра не проверялась, живой стенд в 4.5 не поднимался.
* Байты SHM (`bytes_written` / `bytes_read` / `bytes_mapped`, `restore_failures`) считает
  `FrameShmMiddleware` (см. `router_module/README.md`); байты удачной ссылки засчитываются даже если
  сообщение потом отброшено целиком (4.4c).

**Refs:** `plans/transport-single-policy/task-4.5.md`, `docs/reviews/2026-09-30_task-4.5-review.md`
(находки 1, 3, 4, 5), `heartbeat/cpu_clock.py`, `heartbeat/process_heartbeat.py`,
`generic/data_receiver.py`.


### ADR-PM-051 — Планировщик привода `ActuationScheduler`: один на процесс, `fire` — диспетчер вызываемого payload, допуск на запись (2026-10-02, Task 5.2)

**Контекст.** Решатель `robot_control` ждал механизм прямо в `process()`: `time.sleep(reject_delay_ms)` на
каждом браке и на каждом reject-маркере. Сон останавливал исполнитель процесса на время транзита изделия до
толкателя. После стоянки в голове копились тысячи маркеров, и каждый отрабатывал задержку заново (ADR-174:
20 тыс. × 100 мс ≈ 33 мин отбраковки давно ушедших бутылок). Решения дизайна — `docs/reviews/2026-10-02_phase5-design-cto.md`
(решения 1, 6, 8), вход `ctx.scheduler` — решение владельца 2026-10-02, спека — `plans/transport-single-policy/phase-5.md`, Task 5.2.

**Решение.**
1. **Класс фреймворка** `generic/actuation_scheduler.py`: куча целей под `threading.Condition`.
   `schedule(fire_at, window_end, count, payload, *, tolerance_s=None)` → `"scheduled"` | `"missed"`
   (`now > window_end + tolerance` — в кучу не ставится, `missed_items += count`; иначе `fire_at = max(fire_at, now)`).
   `tick()` стреляет все `fire_at <= now`, `late_fires += 1` на запись при `now − fire_at > tolerance`.
   `run_loop(stop_event, pause_event)` — цель воркера `ExecutionMode.LOOP`; на стопе невыстреленное не стреляет,
   `unfired_on_stop_items += count`.
2. **`fire` вызывается ВНЕ `Condition`.** Медленный привод не держит `schedule()` в потоке исполнителя, и
   `fire` может сам звать `schedule()` (следующий шаг привода) без дедлока.
3. **Исключение из `fire` не убивает цикл.** Оно считается (`stats()["fire_errors"]`) и уходит в `on_error`;
   у планировщика процесса это `ctx.health.report_error(exc, context="actuation.fire")` — одна дверь инцидента.
4. **Один планировщик на процесс — на `services._actuation_scheduler`.** `PluginContext` у каждого плагина
   свой (`with_config` создаёт новый), поэтому объект хранится на сервисах процесса и создаётся под модульным
   замком (get-or-create с двойной проверкой). Первое обращение при `worker_manager is not None` создаёт воркер
   `actuation` с **`auto_start=True` явно**: у настоящих `WorkerAdapter`/`WorkerManager` умолчание `False`.
   Импорт класса — внутри свойства (цикл `generic/__init__` → `generic_process` → `plugins`).
5. **`fire` планировщика процесса — диспетчер `payload(count)`** (решение лида по пробелу спеки, найденному
   слепым тестером). Общий планировщик не знает плагинов; плагин передаёт вызываемый payload — у `robot_control`
   это его `_on_actuation_fire`, который пишет только счётчики (решение 6: вердикт пишется на решении).
6. **Допуск — на запись** (`schedule(..., tolerance_s=...)`, `None` — допуск конструктора). Регистр
   `actuation_tolerance_ms` принадлежит плагину, а планировщик один на процесс: два плагина с разными допусками
   не должны делить один. Запись хранит свой допуск и для `missed`, и для `late_fires`. Пробел спеки закрыт
   решением исполнителя, принятым лидом 2026-10-02.
7. **`robot_control`:** `effective_transit = transit_ms or reject_delay_ms`; `0` → `immediate`, выстрел синхронно,
   планировщик не создаётся. Нет `capture_ts` → `unscheduled`, без постановки. Запись о разрыве (5.3) — одна
   постановка с окном `[first + transit, last + transit]`. `fired`/`missed`/`unscheduled` в `cmd_get_stats` —
   счёт плагина; `late_fires`/`unfired_on_stop_items` — счёт планировщика процесса.

**Отвергнуто.**
* **Свой планировщик и воркер у каждого плагина** (первоначальное решение 1 CTO) — перевёрнуто решением владельца:
  два решателя одного процесса дали бы два потока на одну работу и две разные шкалы опозданий.
* **`fire` пишет вердикт-документ.** Документ датировался бы моментом механизма, а не решения, и выстрел по
  записи о разрыве на 1078 кадров дал бы 1078 документов.
* **Допуск — свойство планировщика, плагин ставит его при первом обращении.** Последний обратившийся плагин молча
  менял бы допуск соседу; ошибка без симптома.
* **`fire` под замком** (проще счёт) — медленный привод блокировал бы `schedule()` исполнителя, то есть вернул бы
  ровно ту остановку конвейера, которую задача снимает.
* **`threading.Timer` на каждую цель** — поток на брак; на записи о разрыве и сериях брака это сотни потоков.

**Последствия и границы.**
* `actuation_late_fires` и `actuation_unfired_on_stop_items` у плагина — числа ВСЕГО процесса: при двух
  плагинах-решателях в одном процессе они общие. Плагин не видит, опоздал ли его выстрел.
* Точность выстрела живьём ограничена сеткой часов: `time.time()` на Windows — 15.6 мс; критерий
  «в `[fire_at, fire_at + 0.002]`» проверен только на подменных часах. Живьём — `late_fires` и p99 опоздания.
* `PLUGIN_API_VERSION` не поднят (аддитивное свойство, политика — minor); вопрос вынесен лидом в открытые.
* Если `create_worker` вернул `False`, планировщик живёт без воркера: цели копятся (видно в `pending()`),
  причина звучит одним WARNING.
* Стоп воркера очищает кучу; цели, поставленные после стопа, остаются в куче до перезапуска.

**Refs:** `plans/transport-single-policy/phase-5.md` (Task 5.2), `docs/reviews/2026-10-02_phase5-design-cto.md`,
`docs/reviews/2026-10-02_phase5-spec-review-w2.md`, `generic/actuation_scheduler.py`, `plugins/base.py`
(`PluginContext.scheduler`), `Plugins/control/robot_control/plugin.py`.

### ADR-PM-052 — Граница модели доступности ключей: валидатор считает «имя есть», рантайм может сбросить ключ (2026-10-03, Task 5.9a)

**Контекст.** После T1 `color_mask` отдаёт только `mask`, а `validate_chain` смотрел лишь предыдущий узел,
поэтому `inspection_basic.yaml` падал на `check()`. Task 5.9a ввела модель «проход ключа»: валидатор считает, что
между плагинами едет один dict, поэтому вход узла i покрыт, если ИМЯ его порта есть среди имён проводов процесса ∪ выходов
узлов 0…i-1 (`available_keys`, последний производитель выигрывает). Спека — `plans/transport-single-policy/phase-5.md`.

**Решение.** Модель принята как есть, с известной границей.
1. Валидатор считает ключ живым, пока его не перезаписал выход узла. Он НЕ знает, что плагин вернул СВЕЖИЙ dict.
2. Рантайм такие ключи теряет: `line_filter`, `center_crop`, `stitcher`, `renderer_compositor` возвращают
   новый dict, а `plugin_runner.py:55-59` переносит только системные поля.
3. Следствие: процесс `proc = [blob_detector, line_filter, color_mask]` с проводом `cam…frame → proc.blob_detector.frame`
   даёт `check() == []`, хотя `frame` до `color_mask` не доходит.
4. Дыра зафиксирована характеризационным тестом `process_manager_module/tests/test_t59a_review_author.py`
   (`test_model_boundary_fresh_dict_plugin_in_the_middle_is_invisible_to_check`): он фиксирует дыру, не одобряет её.
   Он покраснеет, только если новая модель по умолчанию считает, что плагин без объявления ключи НЕ переносит;
   при умолчании «переносит» тест надо переписать вместе с объявлением у `_FreshDictLike`.

**Не решено.** Вопрос модели («плагин объявляет, какие ключи переносит» против «валидатор знает про свежий dict»)
передан CTO — `docs/claude/OPEN_QUESTIONS.md`, запись 2026-10-03, решение при приёмке фазы 5.

**Refs:** `plans/transport-single-policy/phase-5.md` (Task 5.9a), `plugins/port.py` (`available_keys`,
`validate_chain_detailed`), `process_manager_module/topology/blueprint.py` (`SystemBlueprint.check`).

### ADR-PM-053 — Сборкой владеет поток-исполнитель: слот процесса в `gc_discipline`, в GUI — главный поток Qt (2026-10-06, T1)

**Статус:** принято
**Refs:** `plans/2026-10-03_lifecycle-owner-scope/task-T1.md`, `docs/reviews/2026-10-05_lifecycle-abort-root-cause-cto.md`

**Проблема.** Автосборка CPython запускается на том потоке, который перешёл порог поколения. В
GUI-процессе это рабочий поток: финализаторы Qt-обёрток (и закрытие областей владения из
финализатора) исполняются не на потоке `QCoreApplication`. Итог — abort/AV в GUI-процессе и в
прогоне тестов (разбор CTO).

**Решение.** В `process_module/lifecycle/gc_discipline.py` — **слот процесса** (один: `gc`
глобален). `collect_on(executor)` занимает слот: автосборка выключена (`prior` запомнен), сборку
зовёт тик исполнителя на ЕГО потоке — по порогам поколений, как CPython. `release()` возвращает
ровно `prior`, снимает свою заморозку и хук. Повтор с тем же исполнителем — тот же объект, с
другим — `RuntimeError`. `enforce()` лечит автосборку, включённую извне, и считает нарушения.
Наблюдаемость (`observe`) за флагом, выкл. — ноль цены (нет хука, нет `perf_counter`).
Qt-адаптер `frontend_module/core/qt_gc_policy.py` даёт исполнитель на `QTimer(parent=app)` и
`collect_now()` (полная сборка + `flush_deferred_deletes` вне цикла событий). Точки включения:
`run_gui` прототипа сразу после `QApplication`, фикстуры `_gui_memory_policy` /
`_gui_memory_boundary` в `modules/conftest.py` и корневом `conftest.py`.

**`GcDiscipline` — две правки.** `collect_scheduled` первой строкой уступает занятому слоту
(`False`, без исключения — heartbeat глотает исключения); `freeze_after_startup` с чужого потока
при занятом слоте отказывает со строкой лога. Слот пуст — бит-в-бит как раньше: не-GUI процессы
не меняются.

**Правила потоков.** Под локом модуля — только чтение/запись ссылки слота; владелец создаётся до
лока (аллокация под локом при живой автосборке → финализатор входит в лок → взаимоблокировка,
прецедент `qt_lifetime.py`). Хук `gc.callbacks` — только `+= 1`. Кроме `stats()`,
`collection_owner()`, `paused_gc()` — только поток владельца.

**Отвергнуто.**
- *Сборка в heartbeat-потоке (`collect_scheduled`) для GUI.* Это и есть «не тот поток»:
  финализаторы Qt-обёрток ушли бы на поток heartbeat.
- *Точечные исключения (`gc.disable` вокруг опасных мест).* Порог переходит любой поток в любой
  момент; список мест не закрывается.
- *Ядро внутри `frontend_module` (Qt).* Механизм нужен и без Qt (тесты механизма, будущий
  `apps/gui_client`); Qt — тонкий адаптер. Где жить ядру для `apps/gui_client` — открытый
  вопрос В4 к CTO (импорт тянет ядро `ProcessModule`).

**Цена и риск.** Пауза сборки — на главном потоке (≈ каденции CPython; `gen2` — десятки мс, мерит
стенд). `gc.unfreeze()` глобален: `rearm_freeze`/`release` снимают и стартовую заморозку.
Сторонний `gc.enable()` (site-packages) лечит `enforce`, чужие сборки видит `foreign_collections`.
Free-threaded Python — пересмотреть.

**Поправка 2026-10-06 (ревью р1 и арбитраж CTO D1–D3, `docs/reviews/2026-10-06_task-T1-review-r1-and-cto-arbitration.md`).**
- *Тик (D1).* «Как CPython» было неточно. Вход — только при `count[0] > threshold[0]`; поколение —
  старшее с `count > threshold` (строго). По порогам как CPython; страж long_lived из Python
  недоступен (`len(gc.get_objects(2))` на 1,5 млн объектов — 35 мс, не дешевле паузы) — вместо него
  ограничение по времени `full_interval_s`: gen2 тиком не чаще, чем раз в `full_interval_s` с
  последней полной сборки владельца любого происхождения (gen2 тиком, `collect(full=True)`, сборка
  перед заморозкой), иначе как `continue` CPython: gen1, если его счётчик выше порога, иначе gen0
  (ревью р2). Параметр `collect_on` / `install_gui_memory_policy`: по умолчанию
  60.0, конечный, `>= 0`, 0 — без ограничения. Отсчёт — от установки. `collect(full=True)` по
  времени не ограничен.
- *Наблюдаемость (D2).* `GcOwnerStats` — 17 полей: `full_collections` (int, растёт всегда),
  `max_pause_ms_gen0`, `max_pause_ms_gen1`, `max_pause_ms_full` (только при `observe`, ноль цены выкл.
  сохранён). Строка раз в 60 с дополнена `full=… max_gen0=… max_gen1=… max_full=…`.
- *Граница теста (D3).* `collect(full=True, refreeze=True)` и `collect_now(refreeze=True)`: после
  полной сборки `gc.freeze()`, владелец помечен как заморозивший — снимают `release`,
  `rearm_freeze`, выход `suspend`. Только фикстура `_gui_memory_boundary`; прод (тик, корень GUI) —
  никогда: объект, замороженный живым и умерший позже, резидентен до `gc.unfreeze()`; тест с
  `gc.unfreeze()` делает следующую границу полной сборкой всей кучи.
- *Мёртвая политика (ревью №1, №5).* Владельца сняли мимо `uninstall` → `collect_now`/`enforce` —
  строка лога и `RuntimeError`; граница теста — `pytest.fail` первой проверкой; `install` ставит
  новую политику вместо мёртвой. Мертва = владелец снят (`GcCollectionOwner.released`); владелец
  приостановлен `suspend_collection_owner` (`suspended`) — `install` бросает `RuntimeError`, реестр не
  тронут (ревью р2). Отказ подключить таймер с чужого потока — строка лога.
- *Отвергнуто.* «gen2 тиком никогда» — течёт (100 000 циклов в gen2 резидентны до `collect(2)`,
  замер CTO). Страж long_lived через `len(gc.get_objects(2))` — 35 мс на каждый тик. Заморозка в
  прод-тике — резидентность умерших объектов без границы, которая её снимет.

### ADR-PM-054 — Корень процесса `planes | transport | work` с барьерами; хук `_before_observability_teardown` удалён (2026-10-12, lifecycle-owner-scope Task 1.2a)

Корень процесса `planes | transport | work` с барьерами; хук `_before_observability_teardown` удалён; запись
сводки стопа PM — ADR-PMM-033 (п.4 в редакции Task 1.2), место в корне PM — ADR-PMM-036.

- *Решение.* `initialize()` первым шагом открывает корень `proc/<имя>` (`open_scope`, бюджет `work_s + infra_s`
  из словаря `stop_budget`, который раннер прикладывает `attach_stop_budget` до `initialize()`; без словаря —
  `DEFAULT_STOP_BUDGET = {"work_s": 3.0, "infra_s": 1.0}`). Три сегмента с барьерами: `planes` (logger,
  final_status, planes_report, error, stats, observation), `transport` (srm, router, command, console, записи
  наследника `_own_transport`, flush), `work` (hooks, plugins, записи наследника `_own_work`, workers).
  Закрытие — LIFO внутри сегмента, сегменты — `work` → `transport` → `planes`. Регистрируются только поздно
  связанные вызываемые (`_attr_call`, `_self_call`): горячая замена менеджера видна закрытию.
  `stop()` = статус STOPPING + `cancel()` корня, ничего не ждёт. `shutdown()` = `close_root()`: без корня
  `True` (закрывать нечего), иначе `not report.errors`; повтор — тот же отчёт. Провал `initialize()` закрывает
  корень. Раннер зовёт `close_root()` ровно один раз в `finally`; выжившие в отчёте корня (кроме ` (self)`) →
  `emergency_log` и выход `EXIT_SURVIVORS = 76`. Наследники (`GenericProcess`, `GenericProcessManagerApp`,
  `GuiProcess`) переносят код `shutdown()` в `_own_work` и своё `shutdown()` не переопределяют.
  Регистрации корня вынесены в два приватных метода `_register_planes` и `_register_transport`: харнесс теста
  зовёт настоящие регистрации, а не копию списка — копия расходилась бы с кодом.
- *Р4 (1.2b-2).* `close_root`/`attach_stop_budget` в `IProcessModule`, раннер — `isinstance`; утиная типизация по `close_root` снята; `_open_root` ставит `_ON_SHUTDOWN_WAIT_S` экземпляра из бюджета корня (ADR-BM-009).
- *Отвергнуто.* Три корня (по одному на сегмент) — нет общего срока и одного отчёта. Корень в `__init__` —
  процесс без `initialize()` держал бы открытый корень (страж G3). Хук как точка расширения — второй путь
  останова рядом с корнем, флаг единственности `_children_stopped`. Регистрация связанным методом
  (`self.router_manager.shutdown`) — горячая замена менеджера закрыла бы старый объект. `is_worker_running`
  как признак остановки — `stop_all_workers` пишет STOPPED безусловно; признак — `is_alive` потока.
- *Ограничение до 1.3.* Воркер, блокированный ресурсом плагина, на штатном стопе не встаёт к сроку `work`:
  `workers` закрывается раньше `plugins`, запись `.../work/workers` попадает в `survivors`, ребёнок выходит
  с 76, хотя до 1.2a выходил с 0 (daemon-поток). Снимает 1.3 (камера и воркер в одной области, G8).

### ADR-PM-055 — `ExecutorManager` в каждом процессе: слот `executors`, запись в `work` после `plugins`, ключ конфига `executors`, команда `introspect.executors` (2026-10-21, Task 1.9m)

Менеджер именованных исполнителей (ADR-WRK-006) собирается в каждом процессе; исполнители — из `config["executors"]`.
Парный ADR-CMD-007 (`CommandManager(executors=...)`, `executor="<имя>"`). Корень процесса — ADR-PM-054.

- *Решение.* `ProcessManagers.create_all`: сразу после `worker` и `logger` — `_create_executor_manager` (имя
  `executors_<процесс>`, `managers={"logger": logger}`); порядок `worker → logger → executors → error → router → stats →
  observation → command → console`. Менеджер идёт в `CommandManager(executors=...)` и в `ManagersBundle.executors`
  (умолчание `None`: bundle, собранный вручную в тестах соседей, поля не имеет). `register_all`:
  `if bundle.executors is not None: process.register_manager("executors", ...)` — условно, как у `error`.
- *Нулевая цена без исполнителей.* Объект менеджера, пустая дочерняя область и одна запись-вызов в `work`; потоков 0,
  строк лога 0. Единственная новая команда — `introspect.executors`.
- *Место в `work`.* `ProcessModule._apply_managers_bundle`: сразу после записи `plugins` —
  `work.own(_attr_call("executor_manager", "shutdown"), name="executors", kind="callable")`, затем
  `_attach_manager_scope(work, "executor_manager")` (область `executor_manager-scope`), затем
  `executor_manager.load_config(config["executors"])` (если менеджер не `None`). Атрибут `ProcessModule.executor_manager`
  (`None` до сборки). Почему здесь: (1) исполнители из конфига есть до любой регистрации команды, которая их назовёт
  (плагины, встроенные, наследники после `super().initialize()`); (2) фаза 1 `work` идёт по порядку регистрации —
  приём исполнителей закрывается раньше записей наследника и `workers`; (3) фаза 2 обратная: `workers` (ждёт и текущую
  операцию) → записи наследника → `executor_manager-scope` → `executors` → `plugins` → `hooks`; `transport` — после `work`.
  *Порядок дополнен ADR-PM-057 (C-60): `plugins-stop` идёт перед `workers`. Порядок уточнён ADR-PMM-040 / ADR-PM-059: записи крюка `_own_work_late` закрываются между `plugins-stop` и `workers` (у процесса без переопределения — прежний порядок).*
- *Ключ конфига `executors`.* В `proc_dict["config"]` (тот же путь, что `plugins`):
  `{"<имя>": {"kind": "keyed", "serial": ..., "max_workers": ..., "max_pending": ...}}`.
  `ProcessLaunchConfig.executors: dict[str, dict[str, Any]] = {}`; в `build()` пустое значение **снимается** — форма
  `proc_dict` у процессов без исполнителей прежняя (как `restart_policy`). Наверх `proc_dict` (как `workers`) не
  выносится: путь `config` уже доставляет вложенные dict.
- *Команда `introspect.executors`* (`builtin_commands.py`, рядом с `introspect.plugins`): ответ
  `{"success": True, "process": <имя>, **ExecutorManager.describe()}`; менеджера нет — `executors: {}`, `unavailable: []`.
  Менеджер берётся атрибутом `executor_manager`, не `_safe_get_manager` (ADR-PM-043: тот отдаёт сентинел, а не `None`).
  Поля созданного: `kind`, `source` (`config` / `code`), `serial`, `max_workers`, `max_pending`, `owned`, `workers`
  (`is_alive`, `status`; снятый — `absent`); зарегистрированного: `kind="registered"`, `source`, `type`. Список
  `unavailable = ["pending_depth", "running_keys"]` — у `KeyedExecutor` нет публичного чтения глубины очереди и ключей в
  работе; ядро не правится (OPEN_QUESTIONS). В `introspect.status` поле не добавлено — форма его ответа чужой контракт.
  Через backend_ctl: `driver.send_command(<процесс>, "introspect.executors")`.
- *Отвергнуто.* Ключ `executors` наверх `proc_dict` (как `workers`) — лишняя ветка в `build()` и `ProcessModule` при
  готовом пути `config`. Менеджер без записи в `work` (полагаться на `_WorkersStop`) — исполнитель остановится, но очередь
  получит отказ только в фазе 2, после всех `request_stop` записей `work`. Передача менеджера через `managers=` в
  `CommandManager` — словарь уходит наблюдателям миксина (ADR-CMD-007).
- *Следствия и риски.* Перестановка `executors` в `create_all` после `command` ломает подъём (`NameError` на
  `executors=`) — видно сразу. Запись `executors` в `work` должна стоять после `plugins` и до записей наследника и
  `workers`; смена порядка меняет момент закрытия приёма. Ограничение: запись конфига с опечаткой (`extra="forbid"`)
  даёт ERROR, процесс поднимается без этого исполнителя, команды, названные им, отклоняются при регистрации. Порядок
  создания и регистрации исполнителей PM — Task 1.9b.

**Reversible:** yes (убрать слот `executors`, запись в `work`, ключ конфига и команду; исполнителей из конфига пока не
использует ни один процесс прототипа).
**Refs:** `plans/lifecycle-stop-ownership/tasks/T1.9m.md` (D3, D6), ADR-WRK-006, ADR-CMD-007, ADR-PM-054, ADR-PM-043,
`process_module/tests/test_process_executors_acceptance.py`.


### ADR-PM-056 — Хук `ProcessModulePlugin.command_options`: опции регистрации команды плагина (2026-10-26, SPI.d1)

Плагину нужен публичный путь зарегистрировать свою команду с исполнителем (`executor`, `key_from`, ADR-CMD-007) и
описанием (`metadata`). `_auto_register_commands` звал `register_command(имя, метод)` без опций; иного пути не было:
повторная регистрация имени отклоняется, `overwrite_command` снимает исполнителя, `update_command_metadata` заменяет
словарь и стирает `metadata.executor` — команда молча шла бы на потоке роутера.

- *Решение.* Публичный хук `command_options(command_name) -> Mapping[str, Any] | None`, умолчание `{}`. Правка только в
  цикле `_auto_register_commands`; `set_config` / `cmd_set_config` не тронуты. Пустые опции — вызов байт в байт как
  раньше (`register_command(имя, метод)`, два позиционных) — для всех плагинов без хука и для `process_manager_module`
  ничего не меняется.
- *Белый список* `{"executor", "key_from", "targets", "metadata"}`; чужие ключи — одна строка ERROR и регистрация без них
  (опечатка не роняет конфигурацию).
- *Имя занято* — проверка `get_command_info` до регистрации (через `getattr`: у заглушек менеджера метода может не быть);
  одна строка ERROR, повтора нет — чужая команда не перехватывается.
- *Исполнитель не принят* — `result is False` (не `not result`: заглушка `testing` отвечает `None`). Если имя заняли между
  проверкой и вызовом — ERROR без повтора; иначе одна строка INFO и повтор с одним `metadata` (запасной путь: команда
  синхронная). WARNING об отказе уже пишет `CommandManager.register_command` — второго WARNING нет.
- *Отвергнуто.* Подмена `self.commands` или переопределение приватного `_auto_register_commands` в плагине — костыль;
  `update_command_metadata` после регистрации — стирает `executor`; регистрация с опциями для всех плагинов (пустые
  именованные аргументы) — меняет вызов у плагинов без хука и у двойников с узкой сигнатурой.
- *Следствия и риски.* Хук зовётся при `configure`; опции, зависящие от состояния, должны быть готовы до него. Двойники
  `testing.MockCommandManager` и `PluginTestBench` принимают и хранят именованные опции.
- *Дополнение F1c (2026-12-01, ADR-CMD-009).* `preempts` в белом списке опций; отказ регистрации, среди опций которой
  был `preempts`, — одна строка ERROR вместо INFO (защита СТОП пропала — тихо нельзя); без `preempts` — как прежде.

**Refs:** `plans/robot-protocol-v2/tasks/SPI.framework.md` (D7, правка framework), ADR-CMD-007, ADR-PM-055,
`process_module/tests/test_plugin_command_options.py`, `process_module/tests/test_plugin_command_options_acceptance.py`.

*Дописка 2026-12-08 (F1t, план `2026-11-30_device-signal-foundation`).* В белый список добавлен ключ
`expects_full_message`: без него хук молча (одной ERROR) отбрасывал его, и общая стоп-команда хаба
`device_safe_stop_all` не получала номер приёма `_preempt_accept` для `CommandManager.stopped_after`. Запасная
регистрация (исполнитель не принят) сохраняет `metadata` И `expects_full_message`: это свойства обработчика (его
подписи), а не исполнителя — без ключа обработчик получил бы `data` вместо сообщения. Обход в плагине отвергнут
(принцип «чинить framework вперёд»). Тесты: `test_expects_full_message_option_reaches_register_command`,
`test_executor_refused_fallback_keeps_metadata_and_expects_full_message`.


### ADR-PM-057 — Хук `ProcessModulePlugin.request_stop`: весть плагину о стопе до ожиданий `work` (2026-10-28, C-60)

Плагин узнавал о стопе процесса только в `shutdown` — записи `plugins` сегмента `work`, которая в фазе 2 идёт после
`workers` (ждёт и текущую операцию исполнителя: рабочие `KeyedExecutor` — SYSTEM-воркеры того же `WorkerManager`),
`executor_manager-scope` и `executors` (ADR-PM-055, порядок фазы 2). Первая весть плагину приходила через
`min(L_ост, W) + ε` после начала закрытия (`W` — срок `work`; воспроизведено: 1,016 с при `W` = 1,0). Плагин, который
должен сам начать остановку (стоп роботов у `DeviceHubPlugin`), начинал её на `W` позже.

- *Решение.* Необязательный хук `request_stop(ctx)`, умолчание пусто. `ProcessModule.initialize()` регистрирует запись
  `plugins-stop` (`_attr_call("_orchestrator", "request_stop")`, `kind="callable"`) сразу после `workers` — последней,
  значит первой в фазе 2 (LIFO). Новый порядок фазы 2 `work`: `plugins-stop` → `workers` → записи наследника →
  `executor_manager-scope` → `executors` → `plugins` → `hooks` (дополняет ADR-PM-055, где `workers` был первым).
  *Порядок уточнён ADR-PMM-040 / ADR-PM-059: между `plugins-stop` и `workers` закрываются записи `_own_work_late` (у PM — `children`); `plugins-stop` по-прежнему первым.*
  `PluginOrchestrator.request_stop()` обходит плагины в порядке, обратном загрузке (как `shutdown`); исключение
  плагина — одна строка ERROR, хук соседа идёт; наружу не выходит. Процесс без плагинов (`_orchestrator is None`) и
  двойник оркестратора без метода — запись пропускается (`_attr_call`), цена ноль.
- *Контракт хука* (docstring `plugins/base.py`). Хук ЗАПУСКАЕТ остановку и возвращается, ждать — в `shutdown`. Зовётся на
  потоке закрытия, до ожидания воркеров и исполнителей и до `shutdown`; параллельно ещё идут `process()`/`produce()` и
  операции исполнителя — потокобезопасность на плагине. Идемпотентен (может быть вызван повторно). Блокировка ест срок
  `work`: хук дольше срока оставляет `workers` выжившими (`survivors == [proc/<имя>/work/workers]`, ребёнок под раннером
  выходит с кодом 76) — принятое следствие, фреймворк хук не ограничивает. Приём исполнителей к моменту хука уже закрыт
  фазой 1: подача операции из хука получает `system_stopping` синхронно. `stop_event` воркерам процесса идёт ПОСЛЕ
  хука: хук не должен ждать то, что воркер отпускает по `stop_event` (замок, очередь, `join` воркера) — такое ожидание
  без таймаута не кончается: хук сроком `work` не прерывается, воркеры остаются без `stop_event` до окна PM. Best effort: только кооперативное закрытие
  (`process.stop`, системный стоп); не зовётся при убийстве процесса и при сбое сборки до шага 6а `initialize()`.
- *Фильтр состояний* (`_do_request_stop`): хук только в `READY`/`RUNNING`/`PAUSED`. `IDLE` (брошенный `configure`) —
  `start` не звали, команды не зарегистрированы, запускать остановку нечему (воркеры, созданные в `configure` до
  броска, не исключены — их гасит `workers`); `_do_shutdown` зовёт и `IDLE`, чтобы освободить захваченное до
  броска — хук этим не занимается. `STOPPED` — уже закрыт. Плагин с упавшим `start` остаётся `READY` и хук получает.
  Флага «уже звали» нет: один вызов на закрытие даёт запись области (второй `close()` корня возвращает отчёт первого);
  прямой повторный вызов оркестратора повторяет хук.
- *Не тронуто.* `lifetime.py`, `KeyedExecutor`, `ExecutorManager`, `WorkerManager`, `PluginOrchestrator.shutdown`,
  `_do_shutdown`, порядок `hooks/plugins/executors`, `PLUGIN_API_VERSION` (хук аддитивный).
- *Отвергнуто.* Ф2 — `plugins` после `workers` (`shutdown` плагина под живыми `process()`/операциями; меняет всех и
  `GOLDEN_ORDER`). Ф3 — запись `Stoppable` в фазе 1 (`stop()` = `cancel()`): фаза 1 не блокирует, ждущему плагину нужен
  свой поток; выигрыша нет — раннер зовёт `close_root()` сразу после `stop()`. Ф4 — порядок фаз в `lifetime.py` или
  ожидание в `KeyedExecutor` после `plugins`: вне границы полосы и не чинит (`workers` ждёт первым). Ф5 — перенести
  `executors` после `plugins`: та же причина.
- *Следствия и риски.* Поведение плагинов без хука не меняется (умолчание пусто). Зависший навсегда хук не даёт
  `workers` даже `stop_event` (вызываемое сроком не прерывается) — защищает только контракт (решение ревью r1: срок
  хуку фреймворк не ставит); под PM ребёнка добивает
  `terminate` по окну. Перенос стопа роботов `DeviceHubPlugin` в хук — C-60.b (полоса Р2): хук должен запускать стоп,
  а не ждать `request_stop_all` до срока.

**Refs:** `plans/lifecycle-stop-ownership/tasks/C-60.md`, `C-60_design_notes.md`, ADR-PM-055, ADR-PM-054,
`process_module/tests/test_plugin_stop_request_acceptance.py`, `process_module/tests/test_plugin_stop_request_hazards.py`.

### ADR-PM-058 — Заявки владельцев деградации (2026-11-02, C-66)

На одной ячейке `_status`/`_degraded_reason` лежали разные владельцы, флаг `_breaker_owns_degraded` их не различал.
Замер на настоящих `HealthState`/`HealthReporter` (`dcf7bc22c`): закрытие breaker стирало `degraded` плагина (`ok`, `None`);
`failed` понижался открытием breaker и затем становился `ok`; `ok` плагина при открытом breaker давал статус `ok` рядом с
`breaker: open`; `ok` плагина B снимал деградацию плагина A. Отсюда же обход C-55b в `ml_inference` (тик ставил причину заново).

- *Решение.* `HealthState._claims: dict[str, tuple[HealthStatus, str | None]]`, порядок вставки = порядок постановки;
  `set_status/degraded/failed/ok` получают `*, owner: str = ""`. `ok` снимает только заявку этого владельца. Статус не-`ok`
  заменяет заявку владельца целиком и делает её самой поздней; повтор тех же `(status, reason)` позицию не меняет (две заявки
  на тике иначе чередуют причину и шумят журналом и публикацией). Эффективный статус: самая поздняя `failed`, иначе самая
  поздняя `degraded`, иначе `ok`; причина — из выбранной заявки, при `ok` — текст вызова. Выбор «самая поздняя»: оператор видит
  самый свежий факт, как и раньше при открытии breaker. `failed` breaker'ом не понижается. Breaker — владелец `__breaker__`:
  открытие ставит его заявку, закрытие снимает. `HealthReporter` передаёт `owner=source`, сигнатура `IHealthReporter` прежняя.
  Наружу уходит прежняя одна строка `degraded_reason`. Журнал, dirty и `updated_at` — только при изменении эффективного
  значения. Обход C-55b (`Services/ml_inference/plugin/plugin.py`, `_publish_state`) снят этим же коммитом.
- *Не тронуто.* Счёт `errors`, `last_error`, плоскость ошибок и голос в `report_error`; `record_success`, `_mark_dirty`;
  `snapshot`, `take_dirty`, `mark_dirty`, `publish_health`; `HealthField`, `HEALTH_FIELDS`, `schema.py`; `log_only`;
  `CircuitBreaker`; `SourceProducer`; `builtin_commands.py`; `plugins/base.py`.
- *Отвергнуто.* Второй флаг владения: не покрывает двух плагинов и `failed` под breaker. Список причин в схеме (`degraded_reasons`):
  потребителя нет, контракт полей меняется; при появлении потребителя решает план 14а.
- *Следствия и риски.* `ctx.health.ok()` больше не значит «у процесса всё хорошо». При открытом breaker причина плагина,
  поставленная раньше открытия, наверх не выходит: оператор видит `breaker open…` до закрытия. Повторное открытие из `half_open`
  с той же причиной заявку не двигает: более поздняя причина плагина остаётся на виду. Заявка владельца заменяется целиком.
  H4 монитора теперь видит `failed` и там, где раньше его скрывал breaker (за флагом `FW_HEALTH_RESTART`, по умолчанию выключен).
  Гонка: `record_success` между возвратом `record_failure` и `set_status` оставляет заявку breaker при закрытом breaker. При
  старом флаге такой статус снимал любой `ok()`; заявку breaker чужой `ok()` не снимает, поэтому в редакции `a701678d4` она
  залипала навсегда. Теперь холостой `poll()` при `closed` снимает заявку, если она есть: лечит следующий такт heartbeat, заявки
  других владельцев остаются. Холостой `poll()` без заявки breaker не пишет журнал, dirty и `updated_at` и не стирает текст
  `ok("текст")`. Процесс без `_state_proxy` `poll()` не зовёт (`_publish_health_to_tree` выходит раньше): там заявка остаётся,
  но и публиковать снимок некуда. Проверка «breaker закрыт» и снятие заявки идут в `_clear_breaker_degraded` под одним `_lock`,
  на всех трёх вызовах: холостой `poll()`, `record_success`, переход в `closed` в `poll()`. Трип другого потока в щели настоящую
  заявку не снимает: его `set_status` ждёт замок и ставит заявку после снятия. В редакции `b1da4f95e` проверка шла без замка,
  выход `('ok', None, 'open')` держался весь шторм ошибок: каждый `record_failure` сдвигает `_last_fail_ts`, `poll()` до
  `half_open` не доходит. Вложения замков нет: `CircuitBreaker.state` читается без замка breaker, как в `_snapshot_locked`, а
  `record_failure` в `report_error` идёт вне `_lock`. Остаётся одна щель: `record_failure` вернул OPEN, `record_success` прошёл
  до `set_status`; заявка залипает до следующего такта `poll()`.
  `_BREAKER_OWNER` остаётся строкой: имя `__breaker__` зарезервировано, уникальность не проверяется.
  `health.report status=ok` снимает только заявку анонимного владельца, чужие заявки не трогает. Утечка: плагин, ушедший без `ok`, оставляет заявку до конца процесса; выгрузка
  плагина из живого процесса не проверялась. Принятый предел: «владелец = имя экземпляра, уникальность не проверяется; плагин, тронувший ctx.health до boot, получит владельца ''»
  (сейчас таких плагинов нет; `plugins/base.py:257` не меняем).

**Refs:** `plans/lifecycle-stop-ownership/tasks/C-66.md`, `plans/lifecycle-stop-ownership/reports/C-66.stage0.md`, ADR-PM-011,
`process_module/tests/test_health_claims_acceptance.py`, `process_module/tests/test_health_claims_hazards.py`.

### ADR-PM-059 — Крюк `ProcessModule._own_work_late(work)`: поздние записи наследника закрываются раньше воркеров (2026-11-06, Task 1.1a gui-graceful-close)

Записи `_own_work` регистрируются ДО `workers` и потому закрываются ПОСЛЕ них (LIFO фазы 2). Наследнику, которому нужно
обратное — работа, под которую воркеры (у PM — `message_processor`) должны ещё жить, — места в корне не было. Решение и
мотив для PM — ADR-PMM-040 (`process_manager_module/DECISIONS.md`); здесь контракт крюка для наследников.

- *Контракт.* Защищённый `_own_work_late(work)`, база пустая. Зовётся в шаге 6a `initialize()` ПОСЛЕ
  `work.own(_WorkersStop(self), name="workers")` и ДО записи `plugins-stop`. Закрытие `work`: `plugins-stop` → записи
  `_own_work_late` (в обратном порядке регистрации) → `workers` → записи `_own_work` → `executor_manager-scope` →
  `executors` → `plugins` → `hooks`. Фаза 1 (`request_stop` записей) идёт по порядку регистрации и не меняется.
- *Для наследника.* Переопределять с `super()._own_work_late(work)` первой строкой. Кладите сюда только то, что обязано
  закрыться при живых воркерах и `message_processor`; остальное — в `_own_work`. `plugins-stop` (ADR-PM-057) остаётся
  первым в закрытии: поздние записи его не обгоняют. Запись ест срок сегмента `work`, как любая другая: у записей
  `workers` и ниже собственной доли бюджета нет (ADR-PMM-040, «Известное ограничение»).
- *Порядок прежних ADR.* ADR-PM-055 (п. «Место в `work`») и ADR-PM-057 описывают порядок фазы 2 процесса БЕЗ поздних
  записей; он остаётся верным для процесса без переопределения — страж
  `tests/test_process_root_acceptance.py::test_root_close_order_golden`. Единственный наследник с переопределением —
  `ProcessManagerProcess`.
- *Отвергнуто.* Вызов крюка после `plugins-stop`: плагины узнавали бы о стопе позже (ADR-PM-057, C-60). Переупорядочить
  `_own_work` целиком: меняет порядок всех процессов и `GOLDEN_ORDER`.

**Reversible:** yes (убрать крюк и его вызов; пустая база безвредна).
**Refs:** ADR-PMM-040, ADR-PM-054, ADR-PM-055, ADR-PM-057, `plans/2026-10-20_gui-graceful-close/plan.md`,
`process_module/core/process_module.py` (`_own_work_late`).

### ADR-PM-060 — heartbeat грузится при импорте `core.process_module`; `ProcessHeartbeat` в пакете `heartbeat` отдаётся лениво (2026-11-16, C-92)

Ребёнок-процесс импортировал `heartbeat.process_heartbeat` (а с ним `cpu_clock`) лениво: из `run()` и из потока
`message_processor` (через `from ...heartbeat import telemetry`, который тянул `heartbeat/__init__` и тот —
`process_heartbeat`). Два потока заходили в цепочку импорта одновременно и брали блокировки модулей в разном порядке:
`_DeadlockError` на `heartbeat.cpu_clock`. Решение из двух частей.

- *П1.* `from ..heartbeat.process_heartbeat import ProcessHeartbeat` — в шапке `core/process_module.py`; ленивый импорт
  в `run()` удалён. Цепочка грузится при импорте класса процесса, до запуска потоков ребёнка.
- *П3.* `heartbeat/__init__.py` больше не импортирует `process_heartbeat` при загрузке: `ProcessHeartbeat` отдаётся через
  PEP 562 `__getattr__` (для прочих имён — `AttributeError`, его ловит `hasattr` в `_handle_fromlist` при
  `from ...heartbeat import telemetry`). `__all__` прежний; для анализаторов — импорт под `TYPE_CHECKING`. Поток,
  импортирующий подмодуль пакета, цепочку `process_heartbeat` больше не запускает.
- *Побочный эффект.* `declare_metric("shm" | "cpu" | "plugin_ms")` из `process_heartbeat.py` теперь исполняется при
  импорте `core.process_module`, а не при первом `run()`; в том числе при голом `import multiprocess_framework`
  (`multiprocess_framework/__init__.py:90` лениво берёт `ProcessModule`), то есть и в GUI-процессе. Каталог метрик пополняется
  раньше, не иначе: повторное `declare_metric` с тем же именем — no-op.
- *Отвергнуто.* Правка `builtin_commands.py` (обход в вызывающем коде, а не причина) и блокировка импорта в `run()`
  (лечит один из двух входов).

**Reversible:** yes (вернуть прямой импорт в `heartbeat/__init__.py` и ленивый в `run()`).
**Refs:** `plans/framework-heartbeat-import-race/plan.md`, `process_module/core/process_module.py`,
`process_module/heartbeat/__init__.py`, `tests/test_heartbeat_import_race.py`.

### ADR-PM-061 — политика готовности узла: `readiness: {hold_s, severity}` в конфиге плагина, применяется в `_plugin_reasons` (2026-11-16, Task 2.9)

Решение владельца: дребезга по умолчанию нет; рецепт задаёт узлу удержание потери и степень СОБСТВЕННЫХ причин плагина.
Прежний контракт `plugins/base.py` («дребезг — обязанность плагина») снят: плагин отчитывается фактом.

- *Место.* Одна точка после хука, у источника: `PluginOrchestrator._plugin_reasons`, сразу после приведения формы
  (`_canonical_items`). Причины фреймворка («readiness() упал», «неверная форма», «плагин не поднят», «pause()/resume()
  упал», REQUIRES) политику НЕ проходят: они строятся мимо вызова или возвращаются до него. `ready` ребёнка, подпись push
  (ADR-PMM-048), `evaluate` в PM и пульт видят одну степень, PM и GUI не правятся. Логика — чистые функции
  `health/readiness_policy.py` (`parse_policy`, `apply_policy`, часы снаружи); оркестратор хранит разобранную политику и
  память узла по `id(plugin)` (`_readiness_policies`, `_readiness_memory`), `boot()` их обнуляет.
- *Ключ.* `readiness: {hold_s: <число, сек>, severity: {<из>: <в>}}`; умолчание (`hold_s: 0.0`, `severity: {}`, нет
  ключа) поведение не меняет. `severity` переназначает степень причин (текст и порядок не меняются), потом применяется
  удержание: переназначенная в блокирующую причина удерживается так же, как своя. Пары нормализуются литералами шкалы
  (`health/schema.py`): подкласс `str` из рецепта границу процесса не пересекает. Ключ `severity` действует на ВСЕ
  причины своей степени у узла: на узле с ≥ 2 причинами `out_of_spec` форма `severity: {out_of_spec: ...}` негодна —
  нужен `code` у причины (после 1.0); страховка боевого узла — пин-тест Task 2.9b.
- *Удержание.* Узел «был чист», если в точках наблюдения его собственные причины без блокирующих непрерывно не меньше
  `hold_s` (от первого чистого вызова до текущего) и соседние вызовы отстоят не больше `OBSERVATION_GAP_MAX_S`. Потеря
  у такого узла показывается как `out_of_spec` до `hold_s` от первой потери (окно), затем своей степенью. Возврат в
  чистое внутри окна закрывает его; следующая потеря удерживается, только если узел снова был чист `hold_s`. Узел, ни
  разу не бывший чистым (boot), не удерживается: гейт START на boot не слабеет. Если окно истекло, а потеря длится —
  история чистоты обнуляется (иначе то же `clean_since` взводило бы окно снова).
- *Разрыв наблюдения.* `OBSERVATION_GAP_MAX_S = 2.5` с. Реальный период снимка = 0,5 с (`_READINESS_SNAPSHOT_PERIOD_SEC`)
  + время ВСЕХ `readiness()` процесса подряд + ожидание `_send_lock` в `push_if_changed` (тот же замок держит регулярный
  heartbeat на время отправки в очередь PM); запас 2,0 с на эти ожидания — расчёт, не замер на стенде. Разрыв больше
  (поток снимка завис, плагин был вне `RUNNING/PAUSED`) — память `NEVER_CLEAN`: «чист» между наблюдениями не выводится.
  Если период снимка вырастет за 2,5 с, удержание перестанет работать — отказ в безопасную сторону, но тихий (ни лога,
  ни счётчика сброса по разрыву): ключ с `hold_s` ничего не делает, видно только лишний `fault`.
  `tests/test_readiness_policy_hazards.py::test_gap_limit_covers_snapshot_period` держит `>= 3` тактов, граница ровно
  2,5 с закреплена `test_gap_exactly_at_limit_is_still_observation`. Упавший хук и неверная форма сбрасывают память в
  `NEVER_CLEAN`; негодная политика память не читает (кэш политики живёт до `boot()`).
- *Fail-closed.* Негодный ключ (не словарь, неизвестный ключ, `hold_s` не число / вне `[0, HOLD_MAX_S]` / нечисловой,
  `severity` вне шкалы) — политика не применяется, причины узла остаются как есть, первой добавляется `failure`
  «политика readiness в рецепте негодна» с `source: "config"` (монитор PM значение `source` не ограничивает). Лог — одна
  ERROR на плагин с названием нарушенного правила (без значения `raw`), при первом разборе, не на каждом снимке.
- *Разбор один раз.* Политика разбирается при первом снимке плагина и кэшируется по `id(plugin)` до `boot()`; смена
  ключа `readiness` без `boot()` не действует (рецепт применяется перезапуском процесса). Разбор ленивый — при первом
  УСПЕШНОМ хуке `readiness()` (упавший хук и неверная форма возвращаются раньше): ошибка конфига политики видна только
  после него.
- *Ремап в неблокирующую степень.* `severity: {failure: maintenance}` (или `check_function` -> `out_of_spec` и т.п.)
  делает собственную `failure` плагина неблокирующей: `ready` станет истинным. Это осознанно (рецепт — решение владельца
  узла); защиты от такого ремапа в коде нет, боевой рецепт держит пин-тест Task 2.9b.
- *`HOLD_MAX_S = 10.0`.* Потолок разумности: ограничивает время маскировки потери (`hold_s` + ≈1,2 с до `fault`) и ловит
  опечатку вида `hold_s: 100`; к допуску PM (`_admission_stale_s()`, `process_manager_process.py`) не привязан.
- *Связь с 3.3 (ADR-PMM-048).* Удержанная причина — `out_of_spec`. С поправки 2026-11-29 (Task 2.15f) подпись push
  берёт причины всех степеней, поэтому вход в удержание и выход из него тоже отправляются внеочередным heartbeat. По
  истечении окна причина становится блокирующей, подпись снова меняется, push доставит её за ≈1,2 с. Время до `fault` =
  `hold_s` + ≈1,2 с. В окне START разрешён (причина не блокирующая).
- *Остаточные риски.* (a) Мигание, у которого чистая фаза не короче `hold_s`, а потеря видна меньше `hold_s`, не видно
  никогда: доля потери до ≈50 % (чистая фаза ≈ `hold_s`, потеря -> `hold_s`). (b) Окно держит узел, а не причину: новая
  другая причина в открытом окне спрятана до конца окна (≤ `hold_s`). (c) В окне START разрешён, и система в `running`
  работает с потерянным узлом до `hold_s`. (d) Разрыв наблюдения ≤ 2,5 с считается наблюдением. (e) Текст удержанной
  причины не помечен «удерживается». (f) Память пишет один поток (`readiness_snapshot`); Task 3.4 (`readiness.refresh`)
  добавит второго писателя — тогда замок или вызов только из потока снимка.
- *Отвергнуто.* Порог в PM: маскирует смерть процесса (вердикт cto К4), PM не знает плагинов. Дребезг в каждом плагине:
  три копии (принцип 4). Политика по причине (`code`) и раздельные политики «блок START» / «`fault` в `running`» — после
  1.0 / в Task 2.0. Ключ в боевом рецепте, golden и стенд — Task 2.9b.

**Reversible:** yes (убрать вызов в `_plugin_reasons`, поля оркестратора и файл `health/readiness_policy.py`; ключ
`readiness` в конфиге плагина схема принимает как лишний — `extra="allow"`).
**Refs:** ADR-PMM-048, `plans/2026-10-27_system-run-state/tasks/2.9.md`, `health/readiness_policy.py`,
`generic/plugin_orchestrator.py` (`_plugin_reasons`, `_readiness_policy_of`).

### ADR-PM-062 — Ключ плагина `run_locked_commands`: команды плагина отказаны, пока система в `running` (2026-11-17, Task 2.7d system-run-state)

**Статус:** принято. **Слой:** framework (`process_module/plugins/base.py`).

- *Место ключа — `config` плагина, не узел.* Пример:
  `plugins: [{plugin_name: camera_device, config: {run_locked_commands: [release_device]}}]`; плоская форма в элементе
  `plugins` — тот же ключ (`_extract_plugin_config` сводит обе к `ctx.config`). Ключ на уровне узла (рядом с `plugins:`)
  в `ctx.config` не попадает и **молча игнорируется** (ни ERROR, ни WARNING).
- *Чтение.* `_run_locked_names(ctx)` — один раз в `_auto_register_commands`, до регистрации команд; смена ключа без
  пересборки узла не действует. Нет ключа -> запрета нет (умолчание «открыто»). Не список/кортеж строк -> одна строка
  ERROR `Plugin '<имя>': run_locked_commands негоден (нужен список имён команд) — запрета нет`, запрета нет. Имена вне
  `self.commands` -> одна строка ERROR `Plugin '<имя>': run_locked_commands — нет таких команд [...]` (не больше 5
  имён по алфавиту, каждое до 40 символов, хвост ` (+N)`); остальные имена берутся. Допустимы только имена из
  `commands` процесса плагина; `set_config` регистрирует база плагина вне `commands`, он вне объёма — имя в списке даёт
  «нет таких команд», негодный ключ = узел не готов (см. следующий пункт).
- *Негодный ключ закрывает (M1 сквозного обзора).* Обе ERROR-ситуации выше ставят публичный атрибут плагина
  `run_locked_invalid = True` (один разбор ключа — в базе плагина; ключа нет или он годен -> `False`). Оркестратор в
  `_plugin_reasons` добавляет причину `failure` с `source: "config"` «`<плагин>: неверный run_locked_commands`» общим
  помощником `_config_invalid` (тот же, что у негодной политики `readiness`, ADR-PM-061): узел не готов, START отказан
  `not_ready`, пока ключ не исправлен. ERROR в журнале остаётся. Правило для всех ключей: ключи безопасности
  (`readiness`, `run_locked_commands`) при негодном значении закрывают; ключи подстройки (`run_*`, `conn_stale_s`) —
  WARNING и умолчание.
- *Обёртка.* Имя из списка регистрируется `_run_guarded(ctx, method)` (`functools.wraps`, тот же вызов
  `register_command` / `_register_command_with_options`, опции хука `command_options` сохраняются). Флаг
  `getattr(ctx.services, "_run_active", None)` (ADR-PMM-051) читается **в момент вызова** — для команды с исполнителем
  на его потоке. Взведён -> ответ `{"status": "error", "error": "running", "message": "сначала ОСТАНОВИТЬ"}`, метод не
  вызывается. Атрибута нет -> команда исполняется. Команды вне списка регистрируются как раньше. Флаг верен при
  любом пути начала системного стопа: у PM у каждого источника флага одна точка записи (ADR-PMM-051 п.2).
- *Форма отказа по путям.* GUI `request_command` и `backend_ctl`: конверт `reply_to_request`
  `{"success": False, "result": {"status": "error", "error": "running", ...}}` (`_result_is_success`: `status == "error"`).
  Relay (кнопка GUI, fire-and-forget): PM отвечает GUI `{"success": True, "target_process": ...}` до исполнения; отказ
  виден только WARNING `Command '<имя>' failed: running` в журнале ребёнка.
- *Не закрыто.* Правки регистров (`register_update`, `set_config`) запрет по имени команды не закрывает — нужен признак
  на `FieldMeta` (отдельная задача). Проверка ключа до запуска (валидатор рецепта) — вне объёма.
- *Отвергнуто.* Ключ на уровне узла: не доходит до плагина, политика команд — у владельца команд. Объявление по
  умолчанию в классе плагина — после 1.0. Обёртка на каждую команду: лишняя проверка на пути всех команд.

**Reversible:** yes (убрать `_run_locked_names`/`_run_guarded` из `_auto_register_commands`; без ключа поведение прежнее).
**Refs:** `plans/2026-10-27_system-run-state/tasks/2.7d.md` (Ф6, Ф9, DESIGN п.3, 4, 6), ADR-PMM-051,
`tests/test_run_locked_commands.py`.


### ADR-PM-063 — `state.fps` и `state.latency_ms` процесса: пара самой медленной стадии, `None` вместо нуля, без округления (2026-11-21, Task 0.8, `observability-signal-contracts`)

**Статус:** принято. **Слой:** framework (`process_module/heartbeat/telemetry.py`, `generic/cycle_metrics.py`). Заменяет решение «`fps` = `max(effective_hz)` по running-воркерам» (Р3.5-13, ADR-PM-038, раздел «Две величины — два имени»; там помечено устаревшим). Дополнено решением владельца 2026-11-21 об исключении остановленных воркеров.

**Контекст.** Ревизия наблюдаемости (M-1, M-2) показала: после паузы стадии `state.fps` оставался прежним (замер лида: 81.24 до и после паузы 2.0 с), а при воркерах (30 Гц, 2 мс) и (5 Гц, 180 мс) процесс публиковал `fps` 30.0 и `latency_ms` 180.0 — числа от разных воркеров, из которых нельзя сказать, какая стадия медленная. Остановленная стадия выглядела живой: ложный «здоровый» ответ, класс I2 «свежесть» плана.

**Альтернативы.**

**A. Оставить `max(effective_hz)` по воркерам и `max(cycle_duration_ms)`.**
- За: ничего не меняется для читателей; быстрый воркер не маскируется медленным соседом.
- Против: `fps` показывает самую быструю стадию, поэтому застрявшая или медленная не видна вовсе; пара из двух разных воркеров не описывает ни одну стадию.

**B. `fps` и `latency_ms` — пара ОДНОГО воркера с наименьшей числовой `effective_hz` среди отработавших (выбрано).**
- За: число отвечает на вопрос «с какой скоростью идёт самая медленная стадия» и согласовано с задержкой той же стадии; падение любой стадии видно в `fps` процесса; `effective_hz` воркера сам учитывает возраст последнего цикла (`min(измеренная, 1/возраст)`), поэтому зависшая стадия снижает `fps`, а не держит прежнее значение.
- Против: смысл публичного числа поменялся — читатели, считавшие «ведущий темп» как `max`, получают другое число (см. «Последствия»); медленная, но задуманная стадия (редкий триггер) тянет `fps` процесса вниз.

**C. Не публиковать пару при недостатке данных / публиковать `0`.**
- Не публиковать: `merge` не трогает отсутствующий ключ, под свежей меткой остаётся старое число. Публиковать `0`: ноль — значение («стадия делает 0 циклов/с»), а не «данных нет»; контракт I2 разделяет их. Отвергнуто в пользу явного `None`.

**D. Не исключать остановленные воркеры.**
- Отвергнуто владельцем: `worker.stop` оставляет воркера в реестре, его `1/возраст` падает к нулю, и `fps` процесса вечно показывал бы ложную тревогу после штатной остановки оператором.

**Решение.** Выбрана B с четырьмя уточнениями.

1. **Пара одного воркера.** `fps` — `effective_hz` воркера пары, `latency_ms` — его `cycle_duration_ms` (ноль включая). Воркер «отработал», если в снимке есть числовой `last_cycle_age_s`; NaN и inf в пару не входят.
2. **Листья `None`, когда данных нет.** Воркеры есть, а пары нет (никто не работал, нет числовой частоты, все отработавшие остановлены) → `fps` и `latency_ms` публикуются явным `None` (путь `None` по дереву проверен тестом: `StateProxy.merge` → `TreeStore` → read-model). Воркеров нет вовсе (`workers == {}`, в том числе упавший сбор) → ничего не публикуется: старое значение стареет через механизм свежести, а не затирается.
3. **Без округления** у `fps`, `latency_ms`, `effective_hz`: при `round(x, 1)` стадия медленнее ~1 цикла за 20 с публиковалась бы как `0.0`. Per-worker `cycle_duration_ms`, `queue_wait_ms`, `transport_ms` округляются как раньше.
4. **Исключаются `stopped` и `completed`** (`_DELIBERATELY_FINAL_STATUSES`, решение владельца 2026-11-21). Остаются `error`, `stopping` и зависший `running`: они обязаны тянуть пару вниз. Статус и листья остановленного воркера публикуются как были.

`last_cycle_age_s` публикуется только вместе с разрешённым `effective_hz` (одно условие `hz_ok`): у ключа нет правила троттла, он меняется каждый тик, при закрытом гейте он стоил бы дельту на воркера из ничего («ручка выключает — цена ноль»). При открытом гейте цена — до +1 дельты на воркера на тик (ревью: 2.6 → 5.0 дельт за тик на двух воркерах).

**Последствия.**
- Читатели `state.fps` как «ведущего темпа»: `backend_ctl/probes/g7_soak_probe.py:174-179` считает `max(effective_hz)` по воркерам сам и пропускает ложные значения — смысл расходится с `state.fps`, пока проба не переведена; `frontend_module/bridge/wire_monitor.py` по отчёту исполнителя 0.8 падает на `float(None)` (живого вызывающего нет; не перепроверено). Читатель обязан принимать `None` в `fps`, `latency_ms`, `effective_hz`.
- Тест, ожидавший `max`, переписан под пару (десять файлов `process_module/tests`, список — `docs/reviews/2026-11-21_task-0.8-developer.md`).
- Per-worker `cycle_duration_ms` остался с условием `> 0` и округлением, а `latency_ms` пары — нет: воркер с циклом 40 мкс не виден на уровне воркера, а у процесса `0.04`. Расхождение уровней принято, не устранено.
- Первый интервал воркера считается от создания рекордера: воркер, долго ждавший первый цикл, получает заниженную оценку до второго цикла.

**Известные риски / не проверено.** Пороги алертов, читающие `effective_hz` (`process_manager_module/core/alert_rules.py`), на семантику «`None` / малое число вместо `0`» не разбирались. Частота на живых воркерах под нагрузкой на стенде не мерилась (тесты — на подменённых часах). Порядок «зависший `running` остаётся, `stopped` исключён» держится на статусе из снимка воркера; воркер, застрявший в `stopping`, остаётся в паре без срока.

**Reversible:** да (вернуть `max` и фильтр `hz > 0` в `build_worker_telemetry`), но смысл числа для читателей снова поменяется.
**Refs:** `plans/2026-11-21_observability-signal-contracts/` (Task 0.8, `reports/phase0.opus-advice.md` п.5), `process_module/tests/test_cycle_metrics_truth.py`, ADR-PM-038 (прежнее решение).

### ADR-PM-064 — `LatestMailbox`: ящик «последний элемент на ключ» в `process_module/generic` (2026-11-24, Task T1, `gui-frame-path`)

**Статус:** принято. **Слой:** framework (`process_module/generic/latest_mailbox.py`, экспорт из `generic/__init__.py`).

**Контекст.** Путь кадра до gui копит кадры в очереди: на медленном дисплее показывается не свежий кадр, а отставший на секунды, а память растёт с частотой входа. Нужен приёмник, который по построению держит не больше одного ожидающего элемента на ключ (ключ = sender), без Qt и без IPC. Разбор и задачи — `plans/2026-11-24_gui-frame-path/` (вердикт cto и два приложения, `docs/reviews/2026-11-24_gui-frame-path-cto-*.md`).

**Решение.** Класс `LatestMailbox(max_keys=64, clock=time.perf_counter)`: один `threading.Lock`, словарь «ключ -> (элемент, nbytes, время put)». API: `put(key, item, nbytes=0) -> bool`, `take(key) -> (item, age_s) | None`, `pending_keys() -> list[str]`, `clear()`, `stats()` ровно из 7 ключей `put, taken, superseded, rejected, pending, bytes_held, max_bytes_held`. Инвариант `put == taken + superseded + pending` держится при любом чередовании вызовов, в том числе в снимке `stats()` из другого потока.

**Почему «последний на ключ».**
- Память = число ключей x 1 элемент при любой частоте входа (тест: 4 ключа x 2500 `put` по 4665600 байт держат 18662400 байт, а не 10000 кадров).
- Ключи независимы: частый ключ не вытесняет редкий (общий FIFO с потолком вытеснял бы чужой кадр).
- Возраст `age_s` считается от последнего `put` возвращённого элемента; часы по умолчанию `time.perf_counter` (на `time.monotonic` под Windows шаг 15,6 мс, и малые возрасты округляются в 0).

**Почему не `DataReceiver._bound_lag`.** `_bound_lag` — потолок отставания в очереди процесса-узла: выбрасывает самые СТАРЫЕ кадровые коллекции при превышении общего числа, привязан к `DataReceiver`, коллекциям, `_shm_views` и бюджету кольца и работает в потоке приёмника. Ящику нужны другое вытеснение (по ключу, а не по общему числу), другой вызывающий (опрос из потока gui) и отсутствие зависимости от приёмника. `_bound_lag` не менялся: поведение процессов-узлов прежнее.

**Почему нейтральное место (`process_module/generic`, не `frontend_module/bridge`).** Тот же ящик нужен процессу буфера (T10), а не только gui. `frontend_module` уже зависит от `process_module` (`frontend_module/core/qt_gc_policy.py`), обратной зависимости нет; в `bridge` ящик пришлось бы тянуть в процесс без Qt. Модуль не импортирует Qt-пакеты (проверки: рантайм по `sys.modules` и `rg` по исходнику). Приложение 1 к вердикту cto переносит файл из `bridge` в `generic`; побеждает оно.

**Почему отказ новому ключу, а не вытеснение старого.** `max_keys` — предел на число ключей С ОЖИДАЮЩИМ элементом. Ключ = sender, число sender-ов ограничено рецептом, поэтому предел — защита от неожиданных ключей, а не рабочий режим. Отказ (`put` -> `False`, счётчик `rejected`, в `put` не входит) сохраняет предел памяти и не отнимает кадр у уже показываемого sender-а; вытеснение самого старого ключа отнимало бы его. Замена существующего ключа принимается и при заполненном пределе; `take` и `clear` освобождают слот.

**Уточнения реализации.**
1. Байты: при замене вычесть старые, добавить новые, `max_bytes_held` обновить ОДИН раз за `put` после обмена (иначе пик 23328000 вместо 18662400 в замере 4 x 4665600).
2. `pending_keys()` — снимок под замком, порядок первого `put` ключа; нужен, потому что кадр неизвестного sender-а в gui идёт в слот «main» (`recipe_displays.py`, `app.py`), и без перечислителя потребитель (`FramePump`, T2) не нашёл бы такой ключ.
3. `clear()` считает выброшенное в `superseded`, не обнуляет накопительные счётчики и `max_bytes_held`.
4. Исключения не бросаются, предусловия — в docstring (`Pre:`).

**Последствия.** Потребитель сам опрашивает ящик (`pending_keys()` + `take`): ящик ничего не доставляет. Ящик не копирует элемент и не владеет его памятью; если элемент держит ресурс (слот SHM-кольца), вытесненный заменой или `clear()` элемент теряет ссылку, и освобождение ресурса остаётся на вызывающем (в T1 этого нет, решают T2/T3).

**Известные риски / не проверено.** Потоковый тест краснеет на версии без замка только при `sys.setswitchinterval(1e-6)`; на стандартном интервале такая версия проходит. На живом стенде ящик не мерился; пока он не подключён ни к одному потребителю.

**Reversible:** да (класс новый, живых вызывающих нет до T2/T3).
**Refs:** `plans/2026-11-24_gui-frame-path/tasks/T1.md`, `process_module/tests/test_latest_mailbox.py`, `process_module/tests/test_latest_mailbox_hazards.py`.

---

### ADR-PM-065: Застой входа и обработки — судит сам процесс (Task 2.2e, 2026-11-26)

**Статус:** принято.

**Контекст.** Процесс жив, heartbeat идёт, а вход стоит: линия работает и молчит.
Воспроизведено: читатель data-очереди убит с замком `_rlock` — `qsize` растёт, `get` даёт `Empty`.
Счётчики писателя (`data_evicted.*`, `errors_delivery_failed`, `relayed_to_hub`) растут и на здоровой
нагрузке, поэтому по ним судить нельзя. У получателя пустой `receive` и нечитаемая SHM-ссылка не
двигают `cycles`. «Кадры ждали» = груз в очереди при стоящем счётчике: простой и триггер без
триггеров оставляют очередь пустой. Зависший исполнитель при `chain_max_lag_items > 0` приём не
останавливает, поэтому нужен второй сторож; маркер-коллекции не пишут `cycles`.

**Решение.**
- `generic/inbox_watch.py`: `InboxWatch` — груз есть, прогресс не растёт `inbox_stall_s` подряд ->
  одна причина `out_of_spec`. Два экземпляра: вход (data-очередь, `cycles` приёмника, `source: inbox`)
  и обработка (`chain_queue`, `PipelineExecutor.progress_count`, `source: pipeline`). Оба сработали —
  отдаётся только «обработка стоит».
- Носитель — поток снимка готовности (2 Гц): хук `ProcessModule._process_readiness_reasons`,
  `readiness_snapshot(extra_reasons=...)`; причины процесса идут первыми. Сбой или негодный элемент
  хука не роняет снимок: `[]` и одна ERROR на тип.
- Молчит: не `running` (`run_event` снят), статус `PAUSED`, готовность не объявлена, очередь пуста,
  глубина неизвестна.
- Ключ процесса `inbox_stall_s` (1–600 с; нет или `0` — выключено; негодный — выключено с WARNING),
  в рецепте `extras.inbox_stall_s`. Умолчание framework — выключено.

**Отвергнуто.** Суд писателя (счётчики неоднозначны). Суд PM по телеметрии (гейты телеметрии).
Плагин в цепочке (видит item только после приёма). Fail-closed (`failure` блокирует START, а линия
должна работать). Режим тишины без `depth > 0` (ложные срабатывания в простое и без триггеров).

**Не покрыто.** Груз, не дошедший до очереди получателя: очередь пуста — сторож молчит.

**Reversible:** да (ключ выключен по умолчанию).
**Refs:** `plans/2026-10-27_system-run-state/plan.md`, `tests/test_inbox_watch_contract.py`,
`tests/test_inbox_watch_hazards.py`.

---

### ADR-PM-066 — Системное поле конверта `paused_by`: item прошёл приостановленный плагин (2026-11-27, Task 2.11 system-run-state)

**Статус:** принято.

**Контекст.** Пауза run-state режет поток bypass-ом (`PluginRunner.call_process`): item идёт дальше без обработки и на вид не отличается от обработанного. Получатель, показывающий только обработанное, отличал его по `capture_ts` относительно входа в `running`; на стенде кадр, снятый уже после входа, проходил ещё спящий плагин и показывался сырым (`capture_ts - mark` = +0,01…+0,03 с).

**Решение.**
1. Поле `paused_by: str` — имя первого плагина, который был в `PAUSED` и пропустил item без обработки. Ставится `setdefault` каждому dict-item, кроме маркера разрыва; `outputs is items` сохраняется.
2. Решает только `state == PAUSED`: `enabled=False` в `RUNNING` — выбор оператора, метки нет.
3. Перенос — `_carry_paused_by`, отдельно от `_carry_system_fields`: при не 1:1 донор — ПЕРВЫЙ ПОМЕЧЕННЫЙ вход, а не `inputs[0]`, иначе метка второй ветки fan-in теряется. При 1:1 донор позиционный. Метка — только непустая строка.
4. Метка липкая: работающий плагин её не снимает. Свой ключ в новом выходе плагина не перетирается.

**Отвергнуто.** Порог по времени у получателя (не ловит кадр, снятый после входа в `running`); добавить поле в `_CARRIED_SYSTEM_FIELDS` (теряет метку второго входа).

**Последствия.** Поле пересекает границу процессов в `msg["data"]` и попадает в наблюдение и io-debug. Плагин, оставшийся в `PAUSED` при `running`, помечает всё, что через него идёт. `setdefault` меняет входной dict на месте: плагин, хранящий ссылку на item и выпускающий его повторно, выпустит его с меткой. Перенос пишет метку и в выходной объект: плагин, держащий свой выходной dict и выпускающий его повторно, сохранит её навсегда.

**Не покрыто.** Bypass circuit breaker (`PipelineExecutor`) метку не ставит; путь выпуска item мимо `process()` переноса не имеет. При исключении плагина (`PluginOperationStep`) входные items идут дальше с `inspection_status="not_inspected"`: этот путь метку не добавляет; уже стоящая сохраняется.

**Refs:** `plans/2026-10-27_system-run-state/plan.md`, `process_module/tests/test_paused_by_blind.py`, `process_module/tests/test_paused_by_hazards.py`.

---

### ADR-PM-068 — Каждая операция журнала доступна командой роутера; изменяющие оставляют след в `audit` (2026-11-28, Task 1.3a journal-unified-service)
*Номер 067 до слияния `main` (`090cd31bf`); 067 занят решением run-state, этот стал 068.*

**Статус:** принято.

**Контекст.** Из команд журнала была только `journal.read` (1.3). Каталог, дожим очередей, уборку и пробную запись
вызвать снаружи процесса было нечем.

**Решение.**
1. Встроенные команды `journal.journals`, `journal.flush`, `journal.purge`, `journal.record` рядом с `journal.read`.
   Сток читается структурно (`getattr`), импорта реализации во фреймворке нет. Формы и отказы — README,
   «Команды `journal.*`».
2. Все ответы `journal.*`, включая отказы, несут `process`, `boot`, `config_rev`: свод по процессам должен знать, кто
   и с каким конфигом отвечал.
3. `journal.purge` без непустого имени — `bad_params`. `validated_params` пропускает опечатку в ключе и `null`, и `{}`
   стало бы уборкой всех журналов.
4. Действие аудита `journal` не схлопывается: второй `purge` обязан оставить след. Прочие действия схлопываются
   как раньше (ADR-PM-025).
5. `journal.journals` получает `NoParams` и не входит в `OBSERVABILITY_TYPED_COMMANDS`: параметров для проверки типов
   у неё нет. `flush.timeout` объявлен `StrictFloat`, чтобы строка `"2"` не приводилась к числу.

**Отвергнуто.** Своя команда настройки (второй канал рядом с `config.reload`); операции «хвост» (это `journal.read` с
`after`) и «пробная запись» отдельной командой помимо `journal.record`.

**Последствия.** Строгий режим (`FW_CONTRACTS_STRICT=1`) молча отбрасывает негодные аргументы built-in команд, в том
числе этих. Явный `null` в `journal.read` судит журнал (`limit: null` → `bad_query`), в остальных командах это
`bad_params`: клиенту незаполненное поле не слать. Повторные `purge` / `record` занимают места в кольце аудита.

**Reversible:** да.
**Refs:** `plans/2026-11-27_journal-unified-service/tasks/1.3a.md`, `tests/test_journal_admin_commands.py`,
`tests/test_journal_seam_hazards.py`.

---

### ADR-PM-067 — Работа системы в ребёнке: хук `readiness()`, первый живой вызов `pause`/`resume`, контракт потоков (Task 2.5 system-run-state, задачи 1.2 и 1.9, 2026-11-26)

**Статус:** принято, реализовано: 1.2 `95a911c97`, 1.9 `e1ee37278` (обе в слиянии `506eea281`); внеочередная отправка —
`3f4dc1b49`, `762a11210`. **Слой:** framework (`process_module`). Машина работы PM — ADR-PMM-053. Факты сверены чтением
кода `ee9663f51`, тесты при написании не запускались.

**Контекст.** PM гейтит работу одним флагом `run_event` (ADR-PMM-047) и ждёт от узлов самоотчёт. Хуки
`pause()/resume()` и состояние `PAUSED` в контракте плагина уже были, но живых вызовов не имели; `PAUSED` поток
кадров не резал — это был ярлык.

**Альтернативы.**
- *IPC-команды паузы детям.* Плюс: нет своего потока. Минус: поздний и рестартованный ребёнок не знает состояния,
  подтверждение требует отдельного канала.
- *`worker.pause_all`.* Плюс: уже есть. Минус: глушит воркеры устройств и телеметрию, плагин о паузе не узнаёт.
- *Наблюдатель флага, сверяющий уровень, плюс bypass в `PluginRunner` (выбрано).* Плюс: новых хуков паузы нет,
  состояние сходится после рестарта. Минус: два системных потока на процесс и хуки параллельно `process()`.
- Для превью: резать поток на маршруте источника — отвергнуто в пользу реза на потребителе (вердикт cto К6).

**Решение.**
1. **Хук `ProcessModulePlugin.readiness(ctx) -> list[dict]`** (`plugins/base.py:1574`), умолчание `[]`. Плагин отдаёт
   `{severity, reason}`; `node` и `source` добавляет оркестратор. `PluginOrchestrator.readiness_snapshot`
   (`generic/plugin_orchestrator.py:346`) строит `{ready, reasons, paused, at}`: причины хуков, «плагин не поднят»,
   упавший `pause/resume`, пропущенные по `REQUIRES`. Политика узла — ADR-PM-061, запрет команд — ADR-PM-062.
2. **Первый живой вызывающий `pause/resume`** — `reconcile_run_event` (`plugin_orchestrator.py:408`): флаг снят —
   `_do_pause` для `RUNNING`, взведён — `_do_resume` для `PAUSED`. Сверка по уровню, а не по фронту. Источник с
   `run_gated: false` не паузится (`:481`). Первую паузу процесса, рождённого при снятом флаге, делает `boot()`
   оркестратора на потоке инициализации: по плагину сразу после его `start()` (`:269`), до воркеров источника и
   конвейера; воркеры из `config["workers"]` к этому моменту уже созданы (`core/process_module.py:1063-1070`).
   Воркер `run_watch` создать не удалось — `release_paused()` зовёт `resume()` и возвращает плагины из паузы.
3. **`PAUSED` режет поток:** `PluginRunner.call_process` (`generic/plugin_runner.py:221`) не зовёт `process()` и
   отдаёт вход дальше, как при `enabled == False`, и помечает item полем `paused_by` (ADR-PM-066). Источник режется
   отдельно, в `SourceProducer.run_loop` (`generic/source_producer.py:157`).
4. **Транспорт отчёта** — поле `readiness` heartbeat-сообщения (`heartbeat/process_heartbeat.py:497-504`), не
   state-plane. Heartbeat только копирует готовый снимок. Внеочередная отправка — ADR-PMM-048.

**Контракт потоков.**
- Первую `pause()` зовёт поток инициализации (`boot()`), `resume()` — `run_watch` и `release_paused()`.
- `run_watch` (такт 0,05 с, создаётся в `core/process_module.py:1092`) зовёт `pause()/resume()` ПАРАЛЛЕЛЬНО
  `process()` и `produce()`. Потокобезопасность — обязанность плагина. Хуки идемпотентны.
- `produce()` источника может начаться раньше `resume()` и закончиться позже `pause()`.
- Исключение хука оставляет прежнее состояние, даёт причину `failure`, повтор не чаще раза в 1 с.
- `readiness()` зовёт отдельный поток `readiness_snapshot` (такт 0,5 с); хук обязан быть быстрым, без IO и замков.
  Два потока — чтобы зависший `readiness()` не морозил паузу, а зависший `pause()` — снимок.
- Оба воркера `WorkerType.SYSTEM`, чтобы `worker.pause_all` их не заглушил.
- После `request_stop()` сверка новых `pause()/resume()` не зовёт.

**Ограничения (открыты).**
- Один проход сверки идёт плагинами по очереди под своим замком: зависший `pause()` не даёт сверить следующих, `paused`
  остаётся ложным, STOP ждёт срок.
- `_do_pause` проверяет и присваивает состояние не атомарно; окно гонки с `shutdown` описано в его docstring.
- `readiness()` плагинов зовутся подряд одним потоком: зависший хук останавливает рост `at`, и PM после срока молчания
  считает процесс не готовым.
- Плагин, грузящий тяжёлое в фоне после `start()` и не реализующий `readiness()`, объявит готовность рано.

**Reversible:** частично — без `run_event` наблюдатель не создаётся, умолчание хука `readiness()` пустое.
**Refs:** `plans/2026-10-27_system-run-state/tasks/{1.2,1.9}.md`, `design.md` §3.3-3.4, `amendments.md` §1, §6, §10;
ADR-PM-057, -061, -062; ADR-PMM-047, -048, -053.

---

### ADR-PM-069 — Уборка плоскости документов идёт на своём потоке процесса, не на такте heartbeat (2026-12-02, Task 1.5i)

**Статус:** принято, реализовано: часть C 1.5i, `355669119`; правки по ревью круга 1 — `127876a93` (п. 4), `bb088fffb` (ADR-PM-070). **Слой:** framework. **Отменяет**
часть ADR-PM-028: «Уборка живёт на такте heartbeat, не в своём потоке» (Р-8.5-В). Остальное ADR-PM-028 — в силе.

**Контекст.** ADR-PM-028 оставил уборку на пульсе: такт уже идёт в каждом процессе, а поток стоил бы ещё одной процедуры
остановки. Допущение держалось, пока уборка была одним коротким `DELETE`. Пробы стадии 0 1.5i (HEAD `88b608a67`):
`sweep_process_documents` при чужом замке файла держит зовущий поток (пульс) 1,729 с; удаление 500 000 строк одной
транзакцией — 4,8–6,1 с (ADR-JRN-012). Такт пульса несёт liveness процесса (докстринг `_sweep_documents`); секунды в БД
на нём — секунды без пульса.

**Решение.**
1. `start_document_sweeper(svc)` (`managers/observability_wiring.py`) заводит daemon-поток
   `documents-sweep-<имя процесса>`, если у `svc.document_sink` есть `purge_expired`; иначе потока нет. Зовёт
   `ProcessModule._wire_observability_hub` сразу после `wire_document_sink` (`core/process_module.py:793`);
   `wire_document_sink` потока не заводит. Остановка — в `unwire_document_sink` (`_flush_observability`).
2. Пульс уборку не зовёт: из `ProcessHeartbeat._loop` вызов убран, `_sweep_documents` заморожен без вызова
   (`heartbeat/process_heartbeat.py:645-651`; принцип «заморозить, не удалять»).
3. Расписание по `due`: `due = monotonic()`; `sweep_process_documents(svc, now=due)`; `due += интервал`; `due` в прошлом →
   `monotonic()` (догоняющей пачки нет); `stop.wait(max(0.05, due − monotonic()))` (`_sweeper_loop`). Тело цикла в
   `try/except Exception`: WARNING `[observability] поток уборки документов: <класс>`, поток живёт.
   `sweep_process_documents`: у стока есть `purge_periodic` → `purge_periodic(интервал)` (отметка прохода, ADR-JRN-010),
   иначе `purge_expired()` (`sweep_process_documents`).
4. Правило перезапуска: повторный `start_document_sweeper` останавливает прежний поток этого процесса (событие), заводит
   новый и ждёт выхода прежнего до 0,5 с. Проходы всех потоков процесса идут под одним замком прохода на процессе
   (`_SWEEP_PASS_LOCK_ATTR`, `_take_pass`): новый поток, заведённый при висящем проходе прежнего, ждёт замка, остановка
   прерывает ожидание; двух убирающих потоков у процесса нет, в том числе после `unwire` с висящим проходом. Срок прежнего
   прохода учитывается. До `127876a93` вместо замка была цепочка ожидания выхода предшественников (`after`); ревью стадии 5
   нашло в ней лишнюю механику и заменило замком.
5. `purge_interval_sec` строго (`_sane_interval`): только `int`/`float`, не `bool`, конечное, `> 0`,
   `≤ 604 800` (неделя); иначе 3600. Строка, и `"60"`, — не число (раньше `float("60")` принимался). Строковых значений
   в тестах и конфигах нет (`git grep`, отчёт части C).
   **Дополнение 2026-12-02 (JIW v4, ADR-DS-012):** суд перенесён на общего читателя `data_schema_module` —
   `_sane_interval` стал тонкой обёрткой над `check_field` по полю `_PurgeIntervalSchema` (границы и умолчание
   объявлены в схеме один раз), `_purge_interval` — над `read_config_key` (режим из `config_check`
   словаря). Своего суда в обёртках нет. Дельты приняты ведущим: numpy-числа и `np.True_` -> `1.0`;
   `by_name=True` действует и на вложенные модели (таких схем в репозитории нет). Внутренние вызовы
   (`sweep_process_documents`, `_sweeper_loop`) по-прежнему зовут обёртку с `mode="off"`: уборка молчит,
   предупреждение — забота входной двери конфига.
6. **Отступление от буквы контракта.** Контракт (`retention.md`, «Поток уборки») велит `join(0.5)`; код ждёт
   `done.wait(0.5)` — событие выхода цикла, ставится в `finally` (`_await_sweeper`). Причина: на CPython 3.12.12
   `join`/`is_alive` одного кончающегося потока из двух потоков сразу могут бросить `RuntimeError`/`AssertionError`.
   Наблюдаемая граница и текст WARNING `[observability] поток уборки документов не остановился за 0.5 с` те же. Лид принял.

**Почему поток, а не пульс.** Пульс несёт liveness (п. «Контекст»). Поток стоит одной процедуры остановки, и она записана
(п. 1, 6) — это та цена, которую ADR-PM-028 отказывался платить; теперь она меньше цены стоящего пульса.

**Последствия.**
- `unwire_document_sink` порядок: аудит отцеплен → наблюдатель команд снят → поток уборки остановлен (до 0,5 с) → `close(timeout=остаток)` стока (ADR-PM-070).
  Проход, не вернувшийся за 0,5 с, продолжает на закрывающемся стоке; безопасность держится на `Journal.close`, который ждёт
  идущий шаг (часть B), а не на двойниках в тестах части C.
- Поток, не вышедший из прохода, остаётся daemon'ом с тем же именем до возврата прохода; в проде выходит вместе с процессом.
- `start_document_sweeper` держит зовущего до 0,5 с, если прежний поток висит в проходе.
- Бюджет остановки — ADR-PM-070.

**Отвергнуто.** Уборка на такте heartbeat (положение ADR-PM-028): пульс стоит на проходе секунды (числа в «Контексте»).
Аренда хозяина вместо отметки: ADR-JRN-010. `Thread.join(0.5)` в ожидании выхода: п. 6.

**Не проверено.** Цифры гонки `join`/`is_alive`: «10 из 800» — `flush` рядом с `close` у `BatchDrainWorker`, ревью 1.5j
(`channel_routing_module/observability/batch_drain.py:462-464`, ветка `feat/journal-losses`); «0 из 1200 после» в источниках
этого дерева и той ветки не найдено, взято из брифа части D. Для потока уборки гонка отдельным замером не воспроизводилась:
довод по аналогии, один и тот же механизм CPython. Замок старта `_SWEEPER_LOCK` под инъекцией не проверяется надёжно (окно
гонки мало, отчёт части C, п. 1). Матрица поломок: предсказания записаны (C1–C15), прогон ждёт разрешения владельца.

---

### ADR-PM-070 — Бюджет остановки с потоком уборки: плоскость документов в общем сроке 2,0 с (2026-12-02, Task 1.5i)

**Статус:** принято; **замер на стенде не сделан** — Task 2.6. Первая редакция принимала 2,5 с как записанное ограничение;
с поправкой 2026-12-02 (ревью 1.5i, круг 1, `bb088fffb`) действует общий срок 2,0 с.

**Контекст.** Бюджет остановки (`process_manager_module/core/stop_budget.py:99-117`, `shutdown_timeout` 5,0 с):
ребёнку 4,0 с = `work_s` 3,0 + `infra_s` 1,0 (`infra_s = min(INFRA_STOP_S, child_total / 4)`; литерал
`tests/test_stop_budget.py:21`); `terminate` — на 5,0 с, `kill` — на 6,0 с (`retention.md`). `unwire_document_sink` —
последний шаг `_flush_observability` (`core/process_module.py:1646`); по отчёту части C он идёт в сегменте `transport`,
то есть в доле `infra_s`. До 1.5i плоскость документов тратила до 2,0 с (`Journal.close(timeout=2.0)`). Поток уборки
добавил ожидание своего выхода (`SWEEPER_STOP_TIMEOUT_SEC`, 0,5 с): до поправки 02.12 это давало `0,5 + 2,0 = 2,5` с и
худший случай 5,5 с.

**Решение.** Общий срок плоскости документов в `unwire_document_sink` — `DOCUMENT_STOP_BUDGET_SEC` = 2,0 с от входа.
Ожидание потока уборки (до 0,5 с) входит в срок; `close` стока получает остаток аргументом `timeout`, если его сигнатура
такой аргумент принимает (`inspect.signature(...).bind`, без вызова), иначе зовётся `close()`; `close` зовётся ровно один
раз (`_close_within`). Нижняя граница остатка — 0,05 с (`_SWEEPER_MIN_WAIT_SEC`; держит `timeout > 0`). Худший случай:
`work` израсходовал все 3,0 с → `transport` начался на 3,0 с → плоскость кончается на `3,0 + 2,0 = 5,0` с — как до 1.5i,
ровно на границе `terminate` (5,0 с). Срок плоскости (2,0 с) вдвое больше доли `infra_s` 1,0 с, как и до 1.5i: он
укладывается только в остаток от `work`. Выбрана отметка прохода, а не аренда: аренда с освобождением на `close` дала бы
до 6,0 с (ADR-JRN-010).

**Отвергнуто.** Повтор `close()` по `TypeError` (второй вызов, если `TypeError` брошен изнутри `close`). Признак на стоке
(`close_accepts_timeout`): новая поверхность протокола. Первая редакция (принять 2,5 с, худший случай 5,5 с, после
`terminate`) заменена общим сроком.

**Последствия.** Худший случай по-прежнему упирается в границу `terminate` 5,0 с: любой лишний расход на других шагах
`transport` сдвигает конец плоскости за неё. Что делает `Journal.close` при остатке 0,05 с и что теряет `terminate` посреди
закрытия (строка `queued`, незакрытая сводка серии), не исследовано. Контракт `retention.md` в части D называл 2,5 с;
правится ли он под 2,0 с, писатель не проверял (контракт правится только через amend).

**Открыто.** Какая часть бюджета реально занята на живой остановке и достигается ли худший случай — на стенде не
измерено (Task 2.6). Арифметика выше — по коду и отчёту части C, не по прогону.

### ADR-PM-071 — Политика слоёв секции `documents` — в точке сборки приёмника, у фабрики L1 (2026-12-05, Task 1.5m-fix)

**Статус:** принято.

**Контекст.** До 1.5m-fix политику журнала к слою L2 применяла `compose_recipe_layer` (ветка
`_resolve_journal_companion`, строка фабрики журнала в коде фреймворка). Ревью ветки `feat/kimi-journal` (раунд 1)
показало три дыры: в L2 пишут пять мест (`compose_recipe_layer`, `_compose_own_recipe_layer` оркестратора, запасная ветка
switch в `builtin_commands`, watcher спутника, `observability.persist`) плюс boot без спутника и слой L3 — ветка стояла на
одном пути; сравнение шло по строке фабрики, другое имя того же объекта (`Services.journal:make_journal_sink`) или обёртка
защиту снимали; фреймворк называл строку `Services`.

**Решение.**
1. Протокол: фабрика приёмника документов МОЖЕТ нести атрибут
   `resolve_layers(app_section, overlay_section, overlay_name) -> dict`. Фреймворк спрашивает его ТОЛЬКО у фабрики L1
   (`layers.app["documents"]["factory"]`); фабрика слоя выше не импортируется.
2. `observability_wiring.effective_documents(layers, overlay_name)` — секция, по которой собирается приёмник: нет
   `documents` ни в L2, ни в L3, нет фабрики L1 или у неё нет атрибута → `layers.resolve()["documents"]`; иначе
   `resolve_layers(L1, L2 ⊕ L3, имя)`. Фабрика L1 не импортируется, политика бросила или вернула не dict → fail closed:
   секция L1 и имя класса. Снимается только `documents` слоёв выше. Функция не бросает и сама не пишет в журнал.
3. Имя слоя для строк отказа (`documents_overlay_name`): `runtime` — в L3 есть `documents`; `companion` — `documents`
   L2 отличается от базы (`OVERRIDE_CONFIG_KEY`); иначе `recipe`. Одна функция для сборки и для ответа перечитки.
4. Применение — в `wire_document_sink` (единственное место, где из слоёв строится приёмник): голос на каждую НОВУЮ строку
   отказа этого слоя (без полного двойника в строках L1 — их озвучил запускатель), голос с именем класса при отказе политики, `document_plane_report(...)["documents"]["overlay_dropped"]`
   по последней сборке. Перечитка спутника и switch (`config.reload`) зовут то же и отвечают `documents_rejected` /
   `documents_overlay_dropped`; приёмник не пересобирается. Читатели `document_plane_report` (ключ `commands`) и
   `apply_observability_layers` (строка о выключении наблюдателей) берут секцию отсюда же.
5. `compose_recipe_layer` отдаёт слой как есть: L2 и `layers.resolve()` показывают то, что сказали файлы.

**Отвергнуто.**
- Проверка при сборке слоя L2 (прежняя ветка). Писателей L2 пять и есть L3; приёмник из них не собирает никто — проверка у
  каждого писателя снова оставила бы тихий путь (так появился сам дефект).
- Сравнение по строке фабрики во фреймворке. Нарушает «фреймворк не знает строк `Services`» и не ловит другое имя
  того же объекта и обёртку.
- Спрашивать политику у фабрики, названной слоем выше. Тогда слой выше выбирал бы себе политику сам.
- Пересборка приёмника на перечитке. Смена секции на ходу — отдельная задача (1.5b после 1.0); перечитка только называет
  отказ.

**Следствия.** L2 больше не несёт строк `rejected_overrides` после перечитки: они в ответе команды, в `stats()` приёмника —
после следующей сборки. Строки от спутника подписаны `companion` (было `recipe`). Обёртка фабрики, не передавшая атрибут
(`functools.wraps` без `__dict__`), политики не получает. Показ слоёв (`introspect.observability`) отдаёт сырые L2/L3.

**Строки L1 не звучат повторно** (решение лида 2026-12-05). Голос сборки и `documents_rejected` перечитки — только строки
без полного двойника в `rejected_overrides` секции L1: строки L1 уже озвучил запускатель, и каждый процесс повторял бы их.
`stats()` приёмника несёт все строки — и L1, и новые.

---

### ADR-PM-072 — П-ПАУЗА: приём закрыт до подтверждения паузы (F1p 2026-12-05; редакция 2 F1p-R 2026-12-06)

**Статус:** принято по `plans/2026-11-30_device-signal-foundation/design.md` §8а; независимая приёмка и ревью не выполнены.
**Слой:** framework (`process_module`).

**Контекст.** До F1p `RUNNING -> PAUSED` вызывал `pause()` и сразу ставил ярлык, а ждущие операции исполнителя оставались живы.
После аварии такая операция могла позднее доехать до прибора. Механизм не должен знать виды приборов: хаб лишь ставит
`ExecutorSpec.preempt_on_pause`, оркестратор работает с `ExecutorManager.describe()/get()` и `OrderedExecutor`.

**Решение.**
1. *(Заменён редакцией 2: `hold()` вместо `cancel_pending(None)`.)* На снятом `run_event`, если есть `RUNNING`-плагин, которому положена пауза, оркестратор один раз на процесс вызывает
   `cancel_pending(None)` каждому меченому исполнителю. Обычные ждущие получают `preempted`; служебные записи не снимаются.
   Исполнители без метки и немеченый путь сохраняют прежнее поведение.
2. `_do_pause(ctx, *, commit=True)` всегда зовёт хук, но `PAUSED` ставит только при `commit=True`. При занятом исполнителе
   первый захват зовёт хук с `commit=False`, ставит `submit(..., key=None, sticky="pause")` и ждёт ответы барьеров до общего
   срока 1,8 с. Ответ проверяется: `system_stopping` и иной отказ не считаются завершением.
3. Успешно дождавшийся первый захват не подтверждает паузу: второй захват на следующем такте снова снимает команды и зовёт
   хук. Только его `running=False` даёт `commit=True`. Занятость второго захвата — `failure` и новый цикл после 1 с.
4. *(Заменён редакцией 2: текст причины без «прибора», сбой перечня/`hold` — причина сразу.)* Неподтверждённый проход
   даёт причину `pause: пауза не подтверждена — команда прибора ещё исполняется`; сбой снятия или
   доступа к менеджеру также не подтверждает паузу и не обрывает системный воркер сверки.
5. Смена цели на «работу» отменяет второй проход. Недожатый барьер остаётся в очереди и заменяется следующим по имени
   `pause`, как решено в F1p Д5.

**Опровергатели 5–8.** Повтор через 1 с использует существующие `_hook_failures`; каждый захват ограничен 1,8 с, меньше
`_SHUTDOWN_LOCK_SEC=2,0`; повторный `pause()` хаба либо повторяет стоп, либо возвращает отказ «предыдущий стоп ещё идёт»;
авария снимает `run_event` через `_run_apply`. Проверки: `Plugins/hub/device_hub/tests/test_pause_preempt.py`, существующие `test_run_watcher*.py`, шаг 0 F1p.

**Остаточные риски.** Зависший `pause()` сам по себе сроком не прерывается; `cancel_pending` зовёт ответы снятых на потоке
сверки. Барьер `key=None`, оставшийся после таймаута, при смене цели на «работу» до своего исполнения задерживает поздние
операции; это открытый пункт F1p Д5, а не доказанная безопасность восстановления. Один зависший плагин по-прежнему задерживает
следующие плагины того же процесса.

**Reversible:** да для процессов без `preempt_on_pause`; меченый путь меняет наблюдаемый порядок и время подтверждения паузы.
**Refs:** `plans/2026-11-30_device-signal-foundation/tasks/F1p.md`, ADR-PM-055, ADR-WRK-005, ADR-PMM-053.

**Редакция 2 (F1p-R, 2026-12-06) — заменяет п.1–п.5 и риск барьера.** Основание: вердикт `cto` 2026-12-05 (на 4
рабочих барьер `key=None, sticky="pause"` пропустил новую команду прибору во время остановки, задержал соседа на 1,187 с,
оставил `resume()` невызванным; сбой перечня отменял стоп), решения владельца 1а, 7а; правило — `design.md` §8а ред. 2.
1. Барьера, второго прохода и ветки `second` нет. Источник меченых — `ExecutorManager.preempt_on_pause()` (не `describe()`).
2. Такт при снятом событии и непустом `due`: `_pause_held` = меченые (ДО вызовов `hold`; сбой перечня список не трогает),
   каждому `hold()` — приём закрыт, ждущие обычные сняты с `preempted`. Такт без занятости: хук `commit=True`; все `due`
   стали `PAUSED` — `release()` всем. Первый занятый такт: хук `commit=False` (стоп уходит сразу), `_pause_since`. До
   `_PAUSE_PASS_S = 1,8` с повторяется только упавший сам `pause()`; после срока — причина
   `pause: пауза не подтверждена — команда ещё исполняется`, `pause()` раз в 1,0 с. Сбой перечня или `hold` — причина
   сразу, одна ERROR на серию (только тип исключения).
3. Пока приём закрыт, обычная команда меченому исполнителю получает `preempted` сразу и в очередь не встаёт; стоп-класс
   (`sticky`) и вложенные — как раньше (ADR-WRK-005, «Дополнение (F1p-R)»).
4. `release()` всем из `_pause_held`: событие взведено (сначала `release()` каждому под своим `try`, затем первый
   `resume()`); `due` пуст. При `_stopping` такт ничего не делает: приём не открывается, `resume()` не зовётся (решение
   лида 7); `_stopping`, взведённый изнутри хука того же такта, тоже не открывает приём (`_release_held` проверяет
   флаг первым, ревью этапа 5 п.1). `release()`, бросивший исключение, остаётся в `_pause_held` и повторяется каждым
   тактом-точкой открытия; одна ERROR на серию (только тип), серия кончается, когда открыты все (ревью этапа 5 п.2).
5. `ProcessModulePlugin.pause_uncommitted`: ставит `_do_pause(commit=False)` после штатного `pause()`, снимает
   `commit=True` или штатный `resume()`. Цикл возобновления зовёт `resume()` плагинам `PAUSED` и `RUNNING` с этим флагом;
   отказ `resume()` такого плагина виден в `reasons` и при `RUNNING`, повтор раз в 1,0 с.
6. Ветка «событие взведено» прекращает такт, если событие снова снято (следующий такт — пауза по правилу). Для процесса
   без меченых это сдвиг паузы плагинов после «мигания» на один такт (0,05 с); прежде такой такт паузил их сразу с
   `commit=True`.

**Остатки (редакция 2).** (а) Ответы `preempted` снятым идут на потоке сверки под замком сверки — при `hold` это только
первый такт паузы (дальше приём закрыт и снимать нечего). (б) Вечно падающий `pause()` держит приём закрытым до цели
«работа»: всё это время обычные команды меченым исполнителям получают `preempted`. Исполнитель, в который поданы команды
стоп-класса, меченым быть не может (стоп получил бы `preempted`) — ядро не проверяет, проверка хаба: `tasks/F1a.md` п.8.
(в) По пробе ревьюера: при двух и более плагинах в процессе с меченым исполнителем и быстром мигании цели
работа->пауза `pause()` одного плагина может задержаться до ~1,8–2,8 с. Приём закрыт с повторного «Стоп»; команда, принятая раньше, в окне «работы», идёт без `pause()` второго плагина эти секунды. В `base.yaml` у процесса
`devices` плагин один.
**Проверки:** `Plugins/hub/device_hub/tests/test_pause_preempt.py` (R1–R19, слепой тестер), `tests/test_pause_preempt_hazards.py`,
`worker_module/tests/test_keyed_executor_hold*.py`. **Rejected:** барьер за флагом-переключателем (три поведения на 4
рабочих); открытие приёма при `_stopping` (псевдокод `cto` §2 — защита держалась бы на порядке записей `ProcessModule`).
**Refs:** `plans/2026-11-30_device-signal-foundation/tasks/F1p-R.md`.

### ADR-PM-073 — `code` и `subject` в причине готовности: от плагина до `system.run.reasons`; коды у причин PM (2026-12-09, Task F4)

**Статус:** принято по `plans/2026-11-30_device-signal-foundation/design.md` §8; слепой набор `test_reason_code_slice.py` (95 прогонов), хазард-набор `test_reason_code_slice_hazards.py` (8), матрица инъекций лида (12, выживших нет), ревью кода Opus (круг 1 — правки, круг 2 — APPROVED).
**Слой:** framework (`process_module`, `process_manager_module`).

**Контекст.** Причина готовности `{node, severity, reason, source}` не несла машинного кода: GUI и журнал различали причины по тексту.
Словарь кодов (F3, `health/codes.py`) уже есть. Задача — провести `code` и `subject` сквозь плагин → оркестратор → heartbeat → PM → лист
`system.run.reasons`, не ломая читателей четырёх ключей и не пропуская чужой или будущий лист молча (вердикт `cto` 2026-12-05 §7).

**Решение.**
1. **Контракт.** Два необязательных ключа причины: `code` (грамматика F3, `is_valid_code`) и `subject` (`type is str`, 1..128 символов).
   `READINESS_REASON_KEYS` (4) не меняется; `READINESS_REASON_OPTIONAL_KEYS = ("code", "subject")`. `known_reason(r)` — копия 4 обязательных
   и годных необязательных ключей плюс имена срезанных по алфавиту (имя ключа-подкласса `str` приводится `str.__str__`, не-`str` — именем типа).
2. **Ребёнок (`PluginOrchestrator`).** `_canonical_items` отдаёт `(severity, reason, code, subject)`; подкласс `str` у `code`/`subject` приводится
   `str.__str__` после `isinstance` (`str(x)` у `class X(str, Enum)` даёт `'X.OFF'` и код пропал бы молча). Срез не молчит: свойство
   `readiness_keys_dropped` (+1 за каждый срезанный ключ каждой причины каждого пересчёта; срезаны лишние ключи, `node`/`source` плагина
   и негодные необязательные) и серия WARNING по плагину: одна на новый непустой набор имён, чистый пересчёт серию закрывает, сбой хука или
   неверная форма серию не закрывают и не продолжают. Серию ведёт отдельный словарь, не `_readiness_logged`. Свои причины несут коды F3:
   `readiness.hook_failed`, `readiness.malformed`, `readiness.truncated`, `config.invalid`, `plugin.not_up`, `plugin.requires_missing`,
   `plugin.pause_resume_failed`.
3. **Политика и heartbeat.** `apply_policy` работает с элементами `(severity, *rest)`, меняется только `severity`. Подпись heartbeat —
   `(node, severity, reason, code, subject)`: смена кода при том же тексте уходит внеочередным heartbeat.
4. **Монитор PM.** `normalize_leaf(name, raw, drops=None)` пропускает причины листа через `known_reason`; `DroppedKeys` (`count`, `note`) —
   счётчик за ключ и одна WARNING на (процесс, набор ключей), чистый лист серию закрывает; читать: `ProcessMonitor.leaf_drops.count`.
   `emit` монитора — только `put` в `SimpleQueue`; запись в журнал идёт после выхода из `_readiness_lock`, очередь сливается в
   `_on_heartbeat_received` после `_admit_heartbeat`. Негодная причина делает негодным весь лист: заменяющая причина несёт `readiness.leaf_invalid`
   (в том числе когда `known_reason`/`note` бросили на враждебном ключе — исключение глотается без записи, отказ виден в `system.run.reasons`).
5. **Коды причин PM.** `run_state._reason` получает обязательный `code`: `process.restarting`, `process.not_alive`, `process.no_report`,
   `process.not_ready`, `process.restart_given_up`, `process.restart_timeout`, `process.restart_pending`, `run.auto_restart_config`,
   `process.stop_unconfirmed` (тексты не менялись).
6. **Принятые отступления исполнителя (подтверждены ревью).** Усечение имени ключа в WARNING — `repr(name[:40])`, а не `{k!r:.40}` (формула
   дала бы 39 символов имени, а тест требует 40 подряд; полный `repr` 10-МБ-ключа не строится). Все отказы паузы и возобновления, включая
   «пауза не подтверждена — команда ещё исполняется», несут `plugin.pause_resume_failed`. Заменяющий лист серию `DroppedKeys` не трогает
   (закрывает её только чистый). `_config_invalid` всегда несёт `config.invalid` (негодная политика и негодный `run_locked_commands`).

**Вне объёма (без кода).** Причина `restart_policy негоден` и две причины «оценка готовности не удалась» (`process_manager_process.py`);
причины уровня процесса (`extra_reasons`): `_safe_process_reasons` режет `code` молча — так задумано. Коды хаба — N7.

**Reversible:** да; новые ключи необязательны, читатели четырёх ключей не затронуты (проверено поиском по репозиторию и тестом `presence_watch`).
**Rejected:** `extra="forbid"` по проводу (12 §3.5 п.3); запись в журнал под `_readiness_lock`; общая серия с `_readiness_logged` (раскрывала бы серию на каждом такте).
**Остатки.** (а) Время под замком: лист в 640 000 ключей (8 МиБ) — `normalize_leaf` под `_readiness_lock` ≈ 478 мс (до F4 — 0): вырожденный вход, `known_reason`
можно считать до замка — отложено. (б) Для «пауза не подтверждена — команда ещё исполняется» нужен отдельный код словаря F3 (`plugin.pause_unconfirmed`?):
описание по коду «не удались» введёт оператора в заблуждение — вопрос владельцу. (в) Ветка `type(key).__name__` не приводится к `str`: класс плагина,
подменивший собственный `__name__` подклассом `str` с бросающим `__lt__`, роняет снимок ребёнка (в мониторе перехватывается `try`); реального пути нет. (г) Sender не-`str` с
бросающим `__str__` и лист с лишним ключом: f-строка заменяющего листа бросает вне `try` (до F4 она бросала на любом негодном листе). (д) При исключении внутри `note`
`count` учитывает срез листа, который затем заменён. (е) Серии ребёнка ключуются `id(plugin)` и не чистятся — как `_readiness_logged` до F4; две WARNING из разных
потоков монитора могут встать в журнал не по порядку. (ж) Причину исключения при враждебном листе в журнале не видно (можно положить текст в ту же очередь).
**Refs:** `plans/2026-11-30_device-signal-foundation/tasks/F4.md`, ADR-PM-074, F3 (`health/codes.py`).

### ADR-PM-074 — Одна форма действия условия `{command, args, label}` и чистая проверка `check_action` (2026-12-09, Task F5)

**Статус:** принято по `plans/2026-11-30_device-signal-foundation/design.md` §8б, §8г; слепые тесты `test_condition_actions.py` (451 прогон), матрица инъекций лида (13 мутаций, выживших нет), ревью кода — см. отчёт F5.
**Слой:** framework (`process_module/health/actions.py`).

**Контекст.** Кнопка условия, шаг остановки, действие пуска и действие паузы описывали «команду прибору» каждый своей формой
и каждый проверял её сам. Проверка нужна хабу при публикации действий (N7) и потребителям пуска и паузы (2.15d, F1o);
framework не знает таблиц команд — набор имён приходит аргументом.

**Решение.**
1. Форма — `dict` с ключами `command` (непустая печатная строка), `args` (`dict` со строковыми ключами и скалярами
   `str | int | float | bool | None`, `float` только конечный) и `label` (1..`ACTION_LABEL_MAX` = 40 печатных символов, не одни
   пробелы). `label` обязателен только при `button=True`: подпись нужна лишь кнопке, форма одна. Любой другой ключ — «лишний»; ключи верхнего уровня строгие: `type(k) is str`, нестроковые, подклассы `str` и `StrEnum` — «лишний ключ» (чужие `__eq__`/`__hash__` не вызываются, тип значения `args` — по `is`, ревью F5 п.1, п.4).
2. `check_action(action, commands=None, *, button=False) -> list[str]` — чистая (без ввода-вывода, вход и `commands` не
   меняются), не бросает ни на каком входе, пустой список — годно. Типы строгие, как `is_valid_code` (F3): `type(x) is str/dict/
   int/float/bool`; подклассы, `IntEnum`, `StrEnum` — отказ. `NaN`/`inf` — отказ: лист идёт в дерево состояния, а
   `json.dumps(allow_nan=False)` на нём падает.
3. `commands`: `None` — членство не проверяется; пустая коллекция — любая команда отказ; `str` — одно имя; не коллекция (`in`
   бросает) — `commands: ожидалась коллекция имён`, остальные проверки идут. Для пустого или негодного `command` членство не
   проверяется. Одноразовый итератор (`Iterator`) — тоже «не коллекция» с той же ошибкой и не потребляется (ревью F5 п.2).
4. Порядок ошибок: не `dict` (одна ошибка, конец); «нет ключа» (`command`, `args`, `label`); «лишний ключ» (по `repr` ключа);
   `command` и членство; `args` (не словарь, `ключ не строка` один раз, затем значения по `repr` ключа); `label`. Одна ошибка на
   `label`, порядок: не `str` → длина 0 → пустая подпись (одни пробельные) → длина > 40 → непечатные символы.
5. Имя ключа или значения в тексте — `repr`, усечённый до 64 символов, непечатные заменены на `?`; `repr`, бросивший исключение или
   вернувший подкласс `str`, — запасной текст `<ИмяТипа>`; ключ-строка — как есть, если `isidentifier()` и длина ≤ 64. Ни перевода
   строки, ни мегабайтной строки в тексте.
6. Экспорт: `process_module.health` (`ACTION_LABEL_MAX`, `check_action`). README `process_module` — раздел «Действие условия».

**Потребители.** (а) `pause_action` / `on_run_start`: `op` берётся из `OP_SPECS` драйвера, а не из таблицы команд хаба; потребитель
зовёт `check_action(..., commands={имена OP_SPECS})`, подставляет `args = {}` при `None` или отсутствии и приводит `op` → `command`.
(б) Ключи шага `pre_stop` (`process`, `timeout_s`) — обёртка: потребитель отделяет её до вызова, иначе они попадают в «лишний
ключ» (защита). В 1.0 `check_action` на `pre_stop` никто не зовёт. (в) N7 зовёт `check_action(..., button=True)`, иначе запись
`CONDITION_ACTIONS` без `label` опубликуется кнопкой без подписи.

**Уточнение исполнителя (принято лидом).** Ответ лида на вопрос тестера ставил «длину» раньше «пустой подписи»; для `" " * 41`
это дало бы `длина 41`, а Д3 и слепой тест требуют `пустая подпись`. Принят порядок п.4: `""` → длина 0, `" " * 41` и `"\n"` →
пустая подпись, `"a\n" * 21` → длина 42.

**Reversible:** да; публичный интерфейс — две константы и функция, потребителей в 1.0 нет (N7 — следом).
**Rejected:** `process`, `origin`, `$value`, обёртка `pre_stop` и пульт в форме (сняты проектом `cto` круга 2, §8б; вернутся в 2.0 вместе с F6);
два текста одной ошибки подписи (одна ошибка на `label`); проверка членства внутри framework по своей таблице (таблица — у хаба).
**Остатки.** (а) `int` любой длины — скаляр: `10**5000` проходит проверку, а `json.dumps` на нём падает (предел 4300 цифр); предела нет — решение N7 при записи в дерево состояния. (б) Ключи `args` вида `"a.b"` проходят проверку: если N7 пишет `args` в дерево по путям, точка в ключе — проверка N7. (в) «Лишний ключ» и значения `args` сортируются по усечённому (64) `repr` — порядок расходится только у ключей с общим 64-символьным префиксом. (г) `repr` ключа, вернувший пустую строку, даёт текст «лишний ключ » с пустым именем. (д) Одноразовый объект без `__next__` (только `__iter__`, отдающий генератор) пройдёт как коллекция и будет потреблён при `in`.
**Refs:** `plans/2026-11-30_device-signal-foundation/tasks/F5.md`, ADR-PM-073 (код/subject причины), `design.md` §8б, §8г.

### ADR-PM-075 — Контракт команды плагина и способ получения результата (13.12.2026, F8f)

Плагин передаёт модель в `command_options.contract`. Параметры находятся в `data`.
Единственный источник `params_schema` — `MessageContractRegistry` процесса. До регистрации проверяем
имя и конфликт модели или расположения параметров. После успешной регистрации сохраняем контракт
до завершения процесса. При недоступном реестре прежняя команда остаётся доступной с предупреждением.
Строгую проверку перед действием выполняет поставщик. `args_schema` остаётся описанием для человека.

В `introspect.capabilities.commands[]` проецируем только разрешённые поля `metadata.operation`
по [SIG-IO](../../../plans/2026-11-30_device-signal-foundation/signals-io.md). Асинхронный ответ
о приёме и факт завершения различны. Синхронный вызов заканчивается ответом. Отсутствие описания
оставляет прежнюю форму команды. Экспорт не меняет очередь, класс остановки или маршрут.
При запасной регистрации без исполнителя описание операции снимается. Отказ обоих путей
не добавляет контракт в реестр.
Проверки — `tests/test_plugin_command_contract.py`.

### ADR-PM-076 — Состояния связи и ответственность издателя (14.12.2026, LK1)

В [health/link_state.py](health/link_state.py) определены `LinkState` и общее правило
`translate_link_state`. Только шесть значений выходят на границу процесса в виде строк
`state.value` — `down`, `connecting`, `up`, `error`, `failed`, `disconnecting`. Последнее
отличает запрос на отключение от закрытия соединения (решение владельца 14.12).
Неизвестный вход даёт `error`. Коды условий `link.down`, `link.error`, `link.failed`,
`link.stale` живут в `FRAMEWORK_CODES`. Давность показания проверяется отдельно.

Владелец протокола задаёт таблицу перевода. [Хаб](../../../Services/device_hub/link_state.py)
читает поле `conn`, [камера](../../../Services/camera_device/link_state.py) читает
`link.state`. У камеры `silent` означает отсутствие подтверждения, `lost` означает потерю связи.
Оба дают `error`, поэтому для диагностики нужна исходная причина. По снимку связи нельзя
определить исчерпание попыток камеры. Сеанс остаётся владельцем этой информации.

В журнале 4.4 поля `data.from` и `data.to` используют строки LK1. Пишется смена значения
у владельца соединения. Повторный снимок в StateStore сам по себе события не создаёт.
Публикация через хаб относится к N7, камеры переходят в 2.0. LK1 не меняет работающие протоколы.

**Refs:** [LK1](../../../plans/2026-11-30_device-signal-foundation/tasks/LK1.md),
[схема и примеры](../../../docs/diagrams/device-architecture/link-state.html).
