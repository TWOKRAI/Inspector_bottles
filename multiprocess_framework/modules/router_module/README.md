# router_module

Единая точка маршрутизации сообщений между процессами. Каждый процесс создаёт **один по дефолту**
`RouterManager` (наследует `ChannelRoutingManager`) и общается с внешним миром только через него.

---

## Архитектура и наследование

```
BaseManager + ObservableMixin
        │
        ▼
ChannelRoutingManager  ← базовый класс для менеджеров с каналами
        │
        ▼
RouterManager  (AsyncSender, channel+message dispatchers, IMessageChannel)
        │
        Специфичное для RouterManager:
        ├─ AsyncSender — сохранён для полного pipeline (middleware перед буферизацией)
        ├─ channel_dispatcher — для исходящих (из CRM._dispatcher)
        ├─ message_dispatcher — для входящих
        └─ _resolve_channels() — name-returning handler паттерн
```

**Что дал RouterManager от ChannelRoutingManager:**
- `_channel_registry` (thread-safe из CRM) вместо локального ChannelRegistry
- `_dispatcher` — встроенный dispatcher из CRM для channel-routing
- Интеграция через ObservableMixin (LoggerManager, ErrorManager)
- Единая иерархия `IMessageChannel(IChannel)`

**Что остаётся специфичным RouterManager:**
- AsyncSender — полный pipeline с middleware (применяется ПЕРЕД буферизацией)
- message_dispatcher — для входящих сообщений (отдельно от channel_dispatcher)
- _attach_logger() — инъекция логирования в каналы
- name-returning handler паттерн (handler возвращает str → имя канала)

---

## Роль в архитектуре

```
ИСХОДЯЩИЕ СООБЩЕНИЯ:
┌─────────────────────────────────────────────────────────────┐
│ RouterManager (наследует ChannelRoutingManager)             │
│                                                             │
│  send_async(msg, priority)  ──→ AsyncSender._queue        │
│                               (PriorityQueue)              │
│  send(msg)  ─────────────────┐                            │
│                              ▼                            │
│                 MiddlewarePipeline (send)                  │
│                      ↓                                     │
│         _resolve_channels(msg):                           │
│         1. msg["channel"] задан → O(1) lookup             │
│         2. channel_dispatcher → exact/pattern/broadcast   │
│                      ↓                                     │
│           IMessageChannel.send(msg)                        │
│           ├─ QueueChannel → queue.put()                   │
│           └─ кастомные: SocketChannel, DbChannel, ...    │
└─────────────────────────────────────────────────────────────┘

ВХОДЯЩИЕ СООБЩЕНИЯ:
┌─────────────────────────────────────────────────────────────┐
│ AsyncReceiver (фоновый поток)                              │
│    └─ receive()                                            │
│         └─ ChannelRegistry.poll_all() (из CRM)             │
│              ├─ MiddlewarePipeline (recv)                 │
│              └─ message_dispatcher ← fire-and-forget      │
│                   └─ callbacks ← зарегистрированы         │
│                      через add_message_callback           │
└─────────────────────────────────────────────────────────────┘
```

---

## Структура модуля

```
router_module/
├── interfaces.py            ← ЕДИНСТВЕННЫЙ публичный контракт
│                              (IRouterManager, IMessageChannel)
├── __init__.py              ← Публичный API
│
├── core/
│   ├── router_manager.py    ← RouterManager(ChannelRoutingManager)
│   ├── _sender.py           ← AsyncSender — PriorityQueue + фоновый поток
│   ├── _receiver.py         ← AsyncReceiver — фоновый поток приёма
│   └── _middleware.py       ← MiddlewarePipeline — fn(msg)->dict|None
│
├── channels/
│   ├── base_channel.py      ← MessageChannel(IMessageChannel) — базовый класс
│   └── queue_channel.py     ← QueueChannel — queue.Queue / mp.Queue
│
├── adapters/
│   └── router_adapter.py    ← RouterAdapter — тонкая обёртка для ProcessModule
│
└── tests/
    ├── test_router_manager.py
    └── test_channels.py
```

---

## Быстрый старт

```python
from multiprocessing import Queue
from router_module import RouterManager, QueueChannel

router = RouterManager("my_router")

ctrl_q = Queue()
router.register_channel(QueueChannel("control", ctrl_q))

router.register_route("set_fps", "control")
router.register_message_handler("ack", lambda msg: print("ACK:", msg["data"]))

router.initialize()
router.start_listening(poll_interval=0.01)

# Отправка (sync)
result = router.send({"channel": "control", "command": "ping"})

# Отправка (async, non-blocking)
router.send_async({"command": "set_fps", "data": {"fps": 30}}, priority="high")

router.shutdown()
```

---

## API: RouterManager

### Жизненный цикл

| Метод | Описание |
|---|---|
| `initialize()` | Запустить AsyncSender, инициализировать каналы из CRM. Возвращает `True`. |
| `shutdown()` | Остановить AsyncSender/AsyncReceiver, очистить каналы и dispatchers. |
| `cleanup()` | Alias для `shutdown()`. |

### Каналы (IMessageChannel из CRM)

| Метод | Описание |
|---|---|
| `register_channel(channel)` | Зарегистрировать канал; автоматически инжектирует логирование. |
| `unregister_channel(name)` | Удалить канал по имени. |
| `get_channel(name)` | Получить канал по имени или `None`. |
| `get_all_channels()` | Список всех каналов. |

### Отправка

| Метод | Описание |
|---|---|
| `send(msg)` | Синхронная отправка. Блокирует поток. Возвращает `{"status": ...}`. |
| `send_async(msg, priority)` | Non-blocking. Кладёт в PriorityQueue AsyncSender'а. |
| `request(msg, timeout=5.0)` | Request-response: отправить и ЖДАТЬ ответ по `correlation_id`. **Нельзя звать с приёмного потока** — контракт проверяется, нарушение бросает `RouterReentrantRequestError` (ADR-RTR-011). |
| `request_async(msg, on_response, timeout=5.0)` | То же без ожидания: ответ приходит колбэком, который исполняет ПРИЁМНЫЙ поток внутри `receive()`. Колбэк вызывается ровно один раз (ответ / таймаут / провал отправки). Единственный законный способ спросить что-то из обработчика сообщения. |
| `reply_to_request(msg, result, success)` | Ответить на билет, если он несёт `correlation_id` (иначе no-op). |

**Приоритеты `send_async`:** `"urgent"` → `"high"` → `"normal"` → `"low"`

**Кто такой «приёмный поток»:** тот, что сейчас внутри `receive()` этого роутера — в процессе это `message_processor` (`process_module/threads/system_threads.py`), и он же разбирает ответы. Блокирующий `request()` из него ждал бы сам себя: ответ разобрать некому. Второй случай без ответа — приёмного цикла ещё нет вовсе (вызов из `start()` плагина, до шага 7 `ProcessModule.initialize()`): тогда `request()` не ждёт полный таймаут, а через 0.5 с возвращает `{"error": "timeout", "reason": "no_receive_pump"}`, отправив при этом сообщение (деградация до fire-and-forget).

**Разрешение канала** (по порядку):
1. `msg["channel"]` задан → прямой O(1) lookup в `_channel_registry`
2. `channel_dispatcher.dispatch(msg)` → exact / pattern / broadcast (из CRM)

**Исход ответа `send` (Task 0.5, ADR-RTR-016).** `send(msg)` возвращает словарь со `status`; читать его обязан
вызывающий, которому важна доставка: `SocketChannel` отвечает `{"status": "error", "reason": ...}` («session not
connected», «session dead», «no clients connected», «all clients dead») без исключения. Исход толкует
`channel_routing_module.interfaces.outcome_of` (`accepted` / `refused` / `failed`), счёт потерь ведёт `count_outcome`.
Читают ответ `SocketBridgeAdapter` (ответ driver'у; счётчик `lost_responses` в `get_stats()`) и
`RecordForwardChannel` (живой хвост; `sent` / `dropped` / `send_failed`, `reason` фиксирован и не копирует текст
роутера). Форвардер шлёт синхронным `send` и блокирует поток эмиттера до ответа; под `_write_lock` и `_stats_lock`
на этом пути не логируют (самоблокировка через tap). Неблокирующая отправка — очередь на выход у сессии
`SocketChannel` (Task 2.4), не поток-писатель в форвардере.

### Маршруты (channel_dispatcher из CRM)

| Метод | Описание |
|---|---|
| `register_route(key, channel_name, strategy, ...)` | Привязать ключ команды/типа к каналу. `channel_name=None` → берётся из `msg["channel"]`. |
| `register_broadcast_route(key, channel_names)` | Fan-out в несколько каналов. |
| `register_channel_handler(key, handler)` | Произвольный routing-handler `fn(msg) -> str\|List[str]`. |

### Получение

| Метод | Описание |
|---|---|
| `receive(timeout, return_messages)` | Sync poll всех каналов. `timeout=0` → non-blocking. |
| `last_receive_had_input` | Были ли входящие пакеты в последнем внешнем `receive()` текущего потока. Учитывает и ответы, уже переданные ожидающим запросам. |
| `wait_for_input(timeout, *, channel_types)` | Ожидает готовности выбранных входов без чтения. Возвращает `True` при готовности, `False` по таймауту, `None` для перехода к периодическому опросу. |
| `start_listening(poll_interval)` | Запустить фоновый поток-приёмник (AsyncReceiver). |
| `stop_listening()` | Остановить поток-приёмник. |
| `add_message_callback(cb)` | Зарегистрировать `cb(msg)` для async receive. |
| `remove_message_callback(cb)` | Удалить callback. |

Системный поток сначала вызывает `receive(return_messages=False)`. Если пакетов не было, можно ждать готовности до 10 мс. Для этого все выбранные входы должны поддерживать ожидание. Доступ к внутреннему `_reader` очереди CPython изолирован в `QueueChannel`. Смешанные каналы и очереди без доступного дескриптора обслуживаются опросом. После сигнала готовности данные по-прежнему читает `receive()` через штатный метод очереди. Закрытие канала тоже может пробудить поток, поэтому после пустого пробуждения перед следующим ожиданием предусмотрена пауза.

### Перенос входящего в буфер: `pump_inbound()` (Task 1.8, ADR-RTR-014)

Обработчик, исполняемый внутри `receive()` и долго ждущий чего-то, что зависит от чтения этого же потока (PM ждёт
выхода ребёнка, пока ребёнок ждёт чтения хвоста своей очереди), зовёт `router.pump_inbound() -> int`. Метод только
переносит сообщения из pipe каналов текущего `receive` (его фильтр `input_channels_only` / `channel_types`) в
FIFO-буфер роутера: разбор, middleware и диспетчеризация остаются следующему `receive()`, порядок внутри канала
сохраняется, буфер отдаётся раньше pipe. Вне `receive()` (глубина 0, чужой поток) возвращает 0 и ничего не читает.
Потолок буфера — `POLL_DRAIN_CEILING` (4096) на канал, один WARNING за эпизод; не бросает.

### Обработчики входящих (message_dispatcher)

| Метод | Описание |
|---|---|
| `register_message_handler(key, handler, ...)` | Вызывается автоматически при `receive()` по ключу `command`/`type`. |
| `register_message_scenario(name)` | Создать chain-сценарий. |
| `add_handler_to_message_scenario(name, key, handler, stage)` | Добавить шаг. |

### Middleware

```python
# Обогатить исходящие меткой времени
router.add_send_middleware(lambda msg: {**msg, "_ts": time.time()})

# Отфильтровать входящие без авторизации
router.add_receive_middleware(lambda msg: msg if msg.get("auth") else None)

router.clear_middleware()
```

### Мониторинг

```python
stats = router.get_stats()
# Счётчики: sent_attempted, sent_ok, received, errors, ...
# Состояние: sender_alive, listener_alive, send_queue_size, channels_count

info = router.get_dispatcher_info()
# → channel_dispatcher / message_dispatcher: handlers, scenarios, counts
```

### Счётчики кадрового транспорта и кольца (Task 4.5c/4.5e)

`FrameShmMiddleware` считает объём кадрового пути под собственным замком (записывать могут поток-продюсер
и потоки executor'а, а `+=` по атрибуту не атомарен): `bytes_written` — байты массивов, записанные в слот
после **успешной** `write_frame`; `bytes_read` — байты, **скопированные** при чтении по ссылке;
`bytes_mapped` — байты, прочитанные как view (zero-copy, без копии); единая точка чтения — `_read_ref`.
Stale, torn и битая ссылка байт не дают. Байты удачной ссылки засчитываются, даже если сообщение потом
отброшено целиком (4.4c), поэтому `bytes_read + bytes_mapped` — верхняя оценка доставленного.

```python
router.get_shm_stats()
# → узкий снимок; новые ключи: shm_bytes_written, shm_bytes_read, shm_bytes_mapped,
#   frame_restore_failures (ссылки, не восстановленные из-за сбоя открытия / битой ссылки;
#   штатный stale не входит)

router.get_ring_info()
# → [{"key": ..., "name": <имя слота кольца>, "depth": <число ячеек round-robin>}, ...]
#   конкатенация FrameShmMiddleware.ring_info() всех кадровых middleware; без ring_info — пропуск
```

`key` не уникален между middleware'ами процесса — кольцо опознаётся парой `key` + `name`.
В телеметрию счётчики уходят как `processes.<P>.state.shm.{bytes_written,bytes_read,bytes_mapped,restore_failures}`
(сборщик — `process_module`), кольца — в ответ `introspect.router_stats` полем `rings`.
Что означают поля и где их предел — `process_module/README.md`, «Наблюдаемость пути кадра».

---

## Дверь отправителя под `overflow: every` и счётчики `door_drops` / `not_inspected_door` (Task 4.7d-3)

> Решение и формула приёмки — [ADR-174](../../DECISIONS.md). Контракт маркера — `middleware/not_inspected_marker.py` (лежит здесь, рядом с `SHM_*`-ключами, чтобы `router_module` не импортировал `process_module`).

`FrameShmMiddleware(overflow="latest"|"every")`, свойство `overflow` только для чтения; значение вне набора — `ValueError`. Если после копии
inline-срезов вход оказался перезаписан (`_inputs_still_valid` ложно), `strip_and_write` ставит `_shm_dropped`. Дальше развилка в
`strip_data_frame_on_send`: под `latest` — `None`, сообщение не уходит (как раньше); под `every` содержимое `msg["data"]` заменяется
маркером `reason="door"` на месте в общем `data`-dict (`target`, `type`, `channel` не трогаются) и сообщение уходит своим целям. Повторный
`send` fan-out видит уже маркер — второго рождения нет. Дроп по исчерпанию займа (`_last_loan_exhausted`) по-прежнему `None` в обоих режимах.

```python
router.get_shm_stats()
# → + door_drops (всегда): item'ов, у которых дверь впервые поставила _shm_dropped; на item, не на цель fan-out;
#   подмножество frame_stale_drops, не добавка к нему
# → + not_inspected_door (ТОЛЬКО если у какого-то middleware overflow == "every"): маркеров рождено; при fan-out на N целей
#   одно рождение = N доставок
```

Ключи входят в `get_stats()["router"]` (и в `introspect.router_stats`). В узкий набор телеметрии `state.shm`
(`heartbeat/telemetry.py`, закрытый список) они **не** добавлены — читать опросом, не из дерева.

---

## Каналы (IMessageChannel)

Все каналы наследуют `IMessageChannel(IChannel)` из `channel_routing_module`:

```python
class IMessageChannel(IChannel):
    @property
    def name(self) -> str: ...
    @property
    def channel_type(self) -> str: return "message"
    def write(self, data: Dict[str, Any]) -> Dict[str, Any]: ...  # → send(data)
    def send(self, message: dict) -> dict: ...
    def poll(self, timeout: float = 0.0) -> List[dict]: ...
    def start_listening(self, callback: Callable) -> None: ...
    def stop_listening(self) -> None: ...
    def close(self) -> None: ...
    def get_info(self) -> Dict[str, Any]: ...
```

### QueueChannel

```python
# С существующей очередью
ch = QueueChannel("ctrl", mp_queue)

# Создаёт внутренний queue.Queue
ch = QueueChannel("local")

# Методы
ch.send(msg, timeout=1.0)   # → {"status": "success"|"error", ...}
ch.poll(timeout=0.0)        # → List[dict]
ch.start_listening(callback)
ch.stop_listening()
ch.get_info()               # → {"name", "type", "queue_size", "listening"}
```

**Инъекция логирования:** `RouterManager.register_channel(ch)` автоматически подключает
log-колбэки роутера к каналу через `_attach_logger()`. Ошибки из очереди попадают в `LoggerManager`.

### Кастомный канал

```python
from router_module import MessageChannel

class DbChannel(MessageChannel):
    def __init__(self, name: str, connection):
        super().__init__()      # log callbacks будут инжектированы роутером
        self._name = name
        self._conn = connection

    @property
    def name(self) -> str:
        return self._name

    @property
    def channel_type(self) -> str:
        return "db"

    def send(self, message):
        try:
            self._conn.insert(message)
            return {"status": "success", "channel": self._name}
        except Exception as e:
            self._log_error(f"[DbChannel] insert failed: {e}")  # ← идёт в LoggerManager
            return {"status": "error", "reason": str(e)}

    def poll(self, timeout=0.0):
        return []   # push-канал, polling не нужен
```

---

## RouterAdapter (для ProcessModule)

`RouterAdapter` — тонкая обёртка над `RouterManager` с контекстом процесса.

```python
adapter = RouterAdapter(router_manager, process=self)
adapter.setup()

# Отправить в именованный канал
adapter.send_to_channel("process_2_worker_in", {"command": "ping", "data": {}})

# Получить входящие
for msg in adapter.receive():
    ...

# Callback-режим
adapter.add_callback(my_handler)
adapter.start_listening()
```

---

## Интеграция с LoggerManager и ErrorManager

`RouterManager` наследует `ChannelRoutingManager`, который наследует `ObservableMixin`.
Подключение через конструктор:

```python
from logger_module import LoggerManager
from error_module import ErrorManager

logger = LoggerManager()
errors = ErrorManager()

router = RouterManager(
    "my_router",
    config=None,
    observable_config={
        "logger": logger,
        "errors": errors,
    }
)
```

После этого все `_log_info / _log_warning / _log_error` внутри роутера и каналов идут
через `LoggerManager` (и затем через `ErrorManager` для ERROR/CRITICAL).

**Текущее состояние интеграции:**
- `LoggerManager` — подключается через `ObservableMixin` ✅
- `ErrorManager` — подключается через `ObservableMixin` (наследует от LoggerManager) ✅
- `StatsManager` — не реализован, планируется в будущем

---

## Ключевой паттерн RouterManager — name-returning handlers

`RouterManager` имеет **уникальный паттерн**, отличающий его от обычного использования CRM:

```
register_route("order", "queue_channel")
    ↓ регистрирует: lambda msg → "queue_channel" (строка!)
    ↓ НЕ: lambda msg → channel.write(msg)   ← это путь обычного CRM
    ↓ ПОЧЕМУ: router сначала применяет middleware, ПОТОМ резолвит канал
```

`_resolve_channels(message)` → вызывает handler → получает str → `_channel_registry.get(str)` → `IMessageChannel.send(msg)`

**Это необходимо потому, что:**
1. Middleware должно применяться ПЕРЕД резолюцией канала
2. Handler может трансформировать данные, но решение о канале остаётся независимым
3. AsyncSender буферизует ПОЛНЫЙ pipeline (middleware + resolve), а не просто данные

---

## AsyncSender — почему остался, а не заменён на AsyncSenderBuffer

`ChannelRoutingManager` предоставляет `AsyncSenderBuffer(IBufferStrategy)` для простой буферизации.
RouterManager **не использует** его, сохраняя собственный `AsyncSender`. Причина (ADR-015):

- `AsyncSenderBuffer.enqueue(channel_name, data)` работает с **уже resolved** каналом
- `AsyncSender` буферизует **ВЕСЬ pipeline**: `enqueue(msg) → middleware → resolve → send`
- Middleware-трансформации должны происходить **ДО** резолюции канала

Пример: если middleware добавляет `_ts`, то это должно произойти перед отправкой в канал,
не после. `AsyncSenderBuffer` не поддерживает этот usecase.

---

## Dict at Boundary

| Формат | Пример |
|---|---|
| `None` | `RouterManager()` — дефолтный конфиг |
| `dict` | `{"manager_name": "router", "channels": {...}}` |
| Объект с `build()` | `build()` возвращает `(manager_name: str, config: dict)` |

---

## Тесты

```bash
cd multiprocess_framework/refactored
pytest modules/router_module/tests/ -v
```

Покрытие (~37 тестов, ~797 строк):
- Жизненный цикл: `initialize()` / `shutdown()` / `cleanup()`
- Каналы: register / unregister / get / invalid object
- `send()`: explicit channel, registered route, no route → error
- `send_async()`: non-blocking, все приоритеты, доставка
- Broadcast: fan-out, results contain channel names
- `receive()`: Message objects, dict mode, source_channel tag
- `message_dispatcher`: handlers при receive
- Middleware: обогащение, drop → None
- Async listener + callback
- Thread safety
- `get_stats()` / `get_dispatcher_info()`
- Logger injection в каналы

---

## Контракт хаба: routing-таблица + address-aware канал (P0.2 transport-router-hub)

Подмодуль `router_module.routing` — **декларация** целевого контракта хаба (проводка
в рантайм — P1, здесь без смены поведения). Замысел: `send` выбирает **один** канал по
типу груза, имя канала склеивается с адресом получателя.

**Две ортогональные оси билета:** `address` = *куда* (иерархия `process[.worker]`),
`kind` = *что за груз* (канал). Имя канала = `f"{process}_{kind}"` — совпадает с
существующими очередями `{proc}_system` / `{proc}_data`.

```python
from multiprocess_framework.modules.router_module import (
    MESSAGE_TYPE_TO_CHANNEL, resolve_channel_kind, channel_name, resolve_routes,
)

resolve_channel_kind({"type": "command", "command": "worker.create"})  # → "system"
resolve_channel_kind({"type": "event", "command": "state.changed"})     # → "state"  ← см. ниже
channel_name("camera", "data")                                          # → "camera_data"
resolve_routes({"type": "data", "target": "display"})  # → [RouteDecision(process="display", kind="data", channel="display_data", subpath=[])]
```

**Нормализация `command`/`type` → kind (находка recon #1):** на живых билетах поле `type`
не всегда соответствует целевому каналу (диспатч исторически идёт по `command`). Резолвер
сперва проверяет префикс `command` (`state.*` → `state`-канал), затем таблицу по
`MessageType`. Поэтому **STATE — это channel-kind, выводимый из `command`, а не член enum
`MessageType`** (новый `kind` план запрещает). Неизвестный `type` без покрытия префиксом →
`UnknownMessageTypeError` (громкий отказ вместо тихого drop, требование P1.2).

| Что | Символ | Статус P0.2 |
|---|---|---|
| Таблица `MessageType → kind` | `MESSAGE_TYPE_TO_CHANNEL` | объявлена; проводка через `register_route` — P1 |
| Нормализатор kind | `resolve_channel_kind(msg)` | реализован (чистый), используется в `_resolve_channels` — P1 |
| Имя канала | `channel_name(process, kind)` | реализован |
| Резолвер маршрута (ядро `send` address-aware канала) | `resolve_route` / `resolve_routes` → `RouteDecision` | реализован (чистый); сам канал-подкласс — P1.1 |

Контракт address-aware канала (подкласс `MessageChannel`, **без нового Protocol**) и решения
по находкам recon #2/#3/#4/#6 — в docstring `routing/address_aware_channel.py`.

---

## Флаг `use_kind_channels` (Ф7 G.2)

Проводка kind-каналов (`{process}_{kind}`, см. выше) в `_resolve_channels` — **за флагом**,
выключена по умолчанию.

- **Дефолт OFF** — поведение бит-в-бит прежнее (характеризационные тесты доставки —
  gate перед включением, `plans/2026-07-06_constructor-master/plan.md` G.2).
- **Приоритет источников флага** (`RouterManager._resolve_use_kind_channels`,
  `router_manager.py:1124`): ctor-аргумент `use_kind_channels` **>** env
  `MULTIPROCESS_USE_KIND_CHANNELS` (если ЗАДАН — учитывается и явное `=0`) **>**
  конфиг `RouterManagerConfig.use_kind_channels` **>** `False`.

```python
router = RouterManager("proc", use_kind_channels=True)   # ctor — высший приоритет
# или через конфиг:
router = RouterManager("proc", config={"use_kind_channels": True})
# или через env (если ctor-аргумент не передан):
# MULTIPROCESS_USE_KIND_CHANNELS=1
```

**Семантика композиции с `register_route` (F5):** специфичный маршрут, зарегистрированный
через `register_route`/`register_channel_handler`, **всегда выигрывает** у generic
kind-канала — резолв kind идёт ТОЛЬКО после промаха `channel_dispatcher` (kind-путь
не переопределяет явные маршруты, только дополняет их для непокрытых ключей).

**Fallback при частичном fan-out (F4):** для multi-target сообщения kind-путь
применяется, только если разрезолвились **ВСЕ** получатели (`_resolve_kind_channels`,
`router_manager.py:1140`). Если хотя бы один получатель не резолвится в kind-канал
(нет канала, broadcast-адрес, невалидный адрес) — WARNING со списком нерезолвленных
целей и **полный fallback** в прежний путь (без kind-каналов): частичная доставка
недопустима, получатель не должен теряться молча.

---

## Roadmap / Что не хватает

| Задача | Приоритет | Этап |
|--------|-----------|------|
| `correlation_id` для request-response паттерна | Высокий | 5 |
| Config-driven channels (объявление через конфиг процесса) | Высокий | 3 |
| `StatsManager` — структурированная статистика | Средний | 6 |
| `SocketChannel` — TCP/UDP между процессами | Низкий | 7 |
| `DbChannel`, `TelegramChannel` примеры | Низкий | 8 |
