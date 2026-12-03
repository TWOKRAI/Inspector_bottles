# process_manager_module — архитектурные решения (ADR)

## ADR-PMM-001 (was ADR-PM-001): Per-process stop events (2026-04-10)

- **Контекст:** Все дочерние процессы получали один `stop_event`; `stop_process("A")` останавливал всех.
- **Решение:** У каждого дочернего процесса свой `multiprocessing.Event`; `ProcessRegistry` хранит `Dict[str, Event]`. `stop_all()` выставляет все события; `stop_one(name)` — только одно.
- **Следствие:** Возможны `restart_process` и точечное управление.

## ADR-PMM-002 (was ADR-PM-002): Минимальный ProcessSpawner (2026-04-10)

- **Контекст:** Spawner создавал ConfigManager, LoggerManager, ErrorManager, не передаваемые в дочерние процессы.
- **Решение:** Spawner поднимает только `SharedResourcesManager` и `_ProcessLogger`; полный стек — в `ProcessManagerProcess`.
- **Следствие:** Меньше дублирования и проще bootstrap.

## ADR-PMM-003 (was ADR-PM-003): Bundle contract (2026-04-10)

- **Контекст:** Bundle-словарь собирался в реестре и разбирался в runner без явного контракта.
- **Решение:** `core/bundle_contract.py` — `build_bundle()`, `validate_bundle()`; runner проверяет bundle при входе.
- **Следствие:** Один формат и явные обязательные ключи (`queues`, `config`).

## ADR-PMM-004 (was ADR-PM-004): Heartbeat / liveness в ProcessMonitor (2026-04-10)

- **Контекст:** Монитор смотрел только на состояние из ProcessStateRegistry.
- **Решение:** Дополнительно `process.is_alive()`; при выходе без актуального state — `stopped` (exitcode 0) или `crashed` (иначе), обновление PSR и broadcast.
- **Следствие:** Видны внезапные падения без участия кода дочернего процесса.

## ADR-PMM-005 (was ADR-PM-005): Расслоение process_runner (2026-04-10, обновлено 2026-04-12)

- **Контекст:** Один крупный файл совмещал загрузку класса, memory, SRM, console, lifecycle.
- **Решение:** `runner/class_loader.py`, `bundle_builder.py`; публичный API — `run_process_function` без изменений смысла.
- **История:** `console_redirect.py` был создан как отдельный модуль (2026-04-10) для переадресации stdout/stderr в очередь, но позднее удалён при рефакторинге `console_module` (2026-04-12).
- **Следствие:** Меньшие файлы и ясные границы; console redirection теперь управляется через `console_module.ConsoleManager`.

## ADR-PMM-006 (was ADR-PM-006): stop_event оркестратора вне bundle (2026-04-10)

- **Контекст:** После удаления `stop_event` из `custom` в bundle spawner всё должен передавать тот же Event в `ProcessManagerProcess`.
- **Решение:** Spawner передаёт Event третьим аргументом в `run_process_function`; runner кладёт его в `process_data.custom` перед конструктором процесса.
- **Следствие:** Bundle остаётся pickle-safe и без лишних полей; сигнал завершения с main-процесса сохраняется.

## ADR-PMM-007: Router endpoint для ProcessManagerProcess (AD-8, 2026-04-22)

- **Контекст:** ProcessManagerProcess принимал runtime-команды (`process.create/start/stop/restart`) только через внутренний CommandManager. Другие процессы в системе не могли запросить spawn/stop через Router-сообщения, что ограничивало динамическое управление (например, добавление камер в runtime).
- **Решение:** При `initialize()` регистрируется `register_message_handler("process.command", _handle_process_command)`. Handler извлекает из `msg["data"]` вложенную команду (`cmd`), делегирует в `command_manager.handle_command()` и отправляет ответ `process.command.response` с `correlation_id` обратно через Router. Добавлена команда `process.create` для создания процессов из inline-конфига.
- **Отклонённые альтернативы:** (1) Прямой вызов методов `start_process/stop_process` без CommandManager — теряется единообразие и метрики. (2) Отдельный endpoint на каждую команду (`process.start`, `process.stop`) — избыточное количество handlers, сложнее расширять.
- **Следствие:** Любой процесс может динамически управлять другими через стандартный Router. ACL whitelist — отложен (можно добавить позже без изменения контракта).

## ADR-PMM-008: Command args helper + public API cleanup

**Статус:** принято  
**Дата:** 2026-05-09

**Контекст:** 6+ command-методов дублировали блок `if isinstance(data, dict): kwargs.update(data)` для слияния Dispatcher args и inline dict. Методы `pause()` / `resume()` содержали ~30 дублирующихся строк. Приватные методы `_get_status()` / `_broadcast_full_status()` вызывались публично из других модулей. SHM размеры (`frame_shape`, `dtype`) хардкодились (480×640×3) вместо чтения из `shm_config`.

**Решение:**
1. `_merge_cmd_args(dispatcher_kwargs: dict, data: Optional[dict]) -> dict` — module-level helper для унификации слияния kwargs (используется 6+ раз)
2. `_send_worker_command(worker_id: int, cmd: str, **kwargs)` — helper для IPC-команд к воркерам (pause/resume/set_interval/etc)
3. `ProcessStatusMonitor._get_status()` → `get_status_for_process(pid: int)` — public метод (module-level), убрана подчёркивание
4. `ProcessMonitor._broadcast_full_status()` → `broadcast_full_status()` — public метод, обновляет процесс в реестре и broadcasting
5. SHM `frame_shape` / `dtype` читаются из `self.shm_config` вместо хардкода `(480, 640, 3)` / `np.uint8`
6. `hasattr`-guards убраны из `shutdown()` — гарантируется, что все компоненты созданы в `__init__()`

**Отклонённые альтернативы:**
- (1) Оставить `_merge_cmd_args` микро-логикой в каждом методе — дублирование кода и усложнение поддержки при изменении контракта
- (2) Сохранить `_get_status()` приватным, добавить wrapper — лишний уровень indirection

**Последствия:**
- LOC `ProcessManagerProcess`: 917 → ~800 (снижение на 117 строк за счёт удаления дублирования)
- Дублирование кода: ~90 строк → 0 (pause/resume и другие методы используют единый `_send_worker_command`)
- Новые `_cmd_*` методы: 3-4 строки вместо 8-10
- Public API чище: внешние модули вызывают явные public методы `get_status_for_process()`, `broadcast_full_status()`
- SHM конфигурация динамична: изменение размеров в `shm_config` автоматически применяется без правок в коде

## ADR-PMM-009: Семантика агрегата телеметрии процесса (state.fps/latency_ms) + system.health

**Статус:** принято
**Дата:** 2026-06-04
**Refs:** plans/telemetry-delivery-simplification.md (Task 3.1, Task 3.2)

**Контекст:** Карточки вкладки «Процессы» подписаны на `processes.{name}.state.fps`, `state.latency_ms` и `system.health.active/avg_fps/broken_wires`, но издателя этих путей не было (метрики показывали «—», «Активно: 0»). ProcessMonitor уже публиковал per-worker `effective_hz`/`cycle_duration_ms` из heartbeat, но не агрегировал их до уровня процесса/системы.

**Решение:**
1. **`processes.{name}.state.fps` = max(`effective_hz`)** по running-воркерам процесса. max выбран, т.к. у процесса обычно есть «ведущий» loop-воркер (source/pipeline), задающий темп; среднее или сумма размывались бы фоновыми воркерами (idle ~2 Гц, heartbeat). Воркеры в event-режиме (`effective_hz=None`/0) и не-running — пропускаются. Если ни один воркер не дал hz — путь НЕ публикуется (карточка остаётся «—», а не «0»).
2. **`processes.{name}.state.latency_ms` = max(`cycle_duration_ms`)** — худшая (самая медленная) итерация как консервативная оценка latency.
3. **`system.health.active`** = число running-процессов; **`avg_fps`** = среднее `state.fps` по running-процессам с известным fps (кэш `_process_fps`, guard деления на ноль — не публикуется если данных нет); **`broken_wires`** = 0 (источник WireStatus/topology runtime-у ProcessMonitor недоступен; TODO до появления реестра WireStatus в ProcessManager — данные НЕ выдумываются).
4. Тайминг цикла обобщён с IdleWorker на остальные generic loop-раннеры (`SourceProducer`/`PipelineExecutor`/`DataReceiver`) через общий `CycleMetricsRecorder` (единый контракт ключей). `pipeline_executor` переведён с lambda-target на bound-метод `run()`, иначе `WorkerManager.get_worker_status` не находил `get_cycle_metrics` через `target.__self__`.

**Отклонённые альтернативы:**
- (1) `state.fps` = sum(hz) — отвергнута: сумма по всем воркерам не отражает воспринимаемый FPS конвейера, раздувается фоновыми воркерами.
- (2) `state.fps` = hz конкретного «data»-воркера по имени — отвергнута: имена воркеров зависят от плагина, нет универсального признака «главного» воркера; max устойчивее.
- (3) Публиковать 0 при отсутствии hz — отвергнута: «0» вводит в заблуждение (выглядит как «работает, но 0 кадров»); «—» честнее отражает «метрика недоступна».

**Последствия:** Карточки получают живые FPS/latency и health без новых путей доставки (reuse существующего heartbeat→StateStore). Семантика max задокументирована в docstring `_publish_process_aggregate`. ~~broken_wires остаётся заглушкой до интеграции WireStatus.~~ **Обновлено (Ф3.5, ADR-PMM-012):** `broken_wires` больше НЕ заглушка — считается из `ProcessManager._active_wires` + OS-liveness endpoint'ов.

## ADR-PMM-010: routing-epoch — гибрид данные-refresh (switch) + стабильные очереди (restart)

**Статус:** принято
**Дата:** 2026-07-08
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф3.1), f3.1-routing-epoch.md

**Контекст:** Каждый дочерний процесс получает при спавне **замороженный снимок** routing_map (свои Queue-ссылки соседей из bundle). После `restart_process`/`apply_topology` PM создавал НОВЫЕ Queue-объекты, а выжившие соседи (protected: `gui`, `devices`; при инкрементальном diff — любой не тронутый) оставались со стейл-ссылками на осиротевшие очереди убитых процессов. `put_nowait` в мёртвую очередь возвращает успех → **тихая потеря** peer→peer трафика (задокументировано в docstring `_cmd_process_relay`). Fallback'и router'а (мост 1.1b, hub-relay 1.7) срабатывают ТОЛЬКО при ОТСУТСТВИИ очереди — а у стейл-соседа она есть (мёртвая). Жёсткое ограничение: `multiprocessing.Queue` не пиклится вне spawn → `routing.refresh` не может нести Queue-объекты, только данные.

**Решение (гибрид A+B):**
- **B (restart) — переиспользование очередей** *(с ADR-PMM-054 не умолчание, а откат `restart_reuse_queues: true`)*. `SharedResourcesManager.register_process(reuse_queues=True)` создаёт только недостающие qtype; существующие Queue сохраняют `id()`. Новый инстанс наследует те же очереди через bundle, стейл-ссылки соседей остаются ВАЛИДНЫМИ, hot-path кадров не деградирует. Мусор прошлой жизни дренируется (`get_nowait` до Empty, НЕ `clear_queue` — тот спит ~0.2с/очередь). Откат: конфиг `restart_reuse_queues: false`.
- **A (switch) — декларативный refresh.** Пере-провижининг поднимает `incarnation` процесса (`_bump_incarnation`). После исполнения топологии (успех ИЛИ rollback — оба пересоздают очереди) PM поднимает монотонный `epoch` и рассылает `routing.refresh` (`communication.broadcast`, exclude_self). Payload — ПОЛНЫЙ авторитетный снимок `{epoch, hub, processes: {имя: incarnation}}` (не дельта): повторная/потерянная рассылка самовосстанавливается. Выживший ребёнок сверяет снимок со своей PSR: имя вне снимка ИЛИ incarnation ≠ локальной → `drop_process_queues` → последующий send не найдёт очередь → упадёт в существующий hub-relay (Ф1.7) → PM со свежим PSR доставит. Идемпотентно (guard `epoch ≤ last_seen → ignore`). Bundle несёт `routing_meta` — новые дети рождаются с актуальными epoch/incarnation. Гейт: конфиг `routing_refresh_enabled` (дефолт True) + env `FW_ROUTING_REFRESH != "0"`.

**Окно гонки (осознанно вне scope):** сообщения, уже лежащие в мёртвых очередях или отправленные ДО обработки refresh, теряются (окно ≈ switch + один цикл message-loop получателя; плюс краткий race, когда только что пересозданный ребёнок получает refresh раньше регистрации своего handler'а — безвредно, у него свежие очереди). Sender-side epoch-check на КАЖДОМ send — сознательно отвергнут: это hot-path кадров (`send_to_queue`), проверка epoch на каждый put недопустима. Потерянный refresh лечится следующим (полный снимок). Переполнение system-очереди рассылкой — тема Ф3.3.

**Граница с wire/SHM (Ф3.5):** routing-epoch управляет ТОЛЬКО in-process mp.Queue routing_map. SHM/wire-каналы (`wire.configure`/`wire.teardown`, FrameShmMiddleware) живут отдельным жизненным циклом и пере-issue при switch — ответственность Ф3.5, вне scope этого ADR. `routing.refresh` их не трогает.

**Отклонённые альтернативы:**
- (C) Manager-proxy очереди (сокет-раундтрип на каждый put) — недопустимо на пути кадров.
- Sender-side epoch-check на каждом send — hot-path (см. «Окно гонки»).
- Нести Queue-объекты в refresh — невозможно (`mp.Queue` не пиклится вне inheritance).
- Всегда сажать соседей на hub-relay после restart — все кадры через system-очередь PM (бутылочное горло).

**Последствия:** peer→peer send выжившего процесса после switch/restart доставляется (было — тихо терялось). Наблюдаемость: `relayed_to_hub` (окольная доставка), `routing_epoch`/`routing_refresh_applied` в `introspect.router_stats`. Полный откат к поведению main — двумя флагами (env/конфиг). Диагностический `routing.probe` даёт детерминированное воспроизведение дыры без реального железа.

## ADR-PMM-011: self-reported ready через per-process mp.Event (вне message-loop)

**Статус:** принято
**Дата:** 2026-07-08
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф3.2), f3.2-self-reported-ready.md

**Контекст:** Ребёнок не сообщал PM о завершении `initialize()`. switch-барьер `_wait_started_ready` был death-watch: здоровое переключение ВСЕГДА ждало весь settle-window `start_ready_timeout_s` (дефолт 0.5с), `True` означал «не умер», а НЕ «готов». Boot-барьера не было вовсе — PM выставлял `_system_ready_event` сразу после своего `initialize()`, хотя дети могли ещё инициализироваться (докстринг `system_launcher` прямо выносил это в Ф3.2). Требовалось: switch/boot закрывается по факту готовности, а не по таймеру.

**Жёсткое ограничение (дедлок):** heartbeat/любое IPC-сообщение и `topology.apply` обрабатываются ОДНИМ `message_processor`-потоком PM. Блокирующе ждать IPC-`ready` в барьере НЕЛЬЗЯ — поток заблокировал бы сам себя (комментарий `process_manager_process.py`).

**Решение:** `ready` — НЕ IPC-сообщение, а per-process `multiprocessing.Event`.
- PM создаёт event при спавне (`ProcessRegistry.create_and_register`), кладёт его в bundle `custom["ready_event"]` (inheritance при spawn — легально, как `stop_event`; bundle никогда не ре-сериализуется на стороне PM), хранит ссылку у себя (`_ready_events`, `get_ready_event`).
- Runner ставит event сразу после успешного `initialize()`, ДО `_run_lifecycle` (guard None → фолбэк на death-watch для SRM-mode/старых bundle).
- Барьер (`_wait_processes_ready`, общий для switch/boot/restart) поллит 0.05с: event set → `True` немедленно (ранний выход); процесс мёртв → `False`; живой-без-event на дедлайне → `True` + WARNING «liveness-fallback» (прежнее поведение, mock без event тоже сюда).
- **switch:** `_wait_started_ready` — window `start_ready_timeout_s` (0 → выкл).
- **boot:** `_wait_boot_ready` в `initialize()` PM ПЕРЕД `_system_ready_event.set()` — window `boot_ready_timeout_s` (дефолт 5.0с; 0 → выкл). Это initialize-поток, НЕ message_processor → блокировка допустима. По таймауту система стартует ВСЁ РАВНО (boot не блокировать навсегда) + WARNING.
- **restart:** свежий event на каждый (пере)спавн (новый объект, НЕ `.clear()` — у прежнего инстанса могла остаться ссылка на старый); после start — барьер на один процесс.
- `ready_event` в `_CUSTOM_EXCLUDE_KEYS` монитора (mp.Event не пиклится через Queue при broadcast'е состояния).

**Отклонённые альтернативы:**
- (1) IPC-сообщение `ready` от ребёнка + блокирующее ожидание в барьере — **дедлок** message_processor (heartbeat и topology.apply — один поток).
- (2) Первый heartbeat как признак готовности — тот же дедлок (heartbeat обрабатывается message_processor'ом).
- (3) `ready_event` отдельным Process-аргументом (как stop_event) — рабочий, но лишний позиционный аргумент top-level функции; bundle custom проще и уже несёт connection-данные (inheritance для custom-values так же валиден).

**Последствия:** здоровый switch/boot закрывается по факту готовности, а не по фиксированному settle-window; медленный ребёнок (ML-веса) не ломает boot (liveness-fallback + WARNING). Обратная совместимость: bundle без `ready_event` и mock-реестр без `get_ready_event` → чистый фолбэк на прежнее death-watch поведение (существующие тесты зелёные без правок). Полный откат: `start_ready_timeout_s: 0` (switch-барьер выкл) + `boot_ready_timeout_s: 0` (boot как на main) — event-механика пассивна без потребителей.

## ADR-PMM-012: wire-статусы first-class — re-issue при рестарте + honest broken_wires

**Статус:** принято
**Дата:** 2026-07-08
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф3.5), f3.5-wire-status.md

**Контекст (два независимых SHM-механизма кадров — НЕ путать):**
- **A. generic data-path** (живой поток камеры): `FrameShmMiddleware` в конструкторе
  процесса; receiver берёт `shm_actual_name`/`owner` per-frame из каждого сообщения.
  **Самовосстанавливается** при рестарте (middleware пересоздаётся, имя едет в каждом
  msg) — это территория routing-epoch Ф3.1 (ADR-PMM-010).
- **B. wire.\* абстракция** (PM-управляемые «провода»): статический `FrameShmMiddleware`,
  подключаемый через `wire.configure`, трекается в дочернем `_wire_middlewares`.
  Заводится **ТОЛЬКО из GUI** (`TopologyBridge.connect_wire` → `wire.setup`) — в
  headless-рецепте путь B пуст (`_active_wires == {}`). При рестарте новый инстанс
  рождается с ПУСТЫМ `_wire_middlewares` → провод B висит на мёртвом процессе. Это баг.

`broken_wires` был захардкожен `0` (ProcessMonitor не имел источника истины);
GUI/telemetry не видели оборванных проводов.

**Решение:**
1. **Wire re-issue (путь B).** `ProcessManager._reissue_wires_for(process)` перебирает
   `_active_wires`, где процесс — source или target, и переигрывает `wire.configure`
   **только в перезапущенный инстанс** (роль sender/receiver, сохранённый `shm_config`).
   Партнёр не трогаем: он читает per-message `shm_actual_name` и остаётся валиден.
   SHM-регион owner-scoped и переживает рестарт (`restart_process` зовёт
   `register_process(reuse_queues)`, а НЕ `unregister_process` — SHM не освобождается),
   поэтому переаллокация SHM не требуется. Вызовы: в `restart_process` после
   `_wait_processes_ready`, в `apply_topology` success-ветке после readiness-барьера.
   Ортогонально epoch/ready (Ф3.1/Ф3.2) — инварианты не тронуты. Гейт: конфиг
   `wire_reissue_enabled` (дефолт True).
2. **Honest broken-marking.** `_mark_wires_broken_for(process)` помечает задетые провода
   `status="broken"` ДО пересоздания инстанса (в restart — после `remove_process`; в
   switch — на входе, по snapshot). После успешного re-issue → `"active"`. Даёт
   `broken_wires ≠ 0` в момент разрыва (acceptance).
3. **Реальный broken_wires + system.wires.\*.** `ProcessMonitor._publish_wires` публикует
   per-wire `system.wires.<key>.status` (active/broken/pending) и агрегат
   `system.health.broken_wires`. Провод broken, если `status=="broken"` ИЛИ endpoint
   не `is_alive`. **Liveness — через `ProcessRegistry.is_alive` (OS-факт), НЕ status-снимок
   state-дерева:** после graceful stop/restart монитор не всегда промотирует
   `stopped→running` (whitelist промоушена), из-за чего живой процесс ложно выглядел бы
   мёртвым endpoint'ом и `broken_wires` застревал ≠0.

**Граница A vs B (live-верификация):** «кадры снова идут» после рестарта проверяется
на пути A (`test_routing_epoch_live` — peer→peer доставка после restart; A и так
самовосстанавливается через routing-epoch). Ф3.5-специфику (honest broken_wires +
re-issue провода B) — на **синтетическом** wire (`test_wire_status_live`: `wire.setup`
devices→preprocessor, `process.stop` peer → `broken_wires≥1`, `process.restart` →
re-issue → `0`). Реального B-провода в headless-рецепте нет — не выдумываем.

**Отклонённые альтернативы:**
- Liveness endpoint'ов через status-снимок state-дерева — отвергнут: stale `stopped`
  у живого процесса после restart → ложный broken, acceptance не восстанавливался.
- Переаллокация SHM при каждом re-issue — не нужна: регион переживает рестарт (нет
  `unregister_process`).
- Re-issue `wire.configure` в оба endpoint'а — избыточно: партнёр не терял middleware,
  читает per-message `shm_actual_name`.

**Последствия:** GUI-провода (путь B) восстанавливаются после рестарта/switch (было —
висели на мёртвом инстансе); `broken_wires` честный (≠0 в разрыв, 0 при живой топологии,
а не безусловная константа). Полный откат: `wire_reissue_enabled: false`. Замечание:
монитор оставляет stale `state.status="stopped"` у пере-restart'нутого процесса
(отдельная латентная проблема промоушена статуса) — на broken_wires не влияет благодаря
is_alive-liveness.

**Отказ переключения (C-64).** Пометка `broken` стоит ДО `apply` (п.2 — честность окна
замены), поэтому переключение, которое процессов не тронуло, оставляло живые провода
ложно `broken` до следующего удачного switch. Пометку на «после успеха» не переносим:
окно замены тогда соврёт.

- **Возврат статусов.** Статусы задетых проводов запоминаются перед пометкой
  (`_wire_statuses_for`; провода, уже `broken` или без статуса, не запоминаются —
  возвращать нечего) и возвращаются (`_restore_wire_statuses`) там, где процессы остались
  живыми: отказ ДО исполнения команд (валидация, `BlueprintInvalid`) и успех с пустым
  списком исполненных команд (`has_changes: False`). Возвращается прежнее значение, а не
  `active` (`pending` остаётся `pending`), и только если текущий статус всё ещё `broken`:
  у `status` есть писатель вне исполнителя — отложенная переигровка на потоке
  `ready-gate-<имя>`, её `active` возврат не затирает. Разобранный в окне провод не
  воскрешается, заведённый в окне — не трогается. Сбой самого возврата уходит в журнал и
  не запускает откат живых процессов.
- **Откат с пересозданием.** Если процессы пересозданы откатом (`_rollback_to_snapshot`,
  отказ после части команд или исключение из `apply`), статус честно `broken`: у новых
  инстансов нет `_wire_middlewares`. Откат переигрывает `wire.configure`
  (`_reissue_wires_for`) по именам, чей `start` удался, как success-ветка switch;
  отправка откладывается до готовности ребёнка, ожидания в откате нет, сбой переигровки
  одного имени откат не прерывает. При `pm_stopping` пересоздания нет, провода остаются
  `broken`; при `wire_reissue_enabled: false` нет ни пометки, ни возврата, ни переигровки.
- **Принятая цена.** (а) Имя из `unstoppable` не пересоздаётся и `wire.configure` не
  получает; провод переигрывает партнёр, дальше решает проверка живости монитора. Если
  оба конца провода в `unstoppable`, провод остаётся `broken` до следующего switch.
  (б) При отказе старта одного конца `wire.status` покажет `active` (статус ставит первая
  отправка партнёру), `broken_wires` = 1 (монитор видит неживой конец).
  (в) Сбой отправки `wire.configure` в один конец при успешной отправке в другой даёт
  `active`, `broken_wires` = 0 при живых концах: у конца без конверта middleware нет, монитор
  этого не видит. Причина — статус по первой отправке (`_send_wire_configure`), та же форма
  в success-ветке; вне задачи, строка реестра заведена.
- **Вне задачи.** Откат router-провода покажет `active`, регион мог быть снят:
  `_cmd_wire_setup` выделяет регион только при `transport == "router"`, а
  `_topology_cleanup` снимает SHM владельца; вопрос предсуществующий, та же картина после
  успешного switch. Частичный diff: пометка идёт по всему `snapshot`, переигровка — только
  по запущенным; непересозданный живой процесс остаётся с проводом `broken` (planner с
  таким diff в живой системе нет).

## ADR-PMM-013: Supervisor v2 — окно стабильности, per-process policy, health=failed, fault-injection (2026-07-08)

- **Контекст (Ф3.6/3.7/3.8):** авто-рестарт (ADR-PMM-004) имел ПОЖИЗНЕННЫЙ счётчик
  попыток (`_restart_counts:int`) — редкие краши за всё время системы копились к
  give-up даже у здорового процесса. Политика была ГЛОБАЛЬНОЙ (одна на монитор), нельзя
  включить рестарт точечно. Give-up писал только `state.status="failed"`, а acceptance
  и вкладка «Процессы»/QoS читают `health.status`. И — латентный баг: путь монитор→
  авто-рестарт живьём никогда не гонялся (юнит-тест ловил лишь факт отправки IPC).

- **Решение:**
  1. **Окно стабильности N/T.** `_restart_counts:int` → `_restart_history:list[float]`
     (метки `time.monotonic()` — важна монотонность, не системные часы). `count` = число
     меток В ОКНЕ `RestartPolicy.window_sec`; give-up при `count >= max_retries` в окне.
     Протухшие метки отбрасываются (защита от вечной flap-петли и от преждевременной
     сдачи). `window_sec=0` → пожизненный счётчик как раньше (обратная совместимость).
  2. **Reset при стабильной работе.** `_running_since` (monotonic) — процесс держит
     "running" дольше `window_sec` → `reset_restart_count`. `window_sec=0` → авто-reset
     выключен (осознанный пожизненный счётчик).
  3. **Per-process policy.** `_resolve_policy(name)` резолвит `restart_policy` из
     `ProcessManager._process_configs[name]` (верхний уровень proc_dict, рядом с
     `protected`) — непустой dict перекрывает глобальную `self.restart_policy`, пустой/
     битый → фолбэк на глобальную. Монитор читает live `_process_configs` (как
     `_active_wires` в ADR-PMM-012), без своей копии. Gates `_handle_dead_process`/
     `_check_heartbeat_timeout` тоже резолвят per-process → рецепт включает source/hub
     при выключенной глобальной (дефолт `enabled=False` — прод безопасен).
  4. **Blueprint-канал.** `ProcessConfig.restart_policy` (blueprint) + `ProcessLaunchConfig.
     restart_policy` → `build()` выносит непустой на верхний уровень proc_dict (пустой не
     меняет форму). Рецепт задаёт политику per-process.
  5. **health=failed при give-up.** Give-ветка публикует `processes.<name>.health.status=
     "failed"` + `degraded_reason` + `updated_at` (контракт `process_module/health/schema.py`).
     `state.status` оставлен (обратная совместимость). Не конфликтует с honest
     `broken_wires` Ф3.5 (`system.wires.*` — иное поддерево).
  6. **Fault-injection.** `pid` в `introspect.status` (`os.getpid()` внутри процесса —
     честная наблюдаемость) + `BackendHarness.kill_child(name)` = SIGKILL по pid.
     Постоянная фикстура `test_fault_injection_live` (порт 8783): boot camera_0 с
     per-process policy → SIGKILL → авто-рестарт → новый pid. SIGKILL (crash), а НЕ
     `process.stop` (graceful → exitcode 0 → рестарт не триггерится).
  7. **Фикс self-IPC рестарта.** `_dispatch_due_restarts` слал `type="system"` c обёрткой
     `process.command`, но после регистрации `process.command` как CM-команды (P4.4.1 B2)
     kind-router зовёт CM только при `type="command"` → авто-рестарт молча не срабатывал.
     Теперь монитор шлёт прямую `process.restart` (`type="command"`, форма как
     `build_command_message` — доказанно рабочий driver-путь `test_routing_epoch_live`).

- **GATE G1 (владелец 2026-07-08: ДА).** RestartPolicy включён per-process для source/hub
  (`camera_0` phone_camera/hikvision) в обоих рецептах; gui/devices — protected, монитор
  их и так skip. Митигация рисков прода: give-up виден в health-дереве, окно N/T ловит
  flap, откат = флаг в рецепте.

- **Отклонённые альтернативы:**
  - Копия `_process_configs` в мониторе — отвергнута: live-чтение исключает рассинхрон.
  - Сохранить `process.command`-обёртку (с `type=command`) для self-IPC — отвергнута:
    прямая `process.restart` проще и совпадает с рабочим driver-envelope.
  - Пожизненный счётчик оставить дефолтом — отвергнут: копил give-up у здоровых.

- **Валидация Ф3.8.** Полный boot hardware-рецептов headless невозможен (блок на
  подключении железа — phone gateway/RTSP/robot TCP → `wait_until_ready` timeout, qt
  недоступен). Проверено вместо boot: recipes load + реальный путь сборки base⊕recipe→
  normalize→`BlueprintAssembler.assemble` даёт валидные proc_dict с `restart_policy` на
  camera_0 top-level; сам механизм смерть→авто-рестарт доказан живьём на эквивалентном
  source (`test_fault_injection_live`).

- **Последствия:** супервизор устойчив к flap (окно), включаем точечно (per-process),
  give-up наблюдаем (health), авто-рестарт де-факто работает (фикс type). Откат: убрать
  `restart_policy` из рецептов (или `enabled:false`); `window_sec=0` возвращает пожизненный
  счётчик.

## ADR-PMM-014: Fencing-token — жёсткий барьер против stale от заменённого инстанса (Ф4.2, 2026-07-08)

- **Контекст.** Требование владельца (2026-07-08): у каждого процесса свой id; при смене
  топологии старые процессы не должны вкидывать данные/сообщения в новую. ADR-PMM-010
  ввёл `incarnation`/`epoch`, но применял их лишь к CLEANUP очередей (выживший сбрасывает
  стейл-очередь) и к самому `routing.refresh` (guard `epoch<=last_seen`). Оставалось
  задокументированное ОКНО ГОНКИ: билет, отправленный старым инстансом до пересоздания,
  мог проскочить в handler.

- **Решение.** Fence поверх конверта в receive/send-pipeline (тот же, что реестр
  контрактов Ф4.2). Код фабрик — `message_module/fencing/` ([ADR-MSG-009]
  (../message_module/DECISIONS.md)); здесь — интеграция с routing-epoch и семантика.
  1. **Штамп (send-mw).** Каждый control-plane билет получает `_fence={sender, inc, epoch}`,
     где `inc`/`epoch` — из своей PSR-записи (`routing_incarnation` проставлен при spawn
     в `bundle_builder`; `routing_epoch` растёт с применёнными refresh). Data-plane (кадры)
     НЕ штампуется (горячий путь). Свой incarnation неизвестен → не штампуем (fail-open).
  2. **Дроп (receive-mw).** Билет отбрасывается, если `_fence.inc < PSR[sender].
     routing_incarnation` — прислал СТАРЫЙ инстанс отправителя (его заменил новый с
     incarnation+1). Получатель знает текущий incarnation соседа из `routing.refresh`.
  3. **Проводка** — `BuiltinCommands._register_message_guards` за флагом `FW_FENCE`
     (дефолт ON, откат `FW_FENCE=0`). Счётчик `fence_dropped` в router-stats.

- **КЛЮЧЕВОЙ УРОК (live e2e, как в Ф3.7): дроп по incarnation, НЕ по epoch.** Первая
  реализация дропала по глобальному epoch (`epoch < known`). Юниты зелёные, но
  `test_routing_epoch_live` покраснел: epoch — счётчик поколения ВСЕЙ топологии, растёт
  на любой switch/restart; в переходном окне ТЕКУЩИЙ процесс, ещё не применивший refresh,
  штампует отставший epoch, и получатель с новым epoch ложно дропает его легитимный
  state/telemetry. Incarnation же меняется ТОЛЬКО при пересоздании очередей КОНКРЕТНОГО
  процесса (`_bump_incarnation`: restart-no-reuse `ids_before!=ids_after`, provision при
  switch) → устаревший инстанс отличим точно, текущий (даже отставший по epoch) не
  трогается. Мораль: юнит «сообщение отброшено» ≠ доказательство корректной семантики;
  истину вскрыл только живой прогон с реальной сменой топологии.

- **Композиция с ADR-PMM-010.** Fence — ужесточение epoch-guard'а с одного сообщения
  (`routing.refresh`) до всех control-plane, но по incarnation. Cleanup-очередей остаётся
  (закрывает «очередь мертва»); fence закрывает «старый инстанс ещё шлёт». Два слоя, не
  дубль. `restart-reuse` (incarnation НЕ меняется) корректно НЕ фенсится — сообщения
  старого инстанса летят в ту же переиспользованную очередь, что читает новый.

- **Валидация.** `backend_ctl/tests/test_fencing_live.py` (порты 8790/8791): restart с
  `restart_reuse_queues=false` бампит incarnation `preprocessor` → умирающий старый инстанс
  шлёт heartbeat/state.set с `inc=0` → ProcessManager (знает `inc=1`) дропает (наблюдали
  11 дропов), `fence_dropped>=1` (GREEN); при `FW_FENCE=0` те же билеты проходят
  (`fence_dropped==0`, RED). `routing_epoch_live` зелёный (нет ложных дропов). Юниты:
  `message_module/tests/test_fencing.py` + `process_module/tests/test_message_guards.py`.

- **Последствия / откат.** Жёсткая гарантия «заменённый инстанс не вкидывает в новую
  топологию». Откат — `FW_FENCE=0` (hot-path не затронут ни в каком режиме — data-plane
  не штампуется). Data-plane fence — Ф7 G.4 под флагом; `epoch` остаётся в штампе для
  диагностики и Ф4.9 (StateStore-ревизии — тот же монотонный счётчик).

- **Отклонено:** дроп по глобальному epoch — ложные дропы легитимного control-plane в
  переходном окне (см. урок). Sender-side epoch-check на каждом send для data-plane —
  отвергнут ещё в ADR-PMM-010 (горячий путь кадров).

- **Известная граница (ревью 2026-07-10, PLAUSIBLE; с ADR-PMM-054 касается только отката).** Restart с `reuse_queues=True`
  (дефолт) осознанно НЕ бампит incarnation (`ids_before == ids_after`) — и в edge-случае,
  когда `stop_process` не добил старый инстанс (зомби), два инстанса штампуют ОДИНАКОВЫЙ
  incarnation: fence их не различит. Fence и не помог бы — очереди общие (переиспользованы),
  оба пишут в один канал. Защита от зомби — уровень ProcessTreeGuard/stop-подтверждения
  (topology-switch-hardening: ensure-stopped + подтверждение смерти), не fencing. Фиксируем
  как границу дизайна, чтобы будущий диагноз «stale после restart-reuse» не искал дыру
  в fence там, где её нет.

## ADR-PMM-015: Авто-рестарт ВСЕХ процессов по умолчанию + громкие supervisor-события (Ф4-добор, 2026-07-09)

- **Контекст.** Требование владельца (2026-07-08): конвейер работает только целиком —
  частичная живучесть = ложная надёжность. Сделать ВСЕ процессы автовосстанавливаемыми
  (не только source/hub из G1), а не точечно per-recipe. Механизм Ф3.6 (per-process
  policy, окно N/T, give-up, health) уже готов — включить = в основном конфиг. Риск
  маскировки багов авто-рестартом СНЯТ решением владельца «громко ВСЕГДА»: каждое
  падение/рестарт/восстановление/give-up громко видно, баг не прячется.

- **Решение (две части).**
  1. **Default-on.** PM при отсутствии `restart_policy` в конфиге строит глобальную
     `RestartPolicy(enabled=True)` (было `None`→`enabled=False`). Все non-protected
     процессы без своего рецепт-флага теперь авто-рестартятся. Protected (gui/PM) монитор
     всё равно skip (`_try_auto_restart`); per-process рецепт перекрывает; окно give-up
     Ф3.6 (`max_retries`/`window_sec`) ловит crash-loop. Дефолт `RestartPolicy` dataclass
     остаётся `enabled=False` (юниты с явным `RestartPolicy()` не затронуты). Откат:
     env `FW_AUTORESTART=0` или `restart_policy.enabled` в конфиге.
  2. **Громкие supervisor-события.** `ProcessMonitor._emit_supervisor_event` публикует
     `processes.<name>.supervisor.{event,reason,attempt,at}` в StateStore (GUI/подписчики)
     + громкий лог. События: `crashed` (`_handle_dead_process`), `unresponsive`
     (`_check_heartbeat_timeout`), `restarting` k/N (`_try_auto_restart` план), `gave_up`
     со счётчиком (give-up), `recovered` (`_check_heartbeats` alive-ветка). **Детект
     «recovered» — по ВОЗВРАТУ heartbeat**, не по статус-переходу: `_last_heartbeat`
     сбрасывается при рестарте (`_dispatch_due_restarts`), первый heartbeat нового
     инстанса — однозначный сигнал живости (после рестарта `prev_status="crashed"` не
     проходит промоушен в «running», поэтому статус-переход ненадёжен). Реестр
     `_pending_recovery` (add при план-рестарте, discard при recovered/give-up/forget).

- **Дедуп crash-loop.** Окно give-up само схлопывает всплеск: ≤`max_retries` событий
  `restarting` + одно `gave_up` со счётчиком «N рестартов за Tс», а не поток из десятков
  строк. Отдельный throttle не нужен — это и есть «счётчик, а не 47 строк» из требования.

- **Валидация.** Юниты `test_process_monitor.py::TestSupervisorEvents` (crashed/restarting/
  attempt/gave_up/recovered/forget через реальный StateStoreManager). Live
  `backend_ctl/tests/test_autorestart_all_live.py`: SIGKILL `preprocessor` (non-source, БЕЗ
  per-process policy) → GREEN воскрешение с новым pid + событие `recovered`; RED
  `FW_AUTORESTART=0` → тот же kill НЕ воскрешает (дефолт выключен). Как Ф3.7: юнит «событие
  опубликовано» ≠ доказательство воскрешения по глобальному дефолту — нужен живой kill.

- **Последствия.** Все процессы живучи по умолчанию, каждый переход громко наблюдаем
  (state-путь → GUI; в Ф5 заберёт ObservabilityHub-панель, Ф5.15/5.16). Chain-level health
  (агрегат «конвейер здоров/деградировал» + факт что данные ТЕКУТ) — Ф5. Нюансы (потеря
  in-memory состояния при рестарте ML/калибровки; лавина при смерти общей зависимости →
  `depends_on` 3.9) — оставлены на Ф5. Откат — `FW_AUTORESTART=0`.

- **Отклонено:** dev/prod-флаг авто-рестарта (владелец: «громко ВСЕГДА» вместо тихого prod —
  наблюдаемость важнее приглушения). Смена дефолта `RestartPolicy.enabled` на уровне
  dataclass — отвергнута (сломала бы юниты с явным `RestartPolicy()`); флип на уровне
  композиции PM изолирован и env-откатен.

## ADR-PMM-016: SystemBlueprint/ProcessConfig/Wire переехали в topology/ (C6 c)

**Статус:** принято
**Дата:** 2026-07-11
**Refs:** plans/2026-07-06_constructor-master/c6-pipeline-engine-design.md §1.4/§5(c), docs/audits/2026-07-10_module-responsibility-duplication-map.md (реверс PM→generic.blueprint)

**Контекст:** `SystemBlueprint`/`ProcessConfig`/`Wire` — чертёж ВСЕЙ системы (много процессов + wires), но физически жил в `process_module/generic/blueprint.py` — модуле ОДНОГО процесса. Систему собирает `process_manager_module` (оркестратор), и он уже импортировал `generic.blueprint` напрямую (`process_manager_process.py:835`, `tests/conftest.py`) — ФАКТИЧЕСКИЙ реверс-паттерн «PM лезет во внутренности чужого модуля за системным артефактом», отмеченный аудитом. Предусловие снято C6 рычагом 1: `ProcessConfig.extras` развязал перенос топологии от переноса домена.

**Решение:**
1. `blueprint.py` → новый подпакет `process_manager_module/topology/blueprint.py` (git mv, история сохранена). Дом — оркестратор системы. Отдельный подпакет (не слияние с `process/topology_manager.py`): topology_manager — runtime-логика ПРИМЕНЕНИЯ топологии, blueprint — schema-модель (SchemaBase), разные ответственности.
2. Импорты перенесённого файла: `port`/`registry`/`generic_process_config` → `...process_module.*` (framework-internal L9→L8: process_manager_module → process_module разрешено, это НЕ реверс правила №9, которое про framework→Services/Plugins/prototype). `GenericProcessConfig`/`PluginConfig` (per-process конфиг) ОСТАЛИСЬ в `process_module`.
3. `process_manager_process.py:835` — реверс-импорт `generic.blueprint` заменён на `topology.blueprint` (причина переноса устранена).
4. Back-compat: `process_module/generic/blueprint.py` — переходный ре-экспорт-шим. Пакетный re-export в `generic/__init__.py` СНЯТ (создавал runtime-цикл generic→topology→plugins→generic; 0 импортёров символов из пакета generic, только из `.blueprint`-подмодуля). Все call sites (framework + prototype, ~13 файлов) мигрированы отдельными follow-up коммитами на `topology.blueprint`; `grep generic.blueprint` в коде вне шима = 0.

**Отклонения от дизайна:** нет (дизайн-дефолт Q3 — `topology/blueprint.py` — принят).

**Последствия:**
- Системный артефакт живёт у своего владельца (оркестратора); реверс-паттерн PM→внутренности process_module снят.
- `process_manager_module` импортирует `process_module` (L9→L8) для per-process конфига — прямой разрешённый framework-internal путь, а не «лазание внутрь».
- sentrux: quality 7086→7089, dsm above_diagonal=0 (clean layering), check_rules 0 нарушений — шим-ребро process_module.generic.blueprint→process_manager не флагается как цикл/реверс.
- Reversible: yes — git mv обратим; шим снимается, когда владелец подтвердит, что переходный период закрыт. Risk: medium — широко трогает порядок импортов, runtime-цикл разрешён декаплингом generic/__init__ (оба порядка импорта проверены, framework 3909 + prototype зелёные).

## ADR-PMM-017: join/inspector — структурный вывод из wires вместо hoist из metadata (Ф4.7, 2026-07-12)

**Статус:** принято
**Дата:** 2026-07-12
**Refs:** plans/2026-07-06_constructor-master/plan.md (Ф4.7), `topology/blueprint.py::SystemBlueprint.infer_missing_collectors`, plans/topology-port-join.md (п.7: `Port.join`, C-16/C-17; п.8: C-22; п.9: C-25; п.10: C-28)

**Контекст:** GUI при сохранении рецепта кладёт `inspector` под `metadata` (домен-entity `Process` не имеет типизир. поля `inspector` → `_fold_extra_into_metadata` сворачивает туда), а бэкенд читает `ProcessConfig.inspector` (прямой ключ). До Ф4.7 разрыв чинил `_hoist_inspector_from_metadata` — raw-dict хак в `launch.py::unwrap_recipe`, поднимавший `inspector` из `metadata` в прямой ключ ДО `SystemBlueprint.model_validate` (`extra="ignore"` иначе молча роняет всю `metadata`). Хак — чистое перемещение поля: не знал ПОЧЕМУ узлу нужен join, не проверял его против графа, был вшит в один конкретный loader (`unwrap_recipe`), а не в сам сборщик (`BlueprintAssembler`).

**Решение:**
1. **Правило.** Процесс получает `{mode: join, inputs, primary}` автоматически, если получает REQUIRED-порт(ы) (`Port.optional is False`) от **≥2 разных процессов-источников** (считаем процессы, не wires/порты — один источник может слать несколько полей одним item, см. docstring `infer_missing_collectors`). Опциональные порты (триггеры/best-effort сигналы) в счёт не идут — иначе false-positive join там, где раньше был legitimate fanin (живой пример: `layout`/`points` — 2 источника, но входы optional → остаются fanin). **Уточнено п.7:** «REQUIRED» заменено на `Port.effective_join` (по умолчанию `not optional`; `join=True` включает и необязательный вход).
   - **Граница правила:** это НЕОБХОДИМОЕ структурное условие «нужна корреляция по seq_id», но не гарантия семантической полноты — правило не знает, ПОЧЕМУ вход required, только ЧТО он required у ≥2 источников.
2. **Escape-hatch: явный `collector` отключает вывод.** Прямой typed-ключ `inspector` ИЛИ `extras["collector"]` на процессе — приоритетнее и вывод из wires НЕ применяется (`infer_missing_collectors` проверяет это первым, до подсчёта источников). Выразительность fanin НЕ отрезана: легитимный multi-source fanin (например, узел с несколькими required-источниками, которым НЕ нужна join-корреляция, а нужен именно fanin) обязан объявить `inspector: {mode: fanin}` явным прямым ключом в рецепте — тогда структурный вывод не сработает.
3. **Известный edge (a): тег входа = source-порт, совпадает с runtime `data_type` только по конвенции.** Тег входа берётся из имени SOURCE-порта wire (`item.setdefault("data_type", "frame")`, конкретные плагины переопределяют своим output-портом — `line_filter.overlay`), а не из target-порта получателя (см. `center_crop.trigger_in` ← источник `line_filter.overlay`, тег "overlay"). Это работает, ПОТОМУ ЧТО в кодовой базе действует конвенция «имя output-порта плагина == emitted `data_type`» — конвенция, не проверяемый инвариант. Плагин, чей output-порт называется иначе, чем `data_type`, который он реально ставит в item (например порт `"mask"`, но `item["data_type"] = "overlay"`), даст **расхождение** `inputs` ↔ реальная корреляция: `JoinInspectorManager` будет ждать `data_type`, который никогда не придёт под этим именем → вторичный вход НЕ сольётся. Деградация — НЕ крэш: по `timeout_sec` join эмитит то, что успел собрать (как минимум `primary`), т.е. молчаливый passthrough одного primary-входа вместо полного join — тот же класс тихой деградации, который Ф4.7 должен был устранить для «правильно расположенного» `inspector`, но здесь источник иной (несоблюдение конвенции именования портов у плагина, а не расположение поля в рецепте).
4. **Известный edge (b): два источника с одинаковым тегом → join с ОДНИМ входом.** Если оба источника, feeding один target, дают ОДИНАКОВЫЙ тег (например, две камеры, у обеих source-порт `"frame"` — дефолт `data_type`), `unique_tags` схлопывается в один элемент (`{"frame"}` после `set()`). Узел всё равно получает `mode: join` (≥2 процессов-источников), но `inputs=["frame"]` — `JoinInspectorManager` эмитит, как только ПЕРВЫЙ прибывший item даёт `data_type="frame"`, не дожидаясь второго источника. **Это меняет runtime-поведение относительно прежнего дефолта:** раньше (без explicit inspector) такой узел был plain fanin — каждый item от каждого источника форвардился независимо, без seq_id-буферизации/ожидания. Теперь — join с вырожденным `inputs`, который ждёт (до `timeout_sec`) хотя бы один item с тегом `"frame"`, что по факту ближе к "любой из двух" вместо "оба". Митигация — тот же escape-hatch (п.2): рецепт с двумя одноимённо-тегированными источниками, которому НУЖЕН честный fanin, обязан объявить `inspector: {mode: fanin}` явно.
5. **Escape-hatch должен переживать GUI round-trip: `inspector` едет через `extras`, не `metadata` (AU-2, 2026-07-12).** Escape-hatch из п.2 работает, только если явный `collector` доезжает до `SystemBlueprint` как прямой typed-ключ ИЛИ `extras["collector"]`. Домен-entity редактора (`multiprocess_prototype/domain/entities/process.py::Process`, `extra="forbid"` + `_fold_extra_into_metadata`) НЕ типизирует `inspector` и раньше сворачивал плоский `inspector:` в `metadata` — а `infer_missing_collectors` читает `metadata.inspector` только как источник ТОНКОЙ НАСТРОЙКИ (`timeout_sec`/…); `mode`/`inputs`/`primary` авторитетны из wires (п.3). Следствие: первый же GUI-save стирал авторитетность ручного `{mode: fanin}`, и узел деградировал в структурный вывод. **Фикс:** домен-entity `Process` получил typed-поле `extras` (симметрия `ProcessConfig.extras`, ADR-PM-014/рычаг C6a) и роутит framework-shorthand ключи (`inspector`/`source_target_fps`/`io_peek`) в `extras`, а не `metadata` — так `inspector` переживает `to_dict`/`from_dict` и остаётся escape-hatch'ем (`_EXTRAS_SHORTHAND_KEYS`, приоритет явного `extras`/`metadata` + conflict-warning). **Задокументированная деградация случая (б):** legacy-рецепт с `metadata.inspector: {mode: join}` на узле БЕЗ структурного join (< 2 required-источников — напр. один required + optional-порты) тихо остаётся `fanin`: вывод не срабатывает, а тонкая настройка подмешивается только внутри join-ветки, поэтому `mode` из `metadata` теряется целиком. `metadata`-mode НЕ авторитетен ни при наличии, ни при отсутствии структурного join — это граница, не баг; митигация — перенести `inspector` в прямой ключ/`extras` (после фикса AU-2 GUI делает это сам). **Escape-hatch = только конфиг с `mode` (F2, итер.2):** явный `collector` (typed ИЛИ `extras`) отключает вывод, ТОЛЬКО если содержит `mode`; mode-less конфиг (напр. `{timeout_sec: 5}`) трактуется как ТОНКАЯ НАСТРОЙКА — вывод `mode/inputs/primary` из wires срабатывает, а прочие ключи подмешиваются поверх skeleton (так же, как legacy `metadata.inspector`). Иначе mode-less inspector, доехавший через `extras`, молча гасил бы join, а фабрика падала в `fanin`-фоллбэк. **Симметрия для `restart_policy` (F1, итер.2):** `restart_policy` — четвёртое `_pick`/typed-поле `ProcessConfig`, читаемое framework ТОЛЬКО как typed (не из `extras`), поэтому в домен-`Process` оно добавлено отдельным typed-полем (как `chain_targets`), а НЕ в `_EXTRAS_SHORTHAND_KEYS` — иначе плоский `restart_policy` сворачивался бы в `metadata` и молча отключал per-process авто-рестарт при boot после GUI round-trip. **Уточнено п.7:** `metadata.inspector`/`metadata.collector` — deprecated; читаются как прежде, но с предупреждением в лог.
6. **Известный edge (в): источник с ДВУМЯ РАЗНЫМИ тегами → берётся ОДИН тег на весь источник (AU-3, follow-up В1 аудита, 2026-07-12).** Если ОДИН источник шлёт ≥2 РАЗНЫХ source-порта одному target (например, живой `circle_detector` → `circle_draw.frame` + `circle_draw.detections` в `hikvision_letter_robot.yaml` — один и тот же кадр, два параметра соседнего плагина), тег на этот источник берётся ОДИН ("frame"-приоритет, иначе первый по алфавиту), а не по числу его target-портов — второй тег ("detections") в `inputs` не попадает. **Рассмотрена и отвергнута** группировка "1 источник = N тегов по числу target-портов, которые он кормит": она структурно неотличима от легитимного "несколько полей ОДНОГО item на разные параметры соседнего плагина" — граф `wires` не хранит информацию "это один runtime item или два независимых потока с разным timing"; попытка развести эти случаи по target-порту сломала бы живой `hikvision_letter_robot` (`circle_detector`→`circle_draw` — тест `test_build_characterization.py::test_build_matches_snapshot[hikvision_letter_robot]` и `test_join_inspector_from_wires.py::test_draw_inspector_equals_former_hoist_result` оба фиксируют текущий коллапс в один тег как корректный). Митигация — тот же escape-hatch (п.2): источнику, реально дающему ДВА независимых потока, нужен явный `collector` с полным списком `inputs`.
7. **`Port.join`: вход объявляет участие в join отдельно от `optional`; `metadata` deprecated; C-17 — громкая ошибка (C-16/C-17, 2026-10-21).** Контекст: `7e1640c97` сделал `overlay_draw.overlay` необязательным (`optional=True`), п.1 перестал считать его join-источником, и у `draw` в `hikvision_letter_robot` остался один источник — join не выводился, рантайм получал fanin вместо корреляции кадра с оверлеем. Корень: `Port.optional` значил и «может быть не подключён», и неявно «не участвует в join». Решение владельца (2026-10-21): (а) `Port.join: bool | None = None` и свойство `Port.effective_join` = `join`, если оно задано, иначе `not optional`; `optional` описывает только подключение. Умолчание `None` сохраняет поведение всех нынешних плагинов; явно `join=True` ставит только `overlay_draw.overlay`. (б) Подсчёт источников (`SystemBlueprint._joining_sources`) идёт по `effective_join`; им пользуются и `infer_missing_collectors`, и `check()`. Порог ≥ 2 источников и теги (п.3, п.4, п.6) не меняются. (в) `metadata.collector`/`metadata.inspector` — deprecated: читаются как раньше (тонкая настройка `timeout_sec`/…), при непустой секции `infer_missing_collectors` пишет одно предупреждение на процесс за вызов (значение `metadata` в текст не попадает; `check()` не предупреждает). Штатное место — process-level `collector: {timeout_sec: …}` без `mode`, join выводится из портов; рецепты не задают `mode`/`inputs`/`primary`. (г) **C-17.** Если `metadata.<ключ>.mode == "join"`, а эффективный mode процесса не `join` (явный collector задаёт иной mode, например `fanin`, либо join-источников < 2), `check()` возвращает ошибку с именем процесса. Эффективный mode не зависит от того, вызывался ли `infer`. Обе секции, `metadata.collector` и `metadata.inspector`, проверяются независимо: `mode: join` в любой из них (в том числе при непустой другой секции) даёт ошибку, не более одной на процесс, с именем ключа (при обеих — `collector`). **Частичная отмена отклонённой альтернативы** «ошибка валидации вместо тихой деградации»: для случая `metadata.mode=join` при невыведенном join тихая деградация в fanin больше не допускается — владелец принял громкую ошибку; для остальных неоднозначных случаев (тег-коллизия п.4 и др.) альтернатива остаётся отклонённой. Каталог плагинов (`catalog.plugins`) отдаёт `join` каждого порта; `introspect.plugins` не менялся. **Уточнено п.8:** mode-less `collector` (process-level) при < 2 join-источниках — тоже громкая ошибка `check()` (C-22).
8. **C-22: `collector` без `mode` при невыведенном join — ошибка `check()` (2026-10-21).** Решение владельца (2026-10-21, «да» на формулировку): «`collector` без `mode` = тонкая настройка выведенного join; join не выведен — ошибка `check()` с подсказкой; настройка fanin — только с явным `mode: fanin`». Владелец: «Не забываем что рецепты у нас универсальная вещь» — правило живёт во framework и действует для рецептов любого приложения. Контекст: `collector: {timeout_sec: …}` без `mode` у процесса, где join не вывелся (например, удалили провод), молча давал fanin с таймаутом — тонкая настройка терялась без следа. Решение: `SystemBlueprint.check()` (метод `_modeless_collector_errors`, после проверки C-17) возвращает по одной ошибке на процесс, у которого явная секция (typed `collector`, `extras.collector`, легаси `extras.inspector`; общий helper `_explicit_collector` — им же пользуются `infer_missing_collectors` и C-17) непуста, не содержит `mode` (нет ключа, `None`, `""` — как в escape-hatch п.2/п.5) и число join-источников (`_joining_sources`, п.7) < 2. Текст называет процесс, ключ секции (`collector` или `inspector`), ключи секции (без значений), число источников и лечение: вход, участвующий в join, объявляет `Port(join=True)` и подключён проводом; настройка fanin — `{mode: fanin, …}`; иначе секцию удалить. Эффективный режим тот же, что в п.7: явный `mode` секции, иначе `join` при ≥ 2 источниках; результат не зависит от того, вызывался ли `infer`. Проверка в `check()`, не в `check_structure()` (тот не зависит от PluginRegistry, а `_joining_sources` зависит). Порог ≥ 2, теги и вывод (п.3, п.4, п.6) не меняются. `metadata.collector`/`metadata.inspector` (deprecated, п.7) это правило не задевает — их неприменённую настройку ловит отдельное правило п.10 (C-28). **Частичная отмена отклонённой альтернативы** «ошибка валидации вместо тихой деградации»: для случая mode-less `collector` при < 2 join-источниках тихая деградация в fanin больше не допускается — владелец принял громкую ошибку; для остальных неоднозначных случаев (тег-коллизия п.4 и др.) альтернатива остаётся отклонённой. **Последствие:** рецепт вне репозитория с mode-less настройкой fanin при < 2 источниках перестаёт собираться; лечение — `mode: fanin` (подсказка в тексте ошибки).
9. **C-25: точка в `process_name` — ошибка `check()` и `check_structure()` (2026-10-25).** Решение владельца (2026-10-25, вариант Б): «точка — разделитель адреса», громкая ошибка вместо поддержки имён с точкой. Причина — контракт адресации framework: `message_module/addressing/address.py` (`SEPARATOR = "."`) — первый сегмент адреса всегда процесс, доставка между процессами идёт по `process_of(target) = address[0]`; процесс `draw.a` роутер не адресует (`process_of("draw.a") == "draw"`), а блюпринт при этом считал `draw.a` отдельным процессом — дефект C-25: `_joining_sources` пропускал провод в `draw.a.…` (адрес из четырёх частей, join не выводился), бюджет «в полёте» и граф циклов относили его к `draw`. Второе основание — пути StateStore `processes.<имя>.…` режутся точкой. Решение: `SystemBlueprint._dotted_process_names` (одна ошибка на процесс; не зависит от `PluginRegistry`) вызывается первым после `_duplicate_process_names` в обоих гейтах — `check()` (boot/switch) и `check_structure()` (Save/load-gate GUI). Текст называет процесс, причину, имя, как его прочтёт роутер, пример переименования и этот пункт. Прочие разборы `split(".")` в `blueprint.py` (бюджет «в полёте», `_unaddressable_chain_targets`, циклы) при запрете точки корректны и не менялись; комментарий `check()` про «имя процесса может содержать точку» заменён. Процесс с точкой судит только C-25: C-17, C-22 и C-28 его пропускают (иначе к ошибке C-25 добавилась бы ложная «join-источников: 0»). Известный каскад со стороны источника: провод от процесса с точкой (`s2.x` → `P`) `_joining_sources` не засчитывает, и приёмник `P` без точки может получить вторую ошибку C-17/C-22/C-28 с заниженным числом источников; после переименования источника она уходит. Рецептов с точкой в репозитории 0 (46 YAML с `processes`, прогон по `git ls-files *.yaml *.yml`; сборка всех 22 рецептов `multiprocess_prototype/recipes/*.yaml` проходит). **Последствие:** рецепт вне репозитория с точкой в имени процесса перестаёт собираться и сохраняться; лечение — переименовать процесс (и адреса в `wires`/`chain_targets`).
10. **C-28: `metadata.collector`/`metadata.inspector`, которые не применяются, — ошибка `check()` (2026-10-25).** Решение владельца (2026-10-21, через координатора: «да — ошибка `check()`, как C-22» — ничего не терять молча; рецепты универсальны) и вариант (б) (координатор по поручению владельца, 2026-10-25): **любая непустая неприменённая секция — ошибка, `{mode: fanin}` тоже.** Причина выбора: правило «ошибка только при потере настройки» опиралось бы на умолчание fanin — сменится умолчание, и `{mode: fanin}` начнёт теряться молча; плюс одно место настройки вместо двух. Контекст: п.7(в) оставил `metadata.<ключ>` читаемой, но `infer_missing_collectors` подмешивает её не-структурные ключи только при ≥ 2 join-источниках и явной секции без `mode`; иначе настройка молча пропадала. Условие применения (факт кода): `n >= 2` join-источников и `mode` явного collector (typed/`extras`, обе формы ключа — `_explicit_collector`) ложен или равен `"join"`. Равенство `"join"` нужно, чтобы результат не зависел от `infer`: после него выведенный join выглядит как явный `mode: join`. `SystemBlueprint._unapplied_metadata_errors` (в `check()` после `_modeless_collector_errors`; `check_structure()` не затрагивает, как п.8) даёт по одной ошибке на процесс, у которого секция (`_legacy_metadata_section`: `collector`, затем `inspector`; непустой dict) не применяется. Текст называет процесс, ключ, ключи секции (без значений; значение `mode` явного collector — только в причине: `mode=fanin`), причину (`join не выведен (join-источников: n, нужно ≥ 2)` либо `явный <ключ> задаёт mode=<mode>`) и лечение `collector: {<k1>: …, <k2>: …}`. **Исключение C-17:** процесс, по которому `_metadata_join_errors` (п.7(г), `metadata.<ключ>.mode=join`) уже вернул ошибку, второй ошибки не получает (исключение по имени процесса, эффективный режим не пересчитывается). Предупреждение deprecated в `infer` не менялось; `infer` читает легаси-секцию тем же `_legacy_metadata_section` (раньше truthy не-dict `metadata.collector` прятал от `infer` валидную `metadata.inspector`, а проверка её видела). **Затенение (C-28.2).** `infer` применяет одну секцию — `metadata.collector`, затем `metadata.inspector`; при ≥ 2 join-источниках непустая dict-секция `metadata.inspector` рядом с применённой `metadata.collector` теряла ключи молча. Теперь это ошибка о `metadata.inspector` с причиной «затенена metadata.collector (сборка применяет одну секцию: collector, затем inspector)», но только по ключам, которые `infer` подмешал бы: `lost` — ключи `inspector` вне `_STRUCTURAL_COLLECTOR_KEYS` (`mode`, `inputs`, `primary`; константа — единый источник для `infer` и затенения). Структурные ключи `infer` отбрасывает и из применённой секции, поэтому `inspector: {mode: join}` рядом с `collector` ничего не теряет и ошибки не даёт (как одиночная `inspector: {mode: join}`). Ошибка при непустом `lost`; `ключи:` и подсказка перечисляют ключи `lost`, хвост «Штатно» тот же. Порядок проверки в `_unapplied_metadata_errors`: пустая секция — пропуск; исключение C-17 по имени процесса — пропуск; секция применяется — проверка затенения — пропуск; иначе прежняя ошибка (одна ошибка на процесс). При < 2 источниках затенение не сообщается: ошибка про `metadata.collector`, а после её лечения `inspector` станет основной секцией и получит свою. Текст ошибки собирает общий helper `_unapplied_metadata_text`. **Известная граница:** явный пользовательский `collector: {mode: join, …}` при ≥ 2 источниках плюс `metadata`-настройка — секция не применяется, но ошибки нет (после `infer` неотличимо от выведенного join). Тот же случай при обеих непустых секциях `metadata`: не применяется ни одна; ошибка есть только про затенённую `metadata.inspector` (при непустом `lost`), и её причина («затенена metadata.collector») неточна; про `metadata.collector` ошибки нет — это та же граница, что и с одной секцией. Условие `not mode` вместо `not mode or mode == "join"` не годится: результат начал бы зависеть от `infer`. Вне правила: `metadata.<ключ>.mode=fanin` при ≥ 2 источниках без явного collector (вывод даёт join — противоречие, а не потеря; открыто для владельца); структурные ключи `inputs`/`primary` в `metadata` при ≥ 2 источниках (вывод их не подмешивает — противоречие, как `mode=fanin`, а не потеря). Рецептов с непустой `metadata.collector`/`metadata.inspector` в репозитории 0. **Частичная отмена отклонённой альтернативы** «ошибка валидации вместо тихой деградации» — для неприменённой `metadata`-настройки. **Последствие:** рецепт вне репозитория с такой секцией перестаёт собираться; лечение — перенести ключи в process-level `collector` (в тексте ошибки) и удалить `metadata.<ключ>`.

**Отклонённые альтернативы:**
- **Оставить `_hoist_inspector_from_metadata`.** Отвергнуто: (1) чинил СИМПТОМ (метаданные не там), не делал join самопроверяющимся свойством графа — рецепт без ЛЮБОЙ inspector-декларации (ни прямой ключ, ни metadata) молча оставался fanin, хотя wires однозначно требовали join; (2) жил в `launch.py::unwrap_recipe` — прототип-специфичном raw-dict loader'е, ВНЕ `BlueprintAssembler` (framework-чистого сборщика) — корректность зависела от того, что КАЖДЫЙ путь построения blueprint dict (boot, switch/hot-apply, будущие вызовы) не забудет вызвать именно эту функцию первой; assembler же гарантированно проходит через `SystemBlueprint.model_validate` независимо от вызывающей стороны; (3) чистое перемещение поля — не сверялось с графом wires, поэтому устаревший/неверный `metadata.inspector` (например, после правки топологии без пересохранения GUI) тихо переживал бы рассинхрон с реальными связями сколь угодно долго; структурный вывод самокорректируется при каждой сборке.
- **Дропать неоднозначные случаи (например, тег-коллизию п.4) с ошибкой валидации вместо тихой деградации.** Отвергнуто для Ф4.7: усложнило бы `check()` эвристикой «это плохой join или нормальный» без доп. данных от рецепта; эскейп-хетч (явный `collector`) уже даёт автору рецепта детерминированный способ обойти вывод. Зафиксировано как известная граница (п.4), не как TODO — если понадобится строгая валидация, это отдельная задача. **Частично отменено п.7:** для случая `metadata.<ключ>.mode=join` при невыведенном join `check()` теперь даёт ошибку (C-17). **Частично отменено п.8:** то же для mode-less `collector` при < 2 join-источниках (C-22).

**Последствия:** join — структурный факт графа wires, не зависящий от того, куда/попал ли вообще `inspector` в рецепт; `_hoist_inspector_from_metadata` удалён (не закомментирован). Оба известных edge (п.3/п.4) — не баги, а задокументированные границы конвенции «имя source-порта == data_type»; выход за них требует явного `collector` в рецепте. Полный откат — не предусмотрен отдельным флагом (в отличие от ADR-PMM-010/014/015): вывод чисто аддитивен (срабатывает только при ОТСУТСТВИИ явного `collector` с `mode`; mode-less секция — тонкая настройка, п.5/п.8), откат для конкретного узла — явно объявить `collector` с `mode` в рецепте. П.8 (C-22): рецепт с mode-less `collector` при < 2 join-источниках перестаёт собираться; лечение — `mode: fanin` или удалить секцию. П.9 (C-25): рецепт с точкой в `process_name` перестаёт собираться и сохраняться; лечение — переименовать процесс. П.10 (C-28): рецепт с неприменённой `metadata.collector`/`metadata.inspector` перестаёт собираться; лечение — перенести ключи в process-level `collector`.

## ADR-PMM-018: boot-порядок процессов по depends_on (readiness-волны, Ф5 3.9, 2026-07-26)

**Статус:** принято
**Дата:** 2026-07-26
**Refs:** plans/depends-on-readiness.md, plans/2026-07-06_constructor-master/plan.md (Ф5 3.9), `process/process_manager_process.py::_create_processes_from_config`

**Контекст:** до Ф5 3.9 все дочерние процессы стартовали на boot одной кучей (порядок dict), затем единый барьер `_wait_boot_ready` ждал ready всех разом. Для supervision-tree (Ф8) нужен порядок: зависимый процесс не должен стартовать раньше готовности апстрима (`camera_0` → `seg` → …).

**Решение:**
1. **Поле `depends_on: list[str]`** на `ProcessConfig` (blueprint) и `ProcessLaunchConfig` (launch); проброс на верхний уровень `proc_dict` по образцу `restart_policy` (пустой список не кладётся — форма proc_dict не меняется). Проверено, что доходит до реального launcher прототипа (`build_headless_launcher` → proc_dict[seg].depends_on).
2. **Старт волнами.** `_plan_boot_waves` строит граф из `depends_on`, топосорт Kahn (`_compute_boot_waves`) на волны; внутри волны — исходный порядок dict. Перед волной >0 — гейт `_wait_processes_ready(upstreams, boot_ready_timeout_s, "boot-deps")` только по РЕАЛЬНО стартовавшим апстримам (`d in started`).
3. **Best-effort, boot не блокируется никогда.** Цикл в графе → ERROR + плоский фолбэк (прежнее поведение). Ребро на несуществующий/сам-на-себя процесс → WARNING + отброшено. `boot_ready_timeout_s=0` → волны сохраняются (порядок), ожидание не зовётся. Подтверждённо не-ready апстрим → зависимый стартует ВСЁ РАВНО, но с WARNING уровня гейта (не глотаем сигнал). Худший случай задержки boot — `(волн−1)·timeout`.
4. **Feature-флаг `FW_DEPENDS_ON_BOOT_ORDER`** (default ON, инертен без `depends_on` в рецепте; env `=0` → плоский старт).

**Границы:** `depends_on` учитывается ТОЛЬКО на boot-пути (`_create_processes_from_config`); switch/hot-apply/replace_blueprint/restart_process его не переупорядочивают — там ключ едет в bundle ребёнка как инертный (как `restart_policy`). Динамический ре-order при hot-apply — отдельная задача.

**Отклонённые альтернативы:** гейтить каждую волну по ВСЕМ ранее стартовавшим (проще, но ждёт несвязанных сиблингов) — отвергнуто в пользу точечного ожидания только своих апстримов. Блокировать boot при не-ready апстриме — отвергнуто (boot не должен виснуть; сигнал отдаётся WARNING'ом).

**Последствия:** аддитивно; без `depends_on` поведение бит-в-бит прежнее (порядок dict, барьер `_wait_boot_ready`). Reversible: yes — env `FW_DEPENDS_ON_BOOT_ORDER=0`. Risk: low — новый путь активируется только при наличии `depends_on` в рецепте.

## ADR-PMM-019: exponential backoff + jitter авто-рестарта (В5 NEW-6a, 2026-07-26)

**Статус:** принято
**Дата:** 2026-07-26
**Refs:** plans/supervisor-backoff-jitter.md, plans/current-path/plan.md (В5 NEW-6), `monitor/process_monitor.py::_compute_backoff`, `core/restart_policy.py`

**Контекст:** backoff авто-рестарта был фиксированным (`policy.backoff_sec`) — при crash-loop это N рестартов подряд с одинаковой паузой (нагрузка на систему не спадает), а одновременный рестарт группы процессов даёт thundering herd.

**Решение:**
1. `RestartPolicy` (+ backward-safe дефолты): `backoff_mode: Literal["fixed","exponential"]="fixed"`, `backoff_max_sec=60.0`, `backoff_jitter=0.0`. Literal (не str): опечатка → ValidationError → `_resolve_policy` падает на глобальную политику с WARNING, а не молча в fixed.
2. `_compute_backoff(policy, attempt, rand=None)` — чистый staticmethod: fixed → `backoff_sec`; exponential → `min(backoff_sec*2**min(attempt-1,63), backoff_max_sec)` (clamp показателя от OverflowError); jitter → множитель `[1-j,1+j]` (clamp `j∈[0,1]`), финал `max(0.0, base)`. `rand`-инъекция для детерминизма тестов.
3. Подключён в `_try_auto_restart` (`attempt=count+1`, count = рестарты в окне); одно значение питает `_pending_restarts` и `_recovery_deadline` (=pending+heartbeat_timeout+5 — gap постоянен, watchdog H3 растёт вместе с backoff, ложного истечения нет).

**Известная граница (эрозия окна give-up):** exp-пауза расходует то же окно `window_sec`, в котором считается `max_retries`. При `backoff_max_sec ≈ window_sec/max_retries` старые метки протухают быстрее, чем счётчик дойдёт до лимита → `gave_up` может не наступить (throttled crash-loop без терминала). Дефолты (`max_retries=3`, 2/4/8с) безопасны; при exponential держать `backoff_max_sec << window_sec/max_retries`. Полное решение (экспонента от consecutive-failure счётчика, сбрасываемого по recovered) — NEW-6b. Задокументировано в docstring `RestartPolicy`.

**Последствия:** аддитивно; дефолт (fixed, jitter=0) = прежнее детерминированное поведение бит-в-бит. Reversible: yes — рецепт не задаёт `backoff_mode` → fixed. Risk: low. Джиттер на `random` (не крипто, `# nosec B311`).

## ADR-PMM-020: OTP-стратегии супервизии — группы + rest_for_one/one_for_all (В5 NEW-6b, 2026-07-26)

**Статус:** принято
**Дата:** 2026-07-26
**Refs:** plans/supervisor-strategies.md, `monitor/process_monitor.py::_resolve_restart_set/_cascade_restart/_escalate_group_giveup`

**Контекст:** супервизор был плоским (`one_for_one`): рестартовал только упавшего. Зависимые оставались ЖИВЫМИ, но без апстрима — молчаливая деградация конвейера (`camera_0` умер → `seg`/`lines` крутят пустоту). Ф8 (supervision-tree) требует каскадных стратегий.

**Решение:**
1. **Группа = тег, не иерархия.** `ProcessConfig.supervision_group: str` (одно имя = одна группа) → верхний уровень `proc_dict`. Отвергнута отдельная сущность «supervisor node с детьми»: тег + уже существующий граф `depends_on` (3.9) дают ту же выразительность без новой оси конфигурации.
2. **Порядок каскада — из `depends_on`** (`_topo_order`, Kahn; цикл не роняет каскад, остаток идёт как есть). Переиспользование графа 3.9 вместо второго списка «порядок в группе».
3. **`RestartPolicy.strategy: Literal["one_for_one"(деф),"rest_for_one","one_for_all"]`.** `rest_for_one` — транзитивные зависимые упавшего (при заданной группе — только её члены); `one_for_all` — остальные члены группы (без группы → WARNING + деградация в one_for_one, а не тихий no-op).
4. **Induced-рестарт НЕ заряжает `_restart_history` члена.** Интенсивность (`max_retries`/`window_sec`) — свойство супервизора и считается по процессу-триггеру (семантика OTP). Иначе каскад «сдавался» бы на здоровых членах группы, которых уронил чужой отказ. Пропускаются protected / уже запланированные (чужой план не затирается) / `_given_up` (терминальное состояние не воскрешаем каскадом).
5. **Эскалация give-up на группу.** Супервизор сдался по триггеру → члены получают `health.degraded_reason` + громкий ERROR со списком затронутых. Статус членов НЕ ставим `failed` (они живы). Новый вид supervisor-события сознательно НЕ вводится: словарь {crashed, unresponsive, restarting, recovered, gave_up} — контракт GUI и будущего alerting NEW-7.

**Границы:** стратегии живут только на supervision-пути монитора; switch/hot-apply/replace_blueprint каскад не применяют. Каскадные рестарты идут тем же IPC-путём (`_pending_restarts` → `process.restart`), т.е. сериализуются с apply_topology — гонки нет.

**Последствия:** аддитивно; дефолт `one_for_one` + отсутствие `supervision_group` = прежнее поведение бит-в-бит. Reversible: yes — рецепт не задаёт strategy/group. Risk: low-medium (каскад трогает несколько процессов сразу — ограничен группой и топо-порядком, induced-рестарты не копят give-up).

### ADR-PMM-020 — дополнение по Fable-ревью (2026-07-26)

Ревью вскрыло 2 HIGH + 2 MED в первой редакции каскада; решения:

1. **Induced-член не «выздоравливает» своим штатным heartbeat'ом (HIGH-1).** Член каскада ЖИВ и heartbeat'ит (в отличие от триггера он ничем не болел), поэтому его тик до диспатча давал ложное `recovered`, снимал watchdog H3 — и рестарт всё равно исполнялся, т.е. член пересоздавался БЕЗ watchdog (рецидив R2/ADR-PMM-015 для нового класса участников). Введён `_induced_restarts` — пометка «рестарт запланирован каскадом, а не своим отказом»; пока имя в ней, heartbeat не считается recovered. Снимается при диспатче (дальше heartbeat уже НОВОЙ инкарнации честно = recovered) и в `forget_process`. **Семантика триггера не тронута:** его self-heal до диспатча остаётся честным `recovered` (осознанное решение R2, рестарт при этом не отменяется) — blanket-фикс «не признавать recovered при любом pending» отвергнут именно потому, что ломал этот задокументированный контракт (существующий тест `test_honest_recovered_self_heal_before_dispatch`).
2. **Эскалация пишет в supervisor-owned путь (HIGH-2).** `processes.<name>.supervisor.note`, а НЕ `health.degraded_reason`: health член публикует ПОЛНЫМ снапшотом (dirty поднимает любой `report_error`), поэтому чужая метка в его поддереве затиралась бы через такт — ровно в сценарии «упал апстрим → член сыплет ошибки», для которого эскалация и нужна. Поддерево `supervisor.*` принадлежит монитору, конфликта владения нет.
3. **Эскалация симметрична каскаду (MED-1).** Для `rest_for_one` группа НЕ обязательна (состав задан графом `depends_on`), поэтому ранний выход по пустой группе оставлен только для `one_for_all`, где «все» без группы не определены.
4. **Нет повторного каскада на пере-инициации watchdog'ом (MED-2).** `reason="restart-not-confirmed"` (H3) не запускает `_cascade_restart`: рестарт уже планировался вместе со своим каскадом, повтор дал бы пинг-понг рестартов внутри группы (O(N²) команд).
5. **Лесенка induced-рестартов (LOW).** Каждый следующий член стартует на `_CASCADE_STAGGER_SEC` позже — сохраняет топо-порядок при диспатче и не отдаёт message_processor PM под burst из N stop/start.
6. **Задокументированная семантика (LOW):** применяется политика ТРИГГЕРА (член с `enabled=False` всё равно будет перезапущен каскадом — стратегия принадлежит супервизору); групповой фильтр `rest_for_one` применяется ПОСЛЕ транзитивного замыкания (член группы, зависящий от триггера через внегрупповое звено, перезапустится, а звено — нет).

## ADR-PMM-021: алертинг поверх supervisor-событий и счётчиков (В5 NEW-7, 2026-07-26)

**Статус:** принято
**Дата:** 2026-07-26
**Refs:** plans/supervisor-alerting.md, `core/alert_rules.py`, `monitor/process_monitor.py::_fire_alert`

**Контекст:** супервизор публиковал поток событий и счётчиков, но терминальные состояния (`gave_up`) были обычными лог-строками и терялись в потоке; рост дропов (потеря данных) не поднимал тревогу вовсе — «следствие без причины» из класса проглоченных сбоев.

**Решение:**
1. **Правила — отдельный ЧИСТЫЙ модуль** `core/alert_rules.py` (без I/O, StateStore и времени «изнутри»): `AlertRule` (событийное ИЛИ счётчиковое), `DEFAULT_RULES`, `rules_for_event`/`counter_rules`/`should_fire`/`counter_growth`. Побочные эффекты остаются в мониторе — правила юнит-тестируемы в изоляции.
2. **Дефолты:** `gave_up` → critical (cooldown 300с: одно громкое событие вместо потока), `unresponsive` → warning (60с), рост `processes.{process}.state.drops_count` → warning (60с).
3. **Публикация в supervisor-owned плоскость** `system.alerts.<process>.<rule>.{severity,reason,at}` — НЕ в health-поддерево процесса (тот публикует полным снапшотом и затёр бы чужую метку; прямой урок HIGH-2 ревью NEW-6b, ADR-PMM-020).
4. **Словарь supervisor-событий НЕ расширен** — алертинг читает существующий поток {crashed, unresponsive, restarting, recovered, gave_up}, сохраняя контракт GUI.
5. **Счётчики:** первый замер только ЗАПОМИНАЕТ базу (иначе накопленный до старта монитора счётчик дал бы ложную тревогу); сброс счётчика (`current < baseline`, напр. после рестарта) приростом не считается; не-int (в т.ч. `bool`) игнорируется.
6. **Флаг** `FW_SUPERVISOR_ALERTS` default **ON** (терминальные состояния не должны теряться), откат env `=0`.

**Отклонённые альтернативы:** отдельный вид supervisor-события «alert» — отверг: расширение словаря сломало бы потребителей и смешало «факт жизни процесса» с «оценкой». Внешние каналы нотификаций (почта/мессенджер) — вне framework: это прикладной sink поверх `system.alerts.*`.

**Последствия:** аддитивно; при выключенном флаге поведение прежнее. Антидребезг per (правило, процесс) не даёт crash-loop'у превратиться в поток алертов. Reversible: yes. Risk: low — только чтение state и публикация в собственное поддерево.

### ADR-PMM-021 — дополнение по Fable-ревью (2026-07-26)

1. **Дефолтный путь счётчика был мёртв (HIGH).** `processes.{process}.state.drops_count` не публикует НИКТО: живой публикатор — capture-плагин, поле `drops` в `processes.<name>.state`; имя `drops_count` живёт под другим корнем (`cameras.<id>.state`, RingBuffer). Правило «дропы растут» никогда бы не сработало в проде — ровно тот класс проглоченных сбоев, против которого писалась задача. Исправлено: `counter_path: str` → `counter_paths: tuple[str, ...]` (кандидаты, первый резолвящийся выигрывает), реальное имя первым. Имя поля — конвенция публикующей стороны, а не проверяемый инвариант, поэтому мульти-кандидат надёжнее одного «правильного» пути. Добавлен регресс-страж `test_default_drops_rule_uses_real_published_field`.
2. **Алерт-состояние чистится в `forget_process` (MED).** Иначе cooldown СТАРОГО инстанса глушил бы `critical` нового процесса с тем же именем после switch/hot-swap (терминальное состояние потеряно), а стейл-база счётчика маскировала первый интервал роста.
3. **Поддерево `system.alerts.<name>` удаляется при уходе имени из топологии (MED).** Алерт — не вечная истина. **Резидуал:** снятия алерта по `recovered`/TTL нет — только по удалению процесса; давность видна по полю `at`. Кандидат на следующий инкремент вместе с GUI-панелью алертов.
4. **`counter_growth` фильтрует `bool` (LOW)** — `bool` подкласс `int`, `True` иначе становился «счётчиком 1» вопреки контракту модуля (симметрия с `_read_state_int`).
5. **Задокументирована эрозия роста в окне cooldown (LOW):** база продвигается на каждом замере, поэтому прирост внутри окна не аккумулируется — алерт после окна сообщает величину последнего интервала. Осознанно: цель — «дропы растут прямо сейчас», точный учёт потерь остаётся за самими счётчиками в дереве.
6. **Флаг `FW_SUPERVISOR_ALERTS` — кандидат на удаление** после обкатки (правило «флаги не должны стать костылями»: dark-launch закрыт, когда флаг УДАЛЁН, а не флипнут).

### ADR-PMM-021 — дополнение по Ф1 «порта наблюдений» (2026-08-20, Task 1.4)

**Контекст.** Ф1 увезла плагинные метрики из плоского `processes.<P>.state.<имя>` в
поддерево писателя `processes.<P>.state.plugins.<писатель>.<имя>`. Оба кандидата правила
`drops_growing` перестали резолвиться, `_check_counter_alerts` делал `continue` — правило
стало мёртвым ВТОРИЧНО, тем же способом, что описан в п.1 дополнения 2026-07-26.
Воспроизведено: дерево `{'state': {'plugins': {'capture': {'drops': 7}}}}`, оба запроса
правила → `None`, фактический лист → `7`.

**Что осталось незамеченным и почему.** Регресс-страж
`test_default_drops_rule_uses_real_published_field` был ЗЕЛЁНЫМ на мёртвом правиле: он
сверял строковую константу в `DEFAULT_RULES` — шпион на ИМЕНИ, а не на свойстве.
Заменён на `TestDropsRuleAgainstRealTickOutput` — настоящий heartbeat-тик наполняет
настоящий `StateStoreManager`, монитор читает своим `_check_counter_alerts`, наблюдаемый
эффект — алерт в дереве. Ни одной строки пути в ассертах.

**Решение.**
1. **Подстановочный сегмент в пути правила.** Первый кандидат `drops_growing` —
   `processes.{process}.state.plugins.*.drops`. Имя конкретного плагина в фреймворковом
   правиле не появляется: `alert_rules` — framework, писатели живут в `Plugins/`, и
   правило обязано находить их ПО ФОРМЕ АДРЕСА. Плоские кандидаты оставлены следом:
   прямая запись в `state` мимо `publish_metric` (дорога, разбираемая в Ф5) существует.
2. **Разрешает подстановку ЧИТАТЕЛЬ**, не правило: `ProcessMonitor._read_state_counter`
   читает поддерево на месте `*`, обходит детей и собирает одноимённые листья.
   `alert_rules` остаётся чистым модулем без I/O — инвариант п.1 исходного ADR цел.
3. **Агрегация — СУММА по писателям.** Правило «дропы растут» обязано видеть рост у
   ЛЮБОГО писателя; «первый резолвящийся» терял бы рост второго целиком (A стоит на 5,
   B растёт 0→50 → прирост 0, алерта нет). Сумма монотонна по каждому слагаемому.
   Цена названа: величина в тексте алерта — суммарная по процессу, а не по плагину.
4. **Пусто → `None`, не `0`.** Нет поддерева, поддерево пусто, ни одного целого листа —
   сигнала нет. Ноль заслонил бы плоских кандидатов, идущих следом, и правило
   починилось бы «в одну сторону».
5. **Нечисловой лист в сумму не входит и её не отменяет.** Писатель, публикующий `drops`
   дробным/строкой/`None`/`bool`, для правила невидим, но соседа не ослепляет.
   Потолок назван: контракт счётчика — целое (тот же фильтр, что в `counter_growth`).
6. **Вырожденные формы пути отвергаются ГРОМКО** (`_log_warning`), а не тихим `None`:
   тихий отказ здесь неотличим от «правило мертво». Две подстановки — с самого начала;
   ведущая `*` (префикса для чтения нет) — добавлена по ревью Task 1.4 (находка 5), где
   она умирала молча внутри собственного лекарства.
7. **Цена приведена СИММЕТРИЧНО, а не половиной** (ревью Task 1.4, находка 2). Уход
   писателя уменьшает сумму и прощён `counter_growth`'ом. **Приход — НЕ прощён:** писатель
   с ненулевым первым значением поднимает сумму скачком и даёт ЛОЖНЫЙ алерт. Воспроизведено:
   база при одном писателе `drops=0`, приезжает второй с `drops=500` → warning «счётчик
   вырос на 500». С `CapturePlugin` недостижимо (стартует с нуля), с `RingBuffer.drops_count`
   (величина кумулятивная) — достижимо. Названный потолок: лечится базой ПЕР-ПИСАТЕЛЯ, что
   меняет форму `_counter_baseline`, общую с плоскими кандидатами, — отдельная задача, не
   Task 1.4. Поведение пришпилено `TestNewWriterArrival` (+ пара-контроль «приход с нулём
   молчит»), чтобы будущая починка читалась как смена ожидания, а не как регрессия.

**Отклонённая альтернатива:** зашить имя `capture` в дефолтное правило — отвергнуто,
`alert_rules.py` не имеет права знать про `Plugins/`, и следующий писатель того же имени
приехал бы неохраняемым. Вторая отвергнутая — двойная публикация (плоско + поддерево) на
переходный период: она возвращает двух писателей одного листа, ровно тот класс, который
Ф1 хоронит.

**Последствия:** аддитивно. Reversible: yes. Risk: low. Инъекции (предсказания записаны
до прогона): «кандидат с `*` удалён» → 7 красных, «первый писатель вместо суммы» → 6,
«пусто читается нулём» → 13.

## ADR-PMM-022: поколение досылки — по конверту, а не по имени команды (ФР-1, 2026-08-02)

**Статус:** принято
**Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md, docs/reviews/2026-08-01_f5-cross-review.md (находка B-4-1 / фикс ФР-1), `process/process_manager_process.py::_next_broadcast_generation` / `_broadcast_envelope_relevant`

**Контекст:** досылка не-готовым детям (резидуал 5.11-R4) снимает устаревшие конверты по поколению рассылки, и поколение велось на ИМЯ команды. Под именем `config.reload` при этом едут два разных конверта: switch-конверт `_reset_observability_sessions` (сброс L3 + слой L2, ключи `observability_session_clear`/`observability_recipe`/`observability_recipe_path`) и фан-аут watcher'а L1 (`app_module/orchestrator.py`) с ПУСТЫМ payload'ом. Поздний пустой конверт получал более свежее поколение и гасил досылку switch-конверта, содержимого которого сам не нёс. Класс — «связка двух порознь верных правок»: обе правки верны, дефект живёт на их стыке, и его не видел ни один из 57 зелёных тестов досылки/брокера. Следствие живьём: protected-процесс, рестартующий в момент switch, навсегда остаётся на слое и адресе ПОКИНУТОГО рецепта, а refresh спутника после этого перечитывает чужой файл.

**Решение:**
1. **Дорожка поколений — пара `(команда, ключ содержимого)`.** Ключи содержимого = верхнеуровневые ключи payload'а. Имя команды осталось первой половиной ключа (свежий `routing.refresh` по-прежнему не отменяет актуальный `config.reload`), содержимое стало второй.
2. **Гранулярность по КЛЮЧАМ, а не по значениям.** «Свежее того же рода» — про то, какие ручки конверт трогает. По значениям каждый switch оказывался бы «новым родом» и не гасил бы предыдущий, то есть стейл-после-свежего (находка 1 прошлого ревью) вернулся бы с другой стороны.
3. **Правило снятия — `any`, а не `all`.** Конверт актуален, пока хоть одна его ручка не перекрыта. Конверт из трёх ключей, перекрытый рассылкой по одному из них, в остальных двух остаётся единственным носителем содержимого; `all` означало бы «частичное перекрытие считаем полным» — ровно ту потерю, ради которой дорожки и разделены. Обратная сторона осознанная: богатый конверт переживает бедный и приедет после него — это дубль (все команды пути идемпотентны по построению, см. `_broadcast_command`), а не стейл-после-свежего.
4. **У пустого конверта своя дорожка** (`_EMPTY_ENVELOPE_KEY`). Пустой `config.reload` — не «ничего», а самостоятельное намерение «перечитай свой источник». Без своей дорожки он либо гасит чужие конверты (исходный дефект), либо перестаёт гасить сам себя, и каждый тик watcher'а копит по досылке на ребёнка.

**Отклонённые альтернативы:**
- **Дорожка = множество ключей целиком** (одна дорожка на «форму» конверта). Проще на строку, но конверт `{session_clear}` никогда не снимал бы отложенный `{session_clear, recipe, recipe_path}` и наоборот — два независимых мира вместо перекрытия. Инкрементальность потеряна: «свежий несёт всё, что нёс отложенный» такой ключ выразить не может.
- **Хранить последний конверт каждого рода и досылать его.** Требует второго реестра (конверт + его владелец) поверх уже существующего реестра поколений и переносит выбор содержимого в момент доставки — новая точка рассинхрона на ровном месте.
- **Флаг «не гасить конверты со слоем L2».** Отвергнут: флаг-исключение вместо правила, и он не закрывает симметричный случай (`telemetry.reconfigure`, будущие команды с разнородными payload'ами).

**Границы:** правило живёт только в досылке за ready-gate; веерная рассылка как шла всем сразу, так и идёт. Порядок ДОСТАВКИ разнородных конвертов не упорядочивается (это отдельная задача B-5-1 фикс-плана, корзина 2).

**Последствия:** аддитивно к 5.11-R4; для однородных payload'ов (`routing.refresh`, `telemetry.reconfigure` — состав ключей у них постоянный) поведение бит-в-бит прежнее. Reversible: yes. Risk: low. Гарантии закреплены слом-инъекциями RF1/RF2/RF8/RF9/RF10 (`backend_ctl/probes/break_inject_review_fixes.py`) — 5/5 совпали с прогнозом.

## ADR-PMM-023: один примитив готовности на все процессы, включая оркестратор (B-1-1, 2026-08-02)

**Статус:** принято
**Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md, docs/reviews/2026-08-01_f5-cross-review.md (находка B-1-1 / фикс корзина 2 п.2), `process/process_manager_process.py::initialize`, `process_module/core/process_module.py::_announce_ready`

**Контекст:** у оркестратора было ДВА сигнала готовности, и они разошлись. Внешний `system_ready_event` (для `SystemLauncher`/harness, ADR-116) взводился в конце `initialize()`. Но встроенные команды PM (`introspect.capabilities`/`introspect.status`, last-resort `router.relay`) регистрируются позже — в `ProcessModule.run()` через `BuiltinCommands`, то есть ПОСЛЕ возврата из `initialize()`. Задача 5.11 закрыла ровно это окно ДЕТЯМ (`_announce_ready` последней строкой `run()` — там, где процесс уже умеет отвечать), но у PM ранний внешний сигнал остался нетронутым. Окно длинное: включает спавн детей и boot-барьер (до 5с). Наблюдатель, доверившись раннему сигналу, слал `introspect.capabilities` в окно без обработчика — в живом логе boot `No handler for key 'introspect.capabilities'`, ответ `ok=False`. Живьём это два красных стендовых теста гейта (`test_capabilities.py::test_capabilities_live_covers_smoke_proof_scenario` / `::test_dump_matches_committed`), красных и на базе `69f7ed04` — врождённая гонка, не регресс фазы.

**Решение:** PM получает готовность ТЕМ ЖЕ примитивом, что дети. Событие `system_ready_event` передаётся PM через `attach_ready_event` (в `initialize()`, вместо раннего `.set()`), а взводит его сам PM в `_announce_ready()` — последней строкой унаследованного `ProcessModule.run()`, после регистрации `BuiltinCommands`. Окно закрыто по построению: внешний сигнал не может опередить регистрацию `introspect.*`. Boot-барьер (`_wait_boot_ready`) остаётся в `initialize()` перед этим — порядок «дети готовы → PM ответоспособен → сигнал наружу» сохранён.

**Отклонённые альтернативы:**
- **Третий сигнал/гейт готовности для PM.** Отвергнут: сигналов уже два, и именно их расхождение — суть дефекта. Ещё один вводит третью точку рассинхрона. Правильная форма — один механизм на все процессы, а не исключение для оркестратора.
- **Оставить ранний `.set()`, а builtins регистрировать в `initialize()`.** Отвергнут: перенёс бы регистрацию builtins в обход общего `ProcessModule.run()`, разведя PM и детей ещё сильнее; `run()` — единая точка, где процесс объявляет ответоспособность, и PM обязан жить по ней же.

**Границы:** внешний контракт `system_ready_event` («система готова») не менялся — сигнал теперь честен относительно ответоспособности PM. `_wait_boot_ready` и harness-таймауты (30с) с запасом переживают перенос сигнала на конец `run()`.

**Последствия:** два стендовых теста гейта зелёные (3/3 повторов); шума `No handler for 'introspect.capabilities'` в boot больше нет. Reversible: yes. Risk: low. Пара приёмки — HEAD (ранний `.set()`) красный / фикс зелёный, гонка доказана повторами.

## ADR-PMM-024: досылки одному адресату упорядочены очередью, а снятие намерения снимает форвардеры (B-5-1, 2026-08-02)

**Статус:** принято
**Дата:** 2026-08-02
**Refs:** plans/observability-unified-routing.md, docs/reviews/2026-08-01_f5-cross-review.md (находка B-5-1 / фикс корзина 2 п.1), `process/process_manager_process.py::_run_when_child_ready` / `_drain_child_actions`, `process/observability_broker.py::forget_subscriber` / `forget_session`

**Контекст:** досылка не-готовым детям (резидуал 5.11-R4) поднимала на КАЖДОЕ не-готовое действие свой daemon-поток. Два действия одному ребёнку — `observability.tail.subscribe` и `observability.tail.unsubscribe` (разные команды → разные поколения, обе досылки актуальны) — доживали до готовности в НЕЗАВИСИМЫХ потоках без всякого упорядочивания. Репро ревьюера: 17/30 прогонов доставляли `unsubscribe` ПЕРВЫМ. Следствие: на ребёнке оставался форвардер-сирота, вечно пушащий записи мёртвому адресу (relay-шум на хаб). Усугубляло: `forget_subscriber` (процесс снят с топологии) и `forget_session` (сокет закрыт) чистили реестр намерений PM, но, в отличие от `unsubscribe_all`, НЕ рассылали снятие детям — форвардеры оставались даже когда намерение снято по факту смерти подписчика.

**Решение:**
1. **Очередь-на-адресата, а не поток-на-действие.** Не-готовое действие встаёт в FIFO-очередь ЭТОГО ребёнка (`_child_action_pipelines[name]`), а единственный воркер (`_drain_child_actions`, гарантирован множеством `_child_action_running` под локом) выполняет её по порядку. Порядок доставки = порядок постановки для ЛЮБОЙ пары команд, включая будущие — это свойство места, а не частный случай пары sub/unsub (урок «дефект чинится на одном пути из трёх»). Синхронный fast-path остаётся только когда воркер адресата НЕ крутится И ребёнок готов: обгон при живом воркере реинтродуцировал бы гонку, поэтому `busy → строго в очередь`.
2. **Снятие актуальности живёт в воркере, не роняет очередь.** Устаревший конверт (`still_relevant` → False, по поколению ADR-PMM-022) воркер снимает и идёт к следующему в пределах одного шага опроса.

   **Поправка 2026-08-02 (ревью корзины 2, находка Ф-7).** Здесь стояло продолжение: «head-of-line blocking мёртвого события не держит очередь весь дедлайн». Утверждение было **ложным**, и ложным опасно — оно объясняло сценарий, которого механизм не покрывал. Снятие по поколению убирает УСТАРЕВШИЙ конверт; а если ребёнка пересоздали (switch/рестарт), его `ready_event` создаётся заново, конверт при этом остаётся АКТУАЛЬНЫМ (свежей рассылки не было) — и воркер честно ждал мёртвый объект весь дедлайн, держа за собой всю очередь адресата. Починено, а не переформулировано: воркер перечитывает реестр КАЖДЫЙ срез опроса и переключается на событие новой инкарнации. `None` (ребёнка сняли с топологии) событие не подменяет — там прежняя семантика «действуем вслепую по дедлайну», и обрывать её тихо нельзя. Пара тестов: подмена срабатывает, пока мёртвый объект так и не взведён (`test_the_worker_switches_to_the_event_of_the_new_incarnation`), и живое событие из-под воркера не подменяется (контроль). Слом-инъекция снимает подмену — умирает ровно первый.
3. **`forget_subscriber` / `forget_session` рассылают снятие детям** тем же `_fan_out(UNSUBSCRIBE_COMMAND)`, что и `unsubscribe_all`. Реактивное снятие (подписчик умер) обязано снять и форвардеры — иначе на каждом ребёнке остаётся сирота. Рассылка ВНЕ лока брокера: `forget_session` зовут из read-потока канала, а fan-out fire-and-forget (broadcast не ждёт ответа ребёнка), поэтому канал не блокируется.

4. **Дренаж не ждёт того, чего нет.** Очередь завела путь, которого до неё не существовало: пока воркер адресата занят, следующее действие встаёт в очередь ДАЖЕ когда его сигнал готовности `None` (иначе оно обогнало бы очередь и вернуло ту самую гонку). Первая редакция дренажа звала `event.wait` безусловно — на `None` падала в `except`, писала строку и **роняла действие**. Отсутствие сигнала означает «ждать нечего и некого» — ту же семантику, что у синхронной ветки. Путь достижим на switch: ребёнок пересоздаётся вместе со своим `ready_event`, и запись в реестре меняется между двумя действиями. Найдено не тестом и не ревью диффа, а разбором швов, которые правка создаёт; закреплено RF14 и тестом `test_action_queued_while_busy_survives_a_vanished_ready_event`. **Первая редакция этого теста была красной по НЕВЕРНОЙ причине** — она шла через `_broadcast_command`, который отбирает детей без сигнала ДО гейта и в очередь их не заводит вовсе; тест переписан на прямой вызов примитива.

**Отклонённые альтернативы:**
- **Упорядочить именно пару sub/unsub** (спец-случай двух команд намерения). Отвергнут: заведись третья команда — класс воскрес бы ровно там. Правильная форма — упорядоченность по адресату по построению, а не по перечню команд.
- **Один общий поток-диспетчер на все досылки.** Отвергнут: сериализовал бы РАЗНЫХ адресатов друг за другом (медленный/мёртвый ребёнок держал бы очередь чужих), тогда как гонку надо снять лишь МЕЖДУ действиями ОДНОГО адресата. Очередь на имя — минимальная единица сериализации.
- **Fan-out снятия только по явной команде `unsubscribe_all`.** Отвергнут: реконнект берёт новый session, старый адрес не знает уже никто, и явного снятия не будет в принципе — форвардер остаётся навсегда. Снятие обязано ехать и по реактивному сигналу смерти.

**Границы:** очередь живёт только в досылке за ready-gate (`_run_when_child_ready`); веерная рассылка и синхронная доставка готовому идут как прежде. Порядок держится в пределах ОДНОГО адресата — межпроцессный порядок доставки не при чём. В пато-случае «ребёнок никогда не готов» дедлайны элементов очереди последовательны (а не параллельны, как у потоков), но это degraded-состояние и daemon-воркер ничего не блокирует.

**Последствия:** репро ревьюера 0 инверсий на 90 раундах (3×30); форвардеры-сироты снимаются по смерти подписчика. Reversible: yes. Risk: low — аддитивно к 5.11-R4/ADR-PMM-022, генерационное снятие не тронуто. Гарантии закреплены слом-инъекциями RF11/RF12/RF13 (`backend_ctl/probes/break_inject_review_fixes.py`) — совпали с прогнозом; RF1/RF5 обновлены под новые тесты.

## ADR-PMM-025: адрес обязан быть объявлен; headless — воплощение процесса, а не его отсутствие (D8, 2026-08-10)

**Статус:** принято
**Дата:** 2026-08-10
**Refs:** plans/observability-review-remediation.md (задача D8, развилка Р-6=(б)), `topology/blueprint.py::SystemBlueprint._unaddressable_chain_targets`, `multiprocess_prototype/backend/launch.py::apply_presentation_overlay`, `multiprocess_prototype/frontend/headless_process.py`, проба `backend_ctl/probes/probe_d8_gui_storm_live.py`

**Контекст.** Ф2 (frontend-constructor) вынесла процесс презентации `gui` из фундамента в отдельный overlay и определила headless как «процесса `gui` нет». Вторая половина раскладки за ней не пошла: продюсеры продолжали адресовать `gui` в `chain_targets`. Адрес без приёмника — отказ доставки на КАЖДЫЙ кадр. Замерено на стенде `webcam_sketch` (окно 30 с, до правки):

```
процессы: ProcessManager, camera_0, devices, lines, points, pult, seg   (gui НЕТ)
ProcessManager: sent_attempted +1439, sent_ok +21, errors_delivery_failed +1418  (47/с)
camera_0 / seg / points / lines: errors_delivery_failed +0
журнал: send [delivery_failed] ни один из 1 адресатов не принял:
        channel=None command=None type='data' targets=['gui']
```

Вторая строка — суть диагноза: у продюсера имени `gui` нет ни очередью, ни каналом, поэтому билет уходит хабу relay'ем (`_relay_via_hub`) и засчитывается доставленным, а провал случается уже на хабе. **Счётчик рос не там, где отправляли.**

Дефект был вдобавок невидим для собственного предохранителя: `backend_ctl.harness.strip_gui` («честный headless») после Ф2 стал НЕ-операцией — ни `region_pipeline`, ни `base.yaml` процесса `gui` не объявляли, вырезать было нечего, а его юнит-тесты на синтетических словарях оставались зелёными. Класс «дубль проверяет сам себя».

**Решение:**

1. **Процесс презентации объявляет РЕЦЕПТ — в headless-воплощении** (`frontend.headless_process.HeadlessGuiProcess`: принимает data-трафик и выбрасывает). Рецепт становится полным: всё, что он адресует, он объявляет. 14 рецептов и 5 топологий, адресовавших `gui`, получили объявление; 3 рецепта без дисплея (`dualcam_synth`, `dualcam_webcam`, `g1_perf_probe`) остались без него — и без лишнего процесса.
2. **Presentation-overlay стал ПАТЧЕМ** (`apply_presentation_overlay`), а не слагаемым: он подменяет `process_class` на Qt-шный у уже объявленного процесса и **не добавляет процессов**. Накладывается ПОСЛЕ слияния с рецептом — патчить надо то, что реально поедет. Несовпавшее объявление overlay'я называется предупреждением, не пропускается молча.
3. **Страж адресуемости в `SystemBlueprint.check()`**: `chain_target`, ведущий в процесс, которого нет в слитой топологии, — отказ сборки с адресом («кто адресует» + «кого»), а не молчаливый шторм. Судится первый сегмент иерархического адреса; broadcast-адреса и оркестратор — законны.
4. **Harness топологию больше не правит.** Headless — это отсутствие overlay'я, а не вырезание процесса; `strip_gui` удалён вместе со своими юнитами, а контракт судится по РЕЗУЛЬТАТУ сборки («в headless нет ни одного Qt-класса»).

**Отклонённые альтернативы:**

- **Вырезать `gui` и вычистить его из `chain_targets` всех продюсеров** (вариант Р-6(а)). Это трансформ топологии: рецепт перестаёт описывать то, что нарисовал человек, а забытый адрес возвращает шторм. Цена та же, риск выше.
- **Объявить `gui` в фундаменте (`base.yaml`) рядом с `devices`.** Симметрично `devices` и не требует правки 14 рецептов, но: рецепт остаётся неполным (адресует то, чего не объявлял), три пробных рецепта платят простаивающим процессом, а класс бага «фантомный адрес» чинится только для имени `gui`. Отвергнуто владельцем в пользу самоописуемого рецепта.
- **Liveness-гейт у продюсеров** (вариант Р-6(в)): проверять живость адресата перед отправкой. Новый механизм на горячем пути ради случая, который целиком решается объявлением приёмника.
- **Оставить страж предупреждением, а не отказом.** Предупреждение на этапе сборки читают ровно до первого шумного прогона; именно так шторм и прожил (запись об отказе была — под дросселем, раз в 5 с, среди 215 подавленных).

**Границы.** Страж живёт в `check()` (boot/switch, СЛИТАЯ топология), а НЕ в `check_structure()` (gate записи рецепта, RS-5). Разница не стилистическая: `check_structure` судит рецепт ОДИН, без фундамента, и там адрес в always-on процесс фундамента был бы отвергнут законным сохранением. Судить адресуемость можно только там, где видно всё, что поедет.

Страж судит СЛИТУЮ топологию, и фундамент подмешивают все три дороги, которые её строят (`launch.SystemBuilder.from_manifest` — boot; `frontend/app.py` — модель редактора, откуда едет `topology.apply` на switch; `backend_ctl/harness.py` — стенд). Если появится дорога, валидирующая рецепт БЕЗ фундамента, адрес в always-on процесс (`devices`) она отвергнет — сегодня таких адресов нет ни в одном из 17 рецептов (проверено скриптом, единственным фантомом был `gui`).

**Следствие патч-семантики названо:** рецепт, не объявивший узел презентации, окна не получает и при включённом overlay'е. Таких рецептов три (`dualcam_synth`, `dualcam_webcam`, `g1_perf_probe`), и все три — заведомо headless-пробные: их собственные докстринги говорят «НЕ прод-рецепт, только для headless-прогона», секций `displays` у них нет. Поведение для них не изменилось по существу — изменилось бы, добавляй overlay процесс молча.

Кадры из SHM headless-воплощение НЕ читает намеренно (читать пиксели, чтобы выбросить, — цена без потребителя). Следствие названо: при включённом `FW_SHM_LOAN_PROTOCOL` (дефолт выключен) потребитель обязан вернуть заём слота, а этот не возвращает — под тем флагом воплощение нужно дополнять release-путём. Страж судит только `chain_targets`; `wires` судятся по портам плагинов как прежде.

**Последствия.** Шторм закрыт: то же окно 30 с на том же стенде даёт `errors_delivery_failed` **0** у всех восьми процессов (было 1418 у оркестратора), `sent_ok` 23 из 23 попыток. Закрыт также названный в `multiprocess_prototype/STATUS.md` отложенный долг Ф2 «реконсиляция recipe-инлайн `gui`». Командная поверхность выросла на процесс `gui` (дамп `CAPABILITIES.yaml` перегенерирован, диффом только добавления). Reversible: yes. Risk: medium — меняется раскладка топологии, а не только код; держится 11 слом-инъекциями и живой пробой.

## ADR-PMM-026: изоляция сессий backend_ctl — дефолт, а не ручка (задача 5.5, 2026-08-12)

**Статус:** принято
**Дата:** 2026-08-12
**Refs:** plans/observability-roadmap.md (задача 5.5), docs/reviews/2026-08-12_observability-acceptance-f2.md
(находка Н-A), BCTL-ADR-005 (HTTP-мультиклиент), D.1

**Контекст.** Механизм адресной доставки по сессии существует с D.1 и был выключен по умолчанию с
формулировкой «Default False (broadcast) — остаётся дефолтом до доказательства (§9)». Доказательство
пришло живой приёмкой F2: событие, адресованное ОДНОМУ клиенту, доезжало до всех подключённых.

Замер на боевом стенде (`webcam_sketch`, два клиента, окно 20 с, `BACKEND_CTL_SESSION_ISOLATION=0`):

```
A: своих 177, ЧУЖИХ 176, без адреса 7   (всего 360)
B: своих 176, ЧУЖИХ 177, без адреса 13  (всего 366)
   136 state.changed своих + 135 чужих · 41 запись хвоста своя + 41 чужая
```

Тот же прогон с изоляцией: `A: своих 169, чужих 0, без адреса 0` / `B: 168, 0, 0`.

Следствие протечки хуже самой протечки: **арифметика любого потребителя умножалась на число
клиентов**, а `dropped` считался по чужому трафику — первая сверка приёмки дала мнимые 68 записей
против 46, и именно это держало оценку оси 3 на 7 из 10. То есть выключенная изоляция портила не
приватность (инструмент dev-only на localhost), а ЧИСЛА, по которым судят систему.

**Решение.** Дефолт `session_isolation` — ON. Приоритет источников сменился с OR на «явное над
дефолтом»: env со значением (`"1"`/`"0"`) решает; иначе решает ключ конфига, если он ЕСТЬ (проверка
`in`, а не truthiness); иначе ON. Прежний OR не умел выключать вовсе: `"0"` давал False лишь потому,
что проваливался в пустой конфиг, — с дефолтом ON эта случайность стала бы дырой.

**Отвергнутый вариант — «одна дверь»** (второй клиент отклоняется с обучающей ошибкой), записанный
как рекомендация в припаркованном плане `backend-ctl-review-remediation.md` Task 3.2. Он отвергнут
собственным условием той же задачи («изоляция — только если отклонение ломает легитимный сценарий»):
HTTP-мультиклиент (BCTL-ADR-005) — легитимный сценарий, каждая MCP-сессия держит свой сокет, и
отклонение второго клиента убило бы его целиком. Заодно оно убило бы и приёмку: приёмщик работает
драйвером одновременно с живым GUI.

**Названная цена.**

- Пуш в неизвестную сессию теперь `error`, а не broadcast (это и есть свойство изоляции). Осиротевший
  форвардер отключившегося клиента поэтому начинает давать отказы доставки вместо тихой протечки
  соседям — **см. residual ниже**;
- Возврат к broadcast остаётся выразимым явно, и это проверяется парой тестов: без пары «дефолт ON»
  был бы забитым гвоздём, а не дефолтом.

**Residual — ЗАКРЫТ 2026-08-12 задачей Т-2, см. ADR-PMM-027.** Формулировка residual'а
(«подписки переживают отключение клиента; уборка по `on_session_closed` покрывает не все виды
подписок — отдельная задача») оказалась точной: не покрытой была плоскость состояния.

**Последствия.**

- Доказательство перезапускается: `python -m backend_ctl.probes.probe_5_5_tail_isolation_live`
  (7 проверок, разбивка по адресам в выводе). Красная пара — тот же зонд против стенда с
  `BACKEND_CTL_SESSION_ISOLATION=0`: краснеют ровно I5/I1/I3, а I4 честно **не судится** (адресный
  счёт «своего» под broadcast'ом неоднозначен, и красный там был бы красным не по причине).
- Проверка I4 сперва была флейком (тот же код дал +4 и 0 на фиксированном окне 8 с) и переписана на
  ожидание с дедлайном — флейк хуже отсутствующей проверки.
- **Поправка от 2026-08-12 (переприёмка раунд 2, находка Н2-6): и переписанная I4 свойство НЕ
  сторожит.** Она меряет хвост уже ПОСЛЕ `unwatch()`, а `unwatch()` глушит прицельную подписку,
  которой не создавал (находка Н2-2, воспроизведено: 28 записей → 28 после снятия профиля, который
  не включался). То есть зелёная I4 доказывала работу понижённой подписки, а объявленный флейк был
  не таймингом, а этим дефектом. Утверждение выше исправлено, а не вычеркнуто: ошибочное объяснение
  живёт дольше самого дефекта. Задача 5.9 плана.

---

## ADR-PMM-027: закрытие соединения снимает подписки ВСЕХ плоскостей, а не одной (задача Т-2, 2026-08-12)

**Статус:** принято
**Дата:** 2026-08-12
**Refs:** plans/observability-roadmap.md (задача Т-2), docs/reviews/2026-08-12_observability-hard-review.md
(находка HR-2 / Н3-1), ADR-PMM-026 (residual), 5.11-R1

**Контекст.** Сигнал `on_session_closed` от `SocketChannel` заведён в 5.11-R1 и вёл в один-единственный
метод — `_forget_observability_session`, снимавший намерения хвоста. Имя не врало: метод делал ровно
то, что обещал. Врало то, чего в нём НЕ было — подписка `state.**` того же адреса оставалась в
реестре `StateStoreManager`, и оркестратор продолжал пушить ей `state.changed`.

Под изоляцией сессий (ADR-PMM-026) такой пуш перестал быть тихой протечкой соседу и стал **отказом
доставки**. Замер жёсткого ревью 2026-08-12 на боевом стенде `webcam_sketch`:

```
baseline (0 клиентов)          errors_delivery_failed = 0
6 × (подписка state+хвост → RST)                     = 310
+30 с, клиентов по-прежнему 0                        = 1486  (+1176, ~39/с)
```

Рост не затухал и лечился только рестартом оркестратора: любой креш диагностического клиента
навсегда отравлял плоскость ошибок ПМ.

**Почему это не гонка.** Раунд 3 приёмки F2 получил 0/12 на двух формах завершения
(`watch → unwatch → close` и `watch → close`) и записал причину как «редкая гонка в уборке». Обе эти
формы — ВЕЖЛИВЫЕ: клиент сам шлёт снятие. Третья форма — TCP RST (`SO_LINGER=0`) посреди потока
пушей, то есть аварийная смерть клиента (креш, kill, обрыв сети), — воспроизводит призрака **с
первой попытки**. Класс дефекта: не гонка, а непокрытая ветка; объяснение «гонка» прожило бы дольше
самого дефекта.

**Решение.**

- `StateStoreManager.forget_session(session_id)` — симметрия `ObservabilitySubscriptionBroker.
  forget_session`: снимает подписки адресов вида `"<sender>.<session>"`. Суффикс берётся С ТОЧКОЙ,
  иначе однофамилец (`backend_ctl_aaa111` при сессии `aaa111`) терял бы свои подписки заодно.
- `ProcessManagerProcess._forget_closed_session` (прежнее имя `_forget_observability_session` снято:
  метод больше не про одну плоскость) обходит плоскости **независимо** — падение уборки одной не
  имеет права отменить соседнюю, иначе первая же ошибка возвращает призрака в другой плоскости.

**Приёмка (числа, не рассуждения).**

- Зонд [`probe_n3_1_ghost_rst.py`](../../../backend_ctl/probes/probe_n3_1_ghost_rst.py): **два стенда,
  оба «no ghost reproduced»** (0 → 4 → 4 и 0 → 2 → 2; рост за 30 с — ноль).
- **Красная пара живьём на этом же HEAD:** снят ТОЛЬКО обход state-плоскости → 281 → 1313 (+1032 за
  30 с, ~34/с), зонд `exit 1`. То есть зелёный зонда держится фиксом, а не удачей стенда.
- Пара «штатные формы не сломаны» — [`probe_t2_normal_forms_pair.py`](../../../backend_ctl/probes/probe_t2_normal_forms_pair.py):
  ушедший штатно клиент не копит отказы (рост 0), сосед продолжает получать события (120–130 за 15 с).
  Разовая цена ухода (0–1 отказ) названа отдельным утверждением с потолком: окно «пуш уже на проводе»
  есть всегда, и требование «ровно ноль» красило бы здоровую систему.
- Инъекции по свойствам, предсказание до прогона совпало трижды: суффикс без точки → 1 красный
  (однофамилец); уборка-не-операция → 4; общий `try` на обе плоскости → 1; call-site отвязан → 1
  (страж проводки).

**Residual (назван, не закрыт).** Подписки, взятые клиентом НАПРЯМУЮ у ребёнка
(`log.tail.subscribe`, прицельный `observability.tail.subscribe`, `ui.tap.subscribe`), оркестратору
неизвестны: реестра таких адресов у него нет, и суффиксную уборку делать не по чему. При аварийной
смерти клиента они остаются; при штатном закрытии драйвер снимает их сам. Закрытие требует либо
реестра «кто что взял у детей» на ПМ, либо самолечения форвардера на ребёнке — вход этапа 8.

## ADR-PMM-028: PM ведёт ЖУРНАЛ runtime-правок телеметрии и доигрывает его в порядке записи (Task 3.4, 2026-08-16)

**Статус:** принято
**Дата:** 2026-08-16
**Refs:** plans/telemetry-stage6.md (Task 3.4, наследник долга W2 coherence-плана), Task 3.2 (персист
fan-out дельты), ADR-PMM-024 (очередь досылок одному адресату), ADR-PMM-022 (поколение конверта)

Решение содержит ДВА утверждения, и второе появилось только на ревью:
**(1)** адресная (per-process) runtime-правка телеметрии переживает respawn своего адресата —
разворот прежнего решения; **(2)** доигрывается она в порядке ВРЕМЕНИ, а не по приоритету уровней —
разворот того, что предлагала сама спека задачи и что было реализовано в первой редакции.

### 1. Разворот прежнего «адресные не персистятся»

До Task 3.4 у персиста стоял комментарий, называвший поведение намеренным: «адресные
(target=процесс) НЕ персистятся — они per-child, а не системный runtime». Комментарий снят: код и
план не имеют права нести два противоположных обоснования одновременно.

Прежний довод верен ровно в одном — адресная правка не является системным состоянием, и рассылать
её ВСЕМ нельзя. Но из «не системное» не следует «не переживает respawn»: оператор правил ЖИВУЮ
систему, а respawn (hot-swap рецепта, краш-рестарт, `apply_topology`) — деталь реализации, а не
отмена его намерения. Довод молча приравнял область действия правки к сроку её жизни.

**Живое репро (стенд, 2026-08-16).** Ребёнок `lines`, baseline `gate_active=false`, `publish=null`:

| Момент | `lines` fps | `lines` latency_ms |
|---|---|---|
| адресная правка `lines` | **7.0**, `verified_effect=true` | 11.0 — фан-аутная |
| после respawn (pid 36592 → 39268) | **1.0 = дефолт; ключа `fps` в `publish.metrics` НЕТ** | **11.0 — жива** |

Пара с контролем: фан-аутная дельта respawn пережила (значит доигрывание работает и readback не
сломан), адресная исчезла из gate целиком.

### 2. Разворот «узкий уровень поверх широкого» — порядок ВРЕМЕНИ, а не уровней

Спека задачи предлагала лестницу «boot-конфиг → глобальная дельта → адресная дельта» по аналогии
со слоями L0–L3, и первая редакция её реализовала: два уровня хранения, доигрывание сначала
фан-аутной дельты, затем адресной. **Аналогия ложна для этого приёмника.**

У ребёнка НЕТ модели слоёв. `ProcessHeartbeat.reconfigure_telemetry` умеет ровно две вещи —
поставить секцию целиком (`replace`) или смержить её поверх текущей эффективной (`merge`), — и
приоритет у него один: **порядок приёма**. Статический приоритет уровней совпадает с истиной лишь
тогда, когда адресная правка оказалась хронологически последней. Ревью воспроизвело обратную
последовательность (обычную операторскую: сначала точечно ребёнку, потом общий проход по системе):

```
оператор: адресно lines fps=7.0 → фан-аутом fps=20.0
доигрывание по уровням: [broadcast 20.0, addressed 7.0]
выживший      fps = 20.0
пересозданный fps =  7.0      ← расхождение
```

Худший случай — адресный сброс перед фан-аутной правкой: выживший с включённым gate, пересозданный
с телеметрией, выключенной целиком.

**Отдельно: номера записей поверх двух уровней тоже недостаточно.** Прежде чем переписывать, была
проверена более дешёвая правка — хранить у каждой записи монотонный номер и доигрывать в порядке
записи, оставив накопление по уровням. Она не работает, и это воспроизведено на боевом приёмнике:

```
оператор: фан-аут merge fps=3 → адресно merge fps=7 → фан-аут merge latency=11
уровень «фан-аут» накопил deep_merge(1-я, 3-я) = {fps:3, latency:11} с номером 3-й записи
доигрывание по номерам: [addressed(№2) fps=7, fanout(№3) fps=3]
выживший fps = 7.0 · пересозданный fps = 3.0
```

Накопление ПО УРОВНЮ схлопывает историю через голову чужой записи и теряет чередование —
номер записи спасти это уже не может.

**Решение — один журнал, а не два уровня.** `_telemetry_delta_log: list[{target, publish, mode}]`,
`target=None` — фан-аутная правка, имя — адресная. Порядок списка И ЕСТЬ порядок записи (отдельный
счётчик не нужен, и рассинхрону взяться неоткуда). Доигрывание адресату — его СРЕЗ
(`_telemetry_delta_for`: фан-аутные + его личные, в порядке записи). Ребёнок, применив срез поверх
своего boot-конфига, приходит туда же, где выживший сосед, — без всякой модели слоёв у PM.

**Свёртка журнала** (условие ограниченности, обе ветки следуют из семантики приёмника):
стирающая запись (`mode=replace` или `publish=None`) убивает предысторию СВОИХ получателей —
фан-аутная чистит журнал целиком, адресная выбрасывает прежние записи того же адресата; смежные
merge-записи одного получателя складываются `deep_merge`. Складывать несмежные, через голову чужой
записи, нельзя — это и был дефект первой редакции.

**Сброс.** Фан-аутный `publish=None` гасит журнал целиком, включая адресные записи: пережив сброс,
они воскресили бы gate у своих детей при следующем respawn. Адресный `publish=None` кладёт
**tombstone**-запись, а не забывает: забвение оставило бы к доигрыванию одни фан-аутные правки, и
пересозданный ребёнок ожил бы с gate, погашенным оператором именно ему.

**Забвение по имени.** Имя процесса переиспользуемо: ревью воспроизвело, как новый процесс с
прежним именем и другим классом наследует чужую операторскую правку. На фан-аутном пути записи
процессов, отсутствующих в `_process_configs` (состав топологии после применения, включает
protected), забываются. Авторитет — состав, а НЕ живость: процесс в перезапуске из топологии не
выбывал, и стирать его правку по мигнувшей живости значило бы терять её на ровном месте.

### Что гарантирует порядок на проводе — и чего он НЕ гарантирует

Срез ребёнка уезжает ОДНИМ действием: точки планирования между его конвертами нет. FIFO-очередь
адресата (ADR-PMM-024, `_run_when_child_ready`) удерживает порядок относительно других действий
того же ребёнка, включая «ребёнок ещё не готов». **Область действия этой гарантии — один вызов
доигрывания.** Между ним и параллельной операторской правкой её нет и быть не может: очередь
упорядочивает действия, а не решает, чьё намерение свежее.

От стейла спасает другое — срез берётся ВНУТРИ колбэка, на момент отправки: правка, случившаяся
после планирования, уже лежит в журнале и уезжает в своей хронологической позиции. Generation-guard
(`still_relevant`), какой стоит у досылки `_redeliver_to_unready_children`, здесь **не ставится
намеренно**: там конверт — снимок прошлого, и снять его правильно, а здесь снятие оставило бы
пересозданного ребёнка на boot-конфиге, то есть вернуло бы дефект самой задачи.

**Когда в журнале есть хоть одна адресная запись, общей рассылки нет вовсе** — срезы детей
различаются, и рассылки, верной для всех, не существует. Смешивать рассылку с адресными догрузками
нельзя: срез ребёнка перестал бы быть непрерывным. Журнал из одних фан-аутных записей идёт прежней
дорогой Task 3.2 — одной рассылкой.

### Приёмка — эквивалентность, не «конверт доехал»

Пересозданный ребёнок приходит к тому же эффективному gate, что и переживший ту же
последовательность правок не умирая. Проверяется БОЕВЫМ приёмником (`reconfigure_telemetry`), а не
моделью автора, на **обоих** call-site'ах (`apply_topology`, `restart_process`) × **обеих**
последовательностях (адресная последней / фан-аутная последней), на значениях, разных по конвертам
(3.0 против 7.0 на общей `fps`, `latency_ms` только фан-аутно, `shm` только адресно).

Слом-инъекции, предсказание до прогона:

| Инъекция | Красных | Заметка |
|---|---|---|
| порядок УРОВНЕЙ вместо порядка записи | 4 | обе `fanout_last`-формы × оба call-site'а |
| срез фан-аутного пути заморожен при планировании | 1 | |
| адресный сброс забывает запись вместо tombstone | 3 | |
| журнал не чистится от процессов вне топологии | 1 | |
| свёртка смежных merge снята | 2 | вкл. тест Task 3.2 |
| свёртка перестала сверять ПОЛУЧАТЕЛЯ | 4 | эквивалентность СОСЕДА, оба порядка × оба call-site'а |

Эквивалентность проверяется у ДВУХ ребёнок: правленого и его СОСЕДА. Разделение не
косметическое — сосед делит с правленым фан-аутные записи журнала, и свёртка, потерявшая сверку
получателя, складывает фан-аутную запись с чужой адресной: правленый получает всё, а сосед теряет
свою долю целиком (`выживший seg = {'fps': 3.0}` против `пересозданный seg = None`). Слом ревьюера
показал это при 813 зелёных тестах. Утверждение «соседу не досталось ЛИШНЕГО» (тест приёмки
тестировщика) из утверждения «у соседа не отняли СВОЕГО» не следует, и наоборот.

Три итерации подряд предсказание расходилось с фактом, и каждый раз расхождение оказывалось
находкой, а не шумом: **(а)** инверсия помощника порядка не убила фан-аутные тесты, потому что у
порядка ДВЕ независимые реализации; **(б)** тест «оператор правит систему, пока срез в очереди» в
фан-аутной форме оказался ВАКУУМНЫМ — за фан-аутной правкой сама рассылка планирует свою досылку,
и та приходит последней независимо от среза (инъекция «срез заморожен» дала 0 красных). Тест
переписан на адресную форму правки, у которой компенсатора нет; фан-аутная форма на этом шве
недоказуема, и это сказано в его докстринге; **(в)** инъекция «свёртка не сверяет получателя» дала
0 красных — гарантия была верна, но не защищена ни одним тестом, потому что эквивалентность
проверялась только у правленого ребёнка.

**Известные пробелы — названы, не закрыты.**

1. **Фан-аутный сброс не оставляет записи**, а забывает журнал (контракт Task 3.2, закреплён тестом
   приёмки «после сброса доигрывать нечего»). У ребёнка, чей BOOT-конфиг содержит секцию
   `telemetry.publish`, это ломает ту же эквивалентность уровнем выше — воспроизведено:
   `выживший gate=None`, `пересозданный gate={'metrics': {'fps': {...'interval_sec': 2.0}}}`.
   Тот же класс «забвение вместо tombstone», только фан-аутный. Закрытие требует пересмотра
   контракта Task 3.2 и правки теста приёмки — за границей этой задачи.
2. **`child_command_ready_timeout_s = 0`** (аварийный откат к поведению до 5.11-R4) выключает
   досылку фан-аутной рассылки, но адресное доигрывание флаг игнорирует (`... or 15.0`) — половина
   среза едет, половина нет. Форма унаследована от Task 3.2; Task 3.4 делает её наблюдаемой.
   Чинить на обоих путях сразу, отдельной задачей.
3. **Два из семи тестов приёмки независимого тестировщика зелены и на пустой реализации**
   (`..._does_not_leak_to_a_neighbour_on_respawn`, `..._fanout_reset_clears_both_...`). Не ошибка
   тестировщика, но покрытием задачи они не считаются: 7/7 — не семь доказательств.

**Risk:** medium — заменена структура хранения (два поля → журнал), затронут общий с Task 3.2 путь;
`_telemetry_runtime_delta` сохранён как вид поверх журнала, поэтому внешние точки и тесты 3.2
работают без правок. **Reversible:** yes.
**Rejected:** «монотонный номер поверх двух уровней» — отвергнут воспроизведением выше (накопление
по уровню теряет чередование).
**Rejected → ЧАСТИЧНО СНЯТО (K-17, 2026-08-16, ревью фазы 3):** «слить срез в один конверт перед
отправкой» — снимает вопрос порядка, но требует у PM модели слияния на стороне ребёнка поверх его
boot-конфига, которого PM не знает: PM начал бы отвечать за то, чего не видит.

Довод оказался верен НЕ ЦЕЛИКОМ, и граница измерена, а не додумана — см. §5.
**Rejected:** «generation-guard на доигрывание» (предложение ревью) — снял бы досылку целиком и
оставил пересозданного ребёнка на boot-конфиге, то есть вернул бы дефект самой задачи; свежесть
достигается чтением журнала на момент отправки.

### 5. Цена доигрывания ограничена свёрткой СРЕЗА (K-17, дополнение 2026-08-16)

**Что было неверно.** Докстринг `_record_telemetry_delta` называл свою свёртку «условием
ограниченности журнала». Она сворачивает только СМЕЖНЫЕ В ЖУРНАЛЕ записи одного получателя, а
чередование «адресно ↔ фан-аутом» смежным не бывает никогда. Воспроизведено дважды:

| Замер | Результат |
|---|---|
| 400 конвертов чередованием (юнит) | 400 записей; срез `lines` = 400; один respawn → **400** конвертов |
| 200 подряд фан-аутных merge (контроль) | **1** запись — свёртка работает там, где заявлена |
| 20 правок на живом стенде, respawn `lines` | **20** конвертов и **20** полных пересборок наблюдаемости у ребёнка, ~880 мс |

Тесты этого не поймали, потому что обе проверки ограниченности стерегли ровно те два случая,
где свёртка срабатывает.

**Решение.** Свёртка переносится туда, где она доказуема, — в построение СРЕЗА
(`_fold_telemetry_slice`). Внутри среза все записи адресованы одному ребёнку, поэтому здесь
законно то, что в общем журнале незаконно. Две свёртки, обе — тождества контракта приёмника:
стирающая запись обнуляет предысторию среза; смежные merge складываются. Отсюда **потолок: срез
любого ребёнка — не больше ДВУХ конвертов**, независимо от истории оператора. Сам журнал в памяти
по-прежнему растёт — ограничена ЦЕНА, и это сказано прямо, а не заметено.

**Где прежний довод оказался прав — и это измерено.** «Слить в один конверт» требует
ассоциативности `deep_merge`, а она **не общая**: 20 000 случайных троек дали 239 расхождений.
Расходится ровно один класс — ранняя дельта кладёт по общему пути не-словарь, поздняя кладёт
словарь: слева словарь поздней затирает скаляр ранней целиком, справа он же сливается с
поддеревом базы, которое живёт у ребёнка, а не у PM. Ровно то, о чём говорил отвергнутый довод.

Условие безопасности проверяется по двум дельтам БЕЗ знания базы
(`_telemetry_merge_is_associative`) и потому снимает довод в остальных случаях: 36 285 безопасных
троек — **0 расхождений**; среди отсеянных расхождение реально наступает у 528 из 3 763 (страж
консервативен, но не холост). Не прошло условие — записи не складываются и уезжают двумя
конвертами.

**Побочная находка того же перебора:** свёртка ПРИ ЗАПИСИ, приехавшая с первой редакцией 3.4,
условия не проверяла — `{"metrics": None}` и `{"metrics": {...}}` складывались молча. Тот же
страж поставлен и туда. На валидной publish-секции класс сегодня **недостижим** (у неё все
внутренние узлы словари, а `TelemetryPublishConfig.from_dict` отвергает `{"metrics": None}`) —
страж защищает хранилище PM, куда payload попадает до всякой валидации; достижимость названа
именно так, а не «на всякий случай».

**Инъекции (6, предсказания записаны до прогонов).** Свёртка снята целиком — 6 красных
(предсказано 6, потолок 9); порядок аргументов `deep_merge` инвертирован — 10 (предсказано 5,
потолок 9 — **промах на 1**: не учтены 4 прежние параметризации эквивалентности, стерегущие ту же
хронологию, и value-контроль в счётном тесте); ветка wipe снята — 1 (предсказано 1); срез не
фильтруется по адресату — 9 (потолок 12); страж ассоциативности снят — 1 (предсказано 1).
Инъекция «лог перестал называть размер журнала» дала **0** — как и предсказано: диагностика не
сторожилась ничем. Пробел закрыт отдельным тестом, повторная инъекция даёт 1 красный.

**Что осталось незакрытым:** журнал в памяти не ограничен ничем (запись-словарь на каждую
несмежную операторскую правку). Потолок с потерей-с-голосом не заводится, пока нет сценария,
который его требует, — измеренный максимум за живую сессию 20 записей.

---

## ADR-PMM-029: у лаунчера свой журнал в `launcher/`, из ОБЩЕЙ сборки конфига (Task 1.2, 2026-08-31)

**Статус:** принято
**Дата:** 2026-08-31
**Refs:** plans/observability-closure/phase-1-invisible-failures.md (Task 1.2), находка ревью M14,
ADR-PM-044 (одна сборка конфига менеджеров), `docs/reviews/2026-08-28_observability-full-review.md`

### Что решено

`SystemLauncher` поднимает **свою пару плоскостей** — `LoggerManager` + `ErrorManager` в
`{база логов}/launcher/`, — и берёт их конфиги у `managers_from_log_dir`, то есть у той же
функции, из которой собирается L0 каждого процесса. Подъём **ленивый**: на первой записи, не в
конструкторе.

### Почему у лаунчера ВООБЩЕ свой журнал

Всё, что делает лаунчер — реап PID-реестра, уборка SHM, спавн оркестратора, — происходит ДО
существования хоть одного процесса, то есть до появления чужого `LoggerManager`. Отложить его
записи «до первого процесса» нельзя ровно потому, что именно они объясняют случай, когда процесса
и не появится. До этой правки они уходили в stdlib-фолбэк, у которого в главном процессе нет ни
одного хендлера, — то есть в никуда, молча (M14).

### Почему конфиг — общий, а не «минимальный свой»

Соблазн был написать четыре строки (`LoggerManagerConfig(log_directory=…)` + пути файлов ошибок).
Отвергнуто: это ВТОРАЯ сборка того же конфига, и разошлась бы она с первой молча — расхождение
видно только по тому, куда легли файлы. Тот же класс дефекта, который эта же задача чинила в
рождении менеджеров процесса (ADR-PM-044): две дороги к одному конфигу — это не удобство, а
отложенная находка.

### Названный побочный эффект: процессный синглтон

`LoggerManager.__init__` ставит `LoggerManager._instance` и двигает эпоху наблюдаемости. Значит
после первой записи лаунчера `get_std_logger` / `FallbackLogger` **главного процесса** (в первую
очередь `spawner`) тоже начинают писать в файлы `launcher/` — INFO в `messages.log`,
WARNING+ в `system.log` (разделение — Task 3.2, Р-7(а); до неё обе половины лежали в `system.log`: INFO лежит в `launcher/messages.log`, `system.log` — WARNING+ и DEBUG-скоуп). Это не побочный ущерб, а вторая
половина той же находки: до Task 1.2 записи спавнера («Job Object создан», «ProcessManager did not
stop in 5.0s») уходили туда же, куда и записи лаунчера, — в никуда. Живой стенд подтверждает, что
записи спавнера теперь в файле; конкретные числа — в разделе «Итерация 1 ревью», пункт 5, вместе с
условиями замера (само число не константа, и голым его приводить нельзя).

Ограничение названо: если встройщик поднял в главном процессе СВОЙ `LoggerManager` до старта
лаунчера, первая запись лаунчера перебьёт синглтон. В дереве проекта таких мест нет (проверено
грепом `LoggerManager(` по `multiprocess_prototype`, `backend_ctl`, `app_module` — единственное
попадание в диагностическом пробнике `backend_ctl/probes/`), и заводить ручку «не ставить
синглтон» под несуществующего адресата — фича до доказательства.

### Почему подъём ленивый

Конструктор `SystemLauncher` зовут и там, где ни одной записи не будет (сборка конфига в тестах, в
прикладных ассемблерах). Подъём в `__init__` создавал бы каталог и открывал файлы каждому такому
вызывающему. Ленивость при этом не порождает окна потери: подъём стоит в самих `_log_*`, то есть
ДО записи, а не рядом с ней (страж — `test_the_very_first_record_reaches_the_file`).

### Отказ уборки SHM: разъём один, счётчик отдельный

Прежние два блока уборки стояли под голым `except: pass`. Теперь отказ уходит `_log_error` →
**только** в плоскость ошибок (`launcher/errors.log`) с трассой — без параллельной строки в
журнале: один инцидент = одна запись (правило Task 1.3). Счётчик `shm_cleanup_failures` живёт
ОТДЕЛЬНО от записи и виден в `get_stats()["startup"]` — потому что «уборка сломалась» и «записать
об этом некуда» суть разные отказы, и второй не имеет права поглотить первый (страж —
`test_failure_is_counted_even_when_the_journal_cannot_be_raised`).

Успех называет ЧИСЛО сегментов, а для этого `cleanup_known_shm_at_startup` перестала возвращать
`None`: без возвращаемого значения «убрали 3» и «убирать было нечего» выглядели одинаково, и
строка «очищено N» была бы согласна с любым ответом, включая «уборка не работает вовсе».

### Инъекции (6, предсказания записаны до прогонов)

Ленивый подъём снят — 6 красных (предсказано 6); флаг идемпотентности снят — 1 (предсказано 1);
`except: pass` возвращён — 4 (предсказано 4); число сегментов заменено константой — 1 (предсказано
1, и приёмочный тест при этом ОСТАЛСЯ зелёным: его `\d+` согласен с нулём — пробел закрыт
собственным тестом автора); `cleanup_stale_shm` платформы всегда возвращает False — 1 (предсказано
1). Шестая инъекция — по ADR-PM-044.

### Итерация 1 ревью (2026-08-31): что оказалось неверным в тексте выше

Ревьюер воспроизвёл запуском, не чтением. Пять правок решения, все с воспроизведением.

**1. «Уборка SHM» на Windows не убирала — она перечисляла НЕ убранное (F1).** `unlink()` —
POSIX-только; на Windows успешное `SharedMemory(create=False)` означает «сегмент ЖИВОЙ, его
кто-то держит», потому что именованный mapping там исчезает сам при закрытии последнего
handle. Воспроизведение::

    is_posix = False
    cleanup on LIVE segment -> True
    STILL ALIVE, byte0 = 42        # сегмент читается ПОСЛЕ «уборки»

Живой стенд — Windows, значит критерий 1 удовлетворялся числом, которое на этой платформе
пересчитывает ровно то, что НЕ убрано. Хуже: собственный тест автора
(`test_one_leaked_segment_is_reported_as_one`) держал сегмент открытым через assert и тем
самым **пришпиливал перевёрнутый смысл**.

**Что счётчик значит там, где висящих сегментов не бывает.** Решено: значит «освобождать
было нечем», и это ноль, а не `None`. Довод — у `None` уже есть занятая работа (различать
«уборка не выполнялась» и «выполнилась»), а «выполнилась и на этой платформе делать ей
нечего» — третий факт, который надо СКАЗАТЬ, а не закодировать четвёртым состоянием поля.
Поэтому: `cleanup_stale_shm` на не-POSIX сразу отдаёт `False`, число остаётся нулём, а
строка журнала несёт пояснение «уборка на этой платформе недоступна…». Литерал критерия
(`cleanup_stale_shm: очищено N`) при этом **сохранён**: приёмочный тест независимого тестера
ищет его регуляркой, и буквальная замена строки, которую предлагало ревью, увела бы приёмку
в красный ровно на той платформе, где стоит стенд.

Побочно: открыть+закрыть на Windows не было и безвредным — лишний handle продлевает жизнь
сегменту, который ОС в этот момент освобождает.

**2. Ленивый подъём был идемпотентен только на УСПЕХЕ (F2).** Флагом служил сам
`self._logger_manager`, а он ставится последним. Воспроизведение (каталог логов занят
файлом, 5 записей): `emergency_log calls = 5`, `_logger_manager = None`. С падающим
`ErrorManager`: `LoggerManager initialized count = 3` на 3 записи — три живых менеджера с
открытыми файлами и потоком подметальщика, каждый перебивает процессный синглтон, и ни
одного не закрывает `_shutdown_observability`. Правка: флаг `_observability_attempted`
ставится ДО попытки, `_logger_manager` — сразу после `initialize()`, до `ErrorManager`.

**3. `stop()` не был терминальным (F3).** `_log_*` звал `_ensure_observability`, та видела
`None` и поднимала журнал заново: три `stop()` → `raises = 3`, `shutdown lines = 3`.
Обещание README о безусловном маршруте главного процесса держалось ровно этим воскрешением.
Правка: `_observability_closed`; записи после закрытия уходят в аварийный выход с пометкой
`(журнал закрыт)` — не теряются, но и в файл не идут. Окно названо в README модуля.

**4. Голый `except: pass` пережил правку на СОБСТВЕННОМ пути лаунчера (F8).** Успех реапа
PID-реестра голос получил (`reap_and_reset(log=self._log_info)`), отказ — нет. Тот же класс,
та же функция, соседняя строка. Правка: `_log_error` + счётчик `pid_registry_failures` в
`get_stats()["startup"]`. Заодно снято обещание про «жалобы реестра» в комментарии `stop()`:
их не существует — `clear()` глушит отказы внутри себя, до вызывающего они не долетают.

**5. Число строк в файлах `launcher/` — не константа (F10).** (До Task 3.2 речь шла об
одном файле `system.log`; после Р-7(а) INFO лежит в `messages.log`.) В тексте выше стояло «16
строк, из них 6 — спавнера»; замер владельца в тот же день на боевом входе дал 10. Пересчёт
2026-08-31 с полностью названными условиями: `python multiprocess_prototype/run.py`,
`BACKEND_CTL=1`, `QT_QPA_PLATFORM=offscreen`, изолированные `MULTIPROCESS_LOG_DIR` и
PID-реестр, 8 дочерних каталогов процессов, процесс снят SIGTERM'ом ДО `stop()` — **10
строк, из них 2 спавнера и 3 самого `SystemLauncher`**. Прежнее «16/6» противоречия с этим
не образует: журнал главного процесса растёт последовательностью остановки (у неё свои
строки спавнера — `Stopping system…`, `TerminateJobObject`, `System stopped`), и число
зависит от входа, глубины загрузки и того, дошло ли дело до `stop()`. Поэтому в решении
теперь стоит измерение С УСЛОВИЯМИ, а не величина: голое число здесь и было источником
разногласия.

---

## ADR-PMM-030: Метку «читатель ушёл» ставит PM после подтверждённой смерти без переиспользования; снимает при рождении (Task 1.2, 2026-09-24)

**Статус:** принято
**Дата:** 2026-09-24
**Refs:** [plans/lifecycle-stop-ownership.md](../../../plans/lifecycle-stop-ownership.md) (Task 1.2), дополняет
ADR-SRM-016 (`shared_resources_module/DECISIONS.md`), находка 2 приёмки CTO

### Контекст

По ADR-SRM-016 метку «читатель ушёл навсегда» (`ReaderGoneQueue`) взводит только сам владелец очереди —
в своём выходном хуке и только на системном стопе. Читатель, которого PM добил `terminate`/`kill`,
хука не выполняет: метки нет, и писатель, положивший в его очередь кадр крупнее pipe, висит на выходе в
ожидании feeder'а (находка 2 CTO: хук писателя заблокирован > 3 с). Замер 2026-09-24 (macOS, spawn,
сценарий `test_pm_marks_gone_reader_acceptance.py::TestKilledReaderWriterExitsUnder2s`: писатель кладёт
1 MiB, читатель не читает, `stop_one(timeout=0.3)` доходит до terminate, затем стоп писателя), 5 прогонов
на каждый вариант: без метки писатель не вышел за 4 с ни разу (0/5); с меткой вышел 5/5 за
0.150 / 0.172 / 0.191 с (min/med/max).

### Решение

1. `ProcessRegistry.stop_one` / `stop_many` / `stop_all` принимают `mark_reader_gone=True` (keyword-only).
   При `True` каждому имени с результатом `True` (graceful, terminate, kill, уже не был жив, нет в реестре)
   взводится метка на всех его очередях (`reader_gone.set_reader_gone`). Выжившему (`False`) — нет: он
   всё ещё читает. Метка ставится ПОСЛЕ подтверждения смерти, никогда до — живой читатель с меткой
   получил бы оборванный кадр. В `stop_many` — **по каждому имени в момент подтверждения его смерти**,
   а не после всей эскалации: уже мёртвые — сразу, до любого ожидания; в окнах graceful / terminate / kill —
   опросом раз в `STOP_POLL_S = 0.05` с вместо последовательного `join` (итерация 2, живой стенд: SIGKILL `gui`
   → `system.shutdown` длился 5.7–5.8 с, `renderer` и `inspector` ждали в хуке метку мёртвого `gui` до terminate;
   блокирующий `join` на писателе не замечает смерть читателя дальше по списку).
2. `ProcessRegistry.create_and_register` снимает метку ДО `_create_process`: новое воплощение на
   переиспользованных очередях — живой читатель, в его bundle едет та же `Event`. Для первого спавна
   (очередей ещё нет) это no-op.
3. `ProcessManagerProcess.restart_process` зовёт `stop_process(name, mark_reader_gone=False)`.
4. После взвода `system_stop_event` спавн отклоняется в ЕДИНОЙ точке — `ProcessRegistry.create_and_register`
   (одна строка WARNING, `None`, метки не снимаются, в реестр ничего не пишется): рождение сняло бы метку,
   поставленную на пути к выходу, и писатели снова зависли бы. Через неё идут все пути спавна PM — `create_process`,
   `restart_process`, `_boot_create_and_start`, `_topology_create`. Проверки на входе `create_process` /
   `restart_process` остаются как ранний отказ (не делать бесполезный стоп). Проверка на входе `start_process` —
   НЕ избыточна: это единственная защита пути «Process создан до стопа (`_topology_create`), запущен после»
   (`_topology_start` → `start_process` → `process.start()`/`start_all` мимо `create_and_register`); её держит
   acceptance-тест 7(b) тестера. Для `restart_process` вход не гарантия:
   ревью итерации 3 воспроизвело 3/3, что проверка на входе `restart_process` гарантией не является — рестарт
   доходит до спавна через 0.1–7 с своей stop-фазы, и системный стоп, взведённый в это окно, её не видел
   (новое воплощение жило после стопа, а `stop_all` метил его переиспользованную очередь).
5. Метку получает только воплощение, чью смерть подтвердили: `_mark_confirmed_dead(name, observed)` метит, если
   под именем сейчас зарегистрирован тот же объект, никого нет, или зарегистрированный уже запускался и умер
   (`pid is not None and not is_alive()`). Живой процесс с тем же именем (преемник, зарегистрированный, пока шёл
   стоп старого) метку не получает; зарегистрированный, но ещё не запущенный (`pid is None`: между
   `create_and_register` и `start()`) — тоже: это будущий живой читатель (тест
   `test_mark_skips_registered_but_not_yet_started_successor`).
6. Сбой метки (исключение из `queue_registry`) логируется и НЕ выходит из `stop_*`: остановка
   подтверждена, метка вторична (худшее — поведение до этого ADR).

### Почему рестарт не маркирует

*С ADR-PMM-054 это верно только при откате `restart_reuse_queues: true`; по умолчанию очереди свежие и брошенные
метятся.* При откате очереди переиспользуются. Писатель, отпущенный меткой
посреди записи, оставляет в pipe неполный кадр; новое воплощение прочтёт его первым и получит битый поток.
Снятие метки при рождении это не спасает — окно между стопом и спавном уже открыто.

### Принятый риск

Индивидуальный стоп (не рестарт) метку СТАВИТ. Если писатель отпущен, пока читатель остановлен, в pipe
может остаться неполный кадр, а ПОЗЖЕ `restart_process` с тем же именем переиспользует эти очереди. Класс не
новый: писатель, убитый посреди `send`, оставляет то же самое, а `_drain_process_queues` оборванный pipe не
чинит. Лечение — Task 3.2 плана.

Switch и rollback этого класса НЕ имеют: планировщик делает cleanup → provision, и provision создаёт НОВЫЕ
объекты очередей (проверено ревьюером: unregister → register даёт новый объект, старый остаётся с меткой,
новый — без).

Остающееся окно системного стопа (не закрыто этим ADR): микросекунды между проверкой в
`create_and_register` и `process.start()`, плюс ребёнок, порождённый после того, как `stop_all` снял снимок
имён, — такой процесс переживёт PM. Это класс сирот, Task 1.4 плана (дерево процессов).

### Отвергнуто

- Ставить метку в `stop_process` PM, а не в реестре: `stop_many` зовут напрямую switch, rollback и
  `stop_all` — каждый путь пришлось бы помнить отдельно.
- Метку ставит только системный стоп (как было): не покрывает убитого читателя — ровно находка 2.
- Снимать метку в `restart_process` после спавна при маркирующем стопе: окно между `stop` и `create`
  оставалось бы открытым.

---

## ADR-PMM-031: Внешний бюджет стопа выводится из внутреннего; guard бьёт группу и после сбора лидера (Task 1.4, 2026-09-24)

**Статус:** принято
**Дата:** 2026-09-24
**Refs:** [plans/lifecycle-stop-ownership.md](../../../plans/lifecycle-stop-ownership.md) (Task 1.4), закрывает
«класс сирот» из «Принятого риска» ADR-PMM-030
**Дополнение Task 1.3 (ADR-PMM-043):** бюджет волн: `pm_total_s`/`outer_s` + `last_wave_s` только при `has_last`
(в топологии есть процесс `stop_wave: last`); вложенность «спавнер > PM > ребёнок» сохраняется.

### Контекст

Три звена, каждое из которых по отдельности оставляло зависшего ребёнка (SIGTERM игнорирует) живым после
остановки системы:

1. **Guard после сбора PM ничего не делал.** На штатном пути `spawner.stop` уже дождался PM, и
   `os.getpgid(pm_pid)` в `ProcessTreeGuard._terminate_posix_group` бросал `ProcessLookupError`; метод
   возвращал `True` («цели нет») и тем же пропускал psutil-добой — хотя группа PM живёт, пока в ней есть члены.
2. **Внешний бюджет был меньше внутреннего.** `spawner.stop` ждал PM `stop_timeout` (5.0 с), а
   `ProcessRegistry._stop_many` внутри PM тратит до graceful 5.0 + terminate 1.0 + kill 1.0 = 7.0 с; обработчика
   SIGTERM у PM нет. Spawner убивал PM посреди эскалации — зависший ребёнок оставался без убийцы.
   Поднять дефолт недостаточно: прототип передаёт `stop_timeout` явно (`launch.py`, из конфига).
3. **Снимок harness'а видел только PM.** `BackendHarness` снимал поддерево сразу после `launcher.start()`,
   когда детей ещё нет; после внешнего kill PM `_subtree(pm)` пуст, и добивать было некого.

### Решение

1. **Guard (POSIX).** `ProcessLookupError` из `getpgid` → `pgid = pm_pid` (PM делает `setsid()`, его pgid равен
   pid) и дальше `killpg`; `ProcessLookupError` из `killpg` = группа пуста = успех. Проверка «pgid совпал с
   группой launcher'а» стоит ПОСЛЕ обеих веток. `kill_tree` после сработавшего примитива ВСЕГДА добивает живых
   членов снимка (`_sweep_snapshot`, `psutil.Process.is_running()` сверяет create_time) — член, вышедший из
   группы своим `setsid`, примитивом не задет.
   **Корень снимка — PM, а не процесс-хозяин launcher'а** (`spawner._snapshot_descendants` =
   `[PM] + PM.children(recursive=True)`; PM уже нет → пусто). psutil-fallback `_kill_via_psutil` берёт только
   снимок, без `children()` хозяина. Первая версия правки брала всех потомков хозяина, и безусловный добой
   убивал на каждом штатном стопе чужих детей хозяина (ревью лида: посторонний `sleep 60` → RC=-9,
   resource_tracker убит и пересоздан, 15 трассировок `KeyError: '/mp-…'`). Тот же дефект сидел в старом
   fallback-пути, где он срабатывал только при отказе примитива.
2. **Бюджеты по построению.** Окна `_stop_many` названы константами `TERMINATE_GRACE_S = 1.0`,
   `KILL_CONFIRM_S = 1.0` (`core/process_registry.py`, поведение не менялось). Spawner:
   - кладёт свой graceful-бюджет в конфиг PM как `shutdown_timeout`, если `orchestrator_config` не задал его явно;
   - ждёт PM `outer_stop_budget(g) = g + TERMINATE_GRACE_S + KILL_CONFIRM_S + PM_TEARDOWN_MARGIN_S (1.5)`,
     где `g` — бюджет PM (явный `shutdown_timeout` оркестратора, иначе `stop_timeout`); явный
     `stop(timeout=X)` — это graceful `g = X` по той же формуле.
   - Для дефолтов: внешний 8.5 с > внутренний ≤ 7.0 с. Худший случай spawner'а: 8.5 + terminate-join 3.0 +
     guard 0.5 = 12.0 с < watchdog harness'а 15.0 с (не менялся).
3. **Harness.** После готовности снимок досняли и ОБЪЕДИНИЛИ с ранним (ранний страхует самый ранний путь
   отказа, Task 5.1); ещё раз — в `stop()` перед shutdown. `_force_kill_tree` на POSIX последним шагом делает
   `killpg(pm_pid, SIGKILL)` (`ProcessLookupError` игнорируется; своя группа — пропуск).

### Замеры (macOS, spawn, 2026-09-24)

Launcher с зависшим ребёнком, `stop_timeout=5.0`, после правки: PM вышел сам через 6.31 с с `exitcode=0`
(«did not stop in 5.0s» → «Force killing» через 1.0 с; окно kill закрылось по подтверждению смерти за
миллисекунды). Реальная внутренняя эскалация поэтому ≈ 6.0–6.3 с, не 7.0 — 7.0 это верхняя граница.

### Принятый риск

- **Переиспользование pid.** Если группа уже пуста к моменту `killpg(pm_pid)`, pid PM мог достаться лидеру
  чужой новой сессии, и `killpg` уйдёт в неё. Пока группа НЕ пуста, её pgid занят и новому процессу не
  выдаётся (POSIX); окно — между опустением группы и вызовом (не измерялось). Тот же риск у harness'а.
  В этой задаче не закрывается.
  **Шире, чем killpg (ревью 2026-09-25, воспроизведено на реальном обороте pid):** устаревший pid PM без
  сверки личности читают ещё `spawner._snapshot_descendants`, досъём `harness._subtree` в `stop()` и
  `harness._kill_orchestrator_group`. Fake-PM (pid 11933) собран → циклер получил 11933 после 83 261 fork
  за 1807 с → все три пути выбрали чужой процесс и двух членов его группы, killpg их убил. Не регрессия
  (база делала то же через `getpgid(P)` guard'а и `_force_kill_tree._subtree(P)`). Достижимо, только если
  PM умер задолго до `stop()` (≈ оборот pid, ~30 мин на этой машине); на штатных путях окно ≈ 1 с.
  Закрытие — follow-up: снимок `[]` при `exitcode is not None`; harness сверяет `create_time` PM
  из раннего снимка перед досъёмом и killpg.
- **Бюджет растёт вместе с `system.stop_timeout`.** Схема прототипа допускает 1–30 с, и теперь это же
  число — graceful PM. При 30 с зависший ребёнок добивается PM через ~31 с (было: spawner резал PM на 30 с,
  сироту никто не добивал), а худший случай spawner'а (`g + 7.0` = 37 с) выше watchdog'а harness'а 15 с —
  harness форсирует kill дерева раньше. Прод передаёт 5.0 (арифметика ревью, живьём не гонялось).
- **Второй SIGINT во время стопа** не ускоряет выход: вложенный `spawner.stop` (глубина 2) и третий вызов
  из `finally`, сирот 0 (ревью, 1 прогон). Было и до задачи; окно, где Ctrl+C не действует, выросло
  5.0 → 8.5 с.
- Явный `stop(timeout=X)` с `X` меньше бюджета PM снова даёт внешнему join кончиться раньше внутренней
  эскалации: тогда PM убит на середине, и зависшего ребёнка добивает guard по группе, а не PM.
  Продакшн-вызовов `stop(timeout=...)` на 2026-09-24 нет (grep).
- Ребёнок, сделавший свой `setsid` и не попавший ни в один снимок, остаётся вне досягаемости всех трёх
  механизмов.

### Отвергнуто

- Поднять дефолт `stop_timeout` до 8–10 с: прототип передаёт значение явно из конфига, дефолт до него не
  доходит; и число снова разошлось бы с внутренними окнами при их следующей правке.
- Обработчик SIGTERM в PM, доводящий эскалацию до конца: внешнему ждущему всё равно нужен бюджет не меньше
  внутреннего, то есть вопрос чисел не снимается, а к нему добавляется новый путь обработки сигналов в PM.
- В harness перебирать `psutil.process_iter` по `getpgid == pm_pid` вместо `killpg`: обход всей таблицы
  процессов ради того же ответа и с тем же риском переиспользования pid.

### Дополнение Task 1.11 (2026-10-27): аргумент — `G`, не `g`

- Внешний срок считается функцией `outer_graceful_s(g, C)` = `max(g, C)` = `G` (`core/stop_budget.py`), где `C` —
  годный `max_stop_window_s` оркестратора. PM: `_budget()` и `_root_budget` = `stop_budget(G(g_att, C))`, `g_att` —
  `pm_graceful_s` словаря раннера. Спавнер в `stop()`: годный `C` — `stop_budget(max(X, G))["outer_s"]`; `C` не задан
  или негоден (WARNING без значения) — как до 1.11, от `X`. Арифметика этого ADR та же, меняется только аргумент:
  `children` `G`, корень `G + 3`, спавнер `G + 3,5`.
- **Принятый риск (числом).** Худший случай спавнера `G + 7,0` выше watchdog'а harness'а 15 с при `G > 8`
  (например `C` = 12 → 19 с): harness форсирует kill дерева раньше. В 1.11 не чинится.
- **Окно ребёнка — не механизм возврата робота домой.** «Домой» — команда устройству до `process.stop`
  (полоса Р2, T5.3e, CTO D3 (3)); `stop_window_s` только даёт штатно долгому стопу выйти самому.

---

## ADR-PMM-032: Ребёнок PM сторожит родителя опросом `getppid()` и не переживает его (Task 1.5, 2026-09-25)

**Статус:** принято
**Дата:** 2026-09-25
**Refs:** [plans/lifecycle-stop-ownership.md](../../../plans/lifecycle-stop-ownership.md) (Task 1.5; механизм
prctl+труба из плана заменён решением владельца 2026-09-25)

### Контекст

После SIGKILL ProcessManager'а его дети продолжали жить: штатный путь стопа (ADR-PMM-031) требует живого PM,
а guard launcher'а и harness (Task 1.4) — живого launcher'а. Если убит PM, а launcher/harness не вмешался
(или сам убит), дети становятся сиротами init навсегда. Независимый тестер (коммит `ae35bed3`) закрепил это
четырьмя красными тестами: быстрый ребёнок, зависший (игнорирует stop_event и SIGTERM), смерть PM во время
boot ребёнка, `kill -9` PM под `BackendHarness`.

### Решение

1. `run_process_function(..., parent_pid=None)` — новый keyword. Не None и не Windows → **первым действием**
   (до `setsid`, `register_self`, загрузки класса) стартует daemon-поток `parent-watch-<имя>` (`_watch_parent`).
2. Взведение на старте потока: `getppid() == parent_pid` → взведён. Иначе: `os.kill(parent_pid, 0)` →
   `ProcessLookupError` = родитель умер ДО старта сторожа (классическая гонка) → ветка смерти; родитель жив,
   но не прямой (будущий `forkserver`) → `emergency_log` и выход БЕЗ взведения (нет ложных срабатываний).
3. Взведённый цикл: каждые `_PARENT_POLL_S = 0.25` с — `getppid() != parent_pid` → смерть. Ветка смерти:
   одна строка `emergency_log` (логгер мог умереть с PM), `stop_event.set()` и `system_stop_event.set()`
   (каждое в своём try; общий путь стопа — гаснут и соседи, их PM всё равно мёртв), сон
   `_PARENT_DEATH_GRACE_S = 1.5` с на штатный lifecycle и `release_queues_at_exit(system_stop=True)`, затем
   `os._exit(_PARENT_DEATH_EXIT_CODE = 75)`. Код 75 отличим от 0 (штатно), 1 (исключение) и −N (сигнал).
   Бюджет: 0.25 + 1.5 = 1.75 < 2.0 с приёмки.
4. Взводит ЕДИНСТВЕННАЯ точка — `ProcessRegistry._create_process`: `kwargs={"parent_pid": os.getpid()}`.
   `launcher/spawner.py` не тронут — сам PM не сторожится (вне области, решение владельца).
5. Windows — no-op: `getppid()` там не меняется при смерти родителя.
6. **Ветка «родитель умер до старта сторожа» — без grace** (решение лида 2026-09-25): сторож — первая инструкция
   `run_process_function`, ребёнок ещё ничего не сделал, беречь нечего; события взводятся, затем сразу
   `os._exit(75)`. Смерть PM сразу после `start()`: было 1.89 / 1.89 / 1.90 с, стало 0.37 / 0.36 / 0.39 с.

Штатный путь стопа, `_run_lifecycle`, рестарт, exit hook и бюджеты spawner/PM не менялись.

### Замеры (macOS, spawn, 2026-09-25, по 3 прогона)

Время от SIGKILL хоста-родителя (`ProcessRegistry` + `create_and_register`) до исчезновения ребёнка:
быстрый ребёнок после boot — 0.28 / 0.31 / 0.28 с (выход штатный, по stop_event); зависший —
1.67 / 1.67 / 1.66 с (принудительный, код 75); **смерть родителя сразу после `start()`** —
1.89 / 1.89 / 1.90 с. Последнее — арифметика 1.75 плюс ≈ 0.4 с spawn-boot до старта сторожа (интерпретатор
и распаковка target'а с импортом runner'а идут ДО `run_process_function`); запас до 2.0 с ≈ 0.1 с.

### Принятый риск

- **Ребёнок, держащий GIL** (C-расширение в долгом вызове без отпускания GIL), не спасается Python-потоком:
  сторож не получит управления. Такого ребёнка добивают guard/harness Task 1.4 — если живы launcher/harness.
- **forkserver не защищён** (ветка «не прямой родитель» не взводится) — сейчас не используется:
  macOS/Windows — spawn, Linux — fork (`platforms/base.py`).
- **Windows — no-op**; дерево там держит Job Object launcher'а, не PM.
- **Linux не проверен** — проверка отложена владельцем; пункт приёмки для Linux остаётся открытым.
- ~~Boot-гонка с малым запасом (1.9 с из 2.0)~~ — снято пунктом 6 решения (0.36–0.39 с).
- **Переиспользование pid родителя** в ветке «умер до старта»: если pid PM успел достаться другому процессу,
  `kill(parent_pid, 0)` успешен → ветка «не прямой родитель», сторож не взводится. Окно — миллисекунды
  между смертью PM и стартом сторожа против оборота pid (~30 мин на этой машине, ADR-PMM-031).

### Отвергнуто

- **`prctl(PR_SET_PDEATHSIG)` (Linux):** сигнал привязан к ПОТОКУ, который сделал fork, а PM спавнит из
  короткоживущих потоков (`ready-gate-*`, обработчики `restart_process`, монитор) — по документации ядра
  перезапущенный ребёнок получил бы сигнал при выходе этого потока (не воспроизводилось на Linux). Плюс
  только Linux.
- **Управляющая труба (EOF = смерть родителя):** на Linux фреймворк работает на `fork`, и каждый позже
  форкнутый сосед наследует пишущий конец (CPython `popen_fork.py` держит `parent_w` в PM) — EOF не придёт,
  пока жив любой сосед; финализатор `Popen` закрывает `parent_w`, если PM отпустил объект `Process`, —
  ложный EOF при живом PM.
- **`multiprocessing.parent_process()` / sentinel родителя:** под fork это та же труба —
  `popen_fork.py` отдаёт ребёнку `child_r` как `parent_sentinel`, а `parent_w` держит PM (строки 65–78,
  CPython 3.12), — с теми же двумя дефектами.

**Примечание 2026-10-05 (Атлас 0.8b):** с Атлас 0.8b Linux тоже на `spawn` (`setup_multiprocessing()`
на всех ОС, решение владельца) — формулировки выше «Linux — fork» (принятый риск «forkserver не защищён»;
отвергнутые варианты 2–3, чья причина — `popen_fork.py`) описывают состояние на 2026-09-25. Пересмотр
отвергнутых вариантов — `docs/claude/OPEN_QUESTIONS.md`.

## ADR-PMM-033: Итог хука выхода — слот разделяемой памяти; сводка стопа — лог PM (Task 1.6, 2026-09-25)

**Статус:** принято — механизм слота (пункты 1-3) и публикация сводки (пункт 4, включая порядок
жизненного цикла ниже) реализованы, все 3 живых REDS зелёные. Ревью it.1 (2026-09-26): хук изолирован
исключением, флаг переставлен на после `stop_all` — см. правку в конце раздела «Порядок жизненного цикла».
**Дата:** 2026-09-25 (правки ревью it.1 — 2026-09-26)
**Refs:** [plans/lifecycle-stop-ownership.md](../../../plans/lifecycle-stop-ownership.md) (Task 1.6)

### Контекст

Строка итога хука выхода (`emergency_log`, ADR-SRM-016/Task 1.2) видна только в stderr умирающего
ребёнка; счётчики `get_stats()` после выхода процесса никто не читает (ревью L-2 it.2). Потеря при
останове не попадает ни в стор наблюдаемости, ни в ответ `backend_ctl`.

### Решение (транспорт ребёнок → PM)

1. **Слот разделяемой памяти на ВОПЛОЩЕНИЕ.** `ProcessRegistry._create_process` создаёт
   `multiprocessing.RawArray('q', 3)` = `[reported(0/1), released, buffered_dropped]`, кладёт в новый
   словарь `self._exit_reports[name]` (рядом с `_ready_events`) и передаёт ребёнку аргументом
   `kwargs={"parent_pid": ..., "exit_report": slot}` (inheritance при spawn — та же дорога, что у
   `parent_pid`, ADR-PMM-032). Свежий слот на КАЖДЫЙ (пере)спавн — `create_and_register` не переиспользует
   старый объект, `remove_process`/провал спавна снимают ссылку (`.pop(name, None)`) тем же доводом, что
   у `_ready_events`: отчёт старого воплощения не имеет права утечь в новое. **Уточнение (ревью Task 1.6,
   it.1):** «свежий» держится подтверждённой смертью старого воплощения ДО `remove_process`, а не
   новизной объекта — `RawArray` переиспользуется кучей `multiprocessing` (измерено ревьюером: `del a; b
   = RawArray('q', 3)` → тот же адрес). Порядок «сначала подтверждённая смерть, потом `remove_process`»
   — то, что реально не даёт отчёту утечь.
2. **Runner пишет в слот последним действием хука** (`process_runner.py`, `finally`, сразу после
   успешного `release_queues_at_exit`): `exit_report[1]=released; exit_report[2]=buffered_dropped;
   exit_report[0]=1` — **`reported` (индекс 0) — ПОСЛЕДНИМ**. Замысел: ребёнок, убитый посреди этой
   записи (между строками), обязан читаться как «не знаю», а не как ложные частичные числа —
   **порядок ЗАПИСИ этим сценарием (kill ровно между тремя `int`-присваиваниями) НИ ОДНИМ тестом не
   закреплён и не воспроизведён** (поправка ревью Task 1.6, it.1, 2026-09-26: исходная формулировка
   ошибочно приписывала это `test_unreported_slot_reads_as_unknown`, переименован из
   `test_reported_written_after_numbers_gates_reading` — тест собирает слот вручную и раннер не
   зовёт, проверяет ТОЛЬКО чтение — `exit_report` обязан игнорировать released/buffered_dropped, пока
   reported не выставлен). `release_queues_at_exit` бросил → слот НЕ трогается, `reported` остаётся 0
   (`test_release_raising_leaves_slot_unreported`). `shared_resources is None` → хук всё равно дошёл:
   пишем `[1, 0, 0]` — «знаем: отпускать было нечего», не «умер до finally». **Поправка ревью Task 1.6,
   it.1:** это НЕ «SRM-режим без bundle» (SRM-режим `shared_resources` не бывает `None` —
   `process_runner.py:273`, `shared_resources = shared_resources_or_bundle or SharedResourcesManager()`).
   Ветка бьёт, когда класс процесса не загрузился (`_load_process_class` вернул `None`, ранний
   `return` до присвоения `shared_resources`) либо сборка `shared_resources` из словаря-bundle бросила
   исключение — в обоих случаях очереди физически не поднимались, поэтому `[1, 0, 0]` честен. Запись слота
   — в СВОЁМ `try/except`, глушит молча: сбой слота вторичен к самому отпуску очередей и не должен
   маскировать/дублировать существующий `emergency_log`. Новых вызовов `emergency_log` НЕ добавлено
   (пинутый инвентарь — 13 тестов, не 14).
3. **Чтение — `ProcessRegistry.exit_report(name) -> dict`.** Нет слота (имя не создавалось через
   `_create_process`) или `reported==0` → `{"released": 0, "buffered_dropped": 0, "reported": False}`.
   Никогда не бросает.
4. **Публикация — ОДИН лог PM** (`ProcessManagerProcess._publish_stop_summary`; с Task 1.2 lifecycle-owner-scope — вызываемое в сегменте `work` корня PM, зарегистрированное ДО области `children`: закрытие идёт LIFO, поэтому сводка пишется после подтверждения смерти детей и до `_flush_observability` в сегменте `transport`, ADR-PM-054): собирает `exit_report(name)` по ВСЕМ именам `os_processes` на момент остановки — включая уже мёртвых и остановленных раньше одиночно (`_build_child_stop` метит их `True`; замер CTO S4: `processor` после `process.stop` — `reported=true`) — и пишет ОДНУ запись `self._log_warning(msg, stop_summary=summary)` / `self._log_info(...)` — WARNING, если у кого-то `released>0`/`buffered_dropped>0`/`reported=False`, иначе INFO. `msg` начинается литерально с `"stop summary:"`. Обёрнуто целиком в `try/except` — публикация не имеет права сорвать останов.

### Контракт записи в сторе — `extra["context"]["stop_summary"]`, НЕ `extra["stop_summary"]`

Исходная буква контракта («ключ `stop_summary` в `extra`») была неточна — поправлена ведущим 2026-09-25 по
эскалации developer. Эмпирическая репродукция (`StoreTapChannel.write()` напрямую,
`docs/reviews/2026-09-25_lifecycle-task-1.6-developer.md`): **любой** структурный `kwarg`, переданный
`_log_warning`/`_log_info` ЛЮБОЙ записи PM, `StoreTapChannel.write()` кладёт целиком под один ключ
`rec["context"]` (`store_tap.py:229`), а `hub_record_to_display()` (ветка `kind == "log"`,
`record_display.py:335-337`) правилом конверта включает `"context"` как обычный НЕвложенный ключ
итогового `extra` — потому что `"context"` не входит в `_ENVELOPE_KEYS`. Единственный прецедент
«поле верхнего уровня `extra`» — жёстко зашитое имя `ORIGIN_FIELD="origin"` (`store_tap.py:237`), не общий
механизм; заводить второй такой маркер под `stop_summary` — правка `channel_routing_module` ради одной
записи, чужой модуль, вне `FILES` этой задачи. `store_tap.py`/`record_display.py` НЕ трогались.

### Порядок жизненного цикла — хук `_before_observability_teardown` (2026-09-25, продолжение)

> Заменено ADR-PM-054 / ADR-PMM-036 (Task 1.2): хука нет, порядок держит корень.

Механизм слота (пункты 1-3 выше) был подтверждён живым стендом, но публикация (пункт 4) изначально не
доезжала до `observability.db` — **не** из-за контракта записи (он поправлен выше), а из-за **порядка
вызовов**: `ProcessModule.stop()` останавливает воркеров, затем зовёт `self._flush_observability()`,
который **снимает и ЗАКРЫВАЕТ store-tap** (`self._observability_store = None`), и только ПОСЛЕ этого —
`self.shutdown()` (где и жила `_publish_stop_summary`). Эмпирически подтверждено (диагностическая печать,
снята перед коммитом): `self._observability_store is None` уже в момент вызова `_publish_stop_summary`.

**Решение (лид, эскалация закрыта в тот же день):**

1. `ProcessModule.stop()` получил no-op хук-шаблон `_before_observability_teardown()`, вызываемый МЕЖДУ
   остановкой воркеров и `_flush_observability()` — единственная точка, где store-tap ещё жив, а воркеры
   уже остановлены. Любой другой процесс, не переопределяющий хук, ведёт себя бит-в-бит как раньше.
2. `ProcessManagerProcess` переопределяет хук методом `_stop_children_once()` — извлечённым из старого
   тела `shutdown()` блоком (`ProcessMonitor.stop` → `ProcessRegistry.stop_all` → лог о выживших →
   `_publish_stop_summary`). `shutdown()` тоже зовёт `_stop_children_once()` — это покрывает прямые
   вызовы `shutdown()` без `stop()` (например, runner'овский `finally` на ошибке до `stop()`).
3. Флаг `self._children_stopped` (инициализирован `False` в `__init__`, читается через `getattr(self,
   "_children_stopped", False)` — `shutdown()` может выполняться на частично сконструированном PM) делает
   метод идемпотентным: PM запускается той же `run_process_function`, что и дети (`spawner.py:120`), и
   `shutdown()` зовётся дважды — из `ProcessModule.stop()` (через хук) и повторно из `finally`
   `run_process_function`. Второй вызов теперь no-op для уже остановленных детей вместо повторного
   `stop_all` по мёртвым процессам.

**Правка ревью Task 1.6, it.1 (2026-09-26, major-находка):** до этой правки хук зовётся из `stop()` БЕЗ
`try`, а флаг `_children_stopped` ставился ДО работы `stop_all` — исключение из `stop_all` (или
`ProcessMonitor.stop()`) внутри хука отменяло и финальный дренаж/закрытие store-tap (`_flush_observability`
после хука в `stop()` не выполнялся), и саму возможность повторить `stop_all` из runner'овского `finally`
(флаг уже `True` → второй вызов — no-op). Репро ревьюера: `stop_all` бросает `RuntimeError` →
`stop() raised`, `store still wired = True`, `stop_all calls total = 1`; на `main` — `store still wired =
False`, `stop_all calls total = 2`. Исправлено двумя изолированными правками:
- вызов хука в `ProcessModule.stop()` обёрнут в `try/except Exception` — ошибка логируется
  (`self._log_error`, сам лог тоже в своём `try`) и не мешает дойти до `_flush_observability()`/`shutdown()`;
- `self._children_stopped = True` в `_stop_children_once()` переставлен ПОСЛЕ успешного возврата
  `stop_all` — при исключении флаг остаётся `False`, и следующий вызов реально повторяет `stop_all`.
  Первый повторщик — собственный `self.shutdown()` в конце `ProcessModule.stop()`, второй — `finally`
  раннера (при постоянном сбое попыток до трёх; на main было две). Сводка публикуется один раз — первая
  попытка до публикации не дошла. Hazard-тест на этот сценарий —
  `test_raising_stop_all_flushes_and_retries_on_shutdown`.

Результат: на штатном пути `stop_all` и публикация сводки выполняются один раз, пока store-tap ещё жив.
На пути сбоя (первый `stop_all` бросил) повтор идёт из `shutdown()` уже ПОСЛЕ `_flush_observability()`:
сводка публикуется один раз, но store-tap снят, и в `observability.db` она **не попадает** (ревью it.2,
`probe_it2.py once`: `stop_all calls=2`, `publish calls=1`, `store_alive_at_publish=[False]`). Принято как
есть: путь сбоя `stop_all` сам по себе аварийный, его голос — `_log_error` хука.
Три живых REDS (`backend_ctl/tests/test_stop_summary_live.py`) — зелёные.

### Отвергнуто

- **«Последнее сообщение в очередь PM».** `put()` на выходе заводит feeder-поток — тот самый источник
  зависаний L-2 (ADR-SRM-016), ради устранения которого сделан весь план `lifecycle-stop-ownership`.
- **Второй промоут-ключ в `store_tap.py` по образцу `ORIGIN_FIELD`** — см. «Контракт записи» выше.

### Последствия

- `reported=false` значит «не знаем», а не «потерь нет» — читающий сводку обязан различать эти два случая.
- `restart_process` и `stop_process(None)` (одиночная остановка вне `shutdown()`) публикацию сводки НЕ
  делают — она живёт только в `PM.shutdown()`, по дизайну (вне области этой задачи расширять).
- Слот на воплощение переживает `stop_process`/`restart` штатно (снимается только при `remove_process`/
  провале спавна) — но `exit_report()` читает его лишь в момент `shutdown()`, поэтому промежуточные
  чтения вне этого пути не планировались и не проверялись.
- Побочный эффект переноса `stop_all()`+логов в хук `_before_observability_teardown`: существующий
  `self._log_error("shutdown: дети ВЫЖИЛИ...")` (Ж-4/RS-3, старше этой задачи) и логи `stop_many` теперь
  ТОЖЕ доезжают до `observability.db` на пути `ProcessModule.stop()` — раньше store-tap был закрыт к
  моменту их вызова, как и для `_publish_stop_summary`. Заявлено по чтению кода (тот же путь до store-tap,
  тот же порядок), НЕ измерено живым репро с выжившим ребёнком — вне задачи 1.6.
- **Ещё один побочный эффект того же переноса (найдено ревью Task 1.6, it.1, не воспроизведено, вне
  `FILES`/`OUT OF SCOPE` этой задачи — только зафиксировано):** `GenericProcessManagerApp.shutdown`
  (останов watcher'ов, `SSM.shutdown`) теперь выполняется ПОСЛЕ `stop_all` — на `main` он шёл ДО. В окне
  между стартом `stop_all` и остановкой watcher'ов последний ещё жив и теоретически может разослать
  `reconfigure` уже умирающим детям. Не измерено живым репро.

## ADR-PMM-034: `system_ready_event` едет ребёнку наследованием через `Process(kwargs)`; источники ждут его перед первым `produce()` (Task 5.4, 2026-10-02)

**Статус:** принято — реализовано (Task 5.4 плана `transport-single-policy`); стенд-гейт (`queue_data_evicted` в `s0`) — за лидом.
**Дата:** 2026-10-02
**Refs:** [plans/transport-single-policy/phase-5.md](../../../plans/transport-single-policy/phase-5.md) (Task 5.4), ADR-116 (событие готовности системы)

### Контекст

На старте источник (`SourceProducer`) начинал `produce()` сразу, а сосед-потребитель ещё не читал свою очередь:
кадры вытеснялись (`queue_data_evicted` 24-41 за прогон в `s0`). Событие готовности системы
(`ProcessManagerProcess._system_ready_event`, его взводит один PM в `_announce_ready()` после boot-барьера)
до детей не доходило: `ProcessRegistry._create_process` вырезает `system_ready_event` из bundle custom,
потому что `mp.Event` на Windows-spawn пиклится только наследованием.

### Решение

1. **Проводка:** PM → `ProcessRegistry(system_ready_event=...)` → `Process(kwargs={"system_ready_event": ...,
   "parent_pid": ..., "exit_report": ...})` → `run_process_function(..., *, system_ready_event=None)` →
   атрибут экземпляра `_sources_ready_event` (runner ставит его ДО `initialize()`, потому что
   `GenericProcess` строит `SourceProducer` уже в `initialize()`) → `SourceProducer(ready_event=..., log_warning=...)`.
2. **Ожидание в `SourceProducer.run_loop`** — в потоке источника, до первого `produce()`: `ready_event.wait` кусками
   ≤ 0.05 с, между кусками проверяются `stop_event` и срок. Срок — `DEFAULT_PREROLL_TIMEOUT_S = 10.0`
   (модульная константа, читается в момент ожидания). Срок истёк → ровно одна строка `log_warning` с текстом
   `preroll` и старт. Стоп во время ожидания → выход без `produce()` и без WARNING. `ready_event is None` →
   без ожидания, поведение прежнее. Взведённое событие (рестарт процесса, процесс из switch после boot) → ожидания нет.
3. **Событие только читается.** Взводит его один PM; ни runner, ни ребёнок не зовут `set()`.

### Отвергнуто

- **Позиционный аргумент в `args=(...)`.** Шестой позиционный параметр `run_process_function` — `new_session`;
  событие попало бы туда молча. Поэтому — `kwargs` и keyword-only параметр (позиционный вызов → `TypeError`).
- **Bundle custom.** Bundle регистрируется в `process_state_registry` и сериализуется через `Queue`; сырой `mp.Event`
  там падает с `RuntimeError` на Windows-spawn. Ключ вырезается нарочно и вырезаться продолжает.
- **`attach_ready_event`.** Этим методом PM объявляет СВОЮ готовность, и ребёнок, получивший системное событие
  через него, взводил бы его сам (`_announce_ready` в конце `run()`) — источники отпустило бы первым же готовым ребёнком.
  Отдельный атрибут `_sources_ready_event` только читается.

### Последствия

- Взаимной блокировки нет: `_wait_boot_ready` ждёт собственное `ready_event` ребёнка, которое тот взводит в конце
  `run()` (после старта воркеров, регистрации команд и heartbeat) — кадр для этого не нужен, а ожидание источника
  идёт в его собственном воркер-потоке и `run()` не блокирует. Воспроизведение: фикстура `spawned_child` в
  `tests/test_t54_ready_event_wiring.py` ждёт `ready_event` настоящего spawn-ребёнка, пока системное событие не
  взведено и кадров 0; `tests/test_t54_generic_process_preroll_hazards.py` держит настоящий `GenericProcess` в preroll:
  якорь — собственное `ready_event` процесса (`own`, его взводит конец `run()`), оно взведено при `CALLS == []`
  (проверка через 0.3 с после якоря), и системный стоп после этого выводит раннер за ≤ 1 с.
- Готовность ≠ темп: ленивая загрузка модели в первом `process()` даст вытеснения и после `ready` — preroll их не лечит.
- Срок preroll — константа, ключа конфига нет (вне объёма). Повторный preroll при рестарте одного процесса — вне объёма:
  событие к тому времени уже взведено.

## ADR-PMM-035: `stop_budget` и `ChildProcessStop` поверх эскалации PM (Task 1.1, 2026-10-12)

**Статус:** принято — реализовано (Task 1.1 плана `lifecycle-owner-scope`); живой стенд — за лидом.
**Дата:** 2026-10-12
**Refs:** [plans/2026-10-03_lifecycle-owner-scope/plan.md](../../../plans/2026-10-03_lifecycle-owner-scope/plan.md) (Task 1.1), ADR-PMM-030 (метка ReaderGone), ADR-PMM-031 (внешний бюджет из внутреннего), ADR-BM-008 (область `Scope`)

### Контекст

Формула бюджета стопа жила двумя копиями: окна эскалации в `core/process_registry.py`, внешний бюджет
в `launcher/spawner.py` (`outer_stop_budget`, `_pm_graceful_budget`). PM читал `get_config("shutdown_timeout") or 5.0`
в двух местах. Ребёнок не знал своего бюджета. Эскалация `_stop_many` и `_stop_one` — две ручные цепочки
с блокирующими `join(N)`, которые стражи G6 R3/R4 держали в allowlist как «FROZEN Ф1».

### Решение

1. **`core/stop_budget.py`** (только stdlib): константы окон (`STOP_POLL_S`, `TERMINATE_GRACE_S`, `KILL_CONFIRM_S`,
   `PM_TEARDOWN_MARGIN_S` — значения прежние), `DEFAULT_SHUTDOWN_TIMEOUT_S = 5.0`, `INFRA_STOP_S = 1.0`,
   `CHILD_STOP_FRACTION = 0.8`, `KILL_RESERVE_S`, `SHUTDOWN_TIMEOUT_KEY`. Функция `stop_budget(shutdown_timeout)`
   даёт `work_s`, `infra_s`, `pm_graceful_s`, `pm_total_s`, `outer_s` (5.0 → 3.0 / 1.0 / 5.0 / 7.0 / 8.5).
   `None` и `0` — умолчание; NaN, ±inf, отрицательное — `ValueError`; `bool` и нечисловое — `TypeError`
   (иначе ошибка всплыла бы на открытии области, посреди стопа).
2. **`core/child_process_stop.ChildProcessStop`** — один объект на ГРУППУ детей, соответствует `Stoppable`:
   `request_stop()` (события живым), `join_until(deadline)` (опрос всей группы за проход, метка
   `on_confirmed_dead` в момент наблюдения смерти, одна на имя), `kill()` (не блокирует: `terminate()` живым),
   настоящий `kill()` — из `join_until` на первом проходе, где `now >= min(начало + terminate_grace_s,
   deadline - kill_confirm_s)`; `survivors()` (по набору подтверждённых: не в выживших ⇒ метка была);
   `close()` (проход наблюдения, выживших не метит).
3. **`ProcessRegistry`:** `stop_one`/`stop_many`/`stop_all` — один путь `_stop_many`: шаг (а) и сборка группы
   (`_build_child_stop`, шов для Task 1.2), затем временная область `open_scope("pm/stop", budget_s=timeout,
   kill_reserve_s=KILL_RESERVE_S)` с записью `children`. Порядок фаз живёт один раз — в `Scope`. Окна прежние:
   graceful `timeout`, затем `TERMINATE_GRACE_S`, затем `KILL_CONFIRM_S`. `timeout` приводится без исключений
   (≤ 0 → 0.0; NaN, ±inf, `None`, `bool`, нечисловое → 5.0 с предупреждением).
4. **Словарь ребёнку:** `ProcessRegistry(child_stop_budget=stop_budget(shutdown_timeout PM))` → ключ
   `stop_budget` в конфиге каждого ребёнка (`setdefault`: явный ключ процесса сильнее; копия на ребёнка).
5. **Читатели:** PM (`_stop_children_once`, `stop_process(None)`) и спавнер читают `stop_budget(...)`;
   `outer_stop_budget` и `_pm_graceful_budget` удалены. `stop(timeout=X)` с `X ≤ 0`, NaN или inf берёт
   умолчание с предупреждением и не бросает (обработчик сигнала). Следствие: `stop(timeout=0)` раньше давал
   внешний бюджет 3,5 с, теперь 8,5 с — `X ≤ 0` как бюджет бессмыслен, умолчание держит внешний бюджет
   не меньше внутреннего бюджета PM; `X` до PM не доходит, он меняет только `join` спавнера.
6. При опоздании фазы 2 от 1,0 с окно terminate равно 0 (настоящий `kill()` уходит сразу за `terminate()`
   по границе `deadline - kill_confirm_s`), окно подтверждения сохраняется — так и задумано (ревью р.2).
7. **Контракт модулей:** `stop_budget.py` и `child_process_stop.py` — внутренние (`core/`), из `__init__.py`
   и `interfaces.py` модуля не экспортируются; `Stability: lite`.
8. Стражи: из allowlist удалены R3/R4 `process_registry.py`, R5 `spawner.py`, R5 `process_manager_process.py`
   (71 → 67); причина «FROZEN Ф1» ни у одной записи не осталась.

### Отвергнуто

- **Запись области на процесс (О2).** Последовательное ожидание по записям не видит смерть соседа дальше
  по списку — а её метка ReaderGone может быть тем, что отпускает ожидаемый процесс (итерация 2 Task 1.2).
- **Блокирующий `kill()`.** Резерв kill умножался бы на число застрявших (зонд CTO: 0.80 с вместо 0.3 с).
- **Обёртки совместимости для `outer_stop_budget`/`_pm_graceful_budget`.** Вторая копия формулы — то, что
  убирает задача; живых вызывающих вне тестов нет.

### Для 1.2

- (а) `Services/otel_export/config.py:237-243` выводит дефолт flush 3000 мс из «бюджета останова 5 с» —
  после 1.1 `work_s` = 3,0, flush займёт весь сегмент `work`.
- (б) Запас до `terminate()` от PM равен `0,2 × pm_graceful_s` (0,2 с при 1,0; 1,0 с при 5,0): корень ребёнка
  в 1.2 обязан уложить в него и свой резерв kill; числа 1.2 перепинит по замеру стенда.
- (в) Словарь `stop_budget` считается при создании PM: если `shutdown_timeout` меняется на лету, словарь
  ребёнка и чтение PM на стопе расходятся.
- (г) Типизированный `GenericProcessConfig` молча отбрасывает ключ `stop_budget` (extra=None, атрибута нет); до раннера словарь доезжает в `custom.process_config`. Читатель 1.2 берёт сырой конфиг или заводит поле.

### Дополнение Task 1.11 (2026-10-27): окно стопа на ребёнка

- **Ключи.** `stop_window_s` — верхний уровень конфига процесса (из рецепта — поле `Any`, значение идёт сырым до
  реестра); `max_stop_window_s` — конфиг PM/оркестратора, потолок `C` (по умолчанию `g`). Константы —
  `STOP_WINDOW_KEY` / `MAX_STOP_WINDOW_KEY` в `core/stop_budget.py`; проверка — одна функция `valid_window_s`
  (годно: число, не `bool`, конечное, `> 0`; негодное — ключа нет + WARNING без значения).
- **Владелец карты окон — реестр.** `w_i = min(stop_window_s, C)` (обрезка — WARNING с числами) пишется при
  создании воплощения и снимается в `remove_process`. Есть ключ хоть у одного имени группы — `ChildProcessStop`
  получает `windows_s` по всем именам (без ключа — скаляр вызова, у `children` — `g`); область `pm/stop` —
  `max(timeout, max w_i)`. Ключей нет — прежний путь байт в байт; исключение: путь `children` при `C > g` —
  `windows_s` по всем именам (имя без ключа получает `g`), потому что область `children` считается от `G`
  (иначе ребёнок без ключа дожил бы до `G`). Ребёнок с ключом — `stop_budget(w_i)` через
  `setdefault`.
- **Новый инвариант `ChildProcessStop`.** Без `windows_s` до `kill()` сигналов нет; с `windows_s` — сигнал имени
  только по его сроку `min(request_stop + w_i, deadline)` и только без abort (порядок прохода: опрос → abort →
  сроки имён; 1.9b D4 — `handed_over`). Kill имени — в его terminate + `TERMINATE_GRACE_S`, в фазе 3 тоже
  (групповой зажим `deadline − KILL_CONFIRM_S` его не трогает); `kill()` области и групповой kill пропускают
  имена, которым слали по имени.
- **Отвергнуто:** группа на каждое окно — не видит смерть соседа и множит `join_until` (см. «Отвергнуто» выше);
  `g → G` для бюджета ребёнка без ключа (`process_manager_process.py:172`) — дало бы `work_s` 0,8·G − 1 внутри
  окна PM `g`.

## ADR-PMM-036: корень PM — `_ChildrenStop` в `work`, бюджет `pm_total_s + infra_s`, код 76 у монитора (Task 1.2a, 2026-10-12)

### Решение

- Корень PM (ADR-PM-054) — бюджет `pm_total_s + infra_s` (`_root_budget`), `DEFAULT_STOP_BUDGET =
  stop_budget(None)`. `work` PM: `summary` (`_stop_summary`), затем область `children` (срок `pm_graceful_s`
  из словаря, резерв `KILL_RESERVE_S`) с одним Stoppable `_ChildrenStop`. LIFO: дети → сводка; затем
  `transport` (`console_close`, `backend_ctl` — после детей, ответ на `system.shutdown` уходит через сокет).
- `_ChildrenStop.request_stop()`: СНАЧАЛА синхронная пауза монитора `ProcessMonitor.stop(wait=True,
  timeout=infra_s)`, ЗАТЕМ реестр читается (поздно — смена топологии) и `ProcessRegistry.children_stop(
  mark_reader_gone=True)` получает фазу 1. Группа строится в `request_stop`, не при регистрации.
  `result()` — карта шага (а) + `False` для выживших; без опоры на `close()` выжившего.
- Нарушение «`cancel()` не блокирует»: пауза монитора держит фазу 1 PM ≤ `infra_s` (1,0 при g = 5,0;
  0,2 при g = 1,0). Без синхронной паузы итерация в полёте перезапустила бы ребёнка с уже взведённым
  `stop_event`.
- `EXIT_SURVIVORS = 76` (`core/stop_budget.py`): ребёнок закрыл корень, но в отчёте остались выжившие.
  `ProcessMonitor._handle_dead_process`: 76 → статус `stopped`, supervisor-событие `survivors` уровня
  `warning`, `_try_auto_restart` не зовётся.
- `GenericProcessManagerApp._own_work`: СНАЧАЛА `super()._own_work(work)` (дети PM), ЗАТЕМ `state_store`,
  `recipe_watcher`, `observability_watcher` — LIFO закрывает watcher'ы и SSM раньше конца детей и сводки,
  как прежний `shutdown()`. **Порядок watcher'ов/SSM и детей заменён ADR-PMM-040** (дети — в `_own_work_late`,
  закрываются раньше воркеров, watcher'ов и SSM). Сигнал детям уходит раньше SSM: фаза 1 `work` взводит `request_stop` всех
  записей сегмента до LIFO-фазы 2.
- Известный предел: на пути `shutdown()` без `stop()` ошибка фазы 1 детей пишется в `errors` корня дважды (фаза 1 и повтор из `join_until`); на пути раннера (`stop()` + `close_root()`) — один раз. Снять дубль можно только правкой `base_manager` (`cancel()` зовёт фазу 1 без аккумулятора).

### Отвергнуто

- Барьер в `work` приложения после `super()._own_work(work)`: SSM и watcher'ы закрывались бы до сигнала
  детям — порядок не тот, что сегодня на пути раннера.
- Отдельная запись `monitor` в корне: пауза монитора обязана предшествовать первому `stop_event` — это
  внутренний порядок одной записи, не порядок двух.
- Флаг `_children_stopped` и хук `_before_observability_teardown`: единственность даёт корень.

## ADR-PMM-037: Ожидание стопа вычерпывает свои каналы (Task 1.8, L-9, 2026-10-19)

**Статус:** superseded by ADR-PMM-039 (2026-10-25); страховка, не основной путь; код FROZEN, не удалять (стадия 0 — `docs/reviews/2026-10-19_lifecycle-1.8-stage0.md`; реализация — Task 1.8 плана `lifecycle-stop-ownership`).

### Контекст

Одиночный `process.stop` (и `process.restart`, рестарт супервизора живого ребёнка, `topology.apply`, откат switch,
`recipe.activate`) исполняется синхронно внутри `router_manager.receive()` потока `message_processor` PM — единственного
читателя каналов PM system/state/observability. Все пути сходятся в `ProcessRegistry._build_child_stop` →
`ChildProcessStop.join_until`, где PM спал `time.sleep(pause)` до выхода ребёнка (до `stop_process_timeout` = 5 с).

Ребёнок на выходе ждёт без срока (`release_feeders_at_exit`, ADR-SRM-016, `system_stop=False`), пока feeder каждой
НЕмаркированной очереди сольёт буфер в pipe: очереди PM метки «читатель ушёл» не имеют и иметь не должны (PM жив).
Pipe `mp.Queue` на Windows держит ~8 КБ; хвост больше — ребёнок ждёт читателя, читатель (PM) ждёт ребёнка. Развязка —
`terminate` через 5 с (exitcode -15, отчёт ребёнка «lost»).

Замеры. Проба на настоящем хуке: хвост 1,6 / 4,8 КБ — выход; 9,6 / 19 / 38 КБ — висит, пока читатель не вычерпает,
после — exit 0. Проба ревьюера стадии 0 (K сообщений по 321 Б): K=15 — выход за 0,55 с независимо от вычерпывания;
K=120 без вычерпывания — жив через 3 с (ожидание 3,03 с, только после ручного вычерпывания), с вычерпыванием —
0,56 с, exit 0, 120 сообщений в буфере. Стенд T5.3 круг 2: 2 робота — 4 зависания из 5 (ответ PM 5,05 с,
`not reported/lost: ['devices']`), 1 робот — 0 из 4. Замер на живом стенде (лид, 2026-10-19): переполнена
очередь `ProcessManager.system` (не state и не observability); хвост devices после t0 — 12 сообщений / 3838 B;
поток PM стоит в `child_process_stop.py:221` (`join_until`) под `_cmd_process_stop`.

### Решение

- `ChildProcessStop(..., idle=)` (D2): kwarg `idle: Callable[[float], None] | None`; по умолчанию `time.sleep`
  (имя берётся в момент вызова). `join_until` ждёт между проходами `idle(pause)`. `idle` бросил — один WARNING на
  объект и `time.sleep(pause)`; путь стопа не бросает. Эскалация, `_confirm`, метка ровно один раз, бюджеты
  (5,0 + 1,0 + 1,0 = 7,0 с, ADR-PMM-031/035) не меняются.
- `ProcessRegistry.stop_wait_idle` (D3): атрибут, по умолчанию `None`; `_build_child_stop` передаёт его в
  `ChildProcessStop(idle=)` — покрыты `stop_one`, `stop_many`, `stop_all`, `children_stop`.
- `ProcessManagerProcess._stop_wait_idle(pause_s)` (D4): `RouterManager.pump_inbound()` (ADR-RTR-014) переносит
  входящее из pipe каналов текущего `receive` в FIFO-буфер роутера, затем досыпает остаток паузы. Ставится в реестр
  сразу после его создания. Сбой `pump_inbound` — один `_log_error` за жизнь PM, ожидание продолжается сном.
  Обработчики команд, `stop_process`, `restart_process`, топология не менялись.

Ответ команды остаётся синхронным и приходит после подтверждённой смерти ребёнка — как сегодня; внутри ожидания не
исполняется ни одна команда; порядок сообщений сохранён (меняется только момент ухода из pipe). Одна точка
закрывает все пути.

### Отвергнуто

- **Вычерпывание с диспетчеризацией** (подвид «разбирать входящее в ожидании»): внутри `restart_process` между
  stop и `create_and_register` исполнился бы `topology.apply` — дубли и сломанный реестр (реентерабельность).
- **Ожидание в другом потоке** (отложенный ответ, `manages_own_reply` + `reply_to_request`): `message_processor`
  сегодня неявно сериализует рестарт, switch и прочие команды PM (`process_monitor.py:1480-1481` на это опирается);
  вынос ожидания требует FIFO жизненного цикла и разбора гонок со всеми командами PM.
- **Отпуск feeder по таймауту** (`cancel_join_thread` по сроку): обрезает сообщение живому медленному читателю
  (решение владельца, `project_graceful_stop_debt`).
- **Метка «читатель ушёл» на очередях PM**: PM жив; метка нарушила бы правило ADR-PMM-030 «True ⇒ метка» и
  ADR-SRM-016.

### Следствия и пределы

- Предел вычерпывания — 2 × 4096 − 1 сообщений на канал (потолок `POLL_DRAIN_CEILING`, ADR-RTR-014): при потопе в
  окне стопа вычерпывание канала встаёт, блокировка может вернуться; об упоре — один WARNING за эпизод с именем
  канала (без содержимого). На стенде не измерено.
- Heartbeat и прочие сообщения, ушедшие в буфер, разбираются после возврата обработчика, а не во время ожидания;
  окно короче прежнего, потому что ребёнок выходит быстро.
- **Не покрыто — системный стоп** (`system.shutdown`): `message_processor` PM закрывается раньше детей (LIFO корня,
  ADR-PMM-036), `pump_inbound` в потоке раннера не работает (`depth == 0`) — защиты на этом пути нет. Замер стенда
  2026-10-19 до фикса: `system.shutdown` с 2 роботами — 0 зависаний из 7 (выход PM 1,47–1,92 с, exitcode 0, у devices
  на входе в хук `buffered=0`). Почему ноль — не установлено; при воспроизведении — отдельная задача.
- **Две политики одного класса.** Блокирующее ожидание на приёмном потоке для `request()` — громкий отказ
  (`RouterReentrantRequestError`), для ожидания стопа — «ждать, вычерпывая». Какая политика фреймворка единая —
  открытый вопрос (`docs/claude/OPEN_QUESTIONS.md`), конечное состояние — ожидание вне `message_processor` с FIFO
  действий на ребёнка или протокол стопа (Task 3.1 `lifecycle-stop-ownership`).

**Reversible:** yes (снять присвоение `stop_wait_idle` в PM — стоп вернётся к `time.sleep`).
**Refs:** `plans/lifecycle-stop-ownership.md` (Task 1.8), `docs/reviews/2026-10-19_L-9_pm-stop-exit-hang.md`,
`tests/test_child_stop_idle_acceptance.py`, `tests/test_pm_stop_drains_own_queue_acceptance.py`,
`tests/test_stop_wait_idle_hazards.py`.

## ADR-PMM-038: `system.shutdown mode=force` — срок стопа детей от команды, kill фазой 3 области, без таймера (Task 0.2 gui-graceful-close, 2026-10-20)

**Статус:** accepted (стадия 0 — два раунда ревью Opus, решения лида; план `plans/2026-10-20_gui-graceful-close/plan.md`, Task 0.2).

### Контекст

`system.shutdown` взводит общий `system_stop_event` (Task 1.1 `lifecycle-stop-ownership`). Здоровая система гаснет за
0,70–1,92 с, но зависший ребёнок получает `terminate` только через `work_s` 5,0 с от фазы 1, `kill` — ещё через 1,0 с,
подтверждение — +1,0 с (`core/stop_budget.py`, ADR-PMM-035). Агенту и GUI нужен быстрый стоп без ручного убийства процессов.

### Решение

- `_cmd_system_shutdown` принимает `mode` (`graceful` по умолчанию | `force`) и `deadline_s` (только `force`, 0.1..5.0 с
  включительно, по умолчанию 1.0). Ошибка — `{"error": "mode: graceful|force"}` / `{"error": "deadline_s: 0.1..5.0"}`
  (в том числе `bool`, не число, NaN/inf, целое вне диапазона вроде `10**400`); ни одно событие при ошибке не
  взводится. Без `mode` — прежний путь и прежний ответ; неизвестный `mode` (включая `None` и другой регистр) теперь
  ошибка.
- `force`: СНАЧАЛА `_ChildrenStop.set_force_deadline(time.monotonic() + deadline_s)`, затем те же события; INFO
  `force: срок стопа детей <d> с`; ответ сразу, с `mode` и `deadline_s`. Повторный `force` срок не сдвигает: ответ
  несёт ДЕЙСТВУЮЩИЙ (первый) `deadline_s` и `"already_set": true`, INFO `force: срок уже стоит (<d> с), повтор не
  меняет`. Нет `_children_stop` (команда до `work`) — WARNING и graceful, в ответе `"mode": "graceful"`.
- `_ChildrenStop` хранит срок (`_force_at`, первый вызов выигрывает) и флаг `_killed`. `join_until(deadline)` отдаёт
  группе `min(deadline, _force_at)`, пока `kill()` не звали, — в том числе группе, созданной позже команды. `kill()`
  ставит `_killed` ДО делегирования: фаза 3 области (`base_manager/core/lifetime.py`, `_phase3`) зовёт тот же
  `join_until`, и там срок обрезаться не должен — иначе `kill` без окна `terminate` и ложные «ВЫЖИЛИ» (код 76).
- Добивание — штатная фаза 3 области: `kill()` → `terminate` → `kill` по бюджету `ChildProcessStop`. Нового потока,
  таймера и вызова `.kill()`/`.terminate()` в PM нет — правило R4 (`scripts/lifecycle_guards/tables.py`) не растёт.
- `backend_ctl`: `BackendDriver.system_shutdown(mode, deadline_s, wait, wait_timeout)` (срок запроса 6,0 с, ожидание
  закрытия сокета через `connection_lost`) и MCP-инструмент `system_shutdown` класса `escalated`.

### Отвергнуто

- **`threading.Timer`, зовущий `cs.kill()` по сроку**: новое нарушение R4 сверх лимита файла PM (лимит поднимает только
  владелец), гонка опоздавшего таймера с фазой 3, лишний поток вне области.
- **Обрезка срока и в фазе 3** (без флага `_killed`): фаза 3 получала уже прошедший срок — `kill` без окна `terminate`.
- **Сокращение собственного срока детей** (`work_s`): это протокол стопа ребёнка (Task 3.1), не команда PM.

### Пределы

- (а) До LSO 1.9b команда ждёт в очереди до 5 с, если `message_processor` PM занят одиночным `process.stop`; поэтому
  срок запроса драйвера 6,0 с. L-тесты этот случай не проверяют.
- (б) Исходов по процессам нет до LSO 1.10 и Task 1.1/1.2: драйвер отдаёт `outcomes: None`; итог — строки PM
  `Process '<name>' did not stop in <N>s, terminating...` и сводка `_stop_summary`.
- (в) `force`, пришедший, когда фаза 2 детей уже идёт и `join_until` уже вызван с прежним сроком, срок не сокращает
  (PM в стопе глух — отчёт остатка L-9). `force`, пришедший во время фазы 1 детей, ждёт в потоке команд PM до
  `infra_s` (`request_stop` синхронно ставит монитор на паузу под тем же `_lock`). Предел до Task 1.1.
- (г) `kill` — не раньше конца join воркеров PM: фаза 2 корня идёт LIFO (`process_module/core/process_module.py`,
  порядок регистрации в `work`). Цену мерит L6 (`backend_ctl/tests/test_system_shutdown_force_live.py`).
- (д) `force` с `deadline_s` меньше обычного стопа (0,7–1,8 с) обрывает и здоровых детей посреди их стопа. Срок самих
  детей (`work_s` от 5,0 с, `stop_budget.py`) `force` не меняет.
- (е) Task 1.4 (ADR-PMM-044): ответ дополнен полями `accepted`/`phase`. Первый `graceful` и свежий `force` —
  `accepted: True`; `force` поверх идущего graceful — `escalated: True`; повтор `graceful` — `accepted: False,
  reason: "already_stopping", phase` (без новых событий в фазе `pre_stop`); повтор `force` — `already_set` +
  `accepted: False, reason` (без `phase`). Прежние поля и литералы не менялись.

**Reversible:** yes (без `mode` команда идёт прежним путём; снять `set_force_deadline` — `force` станет graceful).
**Refs:** `plans/2026-10-20_gui-graceful-close/tasks/0.2.md`, `tests/test_system_shutdown_force.py`,
`backend_ctl/tests/test_system_shutdown_driver.py`, `backend_ctl/tests/test_system_shutdown_force_live.py`.

## ADR-PMM-039: Команды жизненного цикла PM исполняет `KeyedExecutor` вне `message_processor`; ответ — после подтверждённой смерти (Task 1.9b, L-9, 2026-10-25)

**Статус:** accepted (2026-10-25; стадия 0 — три раунда: `docs/reviews/2026-10-21_task-1.9b-stage0-opus.md`, `2026-10-25_task-1.9b-stage0-r2-opus.md`, `2026-10-25_task-1.9b-stage0-r3-teamlead.md`; реализация — Task 1.9b плана `lifecycle-stop-ownership`). Заменяет ADR-PMM-037 как основной путь.

### Контекст

ADR-PMM-037 лечил L-9 вычерпыванием: одиночный `process.stop` исполнялся внутри `receive()` потока `message_processor`, и PM
досыпал паузу, перенося входящее в буфер. Это обход, а не причина: пока стоп ждёт смерти ребёнка, PM глух к
`supervision.status` и прочему; неявная сериализация «рестарт/switch/стоп» держалась на том, что поток один (допущение
`monitor/process_monitor.py`, докстринг у `process.restart`). Task 1.9a дал механизм (`KeyedExecutor` ADR-WRK-005, развилка
по регистрации ADR-CMD-006, `reply` ADR-RTR-015), Task 1.9m — владельца (`ExecutorManager`, ADR-WRK-006). Здесь — политика PM.

### Решение

- **D1. Один исполнитель, два адаптера.** `executor_manager.create("pm-lifecycle", {"kind": "keyed", "serial": True},
  should_reject=_pm_stopping)`: ВСЕ операции жизненного цикла строго последовательно (параллельные стопы разных детей на
  гонки реестра не проверены). Адаптеры — объекты с `submit(...)`, зарегистрированные в менеджере: `pm-lifecycle-submit`
  (считает операции в полёте) и `pm-transition-gate` (класс T). Создание и обе `register` — в `initialize()` между
  `super().initialize()` и регистрацией встроенных команд; `executor_manager is None` — ERROR и `initialize()` → `False`.
  Обработчики `_cmd_*` не менялись.
- **D2. Класс команды задаёт регистрация** (`executor=`, `key_from=`, `targets=`), а не отправитель и не роутер.
  L (всегда исполнитель): `process.create/start/stop/restart`, `topology.apply`, `wire.setup/teardown`, `recipe.activate`.
  T (исполнитель, только если цель в переходе, иначе на месте): `process.relay/pause/resume`, `telemetry.broadcast`,
  `observability.tail.subscribe_all/unsubscribe_all`. R (читают сразу), S (`system.shutdown` — никогда исполнитель).
  Полная таблица с `файл:строка` — [`docs/maps/pm-lifecycle-commands.md`](../../../docs/maps/pm-lifecycle-commands.md);
  здесь не копируется. Вложенная дверь (`process.command`) отвечает через тот же `reply`.
- **D2 (дополнение, вердикт CTO 2026-10-26, ревью ветки р.1 находка 1).** Классы L и T делят ОДИН FIFO `pm-lifecycle`, но
  не один потолок. `max_pending = L_CAP + T_CAP` задан явно в `create(...)` (константы PM `_L_CAP = 64`, `_T_CAP = 64`;
  `T_CAP` — оценка до замера S3, число владельцу после S3). Шлюз `_TransitionGate` ведёт СВОЙ счётчик отложенных T
  (отдельно от счётчиков перехода `_LifecycleSubmit`): проверка и `+1` под `_routing_lock` ДО подачи; T сверх `T_CAP` —
  ответ `{"success": False, "error": "executor_busy"}` из шлюза тем же `reply`; `-1` в `finally` вокруг `reply` (в том
  числе при отказе исполнителя и при исключении). `telemetry.broadcast` (T, `targets="all"`) идёт через тот же шлюз и
  счётчик. `executor_busy` пишет только `CommandManager` — одна строка WARNING на отказ; PM строку не дублирует. До этого
  решения (`8254c6f57`) потолок 64 был общий, и поток `process.relay` под `topology.apply` вытеснял `process.stop`.
- **D3. Чтение без нового лока.** `_routing_lock` как был (листовой, правило «лок не держится поверх ожидания, сна,
  спавна, IPC»); `wire.status`, `supervision.status`, `topology.get` берут снимок словарей — единственное исключение из
  «не менять обработчики».
- **D4. Один владелец стопа.** Предикат `_pm_stopping() = system_stop_event or _children_stopping`.
  `ChildProcessStop(should_abort=)` опрашивается каждый `STOP_POLL_S` и возвращается досрочно (`aborted`, без метки, без
  `terminate`); `ProcessRegistry.stop_abort` передаётся ТОЛЬКО во временную область `_stop_many`. Группа детей корня
  (`_ChildrenGroupStop`) не прерывается: она и есть стоп после прерывания, срок и эскалация прежние (ADR-PMM-036/038).
  `_ChildrenStop.request_stop()` в фазе 1: `_children_stopping = True` → `executor.request_stop()` + `join_until` (один срок
  `infra_s` на исполнитель и паузу монитора; на потоке самого исполнителя не ждёт) → стоп детей в `finally`.
  Прерванный стоп — WARNING «стоп '<имя>' прерван системным стопом», не ERROR «жив после kill».
  **Сиды `apply_topology` читают прерванный стоп так же (ревью р.1 п.1, исключение из «Не менять», согласовано лидом
  2026-10-26; только два сида, `apply_topology` и `TopologyManager` не тронуты).** `False` из `stop_many` при
  `_pm_stopping()` — не «зависший». `_topology_stop_all`: одна строка WARNING «system stop: children handed to the root
  stop: [имена]», без ERROR и без `_publish_unstoppable_alert`; результат `False` прежний. Откат (фаза A): одна строка
  WARNING «системный стоп … пересоздание пропущено», без ERROR и alert; фазы C–E (provision/create/start) при
  `_pm_stopping()` не идут (`restore` пуст: `_topology_create` всё равно отказывает после системного стопа, Task 1.2).
  Предикат тот же, что у `stop_abort`; один источник. Без системного стопа поведение прежнее (ERROR + alert). Причина:
  до правки стоп посреди `topology.apply` публиковал в state/hub alert с именами, включая здорового ребёнка, и два
  ERROR при штатном стопе; ответ нёс `unstoppable: [other, slow]`. Вариант «передавать `stop_abort` только из
  `stop_process`» отвергнут: стоп снова получил бы двух владельцев.

### Инварианты (контракт)

- **I1 (условно): один владелец ребёнка — при `join_until=True`.** Системный стоп во время стопа в исполнителе: очередь
  снимается, текущая операция возвращается за ≤ 0,2 с, потом дети. При `False` — ERROR в лог, I1 не заявлен. Не
  прерываются участки: `process.start()`, `apply_priority` (0,1 с), `remove_process`, `_wait_started_ready`,
  `_resume_monitor` в `finally` `apply_topology`.
- **I2: опись полна.** У каждой команды и не-командного писателя есть решение и `файл:строка` (карта выше); relay в цель в
  переходе идёт через исполнитель.
- **I3: ответы прежние, кроме перечня.** (а) команда с `key_from` без ключа: `process.stop` и прочие получают
  `{"success": False, "error": "key_missing", "command": <имя>}` вместо `{"error": "process_name required"}` и текста relay;
  (б) новые отказы `system_stopping` (операция снята из очереди) и `executor_busy` (очередь на потолке);
  (в) прерванный стоп — `success: False`. Литерал `system_stopping` — только для снятых из очереди; прерванная
  текущая операция отвечает так, как `_cmd_process_stop` отвечает при `stop_process == False`.
  (г) (Task 1.10) `outcome` — только в ответах `_cmd_process_stop` / `_cmd_process_restart`; отказы исполнителя
  (`key_missing`, `system_stopping`, `executor_busy`) без него. У прерванного системным стопом одиночного стопа ключа
  `error` по-прежнему нет: `{"success": False, "process_name", "outcome": "handed_over"}`. Исключение обработчика после
  фазы стопа (например, в рестарте после `remove_process`) отвечает прежним конвертом ошибки без `outcome`: оно не ловится.
- **I4: PM жив.** `message_processor` и `supervision.status` отвечают весь одиночный стоп и `topology.apply`.
- **I5: L не отказывается из-за ждущего T; при `T_pending = T_CAP` у L не меньше `L_CAP` мест.** Следует из
  `max_pending = L_CAP + T_CAP` и счётчика T в шлюзе: отказ по ёмкости получает T, не L. Проверка — H12
  (`test_lifecycle_fifo_hazards.py`) и юнит счётчика (`test_transition_gate_counter.py`).

### Дополнение (Task 1.10, 2026-10-27): честный итог стопа `outcome` рядом с `success`

Источник — CTO §7 D3 (1): `success: True` и при `terminate`. `success` не меняется (смерть подтверждена; для рестарта —
стоп подтверждён и новый инстанс создан). Спецификация и стадия 0 — `plans/lifecycle-stop-ownership/tasks/T1.10.md`.

- **D1. Пять значений, источник — шаг эскалации, не exitcode.** `exited` — этому имени не доставлен ни `terminate()`, ни
  `kill()`; `terminated` — смерть подтверждена после доставленного ему `terminate()`; `killed` — после доставленного ему
  `proc.kill()`; `handed_over` — не подтверждена, стоп прерван системным стопом (D4 выше); `survived` — не подтверждена без
  прерывания. Exitcode не годится (замер на Windows: сам — 0, `terminate()` и `kill()` — −15; ребёнок, вышедший сам с
  кодом ≠ 0, неотличим от убитого).
- **D2. `ChildProcessStop.outcomes() -> dict[str, str]`.** Множества `_terminated` и `_killed` на имя заполняются там,
  где сигнал доставлен этому имени (не флаги группы `_kill_started_at` / `_real_kill_sent`). Метод начинает с
  `_observe()` (последний проход, как `survivors()`), затем один снимок; `on_confirmed_dead` по-прежнему ровно один раз.
- **D3. `ProcessRegistry`.** `_stop_many` строит `result` и итоги из ОДНОГО снимка `outcomes()` (`success` ⇔ итог в
  `exited | terminated | killed`). `stop_outcome(name)` — итог последнего стопа текущего воплощения; `add_process` того же
  имени сбрасывает в `None`; призраки и уже мёртвые запись не трогают. `call_stop_outcome(name)` — итог в последнем
  `_stop_many` этого потока (для PM). Без нового лока. `IProcessRegistry` не меняется (оба метода — у конкретного реестра).
- **D4. Ответ PM.** `_cmd_process_stop` / `_cmd_process_restart` отвечают `{"success", "process_name", "outcome"}`;
  `outcome` — итог стопа ЭТОГО вызова. Один боковой канал — в реестре: `ProcessRegistry.call_stop_outcome(name)` отдаёт
  итог последнего `_stop_many` этого потока (`threading.local`; имя, не дошедшее до `ChildProcessStop`, — `None`),
  `reset_call_stop_outcomes()` сбрасывает его. Сбрасывают читатели: оба обработчика сбрасывают канал до вызова и
  читают после (поток исполнителя переиспользуется — без сброса короткий путь или отказанный рестарт вернули бы итог
  прошлой операции); `stop_process` канал не трогает, `add_process` сбрасывает только `stop_outcome`, не канал вызова.
  Канала в PM нет. Публичные `stop_process` / `restart_process -> bool` и `interfaces.py` не менялись.
  `supervision.status` — поле `stop_outcome` на запись процесса = `registry.stop_outcome(name)`.

| Путь | `success` | `outcome` |
|---|---|---|
| стоп живого ребёнка | как раньше | D1 |
| имени нет в реестре / процесс уже мёртв | как раньше | `None` |
| рестарт: стоп подтверждён, `create_and_register` упал | `False` | итог фазы стопа |
| рестарт отказан до фазы стопа | как раньше | `None` |
| стоп прерван системным стопом | `False` | `handed_over`, ключа `error` нет |
| отказ исполнителя | как раньше | ключа нет |

Не входит: сводка стопа ADR-PMM-033 и запись стора; стоп корня — см. ADR-PMM-042;
код 76; GUI; парсеры `backend_ctl`.

### Альтернативы

**A. Исполнитель вне `message_processor` (выбрано).** Плюс: причина L-9 устранена (поток читает всегда), одно
место сериализации, ответ после смерти ребёнка. Минус: класс команд надо описать по регистрации, ответы при ошибке
меняются (I3), I1 условен.

**A1. Ёмкость L и T (вердикт CTO 2026-10-26): один FIFO, `max_pending = L_CAP + T_CAP`, счётчик T в шлюзе (выбрано, вариант
(д)).** Порядок на одной цели прежний (R8/R9), L защищён по построению, слой — PM, `worker_module` не тронут. Отвергнуты:
(а) паркование T в шлюзе и слив после L — меняет порядок T/L на одной цели и заводит вторую очередь со своим потолком:
больше механизма, слабее гарантия; (б) резерв ёмкости под L внутри `KeyedExecutor` — тащит политику PM в `worker_module` и
трогает API исполнителя, общий с полосой Р2 (`register_command(executor=)`); (в) ключ `topology.apply` — имена diff вместо
`"all"` — только снижает частоту (64 relay в `slow` при стопе `slow` дают тот же отказ `process.stop other`), ключи diff на
подаче неизвестны; улучшение потом, `docs/claude/OPEN_QUESTIONS.md`.

**B. Оставить вычерпывание (ADR-PMM-037).** Плюс: уже работает, ноль нового кода. Минус: PM глух на время стопа; не
покрывает системный стоп; две политики ожидания на одном классе.

**C. FIFO на каждого ребёнка (параллель по ключам).** Отвергнуто: гонки реестра при параллельных стопах не проверены; один
исполнитель сегодня, параллель потом одной настройкой по замеру.

**D. Ожидание как политика `request()` ((в), решение CTO D2).** Отвергнуто: меняет контракт ADR-RTR-011 для всех.

**E. `manages_own_reply` для класса T.** Несовместимо с контрактом 1.9a: у T ответ на вызывающем потоке при простое.

### Следствия и пределы

- **Заморозка (принцип 3).** `RouterManager.pump_inbound`, `ProcessRegistry.stop_wait_idle`, `ChildProcessStop(idle=)`,
  `ProcessManagerProcess._stop_wait_idle` не удаляются и не меняются. Присвоение `stop_wait_idle` в PM остаётся: на потоке
  исполнителя `pump_inbound` возвращает 0 (вне `receive`, ADR-RTR-014 pre) — ноль затрат; страховка сработает, если опись
  пропустила путь стопа на приёмном потоке. Тесты замороженного API остаются зелёными без правок. Снятие заморозки —
  решением владельца.
- Ответ на стоп по-прежнему приходит после подтверждённой смерти — поэтому `backend_ctl` (ответ 5 с) стоп дольше 5 с видит
  таймаутом на своей стороне; предел сохранён, таймаут драйвера не менялся.
- Срок `force` (ADR-PMM-038) фазу 1 не укорачивает: блок ≤ `infra_s`, как сегодня у паузы монитора. ADR-RTR-011 не меняется.
- Ожидание готовности ребёнка (`_run_when_child_ready`) перенесено в Task 1.9c (в ADR-WRK-005 «Следствия» оно значилось за 1.9b); в 1.9b не менялось.
- Не покрыто: загрузка PM (до приёма команд); ребёнок с `request()` к PM до готовности — `docs/claude/OPEN_QUESTIONS.md`.

**Reversible:** yes (снять `executor=` у зарегистрированных команд — они вернутся на `message_processor`; присвоение
`stop_wait_idle` вернёт вычерпывание).
**Refs:** `plans/lifecycle-stop-ownership.md`, `plans/lifecycle-stop-ownership/tasks/T1.9b.md`, `T1.9b_context.md`,
`docs/maps/pm-lifecycle-commands.md`, ADR-PMM-037, ADR-PMM-038, ADR-WRK-005, ADR-WRK-006, ADR-CMD-006, ADR-RTR-014,
ADR-RTR-015, `tests/test_child_stop_idle_acceptance.py`, `tests/test_stop_wait_idle_hazards.py`,
`tests/test_pm_stop_drains_own_queue_acceptance.py`.

## ADR-PMM-040: Дети PM закрываются раньше `message_processor` — крюк корня `_own_work_late` (Task 1.1a gui-graceful-close, 2026-11-06)

**Статус:** accepted (2026-11-06; стадия 0 — `docs/reports/2026-11-06_gui-graceful-close_1.1_stage0-review.md`;
реализация — Task 1.1a плана `plans/2026-10-20_gui-graceful-close/plan.md`). **Заменяет пункт ADR-PMM-036 о порядке
SSM/watcher'ов и детей.**

### Контекст

По ADR-PMM-036 область `children` регистрировалась в `_own_work` PM, то есть РАНЬШЕ `workers` (`_WorkersStop`,
шаг 6a `ProcessModule.initialize`). LIFO фазы 2 закрывал воркеры — и с ними `message_processor` — ДО ожидания детей.
Всё окно стопа детей PM был глух: `supervision.status`, второй `system.shutdown`, отказ `process.restart` не получали
ответа (слепой набор `tests/test_pm_responsive_during_children_stop.py`, 5 красных до правки). Решение CTO D4: PM
отвечает всё окно стопа детей.

### Решение

- **Крюк корня `ProcessModule._own_work_late(work)`** (база пустая). Вызов — в шаге 6a ПОСЛЕ
  `work.own(_WorkersStop(self), …)` и ДО `work.own(…, name="plugins-stop")`. Записи крюка закрываются раньше воркеров
  (LIFO); `plugins-stop` (C-60) остаётся последним в регистрации — первым в закрытии. У процесса без переопределения
  порядок прежний (страж `process_module/tests/test_process_root_acceptance.py::test_root_close_order_golden`).
- **PM: в `_own_work_late` переезжает только область `children`** (`work.child("children", budget_s=pm_graceful_s,
  kill_reserve_s=KILL_RESERVE_S)` + `_ChildrenStop`). `summary` остаётся в `_own_work`: сводка публикуется после закрытия
  SSM, как раньше.
- **Порядок закрытия `work` PM:** `plugins-stop → children → workers (message_processor) → observability_watcher →
  recipe_watcher → state_store → summary → plugins → hooks`. Фаза 1 корня не менялась: сигнал детям уходит до фазы 2.
- **Команды в фазе детей** исполняет живой `message_processor`. Класс L отвергается: `KeyedExecutor` `pm-lifecycle`
  закрыт уже фазой 1 (`request_stop` ставит `_closed`, ответ `system_stopping`, `worker_module/keyed_executor.py`
  `request_stop`), `should_reject=_pm_stopping` дублирует отказ. Прямой `restart_process` отказывает слоем спавна
  (`_spawn_refused_after_system_stop`). Повторный `system.shutdown` отвечает и не запрашивает стоп группы второй раз.
- **Бюджет не менялся** (`_root_budget` = `pm_total_s + infra_s`, ADR-PMM-036 О6). Ребёнок, которому нужен
  `terminate`, хвосту время оставляет (G = 1,0: корень закрыт за 1,14 с, выживших нет).

### Известное ограничение

После переноса `children` у хвоста `work` (`workers`, watcher'ы, SSM) нет своей доли бюджета: область `children` вправе
занять весь `pm_total_s = G + TERMINATE_GRACE_S + KILL_CONFIRM_S` сегмента `work`. Проба (G = 1,0; ребёнок игнорирует
сигнал и `terminate`, `kill()` в ≈ 2,02 с, ребёнок умирает через N с после `kill()`):

| N | `survivors` корня |
|---|---|
| 0,5 | `()` |
| 0,9 | `()` |
| 0,98 | `('proc/ProcessManager/work/workers',)` |
| 1,5 (не умер за окно) | `('…/work/children/processes', 'proc/ProcessManager/work/workers')` |

Последствие: в этом окне отчёт корня PM не `ok` — `message_processor` в выживших (до правки воркеры закрывались первыми
и выжившими не бывали). Случай N ≥ 1,5 — уже сбой ребёнка и до правки; новое — только `workers` в списке. Страж:
`tests/test_process_root_pm_hazards.py::test_workers_not_survivor_when_child_outlives_kill_window`
(`xfail(strict=True)`: станет красным, когда хвосту дадут долю). Решение — перераспределение долей бюджета `work`
(контракт ADR-PMM-031/036 О6, литералы `modules/tests/test_manager_shutdown_1_2b_2_acceptance.py`, `PM_TEARDOWN_MARGIN_S`) —
отдельная задача полосы Ф; см. `docs/claude/OPEN_QUESTIONS.md` 2026-11-06.

### Отвергнуто

- **Перенести `summary` вместе с `children`.** Сводка ушла бы раньше `workers` и SSM — момент публикации и её полнота
  меняются (ревью стадии 0, п. 9).
- **Вызов крюка после `plugins-stop`.** Плагины узнали бы о стопе позже начала ожидания детей (C-60).
- **Доля хвоста в `_root_budget` в этой задаче.** Меняет контракт бюджета корня и числа спавнера (запас
  `PM_TEARDOWN_MARGIN_S` при G ≥ 5 уже занят на 1,0 из 1,5) — не вертикальный срез; см. «Известное ограничение».
- **Укоротить срок или резерв области `children`.** Меняет окна graceful/terminate/kill ADR-PMM-031.

**Reversible:** yes (вернуть две строки `children` в `_own_work` PM; пустой крюк базы безвреден).
**Refs:** `plans/2026-10-20_gui-graceful-close/plan.md`, `plans/2026-10-20_gui-graceful-close/tasks/1.1a.md`,
ADR-PMM-036, ADR-PMM-038, ADR-PMM-039, `tests/test_pm_responsive_during_children_stop.py`,
`tests/test_process_root_pm_hazards.py`.

## ADR-PMM-041: Ход системного стопа — поле `system_stop` в `supervision.status` и ключи `system.stop.*` в сторе (Task 1.2a gui-graceful-close, 2026-11-07)

**Статус:** accepted (2026-11-07; стадия 0 — ревью 2026-11-07, пп. 2–6, 10, 12; реализация — Task 1.2a плана
`plans/2026-10-20_gui-graceful-close/plan.md`, бриф `tasks/1.2a.md`).

### Контекст

После ADR-PMM-040 PM отвечает всё окно стопа детей, но потребитель (встроенный GUI, Пульт, `backend_ctl`) не видит,
ЧТО идёт: фаза, режим, кто начал и до какого момента. `status` процессов на стопе устаревший — монитор на паузе
(ADR-PMM-036), выводить фазу из него нельзя.

### Решение

- **Форма.** Верхнее поле ответа `supervision.status` — `system_stop`: `None`, пока стоп не начат; иначе словарь
  `phase` (`pre_stop | children | last_wave | done`), `mode` (`graceful | force`), `initiator`, `started_at`
  (`time.time()`), `deadline_at` (`time.time()`), `pre_stop_step` (в 1.2a всегда `None`). Отдаётся КОПИЯ под листовым
  локом `_system_stop_lock`. `pre_stop` ставит Task 1.4, `last_wave` — Task 1.3. Поля на процесс не менялись.
- **Один набор помощников.** `_begin_system_stop` (первый выигрывает: одна проверка-и-установка под локом),
  `_escalate_system_stop` (`force` поверх graceful: новые `mode`/`deadline_at`, `started_at`/`initiator` прежние;
  повторный graceful и `phase == "done"` — без изменений), `_set_system_stop_phase` (стоп не начат — WARNING без
  создания словаря; `done` — конечная), `_set_pre_stop_step`, `_publish_system_stop`. Остальной код словарь не трогает.
- **Инициатор** — `sender` конверта `process.command`: `_handle_process_command` кладёт его в `data` служебным
  ключом `_sender` только для `system.shutdown` (другим командам `data` не меняется). Значение — `_EnvelopeSender`
  (подкласс `str`, метка происхождения); `_cmd_system_shutdown` принимает `_sender` только этого типа, строку из
  `data` клиента — нет (через IPC приходит только `dict`/`str`, подделать тип нельзя). Длина `initiator` — не
  более 64 символов. Нет отправителя или прямой `send_command` мимо конверта (в том числе с `_sender` в `data`) —
  `"unknown"`. Стоп без команды (внешнее `system_stop_event`) — `"event"`.
- **Начало.** `system.shutdown`: ход стопа начинается ДО взвода событий (иначе опрос успел бы начать его как `event`),
  после проверки аргументов (ошибка аргументов стоп не начинает). `deadline_at`: graceful — `started_at + pm_graceful_s`
  бюджета PM, force — `started_at + deadline_s`. `_ChildrenStop.request_stop` первым действием (до
  `_children_stopping`, исполнителя и паузы монитора) начинает стоп как `event`, если он не начат, и объявляет
  `children`. `_cmd_supervision_status`, видя `system_stop is None` при `_pm_stopping()`, сам начинает стоп как
  `event` — окна «стоп идёт, а поле пусто» нет.
- **`done`** ставит `_ChildrenStop.join_until`, если он вернул `True` (момент факта) или если `kill()` уже звали
  (выжившие; потребитель судит по `alive`). Вызов после `kill()` — последний ход области до закрытия
  `message_processor`: `_finish_stoppable` (`base_manager/core/lifetime.py`) зовёт `close()` только при `True`,
  поэтому `close()` с выжившими не вызывается и остаётся лишь запасным путём. Не на любом возврате `join_until`:
  область зовёт его и до `kill()`. Не в
  `_stop_summary`: к нему `message_processor` и SSM уже закрыты (порядок ADR-PMM-040), `done` никто бы не увидел.
- **Стор.** `system.stop.{phase,mode,initiator,started_at}` через `handle_state_set` (source `ProcessManager`),
  после взвода событий и вне лока словаря. `_publish_system_stop` под отдельным `_system_stop_publish_lock` берёт
  ТЕКУЩИЙ снимок и пишет только ключи, изменившиеся с прошлой публикации: фаза в сторе не откатывается, число
  вызовов равно числу дельт. Командный graceful-стоп — 5 дельт (4 при начале, `done`); эскалация — ещё `mode`.
  Сбой стора — исключение или ответ со `status` `rejected`/`error` (middleware, валидация) — WARNING, ключ не
  помечается записанным (следующая публикация повторит его), `system.shutdown` не ломается. Флашер SSM может слить соседние дельты: каждую фазу пушем
  потребитель не увидит.

### Отвергнуто

- **`done` в `_stop_summary`.** Публикация после закрытия `message_processor` и SSM — никому не видна.
- **`done` на любом возврате `join_until`.** До `kill()` дети ещё живы.
- **`done` только в `close()` для выживших** (итерация 0). Область не зовёт `close()` при `False`: стоп с выжившим
  навсегда оставался `children` (ревью 1.2a, `survivor_rig.py`).
- **Доверие строке `_sender` в `data`.** Прямая команда мимо конверта подделывала `initiator`.
- **Отправитель всем командам в `data`.** Ломает обработчики, которые пересылают `data` целиком (`process.relay`)
  или проверяют состав аргументов.
- **Значение фазы из аргумента издателя.** Поздний издатель `children` откатил бы `done` в сторе (H10).

**Дополнение Task 1.4 (ADR-PMM-044):** `pre_stop_step` ставит поток шагов `pm-pre-stop` (`"<process>.<command>"`
текущего шага, `None` после списка и при выходе из фазы). `deadline_at` фазы `pre_stop` — `started_at + Σ timeout_s`
принятых шагов (`_begin_system_stop(..., window_s=Σ)`); при выходе в `children` graceful перебазируется на
`time.time() + pm_graceful_s`, `force` не сдвигается. Значения `initiator`: имя отправителя | `event` | `unknown`;
литерала `parent_death` нет.

**Reversible:** yes (поле и ключи новые; удаление помощников возвращает прежнее поведение).
**Refs:** `plans/2026-10-20_gui-graceful-close/tasks/1.2a.md`, `plans/2026-10-20_gui-graceful-close/design.md`
(«Контракт хода»), ADR-PMM-036, ADR-PMM-038, ADR-PMM-040, `tests/test_supervision_status_system_stop.py`,
`tests/test_supervision_status_system_stop_hazards.py`.

## ADR-PMM-042: Итог стопа ребёнка на пути корня — реестр единственный источник `stop_outcome`; `stop_deadline_at` и `stop_wave` в `supervision.status` (Task 1.2 gui-graceful-close, 2026-11-08)

**Статус:** accepted (2026-11-08; стадия 0 — `plans/2026-10-20_gui-graceful-close/reviews/task-1.2-stage0.md`,
решение CTO 2026-11-07 вариант A; реализация — Task 1.2, бриф `plans/2026-10-20_gui-graceful-close/tasks/1.2.md`).

### Контекст

ADR-PMM-039 (Task 1.10) ввёл итог стопа воплощения (`exited | terminated | killed | handed_over | survived`), но писал
его только `_stop_many`. Стоп корня (`_ChildrenGroupStop`, область `children`) итог считал и в реестр не писал: после
закрытия корня `registry.stop_outcome` = `None`, а `ChildProcessStop.outcomes()` знал ответ. Звать `outcomes()` с потока
`message_processor` нельзя: посреди стопа он лжёт `survived` у живых и сам подтверждает смерть (`_observe()` → `_confirm`)
не на потоке-владельце группы. GUI (решение владельца 7) судит о зависании по сроку — его в ответе не было.

### Решение

- **Источник.** Реестр — единственный источник `stop_outcome` на обоих путях (`_stop_many` и корень). Единственный
  писатель словаря — `ProcessRegistry._record_stop_outcome(name, outcome)` под листовым `_stop_outcome_lock` (только
  проверка ранга и запись). Читатель `stop_outcome()` — без лока (D3 1.10). `add_process` сбрасывает итог (тот же лок).
- **Момент записи — `_confirm`.** `ChildProcessStop` получил колбэк `on_outcome(name, outcome)`; итог (`killed` /
  `terminated` / `exited` — по сигналу, доставленному ИМЕНИ) считается под существующим локом сразу после `_dead.add`,
  колбэки — после выхода из лока, без раннего `return`: сначала `on_confirmed_dead` (метка читателя), потом
  `on_outcome`; каждый в своём try/except с WARNING. Поэтому `stop_outcome != null` ⇒ метка читателя стоит.
  `_build_child_stop` передаёт `on_outcome=self._record_stop_outcome` для обоих путей и при любом `mark_reader_gone`.
  Цикл итога `_stop_many` пишет через `_record_stop_outcome`; канал ответа вызова (`call_stop_outcome`) — напрямую, без
  правила. `outcomes()` и `_observe()` не меняются (заморозка).
- **Правило перезаписи — ранг.** `handed_over` 1 < `survived` 2 < `exited` 3 < `terminated` 4 < `killed` 5; пишется,
  если ранг нового >= сохранённого. Писателей два, порядок не гарантирован (при `False` от `executor.join_until`
  стоп по одному идёт параллельно с корнем, ADR-PMM-039 I1): группа `_stop_many` видит смерть от `terminate` корня и
  считает `exited`, её снимок `outcomes()` бывает снят до этой смерти (`handed_over`). Ранг сохраняет самый сильный
  доставленный сигнал.
- **Умерший до стопа** в группу корня не попадает: `_ChildrenGroupStop.request_stop` пишет ему `exited` (имя без
  объекта в реестре не пишется). Так у каждого ребёнка, остановленного до или во время стопа, итог не `null`.
- **`survived`** — только после `kill()` и срока: `False` от `join_until` фазы 3 → одним снимком `survivors()` на
  потоке-владельце. До этого `None`. Умерший позже получает подтверждённый итог поверх (ранг выше).
- **`stop_deadline_at`** (`time.time()`) = момент сигнала стопа детям + окно имени
  (`ProcessRegistry.stop_window_s(name)`: `stop_window_s` воплощения, иначе `g`). Сигнал — геттер группы, не PM-часы:
  `ChildProcessStop.stop_requested_wall` (ставится один раз в `request_stop`) → `_ChildrenGroupStop.signalled_at()` →
  `_ChildrenStop.signalled_at()` → PM. PM-часы в `_ChildrenStop.request_stop` ошиблись бы на ожидание исполнителя и
  паузу монитора. PM проверяет число (`isinstance`), иначе `None` (двойники). При `mode == "force"` —
  `min(…, system_stop.deadline_at)`; для graceful `system_stop.deadline_at` не используется (он раньше реального срока —
  ложное «завис»). Снимок `system_stop` берётся выше цикла по процессам. `null` до сигнала, вне стопа, у PM и у имени
  без объекта в реестре; после смерти не пересчитывается. У умершего до стопа значение = сигнал + окно, потребитель им
  не пользуется (`stop_outcome` уже `exited`).
- **Предел срока.** Настоящий `terminate` по имени идёт в `min(_stop_requested_at + окно, срок области)`
  (`child_process_stop.py`, `_name_escalate`), срок области фиксируется до фазы 1 (`base_manager/core/lifetime.py`):
  `сигнал + окно` — верхняя оценка, перекос <= `infra_s`; для GUI безопасная сторона.
- **`stop_wave`** — геттер `_stop_wave(name)`, сегодня `"main"` у всех; Task 1.3 заменит его (волна `last`).
- **F1.** `_ChildrenStop.join_until` при `_group is None` (реестр не собрал группу) после `kill()` объявляет `done` —
  иначе фаза навсегда `children`, а контракт «после `done` `null` = PM не подтвердил» на этом пути не исполняется.

### Инварианты

- `_confirm` зовёт только поток-владелец группы (тот, что ведёт `join_until`/`kill`/`close`): `_terminated.add` и
  `_killed.add` стоят ПОСЛЕ `proc.terminate()`/`proc.kill()`, и итог верен, пока смерть наблюдает тот же поток.
  `result()`, `survivors()`, `outcomes()` с потока `message_processor` не зовутся; статус читает только
  `registry.stop_outcome(name)`.
- На системном стопе спавн отвергает `create_and_register` (ADR-PMM-030): он проверяет только `system_stop_event`, не
  `_children_stopping`. Отказанный рестарт и `remove_process` итог не сбрасывают; сбрасывает только `add_process`.
- Метка читателя — ровно одна на имя (D2 1.10 без изменений).

### Предел контракта

Между реальной смертью и её наблюдением группой (<= `STOP_POLL_S`) бывает `alive=false, stop_outcome=null`.
«Остановлен» = `stop_outcome` ∈ {`exited`, `terminated`, `killed`}; `survived` и `handed_over` = НЕ остановлен
(ребёнок жив). «Все остановлены» = итог из этого набора у каждого ребёнка; после `system_stop.phase == "done"` `null` =
«PM не подтвердил». `survived` опросом почти не виден (окно между концом детей и остановкой `message_processor` короче
шага опроса) — доезжает логом. Долг документации: `README.md` модуля и `backend_ctl/AGENTS.md` — Task 1.4. README модуля закрыт в Task 1.4 (абзац «Итог стопа ребёнка»); `backend_ctl/AGENTS.md` — часть драйвера Task 1.4.

C-88 (ADR-PMM-045): окно «последний итог не доехал» закрыто ожиданием наблюдателя после `done`; остаток предела — в ADR-PMM-045.

Ключ итога — имя, а не воплощение: `ChildProcessStop` старого воплощения X, подтвердивший смерть после
`remove_process` + `add_process` нового X, пишет `exited` под именем нового. На `main` до Task 1.2 так же через цикл
`_stop_many` — не регрессия. Экспозиция низкая: нужны две одновременные операции на одно имя (исполнитель жизненного
цикла их сериализует, спавн на системном стопе отвергнут). Проверка идентичности воплощения в записи итога не делается
(решение лида 2026-11-08).

### Отвергнуто

- **Запись в конце (`result()`/`outcomes()` после закрытия области).** Посреди стопа соседи без итога; GUI не видит
  умерших, пока жив медленный.
- **Геттер итога через `outcomes()` из `supervision.status`.** Чужой поток подтверждает смерть и лжёт `survived` у живых.
- **«Подтверждённый не затирается» вместо ранга.** `exited` группы `_stop_many` (смерть от `terminate` корня) —
  тоже подтверждённый и затёр бы `terminated`.
- **Срок от PM-часов или `system_stop.started_at + pm_graceful_s`.** Ошибка на ожидание исполнителя и паузу
  монитора; без окна имени.

**Последствия:** `stop_wave` — константа `main` до Task 1.3; с Task 1.3 — волна имени из реестра (ADR-PMM-043).

**Reversible:** yes (поля ответа новые; колбэк необязательный — без него прежнее поведение).
**Refs:** `plans/2026-10-20_gui-graceful-close/tasks/1.2.md`, ADR-PMM-035, ADR-PMM-039 (дополнение Task 1.10),
ADR-PMM-041, `tests/test_root_stop_outcome_acceptance.py`, `tests/test_root_stop_outcome_hazards.py`.


## ADR-PMM-043: Волны системного стопа — `stop_wave: last` гаснет после основной волны (Task 1.3 gui-graceful-close, 2026-11-08)

**Статус:** accepted (2026-11-08; стадия 0 — три раунда, `plans/2026-10-20_gui-graceful-close/reviews/task-1.3-stage0.md`)
**Refs:** `plans/2026-10-20_gui-graceful-close/tasks/1.3.md`, ADR-PMM-031, ADR-PMM-035, ADR-PMM-042, LSO Task 1.11

### Контекст

GUI получал `terminate` в окне PM, пока PM ждал зависшего соседа: все дети корня гасились одной волной, окно
`gui` кончалось вместе с окнами остальных. GUI должен гаснуть последним — после основной волны.

### Решение

- **Поле.** `stop_wave: Any = None` у `ProcessConfig` (чертёж) → `as_generic_config` → `GenericProcessConfig` →
  верхний уровень `proc_dict`; `None` и `"main"` в `proc_dict` не кладутся. `Any`, не `Literal`: опечатка не роняет
  blueprint (принцип 5) и не несёт значение в текст ошибки. Проверка — в реестре: годно ровно `"main"` или `"last"`;
  иное — WARNING без значения, процесс в `main`. Прототип: `presentation.yaml` ставит `stop_wave: last` у `gui`.
- **Реестр.** `_stop_waves` пишется в `_create_process` (рестарт и `topology.apply` идут тем же путём и обновляют
  запись), снимается в `remove_process`; публичный `stop_wave(name)`. Группа корня (`_ChildrenGroupStop`) делит
  имена на две сборки `ChildProcessStop`; имён `last` нет — вторая сборка не строится, путь прежний.
- **Карта окон по всем именам** при волне `last` (`_build_child_stop(..., all_windows=True)`): область `children`
  длиннее `g`, имя без ключа обязано получить `terminate` на `сигнал + g`, а не дожить до срока области.
- **`poll` вместо коротких сроков.** `ChildProcessStop.poll(deadline)` — один проход `join_until` без ожидания,
  `wait(pause)` — пауза; `join_until` = цикл `poll` + `wait`. Один поток группы крутит обе сборки с настоящим сроком
  `D`: короткий `join_until(now + STOP_POLL_S)` зажал бы `term_at`/`kill_at` и `terminate` ушёл бы через ~50 мс.
- **Сигнал `last` по времени (вариант А).** Фаза 1 сигналит только `main`. `last.request_stop()` — один раз, когда
  `main` пуст или в `D − LAST_WAVE_S`. Следствие: у зависшего ребёнка `main` со стандартным окном `g` его
  `terminate` (5,0 с) и сигнал `gui` (5,0 с) совпадают — вопрос «процесс завис» (design.md, C) для него не успевает
  появиться; «подождать ещё» на стороне PM ничего не меняет, PM эскалирует по своему сроку. При `main`, который
  игнорирует и `terminate`, `last` сигналят до его `kill` (6,0 с).
- **Пороговое правило `force`.** Отдельной ветки нет: при `D − now ≤ LAST_WAVE_S` (в т.ч. `force` с
  `deadline_s ≤ 2,0`) обе волны сигналят на первом проходе. При `force` с `deadline_s` в (2,0; 5,0] `last` сигналят в
  `D − 2,0`, пока `main` ещё в окне; срок `terminate` `main` не сокращается (= `D`).
- **Бюджет.** `stop_budget(g, *, has_last=False)`: `LAST_WAVE_S = 2.0`; только при `has_last` шестой ключ
  `last_wave_s` и `pm_total_s`/`outer_s` + 2,0 (g = 5,0: 9,0 / 10,5 против 7,0 / 8,5). Без `has_last` — ровно пять
  прежних ключей. Область `children` при `has_last`: `budget_s = pm_graceful_s + last_wave_s` (`D` = старт + 7,0,
  `D − last_wave_s` = прежнее окно `main`, предел фазы 3 = `pm_total_s`). Ребёнку `last_wave_s` не уходит.
- **`has_last` — только при старте.** PM считает его в `__init__` из `processes_config` (к `initialize`
  `_process_configs` пуст), спавнер — в `stop()` из своего `processes_config`. `_ceiled_budget` при `has_last`
  пересчитывает всегда (словарь раннера `last_wave_s` не несёт).
- **Слушатель волны и сдвиг `deadline_at`.** Группа зовёт `callback("last", D)` сразу после сигнала `last`, вне лока;
  PM (`_ChildrenStop._on_last_wave`) сдвигает `system_stop.deadline_at` на остаток срока области (под
  `_system_stop_lock`; не при `force` и не после `done`) и объявляет фазу `last_wave`. Переход ловится внутри
  `join_until`, не чтением `wave` после возврата. Сигнатура `children_stop` прежняя (слушатель — через `getattr`).
- **`signalled_at` по волне.** `stop_deadline_at` имени `last` — от сигнала `last` (до него `null`, контракт 042);
  у прочих — от сигнала `main`. Для `last` это верхняя оценка: настоящий `terminate` — в `min(сигнал + окно, D)`.

### Известные ограничения

- `has_last` не пересчитывается на `topology.apply`: рецепт с `gui: last`, применённый после старта топологии без
  `last`, области корня не удлиняет (они открыты один раз).
- `has_last` истинен (снят при старте), а имени `last` в реестре к стопу нет: группа идёт прежним путём без карты
  окон, область `children` = 7,0 с — зависший `main` без своего ключа получает `terminate` на 7,0, а не на 5,0;
  `deadline_at` и `stop_deadline_at` его имени остаются на 5,0 (занижены на 2,0). Если имя `last` в реестре, но мёртво,
  сборки строятся с `all_windows=True` и `terminate` идёт на 5,0. Следствие решения «`has_last` только при старте».
- `LAST_WAVE_S = 2.0` не замерено против штатного выхода `gui`; если замер > ~1,5 с — поднять до 3,0 (число в одном
  месте, `stop_budget.LAST_WAVE_S`).

### Отвергнуто

- **Вариант (Б): `last` после конца эскалации `main`.** Нужен свой резерв эскалации у `last`: `pm_total_s` 11,0
  вместо 9,0; иначе зависший `gui` остаётся без `terminate`/`kill`.
- **Резерв 2,0 с «всегда».** Ломает «числа прежние» у топологий без `last`.
- **`Literal["main", "last"]`.** Опечатка роняла бы весь blueprint и несла значение в текст ошибки.

**Reversible:** yes (без `stop_wave: last` в топологии — путь и числа прежние).
**Risk:** medium — стоп корня крутит две сборки одним потоком; держится слепыми REDS 1–10 и стражами
`test_stop_wave_last_guards.py`.

## ADR-PMM-044: `pre_stop` — шаги-запросы до событий стопа, отдельный исполнитель, отказ L/T в фазе `pre_stop` (Task 1.4 gui-graceful-close, 2026-11-09)

**Статус:** принято. **Слой:** framework (`process_manager_module`).

**Контекст.** «Домой» перед стопом (робот паркуется) нужно исполнить ДО взвода `_system_stop_event`: после него
дети гаснут. Нужен запрос с ожиданием ответа, срок на шаг, отмена `force` и внешним событием, честный ход стопа.

### Решение

1. **Схема** (`process/pre_stop.py`, lite-контракт): ключ `pre_stop` конфига PM (из `orchestrator_config`) — список
   `{process, command, args, timeout_s}`; `timeout_s` — конечное число `0 < t <= 60` (`bool`/строки нет, `int` — да).
   Негодная запись — одна ERROR `pre_stop[<i>]: <поле> — <причина>` без входных значений и пропуск; потолок
   `Σ timeout_s <= 120` по принятым записям (граница включительно). PM стартует всегда (принцип 5).
2. **Шаг — запрос** `router_manager.request_async` (`build_command_message`, `sender` = имя PM) с потока
   `pm-pre-stop`. Порядок: реестр (`процесс не найден`) → событие готовности (`ребёнок не готов`) → запрос → ожидание.
   Все ожидания — срезами 50 мс по событию с проверкой отмены. Колбэк (поток приёма) только кладёт ответ и взводит
   `Event` шага. Сбой — одна WARNING `pre_stop: шаг '<p>.<c>' — <причина>` (`timeout` | `ошибка ответа` |
   `ошибка отправки` | `процесс не найден` | `ребёнок не готов` | `исключение <Класс>`), следующий шаг. Синхронный
   отказ `request_async` (колбэк на потоке шага) — `ошибка отправки`; исключение `send` — `исключение <Класс>`.
   Отмена — INFO `... прерван (force|event)`, остальные шаги не идут.
3. **Запоздавший ответ.** Приходит в system-очередь PM. Колбэк закрытого шага — no-op; слот подметается таймаутом
   `request_async` на такте `receive()`; ответ после подметания `_resolve_pending` не находит — обычный разбор
   `command.response` (обработчика нет). Повторного шага нет.
4. **Исполнитель** `pm-pre-stop` (`KeyedExecutor`, `serial`, `max_pending: 1`) создаётся в `initialize` только при
   шагах (иначе ноль потоков); весь список — одна операция `submit`. Нет `executor_manager` — ERROR
   `pre_stop: исполнитель недоступен — шаги отключены`. События стопа и публикацию взводит поток шагов в `finally`
   (`_finish_pre_stop`, идемпотентна); отказ `submit` (`reply`) зовёт её же.
   Два пути оставлены намеренно (ревью r1, m1): `finally` потока шагов и `reply` операции `submit` (он же идёт и на
   нормальном выходе). SM 2 проверяет «хотя бы один путь»; каждый путь по отдельности охраняют hazard h7 (`finally`,
   инъекция 14) и h8 (`reply` отказа, инъекция R); инъекция 14б убирает оба — SM 2 красная.
5. **Отмена** — флаг `force` (ленивое свойство `_pre_stop_cancel_flag`) ИЛИ `_system_stop_event`, взведённый не
   потоком шагов (`harness.stop()`, запасной путь GUI, спавнер). В фазе `pre_stop` событие НЕ взведено. Ревью r1:
   ещё свой `stop_event` PM и начатый стоп детей (`_children_stopping`) — источник `event`; в фазе `pre_stop` их внутри
   PM взводит только путь `force` после флага, снаружи — раннер/спавнер (h6, инъекция S).
6. **Отказ L/T.** `pm-lifecycle` получает предикат `_lifecycle_rejected() = _pm_stopping() or phase == "pre_stop"`:
   L и T-для-цели-в-переходе отвечают `system_stopping`. `_pm_stopping()` и его потребители (`stop_abort`, отказ
   спавна, ожидания, ленивый begin) не меняются. Известное ограничение: монитор может перезапустить упавшего
   ребёнка во время `pre_stop`.
7. **Ход стопа.** Фаза `pre_stop`: `deadline_at = started_at + Σ timeout_s`. Переход `pre_stop → children` —
   `_leave_pre_stop` (под `_system_stop_lock`, только из `pre_stop`; повтор — no-op): `pre_stop_step = None`,
   graceful — `deadline_at = time.time() + pm_graceful_s`, `force` — без сдвига. То же делает `_set_system_stop_phase`
   при выходе из `pre_stop` любым путём (`_ChildrenStop.request_stop` при внешнем событии).
8. **Ответ `system.shutdown`.** Первый `graceful` — `accepted: True, mode: "graceful", phase` (`pre_stop` при шагах и
   `_pm_stopping()` ложном, иначе `children` и события сразу). Повтор `graceful` — `accepted: False,
   reason: "already_stopping", phase` (+ прежний `message`); в фазе `pre_stop` без событий и без публикации, вне
   `pre_stop` события взводятся, как до 1.4 (идемпотентно, страж Task 0.2). `force` свежий — `accepted: True,
   phase: "children"`, шаги не исполняются. `force` поверх graceful — `_escalate_system_stop`, отмена, переход и
   события на потоке приёма; `accepted: True, escalated: True` (ключ `escalated` — только здесь). Повтор `force` —
   `already_set` + `accepted: False, reason` (без `phase`). Запасной путь без `_children_stop` (двойники): шаги
   отменяются, события всегда, `accepted` — итог `_begin_system_stop`, при `False` — `reason`.
   Аргумент `initiator` не вводится (`_EnvelopeSender`, ADR-PMM-041).

### Отвергнуто

- **`_send_child_command`** — не ждёт ответа и таймаута не знает.
- **Шаги в `pm-lifecycle`** — шаг до 60 с занял бы единственного рабочего; собственный предикат отказа фазы
  `pre_stop` отклонил бы сам шаг.
- **Расширить `_pm_stopping()`** — поменяло бы `stop_abort`, отказ спавна и ожидания в фазе `pre_stop`.
- **Явный аргумент `initiator`** — открыл бы подделку инициатора; потребителя нет.
- **Отказ старта PM за негодный шаг** — один негодный ключ ронял бы бэкенд (принцип 5).
- **Блокирующий `request(timeout)`** — ждёт слепо, отмену не видит.
- **Конец опроса драйвера по `alive`** — ADR-PMM-042 «Предел контракта» (`alive=false, stop_outcome=null`).

**Последствия:** итог последнего медленного ребёнка опросом может быть не виден (`message_processor` PM закрывается
вскоре после `done`) — вариант «итоги в стор при `done`» в `docs/claude/OPEN_QUESTIONS.md` (2026-11-08). Манифест
`pre_stop` и шаг `robot_park_all` — Task 1.4m.

**Reversible:** yes (без ключа `pre_stop` путь прежний; новые поля ответа — добавочные).
**Risk:** medium — второй поток в стопе PM; держится SM REDS 1–7 и hazard h1–h4 (`tests/test_pre_stop_author.py`).
**Refs:** `plans/2026-10-20_gui-graceful-close/tasks/1.4.md`, ADR-PMM-038, ADR-PMM-039, ADR-PMM-041, ADR-PMM-042,
`tests/test_system_shutdown_pre_stop.py`, `tests/test_pre_stop_contract.py`, `tests/test_pre_stop_author.py`.

## ADR-PMM-045: Ожидание наблюдателя `supervision.status` после `done` — последний итог стопа доезжает (C-88, 2026-11-11)

**Статус:** принято. **Слой:** framework (`process_manager_module`).

**Контекст (диагноз C-88).** `BackendDriver.system_shutdown(wait=True)` на стенде `letter_robot_sim` отдавал девять
`exited` и `recog: None` (`unconfirmed=['recog']`, `pm_gone=True`, `timed_out=False`) — 2 из 2 прогонов. Причина:
`_ChildrenStop.join_until` объявляет фазу `done` сразу после записи итога последнего ребёнка (ADR-PMM-041), область
закрывает `message_processor` через ~1 мс, а драйвер опрашивает `supervision.status` раз в ~60 мс — снимок с
последним итогом не отдаётся ни разу. Последним уходит `recog` (хвост выхода процесса после atexit 0.29-0.39 с против
<= 0.17 с у остальных). Реестр, `ChildProcessStop` и драйвер верны: запись `recog=exited` есть, PM её не отдаёт. Это
щель, названная в ADR-PMM-042 «Предел контракта».

### Решение

1. `_cmd_supervision_status` перед возвратом, по локальному `system_stop` (после ленивого начала стопа): стоп идёт —
   метка `_status_served_during_stop_at = time.monotonic()`; `phase == "done"` — взводится `threading.Event`
   «снимок с `done` отдан». Событие берёт ОДИН accessor PM `_status_done_served_event` (создание при чтении, образец
   `_system_stop_lock`): обработчик и ожидание получают одно событие. `getattr` с умолчанием допустим только для
   метки (`None` = не свеж): PM из `__new__` в тестах обработчик не роняет.
2. `_ChildrenStop._linger_for_status_observer(deadline)` зовётся сразу после `_announce_phase("done")` в трёх местах
   (`join_until`: ветка «группы нет, `kill()` был» и ветка «дети ушли»; `close` — `deadline=None`, только потолок).
   Один раз на экземпляр (флаг класса `_linger_done`; берётся при любом результате). Метка нет или старше
   `_STATUS_OBSERVER_FRESH_S = 0.25` — выход сразу (нулевая цена без наблюдателя). Иначе ждёт событие не дольше
   `min(_STATUS_LINGER_S = 0.5, max(0, deadline - monotonic()))`; событие взведено — пауза `_STATUS_FLUSH_S = 0.05`
   (тоже в пределах остатка): ответ уходит потоком адаптера моста уже после возврата обработчика, а
   `_close_backend_ctl` не ждёт отправок в полёте — пауза это время, не гарантия доставки. Константы — глобалы модуля,
   читаются в момент вызова. Лок PM не держится. Сбой — ERROR в лог, стоп идёт (принцип 5). Охраны потока нет:
   `join_until`/`close` обычно идут на основном потоке раннера, но `_handle_critical_error`
   (`process_manager_process.py`, ~:4128) может позвать `shutdown()` с любого потока, в том числе с
   `message_processor`; тогда самоожидание ограничено потолком и не виснет.
3. Не меняются: `outcomes()`, `_observe()`, `_confirm`, `_record_stop_outcome`, правило ранга, порядок фаз и момент
   `done` (ADR-PMM-041), логика драйвера, `interfaces.py`, публичный API.

### Известная цена

- **N2.** Наблюдатель, перестав опрашивать прямо перед `done` (закрытие GUI останавливается по «нет живых»,
  `close_coordinator.py`), ещё выглядит свежим: PM выходит позже на срок до `_STATUS_LINGER_S + _STATUS_FLUSH_S` (0,55 с). Запас спавнера
  `PM_TEARDOWN_MARGIN_S` = 1.5 с (`stop_budget.py`) его покрывает; потолок держит H4.

### Остаточное

- `force` с малым остатком срока получает мало ожидания или никакого: ожидание не выходит за срок.
- После исчерпания ожидания `null` у необслуженного последнего итога по-прежнему значит «PM не подтвердил»
  (ADR-PMM-042) — не заявлено закрытым.
- Наблюдатель, опрашивающий статус реже чем раз в 0,25 с, ожидания не получает.
- Если драйвер кончает опрос по `all_done`, пока фаза ещё `children`, PM ждёт потолок зря (окно короче
  миллисекунды, но возможно).
- Метку ставит ЛЮБОЙ `supervision.status` во время стопа, в том числе с фильтром `process=` и разовый запрос
  GUI: один запрос за 0,25 с до `done` продлевает выход PM.

### Отвергнуто

- **B: PM шлёт итоги до закрытия транспорта** — новое сообщение, правка драйвера и эндпоинта.
- **C: обслуживать `supervision.status` вне `message_processor`** — смена маршрутизации, риск выше.
- **Правка только драйвера** — невозможна: PM снимок не отдаёт.

**Reversible:** yes (удалить метку, событие и вызов ожидания).
**Risk:** low — бездействует без свежего наблюдателя; ограничено потолком и остатком срока.
**Refs:** `plans/release-1.0/lane-tasks/C-88_recog-outcome.md` (бриф живёт в ветке `docs/release-1.0-alpha-1.1`), ADR-PMM-041, ADR-PMM-042,
`tests/test_c88_status_linger_hazards.py`, `backend_ctl/tests/test_c88_shutdown_outcomes_acceptance.py`.


## ADR-PMM-046: PID-реестр — область «приложение И checkout», прежний неразделённый файл не реапается, лог реапа называет pid и имя (D2 r2-env-isolation-defects, 2026-11-15)

**Статус:** принято. **Слой:** framework (`process_manager_module`, `launcher/pid_registry.py`).

**Контекст.** После D4 имя дефолтного реестра — `<app>_system_pids.jsonl` в `tempfile.gettempdir()`. Два checkout
(клон, worktree) ОДНОГО приложения на одной машине получали один файл, и `reap_and_reset` на каждом старте убивал живые
процессы соседа: сверка `create_time` защищает только от переиспользования PID, не от «чужого, но живого» процесса.
Лог реапа давал только счётчик, кого убили — не видно.

### Решение

1. Имя — `<app>_<tag>_system_pids.jsonl`, `tag` = первые 8 hex `sha1` от корня checkout. Корень — шов `_checkout_root()`:
   каталог, содержащий пакет `multiprocess_framework` (`Path(list(pkg.__path__)[0]).resolve().parent`; `__path__` есть
   и у namespace-пакета, `__file__` может быть `None`). Любая ошибка -> запасной корень `unknown-checkout` (общее имя,
   не исключение: `clear()` считает путь вне `try`). Env-ручки (`MULTIPROCESS_PID_FILE` сильнее `INSPECTOR_PID_FILE`) не меняются.
2. Прежнее неразделённое имя `<app>_system_pids.jsonl` НЕ реапается и НЕ удаляется: записи нельзя отнести к checkout,
   а убить чужой живой процесс хуже, чем оставить хвост.
3. `legacy_pid_file_path` (реестр `inspector_system_pids.jsonl` до D4) возвращает `None`, если он — тот же файл, что
   неразделённый дефолт D4: `os.path.samefile`, при отсутствии файла — сравнение `os.path.normcase` имён (на
   регистронезависимой ФС `MPF_APP_NAME=Inspector` даёт одну сущность при разных строках).
4. `_reap_file`: на жертву имя `p.name()` (сбой -> `?`), один `kill()` (охрана R4 держит ровно один), затем строка
   `PID-реестр: убит pid=<p.pid> (<имя>)`. Берётся `p.pid`, не переменная цикла (она держит последнюю запись реестра,
   не жертву). Итоговая строка со счётчиком и возвращаемое число не изменены.

### Границы (названы явно)

- **(а) Цена п.2.** Хвосты аварийного запуска СТАРОЙ версии (реестр прежнего неразделённого имени) один раз остаются
  до ручной чистки.
- **(б) Остаточный путь убийства.** Реестр `inspector_system_pids.jsonl` для приложений, кроме `inspector`, по-прежнему
  реапается и удаляется (его писал код до D4, а также код D4 при `MPF_APP_NAME=inspector`; старых worktree много). Отпечаток считается от каталога пакета фреймворка, не приложения: два приложения на одном установленном пакете получат один отпечаток (различает их slug). Реестр не отличает хвост от живого параллельного
  запуска ТОГО ЖЕ checkout. `register_self` между чтением и усечением файла (`reap_and_reset` / `_reset_file`) стирается.
- **(в)** Общее состояние вне реестра (SHM, порт backend_ctl, каталог логов) D2 не покрывает.
- **(г)** macOS: `resolve()` не нормализует регистр пути — два написания одного каталога дадут два отпечатка.
- **(д)** PyInstaller onefile даёт новый `_MEIPASS` на каждый запуск -> корень другой, хвосты не реапаются.

### Отвергнуто

- `parents[N]` от `__file__` и `os.getcwd()` — первое ломается на namespace-пакете, второе меняется от запуска к запуску.
- Реап прежнего неразделённого файла «на всякий случай» — путь межчекаутного убийства, ради которого сделан D2.

**Reversible:** yes (вернуть имя без `tag`).
**Risk:** low — реестр не критичен, ошибки определения корня деградируют до прежнего общего имени.
**Refs:** `plans/r2-env-isolation-defects/plan.md`, `plans/r2-env-isolation-defects/tasks/D2.md`, ADR-137 (D4),
`tests/test_pid_registry_app_scoped.py`, `tests/test_pid_registry_checkout_acceptance.py`, `tests/test_pid_registry.py`.

## ADR-PMM-047: `run_event` — `RunFlag` (байт в разделяемой памяти без межпроцессного замка) вместо `multiprocessing.Event` (Task 1.10 system-run-state, F3, 2026-11-15)

**Статус:** принято. **Слой:** framework (`process_manager_module`).

**Контекст (F3 свежего ревью Ф1).** `run_event` был `multiprocessing.Event`: каждый `is_set/set/clear` берёт
межпроцессный замок. Дети читают флаг с частотой ~90 обращений/с на ребёнка (`reconcile_run_event`, `SourceProducer`,
`process_module`). Ребёнок, убитый (SIGKILL/OOM/segfault) внутри `is_set()`, оставляет замок занятым навсегда;
`_run_apply` трогает флаг под `_run_lock` PM — PM встаёт, а с ним `system.run.*`, публикация состояния и такт монитора
(воспроизведение: ребёнок держит внутренний замок, SIGKILL — три вызова висят дольше 3 с). Это нарушает принцип
владельца 5 (сбой одного процесса не валит соседей).

### Решение

1. `core/run_flag.py`: `RunFlag(initial: bool = False)` на `multiprocessing.RawValue(ctypes.c_bool, initial)`;
   `is_set() -> bool`, `set() -> None`, `clear() -> None`. Имена и смысл как у `Event` — подмена одной строкой:
   `ProcessManagerProcess._create_components`: `self._run_event = RunFlag()` (имя атрибута сохранено, потребители и
   раннер не меняются). `wait()` НЕ реализован: блокирующих потребителей в репозитории нет (проверено `git grep`),
   контракт «только опрос» закреплён в docstring и тесте.
2. Контекст `RawValue` — умолчательный (`multiprocessing.RawValue`), как у `RawArray("q", 3)` слота отчёта выхода и
   `Event` в `process_registry.py` (`from multiprocessing import Event, Process, RawArray`): `Process` реестра тоже
   умолчательный, объект согласован с ним при spawn (macOS, Windows).
3. **Инвариант ADR-PMM-034 сохранён.** Флаг уходит ребёнку ТОЛЬКО наследованием при spawn — kwargs `Process(...)`
   (`ProcessRegistry(run_event=...)` -> `run_process_function(..., run_event=...)`), не через bundle `custom`, очередь
   или Manager. Вне spawn `pickle` падает громко (`TypeError: cannot pickle 'mmap.mmap'`, проверено стадией 0), тихой
   порчи нет.
4. **Атомарность без замка и барьера.** Единственный писатель — PM (под своим `_run_lock`); читатели — дети, только
   `is_set()`. Читатель видит старое или новое значение — оба допустимы (фронт виден за доли секунды, как и раньше).
   Формально Python барьера памяти не даёт; безопасно по двум причинам: запись/чтение одиночного байта атомарны на
   x86-64 и arm64, а флаг не публикует зависимых данных (читатель по значению ничего больше не читает из памяти
   писателя, порядок видимости относительно других записей не нужен). Добавить зависимые данные или второго писателя —
   пересмотр решения.
5. Не меняются: `stop_event` (per-process, `process_registry.py`: `Event()` из `multiprocessing`) и
   `system_ready_event` (остаются `mp.Event`); `pause_event` в ADR не участвует: это `threading.Event` воркера внутри
   процесса (`worker_module/lifecycle/worker_lifecycle.py:72`), межпроцессного замка у него нет. Аннотации `Optional[Event]` в
   `process_registry.py` и `process_runner.py` (аннотация, не фабрика; `RunFlag` совместим по утиной форме `is_set`).
   Обращения PM к флагу под `_run_lock` остаются, но замка ОС больше не берут.

### Отвергнуто

- **Байт в `shared_resources_module`** (реестр, имя, жизненный цикл ради одного флага): лишний слой без выигрыша;
  рядом уже живёт `RawArray` слота отчёта выхода тем же путём (принцип 4: меньше слоёв при равной функции).
- **`RawValue` с замком по умолчанию / `mp.Value`:** вернул бы тот же межпроцессный замок.
- **Оставить `Event` и ловить зависание таймаутом:** замок не отпустить снаружи, `_run_lock` держится — PM всё равно
  встаёт.

### Известная цена и остаточное

- Читатель может увидеть старое значение дольше одного опроса: гарантии «сразу» нет и не было (темп опроса детей — порядка 90 обращений/с).
- Windows не проверялся: наследование `RawValue` аргументом `Process` при spawn Windows предполагается по образцу
  `RawArray` слота, не проверено; стенд с `kill -9` на Windows — отдельная проверка стадии 4.
- Остальные `mp.Event` в PM/детях (`stop_event`, `system_ready_event`) тот же класс отказа не лечатся
  этим ADR; решение по ним и по `run_watch` (M1, OPEN_QUESTIONS 2026-11-12/-13) — Task 2.5. (`pause_event` воркера —
  `threading.Event`, класс отказа к нему не относится.)
- **Цепочка через `stop_event` (найдена свежим ревью, итерация 2).** Ребёнок, умерший внутри своего
  `stop_event.is_set()`, оставляет замок этого `mp.Event` занятым; PM затем зовёт `stop_event.set()`
  (`core/child_process_stop.py`, `request_stop`) — вызов виснет на потоке L-исполнителя, очередь последовательностей
  стоит, и STOP не выполняется. Флаг `run_event` эту цепочку не закрывает (замок другого события). Лечится в Task 2.5
  (замена `stop_event` на безблокировочный флаг или ограничение ожидания `set()`); до него остаётся риском.

**Reversible:** yes (одна строка в PM + удалить модуль).
**Risk:** low — API совпадает с `Event` по используемому подмножеству; покрыт тестами и break-injection.
**Refs:** `plans/2026-10-27_system-run-state/tasks/1.10.md`, `plans/2026-10-27_system-run-state/reports/phase1.review-opus-fresh.md`
(F3/С3), ADR-PMM-034, ADR-PMM-033 (`RawArray` слота), OPEN_QUESTIONS 2026-11-12 (M1) / Task 2.5,
`tests/test_run_flag.py`, `tests/test_run_flag_contract.py`, `tests/test_run_flag_pm_wiring.py`.

## ADR-PMM-048: Внеочередной heartbeat при смене готовности — подпись `(paused, ready, блокирующие причины)` вместо одного `paused` (Task 3.3 system-run-state, С5, 2026-11-16)

**Статус:** принято; риск «fault на ходу» — открытый вопрос владельца (ниже). **Слой:** framework (`process_module`,
сторона ребёнка; PM-сторона не меняется).

**Контекст (С5 свежего ревью Ф1).** Лист `processes.<n>.readiness` в сторе PM обновлялся только регулярным heartbeat
(~5,03 с) плюс внеочередным при смене `paused` (Task 1.2c). Смена `ready` или блокирующих причин ждала регулярного
такта: стенд 1.6 дал возраст листа от 1,99 до 5,68 с, приёмка «≤ 1 с» провалена 0 из 7. Следствия: устаревшие «готов» /
«не готов» на кнопке ЗАПУСТИТЬ и запаздывание `fault` при аварии на ходу.

### Решение

1. Метод внеочередной отправки `ProcessHeartbeat` (прежде «push при смене `paused`») переименован в `push_if_changed`. Единственный вызывающий — воркер `readiness_snapshot`
   (период 0,5 с, `process_module.py`, `_push_readiness_change`); сообщение строит тот же `_send_heartbeat_locked`, что
   у регулярного (`pid`, `status`, `workers_status` без `metrics`, `readiness` — копия снимка): форка формата нет, иначе
   `pid` не доедет и `_admit_heartbeat` отбросит сообщение.
2. **Подпись снимка:** `(paused, ready, frozenset((node, severity) блокирующих причин))`. Блокирующие — `failure` и
   `check_function` (`READINESS_BLOCKING_SEVERITIES` из `process_module/health/schema.py`, импорт на уровне модуля;
   копия в `process_manager_module/process/run_state.py` — это слой PM, импорт оттуда обратная зависимость). Push шлётся,
   когда подпись текущего снимка ≠ подпись реально ушедшего.
3. **Подпись «ушедшего» берётся из копии, реально ушедшей, внутри `_send_heartbeat_locked`** (в существующем `try`
   чтения снимка), и пишется ТОЛЬКО после успешного `send_message`. Её обновляют и регулярный, и внеочередной heartbeat
   (поле `_last_sent_sig`). Причины: (а) снимок, сравнённый до замка, к моменту отправки мог смениться — подпись «из
   сравнённого» помечала бы ушедшей копию, которой не было (гонка; следом уходит дубль); (б) запись до отправки пометила
   бы неудавшийся heartbeat «ушедшим» — смена потерялась бы; по той же причине подпись не пишется и при недоставке:
   `send_message` реального процесса не бросает, а возвращает `False` (`send_to_process` глотает исключения), и результат
   `False` не считается ушедшим сообщением. Push при недоставке возвращает `False` и логирует ERROR один раз на серию (только
   факт, без значений); повтор — следующий пересчёт снимка после антидребезга 0,5 с; (в) без записи регулярным после него уходил бы дубль того же
   снимка.
4. **Расчёт подписи внутри `try`** (`.get("node")` / `.get("severity")`; `reasons` не список и элемент не dict
   пропускаются). Битая причина не должна съесть регулярный liveness-heartbeat: иначе PM объявит процесс `unresponsive`.
   Сбой расчёта в push-пути (например, неhashable `node`) не бросает: ERROR один раз на тип исключения, в логе только
   тип, без текста плагина и значений причин.
5. **Что в подпись НЕ входит, и почему.**
   - `at` и `stale_after_s`: `at` растёт на каждом пересчёте, иначе поток ~2 сообщения/с на процесс, антидребезг его не
     гасит. Свежесть неизменного листа — отдельная задача (3.4 / `readiness.refresh` по запросу PM).
   - Тексты причин и `out_of_spec` / `maintenance`: не блокируют запуск, смена их текста не повод для сообщения. В листе PM
     они отстают до регулярного heartbeat (до ~5,5 с). Это решение, а не недосмотр.
6. **`ready` отдельно от причин.** Защёлка boot (`process_module._refresh_readiness_snapshot`) даёт `False -> True` без
   единой причины; подпись из одних причин эту смену не видела бы. Уменьшение набора блокирующих причин при том же
   `ready` — тоже смена (подпись другая).
7. **Первый снимок сменой не считается** (`_last_sent_sig is None`: готовность в PM ещё не уходила). Причина: не плодить
   push на старте. Следствие: boot-смена `ready False -> True` доезжает best-effort — если первый регулярный heartbeat ушёл
   без `readiness` (порядок не гарантирован, `reports/1.2.developer.md:200`), push по `None` не шлёт, смену донесёт
   следующий регулярный (≤ ~5 с).
8. **Антидребезг прежний:** `_PUSH_MIN_INTERVAL_SEC = 0.5` под `_send_lock` (один замок на регулярный и внеочередной
   путь); подавленная смена не теряется: сравнение с ушедшим повторяется на следующем пересчёте. Push НЕ двигает
   `_last_heartbeat_sent`: расписание регулярного heartbeat прежнее. Шторм ограничен дважды — воркером снимка (~2 Гц) и
   антидребезгом; при `at` вне подписи это ≈ 2 сообщения/с на процесс в худшем случае.
9. Ожидаемый эффект по коду: и лист, и `system.run.status` ≤ ~1,2 с от смены (статус не позже листа). Подтверждение — стенд
   стадии 4 (метод стенда 1.6, не менее 10 циклов в каждую сторону).

### Отвергнуто

- **Подпись с `at`:** поток push на каждый пересчёт, антидребезг лишь режет его до 2/с — трафик без новой информации.
- **Подпись из сравнённого снимка** (проще, без чтения из ушедшей копии): гонка между сравнением и отправкой, дубль после
  смены снимка в окне (см. п. 3).
- **Общий push с ТЕКСТАМИ причин:** тексты меняются плагинами произвольно, поток сообщений без значения для решения PM.
- **Лёгкое сообщение формата, отличного от heartbeat** (только `readiness`): форк формата; `pid` / `incarnation` не
  доедут, и `_admit_heartbeat` его отбросит.

### Открытый вопрос владельца: «fault на ходу»

`transition(running, tick, ready=False)` в PM даёт `fault` без гистерезиса, `fault` липкий, выход только `ack`. Раньше PM
видел срез готовности раз в ~5 с, и короткие провалы плагина часто не доходили до монитора. После 3.3 любой провал
длиннее ~0,5 с дойдёт и положит `running` в `fault`. Какие реальные плагины мигают `not_ready` на ходу — не проверено.
Варианты: принять (честная авария) либо гистерезис на стороне PM (отдельная задача). Решение владельца не принято; на
стенде обязателен soak `running` 10 мин: число переходов `running -> fault` до и после (ожидание 0 и 0).

### Известная цена и отложенное

- Свежесть НЕИЗМЕННОГО листа не меняется: заморозка процесса по-прежнему видна по `at` с регулярным heartbeat (срок
  молчания 15,0 с, допуск 10,0 с, окно `fault` 15,27 с). Лечится запросом PM `readiness.refresh` (C1) или Task 3.4.
- `stale_after_s` (3.4) и `incarnation` (3.6) в подпись не входят; push строится тем же построителем сообщения — оба
  доедут без правки push.
- Тексты неблокирующих причин и `out_of_spec` / `maintenance` в листе отстают до ~5,5 с (п. 5).
- Windows: возврат `Event.wait(0,5)` чуть раньше срока подавит push, задержка станет ~1,0 с — не проверялось.
- Boot-смена доезжает best-effort (п. 7).
- **Boot-push — лишний heartbeat на каждом старте процесса.** Через ~0,5 с после первого регулярного heartbeat (подпись
  `(False, False, ∅)`) уходит внеочередной с защёлкой boot (`(False, True, ∅)`): две подписи `ready` в первые секунды
  вместо одной. Стенд проверяет частоту контролем «тишина 60 с -> различных `at` 12 ± 1».
- **`send_message` выполняется под `_send_lock`.** Зависшая отправка внеочередного heartbeat держит замок и блокирует
  регулярный heartbeat (liveness) на то же время. Не проверялось; известная цена общего замка (п. 8).

**Reversible:** yes (вернуть сравнение по одному `paused`; поле `_last_sent_sig` и подпись — внутри `ProcessHeartbeat`).
**Risk:** medium — рост трафика heartbeat до ~2 сообщений/с на процесс при дребезге и раннее попадание в `fault` на
ходу (открытый вопрос выше); покрыто слепым набором и hazard-тестами автора, break-injection.
**Refs:** `plans/2026-10-27_system-run-state/tasks/3.3.md`, `plans/2026-10-27_system-run-state/reports/3.3.stage0-review.md`,
`plans/2026-10-27_system-run-state/reports/phase1.review-opus-fresh.md` (С5), `reports/1.6-1.8-1.7c.stand.md`,
ADR-PMM-047, `process_module/tests/test_heartbeat_readiness_push.py`,
`process_module/tests/test_heartbeat_readiness_push_hazards.py`.

### Поправка 2026-11-29 (Task 2.15f): в подпись входят все причины вместе с текстами

Решение владельца 2026-11-29: «Чинить во framework» (`plans/2026-10-27_system-run-state/decisions.md`).

**Что изменено.** Подпись снимка теперь `(paused, ready, frozenset((node, severity, reason)))` по ВСЕМ причинам, степень
не фильтруется. Смена предупреждения (`out_of_spec`, `maintenance`) и смена одного текста причины шлют внеочередной
heartbeat. Первые два элемента подписи и разбор битых входов прежние. Нехэшируемым теперь может оказаться и `reason`:
`TypeError` ловит зовущий, как в п. 4 (производители дают только `str`). `source`, `at`, `stale_after_s`, порядок
причин и ключ снимка `out_of_spec` в подпись по-прежнему не входят.

**Замер до изменения** (стенд 2.15a2, сим v2, `running`): `out_of_spec` появляется в листе за 1,0 / 4,0 / 4,0 с и
уходит за 5,0 / 5,0 / 5,1 с; блокирующая причина (`fault`) доходит за 0,47–0,98 с.

**Отменено в этом ADR:**
- п. 5, пункт «Тексты причин и `out_of_spec` / `maintenance`» («это решение, а не недосмотр»);
- пункт раздела «Отвергнуто» «Общий push с ТЕКСТАМИ причин»;
- формула подписи в заголовке и в п. 2 (только блокирующие пары);
- строка «Тексты неблокирующих причин ... отстают до ~5,5 с» в «Известной цене».

**Почему отменено.** Прежний довод: предупреждения не блокируют запуск, значит их смена не повод для сообщения. Но
оператор читает предупреждение из листа PM, и задержка до ~5 с для него заметна (замер выше). Текст нужен в подписи:
без него замена причины в той же паре `(node, severity)` (серво off <-> locked, «нет изделия» -> «слабое
распознавание», ушёл прибор A и пришёл прибор B) ждала бы регулярного такта. Прежний довод «тексты меняются плагинами
произвольно» проверен ревью на device_hub, presence_watch, камере, ml, inbox_watch: текст меняется только со сменой
состояния.

**Цена.**
- До 2 внеочередных сообщений в секунду на процесс: при мигающем предупреждении или у источника с числом в тексте
  причины. Частоту держит прежний антидребезг 0,5 с, второго ограничителя нет.
- Окно антидребезга общее на все причины: мигающее предупреждение может задержать блокирующую смену ещё до ~0,5 с.
- Контроль «60 с тишины -> 12±1 различных `at`» при мигающем предупреждении не выполняется.

**Не менялось:** антидребезг, `_last_sent_sig`, замок отправки, формат сообщения, сторона PM (лист PM кладёт сразу).
**Refs:** `plans/2026-10-27_system-run-state/tasks/2.15f.md`, `process_module/tests/test_heartbeat_warning_push.py`,
`process_module/tests/test_heartbeat_warning_push_hazards.py`.

## ADR-PMM-049: `RunConfig` — ключи работы PM одной моделью, `run_view` — один построитель вида (Task 2.7 S3b1 system-run-state, 2026-11-16)

**Статус:** принято. **Слой:** framework (`process_manager_module`).

**Контекст.** Ключи работы PM лежали врассыпную: `run_gate` проверялся в `_create_components()`, `run_stop_timeout_s` и
`run_restart_grace_s` — каждый своей копией проверки «число > 0» в геттере, прототип знал из них только `run_gate`
(`SystemConfig` остальные ключи молча отбрасывал). Вид состояния строили два места: `_publish_run_state` (листья) и
`_cmd_system_run_status` (ответ команды) — разный набор ключей, `stop_allowed` не было нигде.

### Решение

1. `process/run_config.py`: `RunConfig(SchemaBase)` — плоские поля `run_gate: StrictBool = False`,
   `run_autostart: StrictBool = False`, `run_stop_timeout_s` и `run_restart_grace_s` типа
   `Annotated[float, Field(gt=0, strict=True, allow_inf_nan=False)]` (умолчания 10.0 и 30.0). `RUN_CONFIG_KEYS` —
   имена полей по порядку. Новый ключ PM — одно поле в одном файле. `StrictBool` и `strict=True` отвергают `1`,
   `"true"`, `True` для числа, `"2"`: `PositiveFloat` пропускал `True -> 1.0` и `"2" -> 2.0`.
2. `run_config_value(key, raw) -> (значение, годно)`: `None` (ключа нет) -> `(умолчание, True)`; годное -> `(значение,
   True)`; негодное -> `(умолчание, False)`; на негодном значении не бросает. Значение входа в результат и в тексты
   WARNING не попадает (ADR-PMM-044 п.1); тексты WARNING PM прежние, дословно.
3. PM: `_create_components()` читает `run_gate` через `run_config_value`; геттеры `_run_restart_grace` и
   `_run_stop_timeout` остаются точками вызова и читают ключ при каждом использовании (как раньше), проверка — вызов
   `run_config_value`; `_DEFAULT_RUN_*` — псевдонимы умолчаний полей `RunConfig`.
4. `process/run_state.py`: чистая `run_view(state, since, *, run_gate, ack_allowed, reasons, last_fault) -> dict` с
   ключами `state, since, run_gate, start_allowed (state is ready), stop_allowed (state is running), ack_allowed,
   reasons, last_fault`. `_publish_run_state` обходит `run_view(...).items()` (дедупликация по `published` прежняя),
   `_cmd_system_run_status` возвращает `run_view(...)`. Новые листья `system.run.run_gate` и `system.run.stop_allowed`.
5. **`run_gate` и `run_autostart` читаются один раз** (в `_create_components()`): `config.reload` на них не действует до
   перезапуска PM. Числовые ключи читаются при каждом использовании и подхватывают изменение конфига.

**Дополнение 2026-12-03 (JIW v4, ADR-DS-012):** `run_config_value` стал тонкой обёрткой над общим читателем
`read_field` (`data_schema_module/core/validators.py`): судья — тот же вызов `model_validate`, что был здесь
раньше; `None` у ключей PM значит «ключа нет» и проверяется до читателя. Сигнатура и контракт п. 2 прежние.

### Известная цена

- Импорт `run_config` из прототипа грузит пакет PM (`import ...process.run_state` -> +1053 модуля, ~0,39 с,
  загружен `process_manager_process`). Принято. Вариант на будущее — вынести `RunConfig` в место, импорт которого не тянет
  `__init__` пакета PM; не исследован.
- `run_autostart` в схеме есть, PM его пока не читает (читает срез S3c, ADR-PMM-050).
- Блокирующий набор степеней причин (`health/schema.py`, `READINESS_BLOCKING_SEVERITIES`) по-прежнему имеет копию в GUI
  (`run_control.py`); `run_view` её не касается (S5).

**Reversible:** yes (вернуть проверки в геттеры и два построителя вида; удалить `run_config.py`).
**Risk:** low — поведение при умолчаниях не меняется, добавлены ключ `stop_allowed` в ответе и два листа; покрыто
слепым набором и hazard-тестами автора.
**Refs:** `plans/2026-10-27_system-run-state/tasks/2.7.md` (Ф4–Ф6, Ф13, DESIGN п.5–8а), `tests/test_run_config_and_view.py`,
`tests/test_run_config_and_view_hazards.py`, ADR-PMM-044.

## ADR-PMM-050: Автостарт работы — один раз за boot, латч под замком машины PM (Task 2.7 S3c system-run-state, 2026-11-16)

**Статус:** принято. **Слой:** framework (`process_manager_module`).

**Контекст.** С `run_gate: true` линия после boot стоит в `ready`, пока оператор не подаст `system.run.start`. Боевому
headless (без GUI) нужен START без оператора. Цикл «ждать `ready` -> START» снаружи PM (в `run.py`, стендах) пришлось бы
повторять в каждом пути запуска, а готовность и переходы машины известны только PM под `_run_lock`. Первый `ready`
приходит не только тактом `settled` из `booting`: окно `not_ready` после подъёма детей ~4 с, вход в `ready` — тактом
`tick` из `not_ready`.

### Решение

1. Ключ конфига PM `run_autostart` (поле `RunConfig`, ADR-PMM-049) читается один раз в `_create_components()` через
   `run_config_value`, сразу после `run_gate`. Негодное значение -> одна WARNING «run_autostart негоден (нужно true или
   false) — автостарт выключен»; `true` без `run_gate` -> одна WARNING «run_autostart без run_gate — автостарт не
   действует» (без гейта событие работы взведено с boot, START ничего не меняет источникам). Значение входа в текст не
   попадает (ADR-PMM-044 п.1). `config.reload` на ключ не действует (ADR-PMM-049 п.5).
2. **Латч** `AutostartLatch(enabled)` в `process/run_state.py` — чистый класс без IO, часов и своего замка.
   `observe(event, prev, new, code) -> bool`: выключенный — `False`; `stop`, `apply`, `ack`, `shutdown` (принятые и
   отказанные) и принятый `start` — гасят, `False`; `settled`/`tick` без отказа, `new` = `ready`, `prev` в
   {`booting`, `not_ready`} — гасит и даёт `True`; иначе `False`. Отказанный `start` (`not_ready`) латч не гасит:
   намерение оператора то же. Погасший латч не взводится — **один раз за жизнь PM**: перезапуск процесса набора
   (`ready` -> `not_ready` -> `ready`) автостарт не повторяет.
3. **Контракт замка:** `observe` зовётся только в `_run_apply` под `_run_lock`, сразу после `transition` — латч и
   машина решают одним шагом, параллельные такты дают ровно одно срабатывание. START подаётся ПОСЛЕ замка и после
   `_publish_run_state()`: `_run_lock` не реентерабелен, а START сам идёт через `_run_apply`.
4. START подаёт `_submit_run_sequence(self._run_autostart_start, "run-autostart")` — исполнитель `pm-lifecycle`; не
   взял (отказ `executor_busy`/`system_stopping`, `False` без ответа, исключение) — одноразовый daemon-поток, как у
   STOP. `_run_autostart_start()`: WARNING «автостарт: system.run.start (run_autostart)», затем
   `_cmd_system_run_start({})` (готовность оценивается заново). Успех — всё; `already_running` (оператор успел) —
   INFO «автостарт не нужен: линия уже в работе (already_running)»; иной отказ — WARNING «автостарт отказан: <код>»
   (только код, без причин). **Повтора нет.**

### Достижимость (почему таблица шире PM)

В PM взведённый латч бывает только в `booting`/`not_ready`: первые входы в `ready` его гасят, в `stopping`/`fault`
он уже погашен. Проверка `prev` и гашение принятыми `start`/`ack` в PM недостижимы — их держит только таблица
`test_run_autostart_hazards.py` (защита от будущей правки `transition`).

### Отвергнуто

- Цикл «ждать `ready` -> START» в `run.py` и стендах: размножается по путям запуска, гонка с машиной PM снаружи замка.
- Синхронный START внутри `with self._run_lock`: самоблокировка (замок не реентерабелен).
- `_submit_run_sequence` под замком: эквивалент по исходу, но добавляет порядок `_run_lock -> _routing_lock`
  (`_LifecycleSubmit._shift`) — риск взаимоблокировки, тестами не ловится.
- Повтор автостарта после отказа или после перезапуска процесса: решение владельца — один раз за boot; повтор — вне
  объёма (отдельный текст).

### Известная цена

- Отказанный автостарт (готовность ушла между тактом и START) оставляет линию в `ready`/`not_ready` до START оператора;
  в журнале — WARNING с кодом.
- Латч не отличает «первый boot» от `topology.apply`: `apply` гасит латч, после применения топологии автостарта нет.

**Reversible:** yes (убрать вызов `observe` и подачу в `_run_apply`, чтение ключа; без ключа поведение прежнее).
**Risk:** low — при умолчании (`run_autostart` нет или `false`) латч выключен, `observe` возвращает `False`.
**Refs:** `plans/2026-10-27_system-run-state/tasks/2.7.md` (Ф7, Ф8, Ф12, Ф14, DESIGN п.10–12а), `tests/test_run_autostart.py`,
`tests/test_run_autostart_hazards.py`, ADR-PMM-049, ADR-PMM-044.

## ADR-PMM-051: Флаг `run_active` — второй `RunFlag` PM «`running` и нет хода системного стопа» (Task 2.7d system-run-state, 2026-11-17)

**Статус:** принято. **Слой:** framework (`process_manager_module`).

**Контекст.** Команду плагина, опасную на ходу линии (`release_device` камеры и т.п.), ребёнок должен отказать в
`running`. `run_event` для этого не годится: при `run_gate` не true он взведён всегда, ребёнок не отличает `running` от
`ready`. Все пути команды (GUI relay, `request_command`, `backend_ctl`) сходятся в `CommandManager` ребёнка — признак
нужен там, а состояние знает только PM под `_run_lock`.

### Решение

1. `self._run_active = RunFlag()` в `_create_components()` рядом с `_run_event`, при любом `run_gate`; классовое
   умолчание `None` (PM из `__new__` — писать некуда). Флаг — производная, своего хранилища нет:
   `want = state is RunState.running and not stop_begun` (признак — `_system_stop_snapshot() is not None`).
2. Пишет флаг **одна функция** `_run_active_sync_locked(state, *, stop_begun=None)`, только под `_run_lock`, из
   **двух точек записи источников** (у каждого источника точка записи единственная):
   - `_run_apply` (состояние) — после переключения `run_event`, до записи `_run_state` (состояние не опережает флаг),
     без условия `run_gate`. В `stopping`, `fault`, `shutting_down` флаг снят: шаги `pre_stop` STOP оператора проходят.
   - `_begin_system_stop` (ход стопа; признак `_system_stop_info` пишет только он, сброса нет) — под
     `with self._run_lock, self._system_stop_lock:` флаг снимается ДО записи признака (`stop_begun=True`: второй раз
     `_system_stop_lock` не берётся, замок не реентерабелен). Так флаг верен при любом пути начала стопа:
     `system.shutdown` (graceful из `running` — флаг снят до постановки прохода, шаги идут в `running` при снятом флаге и
     взведённом `run_event`, Task 1.4), `supervision.status` при событии стопа, взведённом снаружи (инициатор `event`),
     стоп детей корня `_ChildrenStop.request_stop` (инициатор `event`). Перечислять пути не нужно.
   Поздний такт или START, прошедшие проверку стопа вне замка до `_begin_system_stop`, идут через `_run_apply` и читают
   признак уже под `_run_lock` — флаг обратно не взведут.
3. **Порядок замков** `_run_lock` -> `_system_stop_lock`. `_system_stop_lock` листовой: в блоках
   `with self._system_stop_lock:` других замков нет — обратного порядка нет. `_begin_system_stop` берёт оба в этом
   порядке; под `_run_lock` его не зовут (в блоках `with self._run_lock:` — только переходы, флаги и `_system_stop_lock`).
4. **Доставка** — путём `run_event`: `ProcessRegistry(..., run_active=)` -> kwargs `Process` ребёнка (каждое воплощение,
   рестарт тоже) -> `run_process_function(..., run_active=)` -> атрибут `_run_active` экземпляра до `initialize()`.
   `"run_active"` — в pop-фильтре bundle `custom` (ключ из рецепта не уедет в bundle). `None` (корневой PM от
   spawner'а, реестр без флага) — атрибут не ставится. Читатель — обёртка ключа плагина `run_locked_commands`
   (ADR-PM-062). Негодный ключ плагина закрывает: причина `failure` `source: "config"`, узел не готов (ключ
   безопасности; ключи подстройки `run_*` — WARNING и умолчание).
5. **Принятое ограничение (TOCTOU у START).** Команда, начавшая исполнение до `set()` флага, исполняется во время
   `running` — окно = время исполнения одной команды (флаг читается на исполнении, ожидание в очереди не в счёт). Исход
   в окне — как до защиты: охраняемая команда исполнилась в `running`. `fault` после неё — только у узлов, чья
   `readiness()` даёт причину (камера — после 2.2c). Закрытие требует замка, общего для PM и ребёнка, — новый
   межпроцессный слой; на этапе 1 не закрываем.

### Отвергнуто

- Отличать `running` по `run_event`: при `run_gate` false он взведён с boot.
- Список запрещённых команд в PM (`process.relay`): пути `request_command` и `backend_ctl` идут мимо `CommandManager` PM.
- Гашение кнопок в GUI: только UX, `backend_ctl` и `request_command` не закрывает.
- Свой атрибут «стоп начат» у флага: второе хранилище; признак хода стопа уже есть (`_system_stop_info`).

**Reversible:** yes (убрать вызовы `_run_active_sync_locked` и kwarg `run_active`; без ключа плагина поведение прежнее).
**Refs:** `plans/2026-10-27_system-run-state/tasks/2.7d.md` (Ф3, Ф4, Ф8, DESIGN п.1, 2, 5), ADR-PM-062, ADR-PMM-047,
`process_module/tests/test_run_locked_commands.py`, `tests/test_run_active_flag_hazards.py`.

## ADR-PMM-052: Порт управления закрыт без токена; поставка выключена, dev-старт — `BACKEND_CTL=1` (Task 0.12b observability-signal-contracts, 2026-11-22)

**Статус:** принято. **Слой:** framework (`process_manager_module`) + поставка прототипа (`system.yaml`).

**Контекст.** Порт управления ПМ (`backend_ctl`, TCP на 127.0.0.1) принимал любую строку от любого локального процесса:
одна строка `system.shutdown` останавливала систему. Механизм `hello` с токеном есть в `SocketChannel` (ADR-RTR-017,
Task 0.12), клиенты читают токен из файла порта (BCTL-ADR-011, Task 0.12a). Поставка (`system.yaml`) держала порт
включённым (`enabled: true`) с ложным комментарием «в проде ставить false».

### Решение

1. **Порт без токена закрыт.** `setup_backend_ctl_channel` создаёт `SocketChannel` всегда с
   `authenticator=token_authenticator(<callable holder>)`. Пока holder пуст, authenticator возвращает `False`
   (закрыто по умолчанию: accept-цикл работает уже между `start()` и записью файла).
2. **Жизненный цикл файла токена** (`~/.multiprocess_framework/ctl_<порт>.token`, 0600; путь —
   `socket_auth.resolve_token_path`, `BACKEND_CTL_TOKEN_FILE` главнее):
   - файл пишется ПОСЛЕ успешного `start()` и по ФАКТИЧЕСКОМУ порту (`channel.port`: при `port: 0` порт выбирает ОС);
     затем токен кладётся в holder;
   - неудачный bind (второй ПМ на занятом порту) файл не трогает: он принадлежит первому ПМ;
   - ошибка записи (любое исключение) → `channel.close()`, `unregister_channel`, ERROR без токена, `return None`.
     Открытого сервера без файла не бывает;
   - залипший файл (SIGKILL, `_force_kill_tree`) перезаписывается при следующем старте атомарно (`os.replace`);
   - путь и токен хранятся на канале; `teardown_backend_ctl_channel` удаляет файл ДО `channel.close()` и только если
     `read_token(path)` равен токену этого канала. Файл, перезаписанный другим ПМ, остаётся. На пути по умолчанию
     это недостижимо на POSIX (файл удаляется до `close()`, второй ПМ не займёт порт, пока первый слушает; на Windows при безусловном `SO_REUSEADDR` не проверено, `OPEN_QUESTIONS`); путь один —
     общий `BACKEND_CTL_TOKEN_FILE` у двух ПМ на разных портах;
   - токен в журнал не пишется (журнал называет путь файла).
3. **Поставка выключена.** `system.yaml` → `backend_ctl.enabled: false`: простой старт порт не открывает. Dev-старт,
   стенды и харнесс включают порт `BACKEND_CTL=1` (`is_enabled` — OR env и конфига; харнесс ставит env сам).
   Носитель правила — этот ADR: сохранение настроек из GUI стирает комментарии yaml.
4. Не здесь: `host` вне loopback и `allow_remote` (решение владельца В-1 → `gui-service` 2.2), TLS, роли (2.3).
5. Тесты не пишут токен в настоящий `HOME`: autouse `_offline_home_isolation` (`backend_ctl/tests/conftest.py`) и
   `_isolated_home` (`process_manager_module/tests/conftest.py`) уводят `HOME`/`USERPROFILE` во временный каталог; первая
   выключена при `--backend-live`, у тестов с `headless_backend` и у тестов с маркером `harness_smoke` (бэкенд пишет токен под настоящим `HOME`; цена маркера — в `OPEN_QUESTIONS`).

### Отвергнуто

- Записать токен до `start()`: при `port: 0` имя файла — `ctl_0.token`, клиент его не найдёт; при занятом порту
  перезапись затёрла бы токен работающего ПМ.
- Оставить сервер открытым при ошибке записи файла (с ERROR): одна строка снова останавливает систему.
- Удалять файл без сверки токена: при общем `BACKEND_CTL_TOKEN_FILE` стоп одного ПМ удалял бы файл другого.
- Гейт `allow_remote` в этой задаче: в схеме `BackendCtlSection` нет поля (pydantic отбросил бы его молча); решение
  В-1 относит правила вне localhost к 2.2.

**Принятые ограничения.** (1) Общий `BACKEND_CTL_TOKEN_FILE` у двух ПМ — последний писатель выигрывает: после старта
B клиенты A получают отказ (в файле токен B), стоп A файл B оставляет, стоп B удаляет. (2) Сверка при удалении и само
удаление — два шага без замка (TOCTOU): ПМ, перезаписавший общий файл ровно между ними, теряет файл до своего
рестарта. Окно — микросекунды на стопе.

**Reversible:** yes (`enabled: true` в `system.yaml`; authenticator и файл — откат шага 1 в `backend_ctl_endpoint.py`).
**Refs:** `plans/2026-11-21_observability-signal-contracts/tasks/0.12b.md`, ADR-RTR-017, BCTL-ADR-011,
`backend_ctl/tests/test_token_handshake.py`.

## ADR-PMM-053: Состояние работы системы — машина в PM, гейт `run_event`, отдельный от барьера сигнал готовности (Task 2.5 system-run-state, зонтичный, 2026-11-26)

**Статус:** принято, реализовано. **Слой:** framework (`process_manager_module`; хуки ребёнка — ADR-PM-067).

Зонтичная запись: частные решения не повторяет, а ссылается на них. Факты сверены чтением кода `ee9663f51`
(2026-11-27, после слияния C-36); тесты при написании не запускались. Номера строк — на этот коммит.

**SHA задач в `main`.** 1.1 `df6aa3ff9`. Слияние Ф1 `506eea281`, внутри: 1.2 `95a911c97`, 1.9 `e1ee37278`, 1.3
`9b409b120`, 1.3b `0c546c6af`, 1.4 `d96f07655`, 1.2c `3f4dc1b49`, 1.7 `6aa5db361`, 1.5 `e62b249f0`, 1.6 `4f2fe7df8`,
1.8 `1f569fd4c`, 1.7c `7f2531229`, 1.8b `e4a946849`. Позже: 1.10 `b5cd6d8d8`, 1.11 `b74783413` и `d859338e0`, 3.3
`762a11210`, 2.7 / 2.7d / 2.9 `85a0521c5`, 2.3 `4a73cdc9e`, 2.2 `8ff4fd151`, 2.9b `7410b16eb`, 2.1 `f32812114`,
2.2d `98daa4b41`, 2.2e `ecdca7f18`, 2.6 `1b3e29b48`, 2.8f `b91a5879f`, 2.10 и 2.11 `889491c80`, C-36 `027706dbd`.

### Контекст

Требование владельца (2026-10-27): рецепт на старте поднимается, но не работает; ЗАПУСТИТЬ доступно, когда готовы все
узлы рецепта; есть ОСТАНОВИТЬ; молчание узла = не готов; у «не готов» есть причины. До этой работы был барьер подъёма
процессов с liveness-фолбэком (ADR-PMM-011, ADR-PMM-023), и плагины работали сразу после boot.

### Альтернативы

| Развилка | Выбрано | Отвергнуто и почему |
|---|---|---|
| Владелец машины | PM: он держит топологию, барьер, shutdown, apply | сервис `recipe` (его нет без `recipes:` в манифесте); `app_module` (framework должен уметь сам) |
| Гейт кадров | один флаг в разделяемой памяти, наследуется при spawn | IPC-рассылка паузы (рестартованный ребёнок не знает состояния, гонка «команда до обработчика»); `worker.pause_all` (глушит устройства и телеметрию, плагины не узнают); свой флаг в каждом плагине (N реализаций) |
| Сигнал «узел готов» | снимок в heartbeat, отдельно от барьера | строгий барьер (медленный ребёнок роняет boot; фолбэк закреплён тестами); только лист state-plane (он опционален, вердикт cto К2) |
| Автоперезапуск (В9) | (а): падение процесса с флагом — не авария в пределах окна | (б): авария, затем авто-квитирование и авто-START — линия всё равно стоит, а робот стартует без оператора (против В3) |

Плата выбранного: у PM ещё одна ось ответственности со своими полями и замками; в системе два понятия «готов»;
готовность узнаётся с задержкой heartbeat.

### Решение

**1. Состояния и переходы.** `booting`, `not_ready`, `ready`, `running`, `stopping`, `fault`, `shutting_down`
(`process/run_state.py:28`). Таблица — чистая `transition()` (`run_state.py:259`), тест
`tests/test_run_state.py::test_transition_table`. Запись состояния — `_run_apply` под `_run_lock`
(`process/process_manager_process.py:1075`).

| Откуда | Событие -> куда (отказ) |
|---|---|
| `booting` | `settled` -> `ready` / `not_ready`; `start` отказ `not_ready` |
| `not_ready` | `tick` -> `ready` / `not_ready`; `start` отказ `not_ready`; `apply` -> `booting` |
| `ready` | `start` -> `running` (готовность пропала — `not_ready`, отказ `not_ready`); `tick` -> `ready` / `not_ready`; `apply` -> `booting` |
| `running` | `stop` -> `stopping`; `tick` без готовности -> `fault`; `start` отказ `already_running`; `apply` отказ `running` |
| `stopping` | `settled` -> `ready` / `not_ready`; `start`, `apply` отказ `stopping` |
| `fault` | `ack` после завершённой остановки -> `ready` / `not_ready` (иначе `fault_stopping`); `start`, `apply` отказ `fault_unacknowledged` |
| любое | `shutdown` -> `shutting_down`; там `start` / `stop` / `ack` / `apply` отказ `shutting_down` |

`ack` вне `fault` — отказ `no_fault`. `topology.apply` проверяет машину первым действием
(`process_manager_process.py:2557`) и после применения ведёт `booting` -> `ready` / `not_ready`, не в `running`.

**2. `run_event` — это `RunFlag`, не `multiprocessing.Event`** (ADR-PMM-047, `core/run_flag.py:50`). PM — единственный
писатель; при `run_gate: true` под `_run_lock` держится `is_set() == (state == running)`, флаг переключается ДО записи
состояния (`process_manager_process.py:1153-1170`). Исключение — `stopping` с шагами `pre_stop`: флаг взведён до конца
шагов. Ребёнок получает флаг аргументом `Process(...)` (способ ADR-PMM-034). Наследование взведённого значения
рестартованным ребёнком проверяет `tests/test_run_auto_restart.py::test_restarted_child_inherits_armed_run_event`
(тест передаёт `mp.Event`; проводку `RunFlag` — `tests/test_run_flag_pm_wiring.py`). Второй флаг `run_active` и запрет
команд плагина в работе — ADR-PMM-051, ADR-PM-062.

**3. Два понятия «готов»: барьер не равен гейту.** Барьер (`_wait_processes_ready`) отвечает «процесс поднялся» и на
дедлайне считает живого готовым; эта работа его не меняла. Гейт START отвечает «узел готов к работе» — это
самоотчёт узла; доставку входных кадров гейт не проверяет:
- ребёнок кладёт `readiness` `{ready, reasons, paused, at}` и `pid` в heartbeat
  (`process_module/heartbeat/process_heartbeat.py:489-504`); внеочередная отправка при смене — ADR-PMM-048;
- монитор хранит последний лист и не принимает листы заменяемого воплощения
  (`monitor/process_monitor.py:315-397`); PM публикует `processes.<n>.readiness.*` в стор;
- `evaluate()` (`run_state.py:108`) идёт по набору применённой топологии (без PM и процессов с `run_required: false`):
  мёртвый процесс, нет листа или `at` старше срока молчания — `failure`; процесс, который супервизор
  перезапускает, — `failure` независимо от листа и живости (кроме окна п.7); причины листа берутся как есть, а лист
  `ready: false` без блокирующей причины даёт `failure` «<процесс> не готов» (`run_state.py:82-100`). Сверх того
  PM добавляет «не подтвердил остановку» и ошибку конфига п.7. Блокируют `failure` и `check_function`.
  Срок молчания — 3 интервала heartbeat (умолчание 3 × 5 с), для допуска `start` / `ack` — 2 интервала
  (`process_manager_process.py:1288,1349`).

Следствие: пройденный барьер и 100 % шкалы `system.progress.boot` не означают «готов».

**4. `run_gate`** (умолчание `false`, `RunConfig`, ADR-PMM-049; читается один раз при boot PM). `false`: флаг взведён
при создании и PM его не снимает ни при `stop`, ни при `fault`; машина показывает состояние, но кадры не гейтит
(`process_manager_process.py:337-339,1158`). `true`: гейтуемые источники не дают кадров до `system.run.start`.
Прототип включает `true`. Автостарт — ADR-PMM-050.

**5. STOP и авария** (описанное ниже — только при `run_gate: true`). При `false` STOP не выполняет `pre_stop` и не
ждёт `paused`: `stopping` и сразу итог по оценке; в аварии ждать нечего, `ack` разрешён сразу
(`process_manager_process.py:2009-2036`). STOP оператора при `true`: `stopping` -> шаги `pre_stop` (точка ADR-PMM-044) при взведённом флаге ->
снять флаг -> ждать `paused` у всех процессов набора до `run_stop_timeout_s` (10 с) -> `ready` / `not_ready`
(`process_manager_process.py:2102-2206`). Авария (потеря готовности в `running`): флаг снимает сам переход, `pre_stop`
пропускается, ожидание то же, состояние остаётся `fault`. Мёртвый и перезапускаемый процесс считаются
остановленными. Не подтвердивший в срок даёт причину `failure`, пока не покажет `paused` или не умрёт.

**6. `system.run.ack` и `fault` до квитирования.** `fault` сам не уходит, даже когда готовность вернулась. `ack`
принимается после завершения аварийной остановки (подтверждения или срок). `last_fault` получает `acknowledged_at` и
виден до следующего принятого `start`.

**7. `run_auto_restart`** (поле политики рестарта процесса, `core/restart_policy.py:86`; действует только вместе с
`enabled: true` и не для `protected`). В `running` такой процесс в перезапуске даёт `out_of_spec` «перезапуск <имя>»
вместо `failure`; супервизор отказался или прошло `run_restart_grace_s` (30 с) — `failure`, то есть `fault`. Флаг без
`enabled: true` — `failure` `source: config` на каждой оценке (в тексте amendments §1 было `preflight`).
«Не авария» говорит только о состоянии машины: что кадры дошли до нового воплощения, оно не подтверждает.

**8. Превью `run_gated: false`** (ключ конфига source-плагина). Источник с этим ключом производит кадры и при снятом
флаге, и наблюдатель его не паузит. Остальные плагины в `PAUSED` пропускают кадр насквозь без `process()`
(ADR-PM-067): превью идёт по цепочке без обработки. Что из этого показано вне `running`, решает приложение
(2.10, 2.11) для дисплея с ключом `run_view: running` (прототип, `DOM-004`; не путать с построителем `run_view()`).
При `run_gate` не `false`: вне `running`, в том числе в `fault`, плашка вместо кадра; в `running` не показывается кадр с
меткой `paused_by` (ADR-PM-066) и снятый до входа в `running`.

**9. Причины от узла.** Хук `readiness()` (ADR-PM-067), политика узла (ADR-PM-061), «плагин не поднят» и пропуск по
`REQUIRES`. Хука `preflight` и типа `PreflightFinding` из design.md §3.3 в `main` нет (amendments §4); 1.6 переписана
на `readiness()` и `REQUIRES`.

### Соответствие стандартам (`plans/2026-10-27_system-run-state/standards.md`, §9)

Это заимствование словаря и приёмов, а не заявление о соответствии для сертификации. Издания сверял web-researcher
координатора 2026-10-27; при написании ADR они повторно не проверялись.

| Стандарт | Издание | Что взято |
|---|---|---|
| PackML | OPC 30050 v1.01, 2020-11-11 (ANSI/ISA-TR88.00.02-2022 — издание не подтверждено) | подмножество состояний: Resetting=`booting`, Stopped=`not_ready`, Idle=`ready`, Execute=`running`, Stopping, Aborted=`fault`, Clear=`ack` |
| NAMUR NE 107 | ред. 2017-04-10 | степени `failure` / `check_function` / `out_of_spec` / `maintenance` |
| IEC 60204-1 | Ed. 6.0 2016 + AMD1:2021 (категории — по вторичному источнику) | замысел: STOP — управляемый останов с шагом «домой» (кат. 1), авария — останов на месте (кат. 2) |
| OPC 10000-100 (DI) | 1.05.0, 2025-11-15 | только проверка имён; OPC UA не реализован |
| ANSI/ISA-18.2 | 2016 (состояния — по вторичному источнику) | отдельное квитирование |
| ANSI/ISA-101.01 | 2015 — не подтверждено | неактивная кнопка показывает причину |

**Программный STOP и `fault` — не аварийный останов (e-stop).** E-stop — аппаратная функция безопасности
(ISO 13849 / IEC 62061). Эта машина её не реализует и не заменяет. Фактическое движение робота и ленты определяют
хуки `pause()` и шаги `pre_stop` приложения; их соответствие категориям останова этим ADR не доказано.

### Открыто: класс отказа остальных `mp.Event`

**Не решено.** `RunFlag` закрыл отказ для `run_event` (и так же построен `run_active`). `stop_event` и
`system_ready_event` остаются `mp.Event`: каждое обращение берёт межпроцессный замок. Гибель ребёнка в горячем чтении
такого события может оставить замок занятым и подвесить родителя на следующем обращении.
- `stop_event`: PM зовёт `event.set()` в `core/child_process_stop.py:216`; `try` там ловит исключение, но не
  зависание. Цепочка «очередь исполнителя встала, STOP не выполняется» описана в ADR-PMM-047.
- `system_ready_event`: ребёнок читает его в preroll (`process_module/generic/source_producer.py:259-282`), взводит PM.
  Окно уже, чем у `stop_event`. Это рассуждение, не воспроизведение.
- Контроль самого класса отказа есть:
  `tests/test_run_flag.py::test_control_multiprocessing_event_hangs_when_child_killed_in_hot_read_loop` (даёт `skip`,
  если не воспроизвелось; по `decisions.md` 2026-11-26 на Windows 10 прошёл без `skip`). Он идёт на отдельном событии,
  а не на цепочке «настоящий PM + убитый ребёнок».
- Отсылки ADR-PMM-047 «решение — Task 2.5» (по `stop_event` и `system_ready_event`) этой задачей
  не исполнены: Task 2.5 — документация. Решения по `stop_event` и `system_ready_event` нет (`defects.md` C-128).

### Отложено

- Task 2.8 (узловые подписки в сторе, S1+П2) — в 2.0 (решение владельца 2026-11-26); в 1.0 узел состояния собирает
  потребитель (2.8f, слита `b91a5879f`). Контракт публикации состояния согласуется отдельно и ждёт владельца.
- Шкала `recipe_load` при горячей смене рецепта — в 2.0: решение координатора 2026-11-13; подтверждение владельца
  не записано (amendments §7). В 1.0 есть `system.progress.boot`.
- Held/Suspended, режимы PackML, OPC UA, частичный запуск, аппаратный e-stop — вне 1.0.
- Окно-заставка 2.6 слита (`1b3e29b48`, `multiprocess_prototype/splash/`); этим ADR не описывается. Стенд —
  `reports/2.6.stand.md`. Её таймаут считается от последнего роста шкалы (180 с, C-130, `90cf628e5`).

### Последствия и ограничения

- **Поток кадров после перезапуска (C-36, ADR-PMM-054).** По умолчанию `restart_reuse_queues: false`: новое
  воплощение получает свежие очереди. Остаток: после первого рестарта кадры выживших к нему идут через relay PM
  (под нагрузкой 2× от производственной не мерилась) до switch или перезапуска приложения; отправленное во время рестарта теряется без счётчика;
  на смене топологии PM свои брошенные очереди не отпускает (`defects.md` C-115, открыт). Гейт START и
  `run_auto_restart` доставку входа не проверяют: `running` без причин не доказывает, что кадры доходят;
  `inbox_stall_s` не видит груз, не дошедший до очереди получателя (ADR-PM-065). `true` — откат, возвращающий риск
  глухоты. Прочие остатки — в ADR-PMM-054.
- **Эта машина не защита привода.** C-125 закрыт (`be2e55613`, Task 2.13): пока робот-носитель рисует или стоит в DRAW,
  драйвер ПЧ отклоняет пуск и смену частоты, «Стоп» проходит; живьём проверено на симе v1, настоящий робот не проверялся.
  Открыт C-129: замок берёт режим из памяти драйвера, после перезапуска приложения или процесса `devices` посреди рисования
  пуск принимается (воспроизведено на дублёре транспорта, на железе не проверено).
- При `run_gate: true` каждый вход в работу обязан слать `system.run.start` или включать автостарт.
- Источник кадров вне пары `GenericProcess` + `SourceProducer` гейта не видит (замечание ревью 1.1, amendments §3; по
  коду при написании ADR не перепроверялось).
- Живой, но не подтверждающий `paused` процесс держит STOP до `run_stop_timeout_s`.
- Внеочередной heartbeat по смене готовности ускоряет `fault` в работе; этот риск — открытый вопрос владельцу
  (ADR-PMM-048).
- В10 и срок предупреждения о доставке решены 2026-11-26. В коде: индикатор «нет изделия» / «слабое распознавание»
  (2.2d, необязательный `Plugins/processing/presence_watch`, `out_of_spec`) и предупреждения «кадры не принимаются» /
  «обработка стоит» (2.2e, ADR-PM-065; выключено по умолчанию, ключ `inbox_stall_s`; включено в
  `hikvision_letter_robot` и `letter_robot_sim`).
- Открыты в плане: 2.4, 2.15, 3.2, 3.4–3.7 (3.4–3.7 после 1.0). Живая приёмка 2.4 (числа — `tasks/2.4.result.md`) не
  закрыта: на симе v2 после «Стоп» → «Запустить» без «Серво ВКЛ» линия `running`, а заданий до робота доходит 0 (3 из 3).
  Решение владельца — чинить до 1.0 (2.15, отдельный поток темы «серво»).

**Reversible:** частично (`run_gate: false` снимает гейт кадров; команды, листья и поле heartbeat остаются).
**Refs:** `plans/2026-10-27_system-run-state/{design,standards,amendments,decisions}.md`; ADR-PMM-011, -023, -034, -044,
-047, -048, -049, -050, -051, -054; ADR-PM-061, -062, -065, -066, -067.

---

## ADR-PMM-054: Рестарт даёт свежие очереди по умолчанию; занятый замок чтения виден в логе и счётчике (C-36, 2026-11-26)

**Контекст.** Читатель `mp.Queue` держит межпроцессный `_rlock` всё время `get(timeout)`. Убитый внутри `get`, он
оставляет замок занятым: ядро семафор не освобождает. При переиспользовании очередей (ADR-PMM-010, ветка B) новое
воплощение получает эту очередь и не читает из неё ничего. Расследование: `docs/reports/2026-11-20_lane-D2_C-36.md`;
бриф: `docs/reports/2026-11-20_lane-D2_brief-C-36-A.md`.

**Решение.**
1. Умолчание `restart_reuse_queues` — `false`: очереди процесса пересоздаются, incarnation растёт, выжившие сбрасывают
   стейл-ссылку (`routing.refresh`) и шлют через hub-relay PM. `true` — рабочий откат.
2. Проба `_rlock` каждой очереди убитого воплощения — после подтверждённой смерти и до `register_process`, в обоих
   режимах: 5 попыток `acquire(False)` с паузой 10 мс. Занятый замок: +1 к `orphaned_read_locks` (`supervision.status`)
   и строка с `C-36`, типом очереди и именем процесса. `false` — WARNING (очередь брошена, вреда нет); `true` — ERROR.
3. `true` и занятый замок: свежими становятся все очереди процесса (incarnation одна на процесс), отдельный ERROR.
4. Брошенные очереди получают метку «читатель ушёл». Метка берёт замок `mp.Event`, который убитый может оставить
   занятым, поэтому каждая очередь метится своим daemon-потоком с общим сроком 2.0 с; по сроку — ERROR, рестарт идёт.

**Отменяет.** ADR-PMM-010, ветка B для restart (переиспользование остаётся откатом); «Почему рестарт не маркирует» из
ADR-PMM-030 (действует только при `true` и свободных замках); в ADR-PMM-014 — «restart-reuse incarnation не меняется»
как умолчание.

**Цена.** Весь трафик выживших к перезапущенному процессу идёт через message-loop PM до switch или перезапуска
приложения. ADR-PMM-010 отверг это для restart как узкое место; здесь цена принята.

**Доказано** (Windows, настоящие `restart_process`, SRM, `ReaderGoneQueue`; замки осиротевают убитым spawn-помощником):
`test_c36_restart_queues_acceptance.py` (до правки 20 failed / 4 passed, после — 24 passed) и
`test_c36_restart_queues_hazards.py`. Умолчание выбрано лидом после зелёного живого замера шага 0; цифры замера — не в
этой записи.

**Отпуск брошенной очереди (вердикт cto, 2026-11-26).** Метка не отпускала выжившего, применившего
`routing.refresh`: `release_queues_at_exit` берёт очереди из текущего PSR, а брошенную оттуда уже сняли. Писатель,
положивший в неё больше буфера pipe, не выходил (40×1 КБ — не вышел за 8 с). Теперь есть `retire_queue(q)`
(`queues/core/reader_gone.py`): посчитать буфер, `close()`, под `q._notempty` — `cancel_join_thread()`; метка не
читается. Зовут её двое: `ProcessStateRegistry.drop_process_queues` (вне замка реестра; это рестарт и switch у
выжившего) и `_restart_process_replace` — ПОСЛЕ `register_process`, только объекты, которые в PSR заменены
(до замены параллельный `router.relay` берёт старую очередь, и она обязана быть открытой; невоссозданный тип
остаётся рабочим). `router.relay`, пришедший в окне замены, получает успех, а сообщение уходит в брошенную
очередь; в счёт попадает только остаток буфера (`queue_buffered_dropped_at_retire`). Замок `_notempty` нужен против первого `put`: без него отмена может прийти между
чтением `_joincancelled` и регистрацией join в `_start_thread` (3.12). Подстроенный порядок это воспроизводит;
200 неподстроенных повторов — нет. Счётчики `queues_retired` (только очереди, в которые процесс писал) и
`buffered_dropped_at_retire` — в `QueueRegistry.get_stats()` и в `introspect.router_stats` (`queue_retired`,
`queue_buffered_dropped_at_retire`), общие на процесс. Метка PM и
`release_feeders_at_exit` не менялись.

**Остаток отпуска.**
- Уже записанное в pipe брошенной очереди и не больше одного сообщения в `send` теряются без счёта; так же
  теряется `put`, прошедший проверку `_closed` до `close()`.
- Заблокированный daemon-feeder, его буфер и дескрипторы pipe живут до выхода процесса. Выживший держит не
  больше одного такого на очередь получателя — до своего перезапуска: после сброса новую очередь он не получает
  и шлёт через relay. Копит PM: по одному на каждый рестарт получателя, в очередь которого писал и застрял.
  Буфер при отпуске не очищается.
- Выживший отпускает очереди и процессов, снятых на topology switch (имя исчезло из снимка или сменилась
  incarnation), а не только перезапущенных: `put` по удержанной ссылке на них тоже отказывает.
- `put` по удержанной ссылке (каналы `{target}_{qtype}`) теперь отказывает с ошибкой, а не теряет молча.
- Кто отпускает займы SHM у кадров, застрявших в брошенной очереди, не проверено.
- PM на topology switch свои брошенные очереди не отпускает (по чтению, теста нет): `defects.md` C-115.
- Цепочка на настоящем PM и ребёнке на стенде не прогонялась.

**Не доказано и не решено.**
- Кадры и сообщения, отправленные во время рестарта, теряются. Счётчика этих потерь нет.
- Relay под нагрузкой 2× от производственной и три рестарта подряд не мерены.
- Протокол займов SHM (заморожен, выключен) с доставкой через relay не проверен.
- Живые тесты (`test_c36_restart_queues_live.py`, `test_fencing_live.py`, `test_routing_epoch_live.py`) при написании
  записи не прогонялись.
- **Риск kind-каналов.** Каналы `{target}_{qtype}` выжившего привязаны к старой очереди, `routing.refresh` их не
  снимает: при включённых kind-каналах (`FW_USE_KIND_CHANNELS`, по умолчанию выключены) отправка по такому каналу
  отказывает с ошибкой и на relay не переключается. До снятия каналов в `routing.refresh` вариант A с ними
  несовместим (выведено чтением).
- Широковещание выжившего после `drop_process_queues` не достаёт перезапущенного (выведено чтением).
- `_wlock` убитого писателя проба не ловит.
- Зависший поток метки живёт до выхода PM.
- `bool(restart_reuse_queues)` превращает строку `"false"` в `True`. Проба читает приватный `q._rlock`.

**Откат:** `restart_reuse_queues: true` в конфиге оркестратора.
**Refs:** ADR-PMM-010, ADR-PMM-014, ADR-PMM-030, ADR-SRM-016.
