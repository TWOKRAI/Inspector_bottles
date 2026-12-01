# state_store_module — архитектурные решения (ADR)

---

## ADR-SS-001: IRouter Protocol для инкапсуляции router-зависимости

**Контекст:** StateProxy, StateStoreManager и DeltaDispatcher требуют router для отправки IPC-сообщений. При разработке в прототипе они импортировали RouterManager напрямую через утиный тип (`router: Any`). При переносе модуля во фреймворк импорт RouterManager создаёт круговую зависимость: state_store_module ← router_module ← process_module ← state_store_module (через ProcessManagerProcess).

**Решение:** Определить `IRouter` как Protocol с тремя методами: `register_message_handler`, `send_async`, `send`. Аннотации StateProxy и StateStoreManager меняют тип с `router: Any` на `router: IRouter | None`. RouterManager фреймворка (прототипа) уже реализует этот контракт без изменений благодаря утиной типизации.

```python
@runtime_checkable
class IRouter(Protocol):
    def register_message_handler(
        self, key: str, handler: Callable, expects_full_message: bool = True
    ) -> None: ...
    def send_async(self, message: dict, priority: str = "normal") -> None: ...
    def send(self, message: dict) -> dict | None: ...
```

**Последствия:**
- Модуль independent от конкретной реализации router-а (обратная совместимость)
- Protocol выполняет роль контракта для любых router-ов (в т.ч. mock-ов в тестах)
- InMemoryRouter для тестов тоже реализует IRouter явно

**Связанные решения:** ADR-SS-010 (InMemoryRouter)

---

## ADR-SS-002: Конфигурируемый server_target в StateProxy

**Контекст:** В прототипе StateProxy содержал модульную константу `_PROCESS_MANAGER = "ProcessManager"`, которая жёстко привязывала client-side прокси к определённому server-side процессу. Это нарушает принцип "фреймворк не знает о доменной архитектуре приложения". После переноса во фреймворк фреймворк не должен предполагать имена процессов.

**Решение:** Убрать модульную константу. Добавить параметр `server_target` в конструктор StateProxy:

```python
def __init__(
    self,
    process_name: str,
    router: IRouter | None = None,
    server_target: str = "ProcessManager",  # default для совместимости
) -> None:
    self._server_target = server_target
    # ...
```

Все пять методов, которые формируют IPC-сообщения (set, merge, get, get_subtree, subscribe), теперь используют `self._server_target` как адрес `"targets"` в сообщении.

**Последствия:**
- Прикладной код явно указывает, к какому server-side процессу обращаться
- Ясность намерений: читатель понимает, на кого идёт запрос
- **Обратная совместимость:** default="ProcessManager" оставлен для гладкой миграции
- **TODO Фаза 4:** убрать default, сделать server_target обязательным параметром

**Примеры обновления в прототипе:**
- `backend/processes/camera/process.py:65` — передать явно
- Интеграционные тесты — добавить явное указание

**Связанные решения:** ADR-SS-001 (server_target адресует через router)

---

## ADR-SS-003: migration_fn и migration_check_fn как параметры RecipeEngine

**Контекст:** RecipeEngine в прототипе импортировал функции миграции из `state_store/recipes/migrations/v1_to_v2.py` (доменная зависимость). При переносе во фреймворк фреймворк не должен знать о доменных правилах миграции рецептов.

**Решение:** RecipeEngine принимает миграции как callback-параметры:

```python
def __init__(
    self,
    store: IStateStore,
    data_path: Path | str,
    migration_fn: Callable[[dict], dict] | None = None,
    migration_check_fn: Callable[[dict], bool] | None = None,
) -> None:
    self._migration_fn = migration_fn
    self._migration_check_fn = migration_check_fn
    # ...

def load(self, name: str) -> dict:
    # ...
    if self._migration_check_fn and self._migration_check_fn(data):
        data = self._migration_fn(data)
    return data
```

В прототипе при создании RecipeEngine (в `recipe_adapter.py`) передаются функции из `recipes/migrations/v1_to_v2.py`:

```python
recipe = RecipeEngine(
    store=store,
    data_path=recipes_dir,
    migration_fn=migrate_recipe_data,
    migration_check_fn=needs_migration,
)
```

**Структура в фреймворке:**
- `state_store_module/recipes/migrations/` создан как место для generic миграций (если появятся)
- Доменные миграции остаются в прототипе: `multiprocess_prototype/state_store/recipes/migrations/v1_to_v2.py`

**Последствия:**
- RecipeEngine generic и переиспользуемый
- Доменная логика полностью в ответственности приложения
- Простое тестирование: миграции передаются в тесте как нужно

**Связанные решения:** ADR-SS-009 (RecipeEngine как компонент фреймворка, но без доменных зависимостей)

---

## ADR-SS-004: Публичные хелперы match_pattern и split_pattern

**Контекст:** HealthMonitor, middleware (throttle, validation, logging) требуют работать с glob-паттернами. Они импортировали приватные функции `_match_pattern` и `_split_pattern` из `core/subscription_manager.py` (двойное подчёркивание = приватная API).

**Решение:** Оставить реализацию в `core/subscription_manager.py` с приватными именами (`_match_pattern`, `_split_pattern`). Дополнительно экспортировать публичные алиасы через `core/__init__.py`:

```python
# core/__init__.py
from .subscription_manager import _match_pattern as match_pattern
from .subscription_manager import _split_pattern as split_pattern
```

Обновить импорты в модулях:
```python
# В health/monitor.py, middleware/*.py
from ...core import match_pattern, split_pattern  # не из subscription_manager
```

**Последствия:**
- Публичная API для работы с паттернами (использование не в скрытых местах)
- Реализация остаётся приватной (может меняться внутри)
- Читаемость кода повышается: явное экспортирование через `__init__.py`

**Связанные решения:** ADR-SS-001 (инкапсуляция через Protocol, здесь инкапсуляция через `__init__.py`)

---

## ADR-SS-005: GuiStateProxy с ленивым импортом PySide6

**Контекст:** GuiStateProxy — вариант StateProxy для GUI-процессов. PySide6 — опциональная зависимость фреймворка (есть только в frontend_module и том, кто её использует).

**Решение:** GuiStateProxy импортирует PySide6 только внутри методов, а не на верхнем уровне. На верхнем уровне — только `TYPE_CHECKING` импорт:

```python
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtCore import QObject, Signal

class GuiStateProxy(StateProxy):
    def emit_signal(self, signal_name: str, *args):
        from PySide6.QtCore import QObject, Signal  # ленивый импорт
        # ...
```

**Последствия:**
- GuiStateProxy можно импортировать из модуля на non-GUI машинах (без PySide6)
- Фактический импорт PySide6 происходит только если вызвать методы GuiStateProxy
- Сохраняется self-contained архитектура (state_store_module не требует frontend_module)

**Связанные решения:** ADR-SS-001 (модуль не зависит от конкретных интеграций)

---

## ADR-SS-006: Авто-регистрация handler-а state.changed в ProcessModule

**Контекст:** В Фазе 2.1 каждый рабочий процесс явно регистрирует handler для входящих дельт:

```python
router.register_message_handler("state.changed", proxy.on_state_changed)
```

Это требует от разработчика помнить о регистрации и добавлять строку в каждый процесс.

**Решение:**
- `ProcessModule.__init__` принимает `state_proxy: IStateProxy | None = None`
- Метод `_init_state_proxy()` вызывается в конце `initialize()` (после `_lifecycle.initialize()`)
- Если `state_proxy` задан и `router_manager` доступен — handler регистрируется автоматически
- Разработчик создаёт proxy в `_init_application_threads()` и назначает `self.state_proxy = proxy`

```python
# В конкретном процессе:
def _init_application_threads(self):
    self._state_proxy = StateProxy("name", router=self.router_manager, ...)
    self.state_proxy = self._state_proxy  # авто-регистрация в _init_state_proxy()
```

**Статус:** Реализовано (2026-05-08, T1.2).
Мигрированы все процессы прототипа: robot, camera, renderer, gui, database, processor.

**Последствия:** Упрощение интеграции для разработчика, прозрачность управления подписками. Новые процессы не могут «забыть» зарегистрировать handler.

---

## ADR-SS-007: exclude_self логика в DeltaDispatcher.match()

**Контекст:** Если process-A изменил значение в состоянии, он может не хотеть получать собственное изменение (exclude_self=True). Серверная логика должна это учитывать.

**Решение:** DeltaDispatcher.match() при построении списка подписчиков для отправки дельты проверяет:
- Подписка паттерна подходит пути (glob-match)
- Если `subscription.exclude_sources` содержит `delta.source` — пропустить эту подписку
- `delta.source` заполняется client-ом при set/merge операции (process_name)

```python
def match(self, delta: Delta) -> list[Subscription]:
    matched = []
    for sub in self._subscriptions:
        if match_pattern(sub.pattern, delta.path):
            # Проверить exclude_sources
            if delta.source not in sub.exclude_sources:
                matched.append(sub)
    return matched
```

**Последствия:** Правильное фильтрование на server-side, редакция не получает собственные дельты если просил.

**Не требуется изменений:** Логика уже реализована в Фазе 2.1 (ADR подтверждает существующий подход).

---

## ADR-SS-008: Адресная доставка (targets) vs broadcast

**Контекст:** DeltaDispatcher рассылает дельты подписчикам. Два подхода:
1. **Broadcast:** отправить всем процессам, пусть сами фильтруют
2. **Адресная доставка:** на сервере определить, кто должен получить, отправить только им

**Решение:** Использовать адресную доставку через поле `targets` в IPC-сообщении:

```python
def dispatch(self, delta: Delta) -> None:
    matched_subs = self.match(delta)  # фильтруем на сервере
    targets = [sub.subscriber for sub in matched_subs]

    if targets:
        message = {
            "command": "state.changed",
            "data": {"deltas": [delta.to_dict()]},
            "targets": targets,  # адресная доставка
        }
        self._router.send_async(message, priority="normal")
```

RouterManager получает это и роутит точечно (не broadcast).

**Последствия:**
- Меньше трафика (не отправляем лишние сообщения)
- Меньше CPU на фильтруемые дельты на client-ах
- Более предсказуемая доставка

**Не требуется изменений:** Логика уже реализована в Фазе 2.1.

---

## ADR-SS-009: ABC для собственных публичных классов, Protocol для внешних зависимостей

**Контекст:** При разработке фреймворка контрактов должно быть два типа:
1. **Внешние зависимости** (типа RouterManager) — Protocol + @runtime_checkable (утиная типизация, любой кто реализует методы)
2. **Собственные публичные классы** (типа TreeStore) — ABC с @abstractmethod (явный контракт, mock-friendly)

Эталон `process_manager_module` использует оба подхода: `IRouter` (Protocol) + `ISystemLauncher`, `IProcessManagerProcess`, `IProcessRegistry` (ABC).

**Решение:** В `interfaces.py` state_store_module:

**Внешние зависимости — Protocol:**
```python
@runtime_checkable
class IRouter(Protocol):  # утиная типизация
    def register_message_handler(...): ...
    def send_async(...): ...
    def send(...): ...
```

**Собственные классы — ABC:**
```python
class IStateStore(ABC):
    @abstractmethod
    def get(self, path: str, ...) -> Any: ...
    @abstractmethod
    def set(self, path: str, value: Any, ...) -> Delta | None: ...
    # ...

class IStateProxy(ABC):
    @abstractmethod
    def get(self, path: str, ...) -> Any: ...
    @abstractmethod
    def subscribe(self, pattern: str, ...) -> str: ...
    # ...

class IStateStoreManager(ABC):
    @abstractmethod
    def initialize(self) -> bool: ...
    @abstractmethod
    def register_message_handlers(self, router: IRouter) -> None: ...
    # ...
```

Реализации наследуют контракты:
```python
class TreeStore(IStateStore):
    def get(self, path: str, default=None) -> Any:
        # реализация
        pass
    # ...

class StateProxy(IStateProxy):
    def get(self, path: str, default=None) -> Any:
        # реализация
        pass
    # ...

class GuiStateProxy(StateProxy):  # наследует IStateProxy через StateProxy
    # ...

class StateStoreManager(IStateStoreManager):
    def initialize(self) -> bool:
        # реализация
        pass
    # ...
```

**Последствия:**
- Mock-friendly тесты: можно создать MockStateStore(IStateStore) для тестирования DeltaDispatcher
- Явный публичный API: контрактом задаётся, что гарантирует модуль
- Единообразие с другими модулями фреймворка
- Статическая проверка типов работает корректно
- Обратная совместимость: добавление наследования не меняет реализацию методов

---

## ADR-SS-010: testing/ подпакет — InMemoryRouter для прикладных тестов

**Контекст:** В прототипе `MockBus` (~50 строк) определён внутри `tests/integration/test_state_store_integration.py`. Любой прикладной код, использующий StateProxy в unit-тестах, вынужден либо копировать MockBus, либо использовать интеграционный тест.

**Решение:** Вынести mock-реализацию в публичный API модуля как `InMemoryRouter` (реализует `IRouter` Protocol):

```
state_store_module/testing/
├── __init__.py
├── in_memory_router.py  # InMemoryRouter (реализует IRouter)
└── README.md            # примеры использования
```

InMemoryRouter в `__init__.py`:
```python
from .testing import InMemoryRouter
__all__ = [..., "InMemoryRouter"]
```

Пример использования в unit-тесте:
```python
from multiprocess_framework.modules.state_store_module import (
    InMemoryRouter,
    StateStoreManager,
    StateProxy,
    TreeStore,
)

def test_proxy_set_get():
    router = InMemoryRouter()
    store = TreeStore()
    manager = StateStoreManager(
        process_name="ProcessManager",
        store=store,
        router=router,
    )
    manager.initialize()

    proxy = StateProxy(
        process_name="camera_0",
        router=router,
        server_target="ProcessManager",
    )
    router.register_message_handler("state.changed", proxy.on_state_changed)

    proxy.set("cameras.0.fps", 30)
    assert proxy.get("cameras.0.fps") == 30
```

**Прецедент:** `unittest.mock`, `pytest`, `django.test` — все фреймворки предоставляют testing-helpers как часть публичного API.

**Последствия:**
- DRY: нет копирования MockBus в каждый тест
- Ясность: разработчик сразу видит, как писать тесты
- Собственность: testing helpers в одном месте, легко обновлять
- Интеграция: InMemoryRouter встроен в фреймворк, не требует доп. зависимостей

**Связанные решения:** ADR-SS-001 (InMemoryRouter реализует IRouter Protocol)

---

## ADR-SS-011: PersistenceManager — конфигурируемые file_mapping и предикаты

**Дата:** 2026-05-07
**Контекст:** Изначально `PersistenceManager` содержал зашитую константу `_PREFIX_TO_FILE` с доменными ветвями (`cameras`/`renderer`/`robot`/`database`/`system`) и доменные предикаты (`_is_state_only` для `*.state.*`, `_is_system` для `system.*`). Это противоречило ADR-SS-003 (фреймворк не знает о доменных схемах) — `RecipeEngine` исправили callbacks-ами, а `PersistenceManager` остался зашитым.

**Решение:** Вынести три параметра в конструктор:

```python
PersistenceManager(
    store: TreeStore,
    data_dir: Path,
    debounce_seconds: float = 2.0,
    file_mapping: dict[str, str] | None = None,
    skip_predicate: Callable[[str], bool] | None = None,
    immediate_predicate: Callable[[str], bool] | None = None,
)
```

- `file_mapping`: маппинг `{prefix: filename}`. По умолчанию пустой → менеджер не сохраняет ничего.
- `skip_predicate`: какие пути пропускать (например, `*.state.*`). По умолчанию — ничего не пропускать.
- `immediate_predicate`: какие пути требуют save без debounce (например, `system.*`). По умолчанию — все пути идут через debounce.

Старые модульные функции `_resolve_file`, `_is_state_only`, `_is_system`, `_file_to_prefix`, словарь `_PREFIX_TO_FILE` удалены. Тесты модуля передают конкретный маппинг через фикстуру (фактически демонстрируя пример прикладной конфигурации).

**Последствия:**
- Фреймворк больше не знает доменных ветвей.
- Прикладной код несёт прямую ответственность за маппинг (что и должно быть).
- Защита от случайного срабатывания: без `file_mapping` менеджер полностью no-op.
- Это **breaking change** для прикладного кода: если приложение раньше полагалось на дефолтный маппинг, теперь нужно передавать его явно. На момент рефакторинга активный прототип `PersistenceManager` напрямую не подключал — миграция не требуется.

**Связанные решения:** ADR-SS-003 (RecipeEngine миграции), ADR-SS-009 (доменно-нейтральные публичные классы).

---

## ADR-SS-012: StateProxy — фильтрация callbacks по pattern на клиенте

**Дата:** 2026-05-07
**Контекст:** Сервер группирует дельты по `subscriber` через `DeltaDispatcher.dispatch()` и шлёт каждому подписчику ОДНО IPC-сообщение `state.changed` со списком всех дельт, попавших в его подписки. Если процесс держит несколько подписок (`cameras.0.*` и `renderer.*`), пакет содержит дельты обеих веток.

В прежней реализации `StateProxy._invoke_callbacks` вызывал каждый зарегистрированный callback **со всеми дельтами пакета**, не сопоставляя их с pattern конкретной подписки. Это создавало неявный контракт «callback должен сам разбираться, что его, а что чужое» — нигде не задокументированный и провоцирующий ошибки.

**Решение:** Хранить на клиенте маппинг `sub_id → pattern` (`StateProxy._sub_patterns`) и в `_invoke_callbacks` для каждого callback оставлять только дельты, чьи `delta.path` матчат `pattern` его подписки. Используется тот же `match_pattern`/`split_pattern`, что и на сервере — поведение клиента и сервера согласовано.

```python
def _invoke_callbacks(self, deltas: list[Delta]) -> None:
    for sub_id, cbs in list(self._callbacks.items()):
        pattern = self._sub_patterns.get(sub_id)
        if pattern is None:
            matched = deltas        # legacy / locally-only — без фильтрации
        else:
            matched = self._filter_deltas_by_pattern(deltas, pattern)
            if not matched:
                continue
        for cb in cbs:
            cb(matched)
```

Альтернатива (расширение проводного формата `state.changed` полем `sub_ids` per-delta) отвергнута: текущий подход не меняет IPC-формат, не требует миграции существующих клиентов и сохраняет дедупликацию по subscriber на сервере.

**Последствия:**
- Каждый callback видит только дельты, которые он реально просил → понятный, явный контракт.
- Внешний API `subscribe()/unsubscribe()` не изменился.
- IPC-формат `state.changed` не изменился.
- Накладные расходы: один проход matching на клиенте на пакет (для типичных 1-3 подписок и нескольких дельт — пренебрежимо).
- Legacy-режим: callback, добавленный напрямую в `_callbacks` без `subscribe()` (например, в тестах), получает дельты без фильтрации (pattern не сохранён).

**Связанные решения:** ADR-SS-007 (exclude_self), ADR-SS-008 (адресная доставка).

---

## ADR-SS-013: SubscriptionManager — публичные snapshot-методы для shutdown / DevTools

**Дата:** 2026-05-07
**Контекст:** `StateStoreManager.shutdown()` собирал имена подписчиков через прямой доступ `self._subs._lock` / `self._subs._by_subscriber.keys()`, а `StateInspector.subscriptions()` читал `self._sub_manager._subscriptions` — оба клиента лезли к приватным атрибутам менеджера. Это нарушало инкапсуляцию: рефактор внутреннего хранения сразу сломал бы обоих клиентов.

**Решение:** Добавить два публичных потокобезопасных метода в `SubscriptionManager`:

```python
def subscribers(self) -> list[str]: ...
def all_subscriptions(self) -> list[Subscription]: ...
```

`subscribers()` возвращает имена процессов, у которых есть хотя бы одна подписка. `all_subscriptions()` отдаёт снимок всех `Subscription` (frozen dataclass — безопасно отдавать наружу). Обе операции выполняются под `self._lock` и возвращают независимые списки.

`StateStoreManager.shutdown()` и `StateInspector.subscriptions()` переписаны на эти методы — приватных обращений к менеджеру в модуле больше нет.

**Последствия:**
- Внутреннее хранение (`_subscriptions: dict[str, Subscription]`, `_by_subscriber: dict[str, set[str]]`) можно менять без правок клиентов.
- DevTools и shutdown — публичные сценарии, явно отражённые в API.
- Snapshot — копия, поэтому даже модификация результата извне не влияет на состояние менеджера.

**Связанные решения:** ADR-SS-009 (ABC и публичные классы — следствие того же принципа инкапсуляции).

---

## ADR-SS-014: Монотонная revision дерева — отдельный счётчик, НЕ переиспользование fencing-epoch

**Дата:** 2026-07-11
**Контекст:** Задача Ф4.9 (etcd-паттерн: revision + watch-from-revision + resync) требует монотонного счётчика мутаций дерева. Ревью 2026-07-11 предложило переиспользовать epoch-счётчик fencing-механизма (`message_module/fencing/`, ADR-MSG-009) вместо нового третьего счётчика — там прямо зарезервирована формулировка «epoch остаётся в штампе для диагностики/Ф4.9».

**Анализ семантики — почему резерв ADR-MSG-009 НЕ подходит:**

| | `epoch` (ADR-MSG-009/ADR-PMM-010) | `revision` (Ф4.9, здесь) |
|---|---|---|
| Что считает | Поколение топологии процесса (incarnation-adjacent) | Мутация дерева состояния |
| Когда растёт | Редко: switch/restart процесса с пересозданием очередей | Часто: КАЖДЫЙ `set`/`merge`-лист/`delete`/`restore` |
| Область | **Per-sender** (в PSR, свой у каждого процесса) | **Per-tree** (один глобальный счётчик StateStoreManager) |
| Назначение | Fencing: отличить старый (заменённый) инстанс отправителя от текущего | Consistency: подписчик обнаруживает пропущенное `state.changed` |
| Уже известная проблема | ADR-PMM-014: epoch-критерий **ложно дропал** легитимные сообщения ТЕКУЩИХ процессов в переходном окне (поэтому fencing переехал на per-sender `incarnation`, epoch остался только диагностикой) | — |

Три структурных несовпадения делают переиспользование technically некорректным, а не просто «не по вкусу»:
1. **Разная область.** `epoch` живёт в PSR **на процесс**-отправитель; у дерева состояния нет «своего» отправителя — мутации приходят от N разных процессов. Чтобы получить единый монотонный ряд для дерева, пришлось бы либо агрегировать epoch-и всех отправителей (не монотонно и не detectable как gap), либо завести отдельный tree-level epoch — что и есть новый счётчик под другим именем.
2. **Разная частота.** `epoch` — редкое, дискретное событие (topology switch). `revision` должна расти на **каждую** мутацию (десятки-сотни в секунду в живой системе). Наложение этих кадансов на один счётчик либо испортит грубую семантику fencing (epoch начнёт «шуметь» на каждый `set`), либо не даст нужной гранулярности revision (пропущенные дельты между двумя switch неотличимы).
3. **Уже задокументированная ненадёжность для СВОЕЙ задачи.** ADR-PMM-014 прямо показал, что даже для fencing epoch как единственный критерий давал ложные срабатывания (заменён per-sender incarnation). Строить НА НЕМ ещё и data-consistency механизм означало бы наследовать эту нестабильность в совершенно другой контур.

**Решение:** Завести отдельный монотонный счётчик `TreeStore._revision: int`, инкремент на каждую успешную мутацию (`set`/`delete`/`restore` — по разу; `merge` — по разу на изменившийся лист, т.к. внутри реализован через `set()`). Идемпотентные операции (значение не изменилось) revision не трогают.

```python
class TreeStore(IStateStore):
    def __init__(self, ...):
        self._revision = 0

    @property
    def revision(self) -> int:
        return self._revision

    def _next_revision(self) -> int:
        self._revision += 1
        return self._revision
```

`Delta.revision: int = 0` (default — обратная совместимость: код, создающий `Delta` напрямую, не обязан её задавать). `IStateStore.revision` — новый абстрактный property в контракте (аддитивно, единственный имплементатор — `TreeStore`).

**Последствия:**
- Никакой связи с fencing/`message_module` — модули остаются независимыми (state_store_module и так не импортирует message_module).
- `epoch` продолжает служить ТОЛЬКО диагностике/fencing (как и было решено в ADR-MSG-009/ADR-PMM-014), без нагрузки чужой задачи.
- Обратная совместимость: `Delta.to_dict()/from_dict()` — аддитивное поле, `from_dict` читает `d.get("revision", 0)` (fail-open для дельт от старых отправителей).

**Отвергнуто:** переиспользование `_fence.epoch` из `message_module/fencing/token.py` как источника revision — по причинам выше (разная область/частота/уже известная ненадёжность для собственной задачи).

**Связанные решения:** [ADR-MSG-009](../message_module/DECISIONS.md#adr-msg-009-fencing-token--штамп-конверта--дроп-билета-устаревшего-инстанса-fencing--ф42), [ADR-PMM-014](../process_manager_module/DECISIONS.md) — где epoch зарезервирован (и почему резерв не годится), ADR-SS-015 (watch-from-revision resync).

---

## ADR-SS-015: watch-from-revision + resync — envelope-level gap-detection через существующий канал `state.get_subtree`

**Дата:** 2026-07-11
**Контекст:** Ф4.9b требует, чтобы подписчик (`StateProxy`), обнаруживший разрыв revision (пропущенное `state.changed`), сам восстановил консистентность кэша. Два вопроса дизайна: (1) как детектить разрыв, (2) каким каналом запрашивать resync.

**Решение — детект разрыва на уровне конверта, не отдельных дельт:**

`DeltaDispatcher._send_state_changed` проставляет `data.revision = max(d.revision for d in deltas)` — это revision **конверта** (единицы доставки `state.changed`), не отдельной Delta. `StateProxy._check_and_handle_revision_gap` сравнивает revision НОВОГО конверта с `_last_revision + 1`:

```python
if envelope_revision == expected:
    self._last_revision = envelope_revision  # норма
else:
    self._resync(patterns)                   # разрыв → resync
```

Сравнение именно конвертов (а не первой/последней Delta внутри пакета) осознанно: конверт — атомарная единица доставки IPC, и именно ЕЁ потерю (или потерю предыдущей) нужно обнаруживать. Гонять состояние по отдельным Delta.revision внутри пакета не даёт дополнительной точности (пакет либо доставлен целиком, либо не доставлен вовсе — `send_async` не режет сообщение на части), но усложняет код.

**Решение — resync переиспользует существующий канал `state.get_subtree`, НЕ заводит новую IPC-команду:**

`handle_state_get_subtree` расширен аддитивно: помимо `data.path` (литеральный путь, старое поведение) принимает `data.paths` (список glob-паттернов — тот же формат, что в `state.subscribe`). При наличии `paths` сервер строит объединённый снимок через уже существующий `TreeStore.snapshot(paths=...)` вместо `TreeStore.get_subtree(path)`. Ответ везде получает поле `revision` (текущая revision дерева на момент ответа).

```python
def handle_state_get_subtree(self, msg: dict) -> dict:
    data = self._extract_data(msg)
    paths = data.get("paths")
    if paths:
        value = self._store.snapshot(paths=list(paths))
    else:
        value = self._store.get_subtree(data.get("path", ""))
    return {"status": "ok", "value": value, "revision": self._store.revision, ...}
```

`StateProxy._resync(patterns)` шлёт `state.get_subtree` с `data.paths = список активных подписок этого proxy` (из `self._sub_patterns`, накопленного `subscribe()`/`ensure_subscription()`, 5.9), получает снимок + revision, полностью замещает в кэше все пути, попадающие под `patterns` (включая исчезновение путей, удалённых на сервере), и обновляет `_last_revision`.

**Почему НЕ новая команда `state.resync`:** `register_message_handlers`/`register_commands` регистрируют фиксированный набор из 7 команд — оба существующих теста (`test_initialize_with_router`, `test_register_message_handlers`) жёстко проверяют `len(...) == 7`. Задача прямо требует «зелёный стьют без правок ожиданий» и «механизм запроса — по существующим каналам». Расширение `state.get_subtree` — семантически корректно (resync и get_subtree — оба «дай мне текущее состояние поддерева(ьев)», различие только в one-path vs many-glob-patterns) и не меняет число зарегистрированных команд.

**Известное ограничение — ложные resync под конкурентными несвязанными записями:** `revision` — счётчик **дерева**, не per-pattern. Если подписчик наблюдает `cameras.0.**`, а параллельно кто-то пишет в `renderer.*`, revision дерева всё равно растёт — следующий конверт подписчику придёт с revision, которая не равна `_last_revision + 1` (промежуточные revision «съедены» неотносящимися к его подписке мутациями), хотя реальной потери сообщения не было. Это вызовет resync, которого можно было избежать.

Осознанно принято: resync — идемпотентная, дешёвая операция (переиспользует уже существующий `TreeStore.snapshot`), ложное срабатывание стоит одного лишнего round-trip, но НЕ ломает корректность (кэш всё равно сойдётся с сервером). Точная per-pattern семантика (без ложных срабатываний) потребовала бы либо per-subscriber sequence-номеров на сервере (доп. состояние в `DeltaDispatcher`, привязка к subscriber, а не к revision дерева), либо compaction-протокола как в etcd (revision watermarks). Оставлено кандидатом на будущее при подтверждённой проблеме в проде (в духе ADR-SS-011 — не усложнять раньше времени).

**Что было отвергнуто:**
- **Per-delta gap-detection** (сравнивать `deltas[0].revision`/`deltas[-1].revision` вместо `envelope_revision`) — сложнее, не даёт точности (см. выше), и текущая реализация IPC-конверта уже атомарна на уровне сообщения.
- **Отдельная IPC-команда `state.resync`** — ломает пин `len(registered_handlers) == 7` в существующих тестах без необходимости; `state.get_subtree` с `paths` покрывает тот же сценарий.
- **Per-subscriber sequence-номера** (точный gap-detection без ложных срабатываний) — избыточная сложность для MVP; резерв на будущее, если ложные resync окажутся заметны в проде.

**Последствия:**
- `GuiStateProxy.on_state_changed` переиспользует тот же `_check_and_handle_revision_gap`/`_resync` (унаследовано из `StateProxy`) — GUI-путь получает watch-from-revision «бесплатно», без дублирования логики.
- Обратная совместимость: пакеты без `data.revision` (старые отправители/тесты, использующие `{"data": {"deltas": [...]}}` без revision) — fail-open, gap-проверка пропускается целиком, поведение идентично до-Ф4.9.
- Задача **4.10** (driver watch-from-revision — конец-в-конец проверка в `backend_ctl`) осознанно НЕ входит в объём Ф4.9 — ядро (сервер + `StateProxy`) реализовано и покрыто тестами (`tests/test_watch_from_revision.py`), driver-обвязка — отдельная задача.

**Связанные решения:** ADR-SS-014 (revision-счётчик), ADR-SS-002 (`server_target`), ADR-SS-012 (per-pattern фильтрация — та же карта `_sub_patterns` переиспользована для сборки `patterns` в `_resync`).

**Пересмотр 2026-07-11 (Fable-ревью, находки HIGH-1/HIGH-2/MED-3/MED-4):** модель непрерывности «envelope == last+1» опровергнута собственным диспетчером — `merge()` инкрементирует revision на каждый лист и шлёт диапазон одним конвертом; глобальный счётчик + фильтрованная доставка (узкие подписки, `exclude_self`) делают невидимые ревизии нормой, а не аномалией. Новая модель: (1) конверт несёт `first_revision`+`revision` — непрерывность проверяется по диапазону пакета; (2) **инвариант: дельты доставленного пакета ВСЕГДА применяются к кэшу и доходят до callbacks/delta_sink** — resync только подстраховка, никогда не замена; (3) stale-пакет (`envelope <= last`, в полёте во время предыдущего resync) — игнор без resync; (4) неудачный resync — fail-open (пакет уже применён, `_last_revision` двигается по конверту). Прежний тезис «ложные resync безопасны» уточнён: безопасны только при выполнении инварианта (2) — до пересмотра gap глотал callbacks пакета.

**Пересмотрено 2026-11-21: вариант (в) — классификация исходов (R3c; решение CTO, ревью 2026-11-20).** Протокол, `state.changed`, кэш и ресинк НЕ менялись. Проблема: узкая подписка при чужих записях видела «разрыв» ~4 раза/с без потери данных (стенд 20.11: 106–111 WARNING за 25 с; DEBUG-счёт — 88 ресинков, 0 неудач), и шум принимали за потерю пакетов. Что изменилось в `StateProxy`:

1. Строка обнаружения «разрыв revision … запускаю resync» — DEBUG (отложенный `lambda:`), а не WARNING.
2. Публичные счётчики (property, только чтение) и метрики `state_proxy.gap_detected/clean/diverged/unclassified`: `gap_detected_count` — каждое обнаружение; остальные три считают ИСХОДЫ ресинков, начатых разрывом. `clean` — ответ `ok`, снимок применён и ни один путь, который снимок вправе писать, не изменился (добавлен / стёрт как устаревший / значение отличается; защищённые пути окна не считаются; NaN равен NaN, `__eq__`, вернувший не-bool или бросивший исключение, и NaN внутри контейнера — «отличается»). `diverged` — снимок изменил кэш. `unclassified` — применённого снимка нет: `status != ok`, таймаут, провал отправки, `request_async` бросил, `overflow`, `value` не dict, `shutdown` посреди полёта. Разрыв без старта ресинка (нет роутера / пустые patterns) — только `detected`; прямой `_resync` не от разрыва (`RemoteStateProxy.on_reconnected`) счётчики не трогает. Происхождение передаётся числом (`_resync(patterns, *, from_gaps=0)`; `_resync_again_pending` остался bool, а число совмещённых разрывов лежит рядом в `_resync_again_gaps` — так задумано: прямой `_resync` с `from_gaps=0`, совместившийся с идущим, обязан запускать догоняющий заход, а счётчик 0 его бы не запустил; при неудаче первого ответа и при `shutdown` догоняющего захода нет, и совмещённые разрывы закрываются как `unclassified` сразу): разрыв, совместившийся с идущим ресинком, классифицируется один раз — исходом догоняющего ресинка, разрыв-инициатор — исходом первого ответа.
3. WARNING остаётся только для `diverged`, троттлинг — не чаще одного раза в `_GAP_WARN_INTERVAL_S = 30.0` на экземпляр; в строке число накопленных с прошлой строки, число путей последнего снимка и до 5 имён (значения не печатаются). Финальный уровень этого WARNING — решение CTO/владельца после стендового замера.

**Ограничение варианта (в), проверено пробами ревьюера на настоящих `StateStoreManager`+`StateProxy`:** клиент не может различить по исходу ресинка потерю пакета и штатные причины расхождения — (B) запись в подписанный путь между последним flush диспетчера и снимком на сервере (дельта в полёте; её поздний пакет с `revision` ниже снимка потом отбрасывается без callbacks), (E) собственная запись `proxy.set` под своим паттерном при `exclude_self=True` (кэш `set()` не обновляет), (C) NaN внутри контейнера (`[nan] != [nan]`; лист-NaN равен NaN и даёт `clean`). Все три дают «снимок изменил кэш». Поэтому деление точное только в одну сторону: `clean` — точно ничего не потеряно; `diverged` — потеря ЛИБО штатное расхождение. Это зафиксировано тестами-характеризациями (`tests/test_gap_classification.py`, группа 8), а не оправданием. Вариант (а) — водяной знак на сервере (per-subscriber последовательность, точное различение без ложных срабатываний) — после 1.0, потребует правки протокола.

---

## ADR-SS-016: StateProxy._send_sync обязан звать router.request(), а не router.send()

**Дата:** 2026-07-11
**Контекст:** Ревью Ф4.9 (2026-07-11, находка PLAUSIBLE-6) поставило под сомнение, действительно ли `_send_sync()` (общий helper для `get()`, `get_subtree()`, `subscribe()` и `_resync()`) получает от `router.send(msg)` ОТВЕТ обработчика на другом конце, а не просто статус доставки в очередь. Подозрение подтвердилось трассировкой `RouterManager`:

- `RouterManager.send()` (`router_module/core/router_manager.py`) — `return self._do_send(...)`, который резолвит канал и вызывает `channel.send(processed)`. `QueueChannel.send()` (`router_module/channels/queue_channel.py`) кладёт сообщение в очередь и возвращает `{"status": "success", "channel": name}` — **чистый transport-ack**, не ответ обработчика.
- Настоящий request/response с ожиданием ответа — отдельный метод `RouterManager.request(message, timeout)`: регистрирует pending-слот по `correlation_id`, шлёт через `send()`, блокируется на `threading.Event` до прихода `type=="response"` (резолвится в `receive()` → `_resolve_pending`) или таймаута. Ответ обработчика приходит через `reply_to_request(request_msg, result)`, вызываемый `_dispatch_command` ПОСЛЕ выполнения `CommandManager.handle_command()` — то есть `result` в конверте `request()` — это ровно то, что вернул handler (`{"status": "ok", "value": ..., "revision": ...}` для `handle_state_get_subtree` и т.п.).
- `IRouter.Protocol.send()` в `interfaces.py` был документирован как «синхронная отправка **с ожиданием ответа**» — сам контракт описывал желаемое поведение `request()`, а не то, что реально делает `RouterManager.send()`. Расхождение документации и реализации маскировало баг.
- Все тестовые дублёры модуля (`InMemoryRouter`, `MockRouter` в `test_state_proxy.py`/`test_state_store_manager.py`, `_RelayRouter` в `test_watch_from_revision.py`) реализуют `send()` как **прямой** request-reply (вызывают handler синхронно и возвращают его результат) — то есть воспроизводят семантику `request()`, а не `send()`. Это маскировало баг во всём test suite: юнит-тесты были зелёными, а в проде (реальный `RouterManager` между процессами) `get()`/`get_subtree()`/`subscribe()`/`_resync()` получали бы `{"status": "success", "channel": ...}` вместо ответа сервера.

**Решение:** `_send_sync()` предпочитает `router.request(msg, timeout=_SYNC_REQUEST_TIMEOUT)`, если router его поддерживает (`getattr(router, "request", None)` — утиная типизация, без изменения `IRouter` Protocol, чтобы не ломать существующие дублёры), разворачивает `envelope["result"]` (конверт `request()`: `{"success": bool, "result": <ответ handler'а>}`). Если router **не** поддерживает `request()` (тестовые дублёры) — используется прежний путь `router.send(msg)` без изменений, обратная совместимость всего test suite сохранена без правки самих дублёров.

```python
request_fn = getattr(self._router, "request", None)
if callable(request_fn):
    envelope = request_fn(msg, timeout=self._SYNC_REQUEST_TIMEOUT)
    if not isinstance(envelope, dict) or envelope.get("success") is False:
        return None  # fail-open
    result = envelope.get("result")
    return result if isinstance(result, dict) else envelope
return self._router.send(msg)  # legacy-путь для тестовых дублёров
```

Fail-open (таймаут/ошибка транспорта/некорректный ответ) → `None`, ровно как и раньше при `router=None`; вызывающий код (`get`/`get_subtree`/`subscribe`/`_resync`) уже трактует `None` как «ответа нет» и не падает.

**Последствия:**
- `_resync()` (ядро watch-from-revision, Ф4.9b) начинает реально работать по РЕАЛЬНОМУ каналу в проде — раньше получала бы `{"status":"success","channel":...}`, `response.get("status") != "ok"` → resync тихо считался бы неудавшимся на КАЖДОМ разрыве (маскировано зелёными тестами с дублёрами-фейками).
- `get()`/`get_subtree()`/`subscribe()` — та же проблема пред-Ф4.9 закрыта тем же фиксом (общий `_send_sync`), хотя явно не были предметом ревью Ф4.9 — исправлены как побочный эффект общего helper'а, без отдельного изменения их собственной логики.
- Новые тесты (`TestSendSyncPrefersRequestOverSend`, `test_state_proxy.py`) используют дублёр `_RealisticRouter`, воспроизводящий РЕАЛЬНОЕ разделение `send()`/`request()` — закрывают класс ошибок, который старые дублёры маскировали.
- `IRouter` Protocol НЕ расширен методом `request()` — намеренно: добавление обязательного метода в `runtime_checkable Protocol` не ломает duck-typing вызовы (изменение не enforced через `isinstance`), но расширение контракта потребовало бы синхронной правки всех существующих тестовых дублёров без функциональной необходимости (`getattr`-детект уже покрывает оба случая).

**Отвергнуто:**
- **Требовать от всех тестовых дублёров реализовать `request()`** — избыточная переработка широкого test suite ради единообразия; `getattr`-детект решает совместимость без этого.
- **Расширить `IRouter` Protocol обязательным `request()`** — Protocol используется только как type-hint (нет `isinstance(router, IRouter)` проверок в модуле), формальное расширение не даёт практической пользы, только увеличивает связанность контракта.

**Связанные решения:** ADR-SS-001 (IRouter Protocol), ADR-SS-015 (watch-from-revision resync — потребитель этого фикса).

---

## ADR-SS-017: `STATE_ENVELOPE_MARKER` — явный маркер конверта `state.merge`

**Дата:** 2026-07-13
**Контекст:** RS-ревью 2026-07-13 (`plans/2026-07-06_constructor-master/plan.md`, задача G.2) поставило под вопрос детекцию формы конверта `state.merge` в `handle_state_merge` (`manager/state_store_manager.py`). Прежде форма опознавалась **эвристикой (shape-sniffing)**: если у сообщения есть top-level `path`/`data` — считать его развёрнутым конвертом, иначе разворачивать `msg["data"]`. Эвристика была верифицирована корректной для обоих СУЩЕСТВУЮЩИХ путей вызова (через `RouterManager` full-message и через прямой вызов `expects_full_message=False`), но оставалась именно эвристикой: будущий отправитель, чей merge-**payload** случайно содержит top-level ключ `path` (например, мержит поддерево, где сам путь к узлу называется `path`), был бы принят за конверт и тихо замержен НЕ туда — payload ушёл бы в поля конверта, а не в дерево состояния.
**Решение:** Ввести явный ключ-маркер `STATE_ENVELOPE_MARKER = "_state_merge_envelope"` (`core/delta.py:24`) — вместо угадывания формы по составу полей. `StateProxy.merge()` (`proxy/state_proxy.py:135`) при формировании IPC-сообщения ставит маркер СИБЛИНГОМ рядом с `path`/`data`/`source` внутри конверта. `handle_state_merge` (`manager/state_store_manager.py:193`) читает маркер на двух уровнях:
- **Форма A (full message)** — маркер отсутствует на верхнем уровне `msg`; конверт вложен в `msg["data"]`, разворачивается один раз (`inner = msg.get("data")`).
- **Форма B (развёрнутый конверт)** — маркер `STATE_ENVELOPE_MARKER: True` стоит на верхнем уровне самого `msg` (путь `expects_full_message=False`, конверт передаётся как есть) → `msg` и есть конверт.

Дополнительно (F2 ревью G.2): `path` обязателен и должен быть непустой строкой — маркированный конверт с пустым/отсутствующим `path` **громко отклоняется** (`{"status": "error", ...}`), а не молча мержится в корень дерева (иначе пустой `path` затёр бы всё состояние).

```python
if msg.get(STATE_ENVELOPE_MARKER):
    envelope = msg                                   # (B) уже конверт
else:
    inner = msg.get("data")
    envelope = inner if isinstance(inner, dict) else msg   # (A) развернуть один раз
path = envelope.get("path", "")
if not path or not isinstance(path, str):
    return {"status": "error", "error": "Поле 'path' обязательно и должно быть строкой"}
```

**Последствия:**
- Класс бага «payload с top-level `path` тихо принят за конверт» закрыт структурно — детекция больше не зависит от состава пользовательских полей.
- IPC-формат `state.merge` не меняется для существующих отправителей (маркер — аддитивное поле внутри уже существующего конверта); тесты `test_state_store_manager.py` (маркированные и legacy-кейсы) — зелёные.
- Маркер — сосед transport-полей конверта (`_fence` из fencing-реестра Ф4.2, [ADR-MSG-009](../message_module/DECISIONS.md#adr-msg-009-fencing-token--штамп-конверта--дроп-билета-устаревшего-инстанса-fencing--ф42)): оба используют `_`-префиксный ключ как явный сигнал транспортного/конвертного назначения, а не доменных данных.
- Кандидат на дальнейшую формализацию: типизированный конверт (msgspec/Pydantic-схема команды `state.merge`) в рамках будущего инкремента G.9 контрактной плоскости ([ADR-COMM-006](../../DECISIONS.md), ось C) — маркер закрывает текущий риск, но не заменяет строгую схему.

**Связанные решения:** ADR-SS-008 (адресная доставка — тот же конверт `state.changed`/`state.merge`), [ADR-MSG-008](../message_module/DECISIONS.md#adr-msg-008-реестр-контрактов-сообщений-contracts--ф42) (реестр контрактов — сосед по мотивации «убрать угадывание формы сообщения»), [ADR-MSG-010](../message_module/DECISIONS.md#adr-msg-010-единый-конверт-команд--payload-под-data) (тот же Ф7 G.2, тот же класс проблемы — двойственность формы конверта — на стороне COMMAND).

---

## ADR-SS-018: ThrottleMiddleware — per-leaf троттл merge-поддерева + рантайм-мутабельность правил

**Контекст:** Троттл частоты обновлений задаётся правилами-глобами по листовым путям (`processes.**.state.fps: 1.0`) и до сих пор применялся только в `before_set`. Но телеметрия процессов публикуется через `proxy.merge` (self-publish в heartbeat, `process_heartbeat._publish_metrics_to_tree` → `build_worker_telemetry` → `proxy.merge`), а `ThrottleMiddleware.before_merge` не был переопределён — наследовал пропускающий дефолт базового класса. Итог: правила по листам де-факто НЕ действовали на телеметрию (rate-limit сводился только к периоду heartbeat, ~5 с глобально на процесс). «Частота per-параметр» была фикцией. Плюс правила фиксировались на старте (`orchestrator.use(ThrottleMiddleware(rules))`) — не было ни доступа к живому middleware по имени, ни мутатора для рантайм-управления (нужно для config hot-reload / backend_ctl, план `telemetry-publish-control`, Фаза 3).

**Решение (семантика merge — per-leaf):** `before_merge` разворачивает merge-поддерево (`path` = корень, `data` = вложенный dict) в листовые ПОЛНЫЕ пути (`path` + относительный путь листа) и применяет к каждому листу ту же логику правил, что `before_set`. Сопоставлять правила-глобы с КОРНЕМ merge (`processes.cam`) нельзя — они его не матчат, троттл остался бы no-op. Именно per-leaf делает правила `processes.**.state.fps` реально прореживающими телеметрийный merge.

- лист без правила → пропускается (консервативно: статусы/health/данные без явного правила не блокируются — инвариант «status/errors always»);
- правило `0` → лист вырезается навсегда (последнее значение копится в `_pending`);
- `interval > 0` → per-путь rate-limit по `_last_pass` (идемпотентно, последнее значение в `_pending`) — контракт идентичен `before_set`;
- ни один лист не покрыт правилом → merge проходит как есть (без копии); часть прошла/есть непокрытые → merge подрезается (придержанные листья вырезаны); все покрыты и все придержаны → merge отклонён целиком (`proceed=False`, симметрично `set`).

Дёшево и правильно: телеметрийные поддеревья малы (единицы воркеров × единицы метрик), обход листьев — копейки.

**Решение (рантайм-мутабельность):** `set_rules` / `update_rule(pattern, interval)` / `remove_rule(pattern)` меняют набор правил живьём; `MiddlewarePipeline.get(name)` + `StateStoreManager.get_middleware(name)` дают доступ к живому middleware по имени (для рантайм-команд). Потокобезопасность — **copy-on-write**: middleware читается из потока стора, а правила меняются из другого потока (рантайм-команды). Мутаторы под `Lock` строят НОВЫЙ dict и атомарно пере-присваивают `self._rules` (живой dict не правится на месте); путь чтения (`_find_rule`) берёт локальную ссылку и итерирует без блокировки — безопасно, т.к. пере-присваивание ссылки атомарно под GIL. `Lock` сериализует только мутатор-vs-мутатор. Тайминги при смене правил не сбрасываются: путь с изменённым интервалом переоценивается против нового интервала на следующем вызове (это и есть «живая» смена частоты); пути, потерявшие правило, дальше пропускаются (stale-тайминги безвредны).

**Последствия:**
- Правила теперь реально троттлят merge-телеметрию (разблокирует Фазы 1–3 плана); `before_set`-контракт не изменился (регресс покрыт).
- Тест `test_throttle.py` «before_merge всегда пропускает» переписан под новый контракт (per-leaf троттл, партиал-подрезка, отклонение).
- Read-path троттла без блокировки (COW) — нулевой overhead на hot-path стора.

**Связанные решения:** ADR-SS-017 (тот же конверт `state.merge`, чей payload теперь троттлится), план `telemetry-publish-control.md` (Task 0.1 — фундамент управляемой публикации).

---

## ADR-SS-019: TopologyGateMiddleware — записи в `processes.<name>.*` гейтятся текущей топологией

**Контекст.** Live-прогон 2026-07-21 (`test_switch_state_matches_os`): после switch region→line в дереве оставались процессы старого рецепта — но **каждый прогон разные** (`preprocessor`, затем `process_flip` + `process_grayscale`). У призрачных узлов не было ни `pid`, ни `config` — только обрывки телеметрии (`plugins.*.io_peek`, `workers.*`). Подпись гонки, а не невыполненного cleanup: `topology.apply` возвращал `success=True` и `cleanup: success` по каждому процессу.

Механика: `_cleanup_process_resources` удаляет поддерево `processes.<name>` (`_delete_process_state`), а `state.set`, отправленные УМИРАЮЩИМ инстансом до смерти, доезжают до PM уже ПОСЛЕ удаления и создают узел заново.

**Почему не хватило fencing (ADR-PMM-014).** Fence сравнивает `incarnation` отправителя, а `incarnation` растёт только при **замене** инстанса. Снятый switch'ем процесс не заменён, а удалён — его incarnation никто не бампит, штамп совпадает с известным, билет законно проходит фильтр. Нужен другой критерий: не «свежий ли инстанс», а «существует ли такой процесс вообще».

**Решение.** `TopologyGateMiddleware` (state_store_module) отклоняет `before_set` / `before_merge` для пути `processes.<name>.*`, если `<name>` неизвестен предикату. Знание топологии принадлежит PM и приходит провайдером (`ProcessManagerProcess.is_known_process`) — тот же приём, что у fence-фильтра с `get_expected_incarnation`; state_store не тянет зависимость на process_manager. Флаг `FW_STATE_TOPOLOGY_GATE` (дефолт ON) даёт откат.

Границы fail-open: путь вне `processes.*`, запись в сам корень (bootstrap дерева), исключение провайдера — пропускаем. Гейт не может обрушить наблюдаемость. **Удаление НЕ гейтится**: снос поддерева несуществующего процесса — это и есть штатная уборка.

Предикат «известен» = `_process_configs` ИЛИ живой объект в реестре. Второе слагаемое не избыточно: `process.create` (AD-8) поднимает процесс без записи в `_process_configs`, и гейт по одному конфигу глушил бы его законную телеметрию.

**Сопутствующий порядок.** В `_topology_cleanup` снятие конфига переставлено ПЕРЕД `_cleanup_process_resources`. Иначе между удалением поддерева и снятием конфига оставалось окно, где процесс ещё «известен» гейту — та же гонка в миниатюре.

**Приёмка — пара ON/OFF, а не одиночное зелёное.** `FW_STATE_TOPOLOGY_GATE=1` → 4/4 зелёных прогона; `=0` → призраки возвращаются 2/2. Одиночный зелёный прогон здесь ничего не доказывал бы: исходное падение было гонкой, и зелёное могло быть везением (в тот же день один случайный `fence_dropped=1` на шесть прогонов чуть не увёл диагностику в противоположную сторону).

**Последствия:** state перестал врать после switch; телеметрия снятого процесса тихо отбрасывается (видно в debug-логе PM). Цена — предикат на каждой записи в `processes.*` (словарный lookup, не hot-path кадров).

**Связанные решения:** ADR-PMM-014 (fence per-sender incarnation — соседний, НЕ перекрывающийся критерий), ADR-SS-018 (тот же `before_set`/`before_merge` конвейер).

---

## ADR-SS-020: рассылка `state.changed` — коалесцированная и отложенная, без переключателя

**Контекст.** До 2026-07-22 каждая мутация дерева уходила отдельным IPC-сообщением в never-drop `system`-очередь подписчика. Живой замер на `webcam_sketch`: очередь gui вечно 85–94/100, `system_evict_blocked` 1466, доставка 15 % (267 из 1728), gui переставал отвечать на `introspect_*`/`ui_*` вовсе — это не «шум телеметрии», а потеря управляемости процессом.

**Решение.** Две правки, обе стали **единственным путём**, а не режимом:

1. **Коалесцирование (Task 1.1).** Дельты буферизуются per-subscriber и уходят одним конвертом на тик daemon-flusher'а (~120 мс, cap ~200). Приёмник не менялся: конверт уже нёс `first_revision`/`revision`, поэтому непрерывность диапазона проверяется как раньше.
2. **Очередь класса `state` (Task 1.2, ADR-SS уже отражён в README).** Конверт едет очередью с `drop_oldest`, а не never-drop `system`-почтой команд.

**Инварианты, за которые заплачено дизайном:**
- **Единственный отправитель.** Все `_send_state_changed` идут из потока flusher'а. Достижение cap только будит поток (`_wake`), но НЕ шлёт в потоке-мутаторе: мутаторов ≥2 (`message_processor` + `state_monitor` ProcessMonitor'а), и отправка из них переупорядочила бы конверты, а приёмник глушит «устаревший» пакет целиком — бесшумная потеря.
- **Матчинг подписок — в момент мутации**, не при flush: иначе подписчик, появившийся между ними, получил бы чужие буферизованные дельты.
- **Дедуп keep-last запрещён.** Буфер хранит ВСЕ дельты и их порядок — иначе рвётся непрерывность revision и клиент уходит в resync-шторм.
- **Реплей подписки — через тот же буфер** (`enqueue_replay`), иначе снимок конкурировал бы с буферизованными дельтами и мог быть отброшен как устаревший.
- **Зависший flusher → финальный дренаж пропускается**: инвариант единственного отправителя дороже хвоста буфера.

**Почему без флага (Ф6.3, решение владельца 2026-07-26 — вариант A).** Оба переключателя (`FW_STATE_QUEUE`, `FW_STATE_COALESCE`) удалены вместе с OFF-ветками. Флаг, оставленный после доказательства, превращается в вечную вторую ветку без владельца, а тест-матрица удваивается. Рассматривался вариант B — байпас «фронтов» (ошибка, смерть процесса) мимо буфера: отклонён, потому что список форм-фронтов пришлось бы поддерживать вручную, и новая метрика молча уезжала бы в «уровни».

Основание для «задержка никого не ломает» — инвентарь live-системы 2026-07-23 (506 путей → 41 форма, `docs/audits/2026-07-23_phase6-levels-vs-edges.md`): у `state.changed` нет реагирующих потребителей, только наблюдатели (StateProxy/GUI-панели, read-model backend_ctl, telemetry_sink); реакция на смерть процесса живёт в `ProcessMonitor` и идёт heartbeat'ом, мимо этой плоскости.

**Принятая цена.** Доставка отложена до ~120 мс; аварийного отката через env больше нет — это зафиксировано тестом (`FW_STATE_COALESCE=0` игнорируется, а не возвращает снятую ветку молча) и в `backend_ctl/README.md`.

**Приёмка — парами.** Ф1: `gui_system` 100/100 → 0, `system_evict_blocked` 1466 → 0, доставка 15 % → 100 %. Ф6.1: часовой soak без единого env-флага — потерь 0. Ф6.3 после удаления флага: очереди gui 0/0/0, `lost` 0 при `put` 1314, `errors` 0 (`docs/audits/2026-07-26_phase6.3-live-pair.md`).

**Резидуал (сегодня недостижим в проде).** `stop_flusher` при зависшем потоке теряет ссылку на него; повторный `start_flusher` создал бы второй отправитель. Оркестратор зовёт `initialize()`/`shutdown()` по одному разу, поэтому пути нет — но при появлении re-init state-плоскости (hot-swap рецепта) рестарт обязан отказывать, пока жив зомби.

**Связанные решения:** ADR-SS-014/015 (revision + resync — механизм, на котором коалесцирование безопасно), ADR-SS-018 (троттл — соседняя, НЕ дублирующая плоскость: он режет частоту записей, коалесцирование — частоту отправок).

---

## ADR-SS-021: троттл считает окна, а не разности — предохранитель перестал резать своих

**Статус:** принято (2026-08-07)
**Refs:** `plans/observability-unified-routing.md` (Ф8.2), ADR-SS-018, ADR-PM-017, ADR-PM-018 (residual #6)

**Контекст.** `ThrottleMiddleware` решал допуск сравнением `(now - last) < interval`, где
`last` — момент ПРЕДЫДУЩЕГО ПРОПУСКА. Такая семантика измеряет **разность** двух показаний
часов и потому зависит от их разрешения. На Windows `time.monotonic` — это
`GetTickCount64()` с разрешением **15.625 мс** (`time.get_clock_info('monotonic')`),
поэтому промежуток, реально равный 50 мс, читается как 46.875 мс — «меньше интервала» —
и запись отбрасывается.

Замер (реальный `ThrottleMiddleware`, публикация 60 раз с периодом P):

| T/P | доехало |
|---|---|
| 1.00 | 33 из 60 |
| 0.95 | 32 из 60 |
| 0.90 | 60 из 60 |

Публикатор, работающий РОВНО на пределе правила, терял половину записей — и терял **молча**:
детектор `capped_by_throttle` (ADR-PM-017) сравнивает строго `throttle > publisher`, поэтому
на равных интервалах не срабатывает. ADR-PM-018 при этом называет этот самый каскад в разделе
«Известный residual» и заявляет видимость через `capped_by_throttle` как действующую меру —
то есть документация обещала сторож, которого в этом случае не существовало.

Скользящее окно пере-резало и в честно-строгом режиме: при `T == 2P` пропускало 23 из 60 там,
где потолок `1/T` даёт 31.

**Причина названа точно, потому что прежняя названа неверно.** Residual #6 объяснял потерю
«фазовым рассогласованием двух monotonic-часов». Часов здесь **одни** (`self._now`), и дело
не в фазе, а в разрешении. Уверенное неверное объяснение переживает баг: баг находят по
симптому, объяснению верят.

**Решение.** Допуск считается по **фиксированной сетке**: запись придерживается, если
`floor(now / interval)` совпадает с окном предыдущего пропуска (`_blocked_by_window`).
Сетка отображает АБСОЛЮТНОЕ время и разностей не меряет — от разрешения часов не зависит.
Контракт правила переформулирован: было «минимальный интервал между двумя пропущенными»,
стало «**не более одной записи на окно**».

Предикат заведён ОДИН на оба пути (`before_set` и `before_merge`) — раньше сравнение стояло
двумя копиями, и это классическая точка расхождения при правке.

**Принятая цена, названная вслух.** Пара записей, разделённых границей окна, проходит целиком
(приходы 0.049 и 0.051 при `interval=0.05`). Для предохранителя от шторма значим устойчивый
поток; разовый сдвоенный тик — шум. Мгновенный worst-case — две записи, устойчивый потолок —
ровно `1/interval`.

**Что НЕ изменено и почему.** `_last_pass` остаётся **таймстампом**, а не индексом окна: поле
читает ещё и уборка `_maybe_lazy_prune` (по возрасту). Соблазн «хранить сразу индекс» ломает
её, и это доказано красным — но только на интервале, где индекс и таймстамп расходятся:
существующий страж роста берёт `interval = 1.0` и целые секунды, а при таких числах
`floor(now / 1.0) == now`, и подмена невидима (все 18 тестов уборки под инъекцией остались
зелёными). Совпадение констант маскировало противоположные реализации.

Детектор `capped_by_throttle` **не трогается и остаётся строгим** (`>`). После правки режимы
не пересекаются: сетка отвечает за `T ≤ P` (предохранитель прозрачен для трафика на своём
пределе и ниже), детектор — за `T > P` (оператор осознанно поставил предохранитель ниже
каденции публикатора — устойчивый срез, обязан быть виден). Дыра была ровно на стыке зон, и
она закрыта устранением, а не третьей редакцией предупреждения.

**Rejected — расширить условие детектора** (`>=` либо порог с запасом
`publisher × _THROTTLE_SAFETY_MULTIPLIER`): предупреждение о потере вместо устранения потери.
`>=` оставлял бы полосу `[0.95P, P)` молча теряющей, причём её граница задана разрешением
часов конкретной машины — предупреждение с плавающей границей неремонтопригодно. Порог с
запасом перепредупреждал бы на `[0.5P, 0.9P]`, где потерь не намерено, а ложная тревога,
которую начинают игнорировать, деградирует в ту же тихую потерю. Дополнительно:
`_THROTTLE_SAFETY_MULTIPLIER` живёт в прототипе, а детектор — во фреймворке, и правило слоёв
запрещает импорт framework → prototype.

**Проверка.** Фреймворк 7021 passed / 6 skipped; живая пара `capped_by_throttle` (ON/OFF)
зелёная без правок; интеграция состояния прототипа 20 passed. Слом-инъекции: возврат
скользящего окна — 3 красных из 3 предсказанных; «не троттлить вовсе» — 4 из 4; «класть в
`_last_pass` индекс окна» — гигиенические тесты красные.

---

## ADR-SS-022: ресинхронизация StateProxy — неблокирующая, окно защищено по revision

**Статус:** accepted (2026-08-23, ветка feat/observation-port)

**Контекст.** `_resync()` вызывался из `on_state_changed`, то есть НА ПРИЁМНОМ ПОТОКЕ
процесса: единственный `message_processor` (`process_module/threads/system_threads.py`)
синхронно диспатчит `state.changed` внутри `router.receive()`. Внутри `_resync` стоял
блокирующий `router.request()` — ожидание ответа, который обязан разобрать тот же поток.
Ответ не приходил никогда, вызов досиживал до `_SYNC_REQUEST_TIMEOUT = 5 с`, и всё это
время системная почта процесса (`system`/`state`/`observability`) не разбиралась.

Замер на живом стенде 2026-08-23 (9 процессов): вытеснено 93.7% и 91.8% дельт очереди
`{proc}_state` (класс `drop_oldest`) в двух прогонах; «опоздавшая» системная почта — ответы
ресинков с истёкшим pending-слотом — приходила раз в 5.06 с и 4.8 с (отпечаток таймаута);
`queue_never_drop_loss_total: 98`, все 98 адресованы подписчику; `fps` доходил до подписчика
через 16 минут, до двух процессов — ни разу за 22 минуты. Петля самоусиливающаяся: реже
читаешь → больше вытеснений → больше разрывов revision → больше пятисекундных простоев.

**Решение.** Ресинк уходит через `router.request_async(..., on_response=...)` (ADR-RTR-011):
приёмный поток возвращается в цикл немедленно, снимок применяет `_on_resync_response` —
ТЕМ ЖЕ приёмным потоком, когда ответ реально придёт.

- Отдельного потока НЕТ намеренно: кэш `StateProxy` так и остаётся собственностью одного
  потока, локов не появляется (проверено `test_resync_response_callback_runs_on_the_thread_that_pumps_receive`).
- Дельты, пришедшие ЗА ОКНО ожидания, применяются и доставляются штатно (инвариант (б)),
  а их пути помечаются в `_resync_dirty`/`_resync_dirty_deletes` вместе с revision. Снимок
  не трогает путь, у которого `delta.revision >= revision снимка`: живой поток побеждает
  более старый снимок. Обратный случай (дельта старше) — побеждает снимок, ради него ресинк
  и затевался. Удаление защищает поддерево (одна дельта на корень, кэш держит листья).
- Второй разрыв, пока снимок в полёте, НЕ шлёт второго запроса: он помечает
  `_resync_again_pending`, догоняющий заход ровно один.
- Ответ, который не придёт никогда, снимается подметанием в роутере — окно закрывается,
  `_resync_failed_count` растёт, кэш не трогается, следующий разрыв снова может ресинкаться.

**Цена названа явно (три штуки).**
1. Дельта с `revision == 0` (отправитель без revision, default `Delta.revision`) считается
   старой — снимок её перекроет.
2. Сервер не вернул `revision` (не int) — сравнивать не с чем, защищаются ВСЕ пути окна;
   снимок применяется только к остальным.
3. Путей в окне больше `_RESYNC_DIRTY_MAX = 10 000` — снимок не применяется вовсе
   (`_resync_overflow_count`), восстановление откладывается до следующего разрыва. Это
   лучше, чем применить снимок наполовину: половина путей молча откатилась бы к устаревшим
   значениям.

**Альтернативы (отвергнуты).** *Отдельный поток ресинхронизации* — отвергнут: кэш стал бы
разделяемым состоянием (дельты пишет приёмный поток, снимок — чужой), понадобился бы лок на
горячем пути дельт, а «не откатили живое» превратилось бы в гонку. *Не применять снимок,
если `_last_revision` уже ушёл вперёд* — отвергнут: снимок на revision S содержит и эффекты
ПОТЕРЯННОГО пакета, отказ от него означает отказ от восстановления, то есть от цели ресинка.
*Журнал дельт с переигрыванием поверх снимка* — отвергнут: та же гарантия, но память по
числу ДЕЛЬТ, а не путей, плюс вопросы порядка при `revision == 0`.

**Последствия.** Приёмный такт, запускающий ресинк, стоит < 0.5 с вместо 5.000 с
(приёмочный C1: было 5.000 с при пороге 1.0). Шторм разрывов больше не множит снимки.
Совместимость: роутеры без `request_async` (тестовые дубли `IRouter`, у которых `send()`
сам по себе request-reply) идут прежним синхронным путём `_resync_blocking_fallback` —
приёмного потока у них нет, блокировать нечего.

**ВАЖНО — две правки не заменяют друг друга.** Инъекция «вернуть ресинк на блокирующий
путь, оставив контрактную проверку ADR-RTR-011» даёт НЕ простой, а тихо отключённый ресинк:
`request()` бросает исключение, `_send_sync` глотает его в лог, `state.get_subtree` не
уходит вовсе (воспроизведено 2026-08-23: `assert resync_requests` в приёмочном C1 падает с
пустым списком). Контрактная проверка убирает простой, но восстановление возвращает только
асинхронный путь.

**Reversible:** yes (вернуть `_resync` на `_send_sync` — но см. абзац выше: тогда обязателен
и откат ADR-RTR-011, иначе ресинк перестанет уходить на провод).
**Refs:** ADR-RTR-011, ADR-SS-015 (модель разрывов), ADR-SS-016 (request vs send),
`tests/test_resync_starvation_acceptance.py` (приёмка), `tests/test_resync_offthread_hazards.py`.


## ADR-SS-023: подтверждение паттерна для coverage-check — строго server-ack-only, не evidence-based

**Статус:** accepted (2026-08-24, ветка feat/observation-port, Task Т.3)

**Контекст.** `frontend/process.py._init_application_threads` заводил четыре стартовые
подписки GUI (`processes.**`/`system.**`/`devices.**`/`calibration.**`) через
`StateProxy.subscribe(..., sync=True)` (дефолт) на шаге 6 `ProcessModule.initialize()`,
когда приёмный поток `data_receiver` ещё не создан (заводится НИЖЕ этого блока). Отвечать
было некому: каждый sync-`subscribe()` досиживал до `_SYNC_REQUEST_TIMEOUT = 5.0` с. Замер
на живом стенде: 20.03 с (четыре полных таймаута) до несвязанной починки грейса, 2.02 с
после — и в ОБОИХ случаях подтверждённых паттернов было 0. Комментарий над блоком
(«subscribe — fire-and-forget») был ложью для sync-пути.

**Решение (три части, не отделимые друг от друга).**
1. Все четыре подписки в `frontend/process.py` переведены на `subscribe(..., sync=False)` —
   документированный примитив (Ф-GUI-read-model 0.2), а не обходной путь. Комментарий
   исправлен в ТОМ ЖЕ коммите, что и код (лживый комментарий, живущий отдельно от правки —
   ровно то, как родился этот дефект).
2. `StateProxy._confirmed_patterns` получил честную публичную витрину:
   `confirmed_pattern_count` (число подтверждённых паттернов) и `async_subscribe_count`
   (число отправленных async-подписок) — до этого оператор не мог отличить живую
   coverage-проверку от мёртвой снаружи прокси, не читая приватные поля.
3. **Развилка про подтверждение async-паттерна для coverage-check решена в пользу
   строго server-ack-only.** Рассматривался evidence-based вариант («паттерн считается
   подтверждённым, если по нему пришла хотя бы одна дельта») — он был бы удобнее (GUI
   получил бы рабочий coverage-check без второй серверной подписки на каждый узкий
   паттерн), но запрещён по конструкции протокола: конверт `state.changed`
   (`on_state_changed`, `state_proxy.py:724`) не несёт `sub_id` — дельта приходит по
   адресату (`targets`), а не по подписке-источнику. Дельта, матчащая широкий
   неподтверждённый паттерн, могла в реальности быть порождена СОВСЕМ ДРУГОЙ, более узкой
   и РЕАЛЬНО подтверждённой подпиской. Если бы такая дельта подтверждала широкий паттерн,
   `_find_covering_pattern` начал бы считать его покрывающим для любых более узких
   паттернов — включая те, для которых сервер НИКОГДА не создавал подписку по этому
   широкому паттерну — и последующий `ensure_subscription` тихо пропустил бы РЕАЛЬНО
   нужный `state.subscribe` (латентный «мёртвый виджет», тот же класс дефекта, ради
   которого coverage-check вообще ограничен подтверждёнными паттернами, см. код
   `_find_covering_pattern`). Тест, доказывающий именно эту опасность (подтверждённая
   узкая + неподтверждённая широкая совпадают по дельте, широкая не становится
   покрывающей): `tests/test_t3_nonblocking_subscribe.py::TestCoverageHonesty::
   test_delta_evidence_does_not_confirm_a_pattern_for_coverage`.

**Названная цена (не устраняется в рамках Т.3).** Coverage-check
(`_find_covering_pattern`) честно вырождается для GUI-процесса: `confirmed_pattern_count`
после старта равен 0 (все четыре паттерна — async), значит КАЖДЫЙ последующий
`ensure_subscription` на путь внутри `processes.**`/`system.**`/`devices.**`/
`calibration.**` создаёт СВОЮ отдельную серверную подписку вместо переиспользования
широкой. Цена — дублирующиеся серверные подписки, а не потерянные дельты (async-подписка
сама по себе доставку не ломает — см. `TestT3GuiStateProxyAsyncSubscribeStillDelivers` в
`tests/test_state_proxy.py`). Устранение цены потребовало бы переноса подписки туда, где
приёмный поток уже существует — то есть перестановки шагов `ProcessModule.initialize()`,
явно выведенной из рамок Т.3 (открывает окно «сообщение до регистрации handler'а»,
недоказуемое тестом).

**Альтернативы (отвергнуты).** *Evidence-based подтверждение* — см. выше, отвергнуто:
конверт не несёт `sub_id`, подтверждение по дельте недостоверно по конструкции. *Оставить
sync=True и просто увеличить приоритет данного шага/ускорить создание приёмного потока* —
не рассматривался: `Out of scope` Т.3 прямо запрещает трогать порядок шагов
`ProcessModule.initialize()`.

**Reversible:** yes (вернуть `sync=True` — но тогда возвращается и цена в виде четырёх
таймаутов на старте GUI, задача этой правки как раз и была снять эту цену).
**Refs:** plans/observation-port/plan.md (Task Т.3), ADR-SS-012 (coverage-check изначально),
`frontend/process.py._init_application_threads`,
`tests/test_t3_nonblocking_subscribe.py`, `tests/test_state_proxy.py::TestT3*`.


## ADR-SS-024: копии состояния у клиента хранят листья — один `LeafCopy`, dict-дельта заменяет поддерево

**Статус:** accepted (2026-11-17, ветка feat/run-state-2-8a, Tasks 2.8a / 2.8a2). Здесь записана
часть A3 решения; часть A1 (replay стора) и узловые дельты добавляет Task 2.8.

**Контекст.** Инвариант «копия хранит листья» был написан дважды и неполно:
`StateProxy._cache_put` и накопитель стока раскладывали dict в листья, но старые листья
поддерева не снимали; `TelemetryReadModel` клала dict как значение. Итог: вид робота
показывал `x_mm` 10.0 при сторе 55.0.

**Решение.** (1) `core/leaf_copy.py`: `LeafCopy` — плоская копия «путь листа -> значение» с
индексом детей. `put` заменяет поддерево (dict -> листья, `{}` -> пусто, скаляр -> лист,
лист-предок снимается), `drop` снимает поддерево по индексу. Её используют `StateProxy._cache`,
`TelemetrySinkPlugin._cache` и `TelemetryReadModel._state`. (2) Ресинк `StateProxy` (`_resync_dirty`):
корень поддерева защищается так же, как удаление (`_resync_dirty_deletes`), если запись —
dict либо скаляр поверх пути, у которого в кэше есть дети (`has_children`, `state_proxy.py`
~:1183); иначе старый снимок вернул бы снятые листья. Скаляр без детей корень не ставит:
защищать нечего, журнал растёт вдвое, а его лист и так помечен в `_resync_dirty`. (3) Выдача из копии при привязке (`GuiStateBindings`) — `project_leaves`: узел-dict
целиком, если шаблон не матчит его потомков, иначе потомки. Это клиентская проекция:
серверный replay (`state_store_manager.py` ~:464) до Task 2.8 выбрасывает dict-узел, правила
сойдутся после Task 2.8 (S1 + П2), и тогда `paths_with_matched_descendants` станет общей.
Раскладка dict -> листья одна (`flatten_leaves`). Скалярный лист-предок проекция отдаёт всегда (под `a.**` вместе с детьми), dict-узел — только если шаблон не матчит его потомков.

**Цена.** Индекс детей: память и три обязательных места записи (`put`, `drop`,
`__setitem__`). Без индекса чистка поддерева стоила 835 мкс на dict-дельту при 12 тыс.
ключей, с индексом — около 1 мкс. `LeafCopy` не потокобезопасна (лок держит вызывающий).
Пакет, обнаруживший разрыв revision, применяется к кэшу ДО открытия окна ресинка и в журнал
защиты не попадает — это поведение до П3, оно не менялось.

**Остаток S2 (принят, не регрессия).** Если дети узла потеряны в разрыве revision, затем в окне
ресинка приходит скаляр поверх этого dict-узла (детей в кэше уже нет, `has_children` ложно,
корень не защищён) и снимок старше скаляра, снимок возвращает старые листья под скаляром:
лист-призрак. Тот же сценарий есть и на базе до П3; код не менялся.

**Смена контракта чтения (принято).** `get` и `snapshot` ПУТИ УЗЛА в `TelemetryReadModel`
больше не отдают dict (база отдавала): копия хранит только листья. Затронуты
`backend_ctl/conditions.py:484` (`_read_model_entry`: ожидание по пути узла) и
`backend_ctl/recorder.py:821` (`state_get` узла в реплее). Тесты backend_ctl это не ловят.
Сборка узла через `project_leaves` — отдельной задачей.

**Reversible:** yes (вернуть `dict` и прежние `_cache_put`; потеряется замена поддерева).
**Refs:** plans/2026-10-27_system-run-state (Tasks 2.8a, 2.8a2),
`tests/test_leaf_copy.py`, `tests/test_leaf_copy_hazards.py`, `tests/test_leaf_projection.py`,
`telemetry_readmodel_module/DECISIONS.md` («Третий инвариант»).


## ADR-SS-025: свежесть значения через границу процесса — метка писателя `_fresh`, а не revision, `Delta.timestamp` и время приёма

**Статус:** accepted (2026-11-21, план observability-signal-contracts, Task 0.2; решение лида).

**Контекст.** Читатель значения через границу процесса (`StateProxy`, `TelemetryReadModel`,
`backend_ctl`) не отличает «писатель публикует ноль» от «писатель перестал публиковать»: лист в
копии лежит, пока его не сняли. Нужен признак «писатель ещё жив», который переживает слияние
в сторе и приём у читателя. Рассмотрены три готовых источника времени.

**Варианты.** (A) `TreeStore.revision` (`core/tree_store.py` ~:81–94) — счётчик дерева, растёт от
любого писателя: чужая запись двигает его вперёд, пока наш писатель стоит. (B) `Delta.timestamp`
(`core/delta.py` ~:93) — `time.monotonic` процесса стора, момент приёма дельты, а не момент
публикации; у каждого процесса свой ноль, между процессами несравним. (C) Время приёма у читателя —
идёт вперёд, пока писатель стоит (дефект M-6): чтение через час после остановки даёт «только что».

**Решение.** Метка писателя на корне записи: `processes.<name>._fresh = {"seq", "src_ts",
"incarnation", "tick_sec"}` (`core/freshness.py`, `stamp`). `src_ts` — `time.time()` писателя
(сравним между процессами; `time.monotonic` — нет). Метка ложится в `data` последней: порядок
ключей `data` — порядок дельт, метка заверяет значения перед ней. Читатель судит чистой функцией
`classify` / `read_value` с порогом «два такта» (строго `>`): `no_data`, `fresh`, `stale`,
`writer_gone`; негодная метка — `no_data`, не `stale`.

**Смысл метки (D).** «Писатель публиковал такт N в момент T», а не «лист обновлён в T». Троттл
судит merge по листьям (`ThrottleMiddleware`, ADR-SS-018): `_fresh.*` проходит троттл, пока ни
одно правило его не покрывает, а значение под правилом может быть придержано. Придержанный лист
остаётся `fresh`, пока писатель жив. Правила `processes.**` и `**` троттлят метку наравне с
листьями (ложный `stale`), `processes.**._fresh.**` её вырезает. Возраст самого листа ограничен
интервалом правила; сверка правил с тактом — M-3 (Task 2.7), тест при действующем троттле —
Tasks 0.9 / 0.13.

**Цена.** Между машинами нужны синхронные часы (`src_ts` и `now` — часы разных хостов; перекос
виден по отрицательному `age_s`: он показывает часы писателя впереди; отстающие часы писателя
дают завышенный возраст и ложный `stale`; Task 1.6). Публикацию метки пишет публикатор (Task 0.9), читатели
получают её в Tasks 0.10 / 0.10b.

**Reversible:** yes (метка лежит рядом с существующими листьями и формат их не меняет).
**Refs:** plans/2026-11-21_observability-signal-contracts (Task 0.2), `core/freshness.py`,
`tests/test_freshness_classify.py`, `tests/test_contract_freshness.py`, ADR-SS-014, ADR-SS-018.

**Цена метки (Task 0.9, ревью ветки Opus 2026-11-21).** Метка `processes.<p>._fresh` публикуется каждый такт heartbeat и при закрытом гейте телеметрии: +2 дельты на процесс за такт (замер ревью 0.9: гейт закрыт, значения неизменны — 0 → 2; значения меняются — 0 → 2; гейт открыт — 8 → 10). Это отступление от принципа «ручка выключена — цена ноль» принято сознательно: метка — носитель контракта I2 (свежесть), а не метрика под гейтом; ручка «выключить метку» вернула бы ложь «свежо» для ушедшего писателя в трёх читателях. Цена ограничена (при 20 процессах и такте 1 с около 40 дельт/с через хаб). **Условие пересмотра:** измеренная на стенде цена хаба выше бюджета — тогда метка только при непустом наборе листьев (отдельная задача, не ручка). Решение лида фазы 0; владельцу — на подтверждение при слиянии.


## ADR-SS-026: адрес показания — полный путь листа в дереве состояния; отдельной плоскости сигналов нет

**Статус:** accepted (2026-11-30, план device-signal-foundation, Task N6; решение лида).

**Контекст.** Показания приборов и уровни процессов уже лежат в дереве состояния, их читают GUI и
`backend_ctl`. Впереди новые сигналы приборов и выдача наружу. Нужно решить, чем адресуется
показание и что значит переименовать путь.

**Варианты.** (A) Отдельная плоскость сигналов со своими адресами: у того же значения появился бы
второй адрес, это второй слой при равной функции. (B) Дерево состояния: оно уже несёт значения,
качество и время.

**Решение (B).** Адрес показания — полный путь листа в дереве состояния. Новую плоскость сигналов не
заводим. Формы на сегодня (примеры, а не закрытый набор):

- `processes.<p>.state.plugins.<писатель>.<имя>` — уровни процесса; `<писатель>` — не обязательно
  плагин.
- `devices.state.<id>.status.<поле>` — показания прибора; там же `quality` и `ts` из снимка драйвера
  (`BaseDeviceDriver.snapshot`, `Services/device_hub/drivers/base.py`).
- `devices.state.<id>.conn` — связь (`Plugins/hub/device_hub/plugin.py`). Хаб пишет сюда `set` словаря
  `{"conn": …}` (иногда с `ts`; это номер такта воркера, а не время, в отличие от `status.ts`):
  дельта идёт по этому пути, а в копии листьев (`LeafCopy`) лежат `devices.state.<id>.conn.conn` и
  `…conn.ts`.

Хаб пишет `status`, только когда такт вернул снимок. Если такт бросил исключение или вернул `None`,
а также после «Отключить», в дереве остаются прежние `quality` и `ts`, в том числе `good`: по
`status.quality` о связи судить нельзя. Связь показывает `conn`, но при живом соединении исключения
такта переводят его в `error` только после `tick_fails_limit` подряд (по умолчанию 3).

**Переименование пути — изменение внешнего API.** Путь уже читают GUI и `backend_ctl`:
переименование без списка потребителей молча их ломает. В той же правке:

1. Составить список потребителей: `git grep -F` по коду и YAML, отдельно `backend_ctl`. Поиска
   полного пути мало: потребитель собирает его из частей (`base = f"devices.state.{device_id}"`,
   затем `f"{base}.status"`). Искать корень пути (`devices.state`) и имя листа (`.status`, `.conn`),
   все подстановки id (`{dev_id}`, `{did}`, `{device_id}`, `{self._device_id}`, `{self.entry.id}`),
   конкретные id в рецептах и скриптах (`devices.state.robot_main`) и шаблоны подписки
   (`devices.state.*.conn`, `devices.**`).
2. Добавить запись в `DECISIONS.md` пакета, чей код пишет этот путь.

Свежесть записей `processes.<name>` даёт метка `_fresh` (ADR-SS-025). На `devices.*` она не
распространяется.

**Лист действий условий** `devices.conditions.<id>` (будет писать Task N7, читать — Task 2.15b; сегодня
путь не пишет никто). Значение — СПИСОК элементов `{"code", "command", "args", "label"}`, пишется
одним `set`; действий нет — пустой список. Код условия в сегмент пути не ставится: точка в коде —
разделитель пути (`set("devices.conditions.r1.servo.off", …)` даёт `{"servo": {"off": …}}`), и коды
`a` и `a.b` столкнулись бы. Список — один лист (`flatten_leaves`, `core/leaf_copy.py`). Доставка
дельт и копия у GUI от начала до конца не проверены: это шаг 0 Task N7.

**Связь с вердиктом 2026-11-26.** Вердикт «в 1.0 нового модуля framework нет» приведён по цитате в
`docs/reports/2026-11-30_hub-signals/11-fable2-brief.md:29`. Это решение нового модуля framework не
заводит. Разрешены ли новые необязательные ключи в существующих договорах framework (`code`,
`subject`, `origin`, `author`) — ждёт владельца (вопрос 9 `plan.md`).

**Не сейчас.** Схема блока показаний и история условий — 2.0: в 1.0 у них нет потребителя, поверх
`code`/`subject` они добавляются без переделки.

**Reversible:** yes (кода решение не меняет; отменяется новой записью).
**Refs:** plans/2026-11-30_device-signal-foundation (план — `plan.md`, Task N6),
`docs/reports/2026-11-30_hub-signals/12-fable2-verdict.md` §3.2, §3.3, §5, §6, ADR-SS-025, ADR-SS-024.


## Индекс ADR

| ID | Название | Статус | Фаза |
|----|-----------|---------|----|
| ADR-SS-001 | IRouter Protocol | ✅ Готово | 2.1 |
| ADR-SS-002 | server_target параметр | ✅ Готово (TODO Фаза 4) | 2.1 |
| ADR-SS-003 | migration_fn callback | ✅ Готово | 2.1 |
| ADR-SS-004 | Публичные хелперы паттернов | ✅ Готово | 2.1 |
| ADR-SS-005 | GuiStateProxy ленивый импорт | ✅ Готово | 2.1 |
| ADR-SS-006 | Авто-регистрация state.changed | ⏸️ TODO | 4 |
| ADR-SS-007 | exclude_self логика | ✅ Готово | 2.1 |
| ADR-SS-008 | Адресная доставка | ✅ Готово | 2.1 |
| ADR-SS-009 | ABC vs Protocol | ✅ Готово | 2.1 |
| ADR-SS-010 | InMemoryRouter testing | ✅ Готово | 2.1 |
| ADR-SS-011 | PersistenceManager — конфигурируемые маппинг и предикаты | ✅ Готово | 2.1+ |
| ADR-SS-012 | StateProxy — per-pattern фильтрация callbacks | ✅ Готово | 2.1+ |
| ADR-SS-013 | SubscriptionManager — публичные snapshot-методы | ✅ Готово | 2.1+ |
| ADR-SS-014 | revision дерева — отдельный счётчик, НЕ epoch fencing | ✅ Готово | 4.9 |
| ADR-SS-015 | watch-from-revision + resync через существующий state.get_subtree | ✅ Готово (пересмотрено 2026-07-11; 2026-11-21: вариант (в) — классификация разрывов) | 4.9, R3c |
| ADR-SS-016 | _send_sync — router.request(), не router.send() | ✅ Готово | 4.9 |
| ADR-SS-017 | STATE_ENVELOPE_MARKER — явный маркер конверта state.merge | ✅ Готово | Ф7 G.2 |
| ADR-SS-018 | ThrottleMiddleware — per-leaf троттл merge + рантайм-мутабельность правил | ✅ Готово | PC 0.1 |
| ADR-SS-019 | TopologyGateMiddleware — гейт записей `processes.<name>.*` по топологии | ✅ Готово | TSP 1 |
| ADR-SS-020 | Рассылка `state.changed` — коалесцированная и отложенная, без переключателя | ✅ Готово | THC Ф1/Ф6 |
| ADR-SS-021 | Троттл считает окна (фиксированная сетка), а не разности показаний часов | ✅ Готово | Ф8.2 |
| ADR-SS-022 | Ресинк StateProxy — неблокирующий, окно защищено по revision | ✅ Готово | OP Ф1 |
| ADR-SS-023 | Подтверждение паттерна для coverage-check — строго server-ack-only | ✅ Готово | OP Т.3 |
| ADR-SS-024 | Копии состояния у клиента хранят листья — `LeafCopy`, dict-дельта заменяет поддерево | ✅ Готово (часть A3) | 2.8a |
| ADR-SS-025 | Свежесть значения — метка писателя `_fresh` (не revision, не `Delta.timestamp`, не время приёма) | ✅ Готово (GREEN классификатора) | OSC 0.2 |
| ADR-SS-026 | Адрес показания — полный путь листа в дереве состояния; отдельной плоскости сигналов нет | ✅ Принято | DSF N6 |
