# -*- coding: utf-8 -*-
"""
Публичные контракты worker_module.

Единственный файл, от которого должны зависеть внешние модули.
Внутренние компоненты модуля используют относительные импорты.
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

from .types import WorkerStatus, WorkerType


@runtime_checkable
class OrderedExecutor(Protocol):
    """Исполнитель с порядком по ключу (Task 1.9a, ADR-WRK-005). Реализация — ``keyed_executor.KeyedExecutor``.

    Клиенты (``CommandManager``, ProcessManager) знают только этот протокол. Закрытие —
    по ``Stoppable`` (``request_stop`` / ``join_until``) плюс ``shutdown(deadline)``.

    Порядок: операции с пересекающимися ключами — строго в порядке подачи; с непересекающимися —
    параллельно. ``key=None`` — «все ключи»: пересекается со всеми, в том числе с ещё не встречавшимися.
    """

    def submit(
        self,
        action: Callable[[], Any],
        key: frozenset[str] | None,
        reply: Callable[[Any], None],
        *,
        inline_if_idle: bool = False,
        sticky: str | None = None,
    ) -> bool:
        """Подать операцию; никогда не блокирует.

        Pre: исполнитель не закрыт и потребитель не снимает очередь (``should_reject``); иначе
            ``reply({"success": False, "error": "system_stopping"})`` сразу на вызывающем потоке, ``False``.
        Post: ``reply`` зовётся ровно один раз: результат ``action``; исключение ``action`` →
            ``{"success": False, "error": "<тип>: <текст>"}``; отказ → ``system_stopping`` /
            ``executor_busy`` (очередь на потолке ``max_pending`` или на потолке ждущих по ключу
            ``max_pending_per_key``) / ``preempted`` (ждущая запись снята ``cancel_pending`` или заменена
            служебной с тем же именем). Исключение в ``reply`` логируется, не пробрасывается.

        Returns:
            ``True`` — поставлено в очередь; ``False`` — ``reply`` уже вызван на вызывающем потоке
            (исполнено на месте или отказ).

        ``inline_if_idle=True``: ключ свободен (не пересекается ни с исполняемыми, ни с ждущими) →
        ``action`` и ``reply`` на вызывающем потоке, ``False``. Повторный вход из ``action`` этого
        исполнителя: обычная запись с ключом ⊆ ключа текущей операции — на месте, как часть родителя.

        ``sticky=<имя>`` — служебная запись (F1k): всегда в очередь (``inline_if_idle`` не действует),
        мимо обоих потолков (но в их счёт входит); ждущая служебная с тем же именем и равным ключом
        снимается с ``preempted`` (на вызывающем потоке, до возврата), новая — в хвост; ``cancel_pending``
        её не снимает, закрытие и ``should_reject`` — снимают. Служебная НИКОГДА не исполняется на месте
        (F1c Д7): поданная из ``action`` того же исполнителя, она встаёт в очередь (``True``, замена по имени
        действует). ``action`` не вправе ждать ``reply`` служебной записи, поданной из неё же: та встанет
        за ней в очередь. ``BaseException`` из ``reply`` заменённой выходит из ``submit``, хотя новая запись уже
        принята: она в очереди и получит свой ответ; заменённая получила ``preempted`` ровно раз. Подача из
        ``reply`` заменённой — обычная постановка, не повторный вход.
        """
        ...

    def cancel_pending(self, key: frozenset[str] | None) -> tuple[int, bool]:
        """Снять ждущие обычные записи ключа (F1k). Исполняемые не трогает и не ждёт; ответы снятым идут на
        вызывающем потоке, их время входит в вызов.

        ``key`` — записи, чей ключ пересекается с ``key`` (записи ``key=None`` — нет); ``None`` — все
        обычные, и ``key=None`` тоже. Служебные (``sticky``) не снимаются никогда.
        Post: к возврату каждой снятой ``reply({"success": False, "error": "preempted"})`` ровно один раз,
            на вызывающем потоке, в порядке подачи. После ``request_stop`` не бросает. Подача из ``reply``
            снятой — обычная постановка, не повторный вход (даже при вызове из ``action`` исполнителя).

        Returns:
            ``(снято, занято)``: «занято» для ключа — исполняется запись с пересекающимся ключом (в том числе
            вложенная операция, исполняемая на месте) или ``key=None``, или ждёт служебная с пересекающимся
            ключом; для ``None`` — исполняется хоть что-то или ждёт хоть одна служебная.
        """
        ...

    def hold(self) -> tuple[int, bool]:
        """Закрыть приём обычных записей и снять ждущие обычные (F1p-R, ADR-WRK-005 «Дополнение (F1p-R)»).

        Под одним захватом: флаг «приём закрыт», снятие и «занято» ровно как ``cancel_pending(None)``. Пока флаг
        стоит, ``submit`` обычной не вложенной записи → ``reply({"success": False, "error": "preempted"})`` на
        вызывающем потоке, ``False``; флаг читается в том же захвате, в котором запись встаёт в очередь или берёт
        ключ на месте. Служебные и вложенные — как раньше; ``system_stopping`` проверяется раньше флага.
        Ответы снятым — вне лока, на вызывающем потоке, в порядке подачи. Идемпотентен; после ``request_stop``
        не бросает.

        Pre: нет (допустим и после ``request_stop``).
        Post: ``held`` истинно; каждой снятой ``reply(preempted)`` ровно раз до возврата; обычная не вложенная запись,
            не попавшая в очередь до возврата, в очередь не встаёт и на месте не исполняется.

        Returns:
            ``(снято, занято)``.
        """
        ...

    def release(self) -> None:
        """Открыть приём (снять флаг ``hold``). Идемпотентен, очередь не трогает.

        Pre: нет.
        Post: ``held`` ложно; очередь и исполняемые не тронуты.
        """
        ...

    @property
    def held(self) -> bool:
        """Приём закрыт ``hold()`` и не открыт ``release()``.

        Pre: нет.
        Post: только чтение, не блокирует дольше захвата лока исполнителя.
        """
        ...

    def request_stop(self) -> None:
        """Закрыть приём и снять очередь (каждой снятой — ``system_stopping``). Идемпотентен, не блокирует."""
        ...

    def join_until(self, deadline: float) -> bool:
        """Ждать текущие операции и выход рабочих до ``deadline`` (``time.monotonic()``); ``False`` на сроке."""
        ...

    def shutdown(self, deadline: float) -> bool:
        """``request_stop(); return join_until(deadline)``."""
        ...


@runtime_checkable
class IExecutorRegistry(Protocol):
    """Узкий вход для ``CommandManager``: исполнитель по имени (Task 1.9m, ADR-WRK-006)."""

    def get(self, name: str) -> OrderedExecutor | None:
        """Исполнитель по имени или ``None``. Не бросает."""
        ...


@runtime_checkable
class IExecutorManager(IExecutorRegistry, Protocol):
    """Менеджер именованных исполнителей процесса (Task 1.9m, ADR-WRK-006).

    Реализация — ``executor_manager.ExecutorManager``.

    Для владельцев: процессы, ProcessManager, ServiceHost. Имя исполнителя — по правилу имени записи
    ``Scope`` (непустая ``str`` без ``/`` и без суффикса `` (self)``). Созданными менеджер владеет
    (область менеджера, либо ``_on_shutdown`` без области); зарегистрированными — нет, только
    маршрутизирует по имени.
    """

    def create(
        self,
        name: str,
        spec: Mapping[str, Any] | None = None,
        *,
        should_reject: Callable[[], bool] | None = None,
    ) -> OrderedExecutor:
        """Создать ``KeyedExecutor`` по схеме ``ExecutorSpec`` (``None`` — умолчания).

        Pre: имя верно и не занято; менеджер не закрыт.
        Post: исполнитель создан, рабочие запущены, объект во владении менеджера; одна строка INFO.
        Raises:
            ValueError: занятое имя; неверный ``spec`` (текст: ``<loc>: <msg>`` через ``; `` без входных значений).
            RuntimeError: менеджер закрыт (допустим ``ScopeClosedError``).
        На любом провале резерв имени снят: ``name`` нет в ``names()``, ``get(name)`` — ``None``.
        """
        ...

    def register(self, name: str, executor: OrderedExecutor) -> None:
        """Готовый объект по имени. Менеджер им НЕ владеет: не зовёт ``request_stop`` / ``join_until``.

        Pre: имя как у ``create``; у ``executor`` есть вызываемый ``submit``.
        После закрытия менеджера ``register`` работает как раньше (запись принимается, ``RuntimeError`` нет):
        владения нет, закрывать нечего; ``create`` же после закрытия — ``RuntimeError``.
        Raises:
            TypeError: нет ``submit``.
            ValueError: имя занято.
        """
        ...

    def load_config(self, section: Mapping[str, Mapping[str, Any]] | None) -> list[str]:
        """Создать исполнители из секции конфига процесса; своя попытка на запись.

        Неверная запись — одна строка ERROR (имя + причина), запись пропущена, соседние создаются.
        ``None`` / ``{}`` — ``[]`` без строк лога; секция не ``Mapping`` — одна строка ERROR, ``[]``.

        Returns:
            Имена созданных.
        """
        ...

    def names(self) -> list[str]:
        """Все имена (созданные и зарегистрированные) в порядке появления."""
        ...

    def describe(self) -> dict[str, Any]:
        """Снимок для интроспекции: ``{"executors": {<имя>: {...}}, "unavailable": [...]}`` (Dict at Boundary).

        У созданного исполнителя в записи есть ``held`` (приём закрыт ``hold``, F1p-R).

        Pre: нет.
        Post: новый словарь (Dict at Boundary); исполнители не меняются.
        """
        ...

    def preempt_on_pause(self) -> list[OrderedExecutor]:
        """Созданные исполнители с ``preempt_on_pause: true`` в порядке появления (F1p-R).

        Читает только свой реестр. Источник меченых исполнителей для прохода паузы оркестратора и хаба.

        Pre: нет.
        Post: новый список; зарегистрированные (``register``) и резервы в него не входят; не бросает.
        """
        ...

    def is_executor_thread(self, name: str) -> bool:
        """Текущий поток — рабочий СОЗДАННОГО исполнителя ``name``; для зарегистрированного/неизвестного — ``False``."""
        ...


class IWorkerRegistry(ABC):
    """Контракт реестра воркеров."""

    @abstractmethod
    def register(
        self,
        worker_name: str,
        target: Callable,
        config: Any,
        thread: Any,
        stop_event: Any,
        pause_event: Any,
    ) -> bool:
        """Зарегистрировать воркер со статусом ``STOPPED``; ``True`` при успехе.

        Возвращает ``False`` (реестр не меняется), если имя уже занято. ``worker_type`` и
        ``execution_mode`` берутся из ``config`` (по умолчанию APPLICATION и LOOP)."""
        ...

    @abstractmethod
    def unregister(self, worker_name: str) -> bool:
        """Удалить воркер из реестра: ``True`` — удалён, ``False`` — имени не было.

        Поток воркера не останавливается — это делает вызывающий (см. ``remove_worker``)."""
        ...

    @abstractmethod
    def get(self, worker_name: str) -> Optional[Dict]:
        """Запись воркера (dict со статусом, потоком, событиями, метриками) или ``None``, если имени нет.

        Возвращается живая ссылка на внутренний dict, не копия."""
        ...

    @abstractmethod
    def has(self, worker_name: str) -> bool:
        """``True``, если воркер с таким именем зарегистрирован."""
        ...

    @abstractmethod
    def get_all_names(self) -> List[str]:
        """Имена всех зарегистрированных воркеров (новый список, в порядке регистрации)."""
        ...

    @abstractmethod
    def get_by_type(self, worker_type: WorkerType) -> List[str]:
        """Имена воркеров заданного ``WorkerType`` (SYSTEM / APPLICATION); пустой список, если таких нет."""
        ...

    @abstractmethod
    def update_status(self, worker_name: str, status: WorkerStatus) -> None:
        """Установить статус воркера; для незарегистрированного имени — ничего не делает."""
        ...

    @abstractmethod
    def get_status(self, worker_name: str) -> Optional[WorkerStatus]:
        """Текущий ``WorkerStatus`` воркера или ``None``, если имени нет в реестре."""
        ...


class IWorkerLifecycle(ABC):
    """Контракт управления жизненным циклом воркеров."""

    @abstractmethod
    def create_worker(
        self,
        worker_name: str,
        target: Callable,
        config: Any,
        auto_start: bool = False,
    ) -> bool:
        """Создать воркер (поток не стартует) и зарегистрировать; ``True`` при успехе.

        Args:
            worker_name: уникальное имя воркера.
            target: функция/метод, выполняемые в потоке воркера.
            config: конфигурация воркера (``ThreadConfig``); ``dependencies`` — имена воркеров,
                которые должны быть уже созданы.
            auto_start: сразу запустить воркер после создания.

        Returns:
            ``False``, если имя занято, зависимость не зарегистрирована или (при ``auto_start``)
            не запущена. С ``auto_start=True`` результат — итог ``start_worker``."""
        ...

    @abstractmethod
    def start_worker(self, worker_name: str) -> bool:
        """Запустить воркер; ``True`` значит «на момент возврата жив ровно один поток воркера и он не остановлен».

        Решение по таблице (C-91, ADR-WRK-007; T — поток из реестра, E — его ``stop_event``):

        * A — T жив, статус ``RUNNING``, E не взведён: ``True``, нового потока нет (идемпотентно);
        * B — T жив, иначе (``STOPPING`` после неудачной остановки, ``RUNNING`` при взведённом E,
          ``ERROR`` в окне авто-рестарта, ``COMPLETED``/``STOPPED``, пока поток дорабатывает):
          ``False``, новый поток над живым не создаётся, статус не меняется, предупреждение в лог —
          повторить вызов позже;
        * C — T не жив (не запускался, завершился, залипший статус): новый поток, ``True``;
          повторный запуск увеличивает ``restart_count``. Если ``Thread.start()`` бросил —
          статус и ``restart_count`` возвращены, исключение проброшено.

        ``False`` также — воркера нет в реестре."""
        ...

    @abstractmethod
    def stop_worker(self, worker_name: str, timeout: float = 5.0) -> bool:
        """Остановить воркер: взвести ``stop_event`` и дождаться завершения потока до ``timeout`` секунд.

        Returns:
            ``True`` — поток завершился (или никогда не запускался), статус ``STOPPED``.
            ``False`` — воркера нет либо поток жив после ``timeout`` (статус остаётся ``STOPPING``)."""
        ...

    @abstractmethod
    def restart_worker(self, worker_name: str, timeout: float = 5.0) -> bool:
        """Остановить и снова запустить воркер; результат — итог ``start_worker``.

        Останавливается только воркер в статусе ``RUNNING``; если остановка не удалась
        (поток завис), новый поток не создаётся и возвращается ``False``. ``False`` и когда
        воркера нет в реестре."""
        ...


class IWorkerManager(ABC):
    """Контракт менеджера потоков.

    Реализуется WorkerManager. Внешние модули (process_module, adapters)
    должны зависеть только от этого интерфейса для обеспечения инверсии зависимостей.

    Методы разделены на категории:
        - Жизненный цикл: initialize/shutdown
        - Создание и управление: create/start/stop/restart/pause/resume
        - Групповые операции: start_all/stop_all
        - Мониторинг: get_status, get_metrics, is_running, has_worker
        - Фильтрация: list_workers (с опциональной фильтрацией по типу)
        - Статистика: get_stats

    Потокобезопасность:
        Все методы потокобезопасны благодаря WorkerRegistry._lock.
        Можно безопасно вызывать из разных потоков одновременно.

    Dict at Boundary:
        create_worker() принимает config как ThreadConfig или dict.
        get_worker_status() возвращает dict, не объект.
    """

    # ---- Жизненный цикл ----

    @abstractmethod
    def initialize(self) -> bool:
        """Инициализировать менеджер (``is_initialized = True``); ``False`` при исключении."""
        ...

    @abstractmethod
    def shutdown(self) -> bool:
        """Остановить все воркеры (``stop_all_workers``) и сбросить ``is_initialized``; ``False`` при исключении."""
        ...

    # ---- Создание и управление ----

    @abstractmethod
    def create_worker(
        self,
        worker_name: str,
        target: Callable,
        config: Any,
        auto_start: bool = False,
    ) -> bool:
        """Создать воркер (поток не стартует) и зарегистрировать; ``True`` при успехе.

        ``config`` — ``ThreadConfig`` или dict (dict десериализуется через ``ThreadConfig.from_dict``).
        ``False``, если имя занято или зависимость (``config.dependencies``) не зарегистрирована
        либо, при ``auto_start``, не запущена. Результат пишется в лог."""
        ...

    @abstractmethod
    def start_worker(self, worker_name: str) -> bool:
        """Запустить воркер; ``True`` — жив ровно один поток воркера и он не остановлен.

        ``False`` — воркера нет в реестре или старт отклонён.

        Если прежний поток ещё жив, а воркер не в ``RUNNING`` с невзведённым ``stop_event``
        (``STOPPING`` после неудачной остановки, окно авто-рестарта, поток дорабатывает) — ``False``:
        новый поток над живым не создаётся, статус не меняется; повторить вызов позже. Мёртвый поток —
        всегда новый поток, даже при залипшем статусе ``RUNNING``. Таблица A/B/C — ``IWorkerLifecycle.start_worker``,
        ADR-WRK-007."""
        ...

    @abstractmethod
    def stop_worker(self, worker_name: str, timeout: float = 5.0) -> bool:
        """Остановить воркер, дождавшись завершения потока до ``timeout`` секунд.

        ``True`` — поток завершён (статус ``STOPPED``); ``False`` — воркера нет или поток жив
        после ``timeout`` (статус остаётся ``STOPPING``). Воркер остаётся в реестре."""
        ...

    @abstractmethod
    def restart_worker(self, worker_name: str, timeout: float = 5.0) -> bool:
        """Остановить (если ``RUNNING``) и запустить воркер заново.

        ``False``, если воркера нет или остановка не удалась за ``timeout`` (новый поток не создаётся)."""
        ...

    @abstractmethod
    def remove_worker(self, worker_name: str, timeout: float = 5.0) -> bool:
        """Остановить воркер И убрать из реестра (в отличие от stop_worker).

        Выравнивание контракта под уже существующий публичный метод WorkerManager
        (GUI-delete); не новая возможность. Потребитель — WorkerPoolExecutor
        (chain-пул), пересоздающий воркеров при resize/shutdown без коллизии имён.
        """
        ...

    @abstractmethod
    def pause_worker(self, worker_name: str) -> bool:
        """Поставить воркер на паузу (взвести ``pause_event``); ``False``, если воркера нет.

        Поток не останавливается; пауза действует на следующей проверке в цикле воркера."""
        ...

    @abstractmethod
    def resume_worker(self, worker_name: str) -> bool:
        """Снять паузу воркера (сбросить ``pause_event``); ``False``, если воркера нет."""
        ...

    @abstractmethod
    def drain_worker(self, worker_name: str, *, timeout: float = 5.0, poll: float = 0.005) -> bool:
        """Ф7 G.8: пауза + дождаться завершения текущего кадра (drain перед detach/stop)."""
        ...

    @abstractmethod
    def drain_and_remove(self, worker_name: str, *, timeout: float = 5.0) -> bool:
        """Ф7 G.8: полная последовательность drain→(detach)→stop снятия воркера."""
        ...

    # ---- Групповые операции ----

    @abstractmethod
    def start_all_workers(self) -> None:
        """Запустить все зарегистрированные воркеры (``start_worker`` для каждого)."""
        ...

    @abstractmethod
    def stop_all_workers(self) -> None:
        """Остановить все воркеры параллельно: сначала сигнал всем, затем join с общим дедлайном.

        Реализация ``WorkerManager`` принимает необязательный ``timeout`` (по умолчанию 5.0 с) —
        общий на всех, а не на каждого. Статус каждого воркера по итогу — ``STOPPED`` безусловно,
        даже если поток жив после дедлайна (в отличие от ``stop_worker``)."""
        ...

    @abstractmethod
    def pause_all_workers(self, exclude_system: bool = True) -> None:
        """Поставить на паузу все воркеры.

        При ``exclude_system=True`` воркеры типа ``WorkerType.SYSTEM`` (например heartbeat) пропускаются."""
        ...

    @abstractmethod
    def resume_all_workers(self, exclude_system: bool = True) -> None:
        """Снять паузу со всех воркеров; при ``exclude_system=True`` SYSTEM-воркеры пропускаются."""
        ...

    # ---- Мониторинг ----

    @abstractmethod
    def get_worker_status(self, worker_name: str) -> Optional[Dict]:
        """Статус воркера как dict или ``None``, если воркера нет.

        Ключи: ``name``, ``status``, ``priority``, ``protected``, ``worker_type``, ``execution_mode``,
        ``is_alive``, ``restart_count``, ``last_error``, ``metrics``.
        Если ``target`` — метод объекта с ``get_cycle_metrics()``, его dict добавляется в ответ."""
        ...

    @abstractmethod
    def get_all_workers_status(self) -> Dict[str, Dict]:
        """Словарь ``имя → get_worker_status(имя)`` по всем зарегистрированным воркерам."""
        ...

    @abstractmethod
    def get_worker_metrics(self, worker_name: str) -> Optional[Dict]:
        """Метрики воркера как dict или ``None``, если воркера нет.

        Ключи: ``total_runtime``, ``last_run_duration``, ``successful_runs``, ``failed_runs``,
        ``restart_count``, ``avg_run_time``, ``start_time``, ``uptime``."""
        ...

    @abstractmethod
    def is_worker_running(self, worker_name: str) -> bool:
        """``True``, если воркер зарегистрирован и его статус ``RUNNING``."""
        ...

    @abstractmethod
    def has_worker(self, worker_name: str) -> bool:
        """``True``, если воркер с таким именем зарегистрирован."""
        ...

    @abstractmethod
    def list_workers(self, worker_type: Optional[WorkerType] = None) -> List[str]:
        """Имена воркеров; при заданном ``worker_type`` — только этого типа, иначе все."""
        ...

    # ---- Статистика ----

    @abstractmethod
    def get_stats(self) -> Dict[str, Any]:
        """Статистика менеджера: базовая (``BaseManager.get_stats``) плюс ``workers_count``, ``system_workers``,
        ``application_workers``, ``running_workers`` и ``workers_status`` (статусы всех воркеров)."""
        ...


# Публичный контракт модуля (Ф8 H.1 / NEW-10): перечислен явно, чтобы
# случайный top-level импорт не становился частью API.
__all__ = [
    "WorkerStatus",
    "WorkerType",
    "IWorkerRegistry",
    "IWorkerLifecycle",
    "IWorkerManager",
    "OrderedExecutor",
    "IExecutorRegistry",
    "IExecutorManager",
]
