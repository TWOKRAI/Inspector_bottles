"""DeviceManager — центральный менеджер устройств (Р5 плана device-hub).

CRUD реестра + lifecycle (connect/disconnect) + dispatch (call) + describe.
Наследует BaseManager + ObservableMixin (правило владельца).

Драйверы создаются лениво фабриками видов. Фабрики по умолчанию — из таблицы видов (``kinds.DEFAULT_KINDS``,
параметр ``kinds``); ``register_driver_factory(kind, factory)`` — шов прямого использования менеджера (тесты).

publish_cb — инъекция конструктора: ``(path, dict) -> None``.
В тестах — фейк; в продакшене — state-публикация.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from multiprocess_framework.modules.base_manager import BaseManager, ObservableMixin
from multiprocess_framework.modules.base_manager.interfaces import IHandle, ScopeClosedError
from multiprocess_framework.modules.logger_module import get_std_logger

from Services.device_hub.drivers.base import PAUSE_OPS
from Services.device_hub.drivers.robot_driver_v2.texts import TEXT_PARKING
from Services.device_hub.errors import (
    DeviceHubError,
    DeviceNotFoundError,
    RegisterTransportUnavailable,
    RegistryIntegrityError,
)
from Services.device_hub.kinds import DEFAULT_KINDS, DeviceKind, DriverContext
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.registry.store import RegistryStore
from Services.device_hub.robot_data_ops import STORE_ERRORS, run_op, store_error_for_operator
from Services.device_hub.spi import SAFE_STOP_CODES, DeviceDriver

if TYPE_CHECKING:
    from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
    from Services.device_hub.robot_data_ops import RobotDataStore

logger = get_std_logger(__name__)

# Срок рассылки стопа, если request_stop_all() позван без срока (не из плагина), с
_STOP_ALL_DEFAULT_S = 2.5
# Номер потока рассылки стопа: имя ``stop-<id>-<k>`` уникально в области
_STOP_SEQ = itertools.count(1)
_STOP_SEQ_LOCK = threading.Lock()

# robot_park_all (T5.3e.5a): срок park по умолчанию и его диапазон, с
_PARK_ALL_DEFAULT_S = 30.0
_PARK_ALL_MIN_S = 1.0
_PARK_ALL_MAX_S = 32.0
# Запас срока ожидания: тик 0,5 с + длительность — срок park замечает первый тик после него
_PARK_ALL_GRACE_S = 1.5
# После should_stop: ответ ≤ 1,0 с от хука (окно join исполнителя ≈ 3 с не съедается)
_PARK_ALL_STOP_GRACE_S = 0.5
# Срез ожидания одного робота: задержка реакции на should_stop (0,2 + 0,5 < 1,0)
_PARK_ALL_SLICE_S = 0.2
_TEXT_PARK_ALL_HUB_STOPPING = "идёт остановка хаба"
_TEXT_PARK_ALL_BAD_TIMEOUT = "timeout_s: число от 1 до 32"
_TEXT_PARK_ALL_NOT_DONE = "основная остановка не выполнена: "
# skipped с этими причинами — не провал команды (робот не v2 или без связи — park ему не нужен)
_PARK_ALL_OK_SKIPS = frozenset({"not_connected", "not_v2"})

# safe_stop_all (F1t): срок по умолчанию и его диапазон, с; после should_stop ответ не позже now + 0,5 с
_SAFE_STOP_DEFAULT_S = 30.0
_SAFE_STOP_MIN_S = 1.0
_SAFE_STOP_MAX_S = 32.0
_SAFE_STOP_STOP_GRACE_S = 0.5
# Срез ожидания потоков общего запуска: задержка реакции на should_stop
_THREADS_SLICE_S = 0.2
# Коды записей прибора — из spi.SAFE_STOP_CODES (код оттуда пропал — ошибка импорта, а не тихий чужой код)
_SAFE_STOP_ERROR = "device.safe_stop.error"
_SAFE_STOP_DEADLINE = "device.safe_stop.deadline"
if not {_SAFE_STOP_ERROR, _SAFE_STOP_DEADLINE} <= SAFE_STOP_CODES.keys():  # pragma: no cover
    raise ImportError("device_hub: кодов safe_stop нет в spi.SAFE_STOP_CODES")
_TEXT_SAFE_STOP_NOT_DONE = "безопасная остановка не выполнена: "
_TEXT_SAFE_STOP_BAD_REPLY = "негодный ответ"
_TEXT_SAFE_STOP_NO_REPLY = "нет ответа к сроку"
_TEXT_SAFE_STOP_NO_REASON = "драйвер не назвал причину"


def _run_marked(job: Callable[[], None], exited: threading.Event) -> None:
    """Тело потока общего запуска: задание, затем отметка выхода (её ждёт ``_run_threads``)."""
    try:
        job()
    finally:
        exited.set()


class _SafeStopRun:
    """Идущий вызов ``safe_stop`` одного драйвера (F1t): повторный ``safe_stop_all`` ждёт его итог, второго нет."""

    __slots__ = ("done", "driver", "outcome")

    def __init__(self, driver: DeviceDriver) -> None:
        self.driver = driver  # ссылка держит объект: id(driver) — ключ записи — не переиспользуется, пока она есть
        self.done = threading.Event()
        self.outcome: dict = {}


def _next_stop_k() -> int:
    with _STOP_SEQ_LOCK:
        return next(_STOP_SEQ)


class DeviceManager(BaseManager, ObservableMixin):
    """Менеджер устройств: CRUD + lifecycle + dispatch.

    Args:
        store:      RegistryStore для персистентности, либо ``None`` — реестр чисто
                    in-memory (источник истины — рецепт, план device-tree-recipe
                    Фаза B; полное удаление файлового стора — Фаза E + ADR-DH-007).
        publish_cb: Callback публикации ``(path, data_dict) -> None``.
        spawn:      ``(target, *, name) -> IHandle`` — ``IScope.spawn`` области плагина (T5.3a); получает драйвер
                    робота v2 (его потоки живут в этой области) и рассылка стопа ``request_stop_all``. ``None`` —
                    робот ``delta_v2`` не создаётся (``RuntimeError`` фабрики), драйверы v1 работают как прежде.
        robot_store: Единственное на процесс ``RobotDataStore`` данных робота v2 (T5.3c): им пользуется ``robot_data``;
                    ``None`` — ``robot_data`` отвечает отказом «хранилище данных робота не задано».
        driver_options: ``{kind | (kind, protocol): {имя: значение}}`` — именованные аргументы конструктора драйверов,
                    создаваемых таблицей видов (шов тестов: у робота v2 — ``client_factory`` по ключу
                    ``("robot", "delta_v2")``). Ключ ``kind`` — все протоколы вида; ключ ``(kind, protocol)`` — только
                    записи с этим протоколом, его опции перекрывают видовые. ``None`` — без опций (прод). Неизвестная
                    драйверу опция — ``TypeError`` его конструктора при создании.
        kinds:      Таблица видов (``Services/device_hub/kinds.py``): фабрики драйверов по умолчанию; допустимый вид
                    записи — вид с фабрикой. По умолчанию ``DEFAULT_KINDS``; повтор вида — ``ValueError``.
        conn_cb:    ``(dev_id, conn) -> None`` — единственный писатель факта соединения менеджера (``connect`` /
                    ``disconnect`` / каскад носителя). ``None`` — прежняя публикация ``publish_cb`` по пути
                    ``devices.state.<id>.conn`` со словарём ``{"conn": conn}`` (ADR-DH-015).
    """

    def __init__(
        self,
        store: RegistryStore | None,
        publish_cb: Callable[[str, dict], None] | None = None,
        *,
        spawn: Callable[..., Any] | None = None,
        robot_store: RobotDataStore | None = None,
        driver_options: Mapping[str | tuple[str, str], Mapping[str, Any]] | None = None,
        kinds: Sequence[DeviceKind] = DEFAULT_KINDS,
        conn_cb: Callable[[str, str], None] | None = None,
    ) -> None:
        BaseManager.__init__(self, manager_name="device_manager")
        ObservableMixin.__init__(self)
        self._store = store
        self._publish = publish_cb or (lambda _p, _d: None)
        # Умолчание остаётся на self._publish: подмена его тела на self._conn дала бы бесконечную рекурсию
        self._conn = conn_cb or (lambda dev_id, conn: self._publish(f"devices.state.{dev_id}.conn", {"conn": conn}))
        self._spawn = spawn
        self._robot_store = robot_store
        # Ключ — вид (все протоколы) или (вид, протокол)
        self._driver_options: dict[str | tuple[str, str], dict[str, Any]] = {
            key: dict(opts) for key, opts in (driver_options or {}).items()
        }
        self._stop_deadline: float | None = None  # срок первого request_stop_all (фаза 1 остановки)
        # Стоп из хука процесса (C-60.b): потоки, запущенные request_stop_all_begin и ещё не дождавшиеся (None — begin
        # не было); сами объекты драйверов, которым стоп уже ушёл (членство по ``is``: remove + upsert того же id в окне
        # создают новый объект); замок begin — повтор хука с разных потоков (всё тело begin под ним)
        self._stop_handles: list[IHandle] | None = None
        self._stop_served: list[DeviceDriver] = []
        self._stop_begin_lock = threading.Lock()

        # pause_all: устройства с ещё идущим стопом, уже отмеченные в лог негодные params.pause_action; замок —
        # только на эти поля и на результаты вызова, без IO
        self._pause_lock = threading.Lock()
        self._pause_inflight: set[str] = set()
        self._pause_warned: set[tuple[str, str]] = set()

        # safe_stop_all (F1t Д1а): свой учёт занятых приборов, _pause_inflight не трогается. Ключ — id(драйвера):
        # идущий вызов его safe_stop; замок — на это поле и на словари итогов вызовов, без IO
        self._safe_stop_lock = threading.Lock()
        self._safe_stop_runs: dict[int, _SafeStopRun] = {}

        # Реестр: id -> DeviceEntry
        self._entries: dict[str, DeviceEntry] = {}

        # Живые драйверы: id -> BaseDeviceDriver
        self._drivers: dict[str, DeviceDriver] = {}

        # RLock на _entries/_drivers: мутируются из командного потока
        # (upsert/remove) и supervisor (connect→_get_or_create_driver).
        # Короткие критические секции — НЕ держать на время connect-IO!
        self._registry_lock = threading.RLock()

        # Фабрики драйверов: kind -> callable(entry, protocol) -> driver
        self._factories: dict[str, DeviceKind | Callable] = {}

        # Фабрики по умолчанию — из таблицы видов
        self._register_kinds(kinds)

    # ------------------------------------------------------------------ #
    # BaseManager
    # ------------------------------------------------------------------ #

    def initialize(self) -> bool:
        """Загрузить реестр из store (store=None — пустой in-memory реестр)."""
        if self._store is not None:
            loaded = self._store.load()
            for e in loaded:  # все записи проверяются до первого присваивания: неизвестный вид — реестр пуст
                self._check_kind(e.kind)  # ValueError при загрузке, как до SPI.c1b
            for e in loaded:
                self._entries[e.id] = e
        self.is_initialized = True
        return True

    def request_stop_all(self, deadline: float | None = None) -> None:
        """Фаза 1 остановки (T5.3a К1, T5.3 круг 2): стоп-запрос всем драйверам с ``request_stop`` ПАРАЛЛЕЛЬНО.

        ``deadline`` — абсолютный срок по ``time.monotonic()`` (None — сейчас + ``_STOP_ALL_DEFAULT_S``); он же уходит
        каждому драйверу. Каждый драйвер — свой поток из ``spawn`` (``stop-<id>-<k>``): молчащий робот не задерживает
        стоп соседа. Ожидание потоков — до общего срока; не вышедший поток виден в отчёте закрытия его записи.
        Драйверы v1 и прочих kind метода ``request_stop`` не имеют — не трогаются. Не бросает. Отказ ``spawn``
        (область закрыта — второй вызов после ``scope.close``; любое исключение) — стоп этому роботу идёт в
        вызывающем потоке (fail-closed), следующие роботы не пропускаются; лишней записи нет — её отсекает защёлка
        драйвера. Исключение одного драйвера логируется.
        Без ``spawn`` (менеджер без области: роботов ``delta_v2`` нет) — вызовы по очереди в этом потоке.

        После ``request_stop_all_begin`` (стоп из хука процесса): потоки хука только дожидаются, повторного стопа нет;
        драйверам, появившимся после ``begin``, стоп запускается СНАЧАЛА (зависший сосед не задерживает запись
        позднему роботу), затем ждутся все потоки; поздним уходит срок этого вызова.
        """
        with self._registry_lock:
            if deadline is None:  # повторный вызов без срока (фаза 4 через _on_shutdown) — срок первого вызова
                deadline = (
                    self._stop_deadline if self._stop_deadline is not None else time.monotonic() + _STOP_ALL_DEFAULT_S
                )
            if self._stop_deadline is None:
                self._stop_deadline = deadline
            handles = self._stop_handles
            self._stop_handles = [] if handles is not None else None  # забраны: повторный вызов их не ждёт
            drivers = list(self._drivers.items())
        if handles is None:  # begin не было: прежний путь
            self._stop_wait(self._stop_start(drivers, deadline), deadline)
            return
        with self._registry_lock:
            late = [(dev_id, drv) for dev_id, drv in drivers if not any(drv is served for served in self._stop_served)]
            self._stop_served.extend(drv for _dev_id, drv in late)
        late_handles = self._stop_start(late, deadline)  # сначала запустить поздним, потом ждать всех
        self._stop_wait([*handles, *late_handles], deadline)

    def request_stop_all_begin(self, deadline: float) -> None:
        """Фаза 1 остановки из хука процесса (C-60.b): запустить стоп-запрос всем драйверам, НЕ дожидаясь потоков.

        Pre: ``deadline`` — абсолютный срок по ``time.monotonic()``; он же уходит каждому драйверу и защёлкивается как
        срок остановки (``request_stop_all`` после ``begin`` берёт его же).
        Post: возврат без ожидания потоков стопа; не бросает (исключение драйвера — в лог); повторный вызов, в том
        числе с другого потока, — без действия (тело под замком, стоп каждому роботу уходит один раз); потоки
        дожидается ``request_stop_all``. При отказе ``spawn`` стоп этому роботу идёт в вызывающем потоке
        (fail-closed) — тогда возврат не раньше конца этого вызова драйвера (до срока).
        """
        with self._stop_begin_lock:
            if self._stop_handles is not None:
                return
            with self._registry_lock:
                if self._stop_deadline is None:
                    self._stop_deadline = deadline
                drivers = list(self._drivers.items())
            handles = self._stop_start(drivers, deadline)
            # В конце: упавший begin оставляет поле None — request_stop_all идёт прежним путём
            with self._registry_lock:
                self._stop_served = [drv for _dev_id, drv in drivers]
                self._stop_handles = handles

    def _stop_start(self, drivers: list[tuple[str, DeviceDriver]], deadline: float) -> list[IHandle]:
        """Запустить стоп-запрос драйверам ``drivers`` с ``stop_aware``; вернуть потоки (без ``spawn`` — ``[]``)."""
        targets: list[tuple[str, Callable[..., object]]] = []
        for dev_id, drv in drivers:
            # Отбор — внутри try на драйвер: флаг stop_aware без метода request_stop (AttributeError) или сбойное
            # свойство одного драйвера пишется в лог, соседи стоп получают
            try:
                if drv.stop_aware:
                    targets.append((dev_id, drv.request_stop))
            except Exception:
                logger.exception(f"device_hub: стоп-запрос {dev_id!r} не прошёл")
        if self._spawn is None:
            for dev_id, request in targets:
                self._stop_one(dev_id, request, deadline)
            return []
        handles: list[IHandle] = []
        inline: list[tuple[str, Callable[..., object]]] = []  # spawn отказал: стоп этим роботам — в этом потоке
        for dev_id, request in targets:
            name = f"stop-{dev_id}-{_next_stop_k()}"
            try:
                handles.append(self._spawn(lambda _ev, d=dev_id, r=request: self._stop_one(d, r, deadline), name=name))
            except Exception as exc:  # ScopeClosedError (второй вызов после scope.close) и любой отказ spawn
                inline.append((dev_id, request))
                if len(inline) == 1:
                    text = f"device_hub: поток стоп-запроса не запущен ({type(exc).__name__}) — стоп идёт в этом потоке"
                    (logger.debug if isinstance(exc, ScopeClosedError) else logger.warning)(text)
        for dev_id, request in inline:  # fail-closed: отказ spawn не лишает робота стопа (защёлка — в драйвере)
            self._stop_one(dev_id, request, deadline)
        return handles

    @staticmethod
    def _stop_wait(handles: list[IHandle], deadline: float) -> None:
        """Дождаться потоков стопа до общего срока ``deadline``; не вышедший поток — в лог."""
        for handle in handles:
            try:
                report = handle.close(max(0.0, deadline - time.monotonic()))
            except Exception:
                logger.exception("device_hub: запись потока стоп-запроса не закрыта")
                continue
            if report.survivors:
                logger.warning(f"device_hub: поток стоп-запроса не вышел к сроку: {list(report.survivors)}")

    @staticmethod
    def _stop_one(dev_id: str, request: Callable[..., object], deadline: float) -> None:
        try:
            request(deadline)
        except Exception:
            logger.exception(f"device_hub: стоп-запрос {dev_id!r} не прошёл")

    # ------------------------------------------------------------------ #
    # Пауза: действие паузы каждому устройству параллельно (ADR-DH-015)
    # ------------------------------------------------------------------ #

    def pause_all(self, deadline: float, skip: frozenset[str] = frozenset()) -> dict[str, dict]:
        """Действие паузы (``pause_action``) всем устройствам реестра ПАРАЛЛЕЛЬНО до общего срока ``deadline``.

        Pre: ``deadline`` — абсолютный срок по ``time.monotonic()``; ``skip`` — id, которым стоп уже ушёл
        (плагин device_hub не передаёт с 2026-11-20, ADR-PH-004 п.4; контракт заморожен).
        Post: по одному результату на запись реестра (ключ — id), копия под замком:
        ``{"status": "ok", "op": op}``; ``{"status": "skipped", "reason": "not_connected" | "already_stopped" |
        "no_pause_action"}``; ``{"status": "error", "op": op, "message": ...}`` (ответ не ``ok``, исключение, срок
        — ``"нет ответа к сроку"``, предыдущий стоп того же устройства ещё идёт — ``"предыдущий стоп ещё идёт"``;
        сбой отбора устройства — ``op == ""``, соседи идут дальше). Не бросает.
        Действие — ``pause_action`` класса драйвера (читается ``getattr``: способность не входит в Protocol), либо
        годное ``params.pause_action`` записи: ``{"op": <из PAUSE_OPS, с immediate=True в OP_SPECS>, "args": dict}``;
        негодное — действие драйвера и одна WARNING на значение. Каждому — свой поток из ``spawn``
        (``pause-<id>-<k>``): медленный робот не задерживает ленту. Без ``spawn`` и при его отказе вызовы идут в
        этом потоке после запуска остальных — срок на этом пути не соблюдается (как у ``request_stop_all``).
        Поток, не вышедший к сроку, остаётся в ``_pause_inflight`` до своего выхода; его поздний итог возвращённый
        словарь не меняет. Не трогает ``request_stop_all``, ``_shutdown`` и очереди драйверов.
        """
        results: dict[str, dict] = {}
        targets: list[tuple[str, str, dict]] = []
        for entry in self.snapshot_registry():
            dev_id = entry.id
            try:
                picked = self._pause_pick(entry, skip)
                if isinstance(picked, dict):
                    results[dev_id] = picked
                    continue
                op, args = picked
                with self._pause_lock:
                    busy = dev_id in self._pause_inflight
                    if not busy:
                        self._pause_inflight.add(dev_id)
                if busy:
                    results[dev_id] = {"status": "error", "op": op, "message": "предыдущий стоп ещё идёт"}
                else:
                    targets.append((dev_id, op, args))
            except Exception as exc:
                logger.exception(f"device_hub: отбор паузы {dev_id!r} не прошёл")
                results[dev_id] = {"status": "error", "op": "", "message": f"{type(exc).__name__}: {exc}"}

        jobs = [
            (dev_id, lambda d=dev_id, o=op, a=args: self._pause_one(d, o, a, results, deadline))
            for dev_id, op, args in targets
        ]
        # Без spawn или отказ spawn: fail-closed, вызов в этом потоке — остановка не пропускается
        self._run_threads(
            jobs,
            deadline,
            prefix="pause",
            what="паузы",
            refused=lambda _d, job, _e: job(),
            note="пауза идёт в этом потоке",
        )
        with self._pause_lock:
            # Поздний поток пишет в ``results`` и после возврата, но вернулась копия: защита — копия под замком
            for dev_id, op, _args in targets:
                results.setdefault(dev_id, {"status": "error", "op": op, "message": "нет ответа к сроку"})
            return dict(results)

    def _pause_pick(self, entry: DeviceEntry, skip: frozenset[str]) -> tuple[str, dict] | dict:
        """Отбор устройства для паузы: ``(op, args)`` — слать; ``dict`` — готовый результат ``skipped``."""
        dev_id = entry.id
        driver = self.get_driver(dev_id)
        if driver is None:
            return {"status": "skipped", "reason": "not_connected"}
        if not driver.is_connected:
            # F1b, Д14: ПЧ, который хотят подключённым, получает стоп и без связи (ответ честно скажет, записан ли).
            # Эта ветка раньше Д7: отбор как у подключённого. Без флага — Д7, иначе как раньше.
            # Флаги читаются как ``driver.<имя> is True`` (образец ``disconnect_pending``): атрибуты класса базы, а
            # ``getattr`` к драйверу в менеджере запрещён сторожем ``test_no_duck_typing_on_drivers``.
            choice = self._pause_choice(entry, driver) if driver.stop_without_link is True else None
            if choice is not None and choice[0] == "stop":
                pass
            elif driver.stop_write_pending is True:
                # Д7: стоп уже пытались записать и не смогли — пауза не подтверждается (раньше ``skip``)
                return {"status": "error", "op": "stop", "message": driver.stop_unconfirmed_text or ""}
            else:
                return {"status": "skipped", "reason": "not_connected"}
        if dev_id in skip:
            return {"status": "skipped", "reason": "already_stopped"}
        action = self._pause_choice(entry, driver)
        if action is None:
            return {"status": "skipped", "reason": "no_pause_action"}
        return action

    def _pause_choice(self, entry: DeviceEntry, driver: Any) -> tuple[str, dict] | None:
        """Действие паузы прибора: годное ``params.pause_action``, иначе ``pause_action`` драйвера; ``None`` — нет."""
        dev_id = entry.id
        cls = type(driver)
        action = getattr(cls, "pause_action", None)
        override = (getattr(entry, "params", None) or {}).get("pause_action")
        if override is not None:
            valid = self._pause_override(override, cls)
            if valid is not None:
                action = valid
            else:
                with self._pause_lock:
                    first = (dev_id, repr(override)) not in self._pause_warned
                    self._pause_warned.add((dev_id, repr(override)))
                if first:
                    logger.warning(f"device_hub: {dev_id}: params.pause_action негоден — взято действие драйвера")
        return action

    @staticmethod
    def _pause_override(override: Any, driver_cls: type) -> tuple[str, dict] | None:
        """Годное ``params.pause_action`` -> ``(op, args)``; негодное -> ``None``.

        Годно: ``dict``; ``op`` — ``str`` из ``PAUSE_OPS``; в ``OP_SPECS`` драйвера есть операция с этим именем и
        ``immediate is True``; ``args`` — ``None`` или ``dict``. Аргументы по существу проверяет драйвер.
        """
        if not isinstance(override, dict):
            return None
        op = override.get("op")
        args = override.get("args")
        if not isinstance(op, str) or op not in PAUSE_OPS or not (args is None or isinstance(args, dict)):
            return None
        specs = getattr(driver_cls, "OP_SPECS", ())
        if not any(spec.name == op and spec.immediate is True for spec in specs):
            return None
        return op, args or {}

    def _pause_one(
        self, dev_id: str, op: str, args: dict, results: dict[str, dict], deadline: float = float("inf")
    ) -> None:
        """Одна команда паузы устройству (поток ``pause-<id>-<k>`` или вызывающий поток); итог — в ``results``."""
        try:
            driver = self.get_driver(dev_id)
            if op == "stop" and driver is not None and driver.stop_without_link is True:
                # Д14: ``call`` отказывает неподключённому — стоп ПЧ идёт мимо него (это же закрывает обрыв
                # между отбором и вызовом); ответ драйвера честно говорит, записан ли стоп
                reply = driver.call(op, dict(args))
            else:
                reply = self.call(dev_id, op, dict(args))  # копия: dict внутри ClassVar общий, драйвер вправе менять
            if (
                isinstance(reply, dict)
                and reply.get("status") == "ok"
                and driver is not None
                and driver is self.get_driver(dev_id)
                and reply.get("echo", driver.pause_requires_echo is not True) is True
                and reply.get("deferred", False) is False
            ):
                outcome = {"status": "ok", "op": op}
            else:
                outcome = {"status": "error", "op": op, "message": repr(reply)}
        except Exception as exc:
            outcome = {"status": "error", "op": op, "message": f"{type(exc).__name__}: {exc}"}
        with self._pause_lock:
            if time.monotonic() > deadline:
                outcome = {"status": "error", "op": op, "message": "нет ответа к сроку"}
            results[dev_id] = outcome
            self._pause_inflight.discard(dev_id)

    def _run_threads(
        self,
        jobs: Sequence[tuple[str, Callable[[], None]]],
        deadline: float,
        *,
        prefix: str,
        what: str,
        refused: Callable[[str, Callable[[], None], Exception | None], None],
        note: str,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        """Общий запуск ``pause_all`` и ``safe_stop_all`` (F1t Д1а): поток ``spawn`` на задание, ожидание до срока.

        Pre: ``jobs`` — ``(id, задание)``, задание не бросает; ``deadline`` — абсолютный ``time.monotonic()``.
        Post: каждому заданию — поток ``<prefix>-<id>-<k>``. Без ``spawn`` или при его отказе задание потоком не идёт:
        ``refused(id, задание, исключение | None)`` зовётся в этом потоке после запуска остальных (пауза исполняет
        задание сама, безопасная остановка пишет отказ); первый отказ — одна строка лога «поток <what> не запущен
        (<тип>) — <note>». Возврат — когда вышли все потоки или наступил срок; ``should_stop()`` стал истинен в
        ожидании -> срок ``min(deadline, now + 0.5)`` (опрос не реже раза в 0,2 с). Затем запись каждого потока
        закрывается остатком срока; не вышедший к сроку — одна WARNING со списком путей. Учёта занятых приборов здесь
        нет: он свой у каждой операции.
        """
        handles: list[IHandle] = []
        exits: list[threading.Event] = []
        not_started: list[tuple[str, Callable[[], None], Exception | None]] = []
        for dev_id, job in jobs:
            if self._spawn is None:
                not_started.append((dev_id, job, None))
                continue
            exited = threading.Event()
            try:
                handles.append(
                    self._spawn(
                        lambda _ev, j=job, e=exited: _run_marked(j, e), name=f"{prefix}-{dev_id}-{_next_stop_k()}"
                    )
                )
            except Exception as exc:  # ScopeClosedError (область закрыта) и любой отказ spawn
                not_started.append((dev_id, job, exc))
                if len(not_started) == 1:
                    text = f"device_hub: поток {what} не запущен ({type(exc).__name__}) — {note}"
                    (logger.debug if isinstance(exc, ScopeClosedError) else logger.warning)(text)
                continue
            exits.append(exited)
        for dev_id, job, exc in not_started:
            refused(dev_id, job, exc)
        cut = should_stop is None
        while True:
            now = time.monotonic()
            if not cut and should_stop is not None and should_stop():
                cut = True
                deadline = min(deadline, now + _SAFE_STOP_STOP_GRACE_S)
            waiting = next((exited for exited in exits if not exited.is_set()), None)
            if waiting is None or now >= deadline:
                break
            waiting.wait(min(_THREADS_SLICE_S, deadline - now))
        for handle in handles:
            try:
                report = handle.close(max(0.0, deadline - time.monotonic()))
            except Exception:
                logger.exception(f"device_hub: запись потока {what} не закрыта")
                continue
            if report.survivors:
                logger.warning(f"device_hub: поток {what} не вышел к сроку: {list(report.survivors)}")

    # ------------------------------------------------------------------ #
    # Безопасная остановка: safe_stop каждому подключённому прибору параллельно (F1t, design §8в)
    # ------------------------------------------------------------------ #

    def safe_stop_all(
        self,
        timeout_s: object = _SAFE_STOP_DEFAULT_S,
        *,
        stopped: Callable[[str], bool] = lambda _id: False,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> dict:
        """``safe_stop`` всех подключённых приборов ПАРАЛЛЕЛЬНО с одним общим сроком (команда ``device_safe_stop_all``).

        Pre: зовёт поток исполнителя команды (вызов блокирующий). ``stopped(id)`` — истинно, если СТОП этого прибора
        принят после общей команды; ``should_stop()`` — истинно, если хаб останавливается.
        Post: не бросает. Отказы без касания приборов: ``timeout_s`` — ``bool``, не число или вне ``[1, 32]`` (и NaN)
        -> ``{"status": "error", "message": "timeout_s: число от 1 до 32"}``; ``should_stop()`` на входе ->
        ``{"status": "error", "message": "идёт остановка хаба"}``. Иначе ``deadline = monotonic() + timeout_s`` — один
        на всех; берутся приборы с драйвером и ``is_connected``; каждому свой поток, в нём по порядку:
        ``stopped(id)`` -> ``{"status": "skipped", "reason": "stopped"}``, ``safe_stop`` не зовётся;
        ``safe_stop(deadline)`` -> ``None`` — ``{"status": "skipped", "reason": "no_safe_stop"}``,
        dict со ``status`` ``ok``/``error`` — как есть; исключение или негодный ответ ->
        ``{"status": "error", "code": "device.safe_stop.error", "message": ...}``; поток не
        вернулся к сроку ответа -> код ``device.safe_stop.deadline``. ``should_stop()`` стал истинен в ожидании -> срок
        ответа ``min(deadline, now + 0.5)``. Нет ``spawn`` или он отказал -> драйвер НЕ зовётся (по очереди нельзя),
        запись ``device.safe_stop.error``. Драйвер, чей ``safe_stop`` ещё идёт с прошлого вызова, параллельно не
        зовётся: вызов ждёт его итог до своего срока; итог ``deadline`` при своём сроке впереди — один свой вызов после
        него (``_safe_stop_driver``). Поздний итог потока возвращённый словарь не меняет: наружу — копия под замком.

        Ответ: ``{"status": "ok" | "error", "devices": {<id>: запись}}``, id по возрастанию; ``"error"`` — есть запись
        ``error`` или ``skipped/stopped``, тогда ещё ``message`` и ``error`` =
        ``"безопасная остановка не выполнена: <id>, <id>"`` и по одной WARNING на прибор с id и кодом или причиной.
        Приборов нет -> ``{"status": "ok", "devices": {}}``. ``_pause_inflight`` не читается и не пишется: зависший
        ``safe_stop`` не мешает паузе слать ``stop``.
        """
        try:
            return self._safe_stop_all(timeout_s, stopped, should_stop)
        except Exception as exc:  # no-health: страховка «не бросает» — ошибка уходит в ответ команды и в лог
            logger.exception("device_hub: safe_stop_all прерван")
            text = f"safe_stop_all: {type(exc).__name__}"
            return {"status": "error", "message": text, "error": text}

    def _safe_stop_all(self, t: object, stopped: Callable[[str], bool], should_stop: Callable[[], bool]) -> dict:
        """Тело ``safe_stop_all``: отказы -> общий запуск -> итог, записи по возрастанию id, WARNING."""
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not (_SAFE_STOP_MIN_S <= t <= _SAFE_STOP_MAX_S):
            return {"status": "error", "message": _TEXT_PARK_ALL_BAD_TIMEOUT}
        if should_stop():
            return {"status": "error", "message": _TEXT_PARK_ALL_HUB_STOPPING}
        deadline = time.monotonic() + float(t)
        with self._registry_lock:
            drivers = sorted(self._drivers.items(), key=lambda item: item[0])
        # Поздний поток пишет в results и после возврата, но наружу уходит копия, снятая под замком
        results: dict[str, dict] = {}
        jobs: list[tuple[str, Callable[[], None]]] = []
        for dev_id, drv in drivers:
            try:
                connected = drv.is_connected
            except Exception as exc:  # сбойное свойство одного драйвера: его запись, соседи идут дальше
                results[dev_id] = {"status": "error", "code": _SAFE_STOP_ERROR, "message": type(exc).__name__}
                continue
            if connected:
                jobs.append(
                    (dev_id, lambda d=dev_id, v=drv: self._safe_stop_job(d, v, deadline, stopped, should_stop, results))
                )

        def refused(dev_id: str, _job: Callable[[], None], exc: Exception | None) -> None:
            reason = type(exc).__name__ if exc is not None else "нет spawn"
            with self._safe_stop_lock:
                results[dev_id] = {
                    "status": "error",
                    "code": _SAFE_STOP_ERROR,
                    "message": f"поток не запущен: {reason}",
                }

        self._run_threads(
            jobs,
            deadline,
            prefix="safe-stop",
            what="безопасной остановки",
            refused=refused,
            note="прибор не вызван",
            should_stop=should_stop,
        )
        with self._safe_stop_lock:
            for dev_id, _job in jobs:
                results.setdefault(
                    dev_id, {"status": "error", "code": _SAFE_STOP_DEADLINE, "message": _TEXT_SAFE_STOP_NO_REPLY}
                )
            devices = {dev_id: dict(results[dev_id]) for dev_id in sorted(results)}
        failed: list[str] = []
        for dev_id, record in devices.items():
            if record.get("status") == "error":
                detail = record.get("code") or record.get("message")
            elif record.get("status") == "skipped" and record.get("reason") == "stopped":
                detail = "stopped"
            else:
                continue
            failed.append(dev_id)
            logger.warning(f"device_hub: безопасная остановка {dev_id} не выполнена: {detail}")
        answer: dict[str, Any] = {"status": "error" if failed else "ok", "devices": devices}
        if failed:
            answer["message"] = answer["error"] = _TEXT_SAFE_STOP_NOT_DONE + ", ".join(failed)
        return answer

    def _safe_stop_job(
        self,
        dev_id: str,
        drv: DeviceDriver,
        deadline: float,
        stopped: Callable[[str], bool],
        should_stop: Callable[[], bool],
        results: dict[str, dict],
    ) -> None:
        """Поток ``safe-stop-<id>-<k>``: исход одного прибора (Д1б) — в ``results`` (наружу уходит копия)."""
        try:
            if stopped(dev_id):
                outcome: dict = {"status": "skipped", "reason": "stopped"}
            else:
                outcome = self._safe_stop_driver(dev_id, drv, deadline, stopped, should_stop)
        except Exception as exc:  # исключение stopped: запись этого прибора, соседи идут дальше
            outcome = {"status": "error", "code": _SAFE_STOP_ERROR, "message": type(exc).__name__}
        with self._safe_stop_lock:
            results[dev_id] = outcome

    def _safe_stop_driver(
        self,
        dev_id: str,
        drv: DeviceDriver,
        deadline: float,
        stopped: Callable[[str], bool],
        should_stop: Callable[[], bool],
    ) -> dict:
        """``drv.safe_stop(deadline)`` -> запись прибора. Идущий вызов того же драйвера не повторяется: ждётся итог.

        Итог чужого вызова с кодом ``device.safe_stop.deadline`` (у него срок раньше) при своём сроке впереди — ровно
        один свой вызов, последовательно. Перед ним те же отказы, что и перед обычным: ``stopped(id)`` ->
        ``skipped/stopped``; ``should_stop()`` или свой срок вышел -> итог чужого вызова, драйвер не зовётся. Из
        нескольких ждавших вызов делает один — новый владелец записи ``_safe_stop_runs``, прочие ждут его итог. Итог
        повтора — как есть, даже снова ``deadline``. Прочие итоги чужого вызова берутся без повтора.
        """
        key = id(drv)
        retried = False
        while True:
            with self._safe_stop_lock:
                run = self._safe_stop_runs.get(key)
                joined = run is not None
                if run is None:
                    run = self._safe_stop_runs[key] = _SafeStopRun(drv)
            if not joined:
                return self._safe_stop_own(drv, deadline, run, key)
            if not run.done.wait(max(0.0, deadline - time.monotonic())):
                return {"status": "error", "code": _SAFE_STOP_DEADLINE, "message": _TEXT_SAFE_STOP_NO_REPLY}
            outcome = dict(run.outcome)
            if retried or outcome.get("code") != _SAFE_STOP_DEADLINE:
                return outcome
            if stopped(dev_id):
                return {"status": "skipped", "reason": "stopped"}
            if should_stop() or time.monotonic() >= deadline:
                return outcome
            retried = True  # следующий круг: стать владельцем и звать драйвер либо ждать того, кто стал

    def _safe_stop_own(self, drv: DeviceDriver, deadline: float, run: _SafeStopRun, key: int) -> dict:
        """Свой вызов ``drv.safe_stop(deadline)`` владельца записи ``run``: итог — в ``run``, запись снимается."""
        outcome: dict = {"status": "error", "code": _SAFE_STOP_ERROR, "message": "safe_stop прерван"}
        try:
            reply = drv.safe_stop(deadline)
            if reply is None:
                outcome = {"status": "skipped", "reason": "no_safe_stop"}
            elif isinstance(reply, dict) and reply.get("status") in ("ok", "error"):
                outcome = dict(reply)
                if outcome["status"] == "error":  # ревью п.4: без кода и причины WARNING писал бы None
                    outcome["code"] = outcome.get("code") or _SAFE_STOP_ERROR
                    outcome["message"] = outcome.get("message") or _TEXT_SAFE_STOP_NO_REASON
            else:
                outcome = {"status": "error", "code": _SAFE_STOP_ERROR, "message": _TEXT_SAFE_STOP_BAD_REPLY}
        except Exception as exc:  # no-health: исключение драйвера — его запись в ответе команды и WARNING
            outcome = {"status": "error", "code": _SAFE_STOP_ERROR, "message": type(exc).__name__}
        finally:
            run.outcome = outcome
            with self._safe_stop_lock:
                self._safe_stop_runs.pop(key, None)
            run.done.set()
        return dict(outcome)

    def _on_shutdown(self) -> bool:
        """Стоп-запрос всем, затем отключить все устройства и сохранить реестр."""
        self.request_stop_all()  # стоп робота уходит до любых ожиданий потоков
        with self._registry_lock:
            driver_ids = list(self._drivers)
        for dev_id in driver_ids:
            try:
                self.disconnect(dev_id)
            except Exception:
                logger.exception(f"device_hub: disconnect {dev_id!r} при остановке не прошёл")
        self._save()
        self.is_initialized = False
        return True

    # ------------------------------------------------------------------ #
    # Фабрики драйверов
    # ------------------------------------------------------------------ #

    def register_driver_factory(self, kind: str, factory: Callable) -> None:
        """Зарегистрировать фабрику драйвера для kind.

        Args:
            kind:    Тип устройства (``robot``, ``vfd``, ...).
            factory: ``(entry, protocol) -> BaseDeviceDriver``.

        Фабрику нового вида регистрировать ДО ``initialize()``: вид записи реестра проверяется по фабрикам при загрузке.
        Шов прямого использования ``DeviceManager`` (тесты): процесс хаба создаёт менеджер в ``configure`` плагина и
        сразу зовёт ``initialize()``, его виды — таблица видов (``kinds.py``).
        """
        self._factories[kind] = factory

    def set_driver_options(self, kind: str, protocol: str | None = None, **options: Any) -> None:
        """Задать опции конструктора драйверов вида ``kind`` или только его протокола ``protocol`` (заменяют прежние
        опции того же ключа).

        ``protocol=None`` — опции всех протоколов вида; иначе — только записей с ``entry.protocol == protocol``, они
        перекрывают видовые по имени. Действует на драйверы, создаваемые ПОСЛЕ вызова: уже созданные не меняются.
        Опции получают только фабрики таблицы видов; неизвестная драйверу опция — ``TypeError`` его конструктора.
        Пустой вызов снимает опции ключа.
        """
        key: str | tuple[str, str] = kind if protocol is None else (kind, protocol)
        with self._registry_lock:
            if options:
                self._driver_options[key] = dict(options)
            else:
                self._driver_options.pop(key, None)

    def _options_for(self, kind: str, protocol: str) -> dict[str, Any]:
        """Опции конструктора драйвера записи: видовые, перекрытые опциями (вид, протокол); снимок под замком."""
        with self._registry_lock:
            return {**self._driver_options.get(kind, {}), **self._driver_options.get((kind, protocol), {})}

    def _check_kind(self, kind: str) -> None:
        """Вид допустим, если для него зарегистрирована фабрика драйвера (один источник истины, SPI.c1b)."""
        if kind not in self._factories:
            raise ValueError(f"DeviceEntry.kind {kind!r} не из {sorted(self._factories)}")

    def _register_kinds(self, kinds: Sequence[DeviceKind]) -> None:
        """Фабрики драйверов по умолчанию — из таблицы видов (``Services/device_hub/kinds.py``)."""
        for row in kinds:
            if row.kind in self._factories:
                raise ValueError(f"вид {row.kind!r} повторён в таблице видов")
            self._factories[row.kind] = row

    def _create_driver(self, factory: DeviceKind | Callable, entry: DeviceEntry, proto: Any) -> DeviceDriver:
        if not isinstance(factory, DeviceKind):
            return factory(entry, proto)
        ctx = DriverContext(
            publish=self._publish,
            spawn=self._spawn,
            robot_store=self._robot_store,
            options=self._options_for(entry.kind, entry.protocol),
            resolve_device=self._get_driver,
        )
        return factory.create(entry, proto, ctx)

    # ------------------------------------------------------------------ #
    # CRUD реестра
    # ------------------------------------------------------------------ #

    def list_devices(self) -> list[dict]:
        """Список всех устройств реестра (dict-формат)."""
        return [e.to_dict() for e in self.snapshot_registry()]

    def get(self, dev_id: str) -> DeviceEntry:
        """Получить запись устройства по id.

        Raises:
            DeviceNotFoundError: Устройство не найдено.
        """
        with self._registry_lock:
            entry = self._entries.get(dev_id)
        if entry is None:
            raise DeviceNotFoundError(f"Устройство {dev_id!r} не найдено")
        return entry

    # ------------------------------------------------------------------ #
    # Публичный snapshot-API реестра (M-race-1)
    # ------------------------------------------------------------------ #
    #
    # Единственный потокобезопасный способ читать реестр/драйверы ИЗВНЕ
    # менеджера (плагин, supervisor, per-device tick-воркеры). Прямой обход
    # приваток (`._entries.values()`, `._drivers.get`) из другого потока при
    # параллельном upsert/remove даёт `RuntimeError: dictionary changed size
    # during iteration` либо полу-удалённое состояние. Гейт
    # `Plugins/hub/device_hub/tests/test_no_private_access.py` держит прод-код
    # плагина чистым от прямого доступа к приваткам менеджера.
    #
    # Контракт: методы возвращают КОПИЮ верхнего уровня под локом (shallow) —
    # защищают от мутации словаря, НО НЕ от мутации самого DeviceEntry/драйвера.

    def snapshot_registry(self) -> list[DeviceEntry]:
        """Снимок всех записей реестра под локом (shallow-копия значений)."""
        with self._registry_lock:
            return list(self._entries.values())

    def get_driver(self, dev_id: str) -> DeviceDriver | None:
        """Живой драйвер по id под локом (``None`` если ещё не создан)."""
        with self._registry_lock:
            return self._drivers.get(dev_id)

    def connected_ids(self) -> list[str]:
        """ID подключённых устройств (по ``driver.is_connected``).

        Ссылки на драйверы снимаются под локом; сам ``is_connected`` (чтение
        флага) вычисляется ВНЕ лока — критическая секция максимально короткая.
        """
        with self._registry_lock:
            drivers = list(self._drivers.items())
        return [dev_id for dev_id, drv in drivers if drv.is_connected]

    def device_count(self) -> int:
        """Число записей в реестре (под локом)."""
        with self._registry_lock:
            return len(self._entries)

    def connected_count(self) -> int:
        """Число подключённых устройств (по ``is_connected``)."""
        return len(self.connected_ids())

    def upsert(
        self,
        entry_dict: dict,
        origin: str | None = None,
    ) -> DeviceEntry:
        """Создать или обновить устройство (merge-семантика).

        При обновлении: ручные name/enabled НЕ затираются рецептом, если
        рецепт их не задаёт ЯВНО (ключ отсутствует в entry_dict).
        origin проставляется если передан.

        н4 ревью Fable: исправлена мёртвая ветка — старая проверка
        ``key in ("name","enabled") and key not in entry_dict`` невыполнима
        (итерация по entry_dict.items() гарантирует key in entry_dict).
        Теперь: при recipe-origin храним множество _явно_ переданных ключей
        и пропускаем name/enabled, которых НЕТ в исходном dict.

        Args:
            entry_dict: Dict с полями DeviceEntry (обязательно id, kind).
            origin:     Источник (``manual`` / ``recipe:<slug>``).

        Returns:
            Обновлённый DeviceEntry.
        """
        dev_id = entry_dict.get("id", "")
        existing = self._entries.get(dev_id)

        if existing is not None:
            # Merge: новые данные поверх старых, но name/enabled только
            # если ЯВНО заданы в entry_dict (ключ присутствует).
            # Множество ключей entry_dict — источник истины «явно задано».
            explicit_keys = set(entry_dict.keys())
            merged = existing.to_dict()
            for key, value in entry_dict.items():
                if key in ("name", "enabled") and key not in explicit_keys:
                    # Невозможная ветка (safety), но семантика ясна
                    continue  # pragma: no cover
                merged[key] = value
            # Защита: name/enabled НЕ затираются, если рецепт их не указал
            for protected_key in ("name", "enabled"):
                if protected_key not in explicit_keys:
                    merged[protected_key] = getattr(existing, protected_key)
            if origin is not None:
                merged["origin"] = origin
            entry = DeviceEntry.from_dict(merged)
        else:
            if origin is not None:
                entry_dict = {**entry_dict, "origin": origin}
            entry = DeviceEntry.from_dict(entry_dict)
        self._check_kind(entry.kind)

        with self._registry_lock:
            self._entries[entry.id] = entry
        self._save()
        self._publish(f"devices.registry.{entry.id}", entry.to_dict())
        return entry

    def remove(self, dev_id: str) -> None:
        """Удалить устройство из реестра.

        ADR-DH-004: удаление носителя при живых bridge-зависимых ЗАБЛОКИРОВАНО
        (RegistryIntegrityError). Решение: блокировка, НЕ каскад.

        Raises:
            DeviceNotFoundError: Устройство не найдено.
            RegistryIntegrityError: Есть зависимые bridge-устройства.
        """
        with self._registry_lock:
            if dev_id not in self._entries:
                raise DeviceNotFoundError(f"Устройство {dev_id!r} не найдено")

            # Проверка: есть ли bridge-зависимые
            dependents = [
                e.id
                for e in self._entries.values()
                if e.transport.get("type") == "bridge" and e.transport.get("bridge") == dev_id
            ]
            if dependents:
                raise RegistryIntegrityError(
                    f"Нельзя удалить устройство {dev_id!r}: от него зависят "
                    f"bridge-устройства: {dependents}. Удалите зависимые сначала."
                )

        # Отключить драйвер если есть (ВНЕ lock — IO)
        if dev_id in self._drivers:
            try:
                self.disconnect(dev_id)
            except Exception:
                pass

        with self._registry_lock:
            self._entries.pop(dev_id, None)
            self._drivers.pop(dev_id, None)
        self._save()
        self._publish(f"devices.registry.{dev_id}", {})

    # ------------------------------------------------------------------ #
    # Lifecycle: connect / disconnect
    # ------------------------------------------------------------------ #

    def connect(self, dev_id: str) -> bool:
        """Подключить устройство (синхронно — async-обёртку даёт плагин Фазы 2).

        Bridge-устройство: connect требует connected-носителя.

        Raises:
            DeviceNotFoundError: Устройство не найдено.
            DeviceHubError: Носитель bridge не подключён.
        """
        entry = self.get(dev_id)
        try:
            driver = self._get_or_create_driver(entry)
        except STORE_ERRORS as exc:
            # OSError не у робота v2 -> None: пробрасываем; у робота v2 путь диска и имя файла — в лог, в last_error —
            # константа (robot_data_ops.store_error_for_operator)
            translated = store_error_for_operator(exc, dev_id, entry.protocol, log=logger)
            if translated is None:
                raise
            exc = translated
            # Ошибка данных или конфига оператора (битый params.yaml, плохой robot_params, недопустимый id) с постоянным
            # текстом: оператор видит причину в last_error; health не трогаем, исключение из менеджера не выходит
            self._publish(f"devices.state.{dev_id}.last_error", str(exc))
            self._conn(dev_id, "error")
            return False

        # Bridge: проверить connected-носителя
        if entry.transport.get("type") == "bridge":
            bridge_id = entry.transport.get("bridge", "")
            carrier = self.get_driver(bridge_id)
            if carrier is None or not carrier.is_connected:
                raise DeviceHubError(
                    f"Устройство {dev_id!r}: носитель {bridge_id!r} не подключён. Подключите носителя сначала."
                )

        ok = driver.connect()
        # C-29 (В3): connect, прерванный «Отключить», — не ошибка (`is True`: подмены MagicMock дают истинный объект)
        aborted = not ok and driver.disconnect_pending is True
        conn = "connected" if ok else ("disconnecting" if aborted else "error")
        self._conn(dev_id, conn)
        return ok

    def disconnect(self, dev_id: str) -> None:
        """Отключить устройство.

        Disconnect носителя -> зависимые bridge-драйверы переводятся в degraded.

        Raises:
            DeviceNotFoundError: Устройство не найдено.
        """
        with self._registry_lock:
            exists = dev_id in self._entries
        if not exists:
            raise DeviceNotFoundError(f"Устройство {dev_id!r} не найдено")

        driver = self.get_driver(dev_id)
        if driver is not None:
            driver.disconnect()
            self._conn(dev_id, "disconnected")

        # Cascade degraded для зависимых bridge-устройств (итерация по снапшоту —
        # реестр может мутироваться параллельно; сам disconnect-IO вне лока).
        for e in self.snapshot_registry():
            if e.transport.get("type") == "bridge" and e.transport.get("bridge") == dev_id:
                # Сбой одного зависимого не лишает деградации остальных (А20)
                try:
                    dep_driver = self.get_driver(e.id)
                    if dep_driver is not None and dep_driver.set_degraded():
                        self._conn(e.id, "disconnected")
                except Exception:
                    logger.exception(f"device_hub: деградация зависимого {e.id!r} при отключении носителя не прошла")

    # ------------------------------------------------------------------ #
    # Dispatch: call
    # ------------------------------------------------------------------ #

    def call(self, dev_id: str, op: str, args: dict | None = None) -> dict:
        """Диспетчер: get driver -> driver.call(op, args).

        Ошибки -> {"status": "error", "message": ...}
        Успех — {"status": "ok", ...} (определяется драйвером).
        """
        args = args or {}
        try:
            entry = self.get(dev_id)
        except DeviceNotFoundError as exc:
            return {"status": "error", "message": str(exc)}

        driver = self.get_driver(dev_id)
        if driver is None or not driver.is_connected:
            # error= дублирует message для CommandManager-лога (он читает reason/error)
            msg = f"Устройство {dev_id!r} не подключено"
            result = {"status": "error", "message": msg, "error": msg}
            factory = self._factories.get(entry.kind)
            if driver is not None:
                specs = driver.OP_SPECS
            elif isinstance(factory, DeviceKind):
                try:
                    specs = factory.driver_class(entry.protocol).OP_SPECS
                except KeyError:
                    return result
            else:
                return result
            for spec in specs:
                if spec.name == op and spec.result_key and spec.result_key in args:
                    key = args[spec.result_key]
                    result.update(stage="refused", reason_code="device.not_connected")
                    result[spec.result_key] = key if isinstance(key, str) else ""
                    break
            return result

        return driver.call(op, args)

    def robot_data(self, dev_id: str, op: str, args: dict | None = None) -> dict:
        """Офлайн-данные робота v2 (путь О4 мимо ``call``): параметры, точки, СК, программы (T5.3c).

        Pre: устройство в реестре, ``kind == "robot"`` и ``protocol == "delta_v2"``, хранилище задано; связь с
        роботом не нужна. Операции — ``robot_data_ops.OPS``; запись требует ключ ``base_rev``.
        Post: успех -> ``{"status": "ok", ...}``. Ошибка -> ``{"status": "error", "message": <постоянный текст без
        входных значений>}``; ``RevisionConflict`` добавляет ``current_rev``; плохие аргументы — ``TEXT_BAD_ARGS``.
        ``OSError`` хранилища -> постоянный ``TEXT_STORE_ERROR``; полный текст ошибки (путь, имя) — в лог.
        """
        try:
            entry = self.get(dev_id)
        except DeviceNotFoundError as exc:
            return {"status": "error", "message": str(exc)}
        if entry.kind != "robot" or entry.protocol != "delta_v2":
            return {"status": "error", "message": "данные робота — только для протокола delta_v2"}
        if self._robot_store is None:
            return {"status": "error", "message": "хранилище данных робота не задано"}
        return run_op(self._robot_store, dev_id, op, args, entry.params, log=logger)

    def robot_park_all(self, args: dict, *, should_stop: Callable[[], bool] = lambda: False) -> dict:
        """Основная остановка всех роботов v2 реестра с итогом каждого в ответе (команда ``robot_park_all``, T5.3e.5a).

        Вызов: ``mgr.robot_park_all({})`` или ``mgr.robot_park_all({"timeout_s": 5.0}, should_stop=fn)``.
        ``args["timeout_s"]`` — срок park каждого робота и основа срока ожидания, по умолчанию ``30.0``; прочие
        ключи игнорируются. ``should_stop`` — без аргументов, ``True`` = процесс останавливается (хук
        ``request_stop`` плагина); опрашивается перед каждой отправкой и в ожидании (не реже раза в 0,2 с).

        Pre: нет; связь с роботами не нужна. Зовут из потока исполнителя команды (вызов блокирующий).
        Post: не бросает. Срок ожидания ``deadline = t0 + timeout_s + 1.5`` (``t0`` — вход в метод, реальное
        время); ответ не позже него плюс остаток одной идущей отправки ``park``. ``should_stop()`` стал истинным
        во время ожидания → ``deadline = min(deadline, now + 0.5)``.

        Отказы всей команды (роботы не тронуты, нового ``seq`` park нет), проверка в этом порядке:
            ``should_stop()`` истинен на входе → ``{"status": "error", "message": "идёт остановка хаба"}``;
            ``timeout_s`` — ``bool``, не ``int``/``float`` или вне ``[1.0, 32.0]`` →
            ``{"status": "error", "message": "timeout_s: число от 1 до 32"}``.

        Обход: записи реестра с ``kind == "robot"`` по возрастанию ``id`` (порядок отправки и ``message``).
        Признак v2 — ``entry.protocol == "delta_v2"`` из записи реестра (не из драйвера). Сначала park всем: каждому
        v2 со связью по очереди ``drv.call("park", {"timeout_s": float(timeout_s)})`` на драйвере из
        ``get_driver(id)``; затем одно общее ожидание итогов всех принятых через ``drv.park_wait(seq, ...)`` срезами
        до ``deadline`` и завершающий проход без ожидания. Отправка последовательная: роботы паркуются параллельно,
        ждут одного срока. Робот для метода — запись реестра (``upsert``) плюс драйвер,
        который отдаёт ``get_driver(id)``; в тестах драйвер подставляется ``register_driver_factory("robot",
        factory)`` до ``initialize()``, связь — ``connect(id)`` / ``drv.is_connected``.

        Ответ::

            {"status": "ok" | "error", "timeout_s": float(t), "elapsed_s": float,   # 30.0 без ключа
             "robots": {<id>: R, ...}}            # при "error" ещё:
            "message": "основная остановка не выполнена: <id>, <id>"   # id по возрастанию, через ", "

        ``"ok"`` ⇔ у каждого ``R`` ``result == "done"`` либо ``result == "skipped"`` с ``reason`` из
        ``{"not_connected", "not_v2"}``; роботов нет → ``"ok"``, ``robots: {}``. В ``message`` — id всех прочих.
        ``R`` (по одному на каждого робота реестра):
            ``{"result": "done", "seq": k, "home": "moved" | "already", "elapsed_s": e}``;
            ``{"result": "failed", "seq": k, "step": s, "reason": r}`` — ``step``/``reason`` из терминала park;
            ``{"result": "timeout", "seq": k}`` — терминала нет к сроку ожидания (park робота идёт дальше);
            ``{"result": "skipped", "reason": "not_v2" | "not_connected" | "stopping" | "no_time"}`` — робот не
            тронут: ``not_v2`` — протокол не ``delta_v2`` (проверка до связи); ``not_connected`` — драйвера нет
            или ``is_connected`` ложен; ``stopping`` — ``should_stop()`` истинен перед его отправкой (ему и
            следующим, в фазе отправки); ``no_time`` — срок ожидания вышел до его отправки (отправки прежним
            роботам съели срок; ему и следующим);
            ``{"result": "refused", "message": m}`` — ``park`` отказал (кроме «park уже идёт»);
            ``{"result": "error", "message": f"{type(exc).__name__}: {exc}"}`` — исключение вызова.
        Присоединение: ``park`` отказал текстом «идёт основная остановка робота» (park оператора уже идёт) → хаб
        ждёт его ``seq`` (``drv.park_current_seq()``), в ``R`` ещё ``"joined": True``; присоединённый park живёт
        по своему сроку, хаб ждёт только свой (итог может быть ``timeout``).
        """
        t0 = time.monotonic()
        try:
            return self._park_all(args, should_stop, t0)
        except Exception as exc:  # no-health: страховка «не бросает» — ошибка уходит в ответ команды и в лог
            logger.exception("device_hub: robot_park_all прерван")
            return {"status": "error", "message": f"robot_park_all: {type(exc).__name__}: {exc}"}

    def _park_all(self, args: dict, should_stop: Callable[[], bool], t0: float) -> dict:
        """Тело ``robot_park_all``: отказы -> park всем по ``id`` -> общее ожидание -> завершающий проход."""
        if should_stop():
            return {"status": "error", "message": _TEXT_PARK_ALL_HUB_STOPPING}
        t = args.get("timeout_s", _PARK_ALL_DEFAULT_S)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not (_PARK_ALL_MIN_S <= t <= _PARK_ALL_MAX_S):
            return {"status": "error", "message": _TEXT_PARK_ALL_BAD_TIMEOUT}
        timeout_s = float(t)
        deadline = t0 + timeout_s + _PARK_ALL_GRACE_S
        robots: dict[str, dict] = {}
        # Ждущие: (id, драйвер, seq, присоединён) — драйвер тот же, что получил park (device_upsert между ними
        # увёл бы seq к другому автомату)
        pending: list[tuple[str, RobotDriverV2, int, bool]] = []
        stopped = False
        cut: str | None = None
        entries = sorted((e for e in self.snapshot_registry() if e.kind == "robot"), key=lambda e: e.id)
        for entry in entries:
            if entry.protocol != "delta_v2":
                robots[entry.id] = {"result": "skipped", "reason": "not_v2"}
                continue
            drv = self.get_driver(entry.id)
            if drv is None or not drv.is_connected:
                robots[entry.id] = {"result": "skipped", "reason": "not_connected"}
                continue
            if cut is None:
                now = time.monotonic()
                if should_stop():
                    cut, stopped = "stopping", True
                    deadline = min(deadline, now + _PARK_ALL_STOP_GRACE_S)
                elif now >= deadline:
                    cut = "no_time"
            if cut is not None:
                robots[entry.id] = {"result": "skipped", "reason": cut}
                continue
            robot = cast("RobotDriverV2", drv)
            try:
                reply = robot.call("park", {"timeout_s": timeout_s})
                if reply.get("accepted") is True:
                    pending.append((entry.id, robot, int(reply["seq"]), False))
                elif reply.get("message") == TEXT_PARKING:
                    pending.append((entry.id, robot, robot.park_current_seq(), True))
                else:
                    robots[entry.id] = {"result": "refused", "message": reply.get("message")}
            except Exception as exc:  # no-health: исключение одного робота — его исход в ответе, соседи идут дальше
                robots[entry.id] = {"result": "error", "message": f"{type(exc).__name__}: {exc}"}

        while pending and time.monotonic() < deadline:
            for item in list(pending):
                now = time.monotonic()
                if not stopped and should_stop():
                    stopped = True
                    deadline = min(deadline, now + _PARK_ALL_STOP_GRACE_S)
                left = deadline - now
                if left <= 0:
                    break
                if self._park_all_poll(item, min(_PARK_ALL_SLICE_S, left), robots):
                    pending.remove(item)
        for item in pending:  # завершающий проход: итог, поставленный в чужом срезе после опроса робота
            if not self._park_all_poll(item, 0.0, robots):
                robots[item[0]] = {"result": "timeout", "seq": item[2]}

        robots = {dev_id: robots[dev_id] for dev_id in sorted(robots)}
        failed = [
            dev_id
            for dev_id, r in robots.items()
            if not (r["result"] == "done" or (r["result"] == "skipped" and r["reason"] in _PARK_ALL_OK_SKIPS))
        ]
        answer: dict[str, Any] = {
            "status": "error" if failed else "ok",
            "timeout_s": timeout_s,
            "elapsed_s": time.monotonic() - t0,
            "robots": robots,
        }
        if failed:
            answer["message"] = _TEXT_PARK_ALL_NOT_DONE + ", ".join(failed)
        return answer

    @staticmethod
    def _park_all_poll(item: tuple[str, RobotDriverV2, int, bool], timeout_s: float, robots: dict[str, dict]) -> bool:
        """Один срез ожидания робота: итог (или исключение) записан в ``robots`` -> True; итога нет -> False."""
        dev_id, robot, seq, joined = item
        try:
            value = robot.park_wait(seq, timeout_s)
        except Exception as exc:  # no-health: исход робота в ответе, ожидание соседей идёт дальше
            robots[dev_id] = {"result": "error", "message": f"{type(exc).__name__}: {exc}"}
            return True
        if value is None:
            return False
        if value.get("state") == "done":
            r: dict[str, Any] = {
                "result": "done",
                "seq": seq,
                "home": value.get("home"),
                "elapsed_s": value.get("elapsed_s"),
            }
        else:
            r = {"result": "failed", "seq": seq, "step": value.get("step"), "reason": value.get("reason")}
        if joined:
            r["joined"] = True
        robots[dev_id] = r
        return True

    # ------------------------------------------------------------------ #
    # Describe / protocols / read/write registers
    # ------------------------------------------------------------------ #

    def describe(self, dev_id: str) -> dict:
        """Описание устройства: entry + protocol meta + conn + stats.

        Returns:
            {"entry": ..., "protocol": {name: RegisterMeta.to_dict()},
             "conn": ..., "stats": ...}
        """
        entry = self.get(dev_id)
        driver = self.get_driver(dev_id)

        result: dict[str, Any] = {
            "entry": entry.to_dict(),
            "protocol": {},
            "conn": "disconnected",
            "stats": {},
        }

        if driver is not None:
            result["conn"] = "connected" if driver.is_connected else "disconnected"
            result["stats"] = driver.stats
            if driver.protocol is not None and hasattr(driver.protocol, "meta"):
                result["protocol"] = {name: meta.to_dict() for name, meta in driver.protocol.meta.items()}

        return result

    def protocols(self, kind: str | None = None) -> dict[str, dict]:
        """Список доступных протоколов: {name: {kind, description}}.

        Использует find_protocols + load_protocol из Services/modbus.
        """
        from Services.modbus import find_protocols, load_protocol

        result: dict[str, dict] = {}
        for name, path in find_protocols(kind).items():
            try:
                proto = load_protocol(path)
                result[name] = {
                    "kind": proto.kind,
                    "description": proto.description,
                }
            except Exception:
                pass  # пропускаем битые протоколы
        return result

    def read_register(self, dev_id: str, name: str) -> dict:
        """Универсальное чтение регистра через RegisterMap.

        Валидация: access не может быть 'w' (write-only).
        """
        driver = self._get_connected_driver(dev_id)
        if driver.protocol is None:
            return {"status": "error", "message": f"Устройство {dev_id!r} без протокола"}

        meta = driver.protocol.meta.get(name)
        if meta is None:
            return {"status": "error", "message": f"Регистр {name!r} не найден в протоколе"}
        if meta.access == "w":
            return {"status": "error", "message": f"Регистр {name!r} доступен только на запись"}

        try:
            transport = self._register_transport(driver)
            val = driver.protocol.register_map.read(transport, name)
            return {"status": "ok", "name": name, "value": val}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def write_registers(self, dev_id: str, values: dict) -> dict:
        """Универсальная запись регистров с валидацией access/min/max из meta.

        Args:
            dev_id: ID устройства.
            values: {name: value, ...}
        """
        # Д2 (T5.3c): регистры робота v2 пишут только команды robot_*; отказ не зависит от связи (до проверки драйвера)
        if self.get(dev_id).protocol == "delta_v2":
            return {"status": "error", "message": "запись регистров робота v2 — только командами robot_*"}
        driver = self._get_connected_driver(dev_id)
        if driver.protocol is None:
            return {"status": "error", "message": f"Устройство {dev_id!r} без протокола"}

        # Валидация
        for name, value in values.items():
            meta = driver.protocol.meta.get(name)
            if meta is None:
                return {"status": "error", "message": f"Регистр {name!r} не найден"}
            if meta.access == "r":
                return {"status": "error", "message": f"Регистр {name!r} доступен только на чтение"}
            if meta.min is not None and float(value) < meta.min:
                return {"status": "error", "message": f"{name}={value} < min={meta.min}"}
            if meta.max is not None and float(value) > meta.max:
                return {"status": "error", "message": f"{name}={value} > max={meta.max}"}

        try:
            transport = self._register_transport(driver)
            ops = driver.protocol.register_map.write_ops(values)
            transport.transaction(ops)
            return {"status": "ok", "written": list(values.keys())}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    # ------------------------------------------------------------------ #
    # Служебное
    # ------------------------------------------------------------------ #

    @staticmethod
    def _register_transport(driver: DeviceDriver) -> Any:
        """Транспорт регистров драйвера (``driver.transport``); нет — ``RegisterTransportUnavailable``."""
        transport = driver.transport
        if transport is None:
            raise RegisterTransportUnavailable(driver.entry.id)
        return transport

    def _get_driver(self, dev_id: str) -> DeviceDriver | None:
        """Получить драйвер по id (для resolve_device в VfdDriver и transports).

        Внутренний алиас публичного :meth:`get_driver` (лукап под локом).
        """
        return self.get_driver(dev_id)

    def _get_connected_driver(self, dev_id: str) -> DeviceDriver:
        """Получить подключённый драйвер; raise при ошибке."""
        self.get(dev_id)  # проверка существования (DeviceNotFoundError)
        driver = self.get_driver(dev_id)
        if driver is None or not driver.is_connected:
            raise DeviceHubError(f"Устройство {dev_id!r} не подключено")
        return driver

    def _get_or_create_driver(self, entry: DeviceEntry) -> DeviceDriver:
        """Получить или лениво создать драйвер (потокобезопасно)."""
        with self._registry_lock:
            driver = self._drivers.get(entry.id)
            if driver is not None:
                return driver

        factory = self._factories.get(entry.kind)
        if factory is None:
            raise DeviceHubError(
                f"Нет фабрики драйвера для kind={entry.kind!r}. Зарегистрируйте через register_driver_factory()."
            )

        # Загрузить протокол если указан (ВНЕ lock — может быть IO)
        protocol = None
        if entry.protocol:
            protocol = self._load_protocol(entry.protocol)

        driver = self._create_driver(factory, entry, protocol)
        with self._registry_lock:
            # Double-check: другой поток мог создать
            existing = self._drivers.get(entry.id)
            if existing is not None:
                return existing
            self._drivers[entry.id] = driver
        return driver

    def _load_protocol(self, name: str) -> Any:
        """Загрузить протокол по имени."""
        from Services.modbus import find_protocols, load_protocol

        all_protos = find_protocols()
        path = all_protos.get(name)
        if path is None:
            return None
        return load_protocol(path)

    def _save(self) -> None:
        """Сохранить реестр в store (под lock — атомарная запись не thread-safe).

        store=None — no-op (in-memory реестр, источник истины — рецепт).
        """
        if self._store is None:
            return
        with self._registry_lock:
            self._store.save(list(self._entries.values()))
