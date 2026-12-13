# Process Module — Управление процессами в фреймворке

**Status:** ✅ Production Ready (49/49 tests passing, Refactoring Phase 8/8 Complete)

Модуль `process_module` отвечает за **создание, инициализацию, управление и мониторинг процессов** в многопроцессном фреймворке. Это центральный компонент, который координирует работу конфигурации, коммуникации, менеджеров и воркеров (через `worker_module`).

**Остановка:** `initialize()` открывает корень `proc/<имя>` (`planes | transport | work`), `stop()` только отменяет его, `shutdown()` закрывает один раз; наследник кладёт свои записи в `_own_work` / `_own_work_late` / `_own_transport` (ADR-PM-054, ADR-PM-059). Менеджеры корня получают область `<attr>-scope` сегмента (`stats_manager` -> `proc/<имя>/planes/stats_manager-scope`), она закрывается раньше их `shutdown()` (ADR-BM-009).

**Р4 (Task 1.2b-2):** `IProcessModule` объявляет `attach_stop_budget()` и `close_root()`; раннер выбирает путь корня по `isinstance(…, IProcessModule)`, а не по наличию `close_root`.

**Эталонные примеры конфигурации (plain dict):** [`docs/examples/process_config_canonical_examples.py`](docs/examples/process_config_canonical_examples.py). Поведение `ProcessConfigHandler` — в [`tests/test_process_config.py`](tests/test_process_config.py).

**Конфигурация в коде процесса:** после `initialize()` читайте параметры через **`IProcessModule.get_config` / `update_config`** или **`self.config_handler`** — это единая точка (фасад), без прямого разбора `bundle` или `SharedResourcesManager` в прикладной логике. Общая картина «schema→dict и ветки доставки»: [../../docs/CONFIG_GUIDE.md](../../docs/CONFIG_GUIDE.md).

---

## Быстрый старт

### Импорты

```python
from multiprocess_framework.modules.process_module import (
    ProcessModule,
    ProcessStatus,
    ProcessConfigDict,
)
```

### Создание простого процесса

```python
import time
from multiprocess_framework.modules.process_module import ProcessModule

class MyProcess(ProcessModule):
    def initialize(self) -> bool:
        """Инициализация процесса."""
        self.log_info("Инициализация MyProcess...")
        self.is_initialized = True
        return True

    def _on_shutdown(self) -> bool:
        """Завершение работы процесса."""
        self.log_info("Завершение MyProcess...")
        self.is_initialized = False
        return super()._on_shutdown()  # корень процесса закрывает ProcessModule

    def run(self):
        """Основной цикл процесса."""
        counter = 0
        while not self.should_stop():
            counter += 1
            self.log_info(f"Итерация {counter}")
            time.sleep(1)

# Использование
process = MyProcess("my_process")
try:
    process.initialize()
    process.run()
finally:
    process.shutdown()
```

### Процесс с воркерами

```python
from multiprocess_framework.modules.worker_module import (
    ThreadConfig,
    ThreadPriority,
    ExecutionMode,
)

class WorkerProcess(ProcessModule):
    def initialize(self) -> bool:
        """Инициализация процесса с воркерами."""
        self.log_info("Инициализирую воркеры...")

        # Получить менеджер воркеров (автоматически создан ProcessModule)
        manager = self.worker_manager

        # Создать воркер обработки данных
        def data_worker(stop_event, pause_event):
            while not stop_event.is_set():
                if pause_event.is_set():
                    time.sleep(0.05)
                    continue
                self.log_info("Обработка данных...")
                time.sleep(1)

        config = ThreadConfig(
            priority=ThreadPriority.NORMAL,
            execution_mode=ExecutionMode.LOOP,
        )
        manager.create_worker("data_processor", data_worker, config, auto_start=True)

        self.is_initialized = True
        return True

    def run(self):
        """Основной цикл с мониторингом воркеров."""
        while not self.should_stop():
            status = self.worker_manager.get_all_workers_status()
            self.log_info(f"Статус воркеров: {status}")
            time.sleep(5)
```

---

## Архитектура модуля

```
process_module/
├── __init__.py                  # Публичный API
├── interfaces.py                # IProcessModule, ISharedResources, IProcessCommunication
├── types/
│   ├── __init__.py
│   └── types.py                 # ProcessStatus, ManagerType, QueueType, TypedDict
├── core/
│   ├── __init__.py
│   └── process_module.py        # ProcessModule (главный класс)
├── lifecycle/
│   ├── __init__.py
│   └── process_lifecycle.py     # Жизненный цикл: initialize/shutdown
├── managers/
│   ├── __init__.py
│   ├── process_managers.py      # Инициализация менеджеров
│   ├── observability_wiring.py  # Сшивка плоскостей: hub, стор, tap'ы, документы, отбор широких записей
│   ├── observability_flight.py  # Flight recorder: дамп кольца записей процесса по вызову (ADR-PM-037)
│   ├── observability_reload.py  # Пересборка конфига из слоёв + readback + вердикт
│   └── observability_ttl.py     # Авто-возврат рантайм-правок по истечении срока
├── communication/
│   ├── __init__.py
│   └── process_communication.py # IPC через router_module
├── configs/                     # Схемы конфига (Pydantic)
│   ├── observability_config.py  # Секция observability + expand в manager-конфиги
│   ├── observability_layers.py  # Слои L0-L3, провенанс, сроки, валидация секций
│   ├── observation_policy.py    # Политика порта наблюдений: glob по пути (Ф4, ADR-PM-041/042)
│   └── telemetry_publish_config.py # Легаси-секция telemetry.publish (именованный источник)
├── config/
│   ├── __init__.py
│   └── process_config_handler.py # Парсинг конфигурации
├── state/
│   ├── __init__.py
│   └── process_state.py         # Делегирует в shared_resources_module
├── threads/
│   ├── __init__.py
│   └── system_threads.py        # Управление системными потоками
├── adapters/
│   ├── __init__.py
│   ├── process_adapter.py       # ProcessAdapter(BaseAdapter)
│   └── schema_adapter.py        # SchemaAdapter для конфигов
├── tests/                       # Unit-тесты (49 тестов)
├── README.md                    # Этот файл
├── STATUS.md                    # Карточка здоровья
└── ARCHITECTURE.md              # Детальное описание дизайна
```

---

## Ключевые концепции

### 1. Жизненный цикл процесса

```
initialize()
    ↓
[INITIALIZING] → инициализация менеджеров, воркеров, конфига
    ↓
[READY]
    ↓
run()
    ↓
[RUNNING] ← основной цикл процесса
    ↓
stop() / should_stop() → возврат True
    ↓
[STOPPING] → остановка воркеров
    ↓
shutdown()
    ↓
[STOPPED]
```

### 2. Компоненты ProcessModule

| Компонент | Класс | Назначение |
|-----------|-------|-----------|
| **Менеджер воркеров** | `WorkerManager` | Создание, управление и мониторинг потоков |
| **Маршрутизатор** | `RouterManager` | Межпроцессная коммуникация через каналы |
| **Конфиг-обработчик** | `ProcessConfigHandler` | Парсинг и валидация конфигурации |
| **Коммуникация** | `ProcessCommunication` | Отправка/получение сообщений |
| **Логгер** | `LoggerManager` | Логирование с категоризацией |

### 3. Опциональная конфигурация менеджеров (managers)

Через `proc_dict["managers"]` можно включить дополнительные возможности (все опциональны, обратная совместимость сохранена):

| Ключ | Назначение | Условие |
|------|------------|---------|
| `managers.logger` | Полный dict-конфиг LoggerManager (channels, scopes, modules) | При наличии `channels` |
| `managers.error` | ErrorManager (errors.log, critical.log, warnings.log) | При непустом dict |
| `managers.router.duplicate_messages_to_logger` | Дублирование сообщений в LoggerManager для отладки | При `True` |

Без `managers` в конфиге процессы работают как раньше (только LoggerManager, StatsManager, RouterManager по умолчанию).

### 4. Разрыв циклической зависимости (Рефакторинг)

**Проблема была:** `process_module` ↔ `shared_resources_module` (циклическая зависимость)

**Решение:** Используется `ISharedResources` (Protocol) для Dependency Injection:

```python
class ProcessModule(BaseManager, ObservableMixin):
    def __init__(
        self,
        name: str,
        config: Optional[dict] = None,
        shared_resources: Optional[ISharedResources] = None,
    ):
        self.shared_resources = shared_resources
        # Получаем через protocol, а не прямой импорт
        self.queue_registry = getattr(shared_resources, 'queue_registry', None)
        self.memory_manager = getattr(shared_resources, 'memory_manager', None)
```

Это обеспечивает **однонаправленный** граф зависимостей.

### 5. Dict at Boundary

Все данные, пересекающие границу процессов, передаются как обычные `dict`:

```python
# Конфигурация процесса (границ процесса)
config_dict = {
    "name": "process_1",
    "workers": {
        "worker_1": {
            "class": "my_module.Worker1",
            "thread": {"priority": "NORMAL"},
        }
    }
}

# Внутри процесса: типизированные объекты
process = ProcessModule("process_1", config=config_dict)
```

### 6. IPC через RouterManager

```python
# Отправить сообщение другому процессу
self.send_message(
    target="process_2",
    message={
        "command": "execute",
        "data": {"task": "compute", "value": 42},
    }
)

# Трансляция всем (broadcast)
self.broadcast_message({
    "event": "status_changed",
    "status": "running",
})
```

---

## ProcessModule API

### Жизненный цикл

```python
# Инициализация
success = process.initialize()  # → bool

# Основной цикл
process.run()  # Блокирует до stop()

# Остановка
process.stop()  # Сигнал к остановке

# Завершение
success = process.shutdown()  # → bool

# Проверка
is_stopping = process.should_stop()  # → bool
```

### Коммуникация

```python
# Отправить сообщение
process.send_message("target_process", {"command": "execute"})

# Трансляция
process.broadcast_message({"event": "ready"})

# Получить сообщение
msg = process.receive_message(timeout=1.0)
```

### Конфигурация

```python
# Получить текущую конфигурацию
config = process.get_config()  # → ProcessConfigDict

# Обновить конфигурацию
process.update_config({
    "workers": {"worker_2": {...}}
})
```

### Статистика

```python
# Получить статистику
stats = process.get_stats()  # → ProcessStatsDict
# {
#     "name": "process_1",
#     "running": True,
#     "queues": {...},
#     "workers": {...},
# }

# Получить статус
status = process.get_status()  # → ProcessStatus enum
```

### Воркеры

```python
# Получить менеджер воркеров
manager = process.worker_manager

# Создать воркер
manager.create_worker("worker_1", func, config, auto_start=True)

# Получить статус всех воркеров
all_status = manager.get_all_workers_status()
```

---

## Зависимости

- **Зависит от:**
  - `base_manager` (BaseManager)
  - `worker_module` (WorkerManager)
  - `router_module` (RouterManager)
  - `logger_module` (LoggerManager)
  - `shared_resources_module` (QueueRegistry, MemoryManager)
  - `data_schema_module` (SchemaAdapter)

- **Используется в:**
  - `process_manager_module` (оркестрация процессов)
  - `process_1`, `process_2` (прототип)

---

## Примеры

### Пример 1: Простой процесс с логированием

```python
class SimpleProcess(ProcessModule):
    def initialize(self) -> bool:
        self.counter = 0
        return True

    def run(self):
        while not self.should_stop():
            self.counter += 1
            if self.counter % 10 == 0:
                self.log_info(f"Counter: {self.counter}")
            time.sleep(0.1)

    def _on_shutdown(self) -> bool:
        self.log_info(f"Final counter: {self.counter}")
        return super()._on_shutdown()  # корень процесса закрывает ProcessModule

# Запуск
process = SimpleProcess("simple")
process.initialize()
process.run()
process.shutdown()
```

### Пример 2: Процесс с коммуникацией

```python
class Producer(ProcessModule):
    def run(self):
        for i in range(10):
            self.send_message(
                "consumer",
                {"data": i}
            )
            time.sleep(1)

class Consumer(ProcessModule):
    def run(self):
        while not self.should_stop():
            msg = self.receive_message(timeout=2.0)
            if msg:
                data = msg.get("data")
                self.log_info(f"Получено: {data}")
```

### Пример 3: Процесс с воркерами и конфигом

```python
config = {
    "process": {"name": "data_processor"},
    "workers": {
        "fetcher": {
            "class": "myapp.DataFetcher",
            "thread": {
                "priority": "NORMAL",
                "execution_mode": "loop",
            }
        },
        "processor": {
            "class": "myapp.DataProcessor",
            "thread": {
                "priority": "NORMAL",
                "restart_on_failure": True,
            }
        }
    }
}

process = ProcessModule("data_processor", config=config)
process.initialize()
process.run()
process.shutdown()
```

---

## Тестирование

Модуль включает полный набор unit-тестов (49 тестов):

```bash
# Запустить все тесты process_module
pytest multiprocess_framework/modules/process_module/tests/ -v

# Запустить конкретный тест
pytest ...tests/test_process_lifecycle.py::test_initialize -v

# С покрытием
pytest ...tests/ --cov=process_module --cov-report=html
```

**Тестовое покрытие:**
- `test_types.py` (12 тестов) — Enum, TypedDict, сериализация
- `test_process_lifecycle.py` (13 тестов) — initialize/shutdown/run/stop
- `test_process_communication.py` (14 тестов) — send/receive/broadcast
- `test_process_config.py` (10 тестов) — конфигурация, обновление

---

## Стандарты и соглашения

### Потокобезопасность

Все публичные методы потокобезопасны благодаря `RouterManager`, `WorkerManager` и `LoggerManager`:

```python
# Безопасно вызывать из разных потоков
process.send_message(...)
process.log_info(...)
process.worker_manager.create_worker(...)
```

### Абстракции и интерфейсы

Внешние модули должны зависеть только от `interfaces.py`:

```python
from process_module.interfaces import IProcessModule

def manage_process(process: IProcessModule):
    process.initialize()
    process.run()
    process.shutdown()
```

### Обработка ошибок

```python
try:
    process.initialize()
    process.run()
except Exception as e:
    process.log_error(f"Ошибка процесса: {e}")
finally:
    process.shutdown()
```

---

## Структура репозитория

```mermaid
graph TD
    SharedRes["shared_resources_module"]
    Process["process_module"]
    ProcManager["process_manager_module"]
    Worker["worker_module"]
    Router["router_module"]
    Logger["logger_module"]

    Process -->|"ISharedResources<br/>protocol"| SharedRes
    Process -->|"WorkerManager"| Worker
    Process -->|"RouterManager"| Router
    Process -->|"LoggerManager"| Logger
    ProcManager -->|"ProcessModule"| Process
    ProcManager -->|"SharedResourcesManager"| SharedRes
```

---

## Наблюдаемость процесса: три файла обвязки

> Сверено **2026-08-10**, коммит `b04a0c12`. Плоскость целиком —
> [`docs/observability/`](../../docs/observability/CONNECTORS.md); здесь только то, что делает
> **этот** модуль.

Процесс не просто «имеет логгер»: он **сшивает четыре плоскости, держит слои конфигурации и умеет
отвечать, что действует сейчас**. За это отвечают три файла в `managers/` плюс три схемы в
`configs/` (`observability_config.py`, `observability_layers.py`, `observability_audit.py`).

| Файл | Что делает | Когда зовётся |
|---|---|---|
| `observability_wiring.py` | сшивает `ObservabilityHub`, `ObservabilityStore` + store-tap'ы на **оба** менеджера (`logger` и `error`), forward-tap'ы живого хвоста (keyed по subscriber), плоскость документов (`wire_document_sink`), отбор широких записей (`wire_event_selector` → `WideEventSelector`, ADR-PM-036) и политику истории (`resolve_history_policy`) | **один раз** на `initialize()` (`ProcessModule._wire_observability_hub`); ручки отбора широких записей после этого перенастраиваются пересборкой (`apply_event_selector`) |
| `observability_flight.py` | flight recorder: политика дампа (`FlightRecorder`), сшивка `wire_flight_recorder`, пересборка `apply_flight_recorder`, readback `flight_plane_report`. Кольцо берёт у логгера (`read_sink_tail`), путь — дорогой файлов журнала (`log_paths.process_log_directory`); своего кольца и своей дороги записи не заводит (ADR-PM-037) | сшивка — **один раз** на `initialize()`; ручки после этого перенастраиваются пересборкой; сам дамп — по вызову `ctx.flight_dump` |
| `observability_reload.py` | **единственное** место, где секция раскладывается (`expand_observability`) и применяется (`apply_observability_layers`): пересборка из слоёв L0→L3, readback из живых менеджеров, трёхзначный вердикт | и файловый watcher, и IPC-команда `config.reload` |
| `observability_ttl.py` | авто-возврат правок L3 по истечении срока; исполняет такт heartbeat, а не свой таймер | каждый heartbeat процесса |

**Что из этого следует практически:**

* **`observability.commands.observe`** (`bool`, умолчание `true`) — выключатель наблюдателей `CommandManager`.
  Действует с запуска (`wire_document_sink`, и при пустой фабрике), по `config.reload` и истечению срока; readback —
  `command.observe`. Правка файла и смена рецепта на лету значение не переносят. Сток с `command_observer`
  подписывается на старте под именем `documents` и снимается до `close()`.
* **`observability.documents` и `observability.history` на лету не действуют.** Слои их принимают,
  но сшивка идёт только на `initialize()` — новое значение вступит в силу со следующего старта
  процесса. В `observability_reload.py` этих имён нет вовсе.
* **Пересборка — из источников, а не дельта поверх живого.** Дельта не умеет выразить «ключ удалён
  из слоя → вернись к нижнему», а с четырьмя слоями «вернуть как было» — основная операция.
* **`log_directory` приходит из машинного контекста** (`resolve_base_log_dir`: явный аргумент →
  `MULTIPROCESS_LOG_DIR` → `INSPECTOR_LOG_DIR` → `logs`) и переопределяется только явным ключом
  слоя. Иначе частичный reload уводил бы файлы логов в чужой каталог (живая находка 2026-07-22).
* **Срок правки исполняется не везде.** Процесс без heartbeat подметальщика не имеет; команда
  обязана ответить `ttl_enforced: false`, а не делать вид, что срок принят.
* **Порядок останова — часть контракта** (`lifecycle/process_lifecycle.py`):
  `console → command → router → error → stats → статус и итоговая INFO → logger последним`.
  Отказ гашения логгера не проглатывается — о нём говорит `emergency_log`.

---

## `observability.observation`: политика порта наблюдений одним glob (Ф4, ADR-PM-041/042)

Секция `observability.observation` (`ObservationPolicyConfig`, `configs/observation_policy.py`)
отвечает на вопрос «поедет ли ЭТОТ лист и как часто» **по ПУТИ дерева**, а не по имени листа.
До Ф4 решение принималось по суффиксу (`telemetry.publish.metrics.<имя>`), и это было не
неудобством, а невыразимостью: плагинный `fps` (`processes.<P>.state.plugins.<w>.fps`) и агрегат
фреймворка (`processes.<P>.state.fps`) делили один ключ решения, поэтому правило про один
неизбежно задевало другой.

```yaml
observability:
  observation:
    subtree_enabled: true          # действует ли дефолтное правило поддерева порта
    subtree_interval_sec: 1.0      # ЯВНАЯ частота этого правила — предохранитель значением
    rules:                         # правила оператора: {glob-путь: {enabled, interval_sec}}
      "processes.*.state.plugins.*.fps": {interval_sec: 1.0}
```

**Кто решает — четыре источника, и провенанс называет их вслух** (`introspect.observability` →
`observation.provenance.sources`):

| Литерал | Кто | Пример паттерна |
|---|---|---|
| `rule` | явное правило оператора | `processes.*.state.plugins.capture.fps` |
| `subtree_default` | дефолт поддерева порта (вариант «в») | `processes.*.state.plugins.**` |
| `whitelist` | легаси-секция `telemetry.publish` (белый список + её `default_enabled`) | `**.fps` / `**` |
| `ungated` | легаси-секции нет вовсе — гейта нет, как и до Ф4 | `**` |

**Порядок при пересечении — ЯВНОСТЬ, затем longest-prefix** (`resolution_key`; ред. по ревью Ф4,
решение владельца 2026-08-25). Старший разряд ключа — ступень явности источника, и только внутри
одной ступени спор решает `pattern_specificity` (число литеральных сегментов, затем число
сегментов, затем сам паттерн):

| Ступень | Кто | Почему здесь |
|---|---|---|
| 1 (старшая) | явное правило по пути `observation.rules` | оператор адресовал путь руками |
| 2 | ЯВНАЯ запись `telemetry.publish.metrics.<имя>` | оператор написал это имя намеренно |
| 3 | дефолт поддерева порта | умолчание, но названное значением |
| 4 (младшая) | `default_enabled` / «легаси-секции нет» | зонтик над ВСЕМИ именами |

**Цена ступени 2, которую обязан знать оператор** (названа ревью Ф4, итерация 2; замерено на
боевой секции прототипа). Запись `metrics.<имя>` матчится по ИМЕНИ через ВСЁ поддерево порта,
поэтому она перекрывает дефолт поддерева не только по `enabled`, но и по ЧАСТОТЕ. При боевом
белом списке `{fps, latency_ms}` правка `observation.subtree_interval_sec: 0.2` ускорит
`…plugins.capture.drops` (0.2, `subtree_default`) и НЕ ускорит `…plugins.capture.fps` и
`…plugins.capture.latency_ms` (остаются 1.0, `whitelist`) — при том что оба сверщика потолков
назовут `0.2` так, будто она управляет всем поддеревом. То есть `subtree_interval_sec` —
предохранитель варианта «в» — не управляет именами из белого списка. Адресовать такие листья
можно правилом по ПУТИ (`observation.rules`, ступень 1). Литералы `1.0`/`0.2` пришпилены в
`tests/test_observation_policy_review_f4.py::TestAWhitelistEntryOutranksTheSubtreeFrequencyToo`.

До этой редакции ступеней не было, и умолчание перебивало заявление: при
`{default_enabled: false, metrics: {fps: {enabled: false}}}` — то есть при ЗАПРЕЩЁННОМ оператором
`fps` — путь `processes.<P>.state.plugins.<w>.fps` резолвился `enabled=true` источником
`subtree_default` (у дефолта 3 литерала против 1 у суффиксной формы `**.fps`). На стенде это
означало, что чекбокс и частота ПЛАГИННЫХ строк пульта не делают ничего, а команда отвечает
`success`. Владелец согласился на «два умолчания в одной секции», но не на «умолчание перебивает
явное заявление».

Внутри верхней ступени порядок прежний и намеренно расходится с соседом
`telemetry_reload._central_rule_for_metric`, который на том же пространстве паттернов берёт
строжайший интервал: у соседа роль предохранителя IPC, здесь — заявка оператора. Довод и условие
возможной унификации — ADR-PM-042.

**Два умолчания в одной секции — названная цена варианта «в».** Внутри `processes.*.state.plugins.**`
умолчание allow (новая метрика плагина едет при НУЛЕВЫХ правках конфига — критерий М1: у новой
метрики записи в `metrics` НЕТ, поэтому легаси отвечает зонтиком, а зонтик младше дефолта
поддерева); вне его всё как было — deny-by-default с белым списком `telemetry.publish`. Поэтому
без провенанса оператор не отличит «разрешено дефолтом» от «разрешено руками».

**Что из этого следует практически:**

* **Пульт тот же, новых команд ноль.** Ключи едут слоями L1/L2/L3 и применяются единственной
  раскладкой `apply_observability_layers` → `apply_observation_policy`; подтверждаются
  `config_reload_verified` (секция `observation` заведена в `expected` рядом с `events`/`flight`);
  видны в `introspect.observability`.
* **Рантайм-правка живёт по сроку.** L3 снимается TTL (дефолт 300 с), и политика возвращается к
  нижнему слою — «гейт закрыт» имеет срок годности, замер длиннее TTL обязан ехать слоем L1/L2
  или `observability.persist`.
* **Набор правил — ОДИН ключ слоёв** (`observation.rules` в `OPAQUE_LAYER_PATHS`): ключи набора —
  glob-паттерны с точками, и per-ключевая бухгалтерия резала бы паттерн на сегменты пути. Цена:
  срок и слой-владелец один на весь набор, а не на правило.
* **Опечатка в ПУТИ правила не судится схемой и не может судиться** (имя процесса прикладное).
  Её голос — `observation.provenance.rules_matched_nothing`: правила, не совпавшие ни с чем.
  Пустой сегмент в паттерне (`a..b`) схема отвергает.
* **Потолки видят правила по пути — и оба сверщика видят ОДНО множество.** `capped_metrics`
  называет glob-правило, чья частота ниже телеметрийного тика; `detect_throttle_caps` — правило,
  которое молча срезал бы центральный троттл (ADR-PM-017 «no silent caps»). Множество кандидатов
  у обоих собирает `cap_candidates` — правила оператора ПЛЮС дефолт поддерева; до ревью Ф4 второй
  сверщик получал только `rules`, и назначенный предохранитель варианта «в» не судился вовсе.
  Правило по ПУТИ сверяется с central-правилом ПЕРЕСЕЧЕНИЕМ ГЛОБОВ (`_globs_intersect`), а не по
  последнему сегменту: суффиксное сравнение молча не видело `…plugins.capture.*`, `…plugins.**` и
  сам дефолт поддерева. Отсутствие троттла отдаётся отдельным полем `throttle_checked: false` —
  «сверять было не с чем» и «потолков нет» разные факты, и оба поля лежат в ОТВЕТЕ команды
  (`config.reload` → `observation_applied`), а не только внутри пересборки.
  **Названная частота — РЕАЛЬНЫЙ ask публикатора** (Ф3, задача 3.0, находка F1 вердикта CTO по Ф2):
  публикатор не публикует чаще такта heartbeat'а, поэтому ask = `max(заявленный interval_sec, такт)`,
  и такт — нижняя граница ЛЮБОЙ заявки, а не только нулевой (замещение нуля из Р-11 — её частный
  случай). Замер: `interval_sec=1.0`, такт `5.0`, троттл `2.0` — до правки отчёт называл потолок,
  которого нет (публикатор попросит `5.0`, и `2.0` его не режет); при троттле `6.0` потолок назван
  и несёт `publisher_interval_sec: 5.0`, а не заявленную `1.0`.
  **Оговорка про дорогу (задача 3.0a, находка Н5 ревью):** такт участвует только там, где
  вызывающий его знает. `config.reload` берёт его readback'ом у своего heartbeat'а; оптовый
  `telemetry.broadcast` такта РЕБЁНКА не имеет и судит заявку дословно — на нём ошибка модели F1
  ещё живёт (долг Task 4.12).
  **Отчёт считается ПОСЛЕ всех применений той же команды** (задача 3.0a, находка Н1 ревью,
  `observation_throttle_report`): он стоит на readback'е такта и publish-секции, а обе величины
  правят соседние стадии того же `config.reload`. Пока он считался раньше них, два ОДИНАКОВЫХ
  вызова подряд отвечали по-разному — первый «потолков нет», второй реальный потолок. Само
  применение политики порта осталось на прежнем месте: `reconfigure_telemetry` зовёт внутри себя
  соседний голос `_warn_capped_metrics`, который считает по ЖИВОЙ политике, и перестановка стадий
  заставила бы его говорить по политике прошлой правки.
  **`throttle_checked` отвечает за ВЫЗОВ, не за ОХВАТ**, и потому у сверщика есть третье показание —
  `capped_by_throttle_unjudged: {ключ: причина}` (та же задача, находка F2). Кандидат, у которого
  нет ни заявки, ни такта (heartbeat выключен), рассудить нечем; до правки он пропускался МОЛЧА, и
  пустой `capped_by_throttle` был неотличим от «потолков нет». Причин-литералов две: `"no_tick"` и
  `"unreadable_rule"` — правило троттла на адресе ЕСТЬ, а его интервал не число (задача 3.0a,
  находка Н3; такое правило не троттлит, а роняет `ThrottleMiddleware` со второго вызова, поэтому
  молчание скрывало бы сломанное правило, а не отсутствие потолка).
  Ключ кладётся в ответ ТОЛЬКО при непустом списке, поэтому его отсутствие значит «рассудили всех».
  **`bool` в правиле троттла — валидное правило** (задача 3.0a, находка Н2): живой
  `ThrottleMiddleware` исполняет `True` как интервал 1.0 и `False` как полную блокировку, поэтому
  обе половины сверщика его ВИДЯТ; до правки половина по пути его отбрасывала и роняла работающее
  правило в «судили, потолка нет».
  Молчание осталось там, где ответ определён и без ask'а: если на адрес кандидата не пересекается
  ни одно central-правило, потолку неоткуда взяться, и в веер он не идёт — иначе веер заполнился бы
  всем деревом и перестал бы что-либо значить. Разделение функций: `judge_throttle_caps` отдаёт пару
  `(caps, unjudged)`, `detect_throttle_caps` — прежняя тонкая обёртка с прежним типом ответа для
  вызывающих, которым веер не нужен.
  **Названный потолок остался у ключа `metrics.<имя>`:** он сверяется по СУФФИКСУ
  (`_central_rule_for_metric`), потому что это ИМЯ метрики, а что оно значит в дереве, знает
  только прикладной слой — framework обязан остаться generic. Правило по пути и central-правило
  могут иметь один последний сегмент и адресовать разные поддеревья; там отчёт по-прежнему может
  назвать потолок, которого на этом пути нет (ошибка в безопасную сторону).
* **Провенанс — счётчик, а не «ноль/не ноль».** `observation.provenance.rules_matched_nothing`
  отвечает на «правило не совпало ни с чем», `effective.rule_hits` — на «сколько раз совпало»
  (правило раз в час и правило каждый такт различимы). Диагностическое чтение счёт НЕ ведёт, а
  пересборка политики чужой правкой его НЕ обнуляет — обе половины находки ревью Ф4.
* **Названный потолок:** политика консультируется только там, где гейт СОБРАН (есть секция
  `telemetry.publish`). У процесса без неё гейта нет вовсе, всё публикуется каждый тик — паритет
  с поведением до Ф4, а не защита.

---

## `telemetry.publish.default_enabled`: белый список одним полем (ADR-PM-039)

Секция `telemetry.publish` (`TelemetryPublishConfig`, `configs/telemetry_publish_config.py`) —
publisher-gate: какие метрики процесс считает и публикует в дерево StateStore и как часто (см.
также «Уровни плагина» ниже). До этой ручки «выключить» означало перечислить ВЕСЬ каталог метрик
поимённо — каталог per-process (5-8+ имён) и растёт молча на каждом `declare_metric`, поэтому
перечисление протухало без единого голоса.

`default_enabled: bool = True` отвечает на вопрос «что делать с метрикой, для которой в `metrics`
нет правила»:

| `default_enabled` | Поведение неперечисленной метрики |
|---|---|
| `True` (дефолт, обратная совместимость) | ВКЛЮЧЕНА с `default_interval_sec` — конфиг только сужает/переопределяет |
| `False` | ВЫКЛЮЧЕНА — секция становится белым списком; включают только явные `metrics.<имя>.enabled: true` |

**Обратная совместимость трёхзначна, а не двузначна.** Секции `telemetry` нет вовсе →
`_build_telemetry_gate()` возвращает `None` (гейта нет, легаси-путь: публикуется всё без
рейт-лимита). `telemetry.publish.default_enabled: false` → гейт ЕСТЬ и активно молчит на весь
каталог. Эти состояния выглядят похоже на первый взгляд, но физически противоположны: `_loop`
передаёт в `build_worker_telemetry` `allowed_metrics=None` («всё разрешено») в первом случае и
`allowed_metrics=set()` («ничего не разрешено») во втором.

**Слияние с рецептом.** Глобальный `telemetry.publish` (`system.yaml`) и per-process
`blueprint.processes[].telemetry` конкретного рецепта сливаются `deep_merge`'ом
(`BlueprintAssembler._resolve_telemetry`,
`multiprocess_prototype/backend/assembly/assembler.py:206-226`) — рецепт, переопределяющий только
`metrics`, НЕ стирает глобальный `default_enabled`, если сам его не задаёт.

**Флип РТ-2 исполнен** (`plans/telemetry-stage6.md`, 2026-08-18, ADR-PM-040 в `DECISIONS.md`
этого модуля): боевой конфиг прототипа `multiprocess_prototype/backend/config/system.yaml`
с этой даты держит секцию `telemetry.publish` активной с `default_enabled: false` — push
уровней в дерево StateStore погашен по умолчанию для ВСЕХ процессов (GUI живёт опросом,
`introspect.telemetry` → `levels`). Каталог метрик — per-process и растёт молча импортом
(`declare_metric` на каждый импорт производителя), поэтому включать метрику обратно нужно
ИМЕНЕМ (`metrics.<имя>.enabled: true`) — перечислять весь каталог для восстановления
публикации не нужно и вредно: список протухнет без единого голоса на первом же новом
`declare_metric`, тот же аргумент, которым выше отвергли явное перечисление («Отвергнуто с
причиной»).

**Рантайм-правка в режиме `replace` (по умолчанию) СНИМАЕТ флип, если тело правки не повторяет
`default_enabled`.** `telemetry.reconfigure`/расширенный `config.reload` без `telemetry_mode:
merge` пересобирают `publish` ЦЕЛИКОМ из присланного тела; отсутствующий в теле `default_enabled`
берёт схемный дефолт (`true`), а не текущее значение живого гейта. Чтобы точечная правка (включить
одну метрику, поправить интервал) пережила флип — присылайте `telemetry_mode: merge`, либо
повторяйте `default_enabled: false` в каждой `replace`-правке. Голоса об этом нет: ответ команды
не отражает смену `default_enabled` (находка ревью Б1, закреплено
`test_telemetry_default_enabled_hazards.py::TestReplaceModeDropsDefaultEnabledSilently`).

---

## Наблюдаемость пути кадра (Task 4.5)

> Сверено **2026-09-30** по диффу `89336393..HEAD`. Решение и отвергнутые варианты —
> [ADR-PM-050](DECISIONS.md). Цель (`plans/transport-single-policy/task-4.5.md`): по постоянно
> включённым полям отнести задержку кадра к стадии и понять, чем упирается процесс — кодом или железом.

Все поля объявлены как метрики каталога (`declare_metric`; каталог фреймворка вырос с 5 до 10 имён), то
есть **push в дерево подчиняется гейту** `telemetry.publish` (при `default_enabled: false` включать ИМЕНЕМ,
см. раздел выше). **Опрос** (`introspect.telemetry` → `levels`) зовёт сборщик с `allowed_metrics=None` и
отдаёт поля при закрытом гейте.

| Поле | Где лежит | Что значит | Границы |
|---|---|---|---|
| `queue_wait_ms` | `processes.<P>.workers.<w>.*` (воркер с `PipelineExecutor`) | EMA (α = 0.1) ожидания коллекции в `chain_queue`: метка `enq_ts` ставится в `DataReceiver` перед `put`, читается исполнителем после `get` | Ожидание из-за backpressure на `put` входит намеренно. Чужой батч без метки не считается. 0 — показание («не ждали»), не отсутствие |
| `transport_ms` | `processes.<P>.workers.<w>.*` (воркер с `DataReceiver`) | EMA (α = 0.1) пути отправка → межпроцессная очередь data → unpickle → SHM-restore. Штамп `_t_sent_ns` (`perf_counter_ns`) ставят `SourceProducer` и `PipelineExecutor` на каждом item, `DataReceiver` вынимает его при приёме | Ключ есть всегда, `0.0` до первого отсчёта. Штамп сопоставим между процессами на Windows (`perf_counter` общесистемный; дельта родитель/потомок 0.6–0.8 мс, замер лида) — на других ОС не проверялось. **Включает и ожидание во входящей mp-очереди**, пока `DataReceiver` блокирован на `put` в `chain_queue`: рост `transport_ms` ВМЕСТЕ с `queue_wait_ms` — упор в исполнитель получателя, а не в транспорт (ревью 4.5 итерация 2, N1: `queue_wait` [400.4, 400.6, 0.2] мс → `transport_ms` 40.5) |
| `pacer_late` | `processes.<P>.workers.<w>.*` (`SourceProducer`, `IdleWorker`) | Сколько тактов `FramePacer` начато с опозданием (работа длиннее интервала); накопительный | Переживает `FramePacer.reset()`. Рядом уже были `effective_hz` и `target_interval_ms` — нового только счётчик |
| `cpu.cores` | `processes.<P>.state.cpu.cores` | Ядра процесса = ΔCPU-секунд / Δстенного времени между тиками heartbeat | См. ниже «Как читать `cpu`» |
| `plugin_ms.<плагин>` | `processes.<P>.state.plugin_ms` | EMA (α = 0.1) только самого `plugin.process()` / `plugin.produce()`, мс, 1 знак | Хуки, валидация портов и bypass (`enabled=False`) не входят; упавший плагин не пишет. Ключ — имя плагина: одноимённые экземпляры сливаются в одну EMA |
| `shm.bytes_written` | `processes.<P>.state.shm.*` | Байты массивов, записанных в SHM (после успешной записи) | Часть общего `state.shm`: секция не публикуется, пока все её счётчики нулевые |
| `shm.bytes_read` | там же | Байты массивов, **скопированных** при чтении по ссылке | Stale / torn / битая ссылка дают 0 |
| `shm.bytes_mapped` | там же | Байты массивов, прочитанных как **view** (zero-copy) | Отдельно от `bytes_read`, чтобы «скопировано» не включало «отображено» (ревью 4.5, находка 4) |
| `shm.restore_failures` | там же | Ссылок не восстановлено из-за сбоя открытия / битой ссылки | Штатный stale сюда не входит |

Байты считаются для успешно прочитанной ссылки даже если сообщение потом отброшено целиком (4.4c) —
`bytes_read + bytes_mapped` это верхняя оценка доставленного, не точная.

### Как читать `cpu`

* Считается `QueryProcessCycleTime` (Windows) / частота из реестра `~MHz`; вне Windows или при сбое
  ctypes/реестра — `time.process_time()`. Что применено — поле `method`: `cycles` | `process_time`.
* **Замер идёт на каждом тике heartbeat**; гейт решает лишь публикацию в дерево. Иначе под гейтом
  прототипа (`default_enabled: false`) значение никогда не считалось бы (ревью 4.5, находка 1).
  `sample()` зовёт только тик; опрос читает `last_cpu_cores` и окно не сдвигает.
* `None` — дельты ещё нет (первый тик).
* Частота `~MHz` **проверена только на i5-12500H** (3110 МГц; занятый поток дал 0.998 / 0.995 / 0.988
  ядра на окнах 0.03 / 0.3 / 2 с). На других процессорах (AMD, серверные) она может не совпасть с
  частотой счётчика тактов — там `cores` требует своей сверки.
* Классификация лимита: один процесс ≈ 1 ядро — упор в GIL/код; заняты все ядра — упор в железо.

### Ответы `backend_ctl` (не метрики каталога, гейту не подчиняются)

| Команда | Новое |
|---|---|
| `introspect.status` | `cpu: {cores, seconds_total, method}` (`seconds_total` — накопленные CPU-секунды, часы-синглтон `process_clock()`) |
| `introspect.queues` | к прежним `queue_sizes` добавлены `queues: {тип: {size, maxsize}}` и `chain_queue: {size, maxsize}` (у `GenericProcess` есть всегда, у процесса только с источником — `{size: 0, …}`; `None` — процесс не `GenericProcess`, например GUI). `maxsize`: `0` — без предела, `None` — узнать нельзя. У `mp.Queue` ёмкость берётся из CPython-приватного `_maxsize` |
| `introspect.router_stats` | `rings: [{key, name, depth}]` — см. `router_module/README.md` |

### Скорость и задержка процесса: `state.fps`, `state.latency_ms` (Task 0.8, ADR-PM-063)

Сборщик — `build_worker_telemetry` (`heartbeat/telemetry.py`). Читатель, не знающий правил ниже, получает число
другого смысла, чем до Task 0.8.

* **Пара ОДНОГО воркера — самой медленной стадии, а не максимум.** `state.fps` — `effective_hz` воркера с
  наименьшей числовой частотой среди «отработавших»; `state.latency_ms` — `cycle_duration_ms` этого же воркера
  (ноль — значение). Воркеры (30 Гц, 2 мс) и (5 Гц, 180 мс) дают `5.0` и `180.0`, а не `30.0` и `180.0`.
* **«Отработал» = в снимке воркера есть `last_cycle_age_s`.** Воркер без рекордера или без единого цикла в пару не
  входит.
* **Воркеры в статусах `stopped` и `completed` в пару не входят** (решение владельца 2026-11-21: остановленный
  командой `worker.stop` воркер иначе давал бы вечную ложную тревогу — его `1/возраст` падает к нулю).
  Упавшие (`error`), завершающиеся (`stopping`) и зависшие `running` остаются в паре и тянут её вниз как
  `1/возраст`. Лист `effective_hz` и `status` самого остановленного воркера публикуются как были.
* **Листья могут быть `None`.** Воркеры есть, а пары нет (никто не работал, у всех частота неизвестна или не
  конечна, все отработавшие остановлены) → `fps` и `latency_ms` публикуются явным `None`. Ноль — измерение,
  `None` — «данных нет»; старое число не живёт под свежей меткой. У процесса без воркеров вовсе (`workers == {}`)
  `fps` и `latency_ms` не публикуются.
* **Округления нет** у `fps`, `latency_ms`, `effective_hz` (стадия медленнее ~1 цикла за 20 с иначе читалась бы
  как `0.0`). Per-worker `cycle_duration_ms`, `queue_wait_ms`, `transport_ms` округляются до 0.1 как раньше.
* **`last_cycle_age_s` — только вместе с разрешённым `effective_hz`** (тот же гейт `hz_ok`): у ключа нет
  своего правила троттла, а меняется он каждый тик.

### Счётчики форвардеров в `introspect.observability` (Task 0.5c)

Секция `forwarders` ответа `introspect.observability`: `{<подписчик>: {sent, messages, dropped, send_failed}}` —
сумма счётчиков каналов `RecordForwardChannel`, созданных `wire_observability_forward` для подписчика
(`forwarders_plane_report`, `managers/observability_wiring.py`). `sent`, `dropped`, `send_failed` — в записях,
`messages` — в пушах, дошедших до `router.send`; `sent + dropped + send_failed` равно числу предложенных записей.
Ключ есть всегда (`{}` без реестра); запись реестра без `counters_snapshot` или бросившая даёт
`{"error": "<ИмяКласса>"}` без текста. `wired_at` отложен в Task 3.8.

### Что поля НЕ дают

* EMA держат последнее значение без трафика: `queue_wait_ms`, `transport_ms`, `plugin_ms` не
  «протухают». Свежесть — по `cycles` воркера в том же опросе, не по `snapshot_ts`.
* `transport_ms + queue_wait_ms + plugin_ms` — **атрибуция по стадиям, а не тождество** с задержкой
  кадра: сходимость суммы с измеренной задержкой не проверялась; время вне этих трёх стадий (например, отправка результата исполнителем)
  в эти три числа не входит.
* Живой стенд с этими полями в этой задаче не поднимался: числа выше — из замеров лида и ревью, не из
  боевого прогона.

---

## Политика переполнения `overflow` и маркер `not_inspected` (Task 4.7d)

> Решение, отвергнутые варианты и формула приёмки — [ADR-174](../../DECISIONS.md). Здесь только то, что видно из `process_module`.

Ключ процесса `overflow: latest|every` живёт в `extras` рецепта (typed-поля нет; плоская запись молча уходит в `metadata`).
Читает его `GenericProcess._init_data_pipeline` и передаёт в `DataReceiver`, `PipelineExecutor` и `FrameShmMiddleware`.
По умолчанию `latest` — кадр, не успевший в бюджет ADR-173, выбрасывается и считается. Под `every` на его месте рождается
маркер `not_inspected` (контракт — `router_module/middleware/not_inspected_marker.py`) — по одному на потерянный входной item:

| Где рождается | Причина (`reason`) | Код |
|---|---|---|
| потолок отставания приёмника | `lag` | `DataReceiver._bound_lag`: кадровая коллекция заменяется на месте `_MarkerBatch`, соседние `_MarkerBatch` склеиваются |
| отказ `restore_frame` | `stale_restore` | `DataReceiver.run_loop`, ветка `_shm_dropped`: маркер мимо коллектора |
| слот входа перезаписан до/после цепочки | `stale_exec` | `PipelineExecutor._run_batch`; post-chain маркеры идут прямо в `_send_results` |
| дверь отправителя | `door` | `FrameShmMiddleware` — см. `router_module/README.md` |

Пришедший по IPC маркер в любом режиме идёт в `chain_queue` отдельной коллекцией, мимо коллектора; шаги цепочки пропускают его
мимо плагинов без `accepts_markers` (без вызова, без счётчиков breaker, без проверки портов).

Счётчики воркеров (в `get_cycle_metrics()`):

| Ключ | Воркер | Когда есть | Что значит |
|---|---|---|---|
| `lag_dropped_items` | `DataReceiver` | `chain_max_lag_items > 0`, любой режим | Сумма items в выброшенных потолком коллекциях (`lag_dropped_total` — число коллекций) |
| `not_inspected_lag` | `DataReceiver` | только `every` | Маркеров рождено потолком; равно `lag_dropped_items` |
| `not_inspected_stale_restore` | `DataReceiver` | только `every` | Маркеров по отказу восстановления кадра из SHM |
| `not_inspected_stale_exec` | `PipelineExecutor` | только `every` | Входных items, заменённых маркером при stale на исполнении |
| `not_inspected_handled` | `PipelineExecutor` | всегда | Маркер-items, отправленных исполнителем (рождённые здесь и пришедшие сверху; дверные не входят) |

Под `latest` четыре ключа `not_inspected_*` отсутствуют (не нули). **В дерево телеметрии эти ключи не попадают:**
`build_worker_telemetry` публикует только объявленные метрики. Читать — `introspect.status`, поле `workers` (сырой статус
воркеров); счётчики двери — `introspect.router_stats`. Установлено чтением кода (`heartbeat/telemetry.py`), не прогоном.

---

## Уровни плагина: объявить и отдать (Task 3.5 / Ф1 «порт наблюдений», ADR-PM-038)

> Сверено **2026-08-20** (`plans/observation-port/plan.md`, Task 1.2 + фазовое ревью Task 1.5).
> Раздел отражает **дополнение ADR-PM-038 по Ф1**: адрес переехал с ПАРЫ `(имя, публикатор)` на
> ПУТЬ `state.plugins.<писатель>.<имя>`, арбитраж владения удалён целиком — не ослаблен. Прежняя
> (вторая) редакция раздела, где хранилище ключевалось парой и сборщик сверял объявленного
> владельца с публикатором (Р3.5-11), **ОТМЕНЕНА** этим дополнением; см. явную отмену в
> [ADR-PM-038](DECISIONS.md). Текст ниже описывает действующий механизм.

Плагину доступны две дороги для «сколько СЕЙЧАС», и они **разные плоскости**:

| Дорога | Разъём | Куда едет | Что даёт |
|---|---|---|---|
| **Уровень** дерева состояния | `ctx.declare_metric(имя)` + `ctx.publish_metric(имя, значение)` | `processes.<процесс>.state.plugins.<писатель>.<имя>` сборщиком телеметрийного тика | одно текущее число, publisher-gate, опрос `introspect.telemetry → levels` |
| **Агрегат** плоскости stats | `ctx.gauge(имя, значение)` (и остальная четвёрка) | `StatsManager` → окно → стор | агрегат за окно + история |

Имена соседние намеренно и означают РАЗНОЕ: `record_metric` — счётчик за окно, `publish_metric` —
текущее значение в дерево. Путать их — тот же класс, на котором фаза уже обжигалась; развилка
названа в [ADR-PM-038](DECISIONS.md).

**Правило первое: уровень публикует фреймворк.** Прямой `state_proxy.merge` из плагина в
`processes.<p>.state` едет **мимо** publisher-гейта, мимо сборщика тика и мимо опроса. Доказано
измерением: гейт `camera_0` закрыт на `fps` (readback `enabled=false`, `gate_active=true`), за
41.1 с чисто-тиковые `latency_ms` и `shm.boundary_crossings` дали **0** дельт, а `state.fps` —
**35**, потому что его писал плагин напрямую.

**Правило второе (действует с Ф1): адрес — путь, а не право на имя.** `declare_metric` — запись в
КАТАЛОГ имён (по нему publisher-gate резолвит правила конфига, GUI строит авто-строки), а не
право на имя: повторное объявление того же имени — идемпотентный no-op, `ValueError` на конфликт
двух владельцев у МЕТРИК больше нет (у лог-источников он остался намеренно — там имя по-прежнему
адрес правила, расхождение объяснено в шапке `observability_declarations.py`). Хранилище
`PluginLevels` ключуется ПИСАТЕЛЕМ (`writer → {имя → значение}`), и сборщик кладёт каждого
писателя в СВОЁ поддерево — `plugins.<писатель>.<имя>`. Два плагина, объявившие одно и то же имя,
дают ДВА РАЗНЫХ листа (`plugins.a.fps` и `plugins.b.fps`): спорить за имя стало **синтаксически
невозможно** — писатель определяет путь построением ключа, конфликт не проверяется и не
отбрасывается, потому что не существует как достижимое состояние.
До Ф1 здесь стояла сверка объявленного владельца с публикатором (парный ключ `(имя, публикатор)`,
Р3.5-11) и голос про самозванца при попытке украсть чужой лист — оба сняты целиком вместе с
классом дефектов, который они чинили точечными починками (четыре живых дефекта одного корня к
моменту снятия, разбор — досье S-8 плана `plans/observation-port/plan.md`). Явная отмена
формулировки — дополнение к [ADR-PM-038](DECISIONS.md), 2026-08-20.

**Весь тик — один `proxy.merge`** (Р3.5-12): воркеры + агрегат + `shm` + уровни плагинов в одном
payload под `processes.<name>`. Три отдельных merge были той самой парой записей, которую
арбитрировал троттл; заодно 3 IPC-сообщения на тик → 1. Ф1 сборку payload'а не меняла.

**Снятие адресуется ПИСАТЕЛЕМ: ушёл плагин — ушёл весь его узел (Ф2, 2026-08-23).**
`PluginLevels.retract(writer)` зовёт фреймворк в `ProcessModulePlugin._do_shutdown`, ПОСЛЕ
пользовательского `shutdown`. Он делает две вещи: убирает писателя из хранилища целиком
(`pop(writer)` — следующий тик и опрос его уже не показывают) и записывает уход в ведомость
`_departed` с запасом `DEPARTED_DELETE_BUDGET = 3`. Тик heartbeat'а ПЕРВЫМ шагом
(`_delete_departed_subtrees`) шлёт по каждому ушедшему `proxy.delete("processes.<p>.state.plugins.<писатель>")`
и списывает одно утверждение — **только если вызов вернулся без исключения**.

- **Запас конечен и тратится на успехе.** Дорога `state.delete` — fire-and-forget
  (`StateProxy._send` → `router.send_async`, ошибку транспорта ловит сам), подтверждения
  доставки у отправителя нет вовсе. Повтор — единственная доступная страховка от тихой
  потери; конечность делает цену пропорциональной событию (одна остановка ≤ 3 сообщения), а
  не времени жизни процесса. Исключение означает, что сообщение из процесса не вышло, —
  запас за него не списывается.
- **Живая публикация отменяет отложенное снятие СВОЕГО писателя** (`publish` снимает ключ с
  ведомости в той же критической секции). Пары «имя ↔ чужой писатель» не существует нигде:
  ключ ведомости — тот же сегмент пути, что и ключ значений.
- **Порядок в тике существен:** снятие идёт ДО сборки уровней и ДО раннего выхода «нечего
  слать». Иначе процесс, чей последний писатель только что ушёл, не снял бы ничего никогда
  (сторожится `test_writer_retraction_hazards.py`, инъекция «снятие в конец тика» красит 8
  тестов), а публикация вернувшегося писателя теряла бы лист до следующего тика.
- **`None` как «показания нет» не существует.** Нет писателя — нет поддерева, а не лист с
  надгробием.

Прежнее поимённое снятие с запасом переутверждений (`_retracted`, `pending_retractions`,
`confirm_retracted`, `RETRACTION_REASSERT_TICKS`, `None`-надгробия) удалено вместе с арбитражем
Ф1 и заменено не поимённо, а по писателю: его страж стоял на каталожном владении
(`metric_owners()`), которого после Ф1 нет, а во вложенной форме этот страж был бы всегда
истинен и клал бы надгробие на плоский путь при живом писателе (форма-дефект, найден при
планировании).

### Реестр НЕмигрированных писателей

Мигрирован **один** плагин — `Plugins/sources/capture` (уровни `capture_fps`, `frame_count`,
`drops`; адрес после Ф1 — `state.plugins.capture.<имя>`, был `state.<имя>`); объём выбран
владельцем (Р3.5-5): механизм судится на одном настоящем потребителе, а не на семи сразу.
Остальные семь прямых писателей в `processes.<p>.state*` на HEAD 2026-08-16 — здесь, с причиной у
каждого; список сверен с фактом 2026-08-16 после второй редакции ADR-PM-038 и переездом путей не
затронут — ни один из семи не публикует через `declare_metric`/`publish_metric`, поэтому Ф1 их
адреса не меняла. Реестр обязан переживать задачу: без него «почему у этих гейт не работает»
пришлось бы выяснять грепом заново.

**Имя `capture_fps`, а не `fps`** (Р3.5-13): это ДВЕ разные физические величины. `fps` фреймворка —
частота ЦИКЛА самой медленной стадии процесса (до Task 0.8 — `max(effective_hz)` по running-воркерам;
правило сменилось, см. «Скорость и задержка процесса» ниже и ADR-PM-063); `capture_fps` — сколько кадров в
секунду реально прочитано с камеры. Пока они ехали под одним именем, лист осциллировал бы даже при
идеальной доставке. Следствие названо: в исторической колонке `fps` у `camera_0` есть ступенька —
до 2026-08-16 измеренная частота захвата (~12.5), после частота цикла (~21.4). Миграции данных нет
намеренно; `capture_fps` персистится сам, JSON-колонкой `extra` стока телеметрии — переезд в
поддерево сменил и ключ `extra` (`state.capture_fps` → `plugins.capture.capture_fps`), непрерывность
истории по старому ключу рвётся осознанно (принятая цена Ф1, `plans/observation-port/plan.md`
Task 1.1).

| Писатель | Путь | Почему не мигрирован |
|---|---|---|
| `Plugins/processing/color_mask` | `…state` (`processed_count`, `avg_latency_ms`) | **кандидат №1**: два настоящих уровня. Не тронут только объёмом задачи; `status` в том же merge — фронт |
| `Services/ml_inference` | `…state` (`last_latency_ms`, `inference_fps`, …) | уровни есть, но в том же merge едут `loaded_model` / `last_label` / `active_providers` — **не уровни, а факты и фронты**; миграция требует разделить merge, это своя задача |
| `Plugins/utility/pilot_widgets` | `…state` (`tick_count`, `tick_value` + весь регистр) | публикует **весь регистр** ради отладки пути GUI←worker; уровни здесь не цель |
| `Plugins/processing/word_layout` | `…state.word_layout` | **прогресс раскладки**, а не измерение: `word`, `next_letter`, `slots_filled` меняются событием |
| `Plugins/sources/camera_service` | `…state.cam.actual` | **actual-параметры камеры** — константы на срок сессии, меняются командой |
| `Services/control_panel` | `…state.control_panel` | блоб из ~50 контролов; **не телеметрия вовсе** |
| `Services/phone_gateway` | `…state.phone` | слово/seq (фронты) + base64-миниатюра; уровнем не является ничего |

Отдельно, **вне** этого namespace и потому вне задачи: `Plugins/calibration/camera_robot`
(`calibration.state.*`) и `Plugins/hub/device_hub` (путь из конфига).

### Границы, которые задача НЕ закрывает

* `uptime` / `status` / `pid` пишет **ProcessManager** о ЧУЖОМ процессе из своего `first_seen`.
  Опрос процесса их отдать не может по построению — это граница, а не долг (ADR-PM-038).
  `uptime` при этом крупнейший источник дельт: 83 из 158 на `camera_0` за окно замера.
* `state.pid` мёртв: `None` у всех семи процессов живьём, писателя нет (seed `bootstrap.py`).
  Задача его не оживляет и не удаляет.

---

## Версия и совместимость

- **Версия**: 2.0.0 (Refactored, Phase 8/8)
- **Python**: 3.8+
- **Зависит от**: `base_manager`, `worker_module`, `router_module`
- **Обратная совместимость**: ✅ Да (старые процессы используют ProcessModule как раньше)

---

## Ссылки

- **ARCHITECTURE.md** — детальное описание дизайна (500+ строк, диаграммы)
- **REFACTORING_ASSESSMENT.md** — честная оценка рефакторинга (до/после, выводы)
- **STATUS.md** — карточка здоровья модуля, итоговые оценки, чеклист
- **interfaces.py** — публичные контракты (IProcessModule, ISharedResources, IProcessCommunication)
- **types/types.py** — типы и перечисления (ProcessStatus, ProcessConfigDict, и т.д.)
- **Plan** — `process_module_refactoring_40da2b2c.plan.md`

## Хук плагина `command_options`: опции регистрации команды (SPI.d1, ADR-PM-056)

`ProcessModulePlugin.command_options(command_name) -> Mapping[str, Any] | None` — публичный хук; умолчание `{}`.
`_auto_register_commands` зовёт его один раз на каждую команду из `self.commands`:

* **Пусто / `None`** — вызов `register_command(имя, метод)` байт в байт как до хука: два позиционных, без именованных.
  Плагины без хука ничего не замечают.
* **Ключи** — белый список `executor`, `key_from`, `targets`, `metadata`, `preempts`, `expects_full_message`,
  `contract`
  (именованные аргументы `CommandManager.register_command`, кроме `contract`; `preempts` — команда класса «стоп», F1c, ADR-CMD-009;
  `expects_full_message` — обработчик получает всё сообщение, F1t). Чужой ключ отбрасывается одной строкой ERROR;
  команда регистрируется без него.
* **Имя уже занято** (`get_command_info` через `getattr`, как у `set_config`) — одна строка ERROR, регистрации нет.
* **Исполнитель не принят** (`register_command(...) is False`; WARNING уже пишет менеджер команд) — одна строка INFO
  `команда <имя>: исполнитель не принят — регистрация без исполнителя` и повтор с `metadata` и
  `expects_full_message` (свойства обработчика, F1t): команда живёт синхронно на потоке роутера.
* **Среди опций был `preempts`, регистрация отказана** (F1c Д4) — запасной путь тот же (синхронно, `metadata`
  сохранена, ключа `preempts` в ней нет), но вместо INFO — одна строка ERROR: защита СТОП пропала, ждущие операции
  прибора этой командой не снимаются. Тест: `tests/test_plugin_preempt_options.py`.
* **`contract` — контракт параметров команды** (F8f): Pydantic-модель (подкласс `BaseModel`). Вынимается из опций
  до регистрации (в `register_command` не едет) и ставится в **реестр контрактов процесса**
  (`services.contract_registry`) с `params_in_data=True` — warn-мидлвар сверяет `message["data"]`, а
  `introspect.capabilities` отдаёт модель как `params_schema`. На configure реестра ещё нет (его создаёт
  `BuiltinCommands._register_message_guards` в `run()`, после boot() плагинов), поэтому плагин создаёт его лениво,
  пока есть `router_manager`; поздняя проводка подхватывает тот же объект и кладёт встроенные контракты с
  `override=True`. Повтор той же модели (и истинного `params_in_data`) — тихий no-op без вызова `register`;
  **конфликт** (иная модель на занятом ключе реестра) — `ValueError` до регистрации команды (`boot()` пишет ERROR
  и держит плагин в IDLE, ранее зарегистрированные команды остаются). Имя команды занято — ERROR «уже
  зарегистрирована», контракт не ставится. Реестра нет (`router_manager=None` или присваивание атрибута отказано)
  — команды регистрируются как прежде, ровно один **WARNING** на плагин (не на команду) с именами команд без
  контракта. Не модель — одна строка ERROR с именем типа, регистрация без контракта; `contract: None` — как
  «ключа нет». Пустое или нестроковое имя пропускается до регистрации. Существующая модель
  с `params_in_data=False` конфликтует с командой плагина. Команды и их контракты живут до
  завершения процесса, `shutdown` плагина их не снимает. См. `tests/test_plugin_command_contract.py`.
* Для `metadata.operation` вызов `introspect.capabilities` отдаёт копию описания результата.
  У `mode="async"` обязательны непустые строки `key`, `output`, `type`. У `mode="sync"`
  результат в ответе. В обоих случаях возможны `order_by` (строка) и `stop_class` (bool).
  Неполное описание пропускается. Допуск проверяет поставщик на выбранном устройстве.

Двойники: `testing.MockCommandManager.command_options` и `PluginTestBench.registered_command_options` хранят
именованные опции. Тесты: `tests/test_plugin_command_options.py` (автор), `tests/test_plugin_command_options_acceptance.py`
(слепая приёмка А26, А27).

## Хук плагина `request_stop`: весть о стопе процесса (C-60, ADR-PM-057)

`ProcessModulePlugin.request_stop(ctx) -> None` — необязательный хук; умолчание пусто. Жизненный цикл плагина на
закрытии процесса (`shutdown()` / `close_root()`):

```
initialize: configure → start            (IDLE → READY → RUNNING)
закрытие, фаза 2 work: request_stop       ← plugins-stop, первым
                       ожидание воркеров и исполнителей (срок W = work_s)
                       shutdown            ← plugins           (* → STOPPED)
```

Схема — для обычного процесса. Наследник вправе добавить поздние записи через `_own_work_late(work)`: они закрываются
после `plugins-stop`, но РАНЬШЕ воркеров (ADR-PM-059; так `ProcessManagerProcess` держит область `children` — ADR-PMM-040).

* Хук **запускает** остановку и возвращается; ждать — в `shutdown`. Идёт на потоке закрытия, параллельно ещё
  работают `process()`/`produce()` и операции исполнителя — потокобезопасность на плагине.
* Порядок между плагинами — обратный загрузке (как `shutdown`). Исключение хука — строка ERROR, сосед получает хук,
  остановка идёт дальше, `shutdown()` процесса возвращает `True`.
* Состояния: хук получают `READY` (в т.ч. упавший `start`), `RUNNING`, `PAUSED`; `IDLE` (упавший `configure`) и
  `STOPPED` — нет. Повторный вызов возможен — хук идемпотентен. `stop()` (отмена корня) хук не зовёт.
* `stop_event` воркерам процесса идёт ПОСЛЕ хука: хук не должен ждать то, что воркер отпускает по `stop_event`
  (замок, очередь, `join` воркера). Зависший хук оставляет воркеров без `stop_event` до окна PM; срока хуку
  фреймворк не ставит — защита только контрактом.
* Время хука ест срок `work`: хук дольше `W` оставляет `workers` выжившими (`proc/<имя>/work/workers` в
  `close_root().survivors`). Приём исполнителей уже закрыт: подача операции из хука получает `system_stopping`.
* Best effort: не зовётся при убийстве процесса и при сбое сборки процесса.

Тесты: `tests/test_plugin_stop_request_acceptance.py` (слепая приёмка R1–R5), `tests/test_plugin_stop_request_hazards.py`
(автор, H1–H7, H2b).

## Хуки работы системы: `readiness()`, `pause()` / `resume()` (ADR-PM-067)

Public API плагина для работы системы (машина состояний — у PM, ADR-PMM-053). Все хуки необязательные.

| Хук | Умолчание | Кто зовёт |
|---|---|---|
| `readiness(ctx) -> list[dict]` | `[]` — готов | поток `readiness_snapshot`, не чаще 2 раз в секунду |
| `pause(ctx)` | пусто | `run_event` снят (`RUNNING -> PAUSED`): первый раз поток инициализации в `boot()`, дальше `run_watch` |
| `resume(ctx)` | пусто | `run_event` взведён (`PAUSED -> RUNNING`): `run_watch`; `release_paused`, если `run_watch` не создан |

Источник с `run_gated: false` не паузится.

* Элемент причины: `{"severity": "failure" | "check_function" | "out_of_spec" | "maintenance", "reason": str}`.
  Первые две блокируют готовность. Текст — без значений входа, длиннее 200 символов обрезается.
* `readiness()`: быстро, без IO и замков. Исключение или неверная форма — причина `failure`.
* `pause()/resume()` идут **параллельно** `process()`/`produce()`: потокобезопасность на плагине, идемпотентность
  обязательна. Исключение оставляет состояние прежним, повтор не чаще раза в 1 с.
* В `PAUSED` `process()` не вызывается, вход идёт насквозь с меткой `paused_by` (ADR-PM-066). `produce()` источника
  гейтит `SourceProducer`; ключ источника `run_gated: false` оставляет его работать без START (превью).
* Плагин, пропущенный по `REQUIRES`, даёт в снимке причину `failure` «REQUIRES не удовлетворены: …».
* Удержание и степень узла задаёт рецепт: `readiness: {hold_s, severity}` (ADR-PM-061). Запрет команд плагина в
  `running` — `run_locked_commands` (ADR-PM-062).

## Коды условий

Словарь `health/codes.py`; импорт из пакета `process_module.health`: `is_valid_code`, `merge_codes`, `FRAMEWORK_CODES`.

* Грамматика: 1–4 сегмента `[a-z][a-z0-9_]*` через точку, весь код не длиннее 64 символов, тип ровно `str`.
  Плоский код (`key_missing`) годен. Проверять только `is_valid_code`.
* В наборе: коды `reasons[].code` и `refused_by` / `reason_code`, плюс `running` (отказ запертой команды).
  Коды поля `error` ответов `system.run.*` и `journal.*` не входят: их владелец — сама команда.
* `FRAMEWORK_CODES` — только коды фреймворка (неизменяем). Коды приборов объявляет драйвер и сводит с общими
  через `merge_codes`: негодный код, пустое или не-`str` описание, один код с разными описаниями — `ValueError`.
* `FRAMEWORK_CODES` (`MappingProxyType`) не пиклится, не копируется модулем `copy` и не сериализуется в JSON; наружу отдавать `merge_codes(...)` или `dict(...)`.
* Код не переименовывается; новый смысл — новый код.

## Действие условия

Схема и проверка `health/actions.py`; импорт из `process_module.health`: `check_action`, `ACTION_LABEL_MAX`.

* Форма: `{"command": str, "args": {имя: скаляр}, "label": str}`. Скаляр: `str | int | float | bool | None`, `float` только конечный; типы строгие (подклассы отказ). Любой другой ключ — «лишний».
* `label` (1..40 печатных символов) обязателен только при `check_action(..., button=True)`; без `button` необязателен, но если есть — те же правила.
* `check_action(action, commands=None, *, button=False) -> list[str]` — чистая, не бросает; пустой список — годно. `commands` — набор имён для членства (`None` — не проверять, `str` — одно имя).
* Обёртку шага `pre_stop` (`process`, `timeout_s`) снимает потребитель до вызова, иначе это «лишний ключ». `op` у `on_run_start` и `pause_action` приводит к `command` тоже потребитель.

## Прогресс загрузки: лист `system.progress.<id>` (Task 1.3b)

Любой узел сообщает прогресс одним вызовом: пишет в стор dict по пути `system.progress.<id>` (`progress_path(id)`,
корень `PROGRESS_ROOT`; файл `progress.py`). Чистый модуль: без IO, Qt и стора — писатель сам кладёт возвращённый dict
в свой API записи (PM — через `_state_op("handle_state_set", ...)`).

Лист (pickle-safe, ровно эти четыре ключа):

```
{"percent": int 0..100, "label": str, "done": bool, "updated_at": float}
```

* `ProgressTracker(steps: list[tuple[str, int]])` — шаги с весами в процентах (сумма 100; выше 100 процент обрезается).
  `advance(step, fraction=1.0, *, label="")` — шаг выполнен на долю 0..1 (вне диапазона обрезается, `nan` = 0);
  `finish(label="")` — 100 % и `done=True`. `done` ставит только `finish`: 100 % через `advance` ещё не `done`.
* Процент **монотонный**: не убывает никогда; доля каждого шага тоже (отступивший шаг не занижает итог).
* Неизвестный шаг — `ValueError` без значения шага в тексте; состояние трекера цело.
* Трекер **не потокобезопасен**: им владеет один писатель.

### Издатель `boot` (ProcessManager)

`ProcessManagerProcess.initialize()` ведёт `system.progress.boot` трекером `[("store", 5), ("started", 45), ("ready", 50)]`.
Веса — по ФАЗАМ, не по времени: стор поднят — 5 %; «запущен» растёт на k/N по числу стартовавших (N — процессы,
прошедшие валидацию конфига); «готов» — по объединению готовых из ВСЕХ вызовов барьера (гейты волн `depends_on`
возвращают подмножества — процент не откатывается на итоговом барьере). Для N = 3 без `depends_on`: 5, 20, 35, 50,
затем 100 с `done: true`.

* **Закрытие.** `finish` вызывается один раз в конце `initialize()` рядом с итогом `booting`, и при `ready`, и при
  `not_ready`. При k < N метка `запущено k из N` (100 % без неё скрыл бы неподнятый процесс). N = 0 — сразу `finish`.
  Провал `initialize()` оставляет лист с `done: false`.
* **Ступенька 50 %.** `_wait_processes_ready` возвращает результат только на выходе, поэтому на плоском boot (без
  `depends_on`) шкала стоит на 50 % до `boot_ready_timeout_s` (по умолчанию 5 с) и прыгает на 100. Барьер не менялся.
  При `boot_ready_timeout_s: 0` барьера нет: шаг «готов» не двигается, шкалу закрывает `finish`.
* **Фолбэк барьера.** На дедлайне ожидающие процессы считаются готовыми (фолбэк по liveness), поэтому 100 % шкалы
  **не** означает готовность узлов: готовность — это `system.run.*` и `processes.<n>.readiness`.
* **Чего лист не трогает:** итог STOP, `topology.apply`, рестарт процесса. Без стора шкалы нет (boot прежний);
  от `run_gate` шкала не зависит. Сбой записи лист теряет, но процент не откатывает и boot не валит.

Тесты: `tests/test_progress.py`, `tests/test_progress_hazards.py`; `process_manager_module/tests/test_boot_progress.py`,
`test_boot_progress_hazards.py`.

---

## Предупреждения о застое: `inbox_stall_s` (Task 2.2e, ADR-PM-065)

Ключ процесса в `extras` рецепта: `inbox_stall_s: 15.0` (1–600 с; нет или `0` — выключено; негодный — WARNING).
`GenericProcess` с processing-плагинами в `running` кладёт в снимок готовности причину `out_of_spec`:

- `<процесс>: кадры не принимаются` (`source: inbox`) — data-очередь не пуста, `cycles` приёмника стоит;
- `<процесс>: обработка стоит` (`source: pipeline`) — `chain_queue` не пуста, `progress_count` исполнителя стоит.

Обе сразу — отдаётся только вторая. Логика — `generic/inbox_watch.py`.

## Команды `journal.*`

Встроенные команды управления журналом процесса (Task 1.3 и 1.3a, ADR-PM-068). Сток — тот, что поднял
`wire_document_sink`; методы читаются структурно (`getattr`), пакет реализации фреймворк не импортирует.

| Команда | Параметры | Успех | Метод стока |
|---|---|---|---|
| `journal.read` | запрос к журналу: `journal`, `where`, `since`, `until`, `text`, `after`, `order`, `fields`, `limit` | страница + `status="ok"` | `read` |
| `journal.journals` | нет | каталог + `status="ok"` | `journals` |
| `journal.flush` | `timeout`: `0 < t <= 5`, умолч. `2.0` | `written`, `lost`, `pending` | `flush` |
| `journal.purge` | `journal`: непустая строка, обязательна | `journal`, `removed` | `purge_expired(journal=)` |
| `journal.record` | `journal` (обязательна), `event="diag"`, `summary=""` | `journal`, `seq` | `journals`, `record` |

Каждый ответ, включая отказы обработчика, несёт `process`, `boot`, `config_rev` из `sink.stats()`. Ключа нет (стока
или `stats` нет, он бросил, значение не `str`) — имя процесса, `""`, `""`; статус ответа это не меняет.

Настройка журнала — существующий `config.reload`, своей команды нет.

**Отказы** (`status="error"`, `reason`), в порядке проверки:

- `journal_not_wired` — стока нет; у `journal.read` — также сток без метода `read`;
- `unsupported` — у стока нет нужного метода;
- `bad_params` — негодные аргументы, метод не зовётся;
- `undeclared`, затем `protected` — только `journal.record`: имя не объявлено паспортом или журнал защищён;
- `not_written` — `record` вернул 0 (например, журнал выключен);
- `bad_page` — только `journal.read`: страница не dict;
- `journal_failed` — метод стока бросил или вернул негодную форму; плюс WARNING процесса.

**След.** `journal.purge` и `journal.record` пишут в аудит наблюдаемости действие `journal`
(`origin="command:<команда>"`, `key=<журнал>`, `op=<команда>`) на успех, `undeclared`, `protected`, `not_written`
и `journal_failed`. Записи этого действия не схлопываются. `origin` и `author` из запроса `journal.record` не
читаются: в записи всегда `origin="backend_ctl"`.

**Оговорки.**

- Чужой тип аргумента отклоняет общий разбор параметров **своей** формой: `{"success": False, "process",
  "command", "reason"}`, без `status`, `boot`, `config_rev`. Клиенту надо проверять обе формы отказа.
- Строгий режим (`FW_CONTRACTS_STRICT=1`) **молча отбрасывает** сообщение built-in команды с негодными
  аргументами (чужой тип, неизвестный ключ): ответа с отказом не будет.
- Явный `null` судит получатель: в `journal.read` его судит журнал (`limit: null` → `bad_query`), в
  `flush` / `purge` / `record` это `bad_params`. Клиент не должен слать незаполненное поле.
- `journal.purge` с `removed: 0` не доказывает, что убирать было нечего: ноль приходит и на неизвестное имя, и
  когда журнал сам проглотил отказ хранилища (смотри лог процесса).
- `journal.flush` ждёт синхронно, до `timeout`, на потоке, исполняющем команду.
- Серия вызовов `journal.purge` / `journal.record` вытесняет из кольца аудита (100 записей) смены настроек;
  сами документы `kind="audit"` остаются в плоскости документов.
- Команда отвечает только за свой процесс; свод по процессам делает клиент.
