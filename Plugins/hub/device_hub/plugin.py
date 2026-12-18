"""DeviceHubPlugin — always-on плагин процесса devices.

Командный контракт (Р7): все именованные команды — однострочные алиасы над
DeviceManager; логика НЕ расползается по плагину.

Контракт исполнения (Б2): device_connect/device_disconnect — асинхронные
(ответ сразу, TCP-connect в supervisor-воркере). Быстрые register-операции
(2–50 мс) допустимы в командном потоке. Блокирующее >100 мс — в воркере.

State-пути (Р8):
    devices.registry.<id>       = {id, name, kind, ...}
    devices.state.<id>.conn     = "disconnected"|"connecting"|"connected"|"error"
    devices.state.<id>.status   = kind-специфика + quality + ts
    devices.state.<id>.stats    = {tx_ok, tx_err, ...}
    devices.state.<id>.last_error = str
"""

from __future__ import annotations

import os
import queue
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.state_store_module.core.freshness import FRESH_KEY, stamp
from multiprocess_framework.modules.base_manager.interfaces import CloseReport, IScope
from multiprocess_framework.modules.error_module.interfaces import SubsystemStartFailed
from multiprocess_framework.modules.process_module.health import LinkState, check_action
from multiprocess_framework.modules.process_module.plugins import (
    ExecutionMode,
    PluginContext,
    PluginState,
    ProcessModulePlugin,
    ThreadConfig,
    register_plugin,
)

from Services.device_hub import DeviceHubError
from pydantic import ValidationError
from Services.device_hub.manager import DeviceManager
from Services.device_hub.registry.entry import DeviceEntry, camera_key
from Services.device_hub.drivers.camera_mirror_driver import NO_OWNER, camera_error
from Services.device_hub.registry.store import RegistryStore
from Services.device_hub.link_state import from_hub_conn
from Services.device_hub.kinds import DEFAULT_KINDS, DeviceKind, command_sources
from Services.device_hub.spi import STOP_UNCONFIRMED_CODE, OpSource, OpSpec, command_table
from Services.robot_comm.store import RobotDataStore

from .registers import DeviceHubRegisters
from .camera_owners import CameraOwners
from .operation_audit import OperationAudit, _is_ok
from .operation_barrier import DEVICE_IO as _DEVICE_IO
from .operation_publisher import OperationPublisher
from .device_change import HubChange

# Корень проекта — для резолва относительных путей.
# <repo>/Plugins/hub/device_hub/plugin.py: [0]=device_hub, [1]=hub, [2]=Plugins, [3]=<repo> (как segmentation/plugin.py)
_PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Бюджет корня области потоков хаба, с (О8): окно ``work`` процесса 3.0 с минус запас 0.5 с
_SCOPE_BUDGET_S = 2.5
# Исполнители процесса: общий на команды приборов (с меткой паузы) и отдельный на стоп-команды
_DEVICE_STOP = "device_stop"
# Срок остановки плагина (T5.3 круг 2): бюджет 3,0 с минус запас 0,5 с на фазу 4 и отчёт
_SHUTDOWN_BUDGET_S = 3.0
_SHUTDOWN_MARGIN_S = 0.5
# Постоянный текст инцидента «поток области не вышел за срок» (R8: без входных значений)
TEXT_SCOPE_SURVIVED = "поток области хаба не вышел за срок"
TEXT_STOP_UNCONFIRMED = "стоп не подтверждён роботом"
# Постоянные тексты хуков run-state (R8: без входных значений)
TEXT_STATE_UNAVAILABLE = "device_hub: состояние устройств недоступно"
TEXT_PAUSE_FAILED = "pause: сбой останова устройств"
# Часы плагина: возраст связи. Модульное имя — точка подмены в тестах; срок ``pause_all`` берёт
# ``time.monotonic()`` (часы менеджера)
_clock = time.monotonic
# Срок обхода ``pause_all``, с: строго меньше замка сверки оркестратора ``_SHUTDOWN_LOCK_SEC`` = 2,0
# (``plugin_orchestrator``): ``shutdown`` не ждёт хук дольше
_PAUSE_BUDGET_S = 1.5
# Подряд исключений ``drv.tick`` при живой связи, после которых связь «ошибка» без порога по времени
_TICK_FAILS_LIMIT = 3
_KEYED_DEVICE_COMMANDS = frozenset(
    {"device_read", "device_write", "hik_open", "hik_close", "hik_get_params", "hik_set_params"}
)


_JOURNAL = OperationAudit.journal_name
# Усечение ненадёжных строк записи: прибор (id из ввода) — 256; задание, вход, отправитель — 128; причина — 256
_WHO_MAX = 128
# Имя наблюдателя ``CommandManager`` и тег регистрации: отказы ДО обработчика уходят в тот же журнал по тегу
_OBSERVER_NAME = "device_hub"
# Операции без связи, не относящиеся к стоп-классу (журнал обмена); прочие операции ``needs_link=False`` — СТОП
_EXCHANGE_LOG_OPS = ("exchange_log_get", "exchange_log_set")
# Строки ``robots`` ответа ``robot_park_all`` несут ``result``, а не ``status``. Не отказ: ``done`` и ``skipped`` с
# причиной из этого набора — дубль ``_PARK_ALL_OK_SKIPS`` менеджера (``Services/device_hub/manager.py``, приватное: не
# импортируется); прочее (``failed``, ``timeout``, ``refused``, ``error``, ``skipped/no_time``, ``skipped/stopping``) —
# отказ, как у менеджера (``status: error``). Строки ``devices`` ``safe_stop_all`` — по ``status``
_PARK_ALL_OK_SKIPS = ("not_connected", "not_v2")


def _entry_failed(row: Any) -> bool:
    """Строка ответа общей команды — отказ: ``status: error`` или ``result`` не ``done`` / не ``skipped`` из набора."""
    if not isinstance(row, dict):
        return False
    if row.get("status") == "error":
        return True
    result = row.get("result")
    if result is None:  # строка ``devices`` (``status``), не ``robots``
        return False
    return not (result == "done" or (result == "skipped" and row.get("reason") in _PARK_ALL_OK_SKIPS))


# Метаданные регистрации команд прибора: ``full`` — наблюдатель видит ``received`` (источник ``origin``/``author``)
_OBSERVE_META: dict[str, str] = {"observe": "full", "observe_tag": _JOURNAL}
# Маршрут данных робота: пары записей нет, но отказ до обработчика (``key_missing`` и др.) попадает в журнал по тегу
_OBSERVE_TAG_ONLY: dict[str, str] = {"observe_tag": _JOURNAL}
# Пара «вход, отправитель, повтор СТОП» команды без наблюдателя (прямой вызов, наблюдатели выключены)
_SYSTEM_PAIR: tuple[str, str, bool] = ("system", "", False)

# Коды ``reason_code`` записей хаба (F3): ``merge_codes(FRAMEWORK_CODES, SAFE_STOP_CODES, HUB_COMMAND_CODES)``
# не бросает.
# Перенос в ``Services/device_hub/spi.py`` — отдельная задача (файл вне 4.1)
HUB_COMMAND_CODES: dict[str, str] = {
    "device.id_required": "в команде нет device_id",
    "device.not_found": "прибора нет в реестре",
    "device.kind_mismatch": "вид прибора не тот, что ждёт команда",
    "device.not_connected": "прибор не подключён, драйвер не вызван",
    "device.driver_missing": "драйвера прибора нет (его не создавали), журнал обмена недоступен",
    "device.call_failed": "принятая команда закончилась ошибкой: исключение или ответ без годного кода",
    "device.safe_stop.incomplete": "безопасная остановка не подтверждена: у прибора неподтверждённый стоп или ошибка",
    STOP_UNCONFIRMED_CODE: "стоп не подтверждён: запись не прошла, состояние «стоп ждёт записи»",
}

# Пара «вход, отправитель, повтор» текущей команды: кладёт наблюдатель на ``received`` (поток обработчика), забирает
# первая строка ``cmd_*``. Модульный (а не атрибут экземпляра): колбэк и ``_take_origin`` не читают состояния плагина
_ORIGIN_LOCAL = threading.local()


def _origin_observer(phase: str, ctx: dict) -> None:
    """Наблюдатель ``CommandManager``: ``received`` команды прибора -> пара «вход, отправитель, повтор» в потоке.

    ``received`` зовётся на том же потоке, что обработчик. ``finished`` очищает пару как страховку: следующая команда
    потока без своего ``received`` получает ``origin == "system"``. Значения — только из сообщения (``ctx``), не из
    ``data``. Чужие команды (тег не наш) пары не ставят. Не бросает: ``ctx`` без нужных ключей — пустые значения.
    """
    if phase == "finished":
        _ORIGIN_LOCAL.pair = None
        return
    if phase != "received" or ctx.get("tag") != _JOURNAL:
        return
    origin = ctx.get("origin")
    sender = ctx.get("sender")
    _ORIGIN_LOCAL.pair = (
        (origin if isinstance(origin, str) and origin else "system")[:_WHO_MAX],
        (sender if isinstance(sender, str) else "")[:_WHO_MAX],
        ctx.get("preempt_repeat") is True,
    )


def _conn_of(drv: Any, snapshot: dict | None) -> str:
    """Факт соединения по драйверу: ``connected`` | ``error`` (``quality == "bad"``) | ``failed`` | ``disconnected``.

    ``snapshot`` — итог последнего успешного ``drv.tick`` или ``None`` (такт бросил). Чтение ``drv.is_connected``
    может бросить — исключение у вызывающего.
    """
    if (snapshot or {}).get("owner_conflict") is True:
        return "error"
    if drv.is_connected:
        return "error" if (snapshot or {}).get("quality") == "bad" else "connected"
    if drv.reconnect_exhausted:
        # Драйвер исчерпал попытки и «сдался» — ждёт ручного «Подключить». Отдельное состояние для GUI (не спам)
        return "failed"
    return "disconnected"


class ScopeThreadSurvived(RuntimeError):
    """Поток области ``device_hub`` пережил срок закрытия (путь — в ``survivors`` инцидента)."""


def _resolve_registry_path(raw_path: str) -> Path:
    """Резолвить путь к реестру: абсолютный — как есть, относительный — от корня проекта.

    Приоритет: env INSPECTOR_DATA_DIR (если задан) → корень проекта.
    Паттерн аналогичен резолву db_path в telemetry_sink/database плагинах.
    """
    p = Path(raw_path)
    if p.is_absolute():
        return p
    data_dir = os.environ.get("INSPECTOR_DATA_DIR")
    if data_dir:
        # INSPECTOR_DATA_DIR указывает на каталог data/ — но registry_path
        # уже содержит data/ префикс, поэтому отрезаем его если совпадает
        base = Path(data_dir)
        if raw_path.startswith("data/") or raw_path.startswith("data\\"):
            return base.parent / raw_path
        return base / raw_path
    return _PROJECT_ROOT / raw_path


def _warn_legacy_registry(resolved: Path, legacy: Path, log_warning: Callable[[str], None]) -> None:
    """Одно предупреждение, если данных по новому пути нет, а по прежнему (над корнем проекта) есть.

    Ничего не копирует, не читает из ``legacy`` и не создаёт: перенос — руками владельца.
    Все проверки существования — под одним ``try``: ``OSError`` (например, ``PermissionError``) на любом пути
    не роняет ``configure``, а попадает в лог.
    """
    try:
        if resolved.exists() or (resolved.parent / "robot").exists():
            return
        if not (legacy.is_file() or (legacy.parent / "robot").is_dir()):
            return
    except OSError as exc:  # no-health: проверка прежнего места не критична для запуска
        log_warning(f"DeviceHubPlugin: проверка прежнего места реестра не удалась ({legacy.parent}): {exc!r}")
        return
    log_warning(
        f"DeviceHubPlugin: реестр устройств ожидается в {resolved}, но данные найдены по прежнему пути {legacy} "
        f"(каталог данных {legacy.parent}; корень проекта раньше считался на уровень выше); "
        "перенесите вручную, если это ваш реестр: "
        "devices.yaml и каталог robot/"
    )


@register_plugin(
    "device_hub",
    category="hub",
    description="Always-on хаб устройств: реестр, соединения, dispatch команд",
)
class DeviceHubPlugin(ProcessModulePlugin):
    """Always-on хаб устройств: CRUD реестра, lifecycle, dispatch."""

    name = "device_hub"
    category = "hub"
    thread_safe = False

    inputs = []
    outputs = []

    register_class = DeviceHubRegisters

    # Корень области потоков хаба (T5.3a): None до configure, после упавшего configure и после shutdown
    _scope: IScope | None = None
    # Защёлка остановки: supervisor не создаёт воркеры и не разбирает очередь connect (К1, р.2 п.7)
    _shutting_down = False
    # Таблица видов (Services/device_hub/kinds.py): фабрики драйверов менеджера и команды robot_* / vfd_* (55; ручные
    # robot_park_all и device_safe_stop_all — в commands).
    # Подкласс со своим device_kinds получает команды новых строк сам (__init_subclass__, install_kind_commands)
    device_kinds: tuple[DeviceKind, ...] = DEFAULT_KINDS
    # Команды из описаний операций: имя -> (источник, операция); заполняет install_op_commands (copy-on-write)
    _op_commands: dict[str, tuple[OpSource, OpSpec]] = {}

    # ------------------------------------------------------------------ #
    # Таблица команд (Р7): имя_команды -> имя_метода (+2 ручные: robot_park_all, device_safe_stop_all). Команды
    # robot_* / vfd_* (55)
    # генерирует install_op_commands
    # сразу после класса из OP_SPECS классов драйверов таблицы видов (command_sources(device_kinds)).
    # ------------------------------------------------------------------ #
    commands: dict[str, str] = {
        # Реестр
        "device_list": "cmd_device_list",
        "device_describe": "cmd_device_describe",
        "device_upsert": "cmd_device_upsert",
        "device_upsert_many": "cmd_device_upsert_many",
        "device_sync_set": "cmd_device_sync_set",
        "device_remove": "cmd_device_remove",
        "device_protocols": "cmd_device_protocols",
        # Соединение (асинхронные — Б2)
        "device_connect": "cmd_device_connect",
        "device_disconnect": "cmd_device_disconnect",
        # Основная остановка всех роботов v2: отдельный device_stop, снятие ждущих device_io
        "robot_park_all": "cmd_robot_park_all",
        # Безопасная остановка всех подключённых приборов (F1t, шаг pre_stop «Стоп»): device_stop, снятие device_io
        "device_safe_stop_all": "cmd_device_safe_stop_all",
        # Универсальные регистры
        "device_read": "cmd_device_read",
        "device_write": "cmd_device_write",
        "camera_owner": "cmd_camera_owner",
        "camera_read_params": "cmd_camera_read_params",
        "camera_list_devices": "cmd_camera_list_devices",
        # Legacy Hikvision commands
        "hik_enum": "cmd_hik_enum",
        "hik_open": "cmd_hik_open",
        "hik_close": "cmd_hik_close",
        "hik_get_params": "cmd_hik_get_params",
        "hik_set_params": "cmd_hik_set_params",
        "hik_release": "cmd_hik_release",
    }

    @classmethod
    def config_class(cls) -> type | None:
        """Явный config_class -> register_schema() резолвит register_bindings."""
        from .config import DeviceHubPluginConfig

        return DeviceHubPluginConfig

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Подкласс, задавший свой ``device_kinds``, получает команды новых строк таблицы видов; без своего
        ``device_kinds`` — команды родителя как есть (не перегенерируются)."""
        super().__init_subclass__(**kwargs)
        if "device_kinds" in cls.__dict__:
            install_kind_commands(cls)

    # ------------------------------------------------------------------ #
    # LIFECYCLE
    # ------------------------------------------------------------------ #

    def configure(self, ctx: PluginContext) -> None:
        """IDLE -> READY: открыть корень области потоков, создать DeviceManager, загрузить реестр, публикация.

        Упал код после ``open_scope`` — корень закрывается здесь же (фреймворк всё равно зовёт ``shutdown()``,
        он при ``self._scope is None`` ничего не делает).
        """
        # Снимок соединений и набор рецепта — ПЕРВЫМИ: ``DeviceManager`` ниже публикует через ``_publish_state``,
        # который пишет в снимок (иначе публикация изнутри менеджера дала бы AttributeError)
        # {id устройства: последнее опубликованное значение conn}; пишут несколько потоков одной записью по ключу
        self._operation_audit = OperationAudit(ctx)
        self._conn_snapshot: dict[str, str] = {}
        self._conn_lock = threading.Lock()
        self._tick_writers: dict[str, str] = {}
        self._conn_deliveries: dict[str, deque] = {}
        # Возраст связи (ADR-PH-004): момент (``_clock``) последнего УСПЕШНОГО ``drv.tick`` и порог
        # ``params.conn_stale_s`` устройства; пишет tick-воркер, читает ``readiness`` (``.get``, без замков)
        self._tick_ok_at: dict[str, float] = {}
        self._conn_stale_s: dict[str, float] = {}
        # Ссылка ставится до connected. Читатель готовности не захватывает замок реестра.
        self._cond_drivers: dict[str, Any] = {}
        self._cond_epochs: dict[str, object] = {}
        # Идёт ``pause()``: ``PAUSED`` оркестратор ставит только после возврата хука, а снимок готовности читает
        # причины раньше — в окне хука причина блокирует, как в паузе
        self._pausing = False
        # Устройства рецепта в порядке рецепта; перезаписывается целым кортежем (start, cmd_device_sync_set)
        self._recipe_ids: tuple[str, ...] = ()
        self._ctx = ctx
        self._change = HubChange(self, ctx)
        # Выжившие, о которых reporter уже сообщил в health (по пути): отчёты корня и ``handle.close`` повторяются
        self._scope_seen: set[str] = set()
        self._scope_seen_lock = threading.Lock()
        # Счётчики команд (commands_ok / commands_err / last_error): команды данных идут на потоках исполнителя
        # device_io параллельно потоку роутера (D6) — чтение и запись счётчика под одним замком
        self._counters_lock = threading.Lock()
        self._device_io_max_workers: int | None = None
        self._workers_warning_sent = False
        self._stop_protection_reasons: tuple[str, ...] = ()
        scope = open_scope("device_hub", budget_s=_SCOPE_BUDGET_S, reporter=self._on_scope_report)
        try:
            self._reg: DeviceHubRegisters = self._init_register(ctx)

            # Резолв пути к реестру (У6)
            raw_path = self._reg.registry_path
            resolved = _resolve_registry_path(raw_path)
            # Прежнее место (корень считался на уровень выше): зовём, только если путь пришёл из корня проекта
            # (не INSPECTOR_DATA_DIR). Для абсолютного пути условие тоже истинно, но legacy == resolved, и функция
            # молчит. Однократность — следствие: после первого сохранения реестр существует.
            if resolved == _PROJECT_ROOT / raw_path:
                _warn_legacy_registry(resolved, _PROJECT_ROOT.parent / raw_path, ctx.log_warning)
            resolved.parent.mkdir(parents=True, exist_ok=True)

            store = RegistryStore(resolved)
            # Одно хранилище данных робота на процесс: каталог data/robot рядом с devices.yaml (T5.3c)
            self._robot_store = RobotDataStore(resolved.parent / "robot")
            self._manager = DeviceManager(
                store=store,
                publish_cb=self._publish_state,
                spawn=scope.spawn,
                robot_store=self._robot_store,
                kinds=self.device_kinds,
                conn_cb=self._set_conn,
            )
            self._camera_owners = CameraOwners(ctx)
            for kind in ("camera", "hikvision"):
                self._manager.set_driver_options(kind, owner_view=self._camera_owners.view)
            self._manager.initialize()
            self._operation_publishers = OperationPublisher.for_routes(
                ctx.config.get("operation_routes", ()), self._manager, ctx
            )
            for publisher in self._operation_publishers.values():
                publisher.audit = self._operation_audit
                publisher.reconfirm_stop = self._reconfirm_stop

            # Запрос принадлежит поколению маршрута, в котором его приняли.
            self._conn_queue: queue.Queue[tuple[str, str, int]] = queue.Queue()
            # Воркеры per-device: {device_id: worker_name}
            self._device_workers: dict[str, str] = {}
            self._joining_workers: set[str] = set()
            # Lock для device_workers И desired_connected
            # (модифицируется из supervisor и командного потока)
            self._workers_lock = threading.Lock()

            # НР-1/НР-2 ревью Fable: desired-state соединения.
            # Runtime-состояние сессии (НЕ persist в devices.yaml).
            # True = пользователь/рецепт хотят устройство подключённым;
            # False = пользователь явно отключил.
            # Без desired=True supervisor НЕ создаёт воркер и драйвер НЕ реконнектит.
            self._desired_connected: dict[str, bool] = {}

            # Публикация начального реестра
            self._publish_full_registry()
            self._update_counters()

            ctx.log_info(f"DeviceHubPlugin: configured (registry={resolved})")
            self._camera_owners.start()
            self._scope = scope
        except BaseException:
            scope.close()
            raise

    def start(self, ctx: PluginContext) -> None:
        """READY -> RUNNING: защита СТОП, upsert recipe_devices, auto_connect, supervisor-worker.

        Реестр команд к ``start()`` полон (авторегистрация идёт в ``_do_configure``, ``start`` — в ``_do_start``),
        поэтому проверка защиты СТОП стоит первой: ``_update_counters`` ниже читает из неё ``max_workers``.
        """
        self._check_stop_protection(ctx)
        self._add_origin_observer(ctx)
        # Upsert устройств из конфига рецепта (опционально).
        # н6: читаем recipe_origin из конфига плагина, чтобы slug не терялся
        # (origin="recipe" не позволяет отличить один рецепт от другого).
        recipe_devices = ctx.config.get("recipe_devices", [])
        recipe_origin: str = ctx.config.get("recipe_origin", "recipe")
        recipe_id_list: list[str] = []  # порядок рецепта сохраняется (readiness перечисляет причины в нём)
        if recipe_devices:
            pairs = self._manager.upsert_many(
                [DeviceEntry.recipe_settings(row) for row in recipe_devices], recipe_origin
            )
            recipe_id_list.extend(entry.id for entry, _ in pairs)
        recipe_ids = set(recipe_id_list)

        # Обновить счётчики после recipe upsert
        self._publish_full_registry()
        self._update_counters()

        # Auto-connect: устройства с auto_connect=True ИЛИ из рецепта (Р11/н1:
        # запись в devices: подразумевает auto_connect — иначе pipeline молча
        # дропает job'ы до ручного «Подключить»).
        # НР-1: выставляем desired_connected=True, чтобы supervisor знал намерение.
        for entry in sorted(self._manager.snapshot_registry(), key=lambda e: bool(e.transport.get("bridge"))):
            if entry.enabled and (entry.auto_connect or entry.id in recipe_ids):
                self._desired_connected[entry.id] = True
                self._conn_queue.put(("connect", entry.id, self._manager.route_generation(entry.id)))
        # После записи желаний: id в кортеже при ещё пустом желании не должен давать ложный ``readiness == []``
        self._recipe_ids = tuple(dict.fromkeys(recipe_id_list))

        # Supervisor-worker (LOOP)
        cfg = ThreadConfig(execution_mode=ExecutionMode.LOOP)
        ctx.worker_manager.create_worker(
            "device_supervisor",
            self._supervisor_loop,
            cfg,
            auto_start=True,
        )
        ctx.log_info(f"DeviceHubPlugin: started ({self._manager.device_count()} устройств)")
        for subject, publisher in self._operation_publishers.items():
            ctx.worker_manager.create_worker(
                f"operation_results_{subject}",
                publisher.run,
                ThreadConfig(execution_mode=ExecutionMode.LOOP),
                auto_start=True,
            )

    def _add_origin_observer(self, ctx: PluginContext) -> None:
        """Подписать ``_origin_observer`` на ``CommandManager`` (4.1, п.15): ``origin``/``author`` записей журнала.

        Нет ``add_observer`` у менеджера команд или он бросил — WARNING, запуск идёт, записи получают ``origin ==
        "system"``. Выключатель ``observability.commands.observe: false`` гасит и этого наблюдателя (та же причина).
        """
        add_observer = getattr(getattr(ctx, "command_manager", None), "add_observer", None)
        if not callable(add_observer):
            ctx.log_warning("DeviceHubPlugin: у менеджера команд нет add_observer — origin записей журнала «system»")
            return
        try:
            add_observer(_OBSERVER_NAME, _origin_observer)
        except Exception as exc:  # no-health: запись журнала без origin не повод остановить запуск
            ctx.log_warning(f"DeviceHubPlugin: наблюдатель origin не подписан ({exc!r}) — origin записей «system»")

    def _remove_origin_observer(self, ctx: PluginContext) -> None:
        """Снять наблюдателя (``shutdown``): сбой снятия — в лог, остановка идёт дальше."""
        remove_observer = getattr(getattr(ctx, "command_manager", None), "remove_observer", None)
        if not callable(remove_observer):
            return
        try:
            remove_observer(_OBSERVER_NAME)
        except Exception as exc:  # no-health: остановка важнее наблюдателя
            ctx.log_warning(f"DeviceHubPlugin: наблюдатель origin не снят: {exc!r}")

    def command_options(self, command_name: str) -> dict[str, Any]:
        """Опции регистрации: порядок по прибору, стоп-класс и общий стоп на отдельном исполнителе."""
        if command_name == "robot_park_all":
            return {
                "executor": _DEVICE_STOP,
                "targets": "all",
                "preempts": _DEVICE_IO,
                "metadata": {
                    "description": (
                        "Роботы v2: основная остановка всех (домой, серво OFF) {timeout_s?}; ответ — итог каждого"
                    ),
                    "args": ["timeout_s?"],
                    **_OBSERVE_META,
                    "operation": {"mode": "sync", "stop_class": True},
                },
            }
        if command_name == "device_safe_stop_all":
            # Обработчик берёт всё сообщение: номер приёма нужен stopped_after (СТОП прибора после общей команды)
            return {
                "executor": _DEVICE_STOP,
                "targets": "all",
                "preempts": _DEVICE_IO,
                "expects_full_message": True,
                "metadata": {
                    "description": (
                        "Безопасная остановка всех подключённых приборов параллельно {timeout_s?}; ответ — итог каждого"
                    ),
                    "args": ["timeout_s?"],
                    **_OBSERVE_META,
                    "operation": {"mode": "sync", "stop_class": True},
                },
            }
        if command_name in _KEYED_DEVICE_COMMANDS:
            return {"executor": _DEVICE_IO, "key_from": "device_id", "metadata": dict(_OBSERVE_META)}
        if command_name == "hik_release":
            return {"metadata": dict(_OBSERVE_META)}
        found = self._op_commands.get(command_name)
        if found is None:
            return {}
        source, spec = found
        metadata: dict[str, Any] = dict(_OBSERVE_TAG_ONLY if source.route == "data" else _OBSERVE_META)
        if spec.result_key or spec.declare_sync:
            metadata["operation"] = spec.operation(source.key_from)
        if spec.description:
            metadata["description"] = spec.description
        if spec.args_schema:
            metadata["args"] = list(spec.args_schema)
        options: dict[str, Any] = {"metadata": metadata} if metadata else {}
        if spec.args_model is not None:
            options["contract"] = spec.argument_type()
        if spec.result_key:
            options["expects_full_message"] = True
        if spec.preempts:
            options["preempts"] = _DEVICE_IO
            options["key_from"] = source.key_from
        elif spec.executor or not spec.immediate:
            options["executor"] = spec.executor or _DEVICE_IO
            options["key_from"] = source.key_from
        return options

    def _check_stop_protection(self, ctx: PluginContext) -> None:
        """Зафиксировать причину неготовности, если регистрация не защищает СТОП (ADR-PH-005).

        Две независимые причины ``failure``, у каждой одна ERROR: очередь ``device_io`` не снимается (нет метки
        паузы у исполнителя или нет ``preempts`` у стоп-команды) и исполнитель стоп-команд закрывается паузой
        (``robot_park_all`` на ``device_stop``). Метка читается у самого менеджера исполнителей
        (``preempt_on_pause()``), не из словаря ``describe()``; оттуда только ``max_workers``.
        """
        manager = getattr(ctx, "command_manager", None)
        get_info = getattr(manager, "get_command_info", None)

        def info_of(command_name: str) -> dict:
            info = get_info(command_name) if callable(get_info) else None
            return info if isinstance(info, dict) else {}

        def metadata_of(command_name: str) -> dict:
            metadata = info_of(command_name).get("metadata")
            return metadata if isinstance(metadata, dict) else {}

        stop_commands = list(name for name, (_source, spec) in self._op_commands.items() if spec.preempts)
        stop_commands.extend(("robot_park_all", "device_safe_stop_all"))
        bad = [name for name in stop_commands if metadata_of(name).get("preempts") != _DEVICE_IO]

        services = getattr(ctx, "services", None)
        executors = getattr(services, "executor_manager", None)
        describe = getattr(executors, "describe", None)
        try:
            snapshot = describe() if callable(describe) else {}
        except Exception:
            snapshot = {}
        io = snapshot.get("executors", {}).get(_DEVICE_IO, {}) if isinstance(snapshot, dict) else {}
        workers = io.get("max_workers")
        if isinstance(workers, int) and not isinstance(workers, bool) and workers > 0:
            self._device_io_max_workers = workers

        get_executor = getattr(executors, "get", None)
        marked = self._marked_executors(executors)

        def is_marked(executor_name: str) -> bool:
            executor = get_executor(executor_name) if callable(get_executor) else None
            return executor is not None and executor in marked

        if not is_marked(_DEVICE_IO):
            bad.append(_DEVICE_IO)
        # Стоп-команда со своим исполнителем: закрытый паузой приём ответил бы ей ``preempted``, и стоп не ушёл бы
        closed = [own for name in stop_commands if (own := metadata_of(name).get("executor")) and is_marked(own)]

        reasons: list[str] = []
        if bad:
            names = ", ".join(sorted(set(bad)))
            reasons.append(f"СТОП не защищён: очередь команд приборов не снимается ({names})")
        if closed:
            names = ", ".join(sorted(set(closed)))
            reasons.append(f"СТОП не защищён: исполнитель стоп-команд закрывается паузой ({names})")
        for reason in reasons:
            ctx.log_error(reason)
        self._stop_protection_reasons = tuple(reasons)

    @staticmethod
    def _marked_executors(executors: Any) -> list[Any]:
        """Исполнители с меткой паузы у менеджера процесса; пусто — менеджера или метода нет (метки не видно)."""
        method = getattr(executors, "preempt_on_pause", None)
        try:
            return list(method()) if callable(method) else []
        except Exception:
            return []

    def request_stop(self, ctx: PluginContext) -> None:
        """Фаза 1 стопа процесса (C-60.b): защёлка супервизора и запуск стопа роботам потоками области, без ожидания.

        Срок стопа — от момента хука: ``monotonic() + _SHUTDOWN_BUDGET_S - _SHUTDOWN_MARGIN_S``. Потоки стопа ждёт
        ``shutdown`` (его ``request_stop_all`` после хука только дожидается). Замок воркеров хук не берёт: супервизор
        держит его вокруг ``remove_worker`` до 5 с. Ничего не подаёт исполнителю процесса. После ``shutdown`` и на
        плагине без ``configure`` — без действия; исключение не ловится (логирует оркестратор).
        """
        scope = self._scope
        if scope is None:  # после shutdown или упавшего configure
            return
        ctx.log_info("DeviceHubPlugin: request_stop")
        deadline = time.monotonic() + _SHUTDOWN_BUDGET_S - _SHUTDOWN_MARGIN_S
        # Без _workers_lock: присваивание атрибута атомарно; супервизор читает флаг без замка и под замком; воркер,
        # созданный в окне, удалит shutdown (под замком)
        self._shutting_down = True
        for publisher in getattr(self, "_operation_publishers", {}).values():
            publisher.stop(permanent=True)
        if getattr(self, "_change", None):
            self._change.stop()
        self._manager.request_stop_all_begin(deadline)

    def readiness(self, ctx: PluginContext) -> list[dict]:
        """Причины в порядке рецепта. Чтение снимка и условий драйвера без замков и ввода-вывода."""
        try:
            snapshot = getattr(self, "_conn_snapshot", {})
            desired = getattr(self, "_desired_connected", {})
            reasons = [
                {"severity": "failure", "reason": text, "code": "config.invalid", "subject": ctx.process_name}
                for text in getattr(self, "_stop_protection_reasons", ())
            ]
            change = getattr(self, "_change", None)
            if change and change.prevents_start:
                reasons.append(
                    {
                        "severity": "failure",
                        "reason": change.reason or "Смена настроек не завершена",
                        "code": "config.invalid",
                        "subject": ctx.process_name,
                    }
                )
            for dev_id in getattr(self, "_recipe_ids", ()):
                if not desired.get(dev_id):
                    continue
                if change and change.expected_disconnect(dev_id):
                    continue
                link = from_hub_conn(snapshot.get(dev_id, "disconnected"))
                if link is not LinkState.UP:
                    code, text = {
                        LinkState.DOWN: ("link.down", f"{dev_id} не подключено"),
                        LinkState.CONNECTING: ("link.down", f"{dev_id}: подключается"),
                        LinkState.DISCONNECTING: ("link.down", f"{dev_id}: отключается"),
                        LinkState.FAILED: ("link.failed", f"{dev_id}: ошибка связи"),
                        LinkState.ERROR: ("link.error", f"{dev_id}: ошибка связи"),
                    }[link]
                else:
                    limit = self._conn_stale_s.get(dev_id)
                    ok_at = self._tick_ok_at.get(dev_id)
                    if limit is None or ok_at is None or _clock() - ok_at <= limit:
                        reasons.extend(self._driver_reasons(dev_id))
                        continue
                    code, text = "link.stale", f"{dev_id}: нет обновления связи"
                reasons.append({"severity": "failure", "reason": text, "code": code, "subject": dev_id})
            if getattr(self, "_readiness_fault_logged", False):  # серия сбоев кончилась: следующий сбой — снова в лог
                self._readiness_fault_logged = False
            return reasons
        except Exception as exc:  # no-health: хук не бросает; причина уходит в снимок готовности, текст — в лог
            # В лог — только первый сбой серии (хук зовётся ~2 Гц; сброс флага — при следующем успешном чтении)
            if not getattr(self, "_readiness_fault_logged", False):
                self._readiness_fault_logged = True
                try:
                    ctx.log_error(f"DeviceHubPlugin.readiness: состояние устройств недоступно: {exc!r}")
                except Exception:  # no-health: сбой самого лога не должен нарушить «не бросает»
                    pass
            return [{"severity": "failure", "reason": TEXT_STATE_UNAVAILABLE}]

    def _driver_reasons(self, dev_id: str) -> list[dict]:
        drv = self._cond_drivers.get(dev_id)
        if drv is None:
            return []
        running = self.state is PluginState.RUNNING and not self._pausing
        reasons = []
        for condition in drv.conditions():
            code, text, policy = condition["code"], condition["text"], condition["on_run"]
            blocks = condition.get("blocks_start", True)
            if (
                code not in drv.CONDITION_CODES
                or not isinstance(text, str)
                or not text.strip()
                or policy not in ("stop", "warning")
                or type(blocks) is not bool
            ):
                raise ValueError(f"{dev_id}: неверное условие готовности")
            if running or blocks:
                severity = "out_of_spec" if running and policy == "warning" else "failure"
                reasons.append({"severity": severity, "reason": text, "code": code, "subject": dev_id})
        return reasons

    def _register_cond_driver(self, dev_id: str, drv: Any) -> None:
        """Под замком доставки. Ссылка устанавливается перед connected, публикация идёт снаружи."""
        self._cond_drivers[dev_id] = drv

    def _publish_conditions(self, dev_id: str, drv: Any) -> None:
        actions = []
        for code, action in drv.CONDITION_ACTIONS.items():
            name = next(
                (
                    name
                    for name, (source, spec) in self._op_commands.items()
                    if source.kind == drv.kind and spec.name == action.get("op")
                ),
                "",
            )
            button = {"command": name, "args": action.get("args"), "label": action.get("label")}
            errors = check_action(button, self.commands, button=True)
            if errors or code not in drv.CONDITION_CODES or "device_id" in button["args"]:
                self._ctx.log_error(f"device_hub: {dev_id}: {code}: {errors or 'неверное действие'}")
                continue
            actions.append({**button, "args": {"device_id": dev_id, **button["args"]}, "code": code})
        self._publish_state(f"devices.conditions.{dev_id}", actions)
        for warning in getattr(drv, "config_warnings", ()):
            try:
                self._ctx.log_warning(f"device_hub: {dev_id}: {warning}")
            except Exception:  # no-health: отказ диагностики не мешает публикации соединения
                pass

    def _reconfirm_stop(self):
        """На новом процессе первая пауза могла предшествовать подключению приборов."""
        if (
            self._shutting_down
            or not self._pausing
            or self._ctx.run_requested
            or self._change.blocking
            or len(self._operation_publishers) != 1
        ):
            return None
        drivers = {key: self._manager.get_driver(key) for key in self._recipe_ids}
        if not drivers or not all(d and d.is_connected and not self._manager.changing(k) for k, d in drivers.items()):
            return None
        deadline = time.monotonic() + _PAUSE_BUDGET_S
        return drivers, self._manager.pause_all(deadline), deadline

    def pause(self, ctx: PluginContext) -> None:
        """RUNNING -> PAUSED: остановить движение роботов и ленту на месте (Task 2.2a); «домой» (``park``) НЕ зовётся.

        Действие — данные драйвера (``pause_action``, ADR-DH-015): плагин видов и протоколов не знает. Обход —
        ``DeviceManager.pause_all`` по ВСЕМ устройствам реестра (не только рецепта) ПАРАЛЛЕЛЬНО до срока
        ``_PAUSE_BUDGET_S``: медленный робот не задерживает ленту. Неподключённое и без действия паузы — молча
        пропущено. Стоп уходит на КАЖДОМ вызове (решение владельца 2026-11-20, ADR-PH-004): после упавшего ``pause`` и
        ЗАПУСТИТЬ повторная остановка не теряется. Пропуск только у устройства, чей стоп прошлого вызова ещё идёт
        (``DeviceManager.pause_all``: «предыдущий стоп ещё идёт» — ``error``, второй параллельной команды нет);
        состояния в плагине нет, ``resume`` ничего не сбрасывает. Сбой (``error``: ответ не ``ok``, исключение, нет
        ответа к сроку, предыдущий стоп ещё идёт)
        накапливается, логируется ПОСЛЕ обхода (сбой логгера обход не прерывает) и даёт одно ``RuntimeError`` без
        значений (оркестратор запишет ``failure`` и повторит вызов раз в секунду). Не ставит ``_shutting_down`` и не
        зовёт ``request_stop_all_begin`` (он одноразов и защёлкивает срок процесса).

        Граница блокировки — ``_PAUSE_BUDGET_S`` (замок сверки оркестратора 2 с); менеджер без ``spawn`` идёт в этом
        потоке. Запоздалый ответ не подтверждает паузу. До STOP издатели отзывают допуск линии
        и снимают её очередь. Для участника запуска нужны положительный ответ и отсутствие активных операций.

        Флаг ``_pausing`` (2.15a2) ставится первой строкой: ``PAUSED`` оркестратор ставит после возврата хука, а причина
        в окне хука должна блокировать (``failure``). Выход исключением (любым) флаг снимает — степень снова по
        ключу; штатный возврат флаг оставляет до ``resume``.
        """
        self._pausing = True
        try:
            deadline = time.monotonic() + _PAUSE_BUDGET_S
            publishers = getattr(self, "_operation_publishers", {})
            failures: list[str] = []  # тексты для лога; пишутся после обхода (сбой логгера не должен прервать останов)
            for dev_id, publisher in publishers.items():
                try:
                    publisher.stop()
                except Exception as exc:
                    failures.append(f"DeviceHubPlugin.pause: {dev_id!r}: сбой отзыва допуска: {exc!r}")
            if getattr(self, "_change", None):
                self._change.stop()
            stopped_group = {}
            if publishers:
                try:
                    stopped_group = {key: self._manager.get_driver(key) for key in self._recipe_ids}
                except Exception as exc:
                    failures.append(f"DeviceHubPlugin.pause: состав не подтверждён: {exc!r}")
            try:
                results = self._manager.pause_all(deadline)
            except Exception as exc:  # no-health: сбой обхода — в лог после и итоговое исключение
                results = {}
                failures.append(f"DeviceHubPlugin.pause: сбой обхода: {exc!r}")
            for dev_id, publisher in publishers.items():
                if not publisher.confirm_pause(results.get(dev_id), deadline):
                    failures.append(f"DeviceHubPlugin.pause: {dev_id!r}: остановка участника запуска не подтверждена")
            for dev_id, res in results.items():
                if res.get("status") == "error":
                    failures.append(
                        f"DeviceHubPlugin.pause: {dev_id!r}: {res.get('op', '')} не принят: {res.get('message', '')}"
                    )
            if failures:
                try:
                    for text in failures:
                        ctx.log_warning(text)
                except Exception:  # no-health: сбой самого лога не должен подменить контрактное исключение
                    pass
                raise RuntimeError(TEXT_PAUSE_FAILED)
            for publisher in publishers.values():
                publisher.confirm_group(stopped_group, results, deadline)
        except BaseException:  # no-health: только снятие флага, исключение уходит оркестратору как было
            self._pausing = False
            raise

    def resume(self, ctx: PluginContext) -> None:
        """PAUSED -> RUNNING. Выполнить действия пуска только при разрешённом переходе."""
        self._pausing = False
        # Аварийный release_paused при отказе наблюдателя не является командой START.
        if ctx.run_requested is False:
            return
        if getattr(self, "_change", None) and self._change.blocking:
            return
        for publisher in getattr(self, "_operation_publishers", {}).values():
            publisher.resume()
        drivers = getattr(self, "_cond_drivers", {})  # до configure полей нет — снимать нечего
        desired = getattr(self, "_desired_connected", {})
        for dev_id in getattr(self, "_recipe_ids", ()):
            if not desired.get(dev_id):  # оператор отключил вручную (False) или желания ещё нет (None)
                continue
            if ctx.run_requested is False:
                break  # STOP мог прийти во время ожидания ответа предыдущего прибора
            fn = getattr(drivers.get(dev_id), "on_run_start", None)
            if not callable(fn):
                continue
            try:
                reply = fn()
            except Exception as exc:  # no-health: сбой одного драйвера не роняет хук и соседей (C8)
                self._resume_warn(ctx, f"DeviceHubPlugin.resume: {dev_id}: {type(exc).__name__}")
                continue
            if reply is None:
                continue
            if not isinstance(reply, dict) or reply.get("status") != "ok":
                message = reply.get("message") if isinstance(reply, dict) else None
                self._resume_warn(ctx, f"DeviceHubPlugin.resume: {dev_id}: {message or repr(reply)}")

    @staticmethod
    def _resume_warn(ctx: PluginContext, text: str) -> None:
        """WARNING ``resume``; сбой самого лога хук не роняет (2.15c)."""
        try:
            ctx.log_warning(text)
        except Exception:  # no-health: сбой лога не должен нарушить «resume не бросает»
            pass

    def shutdown(self, ctx: PluginContext) -> None:
        """* -> STOPPED: остановка под одним сроком (К1, О8, T5.3 круг 2), отключить всех, сохранить реестр.

        Срок — абсолютный: ``monotonic() + _SHUTDOWN_BUDGET_S - _SHUTDOWN_MARGIN_S`` в начале. Фаза 1: стоп всем роботам
        параллельно (``request_stop_all(deadline)``; после хука ``request_stop`` потоки стопа уже запущены — тут только
        ожидание) -> удаление воркеров -> ``scope.close`` с остатком срока (всегда, ``finally``) -> фаза 4 без записи
        стопа: одна проверка эха на робота, закрытие сокетов, сохранение реестра.
        На ожидание выхода тактов остаётся общий остаток срока. Неподтверждённый выход виден в health.
        Повторный вызов и вызов после упавшего ``configure`` — без действия (К7).
        """
        scope = self._scope
        if scope is None:
            return
        self._scope = None
        deadline = time.monotonic() + _SHUTDOWN_BUDGET_S - _SHUTDOWN_MARGIN_S
        try:
            with self._workers_lock:
                self._shutting_down = True
            for publisher in self._operation_publishers.values():
                publisher.stop(permanent=True)

            # Фаза 1: стоп роботам уходит до любых ожиданий, параллельно, до срока
            self._manager.request_stop_all(deadline)
            self._report_unconfirmed_stops(ctx)

            # Не удерживать замок на join. После _shutting_down новые такты не запускаются.
            with self._workers_lock:
                stopping = tuple(self._device_workers)
            for dev_id in stopping:
                self._stop_device_worker(dev_id, timeout=max(0.0, deadline - time.monotonic()))
        finally:
            # Единственное ожидание потоков драйверов, остаток срока. Выжившие — в health через reporter корня
            scope.close(budget_s=max(0.0, deadline - time.monotonic()))

        # Фаза 4: disconnect каждого без записи стопа (потоков уже нет) + сохранить реестр
        try:
            self._camera_owners.close()
        except Exception as exc:
            ctx.health.report_error(exc, context="device_hub.camera_unsubscribe")
        self._manager.shutdown()
        self._remove_origin_observer(ctx)
        self._operation_audit.drain(closing=True)
        ctx.log_info("DeviceHubPlugin: shutdown")

    def _report_unconfirmed_stops(self, ctx: PluginContext) -> None:
        """Роботы, чей стоп процесса не подтверждён (нет эха / запись не прошла), — в health (решение §2, H3)."""
        for entry in self._manager.snapshot_registry():
            driver = self._manager.get_driver(entry.id)
            if driver is None:
                continue
            try:
                # чтения свойств драйвера — внутри try: сбой одного драйвера не лишает отчёта соседей
                if not driver.stop_unconfirmed:
                    continue
                # текст причины — свойство драйвера (T5.3c c3): «нет окна» отличается от «эхо не пришло»
                text = driver.stop_unconfirmed_text or TEXT_STOP_UNCONFIRMED
                ctx.health.report_error(RuntimeError(text), context="device_hub.stop_echo", device_id=entry.id)
            except Exception as exc:  # no-health: свойство драйвера или сам health упали — лог, остановка идёт дальше
                ctx.log_warning(f"DeviceHubPlugin: health для {entry.id!r} не принят: {exc!r}")

    def _on_scope_report(self, report: CloseReport) -> None:
        """Reporter корня ``device_hub``: выжившие и ошибки закрытия -> ``log_warning`` и ``health.report_error``.

        Зовётся на каждое закрытие: ``scope.close()`` и ``IHandle.close`` записи (в том числе из ``disconnect``
        драйвера, потоки supervisor и команд). Один путь выжившего сообщается один раз (``_scope_seen``).
        Не бросает.
        """
        try:
            with self._scope_seen_lock:
                new = [p for p in report.survivors if p not in self._scope_seen]
                self._scope_seen.update(new)
            errors = list(report.errors)
            if not new and not errors:
                return
            self._ctx.log_warning(f"device_hub.scope: выжившие {new}, ошибки {errors}")
            self._ctx.health.report_error(
                ScopeThreadSurvived(TEXT_SCOPE_SURVIVED),
                context="device_hub.scope",
                survivors=new,
                errors=[f"{path}: {text}" for path, text in errors],
            )
        except Exception as exc:  # reporter не бросает (ADR-BM-007)
            self._ctx.log_error(f"device_hub.scope: reporter упал: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ #
    # SUPERVISOR WORKER (Б2)
    # ------------------------------------------------------------------ #

    def _supervisor_loop(self, stop_event: threading.Event, pause_event: threading.Event) -> None:
        """Фоновый цикл: разбор очереди connect/disconnect + tick connected-драйверов."""
        while not stop_event.is_set():
            self._operation_audit.drain()
            if pause_event.is_set():
                time.sleep(0.1)
                continue
            time.sleep(self._reg.supervisor_interval_s)
            if self._shutting_down:
                continue  # shutdown идёт: воркеры не пересоздаём, очередь connect не разбираем (К1)

            self._change.advance()
            # 1. Разобрать очередь connect/disconnect
            self._process_conn_queue()

            # 2. Для connected-драйверов без воркера — создать per-device воркер
            self._ensure_device_workers()

    def _process_conn_queue(self) -> None:
        """Обработать все ожидающие connect/disconnect запросы."""
        while True:
            if self._shutting_down:
                return  # запрос остаётся в очереди
            try:
                op, dev_id, generation = self._conn_queue.get_nowait()
            except queue.Empty:  # no-health: control-flow — очередь разобрана
                break
            terminal = None
            epoch = None
            try:
                with self._manager.connection_request(dev_id, generation, disconnect=op == "disconnect") as valid:
                    if not valid:
                        continue
                    if op == "connect":
                        with self._conn_lock:
                            epoch = self._cond_epochs.setdefault(dev_id, object())
                        terminal = self._connect_device(dev_id, generation)
                    elif op == "disconnect":
                        self._disconnect_device(dev_id)
                # Условия могут долго публиковаться. Удаление после обмена разрешено и
                # отзовёт эпоху, если наблюдатель ещё не вошёл в очередь доставки.
                if terminal is not None and generation == self._manager.route_generation(dev_id):
                    self._set_conn(dev_id, terminal, _epoch=epoch)
            except Exception as exc:
                if generation != self._manager.route_generation(dev_id):
                    continue
                self._set_conn(dev_id, "error", reason=str(exc), _epoch=epoch)
                self._publish_state(f"devices.state.{dev_id}.last_error", str(exc))
                self._reg.last_error = str(exc)
                if self._ctx:
                    self._ctx.health.report_error(exc, context=f"device_hub.{op}", device_id=dev_id)
            self._update_counters()

    def _connect_device(self, dev_id: str, generation: int) -> str | None:
        """Супервизор сверяет намерение до и после подключения (C-29)."""
        with self._workers_lock:
            if not self._desired_connected.get(dev_id) or self._manager.changing(dev_id):
                return
        self._set_conn(dev_id, "connecting")
        if self._shutting_down or generation != self._manager.route_generation(dev_id):
            return
        ok = self._manager.connect(dev_id, publish=False)
        with self._workers_lock:
            if generation != self._manager.route_generation(dev_id) or self._manager.changing(dev_id):
                return
            driver = self._manager.get_driver(dev_id)
            stop = not self._desired_connected.get(dev_id) or (driver is not None and driver.disconnect_pending is True)
            if driver is not None and not stop:
                driver.desired_connected = True
                driver.reset_reconnect()
        return "disconnecting" if stop else ("connected" if ok else "error")

    def _disconnect_device(self, dev_id: str) -> None:
        """Сбой публикации не отменяет отключение и погашение request_disconnect."""
        try:
            self._set_conn(dev_id, "disconnecting")
        except Exception as pub_exc:
            try:
                self._ctx.health.report_error(pub_exc, context="device_hub.disconnect_publish", device_id=dev_id)
            except Exception:  # no-health: даже сбой канала диагностики не отменяет отключение
                pass
        driver = self._manager.get_driver(dev_id)
        if driver is not None:
            driver.desired_connected = False
        try:
            self._manager.disconnect(dev_id)
            self._set_conn(dev_id, "disconnected")
        finally:
            self._stop_device_worker(dev_id)

    def _ensure_device_workers(self) -> None:
        """Привести факт к desired: воркер есть <=> desired_connected=True.

        НР-1/НР-2 ревью Fable: воркер создаётся ТОЛЬКО для desired=True.
        При desired=False воркер останавливается (если был).
        Драйвер в _drivers может оставаться для быстрого повторного connect.

        НР-3: проверка desired + _drivers + запись _device_workers — под
        общим _workers_lock, чтобы remove не мог создать окно.

        НР-4: create_worker может вернуть False — записываем в _device_workers
        ТОЛЬКО при True; при False — лог, retry на следующей итерации.
        """
        with self._workers_lock:
            if self._shutting_down:
                return
            # Повторить неподтверждённое снятие, даже если уже запрошено переподключение.
            stopping = [
                dev_id
                for dev_id in self._device_workers
                if not self._desired_connected.get(dev_id, False)
                or (dev_id not in self._tick_writers and not self._manager.changing(dev_id))
            ]
        for dev_id in stopping:
            self._stop_device_worker(dev_id, timeout=0.0)

        with self._workers_lock:
            if self._shutting_down:
                return
            # Создать воркеры для desired=True без существующего воркера
            for dev_id in list(self._desired_connected):
                if not self._desired_connected.get(dev_id, False):
                    continue
                if dev_id in self._device_workers or self._manager.changing(dev_id):
                    continue
                # НР-3: драйвер должен существовать (не удалён remove)
                driver = self._manager.get_driver(dev_id)
                if driver is None:
                    continue

                wname = f"dev_{dev_id}"

                def make_tick_fn(did: str, drv: Any) -> Any:
                    """Замыкание для per-device tick."""
                    incarnation = uuid.uuid4().hex
                    with self._conn_lock:
                        self._tick_writers[did] = incarnation

                    def tick_loop(stop_evt: threading.Event, pause_evt: threading.Event) -> None:
                        params = getattr(drv.entry, "params", {})
                        interval = params.get("poll_interval_s", 0.5)
                        if isinstance(interval, str):
                            interval = float(interval)
                        stale = self._read_tune(
                            did, "conn_stale_s", params.get("conn_stale_s"), integer=False, zero_is_off=True
                        )
                        if stale is None:
                            self._conn_stale_s.pop(did, None)
                        else:
                            self._conn_stale_s[did] = float(stale)
                        # Лимит исключений такта подряд при живой связи; умолчание — политика, не подтверждённая
                        # владельцем (ADR-PH-004)
                        fails_limit = (
                            self._read_tune(
                                did, "tick_fails_limit", params.get("tick_fails_limit"), integer=True, zero_is_off=False
                            )
                            or _TICK_FAILS_LIMIT
                        )
                        # Новый воркер — новое начало отсчёта возраста (зависание первого такта тоже видно)
                        with self._conn_lock:
                            if self._tick_writers.get(did) != incarnation:
                                return
                            self._tick_ok_at[did] = _clock()
                        fails = 0  # исключений ``drv.tick`` подряд
                        tick_n = 0
                        first_connected = True
                        while not stop_evt.is_set() and self._tick_writers.get(did) == incarnation:
                            if pause_evt.is_set():
                                time.sleep(0.1)
                                continue
                            try:
                                tick_n += 1
                                snapshot = drv.tick(stop_evt)
                                # Воркер, снятый во время такта, ничего не пишет (ни возраст, ни conn/status/stats/
                                # io_peek): иначе он воскресил бы запись, снятую ``_stop_device_worker``, и состояние
                                # удалённого устройства, а новый воркер получил бы чужой возраст
                                if stop_evt.is_set():
                                    break
                                with self._conn_lock:
                                    if self._tick_writers.get(did) != incarnation:
                                        break
                                    self._tick_ok_at[did] = _clock()
                                fails = 0
                                conn = _conn_of(drv, snapshot)
                                if first_connected and conn == "connected":
                                    self._change.confirm_tick(did)
                                    first_connected = False
                                image = None
                                if snapshot is not None:
                                    # Метка и показания проходят одним state.merge. Пустой такт и ошибка
                                    # связи не продлевают срок последнего успешного измерения.
                                    image = {"status": snapshot, "stats": drv.stats}
                                    if conn == "connected" and snapshot.get("quality") == "good":
                                        image[FRESH_KEY] = stamp(tick_n, time.time(), incarnation, interval)

                                # conn каждый тик: иначе одноразовая дельта при connect
                                # дедуплицируется StateStore, и поздние подписчики (список,
                                # страница добавления) видят stale «disconnected». ts меняется
                                # → дельта проходит. quality снапшота отражает живость чтений.
                                self._set_conn(did, conn, ts=tick_n, _writer=incarnation, _image=image)
                                # io_peek для панели «Вход/Выход» (если драйвер
                                # накапливает wire-обмен — robot/generic_modbus).
                                io = drv.last_io
                                if self._tick_writers.get(did) != incarnation:
                                    break
                                if io and (io.get("input") or io.get("output")):
                                    self._publish_state(
                                        f"devices.state.{did}.io_peek",
                                        {"method": "modbus", **io},
                                    )
                            except Exception as exc:
                                # Воркер, снятый во время такта (remove закрыл драйвер -> такт бросил), ничего не пишет
                                if stop_evt.is_set():
                                    break
                                if self._tick_writers.get(did) != incarnation:
                                    break
                                # Сначала факт связи: оборванная связь — сразу, живая — после ``_TICK_FAILS_LIMIT``
                                # исключений подряд. Локальный ``snapshot`` сюда НЕ идёт (значение прошлого такта)
                                fails += 1
                                try:
                                    conn = _conn_of(drv, None)
                                except Exception:  # no-health: чтение is_connected бросило — связь неизвестна
                                    conn = "error"
                                try:
                                    if conn != "connected":
                                        self._set_conn(did, conn, ts=tick_n, _writer=incarnation)
                                    elif fails >= fails_limit:
                                        self._set_conn(did, "error", ts=tick_n, reason=str(exc), _writer=incarnation)
                                except Exception as pub_exc:  # сбой записи conn не должен убить поток воркера
                                    if self._ctx:
                                        self._ctx.log_warning(
                                            f"DeviceHubPlugin: запись conn устройства {did} в ветке исключения такта "
                                            f"не удалась: {pub_exc!r}"
                                        )
                                # Затем отчёты, каждый в своём try: сбой health или публикации не убивает поток воркера
                                if self._ctx:
                                    try:
                                        self._ctx.health.report_error(
                                            exc, context=f"device_hub.tick.{did}", throttle=30.0
                                        )
                                    except Exception:  # no-health: сам канал health сбойнул — поток воркера жив
                                        pass
                                try:
                                    self._publish_state(f"devices.state.{did}.last_error", str(exc))
                                except Exception:  # no-health: публикация last_error не должна убить воркер
                                    pass
                            stop_evt.wait(interval)

                    return tick_loop

                try:
                    cfg = ThreadConfig(execution_mode=ExecutionMode.LOOP)
                    ok = self._ctx.worker_manager.create_worker(
                        wname,
                        make_tick_fn(dev_id, driver),
                        cfg,
                        auto_start=True,
                    )
                    # НР-4: записываем ТОЛЬКО при ok=True
                    if ok:
                        self._device_workers[dev_id] = wname
                    elif self._ctx:
                        # create_worker вернул False (имя занято?) — отказ ВОЗВРАТОМ
                        # значения, исключения нет: фабрикуем типизированный отказ,
                        # чтобы ключ окна голоса не совпал с веткой except ниже.
                        self._ctx.health.report_error(
                            SubsystemStartFailed(
                                f"create_worker {wname} вернул False (имя занято?), retry на следующей итерации"
                            ),
                            context="device_hub.create_worker",
                            device_id=dev_id,
                            worker=wname,
                        )
                except Exception as exc:
                    if self._ctx:
                        self._ctx.health.report_error(
                            exc, context="device_hub.create_worker", device_id=dev_id, worker=wname
                        )

    def _read_tune(self, dev_id: str, key: str, value: Any, *, integer: bool, zero_is_off: bool) -> int | float | None:
        """Ключ подстройки устройства (``params.<key>``) при старте воркера: годное число > 0 или ``None``.

        ``integer`` — только ``int`` (иначе ``int`` и ``float``); ``bool`` не годится. ``None`` (ключа нет) — молча
        ``None``; ``0`` — молча ``None`` при ``zero_is_off`` (порог выключен), иначе негоден. Негодное значение
        (строка, ``bool``, отрицательное, дробное при ``integer``) — ``None`` и одна WARNING на запуск воркера; что
        значит ``None`` (выключено или умолчание), решает вызывающий.
        """
        if value is None:
            return None
        typed = isinstance(value, int) if integer else isinstance(value, (int, float))
        if typed and not isinstance(value, bool):
            if value > 0:
                return value
            if value == 0 and zero_is_off:
                return None
        if self._ctx:
            self._ctx.log_warning(f"device_hub: {dev_id}: params.{key} негоден — подстройка не применена")
        return None

    def _stop_device_worker(self, dev_id: str, *, timeout: float = 5.0) -> bool:
        """Отозвать публикацию и дождаться подтверждения выхода тика, сохраняя имя до успеха."""
        with self._workers_lock:
            wname = self._device_workers.get(dev_id)
            if wname is None:
                return True
            if dev_id in self._joining_workers:
                return False
            self._joining_workers.add(dev_id)
            with self._conn_lock:
                self._tick_writers.pop(dev_id, None)
        removed = False
        try:
            removed = self._ctx.worker_manager.remove_worker(wname, timeout=timeout) is True
            if not removed:
                raise TimeoutError(f"Не подтверждён выход воркера {wname}")
        except Exception as exc:
            try:
                self._ctx.health.report_error(exc, context="device_hub.remove_worker", device_id=dev_id, worker=wname)
            except Exception:  # no-health: отказ диагностики не разрешает повторное создание
                pass
        finally:
            with self._workers_lock:
                self._joining_workers.discard(dev_id)
                if removed:
                    self._device_workers.pop(dev_id)
                    self._tick_ok_at.pop(dev_id, None)
        return removed

    # ------------------------------------------------------------------ #
    # State-публикация
    # ------------------------------------------------------------------ #

    def _set_conn(self, dev_id: str, conn: str, **extra: Any) -> None:
        """Единственный писатель факта соединения: снимок для ``readiness`` и путь ``devices.state.<id>.conn``.

        Снимок — одна запись по ключу ``dev_id`` (атомарна под GIL; писателей несколько — супервизор, tick-воркеры,
        менеджер через ``conn_cb``, потоки команд; copy-on-write терял бы запись при двух потоках). Значения — строки.
        ``extra`` (``ts`` такта) уходит в стор вместе с ``conn``. Возраст связи этот вызов НЕ обновляет: его даёт
        только успешный ``drv.tick`` (``_tick_ok_at``). Переход в ``connected`` (или ``connected`` без драйвера условий)
        сначала записывает драйвер условий (``_register_cond_driver``, 2.15a2), потом снимок.
        """
        self._deliver_conn(dev_id, conn, extra)

    def _deliver_conn(self, dev_id: str, conn: str | None, extra: dict) -> None:
        """Первый писатель доставляет переходы своего прибора по порядку, без замка вокруг IPC и журнала."""
        epoch = extra.pop("_epoch", None)
        drv = None
        if conn == "connected" and (self._conn_snapshot.get(dev_id) != conn or dev_id not in self._cond_drivers):
            # Не вкладываем замок реестра в замок доставки. Удаление во время lookup отменяет регистрацию.
            if epoch is None:
                with self._conn_lock:
                    epoch = self._cond_epochs.setdefault(dev_id, object())
            manager = getattr(self, "_manager", None)
            drv = manager.get_driver(dev_id) if manager is not None else None
        with self._conn_lock:
            if epoch is not None and self._cond_epochs.get(dev_id) is not epoch:
                return
            writer = extra.pop("_writer", None)
            if writer is not None and self._tick_writers.get(dev_id) != writer:
                return
            if conn in (None, "disconnecting"):
                self._tick_writers.pop(dev_id, None)
            previous = self._conn_snapshot.get(dev_id)
            if conn is None:
                self._cond_epochs.pop(dev_id, None)
                self._cond_drivers.pop(dev_id, None)
                self._conn_snapshot.pop(dev_id, None)
            else:
                if drv is not None and self._cond_drivers.get(dev_id) is not drv:
                    self._register_cond_driver(dev_id, drv)
                    extra["_conditions"] = drv
                self._conn_snapshot[dev_id] = conn
            pending = self._conn_deliveries.get(dev_id)
            if pending is not None:
                pending.append((previous, conn, extra))
                return
            pending = self._conn_deliveries[dev_id] = deque()

        failure = None
        while True:
            try:
                if conn is None:
                    if self._ctx and self._ctx.state_proxy is not None:
                        self._ctx.state_proxy.delete(f"devices.conditions.{dev_id}")
                    self._publish_state(f"devices.state.{dev_id}", {})
                else:
                    registered = extra.pop("_conditions", None)
                    if registered is not None:
                        self._publish_conditions(dev_id, registered)
                    reason = extra.pop("reason", "")
                    if previous is not None and previous != conn:
                        before, after = from_hub_conn(previous), from_hub_conn(conn)
                        if before != after:
                            if not reason:
                                reason = {
                                    "error": "плохое качество показаний или ошибка связи",
                                    "failed": "исчерпаны попытки подключения",
                                    "disconnected": "штатное отключение"
                                    if previous == "disconnecting"
                                    else "связь потеряна",
                                }.get(conn, "")
                            self._operation_audit.link(dev_id, before.value, after.value, reason)
                    image = extra.pop("_image", None)
                    if image is not None:
                        self._publish_state(f"devices.state.{dev_id}", image, replace_children=FRESH_KEY in image)
                    self._publish_state(f"devices.state.{dev_id}.conn", {"conn": conn, **extra})
            except Exception as exc:
                # После сбоя StateProxy следующая публикация должна дойти, ошибку получит первый писатель.
                failure = exc
            with self._conn_lock:
                if not pending:
                    del self._conn_deliveries[dev_id]
                    break
                previous, conn, extra = pending.popleft()
        if failure is not None:
            raise failure

    def _publish_state(self, path: str, data: Any, *, replace_children: bool = False) -> None:
        """Публикация в state-дерево (потокобезопасно).

        conn/io_peek — атомарный ``set`` (одна дельта на точном пути): виджеты
        подписаны на ``devices.state.*.conn`` / ``*.io_peek``, а ``*`` матчит
        РОВНО один сегмент. merge раскладывает dict на листовые дельты
        (``…conn.conn``, ``…io_peek.input.values``), которые НЕ матчат паттерн →
        статус/панель оставались пустыми. Запись реестра заменяется целиком, пустой узел удаляется.
        Остальное (status/stats) — merge (потребители читают листовые поля).

        Снимок соединений сюда не пишется: его единственный писатель — ``_set_conn``.
        """
        if self._ctx and self._ctx.state_proxy is not None:
            if (
                not data
                and isinstance(data, dict)
                and (path.startswith("devices.registry.") or path.startswith("devices.state.") and path.count(".") == 2)
            ):
                self._ctx.state_proxy.delete(path)
            elif (
                path.startswith("devices.registry.")
                or not isinstance(data, dict)
                or path.endswith((".conn", ".io_peek"))
            ):
                self._ctx.state_proxy.set(path, data)
            elif replace_children:
                self._ctx.state_proxy.merge(path, data, replace_children=True)
            else:
                self._ctx.state_proxy.merge(path, data)

    def _publish_full_registry(self) -> None:
        """Опубликовать весь реестр в state-дерево."""
        for entry in self._manager.snapshot_registry():
            self._publish_state(f"devices.registry.{entry.id}", entry.to_dict())

    def _update_counters(self) -> None:
        """Обновить счётчики и один раз предупредить о нехватке рабочих ``device_io`` на приборы."""
        total = self._manager.device_count()
        self._reg.devices_total = total
        self._reg.devices_connected = self._manager.connected_count()
        self._reg.camera_owners_seen, self._reg.mirror_deltas, self._reg.mirror_last_ts = self._camera_owners.counters()
        workers = self._device_io_max_workers
        if workers is None or total <= workers:
            return
        with self._counters_lock:
            if self._workers_warning_sent:
                return
            self._workers_warning_sent = True
        self._ctx.log_warning(
            f"device_hub: device_io.max_workers={workers} меньше числа приборов ({total}) — "
            "команды приборов могут ждать друг друга"
        )

    # ------------------------------------------------------------------ #
    # SAFE CALL — обёртка ошибок в dict-ответ
    # ------------------------------------------------------------------ #

    def _safe_call(self, fn: Any, *args: Any, **kwargs: Any) -> dict:
        """Выполнить функцию, завернув ошибки в {"status": "error", "message": ...}.

        Ответ без ``status`` получает ``status: "ok"`` ДО проверки ``_is_ok`` (F9): ``commands_ok`` растёт только у
        успешного ответа, ``{"status": "error"}`` и ``{"success": False}`` считаются ошибкой (``commands_err``,
        ``last_error`` — ``message`` или ``error`` ответа; нет ни того ни другого — не меняется).
        """
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, dict):
                if "status" not in result:
                    result = dict(result, status="ok")
            else:
                result = {"status": "ok"}
            ok = _is_ok(result)
            with self._counters_lock:
                if ok:
                    self._reg.commands_ok += 1
                else:
                    self._reg.commands_err += 1
                    text = result.get("message")
                    if not isinstance(text, str):
                        text = result.get("error")
                    if isinstance(text, str):
                        self._reg.last_error = text
            return result
        except Exception as exc:
            # no-health: ошибка не глотается — уходит вызывающему в dict-ответ команды
            # (учёт в commands_err/last_error; false-degrade от пользовательских ошибок не нужен)
            with self._counters_lock:
                self._reg.commands_err += 1
                self._reg.last_error = str(exc)
            # error= дублирует message: CommandManager логирует reason/error, не message
            # (иначе все ошибки device-команд в консоли = «failed: None»).
            return {"status": "error", "message": str(exc), "error": str(exc)}

    @property
    def _journal_errors(self) -> int:
        return self._operation_audit.errors

    @staticmethod
    def _take_origin() -> tuple[str, str, bool]:
        """Забрать пару «вход, отправитель, повтор СТОП» команды потока; ПЕРВАЯ строка каждого ``cmd_*`` с наблюдением.

        ``pop`` с очисткой: пара не доживает до следующей команды потока (выключенный наблюдатель, ранний выход).
        Пары нет (прямой вызов, наблюдатель не стоит или выключен) — ``("system", "", False)``. Состояния экземпляра
        не читает (работает у двойника без ``__init__``).
        """
        pair = getattr(_ORIGIN_LOCAL, "pair", None)
        _ORIGIN_LOCAL.pair = None
        return pair if pair is not None else _SYSTEM_PAIR

    def _is_stop_class(self, kind: str | None, op: str) -> bool:
        """Операция стоп-класса (``preempts``) вида ``kind``: её ответ не ждёт ``journals()``."""
        return any(
            spec.preempts and spec.name == op and source.kind == kind for source, spec in self._op_commands.values()
        )

    def _journaled(
        self,
        origin_pair: tuple[str, str, bool],
        dev_id: Any,
        op: str,
        data: dict,
        kind: str | None,
        call: Callable[[Any, dict], Any],
        *,
        needs_link: bool,
        stop_class: bool,
    ) -> dict:
        """Единая точка допуска команды прибора (4.1): проверки хаба -> ``refuse`` | ``admit`` -> вызов -> ``outcome``.

        ``kind`` — ожидаемый вид (``None`` — ``device_read``/``device_write``: проверки хаба пропускаются, отказ
        менеджера — ``admit`` + ``outcome failed``). ``call(driver, args)`` — сам вызов (драйвер — найденный здесь,
        у ``kind is None`` — ``None``; ``args`` — данные команды без ``device_id`` и без ``job_id`` задания). Проверки
        идут в прежнем порядке и с прежними текстами ответов; отказ пишет ``refuse`` с ``reason_code`` по таблице.
        Pre: вызывающий не держит ``_workers_lock`` и ``_counters_lock``; замок вокруг ``call`` не берётся.
        Любой сбой журнала ловится (``_journal_errors``): команда и СТОП исполняются.
        """

        if stop_class and type(dev_id) is str and dev_id:
            with self._manager.stop_request(dev_id):
                return self._dispatch_device(origin_pair, dev_id, op, data, kind, call, needs_link, True)
        return self._dispatch_device(origin_pair, dev_id, op, data, kind, call, needs_link, stop_class)

    def _dispatch_device(self, origin_pair, dev_id, op, data, kind, call, needs_link, stop_class):
        def refuse(code, reply):
            return self._operation_audit.sync(
                origin_pair, dev_id, op, data, None, stop=stop_class, refusal=(code, reply)
            )

        driver = None
        if kind is not None:
            if type(dev_id) is not str or not dev_id:
                return refuse("device.id_required", {"status": "error", "message": "device_id обязателен"})
            try:
                entry = self._manager.get(dev_id)
            except DeviceHubError as exc:  # no-health: неизвестный device_id — ошибка уходит в ответ команды
                reply = {"status": "error", "message": str(exc)}
                return refuse("device.not_found", reply)
            if entry.kind != kind:
                reply = {
                    "status": "error",
                    "message": f"Устройство {dev_id!r} имеет kind={entry.kind!r}, ожидается {kind!r}",
                }
                return refuse("device.kind_mismatch", reply)
            entry_kind = entry.kind
            if not stop_class and self._manager.changing(dev_id):
                return refuse("operation.draining", {"status": "error", "message": "Идёт смена настроек"})
            driver = self._manager.get_driver(dev_id)
            if needs_link:
                try:
                    linked = driver is not None and driver.is_connected
                except Exception:  # no-health: чтение связи бросило — решает manager.call (admit + failed, как раньше)
                    linked = True
                if not linked:
                    msg = f"Устройство {dev_id!r} не подключено"
                    # Счётчик команд как у прежнего пути через manager.call (F9: ответ error — commands_err)
                    reply = self._safe_call(lambda: {"status": "error", "message": msg, "error": msg})
                    return refuse("device.not_connected", reply)
            elif driver is None:
                if op in _EXCHANGE_LOG_OPS:
                    reply = {"status": "error", "message": "журнала нет: драйвер не создан"}
                    return refuse("device.driver_missing", reply)
                # R2-S1d: прочие операции без связи (СТОП) — прежний текст затвора менеджера, с error=
                msg = f"Устройство {dev_id!r} не подключено"
                reply = {"status": "error", "message": msg, "error": msg}
                return refuse("device.not_connected", reply)
        else:
            entry_kind = self._entry_kind(dev_id)

        args = {k: v for k, v in data.items() if k not in ("device_id", "job_id", "correlation_id")}
        return self._operation_audit.sync(
            origin_pair, dev_id, op, data, lambda: self._safe_call(call, driver, args), stop=stop_class, kind=entry_kind
        )

    def _entry_kind(self, dev_id: Any) -> str:
        """``entry.kind`` для ``data["kind"]`` допуска (``device_read``/``device_write``); нет прибора — пусто."""
        try:
            kind = self._manager.get(dev_id).kind
        except Exception:  # no-health: прибора нет — менеджер сам ответит отказом, допуск запишет пустой вид
            return ""
        return kind if isinstance(kind, str) else ""

    def _unconfirmed_ids(self, robots_only: bool) -> list[str] | None:
        """Приборы реестра с ``driver.stop_unconfirmed``, по возрастанию id; чтения — в ``try``."""
        found: list[str] = []
        try:
            entries = self._manager.snapshot_registry()
        except Exception:  # no-health: неполный результат отражается в исходе общей команды
            return None
        for entry in entries:
            try:
                if robots_only and entry.kind != "robot":
                    continue
                driver = self._manager.get_driver(entry.id)
                if driver is not None and driver.stop_unconfirmed:
                    found.append(entry.id)
            except Exception:  # no-health: свойство одного драйвера не лишает отчёта соседей
                found.append(entry.id)
        return sorted(found)

    def _journaled_all(self, origin_pair, op, call, *, key, robots_only):
        def aggregate(result):
            unconfirmed = self._unconfirmed_ids(robots_only)
            entries = result.get(key)
            rows = entries if isinstance(entries, dict) else {}
            data = {key: rows}
            if unconfirmed:
                data["unconfirmed"] = unconfirmed
            incomplete = unconfirmed is None or bool(unconfirmed) or any(_entry_failed(row) for row in rows.values())
            return data, incomplete

        with self._manager.stop_request():
            return self._operation_audit.sync(origin_pair, "", op, {}, call, stop=True, aggregate=aggregate)

    def _driver_call(
        self, data: dict, expected_kind: str, op: str, *, origin_pair: tuple[str, str, bool] | None = None
    ) -> dict:
        """Как ``_kind_call``, но в обход ``manager.call``: операция без связи (журнал; СТОП оператора — R2-S1d)."""
        dev_id = data.get("device_id", "")
        return self._journaled(
            origin_pair or _SYSTEM_PAIR,
            dev_id,
            op,
            data,
            expected_kind,
            lambda driver, args: driver.call(op, args),
            needs_link=False,
            stop_class=self._is_stop_class(expected_kind, op),
        )

    def _kind_call(
        self, data: dict, expected_kind: str, op: str, *, origin_pair: tuple[str, str, bool] | None = None
    ) -> dict:
        """Команда для конкретного kind: валидация kind + dispatch."""
        dev_id = data.get("device_id", "")
        return self._journaled(
            origin_pair or _SYSTEM_PAIR,
            dev_id,
            op,
            data,
            expected_kind,
            lambda driver, args: self._manager.call(dev_id, op, args),
            needs_link=True,
            stop_class=self._is_stop_class(expected_kind, op),
        )

    def _robot_data(self, data: dict, op: str) -> dict:
        """Офлайн-данные робота v2: ``DeviceManager.robot_data`` (мимо ``call``, связь не нужна)."""
        dev_id = data.get("device_id", "")
        if not dev_id:
            return {"status": "error", "message": "device_id обязателен"}
        args = {k: v for k, v in data.items() if k != "device_id"}
        return self._safe_call(self._manager.robot_data, dev_id, op, args)

    # ------------------------------------------------------------------ #
    # КОМАНДЫ — Реестр
    # ------------------------------------------------------------------ #

    def cmd_device_list(self, data: dict) -> dict:
        """Список всех устройств реестра."""
        if "sync_preview" in data:
            return self._safe_call(self._change.preview, data["sync_preview"])
        if data.get("sync_status") is True:
            return {"status": "ok", "device_sync": self._change.status()}
        return self._safe_call(lambda: {"devices": self._manager.list_devices()})

    def cmd_device_describe(self, data: dict) -> dict:
        """Описание устройства: entry + protocol meta + conn + stats."""
        dev_id = data.get("device_id", "")
        return self._safe_call(self._manager.describe, dev_id)

    def cmd_device_upsert(self, data: dict) -> dict:
        """Создать/обновить устройство."""
        if self._change.blocks_update(data):
            return {"status": "error", "message": "Настройки экземпляра меняет ProcessManager"}
        patch = dict(data)
        origin = patch.pop("origin", None)
        result = self._safe_call(self._manager.upsert, patch, origin)
        # Публикуем реестр после успешного upsert — аналогично cmd_device_upsert_many.
        # Без этого комбо DeviceComboController не получит push-дельту devices.registry.*
        # и GUI отобразит устройство только после явного pull/refresh.
        if result.get("status") == "ok":
            self._publish_full_registry()
        self._update_counters()
        return result

    def cmd_device_upsert_many(self, data: dict) -> dict:
        """Массовый upsert устройств.

        Args (в data):
            devices: list[dict] — записи DeviceEntry для upsert.
            origin:  str | None — источник (``recipe:<slug>``).
            connect: bool — если True, auto-connect все upserted-устройства (Р11).
        """
        devices = data.get("devices", [])
        origin = data.get("origin")
        do_connect = bool(data.get("connect", False))
        if not isinstance(devices, list):
            return {"status": "error", "message": "devices должен быть списком"}
        if any(self._change.blocks_update(row) for row in devices):
            return {"status": "error", "message": "Настройки экземпляра меняет ProcessManager"}
        accepted = []

        def apply():
            accepted.extend(self._manager.upsert_many(devices, origin))
            return {"results": [{"status": "ok"} for _ in accepted], "count": len(accepted)}

        result = self._safe_call(apply)
        if result["status"] != "ok":
            self._update_counters()
            return result
        self._publish_full_registry()
        self._update_counters()
        if do_connect:
            with self._workers_lock:
                for entry, generation in sorted(accepted, key=lambda pair: bool(pair[0].transport.get("bridge"))):
                    if generation == self._manager.route_generation(entry.id):
                        self._desired_connected[entry.id] = True
                        self._conn_queue.put(("connect", entry.id, generation))
        return result

    def cmd_device_sync_set(self, data: dict) -> dict:
        """Только запрос к решению PM либо точный повтор уже применённого состава."""
        return self._change.submit(data)

    def _apply_recipe_set(self, data: dict) -> dict:
        """Полная синхронизация recipe-устройств реестра с переданным набором.

        Идемпотентная замена набора recipe-устройств (план device-tree-recipe,
        Фаза B): рецепт — источник истины, hub — runtime-отражение. Вызывается
        при активации рецепта (вместо ``device_upsert_many``).

        Семантика:
          1. upsert всех из ``devices`` с ``origin`` (обычно ``recipe:<slug>``);
          2. **remove** recipe-устройств (origin начинается с ``recipe:``), которых
             НЕТ в новом списке — через полный путь cmd_device_remove (disconnect +
             стоп воркера + публикация). Manual-устройства (origin != recipe:*) НЕ
             трогаются;
          3. auto-connect всех upserted (если ``connect`` True, по умолчанию True).

        Bridge-зависимые recipe-устройства удаляются первыми (иначе manager.remove
        бросит RegistryIntegrityError на устройстве-носителе).

        Args (в data):
            devices: list[dict] — целевой набор recipe-устройств.
            origin:  str — источник (``recipe:<slug>``).
            connect: bool — auto-connect upserted (по умолчанию True).
        """
        devices = data.get("devices", [])
        origin = data.get("origin")
        do_connect = bool(data.get("connect", True))

        # 0. Окно команды: новое устройство появляется в реестре на upsert, а команда идёт долго (``remove``
        # устаревших — с disconnect-IO). Поэтому ДО upsert, под ``_workers_lock``: желание «подключать» новым id и
        # расширение ``_recipe_ids`` (старый кортеж + новые id) — иначе ``readiness`` в окне даёт ложный ``[]``.
        # Порядок «желание -> кортеж»: читатель берёт кортеж, потом желание, поэтому id в кортеже без желания
        # (ложный ``[]``) не бывает. Только ``str``-id: прочее отсекает upsert, а непригодный к хешу id уронил бы
        # команду здесь
        candidate_ids = list(
            dict.fromkeys(d["id"] for d in devices if isinstance(d, dict) and isinstance(d.get("id"), str))
        )
        prev_desired: dict[str, bool | None] = {}  # прежнее желание: вернуть id, чей upsert не прошёл
        with self._workers_lock:
            previous = self._recipe_ids
            if do_connect:
                for dev_id in candidate_ids:
                    prev_desired[dev_id] = self._desired_connected.get(dev_id)
                    self._desired_connected[dev_id] = True
            self._recipe_ids = tuple(dict.fromkeys((*self._recipe_ids, *candidate_ids)))

        # Сначала проверить все строки под одним замком реестра.
        accepted = []

        def apply():
            accepted.extend(self._manager.upsert_many([DeviceEntry.recipe_settings(row) for row in devices], origin))
            return {}

        result = self._safe_call(apply)
        if result["status"] != "ok":
            with self._workers_lock:
                self._recipe_ids = previous
                for key, wish in prev_desired.items():
                    if wish is None:
                        self._desired_connected.pop(key, None)
                    else:
                        self._desired_connected[key] = wish
            return dict(result, rejected=candidate_ids, upserted=[], removed=[])
        new_id_order = [entry.id for entry, _ in accepted]
        new_ids = set(new_id_order)

        # 2. удалить лишние recipe-устройства (bridge-зависимые — первыми)
        stale = [
            e
            for e in self._manager.list_devices()
            if str(e.get("origin", "")).startswith("recipe:") and e.get("id") not in new_ids
        ]
        stale.sort(key=lambda e: 0 if e.get("transport", {}).get("type") == "bridge" else 1)
        removed_ids: list[str] = []
        for entry in stale:
            dev_id = entry.get("id", "")
            rm = self.cmd_device_remove({"device_id": dev_id})
            if rm.get("status") == "ok":
                removed_ids.append(dev_id)

        self._publish_full_registry()
        self._update_counters()

        # 3. auto-connect upserted (async через supervisor)
        if do_connect:
            with self._workers_lock:
                for entry, generation in sorted(accepted, key=lambda pair: bool(pair[0].transport.get("bridge"))):
                    if generation == self._manager.route_generation(entry.id):
                        self._conn_queue.put(("connect", entry.id, generation))

        # Набор рецепта для readiness — целым новым кортежем, ПОСЛЕ записи желаний: иначе в окне новый id в кортеже
        # при ещё пустом желании. Устройства вне рецепта (ручные) в него не входят
        self._recipe_ids = tuple(dict.fromkeys(new_id_order))

        return {
            "status": "ok",
            "upserted": sorted(new_ids),
            "removed": removed_ids,
            "count": len(accepted),
        }

    def cmd_device_remove(self, data: dict) -> dict:
        """Удалить устройство из реестра.

        н2 ревью Fable: останавливаем per-device воркер ПЕРЕД удалением
        записи, иначе tick_loop замыкание вечно тикает удалённый драйвер,
        а повторное добавление того же id не создаст воркер (имя занято).

        НР-3: desired=False ДО остановки воркера — _ensure_device_workers
        не пересоздаст воркер в окне между remove и stop.
        """
        dev_id = data.get("device_id", "")
        try:
            self._manager.check_remove(dev_id)
        except (DeviceHubError, RuntimeError) as exc:  # no-health: отказ до изменения намерения оператора
            return self._safe_call(lambda message: {"status": "error", "message": message}, str(exc))
        # НР-3: сначала desired=False, потом воркер, потом remove —
        # атомарно по отношению к _ensure_device_workers
        with self._workers_lock:
            if self._manager.changing(dev_id):
                return {"status": "error", "message": f"Идёт смена настроек {dev_id}"}
            self._desired_connected.pop(dev_id, None)
        if not self._stop_device_worker(dev_id):
            return {"status": "error", "message": f"Не подтверждён выход воркера {dev_id}"}
        result = self._safe_call(self._manager.remove, dev_id)
        # Очистить state удалённого устройства и обновить реестр в StateStore.
        # _publish_full_registry после remove не публикует удалённую запись →
        # DeltaDispatcher удаляет/замещает устаревший узел devices.registry.<id>,
        # что приводит к исчезновению устройства из комбо в GUI.
        if result.get("status") == "ok":
            # Запись снимка соединений — только ПОСЛЕ остановки воркера и ``manager.remove``: ещё не снятый tick-воркер
            # записал бы устаревший ``connected`` обратно. Запросы к прежнему поколению снимает супервизор.
            self._deliver_conn(dev_id, None, {})
            # ``_tick_ok_at`` снял ``_stop_device_worker``; порог — гигиена словаря (новый воркер его перечитает)
            self._conn_stale_s.pop(dev_id, None)
            self._publish_full_registry()
        self._update_counters()
        return result

    def cmd_device_protocols(self, data: dict) -> dict:
        """Список доступных протоколов (опц. фильтр по kind)."""
        kind = data.get("kind")
        return self._safe_call(lambda: {"protocols": self._manager.protocols(kind)})

    # ------------------------------------------------------------------ #
    # КОМАНДЫ — Соединение (асинхронные, Б2)
    # ------------------------------------------------------------------ #

    def cmd_device_connect(self, data: dict) -> dict:
        """Асинхронный connect: ответ сразу, TCP в supervisor-воркере."""
        dev_id = data.get("device_id", "")
        if not dev_id:
            return {"status": "error", "message": "device_id обязателен"}
        try:
            self._manager.get(dev_id)  # проверка существования
        except DeviceHubError as exc:  # no-health: неизвестный device_id — ошибка уходит в ответ команды
            return {"status": "error", "message": str(exc)}
        # НР-1: выставляем desired перед постановкой в очередь
        with self._workers_lock:
            generation = self._manager.route_generation(dev_id)
            if self._manager.changing(dev_id):
                return {"status": "error", "message": f"Идёт смена настроек {dev_id}"}
            self._desired_connected[dev_id] = True
        self._conn_queue.put(("connect", dev_id, generation))
        return {"status": "ok", "conn": "connecting"}

    def cmd_device_disconnect(self, data: dict) -> dict:
        """Асинхронный disconnect: ответ сразу, реальный disconnect в supervisor."""
        dev_id = data.get("device_id", "")
        if not dev_id:
            return {"status": "error", "message": "device_id обязателен"}
        try:
            self._manager.get(dev_id)
        except DeviceHubError as exc:  # no-health: неизвестный device_id — ошибка уходит в ответ команды
            return {"status": "error", "message": str(exc)}
        # Сначала закрыть намерение. Если захват начнётся до постановки в очередь,
        # супервизор увидит отказ и передаст отключение только прежнему экземпляру.
        with self._workers_lock:
            self._desired_connected[dev_id] = False
            self._manager.interrupt_handoff(dev_id)
            generation = self._manager.route_generation(dev_id)
            # C-29: точка линеаризации «Отключить» (K) — до постановки в очередь, под _workers_lock; без ввода-вывода
            # (у драйверов кроме робота v2 — умолчание базы, ничего). Замки: _workers_lock -> _registry_lock ->
            # состояние. Исключение драйвера ловится здесь, в health уходит после выхода из замка (нет ребра
            # _workers_lock -> health); постановка disconnect в очередь — всегда.
            request_error: Exception | None = None
            driver = self._manager.get_driver(dev_id)
            if driver is not None:
                try:
                    driver.request_disconnect()
                except Exception as exc:
                    request_error = exc
        try:
            if request_error is not None and self._ctx:
                self._ctx.health.report_error(request_error, context="device_hub.request_disconnect", device_id=dev_id)
        except Exception as exc:  # no-health: сам health упал — лог, disconnect идёт дальше
            if self._ctx:
                self._ctx.log_warning(f"DeviceHubPlugin: health для {dev_id!r} не принят: {exc!r}")
        finally:
            self._conn_queue.put(("disconnect", dev_id, generation))
        return {"status": "ok", "conn": "disconnecting"}

    def cmd_robot_park_all(self, data: dict) -> dict:
        """Основная остановка всех роботов v2 с итогом каждого (T5.3e.5a); ответ — ``DeviceManager.robot_park_all``.

        Порядок отказов: нет исполнителя ``device_io`` -> «идёт остановка хаба» (после хука ``request_stop``) ->
        ``timeout_s``. Исключение — ответом ``status: "error"`` (``_safe_call``), не наружу.
        """
        origin_pair = self._take_origin()
        return self._journaled_all(
            origin_pair,
            "robot_park_all",
            lambda: self._safe_call(self._park_all, data),
            key="robots",
            robots_only=True,
        )

    def _park_all(self, data: dict) -> dict:
        """Без исполнителя команда стояла бы до 33,5 с на потоке приёма (L-9): громкий отказ, роботы не тронуты."""
        # Менеджер команд, не драйвер: заглушки без метода допустимы (как в регистрации с опциями)
        get_info = getattr(self._ctx.command_manager, "get_command_info", None)
        info = get_info("robot_park_all") if callable(get_info) else None
        if not (isinstance(info, dict) and isinstance(info.get("metadata"), dict) and info["metadata"].get("executor")):
            return {"status": "error", "message": "robot_park_all: нет исполнителя device_io"}
        return self._manager.robot_park_all(data, should_stop=lambda: self._shutting_down)

    def cmd_device_safe_stop_all(self, message: dict) -> dict:
        """Безопасная остановка всех подключённых приборов (F1t); ответ — ``DeviceManager.safe_stop_all``.

        Регистрация с ``expects_full_message``: аргументы — ``message["data"]``, ``{timeout_s?}``. Прибор, чей СТОП
        принят после этой команды (``stopped_after`` по ``device_io``), пропускается. Сторож исполнителя — раньше
        чтения ``message["data"]``: без ``device_stop`` команда заняла бы поток приёма до 30 с. Исключение (и сторожа) —
        ответом ``status: "error"`` (``_safe_call``), не наружу.
        """
        origin_pair = self._take_origin()
        return self._journaled_all(
            origin_pair,
            "device_safe_stop_all",
            lambda: self._safe_call(self._safe_stop_all, message),
            key="devices",
            robots_only=False,
        )

    def _safe_stop_all(self, message: dict) -> dict:
        """Сторож исполнителя ``device_stop``, затем ``DeviceManager.safe_stop_all`` с ``stopped`` / ``should_stop``."""
        get_info = getattr(self._ctx.command_manager, "get_command_info", None)
        info = get_info("device_safe_stop_all") if callable(get_info) else None
        if not (isinstance(info, dict) and isinstance(info.get("metadata"), dict) and info["metadata"].get("executor")):
            return {"status": "error", "message": "device_safe_stop_all: нет исполнителя device_stop"}
        data = message.get("data") if isinstance(message, dict) else None
        timeout_s = data.get("timeout_s", 30.0) if isinstance(data, dict) else 30.0
        command_manager = self._ctx.command_manager
        return self._manager.safe_stop_all(
            timeout_s,
            stopped=lambda dev_id: command_manager.stopped_after(message, _DEVICE_IO, dev_id),
            should_stop=lambda: self._shutting_down,
        )

    # ------------------------------------------------------------------ #
    # КОМАНДЫ — Универсальные регистры
    # ------------------------------------------------------------------ #

    def cmd_device_read(self, data: dict) -> dict:
        """Чтение регистра: {device_id, name}."""
        origin_pair = self._take_origin()
        dev_id = data.get("device_id", "")
        name = data.get("name", "")
        return self._journaled(
            origin_pair,
            dev_id,
            "read_register",
            data,
            None,
            lambda _driver, _args: self._manager.read_register(dev_id, name),
            needs_link=False,
            stop_class=False,
        )

    def cmd_device_write(self, data: dict) -> dict:
        """Запись регистров: {device_id, values: {name: value}}."""
        origin_pair = self._take_origin()
        dev_id = data.get("device_id", "")
        values = data.get("values", {})
        return self._journaled(
            origin_pair,
            dev_id,
            "write_registers",
            data,
            None,
            lambda _driver, _args: self._manager.write_registers(dev_id, values),
            needs_link=False,
            stop_class=False,
        )

    def _registered_for_line(self, source: OpSource, spec: OpSpec) -> bool:
        """Сверить фактическую регистрацию, включая возможный отказ исполнителя при старте."""
        info = self._ctx.command_manager.get_command_info(f"{source.prefix}_{spec.name}") or {}
        meta = info.get("metadata") or {}
        return (
            info.get("expects_full_message") is True
            and meta.get("operation") == spec.operation(source.key_from)
            and not meta.get("preempts")
            and meta.get("executor") == (spec.executor or _DEVICE_IO)
            and meta.get("key_from") == source.key_from
        )

    def _line_operation(self, data: dict, envelope: dict, source: OpSource, spec: OpSpec) -> dict:
        subject = data.get("device_id")
        key = data.get(spec.result_key)

        def refuse(code: str, message: str) -> dict:
            reply = {
                "status": "error",
                "stage": "refused",
                spec.result_key: key if type(key) is str else "",
                "reason_code": code,
                "message": message,
            }
            return self._operation_audit.refuse(
                subject if type(subject) is str else "", spec.name, key, envelope, reply
            )

        try:
            data = _operation_arguments(spec, data)
        except ValidationError:
            return refuse("operation.invalid", "некорректные параметры операции")
        subject = data.get("device_id")
        if type(subject) is not str or not subject:
            return refuse("operation.invalid", "некорректные параметры операции")
        publisher = self._operation_publishers.get(subject)
        if (
            envelope.get("origin") != "line"
            or not self._registered_for_line(source, spec)
            or (self._operation_publishers and publisher is None)
            or (publisher is not None and envelope.get("sender") != publisher.route["sender"])
            or not isinstance(key, str)
            or not key
            or not isinstance(data.get("run_token"), str)
            or not data["run_token"]
        ):
            return refuse("operation.not_admitted", "нет допуска операции")
        driver = self._manager.get_driver(subject)
        if (
            driver is None
            or driver.kind != source.kind
            or not driver.is_connected
            or spec.name not in driver.ASYNC_OPS
            or self._intake_closed()
        ):
            return refuse("operation.not_admitted", "нет допуска операции")
        args = {k: v for k, v in data.items() if k not in ("correlation_id", "device_id")}
        change = getattr(self, "_change", None)
        return self._operation_audit.run(
            driver, spec, args, envelope, self._safe_call, before_issue=change.before_issue if change else None
        )

    def _op_command(self, data: dict, source: OpSource, spec: OpSpec) -> dict:
        """Тело сгенерированной команды: данные робота -> ``_robot_data``; операция без связи -> ``_driver_call``;
        прочие -> ``_kind_call`` (тела и тексты отказов прежние).

        Пока приём закрыт паузой (``held`` у меченого исполнителя), операция ``immediate`` вне стоп-класса и без
        ``passes_hold`` отвечает ``preempted``, прибор её не получает. Остаток: команда, прошедшая проверку прямо
        перед закрытием приёма, исполнится (ADR-PH-005).
        """
        origin_pair = self._take_origin()
        if spec.result_key:
            envelope = data if "command" in data else {}
            data = envelope.get("data", data)
            if not isinstance(data, dict):
                return self._operation_audit.refuse(
                    "",
                    spec.name,
                    "",
                    envelope,
                    {"status": "error", "stage": "refused", "reason_code": "operation.invalid"},
                )
            if envelope.get("origin") == "line" or spec.result_key in data or "run_token" in data:
                return self._line_operation(data, envelope, source, spec)
        elif spec.args_model is not None:
            raw = data
            try:
                data = _operation_arguments(spec, {k: v for k, v in raw.items() if k != "job_id"})
            except ValidationError:
                reply = {
                    "status": "error",
                    "reason_code": "operation.invalid",
                    "message": "некорректные параметры операции",
                }
                return self._operation_audit.sync(
                    origin_pair, raw.get("device_id"), spec.name, raw, None, refusal=("operation.invalid", reply)
                )
            for k in ("job_id", "correlation_id"):
                if k in raw:
                    data[k] = raw[k]
        if spec.immediate and not spec.preempts and not spec.passes_hold and self._intake_closed():
            reply = {"success": False, "error": "preempted"}
            if source.route == "data":
                return reply
            return self._operation_audit.sync(
                origin_pair, data.get("device_id"), spec.name, data, None, refusal=("preempted", reply)
            )
        if source.route == "data":
            return self._robot_data(data, spec.name)
        if spec.needs_link is False:
            return self._driver_call(data, source.kind, spec.name, origin_pair=origin_pair)
        return self._kind_call(data, source.kind, spec.name, origin_pair=origin_pair)

    def _intake_closed(self) -> bool:
        """Приём закрыт паузой: хотя бы у одного исполнителя с меткой ``preempt_on_pause`` истинно ``held``."""
        executors = getattr(getattr(self._ctx, "services", None), "executor_manager", None)
        method = getattr(executors, "preempt_on_pause", None)
        if not callable(method):
            return False  # менеджера исполнителей нет: закрывать нечем
        try:
            marked = list(method())
        except Exception as exc:
            # fail-closed (как у оркестратора): перечень не получен — приём считаем закрытым, но не молча
            self._ctx.log_error(
                f"device_hub: перечень исполнителей с меткой паузы не получен ({exc!r}) — приём считается закрытым"
            )
            return True
        return any(executor.held for executor in marked)

    # ------------------------------------------------------------------ #
    # Состояние камер. Операции SDK принадлежат только процессу захвата.

    def _camera_view(self, data: dict) -> dict:
        dev_id = data.get("device_id")
        if not isinstance(dev_id, str) or not dev_id:
            return {"status": "error", "message": "device_id обязателен"}
        try:
            entry = self._manager.get(dev_id)
        except DeviceHubError as exc:
            return {"status": "error", "message": str(exc)}
        key = camera_key(entry.kind, entry.params)
        if not key:
            return {"status": "error", "message": "не задан идентификатор камеры"}
        owner = self._camera_owners.view(key)
        error = camera_error(owner)
        if error or owner is None:
            return {"status": "error", "message": error or NO_OWNER}
        return {**owner, "status": "ok"}

    def cmd_camera_owner(self, data: dict) -> dict:
        view = self._camera_view(data)
        if view["status"] != "ok":
            return view
        return {k: view[k] for k in ("status", "process", "plugin", "state", "ts")}

    def cmd_camera_read_params(self, data: dict) -> dict:
        from copy import deepcopy

        view = self._camera_view(data)
        if view["status"] != "ok":
            return view
        return {
            k: deepcopy(view.get(k))
            for k in ("status", "process", "plugin", "ts", "profile", "params", "params_status", "param_errors")
        }

    def cmd_camera_list_devices(self, data: dict) -> dict:
        """Only devices published by capture processes. No bus scan in the hub."""
        driver = data.get("driver")
        if not isinstance(driver, str) or not driver.strip():
            return {"status": "error", "message": "driver обязателен"}
        return {"status": "ok", "scope": "published", "devices": self._camera_owners.devices(driver)}

    def cmd_hik_enum(self, data: dict) -> dict:
        return {"status": "error", "message": "известные камеры доступны через camera_list_devices driver=mvs"}

    def _camera_control_refused(self, data: dict) -> dict:
        owner = self._camera_view(data)
        process = owner.get("process", "захвата")
        return {"status": "error", "message": f"хаб камерой не владеет, отправьте команду в процесс {process}"}

    def cmd_hik_open(self, data: dict) -> dict:
        self._take_origin()
        return self._camera_control_refused(data)

    def cmd_hik_close(self, data: dict) -> dict:
        self._take_origin()
        return self._camera_control_refused(data)

    def cmd_hik_get_params(self, data: dict) -> dict:
        self._take_origin()
        return {"status": "error", "message": "используйте camera_read_params"}

    def cmd_hik_set_params(self, data: dict) -> dict:
        self._take_origin()
        return self._camera_control_refused(data)

    def cmd_hik_release(self, data: dict) -> dict:
        self._take_origin()
        return {"status": "ok", "released": []}


def _operation_arguments(spec: OpSpec, data: dict) -> dict:
    model = spec.argument_type()
    if model is None:
        return data
    payload = {k: v for k, v in data.items() if k != "correlation_id"}
    return model.model_validate(payload).model_dump(exclude_unset=True)


def _make_op_command(source: OpSource, spec: OpSpec) -> Callable[[DeviceHubPlugin, dict], dict]:
    """Метод ``cmd_<префикс>_<операция>``: фабрика замыкания над ``(source, spec)``, не над переменной цикла (Т4)."""

    def command(self: DeviceHubPlugin, data: dict) -> dict:
        return self._op_command(data, source, spec)

    command.__name__ = command.__qualname__ = f"cmd_{source.prefix}_{spec.name}"
    command.__doc__ = spec.description or f"{source.prefix}: {spec.name}"
    return command


def install_op_commands(cls: type[DeviceHubPlugin], sources: Sequence[OpSource]) -> None:
    """Сгенерировать команды из описаний операций: метод ``cmd_<имя>``, строка ``commands`` и ``_op_commands``.

    Pre: ``cls`` — ``DeviceHubPlugin`` или его подкласс; ``sources`` — источники для ``command_table``.
    Post: для каждой строки ``command_table(sources)`` у ``cls`` есть метод ``cmd_<имя>``,
        ``cls.commands[<имя>] == "cmd_<имя>"`` и ``cls._op_commands[<имя>] == (source, spec)``. Словари ``commands`` и
        ``_op_commands`` пишутся в собственные словари ``cls`` (copy-on-write: родитель не меняется).
    Raises: ``ValueError`` — имя уже есть в ``cls.commands`` или атрибут ``cmd_<имя>`` уже есть у ``cls``, либо
        конфликт описаний в ``command_table``; при отказе ``cls`` не меняется.
    """
    _install_table(cls, command_table(sources))


def install_kind_commands(cls: type[DeviceHubPlugin]) -> None:
    """Команды подкласса со своей таблицей видов ``device_kinds`` (зовёт ``DeviceHubPlugin.__init_subclass__``).

    Pre: ``cls`` — подкласс ``DeviceHubPlugin``, ``device_kinds`` задан в его теле.
    Post: у ``cls`` есть команда каждой строки ``command_table(command_sources(cls.device_kinds))``; новые имена
        поставлены (copy-on-write, родитель не меняется), одноимённые команды родителя остались.
    Raises: ``ValueError`` — одноимённая команда родителя с другим видом / путём / ключом / ``OpSpec``, или команда
        родителя, которой нет в таблице подкласса (снять сгенерированную команду подклассом нельзя).
    """
    table = command_table(command_sources(cls.device_kinds))
    inherited = cls._op_commands

    def same(a: tuple[OpSource, OpSpec], b: tuple[OpSource, OpSpec]) -> bool:
        return (a[0].kind, a[0].route, a[0].key_from, a[1]) == (b[0].kind, b[0].route, b[0].key_from, b[1])

    dropped = sorted(set(inherited) - set(table))
    changed = sorted(name for name in table if name in inherited and not same(table[name], inherited[name]))
    if dropped or changed:
        raise ValueError(
            f"{cls.__name__}: таблица видов расходится с командами родителя: нет {dropped}, иначе {changed}"
        )
    _install_table(cls, {name: row for name, row in table.items() if name not in inherited})


def _install_table(cls: type[DeviceHubPlugin], table: dict[str, tuple[OpSource, OpSpec]]) -> None:
    """Поставить строки таблицы команд у ``cls`` (copy-on-write); занятое имя — ``ValueError``, ``cls`` не меняется."""
    for name in table:
        if name in cls.commands or hasattr(cls, f"cmd_{name}"):
            raise ValueError(f"команда {name!r} уже есть у {cls.__name__}")
    if not table:
        return
    if "commands" not in cls.__dict__:
        cls.commands = dict(cls.commands)
    if "_op_commands" not in cls.__dict__:
        cls._op_commands = dict(cls._op_commands)
    for name, (source, spec) in table.items():
        method = f"cmd_{name}"
        setattr(cls, method, _make_op_command(source, spec))
        cls.commands[name] = method
        cls._op_commands[name] = (source, spec)


install_op_commands(DeviceHubPlugin, command_sources(DeviceHubPlugin.device_kinds))
