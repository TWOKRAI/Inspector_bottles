"""
ProcessManagerProcess — процесс-оркестратор (Refactored).

Наследуется от ProcessModule. Использует композицию:
    ProcessRegistry + ProcessPriority + ProcessStatusMonitor + ProcessMonitor.

Порядок shutdown:
    ProcessMonitor → ProcessRegistry.stop_all → WorkerManager → ConsoleManager → super
"""

import copy
from dataclasses import replace
import inspect
import math
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from ...command_module import DEFERRED
from ...config_module.feature_flags import is_enabled
from ...console_module import ConsoleManager
from ...error_module.interfaces import SubsystemStartFailed
from ...logger_module.channels.log_channel import (
    find_foreign_log_roots,
    sweep_log_dir_tree,
)
from ...process_module import ProcessModule
from ...process_module.configs.observability_layers import ORCHESTRATOR_PROCESS_NAME
from ...process_module.health.schema import READINESS_FIELDS, readiness_path
from ...process_module.progress import ProgressTracker, progress_path
from ...shared_resources_module import QueueRegistry
from ...shared_resources_module.qos import DEFAULT_FRAME_RING_DEPTH
from ...shared_resources_module.queues.core.reader_gone import retire_queue, set_reader_gone
from ..core.process_priority import ProcessPriority
from ..core.process_registry import ProcessRegistry
from ..core.stop_budget import (
    KILL_RESERVE_S,
    MAX_STOP_WINDOW_KEY,
    SHUTDOWN_TIMEOUT_KEY,
    STOP_WAVE_MAIN,
    has_last_wave,
    outer_graceful_s,
    stop_budget,
    valid_window_s,
)
from ..core.process_status import ProcessStatusMonitor
from ..core.run_flag import RunFlag
from ..monitor import ProcessMonitor
from ..platforms import get_platform_adapter
from .backend_ctl_endpoint import (
    setup_backend_ctl_channel,
    teardown_backend_ctl_channel,
)
from .observability_broker import POINT_COMMANDS
from .inspection_drain import InspectionAdmission, drain_participants, drain_routes, pending_results
from .pre_stop import PreStopStep, parse_pre_stop, run_pre_stop_step
from .run_config import RunConfig, run_config_value
from .run_state import (
    AutostartLatch,
    EvalInput,
    RunState,
    auto_restart_config_reason,
    evaluate,
    has_blocking,
    restart_window,
    run_view,
    stop_unconfirmed_reason,
    transition,
    unconfirmed_stop,
)
from .topology_manager import TopologyManager

#: 4.4 (ревью, R4): ленивое создание брокера зовут два read-потока канала
#: (наблюдатель ответа и закрытие сессии) — без лока «проверь-и-создай» МОЖЕТ дать
#: два брокера (показано тестом только с замедленным на 50 мс ``__init__``), и память
#: закрытых сессий одного не видна другому.
_BROKER_INIT_LOCK = threading.Lock()


#: Task 1.2a gui-graceful-close (ADR-PMM-041): фазы хода системного стопа (``pre_stop`` ставит 1.4,
#: ``last_wave`` — 1.3) и ключи ``system.stop.*``, которые идут в стор.
_SYSTEM_STOP_PHASES = ("pre_stop", "children", "last_wave", "done")
_SYSTEM_STOP_STORE_KEYS = ("phase", "mode", "initiator", "started_at")
#: Служебный ключ ``data`` команды ``system.shutdown``: отправитель внешнего ``process.command``
#: (ставит только ``_handle_process_command``; другим командам не подмешивается).
_SHUTDOWN_SENDER_KEY = "_sender"
#: Предел длины ``initiator`` в ``system.stop`` (символов): отправитель конверта — чужая строка.
_SHUTDOWN_INITIATOR_MAX = 64
#: C-88 (ADR-PMM-045): после ``done`` PM ещё недолго отвечает на ``supervision.status``, если снимок
#: опрашивают прямо сейчас. Читаются в момент вызова (не параметры по умолчанию): тесты подменяют.
#: Свежесть: последний ответ ``supervision.status`` во время стопа моложе этого срока (с).
_STATUS_OBSERVER_FRESH_S = 0.25
#: Потолок ожидания снимка с ``done`` (с).
_STATUS_LINGER_S = 0.5
#: Пауза после снимка с ``done``: ответ уходит потоком адаптера моста уже после возврата обработчика (с).
_STATUS_FLUSH_S = 0.05


class _EnvelopeSender(str):
    """Отправитель конверта ``process.command``, вложенный самим PM (Task 1.2a, ADR-PMM-041).

    Тип — метка происхождения: строку ``_sender`` из ``data`` клиента (через IPC приходит только
    ``dict``/``str``) ``_cmd_system_shutdown`` не примет, принимает только этот тип."""

    __slots__ = ()


def _merge_cmd_args(data: dict | None, kwargs: dict) -> dict:
    """Унифицировать вызов из Dispatcher(data_dict) и прямой(kwargs)."""
    if isinstance(data, dict):
        kwargs.update(data)
    return kwargs


#: Раскладка собственных очередей хаба (Ф7.3 вынесла её из тела ``initialize``).
#: Константа, а не литерал внутри метода: иначе проверить состав можно было бы
#: только чтением исходника, то есть страж сторожил бы текст, а не раскладку.
#: "state" — паритет с детьми (подписчиков state.changed у PM нет).
#: "observability" — по существу: через хаб идёт relay записей детей внешнему
#: подписчику (Ф1.7), и без своей очереди хвост остался бы в system-почте хаба,
#: где Б-6 намерил 97 066 отказов доставки.
HUB_QUEUES: dict[str, Any] = {
    "system": {"maxsize": 100},
    "data": {"maxsize": 50},
    "state": {"maxsize": 8},
    "observability": {"maxsize": 256},
}


def _restart_policy_invalid_reason(name: str) -> dict:
    """Причина «per-process ``restart_policy`` негоден»: ``failure`` / ``config``, значения входа не называет."""
    return {"node": name, "severity": "failure", "reason": f"restart_policy негоден: {name}", "source": "config"}


class ProcessManagerProcess(ProcessModule):
    """
    Процесс-оркестратор: управляет всеми процессами системы.

    Реализует IProcessManagerProcess.
    Композиция: ProcessRegistry + ProcessPriority + ProcessStatusMonitor + ProcessMonitor.

    Жизненный цикл:
        __init__  → _create_components()
        initialize() → super().initialize() → _create_processes_from_config() → monitor.start()
        shutdown() → monitor.stop() → registry.stop_all() → console.shutdown() → super()
    """

    #: Task 1.2a (О6, ADR-PMM-036): полный словарь окон стопа при неприложенном бюджете.
    DEFAULT_STOP_BUDGET: dict = stop_budget(None)

    #: Stoppable детей PM (``_ChildrenStop``); ``None`` до регистрации в ``work``.
    _children_stop: Any = None
    #: Срок первого принятого ``system.shutdown mode=force``, с (ADR-PMM-038): повтор отвечает им.
    _force_deadline_s: float | None = None
    #: Task 1.9b (D1/D4): стоп детей PM начат (``_ChildrenStop.request_stop``). Уровень класса — чтобы
    #: атрибут был у любого экземпляра, в том числе собранного в тестах через ``__new__`` (``make_pm``).
    _children_stopping: bool = False
    #: Task 1.2a gui-graceful-close (ADR-PMM-041): ход системного стопа для ``supervision.status`` —
    #: ``phase / mode / initiator / started_at / deadline_at / pre_stop_step``; ``None`` — стоп не начат.
    #: Уровень класса — как ``_children_stopping``: PM из тестов (``__new__``) отвечает ``system_stop: None``.
    #: Читается и пишется только под ``_system_stop_lock`` и только помощниками ``*_system_stop*``.
    _system_stop_info: dict | None = None
    #: Значения ``system.stop.*``, уже записанные в стор (под ``_system_stop_publish_lock``); ``None`` — ни одной.
    _system_stop_published: dict | None = None
    #: Task 1.9b (D1): исполнитель операций жизненного цикла и два адаптера над ним; ``None`` до ``initialize()``.
    _lifecycle_executor: Any = None
    _lifecycle_submit: Any = None
    _transition_gate: Any = None
    #: Task 1.4 (ADR-PMM-044): принятые шаги ``pre_stop`` и их исполнитель ``pm-pre-stop``; без шагов —
    #: пусто и ``None`` (ноль потоков). Уровень класса — PM из ``__new__`` отвечает как граф без шагов.
    _pre_stop_steps: tuple = ()
    _pre_stop_executor: Any = None
    #: Источник отмены шагов, поставленный путём ``force`` (``"force"``); ``None`` — не ставился.
    _pre_stop_cancel_reason: str | None = None
    #: Task 1.1 system-run-state: состояние работы системы и событие ``run_event``. Уровень класса — PM из
    #: ``__new__`` (``make_pm``) отвечает и пишет машину без ``_create_components()``. Пишет только
    #: ``_run_apply`` под ``_run_lock``; ``_run_event`` — ``RunFlag`` (байт без межпроцессного замка,
    #: ADR-PMM-047), детям уходит через ``ProcessRegistry``.
    _run_event: Any = None
    #: Task 2.7d (ADR-PMM-051): второй ``RunFlag`` — «``running`` и нет хода системного стопа», при любом
    #: ``run_gate``; детям уходит путём ``run_event``. Пишет только ``_run_active_sync_locked`` под ``_run_lock``.
    #: ``None`` — PM из ``__new__`` без ``_create_components()``: писать некуда.
    _run_active: RunFlag | None = None
    _run_state: RunState = RunState.booting
    _run_gate: bool = False
    #: S3c (ADR-PMM-050): латч автостарта «взведён до первого ready»; решает только под ``_run_lock`` в
    #: ``_run_apply``. Уровень класса — выключенный (PM из ``__new__`` без ``_create_components()`` не стартует сам).
    _run_autostart: AutostartLatch = AutostartLatch(False)
    _run_since: float = 0.0
    #: Поколение работы (ревью Ф1, m2; Win-C): +1 при каждом входе в ``running``, читается и пишется под ``_run_lock``.
    #: Такт, чья оценка начата в другом поколении, устарел. Счётчик, а не метка времени: на Windows
    #: ``time.monotonic()`` — ``GetTickCount64`` с шагом 15,625 мс, начало оценки и START попадают в один квант и
    #: строгое сравнение меток ложно. Наружу не публикуется — ``since`` остаётся ``time.time()``.
    _run_generation: int = 0
    _consumers_ready_event: RunFlag | None = None
    _consumers_generation: int = 0
    _consumers_since: float = 0.0
    _capture_permitted_since: float = 0.0
    _run_ready: bool = True
    #: Значения ``system.run.*``, уже записанные в стор (под ``_run_publish_lock``); ``None`` — ни одной.
    _run_published: dict | None = None
    #: Task 1.3: текущие причины готовности (``evaluate``) и последняя авария ``{at, reasons, acknowledged_at}``.
    #: Пишет только ``_run_apply`` под ``_run_lock`` и ЗАМЕНЯЕТ значение целиком (никогда не мутирует на месте:
    #: значение уровня класса общее для всех PM). ``tuple`` — неизменяемое пустое умолчание.
    _run_reasons: tuple | list = ()
    _run_last_fault: dict | None = None
    #: Task 1.4: срок ожидания ``paused`` по умолчанию (конфиг PM ``run_stop_timeout_s``), срез опроса листьев, с.
    _DEFAULT_RUN_STOP_TIMEOUT_S: float = RunConfig.model_fields["run_stop_timeout_s"].default
    _STOP_POLL_S = 0.05
    #: Task 1.4: «не подтвердили остановку» ``{процесс: N}`` (N — срок ожидания ``paused``); пишет только код под
    #: ``_unconfirmed_lock`` и ЗАМЕНЯЕТ значение целиком (как ``_run_reasons``: уровень класса общий для всех PM).
    _run_unconfirmed: dict = {}
    #: Task 1.8: окно перезапуска процессов с флагом ``run_auto_restart`` — ``{процесс: когда у него появился failure}``
    #: (``time.time()``, часы листов готовности) и срок окна по умолчанию (конфиг PM ``run_restart_grace_s``), с.
    #: Ведёт только тик под ``_run_restart_lock`` (``restart_window``) и ЗАМЕНЯЕТ значение целиком (как
    #: ``_run_unconfirmed``: уровень класса общий для всех PM); остальные оценки только читают ссылку.
    _DEFAULT_RUN_RESTART_GRACE_S: float = RunConfig.model_fields["run_restart_grace_s"].default
    _run_down_since: dict = {}
    #: Task 1.4: остановка в аварии завершена (все ``paused``/не живы или срок истёк); ``ack`` (Task 1.7) читает
    #: признак. Сбрасывается при входе в ``fault`` и выходе из него (под ``_run_lock``); ``_fault_seq`` — номер аварии:
    #: поздняя последовательность старой аварии признак новой не ставит.
    _fault_stop_done: bool = False
    _fault_seq: int = 0
    #: Task 1.4: STOP с шагами ``pre_stop`` держит ``run_event`` взведённым в ``stopping`` до конца шагов.
    _run_stop_hold: bool = False
    _shutdown_after_drain: bool = False
    # Compare OS process objects, not reusable PIDs. An incomplete inspection
    # requires a fresh path before a new admission, even after operator ack.
    _inspection_instances: dict | None = None
    _incomplete_inspection: bool = False
    _inspection_admission: InspectionAdmission | None = None
    _products_allowed: bool = False
    #: Task 1.3: листья ``processes.<n>.readiness``, уже записанные в стор (``{имя: {поле: значение}}``);
    #: пишет только ``_publish_readiness_leaves`` под ``_readiness_publish_lock``.
    _readiness_published: dict | None = None
    #: Task 1.3b: шкала загрузки ``system.progress.boot``. Ведёт ТОЛЬКО ``initialize()`` (initialize-поток, один
    #: писатель: ``ProgressTracker`` не потокобезопасен). ``None`` — шкалы нет (нет стора) или она закрыта
    #: ``finish``; тогда все хуки шкалы ничего не делают (рестарт, apply, итог STOP лист ``boot`` не трогают).
    _boot_progress: ProgressTracker | None = None
    #: Число процессов, прошедших валидацию (N), и число стартованных (k) — для долей и метки «запущено k из N».
    _boot_total: int = 0
    _boot_started: int = 0
    #: Объединение готовых по ВСЕМ вызовам барьера (гейты волн возвращают подмножества); ``None`` — шкалы нет.
    _boot_ready: set | None = None
    #: Веса шкалы по фазам, не по времени: стор поднят 5, «запущен» 45 (k из N), «готов» 50 (результат барьера).
    _BOOT_PROGRESS_STEPS = [("store", 5), ("started", 45), ("ready", 50)]
    #: Task 1.3: интервал heartbeat по умолчанию, сек — как ``ProcessHeartbeat.start()`` (``heartbeat_interval``, 5.0).
    _DEFAULT_HEARTBEAT_INTERVAL_S = 5.0
    #: Task 1.3: молчание = ``3 x`` интервал heartbeat (design.md §3.3).
    _READINESS_STALE_FACTOR = 3.0

    def __init__(
        self,
        name: str = ORCHESTRATOR_PROCESS_NAME,
        shared_resources=None,
        config: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(name, shared_resources, config or {})
        self._process_configs: dict[str, dict[str, Any]] = {}
        # Трекинг активных wire-каналов (wire_key → метаданные)
        self._active_wires: dict[str, dict[str, Any]] = {}
        # Дебаунс hot-swap: in-flight guard + cooldown (см. apply_topology).
        self._replace_in_progress: bool = False
        self._last_replace_ts: float = 0.0
        # Ф3.1 (routing-epoch): монотонный epoch рассылок + авторитетная карта
        # incarnation'ов процессов. Под _routing_lock (мутируется из handler'ов и
        # lifecycle-путей). См. _bump_routing_epoch / _broadcast_routing_refresh.
        self._routing_epoch: int = 0
        self._incarnations: dict[str, int] = {}
        self._routing_lock = threading.Lock()
        # Поколения рассылок (R4/ревью-1): «этот конверт ещё последний?». Здесь же,
        # а не только лениво, чтобы первое касание было заведомо однопоточным.
        self.__dict__["_broadcast_generations_map"] = {}
        self.__dict__["_broadcast_generations_lock_obj"] = threading.Lock()
        # Task 1.2a gui-graceful-close: листовые локи хода стопа — здесь, чтобы первое касание было
        # однопоточным; запасной путь в свойствах — для PM из тестов (``__new__``).
        self.__dict__["_system_stop_lock_obj"] = threading.Lock()
        self.__dict__["_system_stop_publish_lock_obj"] = threading.Lock()
        # Task 1.1 system-run-state: листовой замок машины работы и замок её публикации — тем же образцом.
        self.__dict__["_run_lock_obj"] = threading.Lock()
        self.__dict__["_run_publish_lock_obj"] = threading.Lock()
        # Ф2 Task 2.1 (правда supervision): замена инстанса видима БЕЗ участия
        # incarnation. При откате ``restart_reuse_queues: true`` incarnation осознанно
        # не растёт (ADR-PMM-014, ADR-PMM-054), поэтому маркер «до/после рестарта» — пара
        # pid + instance_restarts: pid берётся из ОС в момент запроса,
        # instance_restarts инкрементируется на КАЖДЫЙ успешный restart_process.
        # Имя честное: сюда попадают И ручные рестарты, И авто-рестарты
        # supervision — монитор перезапускает упавшего той же командой
        # ``process.restart`` (process_monitor: _dispatch_due_restarts), поэтому
        # «manual» было бы ложью. Отличие от restart_count монитора: тот считает
        # краш-рестарты в окне (история монитора), этот — фактические замены
        # инстанса, выполненные оркестратором.
        self._instance_restarts: dict[str, int] = {}
        self._instance_started_at: dict[str, float] = {}
        # C-36 (ADR-PMM-054): сколько замков чтения найдено осиротевшими на рестартах процесса.
        self._orphaned_read_locks: dict[str, int] = {}
        self._create_components()

    def _create_components(self) -> None:
        """Создать внутренние компоненты оркестратора."""
        process_data = self.shared_resources.get_process_data(self.name) if self.shared_resources else None
        custom = process_data.custom if process_data and process_data.custom else {}
        from multiprocessing import Event as _MpEvent

        self.stop_event = custom.get("stop_event") or _MpEvent()
        # Event для сигнализации готовности системы (ADR-116).
        # Выставляется в конце initialize() — SystemLauncher ждёт его в wait_until_ready().
        self._system_ready_event = custom.get("system_ready_event")
        # ОБЩИЙ system-wide stop: PM наблюдает его в lifecycle (run_process_function)
        # и пробрасывает детям через ProcessRegistry — любой процесс взвёл → все гаснут.
        # Берём из shared_resources (НЕ из custom: custom рассылается монитором через
        # Queue, а сырой mp.Event на Windows-spawn пиклится только через inheritance).
        self._system_stop_event = self.shared_resources.get_system_stop_event() if self.shared_resources else None

        queue_registry = self._resolve_queue_registry()

        platform_adapter = get_platform_adapter()

        # Task 1.11 (DESIGN 2, 7): потолок окон стопа детей ``C`` — один раз, до реестра и ``_budget()``.
        self._stop_window_ceiling_s = self._read_stop_window_ceiling()
        # Task 1.3 (ADR-PMM-043): есть ли волна ``last`` — ОДИН раз при старте, из ``processes_config`` (к
        # ``initialize`` ``_process_configs`` ещё пуст). ``topology.apply`` его не пересчитывает (ограничение ADR-043).
        self._has_last = has_last_wave(self.get_config("processes_config"))

        # Task 1.1 system-run-state: событие работы — ДО реестра (реестр строится из ``__init__``, позже
        # ``initialize()`` отдал бы ему ``None``). ``run_gate: true`` — снято до ``system.run.start``;
        # иначе взведено сразу и PM его больше не трогает (машина наблюдаемая, не гейтящая).
        run_gate, gate_ok = run_config_value("run_gate", self.get_config("run_gate"))
        if not gate_ok:
            self._log_warning("run_gate негоден (нужно true или false) — гейт работы выключен")
        self._run_gate = run_gate is True
        # S3c (ADR-PMM-050): автостарт один раз за boot — читается один раз, как ``run_gate`` (ADR-PMM-049).
        # Без гейта событие работы взведено с boot, START источникам ничего не меняет: ключ не действует.
        autostart, autostart_ok = run_config_value("run_autostart", self.get_config("run_autostart"))
        if not autostart_ok:
            self._log_warning("run_autostart негоден (нужно true или false) — автостарт выключен")
        elif autostart is True and not self._run_gate:
            self._log_warning("run_autostart без run_gate — автостарт не действует")
        self._run_autostart = AutostartLatch(autostart is True and self._run_gate)
        self._run_state = RunState.booting
        self._run_since = time.time()
        self._run_ready = True
        self._run_stale_warned: set[str] = set()  # типы исключений чтения срока молчания, о которых уже был WARNING
        # Task 1.10 (ADR-PMM-047): ``RunFlag``, не ``mp.Event`` — у того каждое обращение берёт межпроцессный замок,
        # а ребёнок, убитый внутри ``is_set()``, держит его вечно и вешает PM под ``_run_lock`` (F3 ревью Ф1).
        self._run_event = RunFlag()
        self._consumers_ready_event = RunFlag()
        if not self._run_gate:
            self._run_event.set()
        # Task 2.7d (ADR-PMM-051): флаг запрета команд плагина — снят до первого ``running``, при любом ``run_gate``.
        self._run_active = RunFlag()

        self._process_registry = ProcessRegistry(
            logger=self,
            queue_registry=queue_registry,
            config_manager=None,
            shared_resources=self.shared_resources,
            system_stop_event=self._system_stop_event,
            routing_meta_fn=self._routing_meta_snapshot,
            # Task 5.4 (ADR-PMM-034): то же событие, что PM взводит в _announce_ready,
            # уезжает детям на чтение — источники ждут его перед первым produce().
            system_ready_event=self._system_ready_event,
            # Task 1.1 (ADR-PMM-035): окна стопа ребёнку — словарь чисел из того же
            # shutdown_timeout, которым PM останавливает детей. Считается здесь один раз.
            child_stop_budget=stop_budget(self.get_config(SHUTDOWN_TIMEOUT_KEY)),
            # Task 1.11: потолок окон stop_window_s; None — потолок = g (числа те же, что без ключей).
            max_stop_window_s=self._stop_window_ceiling_s,
            # Task 1.1 system-run-state: событие работы детям на чтение (путь ADR-PMM-034).
            run_event=self._run_event,
            consumers_ready_event=self._consumers_ready_event,
            # Task 2.7d (ADR-PMM-051): флаг запрета команд плагина — тем же путём.
            run_active=self._run_active,
        )
        # Task 1.8 (L-9, ADR-PMM-037): ожидание стопа ребёнка вычерпывает каналы PM в буфер роутера.
        self._process_registry.stop_wait_idle = self._stop_wait_idle
        # Task 1.9b (D4, I1): системный стоп прерывает стоп ребёнка по одному (``_stop_many``) без terminate.
        self._process_registry.stop_abort = self._pm_stopping
        self._stop_wait_pump_error_logged = False
        self._priority = ProcessPriority(logger=self, platform_adapter=platform_adapter)
        self._status = ProcessStatusMonitor(self._process_registry.os_processes)

        # Настройки монитора из конфига ProcessManager
        monitor_poll = float(self.get_config("monitor_poll_interval") or 0.5)
        heartbeat_timeout = float(self.get_config("heartbeat_timeout") or 15.0)

        # RestartPolicy из конфига (dict -> SchemaBase) или default.
        # Ф4-добор (владелец 2026-07-08): авто-рестарт ВСЕХ процессов по умолчанию —
        # конвейер работает только целиком, частичная живучесть = ложная надёжность.
        # Глобальный дефолт enabled=True (protected gui/PM монитор всё равно skip;
        # per-process рецепт перекрывает; окно give-up Ф3.6 ловит crash-loop).
        # Безопасность обеспечивают ГРОМКИЕ supervisor-события (не прячут баг).
        # Откат: env FW_AUTORESTART=0 или restart_policy.enabled в конфиге.
        from ..core.restart_policy import RestartPolicy

        restart_cfg = self.get_config("restart_policy")
        if isinstance(restart_cfg, dict):
            restart_policy = RestartPolicy(**restart_cfg)
        else:
            _autorestart_on = is_enabled("FW_AUTORESTART")
            restart_policy = RestartPolicy(enabled=_autorestart_on)

        self._process_monitor = ProcessMonitor(
            self,
            poll_interval=monitor_poll,
            heartbeat_timeout=heartbeat_timeout,
            restart_policy=restart_policy,
        )
        self._console_manager: ConsoleManager | None = None
        self._topology_manager: TopologyManager | None = None
        self._state_store_manager = None
        # backend-control endpoint (SocketChannel), поднимается при BACKEND_CTL=1
        self._backend_ctl_channel = None

    def _resolve_queue_registry(self):
        """Получить QueueRegistry из shared_resources или создать новый."""
        if self.shared_resources:
            try:
                if hasattr(self.shared_resources, "queue_registry"):
                    return self.shared_resources.queue_registry
                registry = getattr(self.shared_resources, "process_state_registry", None)
                if registry and hasattr(registry, "queue_registry"):
                    return registry.queue_registry
            except Exception:  # nosec B110 — fallback к локальному QueueRegistry
                pass
        # Fallback: создать локальный QueueRegistry
        queue_registry = QueueRegistry(
            manager_name="queue_registry",
            process_state_registry=(self.shared_resources.process_state_registry if self.shared_resources else None),
        )
        queue_registry.initialize()
        return queue_registry

    def _setup_console_manager(self) -> None:
        """Создать ConsoleManager только если включён в конфиге."""
        console_enabled = self.get_config("console_enabled")
        if not console_enabled:
            return
        logger = self.logger_manager if hasattr(self, "logger_manager") else None
        self._console_manager = ConsoleManager(
            manager_name="console_manager",
            managers={"logger": logger} if logger else {},
        )

    def _log_active_feature_flags(self) -> None:
        """Boot-лог активных ``FW_*``-маркеров движка (наблюдаемость, раз на старте).

        Единая точка: оркестратор пишет в штатный LoggerManager, какие маркеры
        отклонены от дефолта (и откуда — env/alias), чтобы активная конфигурация
        dark-launch была видна в логах и сводилась в мониторинг. Advisory
        requires-нарушения (напр. zero-copy без handle-cache) — WARNING; жёсткое
        enforcement остаётся у владельца ресурса. НЕ на hot-path, boot не роняет.
        """
        try:
            from ...config_module.feature_flags import list_flags, validate

            states = list_flags()
            active = [s for s in states if s.value != s.default]
            if active:
                summary = ", ".join(f"{s.name}={s.value}({s.source})" for s in active)
                self._log_info(f"FW_*-маркеры (не дефолт): {summary}")
            else:
                self._log_info("FW_*-маркеры: все на дефолте")
            for problem in validate({s.name: s.value for s in states}):
                self._log_warning(f"FW_*-маркер: {problem}")
        except Exception as exc:  # noqa: BLE001 — наблюдаемость не должна ронять boot
            self._log_error(f"feature_flags boot-log: {exc}")

    def initialize(self) -> bool:
        """Инициализация: ProcessModule + создание процессов из config + запуск монитора."""
        if getattr(self, "_root", None) is not None:
            return super().initialize()  # защита ProcessModule: повтор не пересобирает и не запускает шаги PM
        try:
            # Регистрация ProcessManager для приёма команд (system.shutdown от GUI и др.)
            if self.shared_resources:
                self.shared_resources.register_process(self.name, {"queues": dict(HUB_QUEUES)})

            if not super().initialize():
                return False

            start_writers = getattr(getattr(self, "document_sink", None), "start_document_writers", None)
            if callable(start_writers):
                self._process_registry.document_channels = start_writers()

            # Task 1.9b (D1): исполнитель и адаптеры СТРОГО до _register_builtin_commands —
            # строковое имя исполнителя в register_command разрешается при регистрации.
            if not self._setup_lifecycle_executor():
                return False
            self._setup_pre_stop()

            self._setup_console_manager()
            self._setup_topology_manager()
            self._setup_state_store()
            # Task 1.1 system-run-state: первая публикация состояния работы (booting) — как только есть стор.
            self._publish_run_state()
            # Task 1.3b: шкала загрузки — «стор поднят» (5 %); дальше хуки в старте процессов и барьерах.
            self._boot_progress_begin()
            self._register_builtin_commands()
            self._log_active_feature_flags()

            processes_config = self.get_config("processes_config") or {}
            self._sweep_orphaned_log_dirs(self._live_process_names(processes_config))
            self._warn_foreign_log_roots()
            if isinstance(processes_config, dict) and processes_config:
                self._create_processes_from_config(processes_config)

            self._process_monitor.start()

            # Router endpoint: другие процессы могут слать команды через Router (AD-8).
            # P4.4.1 (B2): process.command — обычная команда CommandManager (kind-router
            # по type=command зовёт CM). manages_own_reply=True: handler строит свой
            # process.command.response сам → транспортный авто-reply пропускается.
            if self.command_manager:
                self.command_manager.register_command(
                    "process.command",
                    self._handle_process_command,
                    expects_full_message=True,
                    metadata={"description": "Router endpoint: вложенная команда PM", "manages_own_reply": True},
                    tags=["system"],
                )
            elif self.router_manager:  # fallback (нет CommandManager) — прежний прямой путь
                self.router_manager.register_message_handler("process.command", self._handle_process_command)

            # backend-control endpoint (dev-инструмент): гейт = system.yaml
            # backend_ctl.enabled ИЛИ env BACKEND_CTL=1. Внешний driver подключается
            # по TCP и шлёт router-сообщения как GUI.
            self._backend_ctl_channel = setup_backend_ctl_channel(
                self.router_manager,
                config=self.get_config("backend_ctl"),
                log_info=self._log_info,
                log_error=self._log_error,
                # 5.11-R1: внешний подписчик адресуется как "<sender>.<session>" и
                # умирает вместе с сокетом. Закрытие соединения — единственный сигнал
                # об этом ПО ФАКТУ: имени старой сессии после реконнекта не знает уже
                # никто, а шов инкарнации иначе воскрешал бы мёртвую подписку на
                # каждом свежем процессе.
                on_session_closed=self._forget_closed_session,
                # 4.4: точечные подписки клиента (log.tail / адресный observability.tail /
                # ui.tap) берутся у ребёнка напрямую, мимо брокера. Наблюдатель ответа
                # запоминает их, чтобы шов инкарнации доиграл, а закрытие сессии снял.
                on_request=self._note_point_request,
            )

            # Ф3.2: boot-барьер — дождаться self-reported ready стартованных детей
            # ПЕРЕД сигналом SystemLauncher. Это initialize-поток PM (НЕ
            # message_processor) → блокирующее ожидание допустимо и дедлока нет.
            # По таймауту всё равно сигналим готовность (boot не блокировать
            # навсегда) + WARNING со списком не-ready.
            self._wait_boot_ready()
            # Task 1.3 system-run-state: подъём закончен — booting -> ready/not_ready по оценке агрегата
            # (молчание = не готов), а не по барьеру. Первый heartbeat с ``readiness`` приходит позже —
            # до тех пор ``not_ready`` с причинами ``liveness``; дальше состояние ведёт такт монитора.
            self._settle_run_state()
            # Task 1.3b: шкала закрывается ОДИН раз и при ready, и при not_ready (окно закрывается по выходу
            # из booting; причины «не готов» видны в system.run.*). Провал выше оставляет boot с done: false.
            self._boot_progress_finish()

            # Готовность оркестратора для SystemLauncher (ADR-116) объявляется ТЕМ ЖЕ
            # примитивом, что и у детей: _announce_ready() ПОСЛЕДНЕЙ строкой run() —
            # там, где BuiltinCommands (introspect.capabilities/status, router.relay)
            # уже зарегистрированы. B-1-1 сквозного ревью Ф5: раньше внешний сигнал
            # взводился ЗДЕСЬ, в конце initialize(), тогда как эти команды
            # регистрируются позже, в ProcessModule.run() (шаг после initialize).
            # Наблюдатель (launcher/harness), доверившись раннему сигналу, слал
            # introspect.capabilities в окно без обработчика («No handler for key
            # 'introspect.capabilities'» в живом логе boot) и получал ok=False —
            # окно длиной со спавн детей и boot-барьер (до 5с). Один механизм
            # готовности на все процессы, включая оркестратор: событие ПЕРЕДаётся
            # через тот же attach_ready_event, что у детей, а взводит его сам PM в
            # точке, где действительно умеет отвечать. Ранний .set() здесь снят.
            if self._system_ready_event is not None:
                self.attach_ready_event(self._system_ready_event)
                self._log_info("готовность будет объявлена в конце run() — после регистрации команд PM")

            return True
        except Exception as exc:
            try:
                self._handle_critical_error(exc, "initialize")
            finally:
                # Task 1.2a (G3): провал шагов PM после ``super().initialize()`` закрывает
                # корень, даже если сам обработчик ошибки упал. Повтор ``close_root()`` — no-op.
                try:
                    self.close_root()
                except Exception as close_exc:  # noqa: BLE001 — уборка не маскирует провал подъёма
                    self._log_error(f"закрытие корня после провала подъёма PM: {close_exc}")
            return False

    def _live_process_names(self, processes_config: Any) -> set:
        """Имена процессов, чьи подкаталоги log_dir считаются живыми на этом boot'е.

        Собственное имя PM (``self.name``) входит всегда — его тоже метёт
        собственный подметальщик (``LoggerCore._retention_root()``), и
        глобальный sweep не должен с ним конфликтовать.
        """
        names = set(processes_config) if isinstance(processes_config, dict) else set()
        names.add(self.name)
        return names

    def _sweep_orphaned_log_dirs(self, live_process_names: set) -> None:
        """Разовый прогон ретеншена по ВСЕМУ дереву ``log_dir`` (D5).

        Слепая зона: каждый процесс метёт только СВОЙ подкаталог
        (``LoggerCore._retention_root()``), поэтому каталоги процессов
        неактивного рецепта внутри того же ``log_dir`` не метёт никто —
        подтверждено листингом (файлы старше ``retention_days`` живут).
        Здесь PM подметает все ЧУЖИЕ (не из ``live_process_names``)
        непосредственные подкаталоги ``log_dir`` целиком; подкаталоги живых
        процессов не трогает — их продолжает мести собственный подметальщик
        процесса, знающий свои открытые файлы.

        Разово на старте, не по таймеру: PM создаётся один раз за инкарнацию,
        а осиротевшие каталоги не растут между запусками сами по себе — ждать
        следующего boot'а не то же самое, что «никогда», как для активных.
        """
        logger_manager = getattr(self, "logger_manager", None)
        cfg = getattr(logger_manager, "config", None) if logger_manager is not None else None
        log_dir = getattr(cfg, "log_directory", None) if cfg is not None else None
        if not log_dir:
            return
        try:
            result = sweep_log_dir_tree(
                log_dir,
                live_process_names=live_process_names,
                retention_days=getattr(cfg, "retention_days", 0),
                retention_total_mb=getattr(cfg, "retention_total_mb", 0),
                compress_rotated=bool(getattr(cfg, "compress_rotated", False)),
            )
        except Exception as exc:  # noqa: BLE001 — уборка чужих каталогов не имеет права уронить boot
            self._log_error(f"sweep осиротевших каталогов log_dir упал: {exc}")
            return
        if result["deleted"] or result["compressed"] or result["delete_failures"] or result["compress_failures"]:
            self._log_info(
                "ретеншен подмёл осиротевшие каталоги log_dir: "
                f"удалено={result['deleted']}, сжато={result['compressed']}, "
                f"освобождено_байт={result['bytes_freed']}, "
                f"отказов_удаления={result['delete_failures']}, отказов_сжатия={result['compress_failures']}"
            )

    def _foreign_log_root_candidates(self) -> list:
        """Кандидаты «а вдруг тут забытое legacy-дерево логов» вне активного ``log_dir``.

        Переопределяемо подклассом (прототип может добавить свои исторические
        корни). Framework сам знает только один универсальный дефолт —
        ``<cwd>/logs``: тот же fallback, что ``process_launch_config.
        _resolve_log_dir`` и ``log_paths.default_log_base_directory`` отдают
        до применения ``MULTIPROCESS_LOG_DIR``/``INSPECTOR_LOG_DIR``. Именно
        здесь копится legacy, когда оператор один раз переопределяет log_dir
        и больше не смотрит в старый корень (живой пример — корневой
        ``logs/`` 308 МБ вне ``logs/prototype_2``).
        """
        return [Path.cwd() / "logs"]

    def _warn_foreign_log_roots(self) -> None:
        """Один WARNING при старте про чужие деревья логов вне ``log_dir`` (Р-5).

        Только называет — ничего не удаляет и не трогает. Уборка legacy вне
        активного ``log_dir`` — решение владельца, не автоматика (развилка
        Р-5 задачи D5).
        """
        logger_manager = getattr(self, "logger_manager", None)
        cfg = getattr(logger_manager, "config", None) if logger_manager is not None else None
        log_dir = getattr(cfg, "log_directory", None) if cfg is not None else None
        if not log_dir:
            return
        candidates = self._foreign_log_root_candidates()
        if not candidates:
            return
        try:
            foreign = find_foreign_log_roots(log_dir, candidates)
        except Exception as exc:  # noqa: BLE001 — диагностика не имеет права уронить boot
            self._log_error(f"поиск чужих деревьев логов упал: {exc}")
            return
        if not foreign:
            return
        details = "; ".join(f"{item['path']} ({item['files']} файлов, {item['bytes']} байт)" for item in foreign)
        self._log_warning(
            f"чужие деревья логов вне активного log_dir ({log_dir}): {details} — "
            "уборка legacy не автоматическая, решение владельца (развилка Р-5)"
        )

    def _setup_state_store(self) -> None:
        """Хук: создать StateStoreManager. Переопределяется в прототипе."""
        pass

    def _setup_topology_manager(self) -> None:
        """Создать TopologyManager с 5 сидами + observability-менеджерами.

        Вызывается в initialize() ПОСЛЕ super().initialize() — менеджеры
        logger_manager / error_manager / stats_manager уже готовы (шаг 3
        ProcessModule._init_managers).

        Сиды (single-purpose, Task 2.0):
            _topology_stop      — halt
            _topology_cleanup   — free (registry + SHM + config)
            _topology_provision — очереди + SHM
            _topology_create    — instantiate (без start)
            _topology_start     — run

        """
        self._topology_manager = TopologyManager(
            create_process_fn=self._topology_create,
            stop_process_fn=self._topology_stop,
            stop_all_process_fn=self._topology_stop_all,
            cleanup_process_fn=self._topology_cleanup,
            provision_process_fn=self._topology_provision,
            start_process_fn=self._topology_start,
            logger=getattr(self, "logger_manager", None),
            error=getattr(self, "error_manager", None),
            stats=getattr(self, "stats_manager", None),
        )
        self._topology_manager.initialize()

    def _setup_lifecycle_executor(self) -> bool:
        """Task 1.9b (D1): последовательный исполнитель ``pm-lifecycle`` + адаптеры классов L и T.

        Всё через ``ExecutorManager`` процесса (ADR-WRK-006). Без менеджера L/T-команды не зарегистрируются
        (отказ разрешения имени), PM поднялся бы без ``process.stop`` — поэтому ``False`` и ERROR.
        """
        manager = getattr(self, "executor_manager", None)
        if manager is None:
            self._log_error("initialize: executor_manager недоступен — команды жизненного цикла не зарегистрировать")
            return False
        # Строго последовательно: параллельные стопы разных детей на гонки реестра не проверены (CTO).
        # Потолок явный: ждущие L (до _L_CAP) и отложенные T (до _T_CAP, считает шлюз) не делят одно место.
        self._lifecycle_executor = manager.create(
            "pm-lifecycle",
            {"kind": "keyed", "serial": True, "max_pending": _L_CAP + _T_CAP},
            should_reject=self._lifecycle_rejected,
        )
        self._lifecycle_submit = _LifecycleSubmit(self, self._lifecycle_executor)
        self._transition_gate = _TransitionGate(self, self._lifecycle_submit, t_cap=_T_CAP)
        manager.register("pm-lifecycle-submit", self._lifecycle_submit)
        manager.register("pm-transition-gate", self._transition_gate)
        return True

    def _pm_stopping(self) -> bool:
        """Один предикат «PM гасится» (D1): системный стоп взведён ИЛИ начат стоп детей корня.

        Для ``should_reject`` исполнителя, ``ProcessRegistry.stop_abort`` и отказа в порождении детей.
        Событие читается поздно и мягко: PM из тестов (``__new__``) может его не иметь.
        """
        ev = getattr(self, "_system_stop_event", None)
        return bool(ev is not None and ev.is_set()) or self._children_stopping

    # -------------------------------------------------------------------------
    # Ход системного стопа (Task 1.2a gui-graceful-close, ADR-PMM-041)
    # -------------------------------------------------------------------------

    @property
    def _system_stop_lock(self) -> threading.Lock:
        """Листовой лок словаря хода стопа: под ним только чтение, запись и проверка-и-установка."""
        return self.__dict__.setdefault("_system_stop_lock_obj", threading.Lock())

    @property
    def _status_done_served_event(self) -> threading.Event:
        """Событие «снимок ``supervision.status`` с фазой ``done`` отдан» (C-88, ADR-PMM-045).

        Создаётся при первом чтении (``__dict__.get`` → ``setdefault`` только если нет): обработчик
        и ожидание в ``_ChildrenStop`` берут ОДНО и то же событие; чтение через ``getattr`` с
        умолчанием дало бы ожидающему ``None`` и мгновенный выход."""
        ev = self.__dict__.get("_status_done_served_ev")
        if ev is None:
            ev = self.__dict__.setdefault("_status_done_served_ev", threading.Event())
        return ev

    @property
    def _system_stop_publish_lock(self) -> threading.Lock:
        """Сериализует публикации ``system.stop.*`` в стор (не словарь): фаза в сторе не откатывается."""
        return self.__dict__.setdefault("_system_stop_publish_lock_obj", threading.Lock())

    def _system_stop_snapshot(self) -> dict | None:
        """Копия словаря хода стопа под локом или ``None``."""
        with self._system_stop_lock:
            info = self._system_stop_info
            return dict(info) if info is not None else None

    def _begin_system_stop(
        self,
        mode: str,
        initiator: str,
        deadline_s: float | None,
        phase: str = "children",
        *,
        window_s: float | None = None,
    ) -> bool:
        """Начать ход стопа. Первый выигрывает: ``True`` — стоп начат этим вызовом, ``False`` — уже шёл.

        ``deadline_at`` (``time.time()``): ``window_s`` задан (фаза ``pre_stop``, Task 1.4 — сумма
        ``timeout_s`` шагов) — ``started_at + window_s``; ``force`` — ``started_at + deadline_s``; иначе
        ``started_at + pm_graceful_s`` бюджета PM. Бюджет читается до лока (лок листовой).
        """
        if phase not in _SYSTEM_STOP_PHASES:
            raise ValueError(f"system_stop: недопустимая фаза {phase!r}")
        if window_s is not None:
            window_s = float(window_s)
        elif mode == "force" and deadline_s is not None:
            window_s = float(deadline_s)
        else:
            window_s = float(self._budget()["pm_graceful_s"])
        started_at = time.time()
        info = {
            "phase": phase,
            "mode": mode,
            "initiator": initiator,
            "started_at": started_at,
            "deadline_at": started_at + window_s,
            "pre_stop_step": None,
        }
        # Task 2.7d (ADR-PMM-051): единственная точка начала хода стопа — и единственное место, где признак стопа
        # снимает флаг ``run_active``, каким бы путём стоп ни начинался (команда, ``supervision.status``, стоп детей
        # корня). Порядок замков ``_run_lock`` -> ``_system_stop_lock``; флаг снимается ДО записи признака — ход
        # стопа не опережает флаг (как состояние в ``_run_apply``). Вызывающий ``_run_lock`` не держит.
        with self._run_lock, self._system_stop_lock:
            if self._system_stop_info is not None:
                return False
            self._run_active_sync_locked(self._run_state, stop_begun=True)
            self._invalidate_consumers_locked()
            self._system_stop_info = info
            return True

    def _escalate_system_stop(self, mode: str, deadline_s: float) -> bool:
        """``force`` поверх идущего graceful: новые ``mode`` и ``deadline_at``; ``started_at`` и ``initiator``
        прежние. Повторный graceful, стоп не начат или ``phase == "done"`` — без изменений. ``True`` — изменено."""
        if mode != "force":
            return False
        deadline_at = time.time() + float(deadline_s)
        with self._system_stop_lock:
            info = self._system_stop_info
            if info is None or info["phase"] == "done" or info["mode"] == "force":
                return False
            info["mode"] = "force"
            info["deadline_at"] = deadline_at
            return True

    def _shift_system_stop_deadline(self, deadline: float) -> bool:
        """Сдвиг ``deadline_at`` хода стопа на срок области (Task 1.3, ADR-PMM-043); ``deadline`` — ``monotonic``.

        Зовёт слушатель волны ``last`` в момент её сигнала: ``deadline_at = time.time() + остаток срока``.
        Сдвига нет при ``mode == "force"``, ``phase == "done"`` и без начатого стопа. ``True`` — сдвинут.
        """
        deadline_at = time.time() + max(0.0, float(deadline) - time.monotonic())
        with self._system_stop_lock:
            info = self._system_stop_info
            if info is None or info["phase"] == "done" or info["mode"] == "force":
                return False
            info["deadline_at"] = deadline_at
            return True

    def _set_system_stop_phase(self, phase: str) -> None:
        """Сменить фазу хода стопа. Стоп не начат — no-op с WARNING (словарь не создаётся); ``done`` — конечная."""
        if phase not in _SYSTEM_STOP_PHASES:
            raise ValueError(f"system_stop: недопустимая фаза {phase!r}")
        graceful_s = self._pre_stop_graceful_s()
        with self._system_stop_lock:
            info = self._system_stop_info
            if info is not None and info["phase"] != "done":
                # Task 1.4 (ADR-PMM-044): выход из ``pre_stop`` любым путём (``_ChildrenStop.request_stop`` при
                # внешнем событии) — то же, что ``_leave_pre_stop``: шаг снят, срок graceful перебазирован.
                if info["phase"] == "pre_stop" and phase != "pre_stop":
                    self._exit_pre_stop_locked(info, graceful_s)
                info["phase"] = phase
        if info is None:
            self._log_warning(f"system_stop: фаза {phase!r} без начатого стопа — пропущено")

    def _set_pre_stop_step(self, step: str | None) -> None:
        """Шаг фазы ``pre_stop`` (ставит Task 1.4). Стоп не начат — no-op с WARNING."""
        with self._system_stop_lock:
            info = self._system_stop_info
            if info is not None:
                info["pre_stop_step"] = step
        if info is None:
            self._log_warning("system_stop: шаг pre_stop без начатого стопа — пропущено")

    # -------------------------------------------------------------------------
    # Шаги pre_stop (Task 1.4 gui-graceful-close, ADR-PMM-044)
    # -------------------------------------------------------------------------

    def _setup_pre_stop(self) -> None:
        """Разобрать ``pre_stop`` конфига PM и создать исполнитель ``pm-pre-stop`` (только при шагах).

        Негодная запись — ERROR и пропуск; PM стартует всегда (принцип 5 владельца). Без менеджера
        исполнителей или при его отказе — ERROR, граф без шагов.
        """
        steps, errors = parse_pre_stop(self.get_config("pre_stop"))
        for text in errors:
            self._log_error(text)
        if not steps:
            return
        manager = getattr(self, "executor_manager", None)
        if manager is None:
            self._log_error("pre_stop: исполнитель недоступен — шаги отключены")
            return
        try:
            executor = manager.create(
                "pm-pre-stop",
                {"kind": "keyed", "serial": True, "max_pending": 1},
                should_reject=self._pre_stop_rejected,
            )
        except (ValueError, TypeError) as exc:
            self._log_error(f"pre_stop: исполнитель не создан ({type(exc).__name__}) — шаги отключены")
            return
        self._pre_stop_executor = executor
        self._pre_stop_steps = tuple(steps)

    @property
    def _pre_stop_cancel_flag(self) -> threading.Event:
        """Флаг отмены шагов путём ``force``; ленивый — как ``_system_stop_lock`` (PM из ``__new__``)."""
        return self.__dict__.setdefault("_pre_stop_cancel_obj", threading.Event())

    def _pre_stop_cancel_source(self) -> str | None:
        """Почему шаги отменены: ``"force"`` | ``"event"`` | ``None``.

        ``"event"`` — корень PM гасится не потоком шагов: внешний ``_system_stop_event``, свой ``stop_event``
        (раннер/спавнер) или начатый стоп детей. До ``_finish_pre_stop`` эти события в фазе ``pre_stop`` внутри
        PM взводит только путь ``force`` — и он ставит флаг отмены раньше; значит, любой их взвод — отмена.
        """
        if self._pre_stop_cancel_flag.is_set():
            return self._pre_stop_cancel_reason or "force"
        ev = getattr(self, "_system_stop_event", None)
        if ev is not None and ev.is_set():
            return "event"
        own = getattr(self, "stop_event", None)
        if (own is not None and own.is_set()) or self._children_stopping:
            return "event"
        return None

    def _pre_stop_rejected(self) -> bool:
        """``should_reject`` исполнителя ``pm-pre-stop``: шаги отменены до старта."""
        return self._pre_stop_cancel_source() is not None

    def _cancel_pre_stop(self, reason: str) -> None:
        """Отменить шаги (путь ``force``): причина ДО флага — поток шагов читает её после флага."""
        if self._pre_stop_cancel_reason is None:
            self._pre_stop_cancel_reason = reason
        self._pre_stop_cancel_flag.set()

    def _lifecycle_rejected(self) -> bool:
        """``should_reject`` ``pm-lifecycle`` (Task 1.4): PM гасится ИЛИ ход стопа в фазе ``pre_stop``.

        ``_pm_stopping()`` не расширяется: его потребители (``stop_abort``, отказ спавна, ожидания) в фазе
        ``pre_stop`` работают как раньше (ADR-PMM-044).
        """
        if self._pm_stopping():
            return True
        info = self._system_stop_snapshot()
        return info is not None and info.get("phase") == "pre_stop"

    def _pre_stop_graceful_s(self) -> float | None:
        """``pm_graceful_s`` бюджета, если ход стопа в фазе ``pre_stop``; иначе ``None`` (бюджет не читается).

        Чтение фазы — подсказка без лока (лок листовой, бюджет под ним не читают): фазу ``pre_stop`` ставит
        только ``_begin_system_stop``, а выход из неё перепроверяется под локом.
        """
        info = self._system_stop_info
        if info is None or info.get("phase") != "pre_stop":
            return None
        return float(self._budget()["pm_graceful_s"])

    @staticmethod
    def _exit_pre_stop_locked(info: dict, graceful_s: float | None) -> None:
        """Под ``_system_stop_lock``: шаг снят; graceful — срок фазы детей от момента перехода."""
        info["pre_stop_step"] = None
        if info["mode"] == "graceful" and graceful_s is not None:
            info["deadline_at"] = time.time() + graceful_s

    def _leave_pre_stop(self) -> bool:
        """Переход ``pre_stop → children``. ``True`` — переход сделан этим вызовом; иначе no-op.

        Зовут поток шагов (``finally``) и путь ``force``-эскалации; ``force`` срок не сдвигает.
        """
        graceful_s = self._pre_stop_graceful_s()
        with self._system_stop_lock:
            info = self._system_stop_info
            if info is None or info["phase"] != "pre_stop":
                return False
            self._exit_pre_stop_locked(info, graceful_s)
            info["phase"] = "children"
            return True

    def _finish_pre_stop(self) -> None:
        """Конец шагов: переход в ``children``, события стопа, публикация. Идемпотентна."""
        self._leave_pre_stop()
        self._set_stop_events()
        self._publish_system_stop()

    def _run_pre_stop(self) -> None:
        """Операция ``pm-pre-stop``: шаги по порядку; события стопа — в ``finally`` всегда.

        ``_set_pre_stop_step`` — вне обработки шага: его исключение — исключение потока шагов.
        """
        try:
            self._run_pre_stop_loop()
        except Exception as exc:  # noqa: BLE001 — граница потока шагов: события взводит finally
            self._log_error(f"pre_stop: поток шагов — исключение {type(exc).__name__}")
        finally:
            self._finish_pre_stop()

    def _run_pre_stop_loop(self) -> None:
        """Шаги по порядку до отмены (общий цикл ``_run_pre_stop`` и прохода graceful-shutdown из ``running``)."""
        for step in self._pre_stop_steps:
            source = self._pre_stop_cancel_source()
            if source is not None:
                self._log_info(f"pre_stop: шаг '{step.label}' прерван ({source})")
                break
            self._set_pre_stop_step(step.label)
            if not self._run_pre_stop_step(step):
                break

    def _run_pre_stop_step(self, step: PreStopStep, cancel_source: Callable[[], str | None] | None = None) -> bool:
        """Один шаг; ``False`` — шаги отменены (дальше не идём). Сбой шага — одна WARNING без значений.

        ``cancel_source`` (Task 1.4 system-run-state) — свой источник отмены (STOP оператора добавляет ``shutdown``).
        """
        try:
            cancelled, reason = self._pre_stop_step_outcome(step, cancel_source)
        except Exception as exc:  # noqa: BLE001 — граница шага: сбой одного шага не роняет список
            cancelled, reason = None, f"исключение {type(exc).__name__}"
        if cancelled is not None:
            self._log_info(f"pre_stop: шаг '{step.label}' прерван ({cancelled})")
            return False
        if reason is not None:
            self._log_warning(f"pre_stop: шаг '{step.label}' — {reason}")
        return True

    def _pre_stop_step_outcome(
        self, step: PreStopStep, cancel_source: Callable[[], str | None] | None = None
    ) -> tuple[str | None, str | None]:
        """Исполнить шаг (``pre_stop.run_pre_stop_step``) поверх реестра, гейта готовности и роутера PM."""
        registry = self._process_registry
        return run_pre_stop_step(
            step,
            process_exists=lambda name: registry.get_process_by_name(name) is not None,
            ready_event=self._child_ready_event,
            request_async=self.router_manager.request_async,
            cancel_source=cancel_source or self._pre_stop_cancel_source,
            sender=self.name,
        )

    def _publish_system_stop(self) -> None:
        """Записать в стор изменившиеся ключи ``system.stop.*`` из ТЕКУЩЕГО снимка.

        Зовёт вызывающий после взвода событий стопа, вне лока словаря. Публикации сериализованы
        ``_system_stop_publish_lock``: снимок берётся под ним, поэтому поздний издатель не перезапишет
        ``done`` старой фазой. Один вызов ``handle_state_set`` на изменившийся ключ. Сбой стора —
        WARNING, ключ не помечается записанным; ``system.shutdown`` он не ломает.
        """
        ssm = getattr(self, "_state_store_manager", None)
        if ssm is None:
            return
        with self._system_stop_publish_lock:
            info = self._system_stop_snapshot()
            if info is None:
                return
            published = self._system_stop_published
            if published is None:
                published = self._system_stop_published = {}
            for key in _SYSTEM_STOP_STORE_KEYS:
                value = info[key]
                if key in published and published[key] == value:
                    continue
                path = f"system.stop.{key}"
                try:
                    reply = ssm.handle_state_set({"data": {"path": path, "value": value, "source": "ProcessManager"}})
                except Exception as exc:  # noqa: BLE001 — handle_state_set ловит только ValueError/TypeError
                    self._log_warning(f"system_stop: запись {path} в стор не удалась: {exc}")
                    continue
                # Отказ стора приходит ответом, не исключением (middleware → ``rejected``, сбой → ``error``).
                status = reply.get("status") if isinstance(reply, dict) else None
                if status in ("rejected", "error"):
                    self._log_warning(f"system_stop: стор отклонил {path} ({status}): {reply}")
                    continue
                published[key] = value

    # -------------------------------------------------------------------------
    # Состояние работы системы (Task 1.1 system-run-state, design.md §3.2)
    # -------------------------------------------------------------------------

    @property
    def _run_lock(self) -> threading.Lock:
        """Замок машины работы: под ним только ``transition()``, ``set()/clear()`` события и флага ``run_active``.

        Единственный вложенный — листовой ``_system_stop_lock`` (признак хода стопа для ``run_active``, ADR-PMM-051):
        порядок ``_run_lock`` -> ``_system_stop_lock``, обратного нет. ``_begin_system_stop`` берёт оба в этом порядке —
        под ``_run_lock`` его не зовут."""
        return self.__dict__.setdefault("_run_lock_obj", threading.Lock())

    @property
    def _run_publish_lock(self) -> threading.Lock:
        """Сериализует публикации ``system.run.*`` в стор: поздний издатель не откатывает состояние."""
        return self.__dict__.setdefault("_run_publish_lock_obj", threading.Lock())

    def _run_apply(
        self,
        event: str,
        *,
        ready: bool | None = None,
        stop_done: bool | None = None,
        reasons: list[dict] | None = None,
        hold_event: bool = False,
        drain_failed: bool = False,
        inspection_instances: dict | None = None,
        inspection_admission: InspectionAdmission | None = None,
        eval_generation: int | None = None,
    ) -> tuple[RunState, str | None, RunState]:
        """Единственная точка записи состояния работы: ``(новое состояние, код отказа, прежнее состояние)``.

        ``ready=None`` — последняя принятая оценка (``_run_ready``); ``tick`` обновляет ``_run_ready``
        независимо от смены состояния, ``settled``/``ack``/``start`` — только когда событие сменило состояние
        (no-op ``settled`` и отказанные команды ``_run_ready`` не трогают). При ``run_gate`` true в том же замке событие
        доводится до ``is_set() == (state == running)``; при false событие не трогается никогда. После замка —
        ``_publish_run_state()``.

        ``reasons`` (Task 1.3) — результат ``evaluate``, считанный ВНЕ замка: ``None`` — причины не
        меняются; список заменяет текущие причины, кроме отказа, не сменившего состояние (C10: причины допуска
        отказанного START/ack в статус не попадают). Переход в ``fault`` по ``tick`` записывает
        ``last_fault`` = причины этого такта.

        ``stop_done`` (Task 1.7) — для ``ack``: ``None`` — признак ``_fault_stop_done`` читается ТУТ, под
        ``_run_lock``, вместе с записью состояния (гонка ``ack`` и завершения остановки в аварии — один исход);
        явное значение передаёт тест. Успешный ``ack`` пишет ``last_fault.acknowledged_at``; успешный ``start``
        обнуляет ``last_fault`` (до него авария остаётся видимой).

        ``hold_event`` (Task 1.4) — только для ``stop`` из ``running``: событие остаётся взведённым в ``stopping``
        (идут шаги ``pre_stop``); снимает его последовательность STOP (``_run_stop_clear_event``). Остальные
        вызовы в ``stopping`` событие не трогают; при выходе из ``stopping`` оно доводится по таблице как всегда.

        ``eval_generation`` (ревью Ф1, m2; Win-C) — только для ``tick``: ``_run_generation`` на начало оценки такта
        (оценка идёт вне замка). Со времени начала оценки был вход в ``running`` (поколение сменилось) — такт устарел:
        не применяется совсем (ни состояние, ни ``_run_ready``, ни причины, ни публикация), возврат
        ``(текущее, None, текущее)``. Порядок событий — по счётчику, не по меткам грубых часов.
        """
        with self._run_lock:
            if event == "tick" and eval_generation is not None and eval_generation != self._run_generation:
                current = self._run_state
                return current, None, current
            if ready is None:
                ready = self._run_ready
            prev = self._run_state
            if stop_done is None:
                stop_done = self._fault_stop_done
            new, code = transition(prev, event, ready=ready, stop_done=stop_done, drain_failed=drain_failed)
            # S3c (ADR-PMM-050): латч решает только тут, под ``_run_lock`` (своего замка у него нет); START подаётся
            # после замка — ``_run_lock`` не реентерабелен, а START сам идёт через ``_run_apply``.
            autostart = self._run_autostart.observe(event, prev, new, code)
            # ``_run_ready`` — последняя принятая оценка: пишут ``tick`` и ``settled``/``ack``/``start``, РЕАЛЬНО
            # сменившие состояние (no-op ``settled`` и отказ без смены состояния его не трогают); иначе одиночный
            # сбойный такт после них брал бы устаревшее значение: ``False`` после ``settled``/``ack`` переводил бы
            # ``running`` в ``fault``, ``True`` после START, отказанного ``not_ready``, возвращал бы ``ready``.
            if event == "tick" or (event in ("settled", "ack", "start") and new is not prev):
                self._run_ready = ready
            # Отказ команды, не сменивший состояние (``already_running``, ``fault_unacknowledged``...), причины своей
            # оценки в статус не пишет: статус отражает последний такт, а не оценку по порогу допуска (C10).
            if reasons is not None and (code is None or new is not prev):
                self._run_reasons = [dict(r) for r in reasons]
            if prev is RunState.fault and new is not RunState.fault:
                self._fault_stop_done = False
                if event == "ack" and code is None and self._run_last_fault is not None:
                    self._run_last_fault = {**self._run_last_fault, "acknowledged_at": time.time()}
            if event == "start" and code is None and new is RunState.running:
                self._inspection_instances = inspection_instances
                self._inspection_admission = inspection_admission
                self._products_allowed = False
                self._incomplete_inspection = False
                self._run_last_fault = None
            if new is RunState.stopping and prev is not RunState.stopping:
                self._run_stop_hold = hold_event
            elif new is not RunState.stopping:
                self._run_stop_hold = False
            if new is RunState.fault and prev is not RunState.fault:
                if self._inspection_instances:
                    self._incomplete_inspection = True
                self._fault_seq += 1
                self._fault_stop_done = False
                # ``fault`` липкий: последняя авария не перезаписывается, пока машина в ``fault``.
                self._run_last_fault = {
                    "at": time.time(),
                    "reasons": [dict(r) for r in self._run_reasons],
                    "acknowledged_at": None,
                }
            if new is not RunState.running:
                self._products_allowed = False
                self._inspection_admission = None
            # Событие переключаем ДО записи состояния: состояние не опережает событие (ревью стадии 5, N1).
            # ``RunFlag`` (ADR-PMM-047) не блокируется и не бросает.
            run_event = self._run_event
            holding = new is RunState.stopping and self._run_stop_hold
            if new is RunState.stopping and prev is not new and (holding or not self._run_gate):
                self._invalidate_consumers_locked()
            if self._run_gate and run_event is not None and not holding:
                want_set = new is RunState.running
                if run_event.is_set() != want_set:
                    # Отзыв до смены run_event: готовность PAUSED достаточна для
                    # открытия прибора, но не подтверждает завершение resume().
                    self._invalidate_consumers_locked()
                    if want_set:
                        run_event.set()
                        self._consumers_since = time.time()
                    else:
                        run_event.clear()
            # Task 2.7d (ADR-PMM-051): флаг запрета команд — при любом ``run_gate``, тоже ДО записи состояния.
            self._run_active_sync_locked(new)
            if new is not prev:
                self._run_state = new
                self._run_since = time.time()
                if new is RunState.running:
                    self._run_generation += 1
        self._publish_run_state()
        if autostart:
            self._submit_run_sequence(self._run_autostart_start, "run-autostart")
        return new, code, prev

    def _run_autostart_start(self) -> None:
        """S3c (ADR-PMM-050): START автостарта на исполнителе жизненного цикла — ровно один раз, без повтора.

        Готовность START оценивает сам (``_cmd_system_run_start``): между тактом и START она могла уйти — тогда отказ.
        ``already_running`` — оператор успел нажать START: INFO, не WARNING. Иной отказ — WARNING только с кодом.
        """
        self._log_warning("автостарт: system.run.start (run_autostart)")
        reply = self._cmd_system_run_start({})
        if reply.get("success") is True:
            return
        error = reply.get("error")
        if error == "already_running":
            self._log_info("автостарт не нужен: линия уже в работе (already_running)")
            return
        self._log_warning(f"автостарт отказан: {error}")

    def _run_active_sync_locked(self, state: RunState, *, stop_begun: bool | None = None) -> None:
        """Task 2.7d (ADR-PMM-051): довести ``_run_active`` до «``state`` — ``running`` и нет хода системного стопа».

        Единственная функция записи флага; зовётся ТОЛЬКО под ``_run_lock`` из двух точек записи источников:
        ``_run_apply`` (состояние) и ``_begin_system_stop`` (ход стопа; признак не сбрасывается). ``stop_begun=None`` —
        признак читается под листовым ``_system_stop_lock`` (порядок ``_run_lock`` -> ``_system_stop_lock``); явное
        значение передаёт ``_begin_system_stop``, уже держащий ``_system_stop_lock`` (замок не реентерабелен). Своего
        хранилища у флага нет: поздний такт или START после начала стопа его не взведут.
        """
        active = self._run_active
        if active is None:
            return
        if stop_begun is None:
            stop_begun = self._system_stop_snapshot() is not None
        want = state is RunState.running and not stop_begun
        if active.is_set() != want:
            if want:
                active.set()
            else:
                active.clear()

    def _run_snapshot(self) -> tuple[RunState, float]:
        """Пара ``(состояние, since)`` под ``_run_lock``."""
        with self._run_lock:
            return self._run_state, self._run_since

    def _run_ack_allowed(self) -> bool:
        """``ack`` разрешён: ``fault`` и остановка в аварии завершена (под ``_run_lock``, как решает ``_run_apply``)."""
        with self._run_lock:
            return self._run_state is RunState.fault and self._fault_stop_done

    def _run_detail_snapshot(self) -> tuple[list[dict], dict | None]:
        """Копии ``(причины, last_fault)`` под ``_run_lock`` (Task 1.3): значения наружу уходят без общих ссылок."""
        with self._run_lock:
            reasons = [dict(r) for r in self._run_reasons]
            fault = self._run_last_fault
            last_fault = None if fault is None else {**fault, "reasons": [dict(r) for r in fault["reasons"]]}
            return reasons, last_fault

    def _publish_run_state(self) -> None:
        """Записать в стор изменившиеся листья ``system.run.*`` (вид ``run_view``) из СНИМКА.

        Порядок — как ``_publish_system_stop``: снимок берётся под ``_run_publish_lock``, поэтому поздний
        издатель не перезапишет новое состояние старым. Неизменённые значения пропускаются. Стора нет —
        no-op, ключи не помечаются записанными.
        """
        if getattr(self, "_state_store_manager", None) is None:
            return
        with self._run_publish_lock:
            published = self._run_published
            if published is None:
                published = self._run_published = {}
            view = self._cmd_system_run_status()
            if published.get("products_allowed") is True and not view["products_allowed"]:
                # Publish a revocation before the remaining status leaves.
                view = {"products_allowed": False, **view}
            for key, value in view.items():
                if key in published and published[key] == value:
                    continue
                written = self._state_op(
                    "handle_state_set",
                    {"path": f"system.run.{key}", "value": value, "source": "ProcessManager"},
                    "run_state",
                )
                if key == "products_allowed" and not written:
                    # The next tick must retry a refused or uncertain publication,
                    # including a revocation if the attempted grant reached the store.
                    published.pop(key, None)
                else:
                    published[key] = value

    # -------------------------------------------------------------------------
    # Агрегат готовности (Task 1.3 system-run-state, design.md §3.3)
    # -------------------------------------------------------------------------

    @property
    def _readiness_publish_lock(self) -> threading.Lock:
        """Сериализует публикацию листьев ``processes.<n>.readiness`` (зовут разные потоки)."""
        return self.__dict__.setdefault("_readiness_publish_lock_obj", threading.Lock())

    def _run_expected_names(self) -> list[str]:
        """Требуемый набор: процессы применённой топологии (ключи ``_process_configs``).

        Ключ ``run_required: false`` на верхнем уровне конфига процесса исключает его (умолчание true);
        сам PM в набор не входит. ``list(dict.items())`` — атомарная копия под GIL: топологию мутируют
        потоки жизненного цикла.
        """
        configs = list((getattr(self, "_process_configs", None) or {}).items())
        return [
            name
            for name, cfg in configs
            if name != self.name and not (isinstance(cfg, dict) and cfg.get("run_required") is False)
        ]

    def _run_stale_s(self) -> float:
        """Срок молчания снимка готовности: ``3 x`` интервал heartbeat.

        Интервал — наибольший из положительных ключей конфига PM ``heartbeat_interval`` (загрузочный,
        его читает ``ProcessHeartbeat.start``) и ``heartbeat_interval_sec`` (рантайм-правка): большее
        значение даёт меньше ложных ``fault``. Негодные/нулевые значения и сбой чтения конфига не
        учитываются (не бросает); ни одного — умолчание 5.0 с. Сбой чтения, не ``TypeError``/``ValueError``, —
        один WARNING на тип исключения за жизнь PM (тип и имя ключа, без текста исключения).
        """
        candidates: list[float] = []
        for key in ("heartbeat_interval", "heartbeat_interval_sec"):
            try:
                value = float(self.get_config(key) or 0.0)
            except (TypeError, ValueError):
                continue
            except Exception as exc:  # noqa: BLE001 — сбой чтения конфига не роняет оценку: ключ не учитывается
                warned = self.__dict__.setdefault(
                    "_run_stale_warned", set()
                )  # фейки без ``__init__`` — как ``_run_lock``
                if type(exc).__name__ not in warned:
                    warned.add(type(exc).__name__)
                    self._log_warning(f"срок молчания: ключ '{key}' не прочитан ({type(exc).__name__}) — ключ не учтён")
                continue
            if math.isfinite(value) and value > 0.0:
                candidates.append(value)
        interval = max(candidates) if candidates else self._DEFAULT_HEARTBEAT_INTERVAL_S
        return self._READINESS_STALE_FACTOR * interval

    def _process_alive(self, name: str) -> bool:
        """Процесс ``name`` жив по реестру ОС-процессов; нет записи или сбой опроса — не жив."""
        registry = getattr(self, "_process_registry", None)
        if registry is None:
            return False
        try:
            proc = registry.get_process_by_name(name)
            return bool(proc is not None and proc.is_alive())
        except Exception as exc:  # noqa: BLE001 — опрос живости не роняет оценку: молчание = не готов
            self._log_error(f"readiness: опрос живости '{name}' не удался: {exc}")
            return False

    def _readiness_leaves(self) -> dict[str, dict]:
        """Копия карты листов ``readiness`` монитора (под его листовым замком); нет монитора — пусто."""
        monitor = getattr(self, "_process_monitor", None)
        snapshot = getattr(monitor, "readiness_snapshot", None)
        leaves = snapshot() if callable(snapshot) else None
        return leaves if isinstance(leaves, dict) else {}

    def _readiness_view(self) -> tuple[dict[str, dict], frozenset[str]]:
        """Листы готовности и имена «перезапускается» одним снимком монитора (Task 1.7c): ``(листы, перезапускаемые)``.

        Воплощение процесса знает только супервизор (``ProcessMonitor``) — PM его не копит. Монитора нет — листы из
        ``_readiness_leaves``, перезапускаемых нет. Форма ответа монитора не проверяется (r2 N3): двойник в тестах —
        ``MagicMock(spec=ProcessMonitor)`` с ответом настоящей формы.
        """
        monitor = getattr(self, "_process_monitor", None)
        view = getattr(monitor, "readiness_view", None)
        if not callable(view):
            return self._readiness_leaves(), frozenset()
        leaves, restarting = view()
        return leaves, frozenset(restarting)

    def _admission_stale_s(self) -> float:
        """Порог свежести листа для ДОПУСКА (``ack``/START): ``stale_s`` минус интервал heartbeat (2/3 ``stale_s``).

        Гистерезис (Task 1.7b): допуск строже удержания. Лист возрастом 10-15 с ещё держит ``running`` (удержание — на
        полном ``stale_s``), но допустить по нему нельзя: до пересечения 15 с новый снимок может не успеть и работа
        упала бы в ``fault`` сразу после допуска.
        """
        stale = self._run_stale_s()
        interval = stale / self._READINESS_STALE_FACTOR
        return stale - interval

    def _invalidate_consumers_locked(self) -> None:
        """Отозвать допуск источников и исключить запоздалый результат такта под _run_lock."""
        self._consumers_generation += 1
        self._products_allowed = False
        if self._consumers_ready_event is not None:
            self._consumers_ready_event.clear()

    def _sync_consumers_ready(self, inp: EvalInput, generation: int, *, run_ready: bool = True) -> list[dict]:
        """До START разрешаем SDK по свежим листам обязательных получателей.

        У источника собственная неготовность прибора блокирует START, но не открытие SDK.
        При перезапуске не применяем льготное окно run_auto_restart. Снимки предыдущей
        топологии недействительны, даже если у новых процессов те же имена.
        """
        event = self._consumers_ready_event
        if event is None:
            return []
        # A drain path must not open the SDK in an always-running configuration.
        configs = getattr(self, "_process_configs", {}) or {}
        routes = drain_routes(configs)
        ready = bool(inp.expected) and (self._run_gate or not routes)
        for name in inp.expected:
            leaf = inp.leaves.get(name)
            if (
                name in inp.restarting
                or not inp.alive.get(name)
                or not isinstance(leaf, dict)
                or leaf.get("consumers_ready", leaf.get("ready")) is not True
                or ("consumers_ready" not in leaf and has_blocking(leaf.get("reasons", [])))
                or not self._consumers_since < leaf.get("at", -1) <= inp.now
                or (self._run_gate and inp.running and leaf.get("paused") is not False)
                or inp.now - leaf["at"] > inp.stale_s
            ):
                ready = False
                break
        stopping = self._pm_stopping()
        participants = drain_participants(configs, routes) if routes else set()
        with self._run_lock:
            if generation != self._consumers_generation:
                return []
            if (
                ready
                and not getattr(self, "_replace_in_progress", False)
                and self._run_state not in (RunState.booting, RunState.stopping)
                and (not routes or self._run_state is not RunState.fault)
                and (not routes or not inp.running or run_ready)
                and self._system_stop_snapshot() is None
                and not stopping
            ):
                if routes and inp.running and not event.is_set():
                    # A source report produced before this grant cannot prove that
                    # the owner completed start_grabbing for this capture interval.
                    self._capture_permitted_since = time.time()
                event.set()
            else:
                event.clear()
            admission = self._inspection_admission
            if routes and inp.running and self._run_state is RunState.running and admission is not None:
                self._products_allowed, problems = admission.observe(
                    routes,
                    participants,
                    inp.leaves,
                    self._consumers_since,
                    inp.now,
                    time.monotonic(),
                    inp.stale_s,
                    event.is_set() and run_ready,
                    capture_since=self._capture_permitted_since,
                )
                if problems:
                    self._invalidate_consumers_locked()
                    return [
                        {"node": name, "severity": "failure", "source": "report", "reason": reason}
                        for name, reason in problems.items()
                    ]
            return []

    def _evaluate_run_readiness(
        self, *, admission: bool = False, track_restart: bool = False
    ) -> tuple[bool, list[dict]]:
        """Готовность системы сейчас: ``(ready, reasons)`` по ``run_state.evaluate``.

        Без ``track_restart`` не берёт ``_run_lock``. Безопасна на ``message_processor`` (``system.run.start``,
        DECISIONS.md:125) и на потоке монитора. Копия листов берётся под замком монитора, ``evaluate`` —
        уже без замков.

        Task 1.8: в ``running`` процесс с флагом ``run_auto_restart`` (и ``enabled: true``) в перезапуске даёт
        ``out_of_spec`` вместо ``failure`` (``evaluate``). ``track_restart`` — оценка тика монитора: только она
        ведёт окно перезапуска (``down_since``); остальные оценки (START, ``ack``, итог подъёма/STOP) его читают.
        Флаг без ``enabled: true`` — ``failure`` / ``config`` на каждой оценке, в любом состоянии.
        """
        consumers_generation = self._consumers_generation
        expected = self._run_expected_names()
        leaves, restarting = self._readiness_view()
        alive = {name: self._process_alive(name) for name in expected}
        stale_s = self._admission_stale_s() if admission else self._run_stale_s()
        now = time.time()
        auto_restart, config_reasons = self._run_auto_restart_flags(expected)
        running = self._run_state is RunState.running  # одно чтение атрибута: ``_run_lock`` оценка не берёт
        inp = EvalInput(
            expected,
            leaves,
            alive,
            now,
            stale_s,
            running=running,
            auto_restart=auto_restart,
            down_since=self._run_down_since,
            grace_s=self._run_restart_grace(),
            given_up=self._supervisor_gave_up(auto_restart) if running and auto_restart else frozenset(),
            restarting=restarting,
        )
        if track_restart:
            inp = replace(inp, down_since=self._advance_restart_window(inp))
        ready, reasons = evaluate(inp)
        # Task 1.4: процессы, не подтвердившие остановку, — отдельные причины на КАЖДОЙ оценке (tick их не стирает).
        extra = config_reasons + self._unconfirmed_stop_reasons(expected, leaves, alive)
        routes = drain_routes(getattr(self, "_process_configs", {}) or {})
        if routes:
            participants = drain_participants(self._process_configs, routes)
            previous = self._inspection_instances or {}
            for name in sorted(participants):
                proc = self._process_registry.get_process_by_name(name)
                problem = None
                if not self._run_gate or name not in expected:
                    problem = "нужны run_gate и обязательный процесс инспекции"
                elif running and proc is not previous.get(name):
                    problem = "сменился процесс во время инспекции"
                elif self._incomplete_inspection and proc is previous.get(name):
                    problem = "неполная инспекция, требуется перезапуск тракта"
                if problem:
                    extra.append({"node": name, "severity": "failure", "source": "report", "reason": problem})
        if extra:
            reasons = reasons + extra
            ready = not has_blocking(reasons)
        if track_restart:
            inspection_reasons = self._sync_consumers_ready(inp, consumers_generation, run_ready=ready)
            reasons += inspection_reasons
            ready = ready and not inspection_reasons
        return ready, reasons

    @property
    def _run_restart_lock(self) -> threading.Lock:
        """Листовой замок окна перезапуска ``_run_down_since`` (Task 1.8; не ``_run_lock``: оценка его не берёт)."""
        return self.__dict__.setdefault("_run_restart_lock_obj", threading.Lock())

    def _run_auto_restart_flags(self, expected: list[str]) -> tuple[frozenset[str], list[dict]]:
        """Процессы набора с флагом ``run_auto_restart`` и причины конфига: ``(флаг действует, ошибки конфига)``.

        Политику решает ОДИН разборщик — ``ProcessMonitor.resolve_policy`` (fix-B, M2); здесь сырой dict не читается.
        Флаг действует, если ``policy.enabled and policy.run_auto_restart`` и процесс не ``protected`` (супервизор
        protected не поднимает: падение такого в ``running`` — сразу ``fault``, не окно перезапуска). Ошибки
        конфига — ``failure`` / ``config`` (``not_ready``), без значений входа:
          * per-process ``restart_policy`` негоден (схема его отвергла) -> «restart_policy негоден: <процесс>»;
          * схема годна, флаг включён, ``enabled`` выключен -> ``auto_restart_config_reason``.
        Нет монитора (нет и супервизора) — флагов нет.
        """
        monitor = getattr(self, "_process_monitor", None)
        resolve = getattr(monitor, "resolve_policy", None)
        if not callable(resolve) or not expected:
            # Пустой набор — флагов и ошибок конфига нет. Проверка ДО ``_get_protected_names``: тот читает
            # ``_process_configs`` строго, а набор (``_run_expected_names``) — терпимо к его отсутствию (PM до загрузки
            # конфигов); непустой набор взят из ``_process_configs``, значит он есть (fix-A3).
            return frozenset(), []
        protected = self._get_protected_names()
        active: set[str] = set()
        reasons: list[dict] = []
        for name in expected:
            policy, valid = resolve(name)
            if not valid:
                reasons.append(_restart_policy_invalid_reason(name))
            elif policy.run_auto_restart and policy.enabled:
                if name not in protected:  # protected супервизор не поднимает (``_try_auto_restart`` выходит сразу)
                    active.add(name)
            elif policy.run_auto_restart:
                reasons.append(auto_restart_config_reason(name))
        return frozenset(active), reasons

    def _advance_restart_window(self, inp: EvalInput) -> dict[str, float]:
        """Новая запись окна перезапуска по тику (``run_state.restart_window``): читается и заменяется под замком."""
        with self._run_restart_lock:
            window = restart_window(replace(inp, down_since=self._run_down_since))
            self._run_down_since = window
            return window

    def _run_restart_grace(self) -> float:
        """Окно перезапуска: конфиг PM ``run_restart_grace_s`` (умолчание 30.0 с); негодное — умолчание."""
        value, ok = run_config_value("run_restart_grace_s", self.get_config("run_restart_grace_s"))
        if not ok:
            self._log_warning("run_restart_grace_s негоден (нужно число > 0) — взято 30.0 с")
        return float(value)  # type: ignore[arg-type]

    def _supervisor_gave_up(self, names: frozenset[str]) -> frozenset[str]:
        """Процессы ``names``, от перезапуска которых супервизор отказался (``status == "failed"`` в его снимке).

        Только чтение публичного ``get_supervision_snapshot()``. Нет монитора или сбой снимка — пусто: окно
        перезапуска остаётся предохранителем (без него «сдался» не виден, но ``fault`` по сроку наступит).
        """
        monitor = getattr(self, "_process_monitor", None)
        snapshot = getattr(monitor, "get_supervision_snapshot", None)
        if not callable(snapshot):
            return frozenset()
        try:
            statuses = snapshot()
            return frozenset(n for n in names if (statuses.get(n) or {}).get("status") == "failed")
        except Exception as exc:  # noqa: BLE001 — сбой снимка не роняет тик: остаётся окно перезапуска
            self._log_error(f"readiness: снимок супервизора не получен: {exc}")
            return frozenset()

    @property
    def _unconfirmed_lock(self) -> threading.Lock:
        """Листовой замок множества ``unconfirmed_stop`` (не ``_run_lock``: оценка готовности его не берёт)."""
        return self.__dict__.setdefault("_unconfirmed_lock_obj", threading.Lock())

    def _mark_unconfirmed(self, added: dict[str, float]) -> None:
        """Процессы вошли в множество «не подтвердили остановку» (по истечении срока ожидания ``paused``)."""
        if added:
            with self._unconfirmed_lock:
                self._run_unconfirmed = {**self._run_unconfirmed, **added}

    def _unconfirmed_stop_reasons(self, expected: list[str], leaves: dict, alive: dict) -> list[dict]:
        """Причины множества ``unconfirmed_stop`` и выход из него (лист ``paused`` / не жив / нет в наборе).

        Под ``_unconfirmed_lock`` — только копия и замена словаря (без ожиданий). Выбывшего удаляет, только если
        запись не успели заменить новой (новый STOP по сроку).
        """
        current = self._run_unconfirmed  # значение заменяется целиком — чтение ссылки без замка безопасно
        if not current:
            return []
        remaining, reasons = unconfirmed_stop(expected, current, leaves, alive)
        gone = [name for name in current if name not in remaining]
        if gone:
            with self._unconfirmed_lock:
                fresh = dict(self._run_unconfirmed)
                for name in gone:
                    if fresh.get(name) == current[name]:
                        del fresh[name]
                self._run_unconfirmed = fresh
        return reasons

    def _run_stop_timeout(self) -> float:
        """Срок ожидания ``paused``: конфиг PM ``run_stop_timeout_s`` (умолчание 10.0 с); негодное — умолчание.

        Не бросает: сбой чтения конфига — WARNING с типом исключения и то же умолчание (поток остановки в аварии,
        умерший здесь, оставил бы ``ack`` в ``fault_stopping`` навсегда).
        """
        try:
            raw = self.get_config("run_stop_timeout_s")
        except Exception as exc:  # noqa: BLE001 — итог остановки не имеет права не случиться
            self._log_warning(f"run_stop_timeout_s не прочитан ({type(exc).__name__}) — взято 10.0 с")
            return self._DEFAULT_RUN_STOP_TIMEOUT_S
        value, ok = run_config_value("run_stop_timeout_s", raw)
        if not ok:
            self._log_warning("run_stop_timeout_s негоден (нужно число > 0) — взято 10.0 с")
        return float(value)  # type: ignore[arg-type]

    def _settle_run_state(self) -> None:
        """Итог подъёма/применения топологии: ``booting`` -> ``ready``/``not_ready`` по оценке агрегата."""
        ready, reasons = self._evaluate_or_fail()
        self._run_apply("settled", ready=ready, reasons=reasons)

    def _evaluate_or_fail(self, *, admission: bool = False) -> tuple[bool, list[dict]]:
        """Оценка готовности для ``settled``, START и ``ack``, которая не бросает.

        У ``booting`` и ``stopping`` выход — только ``settled``: исключение оценки оставило бы машину там навсегда
        (START -> ``not_ready`` без причин). START и ``ack`` не бросают тоже: исключение ушло бы в диспетчер
        командой-ошибкой с текстом исключения. Сбой — ERROR с типом исключения (текста исключения нет ни в логе,
        ни в ответе) и итог «не готов» с причиной ``failure`` / ``report`` «оценка готовности не удалась» (узел —
        PM); следующий такт оценивает заново. ``admission`` уходит в оценку только ключом (порог допуска команды).
        """
        try:
            return self._evaluate_run_readiness(admission=admission)
        except Exception as exc:  # noqa: BLE001 — итог машины не имеет права не случиться
            self._log_error(f"readiness: оценка готовности не удалась ({type(exc).__name__})")
            reason = {
                "node": getattr(self, "name", "ProcessManager"),
                "severity": "failure",
                "source": "report",
                "reason": "оценка готовности не удалась",
            }
            return False, [reason]

    def _boot_progress_begin(self) -> None:
        """Завести шкалу загрузки и записать «стор поднят» (5 %). Стора нет — шкалы нет, boot прежний."""
        if getattr(self, "_state_store_manager", None) is None:
            return
        self._boot_progress = ProgressTracker(list(self._BOOT_PROGRESS_STEPS))
        self._boot_total = 0
        self._boot_started = 0
        self._boot_ready = set()
        self._boot_progress_advance("store")

    def _boot_progress_advance(self, step: str, fraction: float = 1.0) -> None:
        """Продвинуть шаг шкалы и записать лист ``system.progress.boot``.

        Сначала трекер (процент монотонный и держится в нём), затем запись: сбой записи лист теряет, но процент
        не откатывает и boot не валит. Шкалы нет (``None``) — ничего не делает.
        """
        tracker = self._boot_progress
        if tracker is None:
            return
        try:
            self._boot_progress_write(tracker.advance(step, fraction))
        except Exception as exc:  # noqa: BLE001 — шкала не имеет права уронить boot
            self._log_warning(f"шкала загрузки: шаг '{step}' не записан: {exc}")

    def _boot_progress_started(self, started: int) -> None:
        """Стартовало ``started`` из N процессов -> шаг «запущен» растёт на k/N."""
        self._boot_started = started
        if self._boot_total > 0:
            self._boot_progress_advance("started", started / self._boot_total)

    def _boot_progress_ready(self, ready: dict[str, bool]) -> None:
        """Результат барьера: готовые добавляются в объединение по всем вызовам (процент не берёт «последний гейт»)."""
        if self._boot_ready is None or self._boot_total <= 0:
            return
        self._boot_ready.update(name for name, ok in ready.items() if ok)
        self._boot_progress_advance("ready", len(self._boot_ready) / self._boot_total)

    def _boot_progress_finish(self) -> None:
        """Закрыть шкалу: 100 % и ``done``; при k < N метка «запущено k из N» (иначе 100 % скроет неподнятый процесс).

        Шкалу снимает ДО записи: повторный вызов и поздние хуки (рестарт, apply) становятся пустыми.
        """
        tracker = self._boot_progress
        if tracker is None:
            return
        self._boot_progress = None
        label = f"запущено {self._boot_started} из {self._boot_total}" if self._boot_started < self._boot_total else ""
        try:
            self._boot_progress_write(tracker.finish(label))
        except Exception as exc:  # noqa: BLE001 — шкала не имеет права уронить boot
            self._log_warning(f"шкала загрузки: итог не записан: {exc}")

    def _boot_progress_write(self, leaf: dict) -> None:
        """Записать лист шкалы как ``_publish_run_state``: через ``_state_op`` (стора нет — no-op)."""
        self._state_op(
            "handle_state_set",
            {"path": progress_path("boot"), "value": leaf, "source": "ProcessManager"},
            "boot_progress",
        )

    def _run_readiness_tick(self) -> None:
        """Один такт готовности (зовёт монитор из ``_run_iteration``): оценка -> ``tick`` -> листы в стор.

        Пока PM гасится или идёт системный стоп — такт пропускается: останавливаемые дети молчат, и
        это не авария работы (подачу ``shutdown`` в машину добавляет Task 1.4).
        """
        if self._pm_stopping() or self._system_stop_snapshot() is not None:
            with self._run_lock:
                self._invalidate_consumers_locked()
            self._publish_run_state()
            return
        # Ревью Ф1, m2: оценка идёт вне ``_run_lock``; START между оценкой и применением делает такт устаревшим —
        # ``_run_apply`` отбросит его по поколению работы на начало оценки (Win-C: счётчик, а не ``time.monotonic()``).
        # Поколение читается под тем же замком, под которым его увеличивает вход в ``running``.
        with self._run_lock:
            eval_generation = self._run_generation
        try:
            ready, reasons = self._evaluate_run_readiness(track_restart=True)
        except Exception as exc:  # noqa: BLE001 — сбой оценки: серия, а не потерянный такт (ниже)
            with self._run_lock:
                if eval_generation == self._run_generation:
                    self._invalidate_consumers_locked()
                admission = self._inspection_admission
                failed = admission is not None and (admission.opened or time.monotonic() >= admission.deadline)
            ready, reasons = self._evaluation_failed(exc)
            if failed:
                ready = False
        else:
            self._eval_fail_since = None  # первый успешный такт сбрасывает серию
        new, _code, prev = self._run_apply("tick", ready=ready, reasons=reasons, eval_generation=eval_generation)
        if new is RunState.fault and prev is not RunState.fault:
            self._start_fault_stop()  # Task 1.4: остановка в аварии идёт не на потоке монитора
        self._publish_readiness_leaves()

    def _evaluation_failed(self, exc: Exception) -> tuple[bool | None, list[dict]]:
        """Сбой оценки готовности на такте: ``(ready, reasons)`` для ``tick`` (fix-B4, совет ревью Ф1).

        Подряд идущие сбои — серия (``_eval_fail_since`` — ``time.monotonic()`` первого). ERROR — один раз на серию, не
        на каждом такте (монитор крутит такт ~2 Гц). В статус кладётся причина ``failure`` «оценка готовности не
        удалась» (без текста исключения). Пока серия короче срока молчания (``_run_stale_s``), ``ready`` остаётся
        прежним (``None`` — последний результат ``tick``): состояние не дребезжит от одиночного сбоя. Серия дольше
        срока — то же молчание, что «нет отчёта о готовности» (R2/R3): ``ready=False``, в ``running`` это ``fault``.
        Выполняется только на потоке монитора (такт), замок не нужен.
        """
        now = time.monotonic()
        since = getattr(self, "_eval_fail_since", None)
        if since is None:
            since = self._eval_fail_since = now
            self._log_error(f"оценка готовности не удалась: {type(exc).__name__}: {exc}")
        reason = {
            "node": self.name,
            "severity": "failure",
            "reason": "оценка готовности не удалась",
            "source": "liveness",
        }
        return (False if now - since >= self._run_stale_s() else None), [reason]

    def _publish_readiness_leaves(self) -> None:
        """Записать листья ``processes.<n>.readiness.<поле>`` в стор (для GUI); неизменённые значения пропускаются.

        Гейт от стора не зависит — сюда доходят и без него (нет стора: no-op, кэш не пополняется).
        Процесс, пропавший из карты монитора, забывается и в кэше записанного.
        """
        if getattr(self, "_state_store_manager", None) is None:
            return
        leaves = self._readiness_leaves()
        with self._readiness_publish_lock:
            published = self._readiness_published
            if published is None:
                published = self._readiness_published = {}
            for gone in set(published) - set(leaves):
                del published[gone]
            for name, leaf in leaves.items():
                written = published.setdefault(name, {})
                for field in READINESS_FIELDS:
                    if field not in leaf:
                        continue
                    value = leaf[field]
                    if field in written and written[field] == value:
                        continue
                    self._state_op(
                        "handle_state_set",
                        {"path": readiness_path(name, field), "value": value, "source": "ProcessManager"},
                        "readiness",
                    )
                    written[field] = value

    def _in_transition(self, name: str) -> bool:
        """Процесс ``name`` в операции жизненного цикла (идёт или стоит в очереди исполнителя)."""
        submit = self._lifecycle_submit
        return submit.in_transition(name) if submit is not None else False

    def _lifecycle_busy(self) -> bool:
        """Есть хоть одна операция жизненного цикла (идёт или в очереди)."""
        submit = self._lifecycle_submit
        return submit.busy() if submit is not None else False

    #: Task 1.9b (D2): классы команд по регистрации. L — всегда исполнитель; T — исполнитель, только если цель
    #: в переходе. Значение — ``{"key_from": поле}`` или ``{"targets": "all"}``. Остальные команды PM —
    #: класс R (сразу, на приёмном потоке); ``system.shutdown`` — класс S (никогда не исполнитель).
    _LIFECYCLE_COMMANDS: dict = {
        "process.create": {"key_from": "process_name"},
        "process.start": {"key_from": "process_name"},
        "process.stop": {"key_from": "process_name"},
        "process.restart": {"key_from": "process_name"},
        "topology.apply": {"targets": "all"},
        "wire.setup": {"targets": "all"},
        "wire.teardown": {"targets": "all"},
    }
    _TRANSITION_COMMANDS: dict = {
        "process.relay": {"key_from": "target_process"},
        "process.pause": {"key_from": "process_name"},
        "process.resume": {"key_from": "process_name"},
        "telemetry.broadcast": {"targets": "all"},
        "observability.tail.subscribe_all": {"targets": "all"},
        "observability.tail.unsubscribe_all": {"targets": "all"},
    }

    def _register_builtin_commands(self) -> None:
        """Зарегистрировать встроенные команды системы."""
        if not self.command_manager:
            return

        commands = {
            "process.list": (self._cmd_process_list, "Список всех процессов и статусов"),
            "process.create": (self._cmd_process_create, "Создать процесс из inline-конфига"),
            "process.start": (self._cmd_process_start, "Запустить именованный процесс"),
            "process.stop": (self._cmd_process_stop, "Остановить именованный процесс"),
            "process.pause": (self._cmd_process_pause, "Поставить процесс на паузу"),
            "process.resume": (self._cmd_process_resume, "Возобновить процесс"),
            "process.restart": (self._cmd_process_restart, "Перезапустить именованный процесс"),
            "process.status": (self._cmd_process_status, "Статус именованного процесса"),
            "system.shutdown": (self._cmd_system_shutdown, "Завершить систему"),
            # Task 1.1 system-run-state: класс R, быстрые, без ожиданий.
            "system.run.status": (
                self._cmd_system_run_status,
                "Состояние работы системы: state/since/run_gate/start_allowed/reasons/last_fault",
            ),
            "system.run.start": (self._cmd_system_run_start, "Начать работу: ready -> running (кадры идут)"),
            "system.run.ack": (
                self._cmd_system_run_ack,
                "Квитировать аварию: fault -> ready/not_ready (после завершённой остановки в аварии)",
            ),
            "system.run.stop": (self._cmd_system_run_stop, "Остановить работу: running -> stopping -> ready"),
            "system.stats": (self._cmd_system_stats, "Статистика системы"),
            "supervision.status": (
                self._cmd_supervision_status,
                "Supervision-снимок: epoch + per-process incarnation/restart_count/last_exit/"
                "status/pid/started_at/instance_restarts/orphaned_read_locks/stop_outcome. "
                "Маркер замены инстанса = pid+instance_restarts "
                "(считает и ручные, и авто-рестарты supervision — они идут той же process.restart). "
                "incarnation растёт только при смене identity очередей; restart_count — краш-рестарты монитора; "
                "stop_outcome — как умер ребёнок при последнем стопе текущего воплощения "
                "(exited|terminated|killed|handed_over|survived), None — не стопался",
            ),
            "topology.apply": (self._cmd_topology_apply, "Применить топологию процессов"),
            "topology.get": (self._cmd_topology_get, "Получить текущую топологию"),
            "topology.diff": (self._cmd_topology_diff, "Вычислить diff топологии (dry-run)"),
            "wire.setup": (self._cmd_wire_setup, "Настроить wire-канал (SHM + routes)"),
            "wire.teardown": (self._cmd_wire_teardown, "Разобрать wire-канал"),
            "wire.status": (self._cmd_wire_status, "Статусы wire-каналов"),
            "process.relay": (
                self._cmd_process_relay,
                "Relay: доставить команду в целевой процесс через свежий PSR PM",
            ),
            "telemetry.broadcast": (
                self._cmd_telemetry_broadcast,
                "Телеметрия через PM: publish → всем детям (fan-out) ИЛИ адресно (data.target), "
                "throttle → центральный троттл оркестратора; cap-детекция на обоих путях",
            ),
            "observability.tail.subscribe_all": (
                self._cmd_observability_tail_subscribe_all,
                "Брокер (Task 5.11): подписать адрес на хвост ВСЕХ процессов одним вызовом; "
                "намерение переживает рестарт, switch и появление нового процесса. "
                "Записи идут напрямую подписчику — PM брокер, не транзит",
            ),
            "observability.tail.unsubscribe_all": (
                self._cmd_observability_tail_unsubscribe_all,
                "Брокер: снять намерение подписчика и разослать снятие хвоста всем процессам",
            ),
        }

        for cmd_name, (handler, description) in commands.items():
            if cmd_name in self._LIFECYCLE_COMMANDS:
                routing = {"executor": "pm-lifecycle-submit", **self._LIFECYCLE_COMMANDS[cmd_name]}
            elif cmd_name in self._TRANSITION_COMMANDS:
                routing = {"executor": "pm-transition-gate", **self._TRANSITION_COMMANDS[cmd_name]}
            else:
                routing = {}
            self.command_manager.register_command(
                cmd_name,
                handler,
                metadata={"description": description},
                tags=["system"],
                **routing,
            )

    # -------------------------------------------------------------------------
    # Обработчики встроенных команд
    # -------------------------------------------------------------------------

    def capabilities_extra(self) -> dict:
        """Системная часть «контактной книжки» (Ф1 Task 1.9) — hook BuiltinCommands.

        Вливается в карточку ``introspect.capabilities`` PM (см.
        ``BuiltinCommands._cmd_introspect_capabilities``): PM не пере-регистрирует
        ключ и не опрашивает детей из своего хендлера (это дедлок — их ответы идут
        через тот же message_processor). Только КОНТРАКТ, без runtime-значений:

          - ``processes``: {имя: {"class": dotted-path}} из конфигов управляемых
            процессов — список адресатов для fan-out driver.capabilities();
          - ``channels``: [{"name", "kind"}] — каналы router'а PM (SocketChannel
            backend_ctl, SHM-каналы и т.п.).
        """
        processes = {
            name: {"class": str((cfg or {}).get("class") or "")} for name, cfg in sorted(self._process_configs.items())
        }
        channels = []
        if self.router_manager is not None and hasattr(self.router_manager, "get_all_channels"):
            try:
                channels = sorted(
                    (
                        {"name": str(ch.name), "kind": type(ch).__name__}
                        for ch in self.router_manager.get_all_channels()
                    ),
                    key=lambda c: c["name"],
                )
            except Exception:  # noqa: BLE001 — каналы не критичны для карточки
                channels = []
        return {"processes": processes, "channels": channels}

    def _cmd_process_list(self, data=None, **kwargs) -> dict:
        """Вернуть список всех процессов и их статусы + конфиг.

        Поддерживает вызов через Dispatcher(data_dict) и прямой вызов(kwargs).
        Параметр data принимается но не используется — команда не требует аргументов.
        """
        # Вместо формирования ответа (он всё равно теряется в Router) —
        # запускаем немедленный broadcast через ProcessMonitor.
        # GUI получит данные через существующий push-канал process_full_status.
        if getattr(self, "_process_monitor", None):
            self._process_monitor.broadcast_full_status()
        return {"success": True, "triggered_broadcast": True}

    def _cmd_process_create(self, data=None, **kwargs) -> dict:
        """Создать процесс из inline-конфига (AD-8).

        Поддерживает два формата вызова:
          - Из Dispatcher: _cmd_process_create(data_dict) — dict как первый аргумент
          - Прямой вызов: _cmd_process_create(process_name="foo", class_path="bar")
          - Из TopologyManager: _cmd_process_create(process_name=..., class_path=...)

        Позволяет динамически создавать процессы через CommandManager или
        Router-endpoint без предварительной записи в _process_configs.
        """
        # Поддержка вызова из Dispatcher(data_dict)
        if isinstance(data, dict):
            kwargs.update(data)
        process_name = kwargs.get("process_name", "")
        class_path = kwargs.get("class_path", "")
        config = kwargs.get("config")
        priority = kwargs.get("priority", "normal")

        if not process_name:
            return {"error": "process_name required"}
        if not class_path:
            return {"error": "class_path required"}
        process = self.create_process(process_name, class_path, config, priority)
        if not process:
            return {"success": False, "process_name": process_name}
        # Автостарт отключён: пользователь запускает вручную через process.start
        auto_start = kwargs.get("auto_start", False)
        if auto_start:
            try:
                process.start()
                self._mark_instance_started(process_name)
                self._priority.apply_priority(process)
            except Exception as exc:
                self._log_error(f"Автостарт процесса '{process_name}' не удался: {exc}")
                return {"success": False, "process_name": process_name, "error": str(exc)}
        return {
            "success": True,
            "process_name": process_name,
        }

    def _cmd_process_start(self, data=None, **kwargs) -> dict:
        """Запустить именованный процесс."""
        args = _merge_cmd_args(data, kwargs)
        if not (pn := args.get("process_name")):
            return {"error": "process_name required"}
        return {"success": self.start_process(pn), "process_name": pn}

    def _cmd_process_stop(self, data=None, **kwargs) -> dict:
        """Остановить именованный процесс."""
        args = _merge_cmd_args(data, kwargs)
        if not (pn := args.get("process_name")):
            return {"error": "process_name required"}
        self._process_registry.reset_call_stop_outcomes()
        success = self.stop_process(pn)
        return {"success": success, "process_name": pn, "outcome": self._process_registry.call_stop_outcome(pn)}

    def _cmd_process_pause(self, data=None, **kwargs) -> dict:
        """Поставить именованный процесс на паузу."""
        args = _merge_cmd_args(data, kwargs)
        if not (pn := args.get("process_name")):
            return {"error": "process_name required"}
        return {"success": self.pause_process(pn), "process_name": pn}

    def _cmd_process_resume(self, data=None, **kwargs) -> dict:
        """Возобновить именованный процесс."""
        args = _merge_cmd_args(data, kwargs)
        if not (pn := args.get("process_name")):
            return {"error": "process_name required"}
        return {"success": self.resume_process(pn), "process_name": pn}

    def _cmd_process_restart(self, data=None, **kwargs) -> dict:
        """Перезапустить именованный процесс."""
        args = _merge_cmd_args(data, kwargs)
        if not (pn := args.get("process_name")):
            return {"error": "process_name required"}
        self._process_registry.reset_call_stop_outcomes()
        success = self.restart_process(pn)
        # Итог фазы стопа ЭТОГО вызова: канал вызова, а не запись реестра (её сбросил add_process нового инстанса).
        return {"success": success, "process_name": pn, "outcome": self._process_registry.call_stop_outcome(pn)}

    def _cmd_process_status(self, data=None, **kwargs) -> dict:
        """Статус именованного процесса."""
        args = _merge_cmd_args(data, kwargs)
        if not (pn := args.get("process_name")):
            return {"error": "process_name required"}
        return self.get_process_status(pn)

    def _cmd_system_run_status(self, data=None, **kwargs) -> dict:
        """``system.run.status`` (Task 1.1 system-run-state): снимок машины работы.

        Вид строит ``run_view`` (тот же, что листья ``system.run.*``; ``stop_allowed`` — ``state`` = ``running``).
        ``reasons`` — причины последней оценки готовности (Task 1.3), ``last_fault`` — последняя авария
        ``{at, reasons, acknowledged_at}`` или ``None`` (квитирование — Task 1.7).
        """
        with self._run_lock:
            fault = self._run_last_fault
            last_fault = None if fault is None else {**fault, "reasons": [dict(r) for r in fault["reasons"]]}
            return run_view(
                self._run_state,
                self._run_since,
                run_gate=self._run_gate,
                ack_allowed=self._run_state is RunState.fault and self._fault_stop_done,
                reasons=[dict(r) for r in self._run_reasons],
                last_fault=last_fault,
                products_allowed=self._products_allowed,
            )

    def _cmd_system_run_start(self, data=None, **kwargs) -> dict:
        """``system.run.start``: ``ready`` -> ``running``; иначе отказ с кодом, ТЕКУЩИМ состоянием и причинами.

        Пока PM гасится (``_pm_stopping()``) или начат ход системного стопа — отказ ``shutting_down``,
        событие не взводится (подачу ``shutdown`` в машину добавляет Task 1.4). Иначе готовность
        оценивается заново (Task 1.3, вне замка машины): из ``ready`` при потере готовности START даёт
        отказ ``not_ready`` с причинами; в ``fault`` — ``fault_unacknowledged`` с причинами ``last_fault``.
        Не бросает и при сбое оценки: сбой даёт ``ready=False`` с причиной ``failure`` (``_evaluate_or_fail``),
        из ``ready`` это отказ ``not_ready``, из прочих состояний — обычный отказ машины.
        """
        if self._pm_stopping() or self._system_stop_snapshot() is not None:
            state, _since = self._run_snapshot()
            return {"success": False, "state": state.value, "error": "shutting_down", "reasons": []}
        ready, reasons = self._evaluate_or_fail(admission=True)
        routes = drain_routes(getattr(self, "_process_configs", {}) or {})
        instances = None
        inspection_admission = None
        if routes and ready:
            instances = {
                n: self._process_registry.get_process_by_name(n)
                for n in drain_participants(self._process_configs, routes)
            }
            try:
                start_timeout, start_ok = run_config_value(
                    "run_start_timeout_s", self.get_config("run_start_timeout_s")
                )
                decision_timeout, decision_ok = run_config_value(
                    "run_inspection_timeout_s", self.get_config("run_inspection_timeout_s")
                )
            except Exception:
                start_ok = decision_ok = False
            if not start_ok or not decision_ok:
                ready = False
                reasons.append(
                    {"node": self.name, "severity": "failure", "source": "config", "reason": "негодный срок инспекции"}
                )
            else:
                inspection_admission = InspectionAdmission(time.monotonic() + start_timeout, decision_timeout)
        new, code, _prev = self._run_apply(
            "start",
            ready=ready,
            reasons=reasons,
            inspection_instances=instances,
            inspection_admission=inspection_admission,
        )
        if code is None:
            return {"success": True, "state": new.value}
        current, last_fault = self._run_detail_snapshot()
        refusal_reasons = last_fault["reasons"] if new is RunState.fault and last_fault is not None else current
        return {"success": False, "state": new.value, "error": code, "reasons": refusal_reasons}

    def _cmd_system_run_ack(self, data=None, **kwargs) -> dict:
        """``system.run.ack`` (Task 1.7): квитирование аварии, класс R — быстрая, без ожиданий.

        ``fault`` с завершённой остановкой -> ``ready``/``not_ready`` по СВЕЖЕЙ оценке готовности (вне замка
        машины); остановка не завершена — отказ ``fault_stopping``; вне ``fault`` — ``no_fault``; пока PM гасится
        или идёт системный стоп — ``shutting_down``. ``last_fault`` остаётся (с ``acknowledged_at``) до
        успешного START. Признак остановки читает ``_run_apply`` под ``_run_lock`` — не отдельно от записи.
        Не бросает и при сбое оценки: сбой даёт ``ready=False`` с причиной ``failure`` (``_evaluate_or_fail``),
        ``ack`` из ``fault`` с завершённой остановкой принимается и ведёт в ``not_ready``; следующий такт оценит заново.
        """
        if self._pm_stopping() or self._system_stop_snapshot() is not None:
            state, _since = self._run_snapshot()
            return {"success": False, "state": state.value, "error": "shutting_down"}
        ready, reasons = self._evaluate_or_fail(admission=True)
        new, code, _prev = self._run_apply("ack", ready=ready, reasons=reasons)
        return {"success": code is None, "state": new.value, "error": code}

    def _cmd_system_run_stop(self, data=None, **kwargs) -> dict:
        """``system.run.stop``: принимается мгновенно; из ``running`` — ``stopping`` и последовательность (Task 1.4).

        Последовательность (шаги ``pre_stop`` -> ``run_event.clear()`` -> ждать ``paused`` у всех -> итог) идёт на
        исполнителе жизненного цикла, не на этом потоке; итог — ``ready``/``not_ready`` по оценке готовности. Без
        работы (``run_gate`` false или нет ни шагов, ни процессов в наборе) итог ставится тут же. Из прочих
        состояний — no-op ``accepted: False``; пока идёт системный стоп — отказ ``shutting_down`` (как у START:
        второй проход ``pre_stop`` рядом с ``system.shutdown`` не запускается).
        """
        if self._pm_stopping() or self._system_stop_snapshot() is not None:
            state, _since = self._run_snapshot()
            return {"success": False, "state": state.value, "error": "shutting_down"}
        gated = self._run_gate and self._run_event is not None
        has_steps = gated and bool(self._pre_stop_steps)
        # Revoking consumers_ready parks the SDK owners. Keep the processing
        # plugins running until the declared inspection terminals have caught up.
        drain = gated and bool(drain_routes(getattr(self, "_process_configs", {}) or {}))
        new, code, prev = self._run_apply("stop", hold_event=has_steps or drain)
        if code is not None:
            return {"success": False, "state": new.value, "error": code}
        accepted = prev is RunState.running
        if accepted:
            self._start_stop_sequence(gated, has_steps)
        return {"success": True, "accepted": accepted, "state": new.value}

    # -------------------------------------------------------------------------
    # Последовательность STOP и аварии (Task 1.4 system-run-state, design.md §3.5)
    # -------------------------------------------------------------------------

    def _start_stop_sequence(self, gated: bool, has_steps: bool) -> None:
        """STOP оператора принят: последовательность на исполнитель; без работы — итог сразу (без потока)."""
        if not gated or (not has_steps and not self._run_expected_names()):
            self._run_stop_finish(fault=False, seq=0, names=[], timeout_s=0.0)
            return
        self._submit_run_sequence(lambda: self._run_stop_sequence(fault=False, seq=0), "run-stop")

    def _start_fault_stop(self) -> None:
        """Авария (зовёт такт монитора при переходе в ``fault``): шаги пропущены, остальное — как STOP.

        ``run_gate`` false: событие не снимается, ждать нечего — остановка «завершена» сразу (``ack`` разрешён).
        """
        with self._run_lock:
            seq = self._fault_seq
            if not (self._run_gate and self._run_event is not None):
                if self._run_state is RunState.fault:
                    self._fault_stop_done = True
                    publish = True
                else:
                    publish = False
        if not (self._run_gate and self._run_event is not None):
            if publish:
                self._publish_run_state()  # ack_allowed
            return
        self._submit_run_sequence(lambda: self._run_stop_sequence(fault=True, seq=seq), "run-fault-stop", seq=seq)

    def _submit_run_sequence(
        self, action: Callable[[], Any], name: str, reply: Callable[[Any], None] | None = None, *, seq: int = 0
    ) -> None:
        """Отдать ``action`` исполнителю жизненного цикла (``pm-lifecycle``); он последовательный, ожидание ``paused``
        не держит ни ``_run_lock``, ни замок монитора. PM без исполнителя (двойник из ``__new__``) — одноразовый
        daemon-поток.

        Ревью Ф1, M1: исполнитель не взял последовательность — один путь для всех видов (STOP, авария, проход
        shutdown): та же ``action`` на одноразовом daemon-потоке, ``reply`` — после неё. «Не взял» — это отказ по
        контракту ``OrderedExecutor.submit`` (``reply`` с ``executor_busy`` / ``system_stopping``: сразу или позже,
        когда закрытие снимает очередь), возврат ``False`` без ``reply`` и исключение подачи. Ожиданию ``paused``
        сериализация с очередью L не нужна; прерывание системным стопом последовательность видит сама и итог не ставит
        (машину ведёт ``shutdown``). Так ``stopping`` и ``fault`` не остаются без итога. Обход — не больше одного на
        подачу. Отказ — WARNING, исключение — ERROR. Поток не стартовал — ERROR; STOP и авария (``seq`` — номер аварии
        подачи) получают итог сразу.
        """
        done = reply or (lambda _result: None)
        submit = self._lifecycle_submit
        refusals = ("executor_busy", "system_stopping")
        once = threading.Lock()
        taken: list[bool] = []
        replied: list[bool] = []

        def detached() -> None:
            with once:
                if taken:
                    return
                taken.append(True)
            try:
                threading.Thread(target=lambda: done(action()), daemon=True, name=name).start()
            except Exception as exc:  # noqa: BLE001 — поток не стартовал: машина не должна застрять в stopping
                self._log_error(f"{name}: поток последовательности не стартовал ({type(exc).__name__})")
                if name == "run-stop":
                    routes = drain_routes(getattr(self, "_process_configs", {}) or {})
                    if routes:
                        self._fail_inspection_stop(dict.fromkeys(routes, "не запущена сверка инспекции"))
                        self._run_stop_finish(
                            fault=True, seq=self._fault_seq, names=self._run_expected_names(), timeout_s=0.0
                        )
                    else:
                        self._run_stop_finish(fault=False, seq=0, names=[], timeout_s=0.0)
                elif name == "run-fault-stop":
                    self._run_stop_finish(fault=True, seq=seq, names=[], timeout_s=0.0)  # ``ack`` не застрянет
                elif name == "run-shutdown":
                    done(None)

        def on_reply(result: Any) -> None:
            replied.append(True)
            if isinstance(result, dict) and result.get("success") is False and result.get("error") in refusals:
                self._log_warning(
                    f"{name}: исполнитель отказал ({result['error']}) — последовательность на своём потоке"
                )
                detached()
                return
            done(result)

        if submit is None:
            detached()
            return
        try:
            queued = submit.submit(action, None, on_reply)
        except Exception as exc:  # noqa: BLE001 — граница подачи: тот же путь, что у отказа
            self._log_error(f"{name}: исполнитель не принял последовательность ({type(exc).__name__})")
            detached()
            return
        if queued is False and not replied:
            self._log_warning(f"{name}: исполнитель вернул False без ответа — последовательность на своём потоке")
            detached()

    def _run_stop_cancel_source(self) -> str | None:
        """Почему STOP/авария прерваны: общие причины шагов (``force``, события стопа) или ``shutdown`` в машине."""
        source = self._pre_stop_cancel_source()
        if source is None and self._run_snapshot()[0] is RunState.shutting_down:
            return "shutdown"
        return source

    def _wait_inspections(self, routes: dict, timeout_s: float) -> dict[str, str]:
        deadline = time.monotonic() + timeout_s
        since = self._run_snapshot()[1]
        stale = self._run_stale_s()
        participants = drain_participants(self._process_configs, routes)
        while self._run_stop_cancel_source() is None:
            leaves, restarting = self._readiness_view()
            unavailable = {}
            for n in sorted(participants):
                if n in restarting or not self._process_alive(n):
                    unavailable[n] = "процесс инспекции недоступен"
                elif self._process_registry.get_process_by_name(n) is not (self._inspection_instances or {}).get(n):
                    unavailable[n] = "сменился процесс во время инспекции"
                elif error := (leaves.get(n, {}).get("drain") or {}).get("error"):
                    unavailable[n] = f"не подтверждена инспекция: {error}"
                elif error := (leaves.get(n, {}).get("inspection") or {}).get("error"):
                    unavailable[n] = f"не подтверждена инспекция: {error}"
            if unavailable:
                return unavailable
            pending = pending_results(routes, leaves, since, time.time(), stale)
            remaining = deadline - time.monotonic()
            if not pending or remaining <= 0:
                return pending
            time.sleep(min(self._STOP_POLL_S, remaining))
        return {}

    def _run_stop_sequence(self, *, fault: bool, seq: int) -> None:
        """Тело последовательности (поток исполнителя): [шаги ``pre_stop`` -> ``clear``] -> ждать ``paused`` -> итог.

        Прервана системным стопом — без итога (машину ведёт ``shutdown``). Исключение — ERROR и итог без ожидания:
        из ``stopping`` выходим всегда.
        """
        timeout_s = self._run_stop_timeout()
        names: list[str] = []
        routes = {} if fault else drain_routes(getattr(self, "_process_configs", {}) or {})
        missing: dict[str, str] = {}
        try:
            if not fault:
                if not self._run_stop_steps():
                    return
                if routes:
                    try:
                        missing = self._wait_inspections(routes, timeout_s)
                    except Exception as exc:
                        self._log_error(f"STOP: ошибка сверки инспекции {type(exc).__name__}")
                        missing = dict.fromkeys(routes, "ошибка сверки инспекции")
                if not self._run_stop_clear_event():
                    return
            waited = self._wait_all_paused(timeout_s, lambda: self._run_stop_cancel_source() is not None)
            if waited is None:
                return
            names = waited
        except Exception as exc:  # noqa: BLE001 — граница потока исполнителя
            self._log_error(f"run-stop: последовательность — исключение {type(exc).__name__}")
            if routes:
                self._run_stop_clear_event()
                missing = dict.fromkeys(routes, "ошибка остановки инспекции")
                names = self._run_expected_names()
        if missing:
            self._fail_inspection_stop(missing)
            fault, seq = True, self._fault_seq
        self._run_stop_finish(fault=fault, seq=seq, names=names, timeout_s=timeout_s)

    def _fail_inspection_stop(self, missing: dict[str, str]) -> None:
        reasons = [
            {"node": name, "severity": "failure", "source": "report", "reason": reason}
            for name, reason in missing.items()
        ]
        self._log_error(f"STOP: не подтверждены результаты инспекции: {missing}")
        self._run_apply("settled", ready=False, reasons=reasons, drain_failed=True)

    def _run_stop_steps(self) -> bool:
        """Шаги ``pre_stop`` при ВЗВЕДЁННОМ ``run_event`` (сбой шага — WARNING, дальше идём). ``False`` — отменены."""
        for step in self._pre_stop_steps:
            if self._run_stop_cancel_source() is not None:
                return False
            if not self._run_pre_stop_step(step, self._run_stop_cancel_source):
                return False
        return self._run_stop_cancel_source() is None

    def _run_stop_clear_event(self) -> bool:
        """Снять ``run_event`` после шагов (под ``_run_lock``). ``False`` — состояние уже не ``stopping``."""
        with self._run_lock:
            if self._run_state is not RunState.stopping:
                return False
            self._run_stop_hold = False
            event = self._run_event
            if self._run_gate and event is not None and event.is_set():
                self._invalidate_consumers_locked()
                event.clear()
        return True

    def _paused_pending(self) -> list[str]:
        """Процессы набора, от которых ждём ``paused``: лист не ``paused: true``, процесс жив (мёртвый = остановлен).

        Процесс из «перезапускается» (Task 1.7c) тоже считается остановленным: его воплощение приговорено и будет
        остановлено исполнением рестарта, лист его не принимается (``paused`` от него не придёт), а новое воплощение
        поднимается при снятом ``run_event``. Без этого ``ack`` из ``fault`` ждал бы ``run_stop_timeout_s`` (10 с).
        """
        leaves, restarting = self._readiness_view()
        pending: list[str] = []
        for name in self._run_expected_names():
            leaf = leaves.get(name)
            if name in restarting or (isinstance(leaf, dict) and leaf.get("paused") is True):
                continue
            if self._process_alive(name):
                pending.append(name)
        return pending

    def _wait_all_paused(self, timeout_s: float, aborted: Callable[[], bool]) -> list[str] | None:
        """Ждать ``paused: true`` у всех процессов набора не дольше ``timeout_s``, вне любых замков (heartbeat идут
        через ``message_processor``). Итог: ``[]`` — все остановлены; список — не подтвердившие к сроку;
        ``None`` — прервано."""
        deadline = time.monotonic() + timeout_s
        while True:
            if aborted():
                return None
            pending = self._paused_pending()
            if not pending:
                return []
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return pending
            time.sleep(min(self._STOP_POLL_S, remaining))

    def _run_stop_finish(self, *, fault: bool, seq: int, names: list[str], timeout_s: float) -> None:
        """Итог: не подтвердившие входят в ``unconfirmed_stop``. STOP — ``settled`` по оценке (``ready``/``not_ready``);
        авария — состояние остаётся ``fault``, ``fault_stop_done``, причины срока — в ``last_fault.reasons``."""
        added = {name: timeout_s for name in names}
        if fault:
            append_failed: Exception | None = None
            with self._run_lock:
                last = self._run_last_fault
                if self._fault_seq != seq or self._run_state is not RunState.fault or last is None:
                    return
                try:
                    if added:
                        have = {(r.get("node"), r.get("reason")) for r in last["reasons"]}
                        fresh = [stop_unconfirmed_reason(n, timeout_s) for n in names]
                        fresh = [r for r in fresh if (r["node"], r["reason"]) not in have]
                        self._run_last_fault = {**last, "reasons": [dict(r) for r in last["reasons"]] + fresh}
                except Exception as exc:  # noqa: BLE001 — дописывание причин срока не должно оставить ``ack`` без выхода
                    append_failed = exc
                finally:
                    self._fault_stop_done = True  # выход из ``fault`` (``ack``) гарантирован при любом сбое выше
            if append_failed is not None:
                self._log_error(f"остановка в аварии: причины срока не дописаны ({type(append_failed).__name__})")
            self._mark_unconfirmed(added)
            self._publish_run_state()
            self._finish_inspection_shutdown()
            return
        with self._run_lock:
            if self._run_state is not RunState.stopping:
                return  # system.shutdown обогнал: машину ведёт он
        self._mark_unconfirmed(added)
        ready, reasons = self._evaluate_or_fail()  # F2: итог STOP случается и при сбое оценки
        self._run_apply("settled", ready=ready, reasons=reasons)
        self._finish_inspection_shutdown()

    def _finish_inspection_shutdown(self) -> None:
        """Only the completed STOP may release the system shutdown waiting on it."""
        with self._run_lock:
            if not self._shutdown_after_drain or self._run_state in (RunState.running, RunState.stopping):
                return
            self._shutdown_after_drain = False
        self._run_apply("shutdown")
        self._finish_pre_stop()

    def _cmd_system_shutdown(self, data=None, **kwargs) -> dict:
        """Запустить завершение системы.

        Аргументы (ADR-PMM-038, Task 0.2 gui-graceful-close):
          * ``mode`` — ``graceful`` (по умолчанию) | ``force``;
          * ``deadline_s`` — только для ``force``: срок стопа детей от момента команды,
            0.1..5.0 с включительно, по умолчанию 1.0. Для ``graceful`` не читается.
        Ошибка аргументов → ``{"error": ...}``, ни одно событие не взводится.

        Ответ (Task 1.4, ADR-PMM-044): ``accepted`` — стоп начат или эскалирован этой командой;
        ``phase`` — фаза хода стопа после команды (``pre_stop`` при шагах ``pre_stop``); повтор
        ``graceful`` — ``accepted: False, reason: "already_stopping", phase``; повтор ``force`` —
        ``already_set`` + ``accepted: False, reason``; ``force`` поверх graceful — ``escalated``.

        Команда == системный стоп (Task 1.1 lifecycle-stop-ownership): взводит ОБЩИЙ
        ``system_stop_event`` — тот же путь, что закрытие окна GUI и ``harness.stop()``.
        Дети гаснут параллельно, их хук выхода идёт с ``system_stop=True`` и ставит метки
        «читатель ушёл» (ADR-SRM-016). Без этого PM останавливал детей по одному, и
        хук на выходе ждал feeder'ы очередей до terminate спавнера (5.8 с).

        ``force`` не добавляет ни потока, ни нового kill: он только обрезает срок, который
        ``_ChildrenStop.join_until`` отдаёт группе; добивание остаётся за фазой 3 области.
        """
        args = _merge_cmd_args(data, kwargs)
        mode = args.get("mode", "graceful")
        if mode not in ("graceful", "force"):
            return {"error": "mode: graceful|force"}
        # Task 1.2a: отправитель внешнего ``process.command`` — только ``_EnvelopeSender`` от
        # ``_handle_process_command``; ``_sender`` из ``data`` клиента (прямая команда) — ``unknown``.
        sender = args.get(_SHUTDOWN_SENDER_KEY)
        initiator = (
            str(sender)[:_SHUTDOWN_INITIATOR_MAX] if isinstance(sender, _EnvelopeSender) and sender else "unknown"
        )
        if mode == "graceful":
            return self._shutdown_graceful(initiator)
        deadline_s = args.get("deadline_s", 1.0)
        # Диапазон ДО isfinite: сравнение int с float точное, а math.isfinite(10**400)
        # бросил бы OverflowError. NaN и inf диапазон не проходят и так.
        if (
            isinstance(deadline_s, bool)
            or not isinstance(deadline_s, (int, float))
            or not 0.1 <= deadline_s <= 5.0
            or not math.isfinite(deadline_s)
        ):
            return {"error": "deadline_s: 0.1..5.0"}
        deadline_s = float(deadline_s)
        self._run_apply("shutdown")  # Task 1.4: событие работы снято и состояние shutting_down — ДО событий стопа
        reply: dict = {"success": True, "message": "Shutdown initiated"}
        children_stop = getattr(self, "_children_stop", None)
        if children_stop is None:
            # Запасной путь (двойники из ``__new__``): шаги не исполняются; идущие — отменяются (ADR-PMM-044).
            self._log_warning("force: стоп детей не зарегистрирован — выполняю graceful")
            begun = self._begin_system_stop("graceful", initiator, None)
            self._cancel_pre_stop("force")
            self._leave_pre_stop()
            reply.update(mode="graceful", accepted=begun, phase=self._system_stop_phase())
            if not begun:
                reply["reason"] = "already_stopping"
        # СНАЧАЛА срок, потом события: иначе область успеет начать стоп без срока.
        elif children_stop.set_force_deadline(time.monotonic() + deadline_s):
            self._force_deadline_s = deadline_s
            self._log_info(f"force: срок стопа детей {deadline_s} с")
            reply.update(mode="force", deadline_s=deadline_s)
            # Ход стопа — ДО событий: иначе опрос status успел бы начать его как ``event`` (ленивый begin).
            if self._begin_system_stop("force", initiator, deadline_s):
                reply.update(accepted=True, phase=self._system_stop_phase())
            else:
                # Поверх идущего graceful — эскалация (Task 1.4): срок от команды, шаг отменён, переход в
                # ``children`` и события — здесь, на потоке приёма, не дожидаясь потока шагов.
                escalated = self._escalate_system_stop("force", deadline_s)
                self._cancel_pre_stop("force")
                self._leave_pre_stop()
                reply.update(accepted=True, escalated=escalated, phase=self._system_stop_phase())
        else:
            # Первый force выигрывает: ответ несёт ДЕЙСТВУЮЩИЙ срок, а не запрошенный.
            effective = self._force_deadline_s if self._force_deadline_s is not None else deadline_s
            self._log_info(f"force: срок уже стоит ({effective} с), повтор не меняет")
            reply.update(
                mode="force", deadline_s=effective, already_set=True, accepted=False, reason="already_stopping"
            )
        self._log_info("System shutdown requested via command")
        self._set_stop_events()
        # Публикация — после взвода событий и вне лока словаря.
        self._publish_system_stop()
        return reply

    def _shutdown_graceful(self, initiator: str) -> dict:
        """``system.shutdown mode=graceful`` (Task 1.4, ADR-PMM-044).

        Есть принятые шаги ``pre_stop`` и PM ещё не гасится — фаза ``pre_stop``: шаги одной операцией
        ``pm-pre-stop``, события взводит поток шагов. Иначе — фаза ``children`` и события сразу.
        Повтор во время стопа — ранний ответ ``already_stopping`` без событий и без публикации.
        Ни одного блокирующего вызова: ответ уходит до закрытия сокета (класс S, поток приёма).
        """
        steps = self._pre_stop_steps
        executor = self._pre_stop_executor
        with_steps = bool(steps) and executor is not None and not self._pm_stopping()
        # Task 1.4 system-run-state (amendments §9): из ``running`` с гейтом — шаги при ВЗВЕДЁННОМ событии, затем
        # shutdown в машину (снимает событие), ожидание ``paused``, затем события стопа; один проход ``pre_stop``.
        # Иначе shutdown в машину — первым шагом, остальное как в gui-graceful-close 1.4.
        state = self._run_snapshot()[0]
        gated = self._run_gate and self._run_event is not None
        from_running = state is RunState.running and gated
        drain = (
            gated
            and state in (RunState.running, RunState.stopping)
            and bool(drain_routes(getattr(self, "_process_configs", {}) or {}))
        )
        if not from_running and not drain:
            self._run_apply("shutdown")
        if drain:
            # One deadline for receipt reconciliation, another for paused acknowledgements.
            window_s = sum(step.timeout_s for step in steps) + 2 * self._run_stop_timeout()
            begun = self._begin_system_stop("graceful", initiator, None, phase="pre_stop", window_s=window_s)
        elif with_steps:
            window_s = sum(step.timeout_s for step in steps) + (self._run_stop_timeout() if from_running else 0.0)
            begun = self._begin_system_stop("graceful", initiator, None, phase="pre_stop", window_s=window_s)
        else:
            begun = self._begin_system_stop("graceful", initiator, None)
        if not begun:
            phase = self._system_stop_phase()
            if phase != "pre_stop":
                # Вне ``pre_stop`` повтор взводит события, как до 1.4 (идемпотентно; страж Task 0.2): стоп,
                # начатый ``_ChildrenStop.request_stop`` без событий, всё равно гасит корень. Шаги не режутся.
                self._set_stop_events()
            return {
                "success": True,
                "message": "Shutdown initiated",
                "accepted": False,
                "reason": "already_stopping",
                "phase": phase,
            }
        reply = {
            "success": True,
            "message": "Shutdown initiated",
            "accepted": True,
            "mode": "graceful",
            "phase": self._system_stop_phase(),
        }
        self._log_info("System shutdown requested via command")
        if drain:
            # Reuse an operator STOP in progress. Never queue another waiter behind
            # the same lifecycle executor or run pre_stop twice.
            with self._run_lock:
                self._shutdown_after_drain = True
            new, _, prev = self._run_apply("stop", hold_event=True)
            if prev is RunState.running and new is RunState.stopping:
                self._start_stop_sequence(gated, with_steps)
            elif new is not RunState.stopping:
                self._finish_inspection_shutdown()
            self._publish_system_stop()
            return reply
        if from_running:
            self._log_info(
                f"shutdown из running: шагов pre_stop {len(steps) if with_steps else 0}, затем ожидание paused"
            )
            action = lambda: self._run_shutdown_pass(with_steps)  # noqa: E731

            def finish(_result: Any) -> None:
                # Ревью Ф1, m1: отказ исполнителя шагов зовёт ``finish`` без прохода — ``shutdown`` в машину подаётся и
                # тут, до событий стопа. После прохода повтор — no-op (``shutdown`` из ``shutting_down`` не меняет
                # ни состояние, ни ``since``; публикация пропускает неизменённые значения).
                self._run_apply("shutdown")
                self._finish_pre_stop()

            if with_steps:
                executor.submit(action, frozenset({"system"}), finish)
            else:
                self._submit_run_sequence(action, "run-shutdown", finish)
            self._publish_system_stop()
            return reply
        if with_steps:
            self._log_info(f"pre_stop: шагов {len(steps)} — события стопа после них")
            # Отказ submit (шаги отменены до старта) зовёт reply сразу — тогда события взводит он.
            executor.submit(self._run_pre_stop, frozenset({"system"}), lambda _result: self._finish_pre_stop())
            self._publish_system_stop()
            return reply
        self._set_stop_events()
        self._publish_system_stop()
        return reply

    def _run_shutdown_pass(self, with_steps: bool) -> None:
        """Проход graceful-shutdown из ``running``: шаги -> ``shutdown`` в машину (снимает событие) -> ждать
        ``paused`` -> события стопа (``finally``, как ``_run_pre_stop``). Не подтвердившие — WARNING: машина уходит."""
        try:
            # Task 2.7d (ADR-PMM-051): флаг ``run_active`` снят уже в ``_begin_system_stop`` (до постановки прохода);
            # шаги идут в ``running`` при снятом флаге и взведённом ``run_event`` (Task 1.4).
            if with_steps:
                self._run_pre_stop_loop()
            self._run_apply("shutdown")
            names = self._wait_all_paused(self._run_stop_timeout(), lambda: self._pre_stop_cancel_source() is not None)
            if names:
                self._log_warning(f"shutdown: не подтвердили остановку ({len(names)}): {', '.join(names)}")
        except Exception as exc:  # noqa: BLE001 — граница потока: события взводит finally
            self._log_error(f"shutdown: проход из running — исключение {type(exc).__name__}")
        finally:
            self._finish_pre_stop()

    def _system_stop_phase(self) -> str | None:
        """Текущая фаза хода стопа или ``None``."""
        info = self._system_stop_snapshot()
        return info.get("phase") if info is not None else None

    def _set_stop_events(self) -> None:
        """Взвести ``_system_stop_event`` (если есть) и ``stop_event``. Идемпотентно."""
        ev = getattr(self, "_system_stop_event", None)
        if ev is not None:
            ev.set()
        self.stop_event.set()

    def _cmd_system_stats(self, data=None, **kwargs) -> dict:
        """Статистика системы.

        Параметр data принимается но не используется — команда не требует аргументов.
        """
        stats: dict = {}
        if hasattr(self, "_process_monitor"):
            stats["monitor"] = self._process_monitor.get_stats()
        stats["processes"] = self.get_all_processes_status()
        return stats

    def _cmd_supervision_status(self, data=None, **kwargs) -> dict:
        """Supervision-снимок (D.1b): epoch топологии + per-process incarnation,
        restart_count, last_exit, status, pid, started_at, manual_restarts.
        Опц. фильтр ``data["process"]``.

        Наружу отдаём routing-fence-истину PM (``_incarnations``/``_routing_epoch``)
        + monitor-срез (restart/exit/status) + ОС-истину инстанса одним ответом.

        Ф2 Task 2.1 — маркер «до/после рестарта»:
          - ``pid`` (истина ОС, читается из реестра в момент запроса) и
            ``instance_restarts`` (счётчик выполненных ``restart_process`` —
            и ручных, и авто-рестартов supervision) видят замену инстанса
            ВСЕГДА, в обоих режимах ``restart_reuse_queues``;
          - ``incarnation`` растёт, когда сменилась identity очередей: по умолчанию
            (свежие очереди, ADR-PMM-054) — на каждом рестарте; при откате
            ``restart_reuse_queues: true`` — только если проба заставила их пересоздать;
          - ``orphaned_read_locks`` — накопленное число очередей процесса, чей замок
            чтения на рестарте был занят без живого читателя (C-36);
          - ``restart_count`` — краш-рестарты в окне истории монитора; ручной
            рестарт в него не попадает (пересечение с instance_restarts —
            только по авто-рестартам).
        """
        self._ensure_routing_state()
        with self._routing_lock:
            epoch = self._routing_epoch
            incarnations = dict(self._incarnations)
        mon = getattr(self, "_process_monitor", None)
        snap = mon.get_supervision_snapshot() if mon is not None else {}
        # D3: снимки без лока — писатели класса L мутируют словари на потоке исполнителя.
        instance_restarts = dict(getattr(self, "_instance_restarts", None) or {})
        orphaned_read_locks = dict(getattr(self, "_orphaned_read_locks", None) or {})
        started_at = dict(getattr(self, "_instance_started_at", None) or {})
        registry = getattr(self, "_process_registry", None)
        target = data.get("process") if isinstance(data, dict) else None
        # Task 1.2a (ADR-PMM-041): ход системного стопа — копия под локом или None. Фазу из ``status``
        # процессов не выводить: монитор на стопе на паузе (ADR-PMM-036), снимок устаревший.
        # Task 1.2: снимок — ВЫШЕ цикла, срок ``force`` режет ``stop_deadline_at`` записей. Сигнал читается ДО
        # снимка: сигнал детям идёт после начала хода стопа, значит снимок после него уже видит стоп (и ``force``).
        # Task 1.3 (ADR-PMM-043): сигнал — по волне имени (у ``last`` свой момент), тот же набор имён, что цикл ниже.
        names = sorted(set(snap) | set(incarnations) | set(instance_restarts) | set(started_at))
        signalled = {name: self._children_signalled_at(name) for name in names if not target or name == target}
        system_stop = self._system_stop_snapshot()
        if system_stop is None and self._pm_stopping():
            # Событие взведено снаружи (fallback GUI, harness), ``request_stop`` ещё не звали: окна
            # «стоп идёт, а system_stop пуст» нет. Идемпотентно — первый выигрывает.
            self._begin_system_stop("graceful", "event", None)
            system_stop = self._system_stop_snapshot()
        force_deadline = None
        if system_stop is not None and system_stop.get("mode") == "force":
            value = system_stop.get("deadline_at")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                force_deadline = float(value)
        processes: dict = {}
        for name in names:
            if target and name != target:
                continue
            signalled_at = signalled.get(name)
            s = snap.get(name, {})
            proc = registry.get_process_by_name(name) if registry is not None else None
            if proc is None and name == getattr(self, "name", None):
                # PM не состоит в собственном реестре (он оркестратор, не ребёнок) —
                # без этого он вечно отдавал бы про СЕБЯ pid=null/alive=null, хотя
                # знает свой pid точно. Найдено на live-прогоне Ф2 Task 2.1.
                pid_val: int | None = os.getpid()
                alive_val: bool | None = True
            else:
                pid_val = getattr(proc, "pid", None)
                alive_val = bool(proc.is_alive()) if proc is not None else None
            processes[name] = {
                "incarnation": incarnations.get(name, 0),
                "restart_count": s.get("restart_count", 0),
                "last_exit": s.get("last_exit"),
                "status": s.get("status"),
                "pid": pid_val,
                "alive": alive_val,
                "started_at": started_at.get(name),
                "instance_restarts": instance_restarts.get(name, 0),
                "orphaned_read_locks": orphaned_read_locks.get(name, 0),
                # Task 1.10: как умер ребёнок при последнем стопе текущего воплощения (D1); None — не стопался.
                "stop_outcome": registry.stop_outcome(name) if registry is not None else None,
                # Task 1.2 (ADR-PMM-042): волна стопа имени и срок, после которого ребёнок «завис».
                "stop_wave": self._stop_wave(name),
                "stop_deadline_at": (
                    self._stop_deadline_at(registry, name, signalled_at, force_deadline) if proc is not None else None
                ),
            }
        if system_stop is not None:
            # C-88 (ADR-PMM-045): наблюдатель опрашивает статус во время стопа; снимок с ``done`` отдан —
            # ожидание в ``_ChildrenStop`` отпускает. Значение ``system_stop`` — копия из ``_system_stop_snapshot``.
            self._status_served_during_stop_at = time.monotonic()
            if system_stop.get("phase") == "done":
                self._status_done_served_event.set()
        return {"success": True, "epoch": epoch, "processes": processes, "system_stop": system_stop}

    def _stop_wave(self, name: str) -> str:
        """Волна системного стопа имени (Task 1.3, ADR-PMM-043): из реестра; двойник без строки — ``"main"``."""
        getter = getattr(getattr(self, "_process_registry", None), "stop_wave", None)
        if not callable(getter):
            return STOP_WAVE_MAIN
        try:
            wave = getter(name)
        except Exception:  # noqa: BLE001 — статус не падает от волны одного имени
            return STOP_WAVE_MAIN
        return wave if isinstance(wave, str) else STOP_WAVE_MAIN

    def _children_signalled_at(self, name: str | None = None) -> float | None:
        """Момент сигнала стопа детям корня (``time.time()``) от группы, не PM-часы; нет — ``None``.

        Task 1.3: ``name`` — момент сигнала волны этого имени. Двойники ``_children_stop`` в тестах геттера
        не имеют или отдают не число — ``None``; геттер без параметров (сигнатура) — зовётся без имени.
        """
        getter = getattr(getattr(self, "_children_stop", None), "signalled_at", None)
        if not callable(getter):
            return None
        try:
            value = getter(name) if _takes_argument(getter) else getter()
        except Exception as exc:  # noqa: BLE001 — статус не падает от геттера срока
            self._log_warning(f"supervision.status: signalled_at() упал: {exc}")
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    @staticmethod
    def _stop_deadline_at(
        registry: Any, name: str, signalled_at: float | None, force_deadline: float | None
    ) -> float | None:
        """Срок стопа ребёнка (Task 1.2, ADR-PMM-042): сигнал + окно имени; при ``force`` — не позже его срока.

        Верхняя оценка: настоящий ``terminate`` идёт в ``min(сигнал + окно, срок области)``. До сигнала,
        вне стопа и у реестра без числового окна (двойник) — ``None``.
        """
        if signalled_at is None or registry is None:
            return None
        getter = getattr(registry, "stop_window_s", None)
        if not callable(getter):
            return None
        try:
            window = getter(name)
        except Exception:  # noqa: BLE001 — статус не падает от окна одного имени
            return None
        if isinstance(window, bool) or not isinstance(window, (int, float)):
            return None
        deadline = signalled_at + float(window)
        if force_deadline is not None:
            deadline = min(deadline, force_deadline)
        return deadline

    # -------------------------------------------------------------------------
    # Topology commands
    # -------------------------------------------------------------------------

    def _cmd_topology_apply(self, data=None, **kwargs) -> dict:
        """Применить новую топологию процессов.

        Маршрутизирует в ``apply_topology`` (не напрямую в менеджер) —
        чтобы транзакция, snapshot, rollback и debounce не обходились.
        """
        # Task 1.5 system-run-state: гейт по состоянию машины — ПЕРВЫМ, до разбора аргументов, debounce, ретаргета
        # адреса рецепта и любых записей (работает и при ``run_gate: false``: машина ведётся всегда). Применение
        # допустимо только из ``booting``/``not_ready``/``ready``; одна точка — покрывает и ``recipe.activate``.
        refusal = self._topology_apply_gate(self._run_snapshot()[0])
        if refusal is not None:
            return refusal
        args = _merge_cmd_args(data, kwargs)
        td = args.get("topology_dict")
        if td is None:
            return {"error": "topology_dict required"}
        # R6-G: debounce судится ДО ретаргета. Прежде отклонённый по cooldown
        # запрос успевал переставить адрес и откатить его обратно — то есть
        # дёргал watcher парой stop/start за замену, которой не было. Проверка
        # одна на два вызова (здесь и внутри `apply_topology`): второго
        # механизма коалесинга не появляется, а решает по-прежнему владелец
        # побочных эффектов — просто теперь мы не платим за его отказ.
        debounced = self._topology_debounce_reject()
        if debounced is not None:
            return debounced
        # Task 1.3 system-run-state: применение топологии — снова ``booting``; итог (успех, откат или
        # исключение) закрывает ``settled`` по оценке агрегата. Состояние могло уйти в ``running`` и т.п. между
        # гейтом выше и этим переходом (START/STOP параллельно): отказ машины — тот же ответ, без побочных эффектов.
        new, code, _prev = self._run_apply("apply")
        if code is not None:
            return self._topology_apply_refusal(code)
        try:
            return self._topology_apply_retargeted(args, td)
        finally:
            self._settle_run_state()

    def _topology_apply_gate(self, state: RunState) -> dict | None:
        """Отказ ``topology.apply`` по состоянию машины (чистая проверка таблицей, без записи) или ``None``."""
        new, code = transition(state, "apply", ready=True)
        return None if code is None else self._topology_apply_refusal(code)

    @staticmethod
    def _topology_apply_refusal(code: str) -> dict:
        """Ответ-отказ: ``error`` — код машины (``fault_unacknowledged`` для аварии), ``message`` — что сделать."""
        if code == "fault_unacknowledged":
            message = "сначала Квитировать"
        elif code == "shutting_down":
            message = "система завершает работу"
        else:
            message = "сначала ОСТАНОВИТЬ"
        return {"success": False, "error": code, "message": message}

    def _topology_apply_retargeted(self, args: dict, td: Any) -> dict:
        """Тело ``topology.apply`` после debounce: ретаргет адреса рецепта, ``apply_topology``, откат адреса."""
        # Task 5.12: L2-watcher обязан переехать на спутник НОВОГО рецепта. Иначе
        # правка нового файла молча не применяется, а правка старого — применяется,
        # и оба симптома читаются как «hot-reload сломался».
        #
        # R6 (живой switch, 2026-07-29): ретаргет идёт ДО сборки. Адрес рецепта
        # ассемблер читает на КАЖДОЙ сборке, и пересозданные процессы уносили
        # адрес покинутого рецепта — живьём новорождённые получали `r6_a.yaml`
        # при активном `r6_b.yaml`. Откат при неудаче явный: адрес обязан
        # описывать ту топологию, которая на самом деле крутится.
        previous = self._observability_recipe_address()
        self._retarget_recipe_address(str(args.get("recipe_path") or ""))
        try:
            # Слой рецепта раздаёт сам `apply_topology` — ОДНИМ конвертом вместе
            # со сбросом сессии (R6-E). Адрес он берёт из конфига, куда его
            # только что положил ретаргет: два аргумента одного факта разошлись
            # бы ровно там, где `apply_topology` зовут в обход команды.
            result = self.apply_topology(td)
        except BaseException:
            # Ревью R6, находка 3: часть `apply_topology` живёт ВНЕ её внутреннего
            # try, и вылетевшее оттуда исключение проносило адрес мимо ветки
            # отката — новый рецепт при живой старой топологии. Адрес обязан
            # описывать то, что на самом деле крутится.
            self._retarget_recipe_address(previous)
            raise
        # После подтверждённого switch прикладная фаза может потребовать сверки.
        # Адрес остаётся у реально применённой топологии вплоть до её собственного отката.
        if not result.get("success") and result.get("topology_applied") is not True:
            self._retarget_recipe_address(previous)
        return result

    def _topology_debounce_reject(self) -> dict | None:
        """Отказ debounce (in-flight guard + cooldown) или ``None``, если можно идти.

        Единственная реализация коалесинга; зовут её двое — команда (до ретаргета,
        R6-G) и сам ``apply_topology`` (он владелец побочных эффектов и обязан
        держать инвариант даже при прямом вызове). Проверка идемпотентна и ничего
        не меняет, поэтому двойной вызов безопасен: гонка между ними всё равно
        разрешается второй проверкой, а адрес откатывает ветка неуспеха.
        """
        if getattr(self, "_replace_in_progress", False):
            self._log_warning("apply_topology: замена уже выполняется — запрос пропущен (debounce)")
            return {
                "success": False,
                "debounced": True,
                "error": "замена уже выполняется",
                "rolled_back": False,
            }
        cooldown = float(self.get_config("replace_debounce_s") or 0.0)
        if cooldown > 0.0 and (time.monotonic() - getattr(self, "_last_replace_ts", 0.0)) < cooldown:
            self._log_info("apply_topology: запрос в пределах cooldown — пропущен (debounce)")
            return {
                "success": False,
                "debounced": True,
                "error": "debounce cooldown",
                "rolled_back": False,
            }
        return None

    def _observability_recipe_address(self) -> str:
        """Действующий адрес рецепта (слой L2) — для отката и для конверта switch'а.

        Чтение адреса не имеет права уронить УСПЕШНО применённую топологию: этот
        вызов живёт на success-пути ``apply_topology``, и вылетевшее отсюда
        исключение откатывало бы живой switch из-за неудавшейся наблюдаемости.
        Пустая строка — честное «источник неизвестен», но молчать о ней нельзя.
        """
        from ...process_module.configs.observability_layers import RECIPE_PATH_CONFIG_KEY

        get_config = getattr(self, "get_config", None)
        if not callable(get_config):
            return ""
        try:
            return str(get_config(RECIPE_PATH_CONFIG_KEY, "") or "")
        except Exception as exc:  # noqa: BLE001 — см. докстринг
            self._log_error(f"[observability] адрес рецепта не прочитан из конфига: {exc}")
            return ""

    def _retarget_recipe_address(self, recipe_path: str) -> str:
        """Перевести адрес рецепта (и watcher за ним) — возвращает РЕЗОЛВНУТЫЙ путь.

        Раздача слоя НЕ обусловлена наличием ретаргета: watcher — про файлы
        оркестратора, слой — про конфиг каждого процесса. Свяжи мы их, и
        потребитель framework без ``app_module`` (у него метода нет) молча
        остался бы на секции покинутого рецепта.

        Task 5.11: без хука ``app_module`` адрес всё равно записывается в конфиг.
        Он не собственность watcher'а — его читают ещё ассемблер на каждой сборке
        и ``observability.persist``; оставь мы запись только внутри хука, PM без
        app_module называл бы источником слоя покинутый рецепт, а раздача уезжала
        бы по старому адресу.
        """
        retarget = getattr(self, "retarget_observability_recipe_watcher", None)
        if not callable(retarget):
            resolved = str(recipe_path or "")
            update_config = getattr(self, "update_config", None)
            if callable(update_config):
                from ...process_module.configs.observability_layers import RECIPE_PATH_CONFIG_KEY

                try:
                    update_config(RECIPE_PATH_CONFIG_KEY, resolved)
                except Exception as exc:  # noqa: BLE001 — адрес не должен ронять switch
                    self._log_error(f"[observability] адрес рецепта не записан в конфиг: {exc}")
            return resolved
        try:
            return str(retarget(str(recipe_path or "")) or "")
        except Exception as exc:  # noqa: BLE001 — ретаргет не должен ронять switch
            self._log_error(f"[observability] ретаргет L2-watcher после switch не удался: {exc}")
            return str(recipe_path or "")

    def _recipe_layer_payload(self, topology_dict: dict | None) -> dict:
        """Ключи слоя L2 нового рецепта для конверта switch'а (адрес + сырая секция).

        Рассылается СЫРАЯ секция ``observability`` рецепта, а долька процесса
        резолвится у получателя тем же ``resolve_recipe_section``, что и на boot.
        Иначе switch и старт трактовали бы один файл по-разному — а это ровно тот
        класс расхождения, который 5.12 закрывала как «boot ≡ reload».

        Свою дольку оркестратор берёт из ЭТОГО ЖЕ конверта — в
        ``_reset_observability_sessions``, тем же ``resolve_recipe_section`` и по
        собственному имени (Task 5.13). Прежняя редакция исключала себя, и это
        было верно ровно до тех пор, пока boot тоже ничего ему не давал:
        исключение держало switch и boot в согласии — оба молчали. Теперь оба
        выдают, и согласие сохранено с другой стороны.

        **Спутник в конверт НЕ кладётся (ФР-3).** Task 5.13 (шаг 6) домерживала
        его здесь — и это чинило настоящий дефект (protected-процесс терял после
        switch сохранённую ``observability.persist`` настройку), но чинило не с
        той стороны. Конверт задаёт получателю БАЗУ слоя, а базу получатель
        кладёт себе в конфиг (``OVERRIDE_CONFIG_KEY``) и переживает с ней
        пересборки. Слой заменяется целиком, база — нет: спутник в базе означал,
        что снятый из него ключ не исчезнет уже никогда.

        Настоящий адресат обоих случаев — ``compose_over_base``, и он исполняется
        у получателя ПОСЛЕ записи базы (см. ветку switch'а в
        ``builtin_commands._cmd_config_reload``), у оркестратора — в
        ``_reset_observability_sessions``. Спутник читается из ОДНОГО файла одним
        кодом, а на проводе едет только то, что сказал сам рецепт.
        """
        section = topology_dict.get("observability") if isinstance(topology_dict, dict) else None
        # Нормализация к dict — не косметика: получатель различает `None`
        # («рецепт переехал, слой не трогать») и `{}` («новый рецепт про
        # наблюдаемость молчит» → снять прежний слой). До ФР-3 её делал
        # `merge_companion_over` побочным эффектом своего `base`; убрав мерж,
        # нормализацию пришлось назвать явно — иначе молчащий рецепт перестал
        # бы снимать слой покинутого, и тот действовал бы вечно.
        section = dict(section) if isinstance(section, dict) else {}
        recipe_path = self._observability_recipe_address()
        return {
            # Пустая секция едет как `{}`, а не пропускается: «новый рецепт про
            # наблюдаемость молчит» обязано СНЯТЬ прежний слой, иначе покинутый
            # рецепт продолжал бы действовать вечно.
            "observability_recipe": section,
            "observability_recipe_path": recipe_path,
        }

    def _cmd_topology_get(self, data=None, **kwargs) -> dict:
        """Получить текущую топологию.

        Параметр data принимается но не используется — команда не требует аргументов.
        """
        if self._topology_manager is None:
            return {"error": "TopologyManager not initialized"}
        result = self._topology_manager.get()
        # D3: менеджер отдаёт живой словарь; писатель класса L меняет его на потоке исполнителя.
        topology = result.get("topology") if isinstance(result, dict) else None
        if isinstance(topology, dict):
            result = {**result, "topology": dict(topology)}
        return result

    def _cmd_topology_diff(self, data=None, **kwargs) -> dict:
        """Dry-run: вычислить diff без применения."""
        args = _merge_cmd_args(data, kwargs)
        if not (td := args.get("topology_dict")):
            return {"error": "topology_dict required"}
        if self._topology_manager is None:
            return {"error": "TopologyManager not initialized"}
        return self._topology_manager.diff(td)

    # -------------------------------------------------------------------------
    # Wire commands — runtime-настройка SHM-каналов между процессами
    # -------------------------------------------------------------------------

    def _cmd_wire_setup(self, data=None, **kwargs) -> dict:
        """Настроить wire-канал: аллоцировать SHM и отправить wire.configure в процессы.

        Поддерживает вызов через Dispatcher(data_dict) и прямой вызов(kwargs).

        Параметры в data:
            wire_key: уникальный ключ wire (например "camera→processor")
            source_process: имя процесса-отправителя
            target_process: имя процесса-получателя
            transport: тип транспорта ("router" для SHM)
            shm_config: dict с параметрами SHM (shm_name, buffer_slots, owner_process)
        """
        kwargs = _merge_cmd_args(data, kwargs)

        wire_key = kwargs.get("wire_key", "")
        source_process = kwargs.get("source_process", "")
        target_process = kwargs.get("target_process", "")
        transport = kwargs.get("transport", "router")
        shm_config = kwargs.get("shm_config") or {}

        if not wire_key:
            return {"error": "wire_key required"}
        if not source_process or not target_process:
            return {"error": "source_process и target_process обязательны"}

        # SHM аллокация (если transport == "router")
        shm_name = shm_config.get("shm_name", wire_key)
        buffer_slots = shm_config.get("buffer_slots", DEFAULT_FRAME_RING_DEPTH)
        owner = shm_config.get("owner_process", source_process)

        if transport == "router":
            mm = getattr(self.shared_resources, "memory_manager", None) if self.shared_resources else None
            if mm and hasattr(mm, "create_memory_dict"):
                try:
                    frame_shape = tuple(shm_config.get("frame_shape", (480, 640, 3)))
                    dtype = shm_config.get("dtype", "uint8")
                    mm.create_memory_dict(
                        owner,
                        {shm_name: (1, frame_shape, dtype)},
                        buffer_slots,
                    )
                    self._log_info(
                        f"wire.setup: SHM аллоцирован — owner={owner}, slot={shm_name}, buffer_slots={buffer_slots}"
                    )
                except Exception as exc:
                    self._log_error(f"wire.setup: SHM аллокация не удалась: {exc}")
                    return {"success": False, "wire_key": wire_key, "error": str(exc)}
            else:
                self._log_warning("wire.setup: memory_manager недоступен, SHM не аллоцирован")

        # Сохранить wire в трекер
        self._active_wires[wire_key] = {
            "source_process": source_process,
            "target_process": target_process,
            "transport": transport,
            "shm_config": {
                "shm_name": shm_name,
                "buffer_slots": buffer_slots,
                "owner_process": owner,
            },
            "status": "pending",
        }

        # IPC в source process: wire.configure (role=sender)
        configure_base = {
            "wire_key": wire_key,
            "shm_name": shm_name,
            "shm_owner": owner,
            "buffer_slots": buffer_slots,
        }

        source_cmd = {
            "type": "system",
            "command": "wire.configure",
            "sender": self.name,
            "data": {**configure_base, "role": "sender"},
        }
        try:
            self.send_message(source_process, source_cmd)
        except Exception as exc:
            self._log_error(f"wire.setup: не удалось отправить wire.configure в {source_process}: {exc}")

        # IPC в target process: wire.configure (role=receiver)
        target_cmd = {
            "type": "system",
            "command": "wire.configure",
            "sender": self.name,
            "data": {**configure_base, "role": "receiver"},
        }
        try:
            self.send_message(target_process, target_cmd)
        except Exception as exc:
            self._log_error(f"wire.setup: не удалось отправить wire.configure в {target_process}: {exc}")

        self._active_wires[wire_key]["status"] = "active"
        self._log_info(f"wire.setup: канал '{wire_key}' настроен ({source_process} → {target_process})")
        return {"success": True, "wire_key": wire_key}

    def _cmd_wire_teardown(self, data=None, **kwargs) -> dict:
        """Разобрать wire-канал: отправить wire.deconfigure в процессы и удалить из трекера.

        Поддерживает вызов через Dispatcher(data_dict) и прямой вызов(kwargs).

        Параметры в data:
            wire_key: ключ wire для удаления
            source_process: имя процесса-отправителя
            target_process: имя процесса-получателя
        """
        kwargs = _merge_cmd_args(data, kwargs)

        wire_key = kwargs.get("wire_key", "")
        if not wire_key:
            return {"error": "wire_key required"}

        wire_info = self._active_wires.get(wire_key)
        # Позволяем переопределить процессы из kwargs (для гибкости)
        source_process = kwargs.get("source_process") or (wire_info or {}).get("source_process", "")
        target_process = kwargs.get("target_process") or (wire_info or {}).get("target_process", "")

        # IPC wire.deconfigure в source + target
        deconfigure_cmd_base = {
            "type": "system",
            "command": "wire.deconfigure",
            "sender": self.name,
            "data": {"wire_key": wire_key},
        }

        for process_name in (source_process, target_process):
            if process_name:
                try:
                    self.send_message(process_name, deconfigure_cmd_base)
                except Exception as exc:
                    self._log_error(f"wire.teardown: не удалось отправить wire.deconfigure в {process_name}: {exc}")

        # Удалить из трекера
        self._active_wires.pop(wire_key, None)
        self._log_info(f"wire.teardown: канал '{wire_key}' разобран")
        return {"success": True, "wire_key": wire_key}

    def _cmd_wire_status(self, data=None, **kwargs) -> dict:
        """Статусы wire-каналов.

        Параметр data принимается но не используется — команда не требует аргументов.
        """
        result = {}
        # D3: снимок без лока — wire.setup/teardown мутируют словарь на потоке исполнителя.
        for wire_key, info in list(self._active_wires.items()):
            result[wire_key] = {
                "status": info.get("status", "idle"),
                "source_process": info.get("source_process", ""),
                "target_process": info.get("target_process", ""),
                "transport": info.get("transport", ""),
            }
        return {"success": True, "wires": result}

    # -------------------------------------------------------------------------
    # Wire re-issue при рестарте/switch (Ф3.5) — first-class wire-статусы
    #
    # КОНТЕКСТ A vs B (см. plans/.../f3.5-wire-status.md §Контекст):
    #   A. generic data-path (живой поток камеры) — самовосстанавливается через
    #      routing-epoch Ф3.1 (mw пересоздаётся, shm_actual_name едет в каждом msg).
    #   B. wire.* абстракция (PM-управляемые «провода», заводится ТОЛЬКО GUI
    #      connect_wire → wire.setup) — статический FrameShmMiddleware в дочернем
    #      `_wire_middlewares`. Новый инстанс после рестарта рождается с ПУСТЫМ
    #      `_wire_middlewares` → провод B висит на мёртвом инстансе. Это и есть баг.
    #
    # SHM-регион owner-scoped и переживает рестарт (restart_process зовёт
    # register_process, а НЕ unregister_process — SHM не освобождается),
    # поэтому re-issue = переслать wire.configure ТОЛЬКО в перезапущенный инстанс
    # (пересоздать его middleware); партнёр не трогаем — он читает per-message
    # shm_actual_name и остаётся валиден. Переаллокация SHM не требуется.
    # -------------------------------------------------------------------------

    def _wire_reissue_enabled(self) -> bool:
        """Гейт wire re-issue: конфиг ``wire_reissue_enabled`` (дефолт True).

        Аварийный откат к старому поведению (провода не переигрываются,
        broken_wires снова оседает на 0 при живой топологии): выставить
        ``wire_reissue_enabled: false`` в конфиге PM.
        """
        cfg = self.get_config("wire_reissue_enabled") if hasattr(self, "get_config") else None
        return True if cfg is None else bool(cfg)

    def _mark_wires_broken_for(self, process_name: str) -> None:
        """Пометить задетые провода ``status="broken"`` (honest-статус до re-issue).

        Вызывается при рестарте/switch ПЕРЕД пересозданием инстанса: провод,
        чей source или target — ``process_name``, в этот момент реально мёртв
        (у нового инстанса ещё нет middleware). Монитор публикует
        ``broken_wires ≠ 0`` в это окно (acceptance Ф3.5). После успешного
        re-issue статус вернётся в ``"active"``.
        """
        wires = getattr(self, "_active_wires", None)
        if not isinstance(wires, dict) or not wires:
            return
        for info in wires.values():
            if not isinstance(info, dict):
                continue
            if process_name in (info.get("source_process"), info.get("target_process")):
                info["status"] = "broken"

    def _wire_statuses_for(self, snapshot: dict) -> dict[str, str]:
        """Запомнить статусы проводов, задетых процессами ``snapshot`` (C-64).

        Снимок берётся ПЕРЕД ``_mark_wires_broken_for``: если switch отказал или
        оказался пустым, процессы живы и провода надо вернуть в прежний статус
        (``_restore_wire_statuses``). При выключенном ``wire_reissue_enabled``
        пометки нет — возвращать нечего, словарь пуст.
        """
        if not self._wire_reissue_enabled():
            return {}
        wires = getattr(self, "_active_wires", None)
        if not isinstance(wires, dict) or not wires:
            return {}
        before: dict[str, str] = {}
        for key, info in wires.items():
            if not isinstance(info, dict):
                continue
            if info.get("source_process") in snapshot or info.get("target_process") in snapshot:
                status = info.get("status")
                # Возвращать нечего: статуса нет или провод уже broken до вызова
                # (так «проверка broken + запись» в возврате не может ни записать
                # None, ни затереть чужой active прежним broken).
                if status in (None, "broken"):
                    continue
                before[key] = status
        return before

    def _restore_wire_statuses(self, before: dict[str, str]) -> None:
        """Вернуть проводам статусы, снятые ``_wire_statuses_for`` (C-64).

        Возврат только если текущее значение всё ещё ``"broken"``: у ключа
        ``status`` есть писатель вне исполнителя (поток ``ready-gate-<имя>`` в
        ``_send_wire_configure``); если отложенная переигровка уже поставила
        ``active``, возврат прежнего ``broken`` затёр бы её. Разобранный в окне
        провод (``wire.teardown``) не воскрешается, новый — не трогается.
        Замка нет: topology.apply / wire.setup / wire.teardown идут одним
        последовательным исполнителем.

        Сбой возврата не должен запускать откат живых процессов (урок
        ``feedback_side_effect_must_not_undo_the_transaction``): тело в своём
        try/except, ошибка уходит в журнал.
        """
        try:
            wires = getattr(self, "_active_wires", None)
            if not isinstance(wires, dict):
                return
            for key, status in before.items():
                info = wires.get(key)
                if isinstance(info, dict) and info.get("status") == "broken":
                    info["status"] = status
        except Exception as exc:
            self._log_error(f"apply_topology: возврат статусов проводов не удался: {exc}")

    def _reissue_wires_for(self, process_name: str) -> int:
        """Переиграть ``wire.configure`` для проводов, задевающих ``process_name``.

        Перебирает ``_active_wires``; для каждого провода, где ``process_name`` —
        source или target, шлёт ``wire.configure`` в перезапущенный инстанс с
        ролью (``sender`` для source, ``receiver`` для target) и сохранённым
        ``shm_config`` (как в ``_cmd_wire_setup``). Успех → провод снова
        ``"active"``.

        Guard'ы (безопасно на mock-PM и без проводов):
          - ``_active_wires`` пуст/не dict → no-op (return 0);
          - сбой ``send_message`` (communication mock/None) → провод остаётся
            broken, ошибка логируется, перебор продолжается.

        Returns:
            Число успешно переигранных проводов.
        """
        wires = getattr(self, "_active_wires", None)
        if not isinstance(wires, dict) or not wires:
            return 0
        reissued = 0
        for wire_key, info in list(wires.items()):
            if not isinstance(info, dict):
                continue
            src = info.get("source_process", "")
            tgt = info.get("target_process", "")
            if process_name not in (src, tgt):
                continue
            role = "sender" if process_name == src else "receiver"
            shm_cfg = info.get("shm_config") or {}
            configure_cmd = {
                "type": "system",
                "command": "wire.configure",
                "sender": self.name,
                "data": {
                    "wire_key": wire_key,
                    "shm_name": shm_cfg.get("shm_name", wire_key),
                    "shm_owner": shm_cfg.get("owner_process", src),
                    "buffer_slots": shm_cfg.get("buffer_slots", DEFAULT_FRAME_RING_DEPTH),
                    "role": role,
                },
            }
            # Ревью Fable, находка 2: отправка шла НЕМЕДЛЕННО, сразу после барьера
            # 0.5с, которого реальный инстанс не пробегает — конверт попадал в окно
            # «message-loop крутится, команды не зарегистрированы» и выбрасывался.
            # Статус при этом ставился `active` по факту доставки-в-очередь, то есть
            # провод объявлялся живым по несостоявшемуся применению.
            outcome = {"ok": False}

            def _do(k=wire_key, i=info, r=role, cmd=configure_cmd, out=outcome):
                out["ok"] = self._send_wire_configure(process_name, k, i, r, cmd)

            deferred = self._run_when_child_ready(
                process_name,
                _do,
                label="wire-reissue",
                deadline_s=self._late_delivery_deadline() or 15.0,
            )
            # Счётчик считает ПЕРЕИГРАННЫЕ, а не запланированные. Отложенный провод
            # сюда не попадает: его исход на этот момент неизвестен, а «раздал» и
            # «применилось» — разные утверждения. Отложенный остаётся `broken` до
            # фактической отправки — статус честен в каждый момент времени.
            if not deferred and outcome["ok"]:
                reissued += 1
        return reissued

    def _send_wire_configure(
        self, process_name: str, wire_key: str, info: dict, role: str, configure_cmd: dict
    ) -> bool:
        """Отправить wire.configure и пометить провод активным по факту отправки."""
        try:
            self.send_message(process_name, configure_cmd)
            info["status"] = "active"
            self._log_info(f"wire re-issue: '{wire_key}' переигран в '{process_name}' (role={role})")
            return True
        except Exception as exc:  # noqa: BLE001 — провод остаётся broken, lifecycle не роняем
            self._log_error(f"wire re-issue '{wire_key}' в '{process_name}' не удался: {exc}")
            return False

    # -------------------------------------------------------------------------
    # Protected / cleanup / rollback / snapshot — общие хелперы topology
    # -------------------------------------------------------------------------

    def _get_protected_names(self) -> set[str]:
        """Вернуть множество имён процессов, которые нельзя перезапускать.

        Protected-процессы определяются по ключу ``"protected": True``
        в ``_process_configs``.  ProcessManager всегда защищает себя.
        """
        protected: set[str] = {self.name}
        for proc_name, cfg in self._process_configs.items():
            if isinstance(cfg, dict) and cfg.get("protected"):
                protected.add(proc_name)
        return protected

    def is_known_process(self, name: str) -> bool:
        """Существует ли процесс ``name`` в текущей топологии (сид гейта state).

        Источник правды — тот же, что у lifecycle: применённый конфиг
        (``_process_configs``) ИЛИ живой объект в реестре. Второе слагаемое не
        избыточно: ``process.create`` (AD-8, Router-endpoint) поднимает процесс
        динамически, без предварительной записи в ``_process_configs`` — гейт по
        одному лишь конфигу отклонял бы его законную телеметрию.

        Сам ProcessManager известен всегда: он публикует собственный узел
        ``processes.ProcessManager.*``, но в ``_process_configs`` себя не пишет.
        """
        if not name or name == self.name:
            return True
        if name in self._process_configs:
            return True
        registry = getattr(self, "_process_registry", None)
        getter = getattr(registry, "get_process_by_name", None) if registry is not None else None
        if not callable(getter):
            return True  # fail-open: без реестра гейт не судья
        try:
            return getter(name) is not None
        except Exception:  # noqa: BLE001 — сбой реестра не должен глушить запись
            return True

    def live_process_config(self, name: str) -> dict | None:
        """Живой (применённый) конфиг процесса из ``_process_configs`` или ``None``.

        B-2 (RS-3): сид ``protected_config_provider`` планировщика — источник
        «что реально работает» для сравнения с новым blueprint (расхождение
        конфига protected-процесса → предупреждение, а не тихий успех).
        """
        cfg = self._process_configs.get(name)
        return copy.deepcopy(cfg) if isinstance(cfg, dict) else None

    def _collect_protected_conflicts(self) -> list[str]:
        """Имена protected-процессов, чей конфиг в новом рецепте разошёлся с живым.

        Планировщик (``FullReplacePlanner``, инъекция прототипа) фиксирует
        расхождения в ``last_protected_conflicts`` при генерации команд. PM читает
        их через опциональный атрибут (framework не импортирует прототип). Пусто,
        если планировщик не подключён или расхождений нет.
        """
        planner = getattr(self, "_full_replace_planner", None)
        conflicts = getattr(planner, "last_protected_conflicts", None) if planner is not None else None
        return list(conflicts) if conflicts else []

    def _cleanup_process_resources(self, name: str) -> None:
        """Снять остановленный процесс с реестров и освободить его ресурсы.

        Три явных шага:
        1. ProcessRegistry — Process-объект + stop_event.
        2. ``SharedResourcesManager.unregister_process`` — SHM + запись PSR
           (очереди/события/метаданные) + конфиг ConfigStore. Единая точка
           снятия, симметрия к ``register_process`` (ADR-SRM-009) — раньше
           PSR чистился побочным эффектом release_process_memory.
        3. Хвосты монитора (heartbeat-таймер, счётчик рестартов, статусы) —
           иначе новый процесс с тем же именем наследует чужую историю.
           Сюда же (Ф2 Task 2.1) — supervision-хвосты PM: ``_instance_restarts``
           и ``_instance_started_at``. Без этого снятый switch'ем процесс вечно
           висел бы в ``supervision.status`` (снимок итерируется и по ним), а
           новый одноимённый рождался бы с чужим счётчиком замен — ровно тот
           ложный маркер, против которого задача и делалась.
           ``_incarnations`` НЕ чистится осознанно: это fence-плоскость, её
           монотонность защищает соседей от стейл-ссылок на снятое имя.

        Используется сидом ``_topology_cleanup`` и ``_rollback_to_snapshot``.
        Не бросает исключений.

        Args:
            name: имя уже остановленного процесса.
        """
        try:
            self._process_registry.remove_process(name)
        except Exception as exc:
            self._log_warning(f"cleanup_process_resources: ошибка удаления '{name}' из реестра: {exc}")

        if self.shared_resources is not None:
            try:
                self.shared_resources.unregister_process(name)
            except Exception as exc:
                self._log_warning(f"cleanup_process_resources: SRM unregister '{name}' не удался: {exc}")

        for tail in ("_instance_restarts", "_instance_started_at", "_orphaned_read_locks"):
            store = getattr(self, tail, None)
            if isinstance(store, dict):
                store.pop(name, None)

        monitor = getattr(self, "_process_monitor", None)
        forget_fn = getattr(monitor, "forget_process", None)
        if callable(forget_fn):
            try:
                forget_fn(name)
            except Exception as exc:
                self._log_warning(f"cleanup_process_resources: monitor.forget '{name}' не удался: {exc}")

        # LP-4/Ж-2 (RS-2): снять поддерево процесса из StateStore. Без этого
        # снятый switch'ем процесс висит в дереве как ``running/health ok`` с
        # растущим uptime (монитор перестал публиковать через forget, но старые
        # листья остаются) — наблюдаемость врёт, state ≠ ОС-реальность. Единая
        # точка очистки (симметрия register/unregister): реестр+SHM+монитор+state.
        self._delete_process_state(name)

        # Task 5.11: снятый с топологии процесс мог быть ПОДПИСЧИКОМ (GUI —
        # обычный процесс системы). Намерение пережившего его брокера заставляло
        # бы каждую новую инкарнацию форвардить записи в очередь мертвеца.
        # Это единственный сигнал о смерти подписчика, который у оркестратора
        # есть по факту, а не по догадке.
        broker = getattr(self, "_observability_broker", None)
        if broker is not None:
            broker.forget_subscriber(name)

    def _state_op(self, handler_name: str, payload: dict, ctx: str) -> bool:
        """Единый локальный путь мутации StateStore из PM (без IPC).

        Идёт напрямую через StateStoreManager ProcessManager (как
        ``ProcessMonitor._publish_state``). Идемпотентно и НЕ бросает: телеметрия/
        state-операции не критичны для lifecycle. Тихо no-op, если StateStore
        недоступен. Обёртки ниже (delete/identity/alert) — тонкие вызовы этого метода.

        Args:
            handler_name: имя метода StateStoreManager ("handle_state_set" / "..._delete").
            payload: содержимое ключа "data" IPC-конверта команды.
            ctx: метка вызова для debug-лога при сбое.
        """
        ssm = getattr(self, "_state_store_manager", None)
        if ssm is None:
            return False
        handler = getattr(ssm, handler_name, None)
        if handler is None:
            return False
        try:
            result = handler({"data": payload})
            return isinstance(result, dict) and result.get("status") == "ok"
        except Exception as exc:  # nosec B110 — state-операция не критична для lifecycle
            self._log_debug(f"_state_op[{ctx}] не удался: {exc}")
            return False

    def _delete_process_state(self, name: str) -> None:
        """Удалить поддерево ``processes.<name>`` из StateStore (RS-2/Ж-2/LP-4).

        Без этого снятый switch'ем процесс висит в дереве как ``running/health ok``
        (монитор перестал публиковать через forget, но старые листья остаются) —
        наблюдаемость врёт. Единая точка очистки: реестр+SHM+монитор+state.
        """
        self._state_op(
            "handle_state_delete",
            {"path": f"processes.{name}", "source": "ProcessManager"},
            f"delete_state:{name}",
        )

    def _mark_instance_started(self, name: str) -> None:
        """Отметка старта ИНСТАНСА процесса + шов «поднялась свежая инкарнация».

        Ф2 Task 2.1: вызывается на всех путях старта (boot, start_process,
        restart, автостарт, пересоздание топологией). Вместе с pid из ОС даёт
        ответ на вопрос «это тот же инстанс или новый?» даже когда incarnation не
        менялась (reuse-очередей).

        Task 5.11: **и по той же причине здесь висит переподписка на
        наблюдаемость.** Свежая инкарнация стартует с пустым набором форвардеров,
        то есть хвост подписчика на ней молча пропадает. Пять путей старта уже
        сходятся в этой точке — заводить шестое место «не забыть переподписать»
        значило бы построить ровно ту неполноту, которой болели оба потребителя
        (GUI-триггер ``recovered`` не покрывал ручной рестарт). Раздача адресная
        и fire-and-forget.

        **Правка после живого прогона 2026-07-29.** Здесь стояло утверждение, что
        команда «будет прочитана, когда инстанс раскрутит цикл сообщений — ждать
        нечего и некого». Живьём она читалась раньше, чем инстанс регистрировал
        команды, и молча терялась. Раздача ушла за readiness-гейт
        (:meth:`_replay_observability_when_ready`); сам шов остаётся единственной
        точкой всех путей старта.

        Защитный getattr — unit-тесты строят PM с no-op ``__init__``
        (та же философия, что ``_ensure_routing_state``).
        """
        started = getattr(self, "_instance_started_at", None)
        if started is None:
            started = {}
            self._instance_started_at = started
        started[name] = time.time()
        self._replay_observability_when_ready(name)

    # -------------------------------------------------------------------------
    # Readiness-гейт: «команда не раньше, чем инкарнация сможет её принять»
    #
    # Task 5.11 завела его для раздачи подписок, резидуал 5.11-R4 показал живьём
    # ту же гонку на routing.refresh / config.reload / telemetry.reconfigure.
    # Механизм здесь ОДИН на всех потребителей: копия на каждую команду — ровно
    # тот способ, которым дефект уже воскресал на соседней развилке.
    # -------------------------------------------------------------------------

    def _child_ready_event(self, name: str):
        """Event готовности ребёнка, либо ``None`` — сигнала нет.

        ``None`` означает «спросить не у кого» (mock-реестр, старый bundle,
        процесс не создавался), а НЕ «не готов»: потребители гейта в этом случае
        действуют немедленно — прежнее поведение хуже, чем с сигналом, но лучше,
        чем не действовать вовсе.

        Отказ реестра логируется ОДИН РАЗ на имя, а не на каждое чтение (ревью
        корзины 2.1). До корзины 2.1 реестр читался один раз на действие, и
        отдельной ручки не требовалось; теперь его перечитывает ожидающий воркер
        каждые 0.25с, и при недоступном реестре одно действие с дедлайном 30с дало
        бы ~120 одинаковых строк — а очередь адресата умножила бы это на число
        досылок. Диагностика, глушащая собственный журнал, — тот же класс, что
        инцидент 645 МБ, ради которого затевалась фаза. Флага «уже писали» хватает:
        удачное чтение его снимает, поэтому мигающий реестр снова будет слышен.
        """
        get_ready_event = getattr(self._process_registry, "get_ready_event", None)
        if not callable(get_ready_event):
            return None
        muted = getattr(self, "_ready_event_read_failed", None)
        if muted is None:
            muted = set()
            self._ready_event_read_failed = muted
        try:
            event = get_ready_event(name)
        except Exception as exc:  # noqa: BLE001 — отсутствие сигнала не повод падать
            if name not in muted:
                muted.add(name)
                self._log_error(f"[ready-gate] ready_event '{name}' не прочитан: {exc} (дальше молча)")
            return None
        muted.discard(name)
        return event

    @property
    def _child_action_pipelines(self) -> dict:
        """Ленивый реестр очередей досылки на адресата (та же философия, что
        ``_broadcast_generations``: unit-тесты строят PM с no-op ``__init__``).

        ``имя ребёнка → deque отложенных действий``. Один ключ — одна очередь,
        один воркер, порядок FIFO. Так досылки ОДНОМУ адресату упорядочены между
        собой ПО ПОСТРОЕНИЮ, а не двумя daemon-потоками с гонкой (B-5-1)."""
        pipes = self.__dict__.get("_child_action_pipelines_map")
        if pipes is None:
            pipes = {}
            self.__dict__["_child_action_pipelines_map"] = pipes
        return pipes

    @property
    def _child_action_running(self) -> set:
        """Имена, у которых прямо сейчас крутится воркер-дренаж очереди."""
        running = self.__dict__.get("_child_action_running_set")
        if running is None:
            running = set()
            self.__dict__["_child_action_running_set"] = running
        return running

    @property
    def _child_action_lock(self) -> threading.Lock:
        lock = self.__dict__.get("_child_action_lock_obj")
        if lock is None:
            lock = threading.Lock()
            self.__dict__["_child_action_lock_obj"] = lock
        return lock

    def _run_when_child_ready(
        self,
        name: str,
        action,
        *,
        label: str,
        deadline_s: float,
        still_relevant=None,
    ) -> bool:
        """Выполнить действие над ребёнком тогда, когда он умеет его принять.

        Готов, сигнала нет И очередь этого адресата пуста → действие прямо здесь,
        синхронно (порядок тривиален — впереди никого). Иначе действие встаёт в
        FIFO-очередь ЭТОГО ребёнка, а единственный воркер-дренаж выполняет её по
        порядку после готовности. Ждать синхронно нельзя: гейт зовут из
        ``message_processor``, а событие живёт ВНЕ message-loop (``mp.Event``) —
        тот же аргумент, которым обоснованы барьеры Ф3.2.

        **Почему очередь, а не поток-на-действие (B-5-1 сквозного ревью Ф5).**
        Раньше каждое не-готовое действие поднимало свой daemon-поток, и два
        действия одному ребёнку (``subscribe`` + ``unsubscribe`` разных команд,
        или switch-конверты) доживали до готовности в НЕЗАВИСИМЫХ потоках без
        всякого упорядочивания: репро ревьюера дал 17/30 прогонов с инверсией —
        ``unsubscribe`` доставлялся ПЕРВЫМ, и на ребёнке оставался форвардер-сирота,
        вечно пушащий записи мёртвому адресу. Очередь на адресата держит порядок
        для ЛЮБОЙ пары команд, включая будущие — это не частный случай «пара
        sub/unsub», а свойство места (урок ``feedback_defect_fixed_on_one_path_only``).

        Args:
            still_relevant: опциональная проверка «действие ещё имеет смысл».
                Зовётся перед постановкой и во время ожидания/дренажа. ``False`` →
                действие снимается (но НЕ роняет очередь — воркер идёт к
                следующему). Нужна там, где событие может стать НЕДОСТИЖИМЫМ: switch
                пересоздаёт ребёнка вместе с его ``ready_event``, и ожидание
                остаётся на мёртвом объекте — иначе дотянуло бы дедлайн и доставило
                конверт ПОЗЖЕ свежего (ревью Fable, находка 1).

        Returns:
            ``True`` — действие поставлено в очередь до готовности; ``False`` —
            выполнено сразу (или снято как неактуальное).
        """
        if still_relevant is not None and not still_relevant():
            return False
        event = self._child_ready_event(name)
        start_worker = False
        with self._child_action_lock:
            # «Впереди никого» = воркер этого адресата НЕ крутится. Пока он крутится,
            # синхронный обгон реинтродуцировал бы гонку (действие уехало бы мимо
            # очереди), поэтому busy → строго в очередь, даже если событие уже взведено.
            busy = name in self._child_action_running
            deliver_now = not busy and (event is None or event.is_set())
            if not deliver_now:
                self._child_action_pipelines.setdefault(name, deque()).append(
                    (action, label, event, deadline_s, still_relevant)
                )
                if name not in self._child_action_running:
                    self._child_action_running.add(name)
                    start_worker = True
        if deliver_now:
            action()
            return False
        if start_worker:
            threading.Thread(
                target=self._drain_child_actions,
                args=(name,),
                name=f"ready-gate-{name}",
                daemon=True,
            ).start()
        return True

    def _drain_child_actions(self, name: str) -> None:
        """Единственный воркер адресата: выполнять его отложенные действия по порядку.

        FIFO по построению: один поток на ключ (гарантирует множество
        ``_child_action_running`` под локом), поэтому порядок доставки = порядок
        постановки. Действие обрабатывается ВНЕ лока (ожидание готовности может
        блокировать), а опустошение очереди и снятие флага — под локом, чтобы
        параллельная постановка либо попала в живую очередь, либо честно завела
        новый воркер (без потерянного пробуждения).
        """
        while True:
            with self._child_action_lock:
                queue = self._child_action_pipelines.get(name)
                if not queue:
                    self._child_action_running.discard(name)
                    self._child_action_pipelines.pop(name, None)
                    return
                action, label, event, deadline_s, still_relevant = queue.popleft()
            self._run_child_action_after_ready(name, action, label, event, deadline_s, still_relevant)

    #: Шаг опроса ожидания готовности. Ждём НЕ одним ``event.wait(deadline)``, а
    #: срезами: между срезами проверяется актуальность. Без этого поток, чьё
    #: событие умерло вместе с прежней инкарнацией, висит весь дедлайн и в конце
    #: доставляет прошлое в настоящее.
    _READY_GATE_POLL_S = 0.25

    def _run_child_action_after_ready(
        self,
        name: str,
        action,
        label: str,
        event,
        deadline_s: float,
        still_relevant=None,
    ) -> None:
        """Дождаться готовности инкарнации и выполнить действие (daemon-поток).

        По истечении дедлайна действуем ВСЁ РАВНО и громко: «процесс не
        объявился» — не повод молча пропустить команду, но и не повод сделать
        вид, что всё прошло штатно.

        Действие, потерявшее актуальность (``still_relevant`` → ``False``),
        снимается — но НЕ молча: снятая команда и потерянная команда снаружи
        выглядят одинаково, а различать их приходится именно в разборе.
        """
        try:
            deadline = time.monotonic() + deadline_s
            # Сигнала готовности нет — ждать нечего и некого: та же семантика, что
            # у синхронной ветки :meth:`_run_when_child_ready`. В очередь такое
            # действие попадает не затем, чтобы чего-то ждать, а затем, чтобы не
            # обогнать уже стоящие в ней (B-5-1) — путь, которого до очереди не
            # существовало. Без этой ветки ``event.wait`` на ``None`` падал в
            # ``except`` ниже, и действие ТЕРЯЛОСЬ, оставив одну строку в логе:
            # шов, созданный самой очередью. Достижим на switch — ребёнок
            # пересоздан, и его запись готовности сменилась между двумя досылками.
            ready = event is None
            while not ready:
                if still_relevant is not None and not still_relevant():
                    self._log_info(
                        f"[ready-gate:{label}] '{name}': досылка снята — конверт устарел "
                        "(рассылка того же типа ушла позже)"
                    )
                    return
                # Инкарнация могла смениться, пока мы ждали: switch/рестарт
                # пересоздаёт ребёнка ВМЕСТЕ с его ready_event, и объект, который
                # держит этот поток, после того уже никто не взведёт. Конверт при
                # этом остаётся АКТУАЛЬНЫМ (поколение не менялось — свежей рассылки
                # не было), поэтому проверка выше его не снимает, и голова очереди
                # висела бы весь дедлайн: за ней стоят действия того же адресата.
                # Ревью корзины 2 (Ф-7): ADR-PMM-024 утверждал, что такого не
                # бывает, — утверждение было ложным, а не реализация неполной.
                # Перечитываем реестр КАЖДЫЙ срез: ждём того, кто может объявиться,
                # а не того, кого уже нет. `None` (ребёнка сняли с топологии) не
                # подменяет событие — там семантика «действуем вслепую по дедлайну»,
                # и обрывать её тихо нельзя.
                current = self._child_ready_event(name)
                if current is not None and current is not event:
                    self._log_info(
                        f"[ready-gate:{label}] '{name}': ждём сигнал НОВОЙ инкарнации "
                        "(прежний объект пересоздан вместе с ребёнком)"
                    )
                    event = current
                    if event.is_set():
                        ready = True
                        break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if event.wait(min(self._READY_GATE_POLL_S, remaining)):
                    ready = True
                    break
            # Перепроверка ПОСЛЕ ожидания обязательна: конверт мог устареть ровно
            # в тот момент, когда инкарнация объявилась (свежая рассылка той же
            # команды приходит именно тогда). Без неё поток, дождавшийся события,
            # доставлял прошлое — поймано собственным тестом поколений.
            if still_relevant is not None and not still_relevant():
                self._log_info(f"[ready-gate:{label}] '{name}': досылка снята (рассылка того же типа ушла позже)")
                return
            if not ready:
                self._log_warning(
                    f"[ready-gate:{label}] '{name}' не объявил готовность за {deadline_s}s — "
                    "действую вслепую (команда может не застать обработчик)"
                )
            action()
        except Exception as exc:  # noqa: BLE001 — поток обслуживания не роняет систему
            self._log_error(f"[ready-gate:{label}] отложенное действие для '{name}' упало: {exc}")

    def _replay_observability_when_ready(self, name: str) -> None:
        """Раздать намерения свежей инкарнации — но не раньше, чем она сможет их принять.

        **Живой прогон 2026-07-29 (switch + ручной рестарт) — дефект, которого не
        видел ни один из 6000+ зелёных тестов.** Раздача со шва приезжала ребёнку,
        у которого message-loop уже крутится (шаг 7 ``initialize``), а команды ещё
        не зарегистрированы (они регистрируются в ``run()``). Ребёнок писал
        ``No handler for key 'observability.tail.subscribe'`` и ронял команду —
        хвост подписчика пропадал НАВСЕГДА и молча: раздача fire-and-forget, ответа
        никто не ждёт, повтора нет. В тестах дефект невидим по построению — у
        фейкового ребёнка хендлер есть всегда.

        Прежний докстринг шва утверждал обратное («будет прочитана, когда тот
        раскрутит цикл сообщений — ждать здесь нечего и некого»). Сообщение
        действительно читается — просто раньше, чем появляется тот, кто его поймёт.

        Ждать синхронно нельзя: шов зовут из message_processor. Ожидание живёт в
        общем примитиве :meth:`_run_when_child_ready` — том же, которым резидуал
        5.11-R4 развёл рассылки switch'а. Своей копии ожидания здесь больше нет.
        """
        broker = getattr(self, "_observability_broker", None)
        # 4.4: has_intents, а не subscriber_names — реестр из одних точечных
        # намерений тоже обязан доиграться свежей инкарнации.
        if broker is None or not broker.has_intents():
            # Намерений нет — ни потока, ни раздачи: платить за них на КАЖДОМ
            # старте процесса не за что.
            return
        timeout = self.get_config("observability_replay_ready_timeout_s")
        self._run_when_child_ready(
            name,
            lambda: self._replay_observability_subscriptions("instance.started", target=name),
            label="observability",
            deadline_s=30.0 if timeout is None else float(timeout),
        )

    def _publish_process_identity(self, name: str) -> None:
        """Опубликовать ОС-идентичность процесса в StateStore: pid + актуальный config.

        RS-2 (честный state): у КАЖДОГО живого процесса в дереве — реальный ``pid``
        (сопоставление state↔ОС) и ``config`` из НОВОГО рецепта. Публикуется после
        успешного ``start`` (switch, boot, restart).
        """
        proc = self._process_registry.get_process_by_name(name)
        pid = proc.pid if proc is not None else None
        config = self._process_configs.get(name)
        self._state_op(
            "handle_state_set",
            {"path": f"processes.{name}.pid", "value": pid, "source": "ProcessManager"},
            f"identity_pid:{name}",
        )
        if config is not None:
            self._state_op(
                "handle_state_set",
                {"path": f"processes.{name}.config", "value": copy.deepcopy(config), "source": "ProcessManager"},
                f"identity_config:{name}",
            )

    def _publish_unstoppable_alert(self, names: list[str]) -> None:
        """Опубликовать alert о неостановимых процессах в StateStore (B-3, RS-3).

        Процесс, переживший полную эскалацию (graceful→terminate→kill), исключается
        из cleanup/пересоздания (защита от дублей), НО не молча. Громкость для оператора
        даёт ``_log_error`` (→ logger_manager → store-tap → Наблюдаемость); этот
        state-ключ ``system.switch.unstoppable`` — queryable-поверхность для backend_ctl
        и retry-триггер (имя остаётся в реестре → следующий switch повторит остановку).
        Пустой список → снять alert (очистка после успешного switch).
        """
        self._last_unstoppable = sorted(names)
        self._state_op(
            "handle_state_set",
            {"path": "system.switch.unstoppable", "value": sorted(names), "source": "ProcessManager"},
            f"unstoppable_alert:{names}",
        )

    def _collect_partial_new(
        self,
        applied_results: list[dict] | None,
        desired_blueprint: dict | None,
        snapshot_names: set[str],
    ) -> set[str]:
        """Имена частично-созданных НОВЫХ процессов при провале apply.

        Стратегия:
        1. Из ``applied_results`` (если есть) — точный список имён, для
           которых успешно прошли provision/create/start.
        2. Fallback (``None`` — состояние исполнения неизвестно) — «новые
           non-protected» из desired blueprint, пересечённые с тем, что уже
           попало в ``_process_configs`` / registry.

        Args:
            applied_results: ``result["results"]`` из TopologyManager.apply
                (None при exception вне manager.apply).
            desired_blueprint: blueprint, переданный в apply_topology.
            snapshot_names: имена процессов, которые были ДО apply.
        """
        new_names: set[str] = set()
        protected = self._get_protected_names()

        if applied_results:
            # Точный путь: только то, что реально исполнялось
            for r in applied_results:
                cmd = r.get("cmd", "")
                name = r.get("process_name", "")
                if not name:
                    continue
                if cmd in ("process.provision", "process.create", "process.start"):
                    if name not in snapshot_names and name not in protected:
                        new_names.add(name)
        elif desired_blueprint:
            # Fallback: вычислить «новые» из desired blueprint
            try:
                from multiprocess_framework.modules.process_manager_module.topology.blueprint import (
                    SystemBlueprint,
                )
                from multiprocess_framework.modules.data_schema_module import process

                topology = SystemBlueprint.model_validate(desired_blueprint or {})
                for cfg in topology.build_configs():
                    name, _ = process(cfg)
                    if name not in snapshot_names and name not in protected:
                        # Только если уже появился в _process_configs или registry
                        if name in self._process_configs or self._process_registry.get_process_by_name(name):
                            new_names.add(name)
            except Exception as exc:
                self._log_error(f"rollback: fallback-парсинг blueprint не удался: {exc}")

        return new_names

    def _rollback_to_snapshot(
        self,
        snapshot: dict[str, dict],
        applied_results: list[dict] | None,
        desired_blueprint: dict | None,
    ) -> None:
        """Откатить провал apply к snapshot-топологии ТЕМ ЖЕ 5-фазным порядком
        side-effect'ов, что и прямое применение: stop_all → cleanup →
        provision (все) → create (все) → start (все).

        Замена прежней паре ``_teardown_partial`` + ``_restore_from_snapshot``,
        у которой было два дефекта:
        1. Восстановление НЕ проверяло, живы ли процессы. При провале ДО
           stop-фазы (например BlueprintInvalid в валидации планировщика)
           поверх работающих процессов стартовали вторые копии, а
           ``remove_process`` выбрасывал stop_event живого оригинала —
           дубли + неуправляемые зомби до конца сессии.
        2. Восстановление шло register→create→start ПО ОДНОМУ процессу:
           routing_map первых восстановленных не содержал очередей
           последующих — старая топология возвращалась полусвязанной.

        Каждая фаза best-effort (rollback не прерывается), НО имя, чью
        остановку не удалось ПОДТВЕРДИТЬ (Task 1.1: результат stop_many —
        факт смерти), исключается из cleanup/пересоздания: дубль хуже
        отсутствия, а Process/stop_event/конфиг остаются в реестрах —
        следующий switch повторит попытку остановки.

        Args:
            snapshot: ``{name: proc_config}`` non-protected процессов до apply.
            applied_results: результаты исполненных команд (None — неизвестно).
            desired_blueprint: целевой blueprint провалившегося apply.
        """
        snapshot_names = set(snapshot.keys())
        partial_new = self._collect_partial_new(applied_results, desired_blueprint, snapshot_names)
        to_stop = sorted(snapshot_names | partial_new)
        self._log_info(
            f"rollback: восстановление {sorted(snapshot_names)} "
            f"(снос частично-созданных: {sorted(partial_new) or 'нет'})"
        )

        # --- Фаза A: bulk-остановка всего, что могло остаться живым ---
        # Семантика ensure stopped (Task 1.1): «нет в реестре / не жив» — успех.
        stop_results: dict[str, bool] = {}
        if to_stop:
            timeout = float(self.get_config("stop_process_timeout") or 5.0)
            try:
                stop_results = self._process_registry.stop_many(list(to_stop), timeout)
            except Exception as exc:
                self._log_error(f"rollback: stop_many не удался: {exc}")
        unstoppable = {n for n in to_stop if not stop_results.get(n, False)}
        # Системный стоп (ревью 1.9b р.1 п.1, ADR-PMM-039 D4): прерванный ``stop_abort`` стоп — не «зависший».
        # Один предикат с ``stop_abort``; имена не сносим и не пересоздаём — их гасит корень.
        pm_stopping = self._pm_stopping()
        if unstoppable and pm_stopping:
            self._log_warning(
                f"rollback: системный стоп — остановка {sorted(unstoppable)} прервана, "
                f"пересоздание пропущено (остановку ведёт корень)"
            )
        elif unstoppable:
            self._log_error(
                f"rollback: остановка НЕ подтверждена для {sorted(unstoppable)} — "
                f"имена исключены из пересоздания (защита от дублей), retry на следующем switch"
            )
            # B-3 (RS-3): alert в state/hub — GUI видит зависшие имена, retry на след. switch.
            self._publish_unstoppable_alert(sorted(unstoppable))

        # --- Фаза B: cleanup (реестр + SHM + PSR + конфиг) ---
        for name in to_stop:
            if name in unstoppable:
                continue
            try:
                self._topology_cleanup(name)
            except Exception as exc:
                self._log_error(f"rollback: cleanup '{name}' не удался: {exc}")

        # --- Фазы C/D/E: provision → create → start (двухфазно, как boot) ---
        restore = {} if pm_stopping else {n: cfg for n, cfg in snapshot.items() if n not in unstoppable}
        for name, cfg in restore.items():
            try:
                self._topology_provision(name, cfg)
            except Exception as exc:
                self._log_error(f"rollback: provision '{name}' не удался: {exc}")

        created: list[str] = []
        for name, cfg in restore.items():
            try:
                if self._topology_create(name, cfg):
                    created.append(name)
                else:
                    self._log_error(f"rollback: create '{name}' не удался")
            except Exception as exc:
                self._log_error(f"rollback: create '{name}' не удался: {exc}")

        started: list[str] = []
        for name in created:
            try:
                if self._topology_start(name):
                    started.append(name)
                    self._log_info(f"rollback: процесс '{name}' восстановлен")
                else:
                    self._log_error(f"rollback: start '{name}' не удался")
            except Exception as exc:
                self._log_error(f"rollback: start '{name}' не удался: {exc}")

        # C-64: пересозданные откатом инстансы не имеют wire-middleware (провода
        # помечены broken до apply) — переиграть wire.configure, как в success-
        # ветке apply_topology. Отправка откладывается до готовности ребёнка
        # (_run_when_child_ready), ожидания здесь нет; откат best-effort.
        if self._wire_reissue_enabled():
            for name in started:
                try:
                    self._reissue_wires_for(name)
                except Exception as exc:
                    self._log_error(f"rollback: wire re-issue '{name}' не удался: {exc}")

    def _resume_monitor(self, was_running: bool) -> None:
        """Безопасно возобновить ProcessMonitor если он был запущен."""
        if was_running:
            try:
                self._process_monitor.start()
            except Exception as exc:
                self._log_warning(f"apply_topology: ошибка возобновления ProcessMonitor: {exc}")

    # -------------------------------------------------------------------------
    # ROUTING-EPOCH (Ф3.1) — гибрид данные-refresh (switch) + стабильные очереди
    # -------------------------------------------------------------------------

    def _ensure_routing_state(self) -> None:
        """Ленивая инициализация routing-состояния (Ф3.1).

        Продовый ``__init__`` всегда ставит ``_routing_lock``/``_routing_epoch``/
        ``_incarnations``. Но unit-тесты строят PM, патча ``__init__`` в no-op
        (см. conftest.make_pm) — тогда атрибутов нет. Этот guard делает routing-
        методы безопасными в таких PM (та же философия, что communication/mock=None).
        """
        if not hasattr(self, "_routing_lock"):
            self._routing_lock = threading.Lock()
            self._routing_epoch = getattr(self, "_routing_epoch", 0)
            self._incarnations = getattr(self, "_incarnations", {})

    def _routing_meta_snapshot(self) -> dict[str, Any]:
        """Снимок {epoch, incarnations} для bundle нового ребёнка (Ф3.1).

        Вызывается ProcessRegistry на спавне — новый ребёнок рождается с
        актуальными epoch/incarnation'ами соседей.
        """
        self._ensure_routing_state()
        with self._routing_lock:
            return {"epoch": self._routing_epoch, "incarnations": dict(self._incarnations)}

    def _mirror_routing_to_psr(self, name: str, *, epoch: int | None = None, incarnation: int | None = None) -> None:
        """Best-effort зеркалирование epoch/incarnation в metadata PM-PSR.

        Диагностика/консистентность: PM хранит истину в ``_incarnations``/
        ``_routing_epoch``, но дублирует её в свою PSR-запись. Всё за guard'ами —
        в unit-тестах shared_resources/get_process_data бывают mock/None.
        """
        sr = getattr(self, "shared_resources", None)
        if sr is None:
            return
        try:
            pd = sr.get_process_data(name)
            meta = getattr(pd, "metadata", None) if pd is not None else None
            if not isinstance(meta, dict):
                return
            if epoch is not None:
                meta["routing_epoch"] = epoch
            if incarnation is not None:
                meta["routing_incarnation"] = incarnation
        except Exception:  # noqa: BLE001 — зеркало не критично
            pass

    def _bump_routing_epoch(self) -> int:
        """Инкремент epoch рассылок под локом (+ зеркало в PM-PSR)."""
        self._ensure_routing_state()
        with self._routing_lock:
            self._routing_epoch += 1
            epoch = self._routing_epoch
        self._mirror_routing_to_psr(self.name, epoch=epoch)
        return epoch

    def _bump_incarnation(self, name: str) -> int:
        """Инкремент incarnation процесса под локом (+ зеркало в PM-PSR).

        Каждое пере-провижинивание/пересоздание очередей процесса поднимает его
        incarnation: выжившие соседи по расхождению incarnation сбрасывают
        стейл-ссылку на его очереди.
        """
        self._ensure_routing_state()
        with self._routing_lock:
            self._incarnations[name] = self._incarnations.get(name, 0) + 1
            inc = self._incarnations[name]
        self._mirror_routing_to_psr(name, incarnation=inc)
        return inc

    def _routing_refresh_enabled(self) -> bool:
        """Гейт рассылки refresh: конфиг routing_refresh_enabled (дефолт True) +
        env FW_ROUTING_REFRESH != "0" (аварийный откат к поведению main)."""
        cfg = self.get_config("routing_refresh_enabled") if hasattr(self, "get_config") else None
        if cfg is False:
            return False
        if not is_enabled("FW_ROUTING_REFRESH"):
            return False
        return True

    def _broadcast_routing_refresh(self, reason: str) -> bool:
        """Разослать routing.refresh всем детям (декларативная сверка снимка, Ф3.1).

        Payload — ПОЛНЫЙ снимок (не дельта): имена из PSR + их incarnation +
        текущий epoch. Идемпотентно у ребёнка (guard epoch<=last_seen);
        потерянная рассылка самовосстанавливается следующей. Отправка — существующим
        путём ``communication.broadcast(exclude_self=True)`` (system-очереди детей).

        Все обращения за guard'ами: в unit-тестах communication/shared_resources
        бывают mock/None → тихий no-op (поведение switch-тестов не меняется).
        """
        if not self._routing_refresh_enabled():
            return False
        comm = getattr(self, "communication", None)
        sr = getattr(self, "shared_resources", None)
        if comm is None or sr is None:
            return False
        try:
            names = list(sr.get_process_names())
        except Exception:  # noqa: BLE001
            return False
        self._ensure_routing_state()
        with self._routing_lock:
            epoch = self._routing_epoch
            processes = {n: {"incarnation": self._incarnations.get(n, 0)} for n in names}
        data = {
            "epoch": epoch,
            "hub": self.name,
            "reason": reason,
            "processes": processes,
            "ts": time.time(),
        }
        try:
            # Общий примитив рассылки (тот же путь comm.broadcast использует fan-out
            # телеметрии, PC 3.3) — не дублируем сборку конверта.
            self._broadcast_command("routing.refresh", data)
            self._log_info(f"routing.refresh разослан (reason={reason}, epoch={epoch}, процессов={len(processes)})")
            return True
        except Exception as exc:  # noqa: BLE001 — рассылка не должна ронять lifecycle
            self._log_error(f"_broadcast_routing_refresh({reason}) упал: {exc}")
            return False

    @property
    def _telemetry_delta_log(self) -> list:
        """Журнал runtime publish-правок телеметрии В ПОРЯДКЕ ЗАПИСИ (Task 3.4).

        Одна запись — один операторский конверт: ``{"target": имя|None, "publish": ..., "mode": ...}``.
        ``target=None`` — фан-аутная правка (её получают ВСЕ дети), имя — адресная (только он).
        Номер записи не хранится отдельно: порядок списка И ЕСТЬ порядок записи, и рассинхрону
        с отдельным счётчиком взяться неоткуда.

        Ленивый — по той же причине, что ``_broadcast_generations``: unit-тесты строят PM с
        no-op ``__init__``.
        """
        log = self.__dict__.get("_telemetry_delta_log_list")
        if log is None:
            log = []
            self.__dict__["_telemetry_delta_log_list"] = log
        return log

    @property
    def _telemetry_runtime_delta(self) -> dict | None:
        """Последняя ФАН-АУТНАЯ запись журнала (совместимость с Task 3.2).

        Поле осталось точкой, через которую механизм видят снаружи (и тесты 3.2, и
        диагностика), но истина теперь в журнале: свойство — вид поверх него, а не
        второе хранилище. Присваивание пишет в тот же журнал.
        """
        for record in reversed(self._telemetry_delta_log):
            if record["target"] is None:
                return {"publish": record["publish"], "mode": record["mode"]}
        return None

    @_telemetry_runtime_delta.setter
    def _telemetry_runtime_delta(self, delta: dict | None) -> None:
        log = self._telemetry_delta_log
        log.clear()
        if delta is not None:
            log.append({"target": None, "publish": delta["publish"], "mode": delta.get("mode", "replace")})

    @staticmethod
    def _telemetry_record_wipes(record: dict) -> bool:
        """Стирает ли запись всё, что было у её получателя ДО неё.

        Две формы, обе по контракту приёмника (``ProcessHeartbeat.reconfigure_telemetry``):
        ``mode="replace"`` пересобирает gate из секции целиком, а ``publish=None`` гасит gate
        НЕЗАВИСИМО от режима. После такой записи предыстория получателя недостижима — значит
        её можно и нужно выбросить из журнала.
        """
        return record["publish"] is None or record["mode"] == "replace"

    def _record_telemetry_delta(self, target: str | None, publish, mode: str) -> None:
        """Дописать правку в журнал, свернув то, что она делает недостижимым.

        **Чего эта свёртка НЕ даёт — названо после воспроизведения (K-17, ревью фазы 3).**
        Прежняя редакция докстринга называла её «условием ограниченности журнала». Это
        неверно: она сворачивает только СМЕЖНЫЕ В ЖУРНАЛЕ записи одного получателя, а
        чередование «адресно ↔ фан-аутом» смежным не бывает никогда. Замер: 400 конвертов
        чередованием дают 400 записей (200 подряд фан-аутных — одну), и на живом стенде
        20 операторских правок обернулись 20 конвертами и 20 полными пересборками
        наблюдаемости у пересозданного ребёнка. Журнал в памяти по-прежнему растёт с
        историей оператора — ограничена ЦЕНА, и ограничена она не здесь, а в
        :meth:`_telemetry_delta_for`, где срез получателя сворачивается до ≤ 2 конвертов.
        Здешняя свёртка осталась ровно тем, чем и была: дешёвым отсечением недостижимого
        на входе.

        Обе её ветки следуют из семантики приёмника, а не из удобства:

        1. **Стирающая запись убивает предысторию СВОИХ получателей.** Фан-аутная приходит
           всем → журнал очищается целиком; адресная — только этому ребёнку → выбрасываются
           прежние записи с тем же ``target`` (фан-аутные между ними трогать нельзя: их ждут
           остальные дети).
        2. **Смежные merge-записи одного получателя складываются** (``deep_merge``): дельта
           поверх дельты эквивалентна дельте от их слияния, но ТОЛЬКО пока между ними никто
           не вклинился. Складывать «по уровням», через голову чужой записи, нельзя —
           именно это и было дефектом первой редакции задачи.

        Оператор, крутящий одну ручку подряд (типовой ``telemetry_set`` в merge), даёт одну
        запись; пара «фан-аут ↔ адресно» вперемешку — по записи на конверт, что и требуется.
        """
        log = self._telemetry_delta_log
        record = {"target": target, "publish": publish, "mode": mode}

        if self._telemetry_record_wipes(record):
            if target is None:
                log.clear()
            else:
                log[:] = [item for item in log if item["target"] != target]
        elif log and log[-1]["target"] == target and log[-1]["mode"] == "merge" and mode == "merge":
            # Условие ассоциативности — то же, что у свёртки среза, и по той же причине
            # (K-17): сложить две дельты можно, лишь пока результат не зависит от базы
            # ребёнка. Здесь оно поначалу отсутствовало, и `{"metrics": None}` + `{"metrics":
            # {...}}` складывались молча — воспроизведено перебором, не вычитано.
            if (
                isinstance(log[-1]["publish"], dict)
                and isinstance(publish, dict)
                and self._telemetry_merge_is_associative(log[-1]["publish"], publish)
            ):
                from ...data_schema_module import deep_merge

                log[-1] = {"target": target, "publish": deep_merge(log[-1]["publish"], publish), "mode": "merge"}
                return
        log.append(record)

    @staticmethod
    def _telemetry_merge_is_associative(earlier: dict, later: dict) -> bool:
        """Можно ли сложить две merge-дельты, не зная базы получателя.

        ``deep_merge`` ассоциативен НЕ везде. Единственный расходящийся класс (найден
        перебором 20 000 троек, 239 расхождений): по общему пути ранняя дельта кладёт
        не-словарь, а поздняя — словарь. Тогда «два конверта» дают чистый словарь
        поздней, а «свёрнутый» — её же, слитую с поддеревом базы, и база у ребёнка, а
        не у PM. Условие проверяется по двум дельтам и от базы не зависит — поэтому
        сложить их можно, ничего о ребёнке не зная.

        Консервативно намеренно: отсеивается класс целиком, а не только те его случаи,
        где база действительно несёт словарь (проверить это PM нечем). Цена отказа —
        лишний конверт, цена ошибки — неверный gate.
        """
        for key, later_value in later.items():
            if key not in earlier:
                continue
            earlier_value = earlier[key]
            if isinstance(later_value, dict):
                if not isinstance(earlier_value, dict):
                    return False
                if not ProcessManagerProcess._telemetry_merge_is_associative(earlier_value, later_value):
                    return False
        return True

    @staticmethod
    def _fold_telemetry_slice(records: list[dict]) -> list[dict]:
        """Свернуть срез ОДНОГО получателя до минимума конвертов (K-17).

        Внутри среза все записи адресованы одному ребёнку и применяются им подряд —
        значит здесь законно то, что в общем журнале незаконно (там между двумя записями
        одного получателя стоят записи ЧУЖИХ, и складывать через их голову нельзя: ровно
        это было дефектом первой редакции задачи 3.4).

        Две свёртки, обе — тождества контракта приёмника
        (:meth:`ProcessHeartbeat.reconfigure_telemetry`), а не приближения:

        1. **Стирающая запись обнуляет предысторию среза.** ``mode="replace"`` пересобирает
           gate из секции целиком, ``publish=None`` гасит его независимо от режима — что бы
           ни применялось до, результат тот же. Значит всё до неё выбрасывается.
        2. **Смежные merge складываются** — но НЕ всегда, и это измерено, а не предположено.
           Тождество ``merge(merge(base, A), B) == merge(base, deep_merge(A, B))`` требует
           ассоциативности ``deep_merge``, а она **не общая**: 20 000 случайных троек дали
           239 расхождений. Расходится ровно один класс — ранняя дельта кладёт по пути
           НЕ-словарь (скаляр/``None``), поздняя кладёт по тому же пути словарь: слева
           словарь поздней затирает скаляр ранней целиком, справа он же сливается с
           поддеревом ``base``, которого PM не видит. Именно на это указывал довод
           ADR-PMM-028, отвергавший «слить срез в один конверт».
           Условие безопасности проверяется по A и B БЕЗ знания ``base``
           (:meth:`_telemetry_merge_is_associative`) и на 36 285 безопасных тройках дало
           **0 расхождений**; среди отсеянных расхождение наступает у 528 из 3 763 —
           страж консервативен, но не холост. Не прошло условие — записи не складываются,
           уезжают двумя конвертами, и корректность не зависит от свёртки вовсе.

        Отсюда — ПОТОЛОК: срез любого ребёнка сворачивается не более чем в **две** записи
        (одна стирающая + один накопленный merge). Это и есть настоящая граница цены
        доигрывания; в самом журнале её нет и быть не может (см. :meth:`_record_telemetry_delta`).

        ``target`` у свёрнутой записи сохраняется от первой из сложенных и смысла не несёт:
        срез уже принадлежит одному получателю, а до провода доезжают только ``publish`` и
        ``mode`` (:meth:`_telemetry_replay_payload`).
        """
        folded: list[dict] = []
        for record in records:
            if ProcessManagerProcess._telemetry_record_wipes(record):
                folded = [record]
                continue
            previous = folded[-1] if folded else None
            if (
                previous is not None
                and previous["mode"] == "merge"
                and record["mode"] == "merge"
                and isinstance(previous["publish"], dict)
                and isinstance(record["publish"], dict)
                and ProcessManagerProcess._telemetry_merge_is_associative(previous["publish"], record["publish"])
            ):
                from ...data_schema_module import deep_merge

                folded[-1] = {
                    "target": previous["target"],
                    "publish": deep_merge(previous["publish"], record["publish"]),
                    "mode": "merge",
                }
                continue
            folded.append(record)
        return folded

    def _telemetry_delta_for(self, name: str) -> list[dict]:
        """Конверты, которые надо доиграть `name`, В ПОРЯДКЕ ЗАПИСИ (фан-аутные + его личные).

        Это и есть та последовательность конвертов, которую получил бы ребёнок, доживи он
        до сегодняшнего дня, — поэтому пересозданный, применив её поверх своего boot-конфига,
        приходит туда же, где выживший сосед.

        Срез отдаётся СВЁРНУТЫМ (:meth:`_fold_telemetry_slice`): эффективный gate тот же,
        а конвертов — не больше двух вместо одного на каждую операторскую правку. Разница
        не косметическая: каждый конверт стоит ребёнку полной пересборки наблюдаемости.
        """
        return self._fold_telemetry_slice(
            [record for record in self._telemetry_delta_log if record["target"] in (None, name)]
        )

    @staticmethod
    def _telemetry_replay_payload(record: dict) -> dict:
        """Конверт ``telemetry.reconfigure`` из записи журнала.

        ``publish=None`` (сброс, в т.ч. адресный tombstone) — ПОЛНОЦЕННЫЙ конверт, а не
        пустота: он гасит publisher-gate, и именно это оператор и просил.
        """
        payload: dict[str, Any] = {"publish": record["publish"]}
        if record["mode"] != "replace":
            payload["telemetry_mode"] = record["mode"]
        return payload

    def _replay_telemetry_runtime_delta(self, reason: str, *, target: str | None = None) -> int:
        """Доиграть журнал runtime telemetry-правок пересозданным детям (Task 3.2 + 3.4).

        Runtime-правка publisher-gate живёт только в процессах-детях; пересозданный
        hot-swap'ом или рестартом ребёнок стартует с BOOT-конфига и потерял бы её молча.
        PM ведёт журнал правок и доигрывает адресату его срез (:meth:`_telemetry_delta_for`).

        **Порядок доигрывания — ВРЕМЕННОЙ, а не «узкий уровень поверх широкого».**
        Прежняя редакция задачи опиралась на аналогию со слоями L0–L3 и слала адресную
        правку строго после фан-аутной. Аналогия к этому приёмнику неприменима: у ребёнка
        НЕТ модели слоёв — ``reconfigure_telemetry`` либо ставит секцию целиком, либо мержит
        поверх текущей эффективной, и приоритет у него ровно один — порядок приёма.
        Статический приоритет уровней совпадает с истиной лишь тогда, когда адресная правка
        оказалась хронологически последней; в обратной последовательности (адресно ребёнку,
        затем общий проход фан-аутом) он давал пересозданному ребёнку ЧУЖОЕ значение при
        зелёных тестах. Воспроизведено ревью на боевом приёмнике; худший случай — адресный
        tombstone перед фан-аутной правкой: выживший с включённым gate, пересозданный с
        выключенной телеметрией.

        Поэтому доигрывается журнал, а не два уровня, и накопление внутри журнала сворачивает
        ТОЛЬКО смежные записи одного получателя (см. :meth:`_record_telemetry_delta`).

        **Что гарантирует порядок на проводе.** Срез ребёнка уезжает ОДНИМ действием, то
        есть непрерывно: точки планирования между его конвертами нет, переставить их нечем.
        FIFO-очередь адресата (:meth:`_run_when_child_ready`, ADR-PMM-024) удерживает порядок
        относительно ДРУГИХ действий того же ребёнка, включая случай «ребёнок ещё не готов».
        Область действия этой гарантии — один вызов доигрывания; между ним и параллельной
        операторской правкой её нет и быть не может: очередь упорядочивает действия, а не
        решает, чьё намерение свежее. От стейла спасает другое — срез берётся ВНУТРИ колбэка,
        на момент отправки: правка, случившаяся после планирования, уже лежит в журнале и
        уезжает в своей хронологической позиции. Именно поэтому здесь НЕТ generation-guard'а
        (``still_relevant``), какой стоит у досылки ``_redeliver_to_unready_children``: там
        конверт — снимок прошлого, и снять его правильно, а здесь снятие оставило бы
        пересозданного ребёнка на boot-конфиге, то есть вернуло бы ровно тот дефект, ради
        которого задача и делалась.

        Args:
            reason: причина доигрывания (для лога).
            target: имя процесса → доиграть ЕМУ одному (напр. ``restart_process``).
                ``None`` → всем живым детям (напр. ``apply_topology`` пересоздал набор).

        Returns:
            Охват ФАН-АУТНОЙ рассылки (сумма ``comm.broadcast``). Адресные конверты сюда НЕ
            складываются: «сколько детей достала рассылка» и «сколько конвертов ушло» —
            разные утверждения, и сумма не означает ни того, ни другого (та же дисциплина,
            что ``"semantics": "delivered"`` в ответе ``telemetry.broadcast``). Адресные
            считаются отдельно и попадают в лог.
        """
        try:
            if target is not None:
                if not self._telemetry_delta_for(target):
                    return 0

                def _send_journal(name: str = target) -> None:
                    # ОДНО действие на весь срез: между конвертами нет точки планирования,
                    # поэтому их порядок не может быть переставлен ничем.
                    for record in self._telemetry_delta_for(name):
                        self._send_child_command(name, "telemetry.reconfigure", self._telemetry_replay_payload(record))

                deferred = self._run_when_child_ready(
                    target,
                    _send_journal,
                    label="telemetry-replay",
                    deadline_s=self._late_delivery_deadline() or 15.0,
                )
                # Охват отложенной отправки на этот момент неизвестен — честнее вернуть 0,
                # чем выдать намерение за доставку.
                #
                # Размер журнала и размер СРЕЗА печатаются оба (K-17): раньше на этом —
                # самом частом — пути в логе стояло одно `deferred`, и спросить механизм
                # «сколько ты накопил» было нечем. Пара чисел ещё и показывает работу
                # свёртки: 20/1 — норма, 20/20 — свёртка мертва.
                self._log_info(
                    f"telemetry-журнал доигран ({reason}, target={target!r}): "
                    f"записей={len(self._telemetry_delta_log)}, "
                    f"конвертов среза={len(self._telemetry_delta_for(target))}, deferred={deferred}"
                )
                return 0 if deferred else 1

            # Фан-аут: реестр пережил тех, кого в топологии больше нет (MAJOR 4 ревью).
            self._forget_telemetry_deltas_of_unknown_children()
            log = self._telemetry_delta_log
            if not log:
                return 0

            if all(record["target"] is None for record in log):
                # Ни одной адресной правки — журнал одинаков для всех, и одной рассылки
                # достаточно (дорога Task 3.2, дословно прежняя).
                reached = 0
                for record in log:
                    payload = self._telemetry_replay_payload(record)
                    reached += int(self._broadcast_command("telemetry.reconfigure", payload))
                self._log_info(f"telemetry-журнал доигран ({reason}, записей={len(log)}): охват fan-out={reached}")
                return int(reached)

            # Есть адресные правки → у детей РАЗНЫЕ срезы, и общей рассылки, которая была бы
            # верна для всех, не существует. Смешивать рассылку с адресными догрузками нельзя:
            # ребёнок применяет конверты в порядке приёма, и его срез перестал бы быть
            # непрерывным. Поэтому каждому — его срез целиком, одним действием.
            addressed = 0
            for name in sorted(self._live_child_names()):
                if not self._telemetry_delta_for(name):
                    continue

                def _send_slice(child: str = name) -> None:
                    # Срез берётся на момент ОТПРАВКИ: правка, случившаяся после планирования,
                    # уже лежит в журнале и уедет в своей хронологической позиции.
                    for record in self._telemetry_delta_for(child):
                        self._send_child_command(child, "telemetry.reconfigure", self._telemetry_replay_payload(record))

                if not self._run_when_child_ready(
                    name,
                    _send_slice,
                    label="telemetry-replay",
                    deadline_s=self._late_delivery_deadline() or 15.0,
                ):
                    addressed += 1
            self._log_info(
                f"telemetry-журнал доигран ({reason}, записей={len(log)}): "
                f"адресных срезов сразу={addressed}; общей рассылки нет — срезы детей различаются"
            )
            return 0
        except Exception as exc:  # noqa: BLE001 — доигрывание не должно ронять lifecycle
            self._log_error(f"_replay_telemetry_runtime_delta({reason}) упал: {exc}")
            return 0

    def _forget_telemetry_deltas_of_unknown_children(self) -> None:
        """Забыть адресные правки процессов, которых в топологии больше нет (MAJOR 4 ревью).

        Записи живут по ИМЕНИ, а имя переиспользуемо: ревью воспроизвело, как новый процесс
        с прежним именем и другим классом наследовал чужую операторскую правку. Авторитет —
        ``_process_configs`` (состав топологии после применения, включает protected), а НЕ
        живость: процесс, лежащий в перезапуске, из топологии не выбывал, и стирать его
        правку по мигнувшей живости значило бы терять её на ровном месте.

        Забвение делается только на фан-аутном пути: одноадресное доигрывание не знает
        состава топологии и не имеет права судить о соседях.
        """
        known = getattr(self, "_process_configs", None)
        if not isinstance(known, dict) or not known:
            return  # состав неизвестен — не выбрасываем ничего (молчаливая потеря хуже мусора)
        log = self._telemetry_delta_log
        stale = sorted({item["target"] for item in log if item["target"] is not None and item["target"] not in known})
        if not stale:
            return
        log[:] = [item for item in log if item["target"] is None or item["target"] in known]
        self._log_info(f"telemetry-журнал: адресные правки процессов вне топологии забыты: {stale}")

    def _compose_own_recipe_layer(self, recipe: dict) -> tuple[dict, str]:
        """Свой слой L2 из конверта switch'а: долька рецепта + спутник ПОВЕРХ (ФР-3).

        Конверт везёт только то, что сказал сам рецепт (см. ``_recipe_layer_payload``),
        поэтому спутник оркестратор кладёт себе сам — тем же ``compose_over_base``,
        которым это делают дети и boot. Раньше спутник приезжал уже вмерженным в
        конверт, и слой получался тот же — но ценой того, что база слоя несла
        спутника, а снятый из него ключ жил вечно.

        Битый спутник не имеет права уронить switch: жалуемся и берём базу как есть.
        Отказ здесь значим — без строки в логе «сохранённая настройка не применилась»
        выясняется сравнением файлов.

        **ФР-2: ссылки без приёмника проверяются и здесь.** Дети собирают свой слой
        ``compose_recipe_layer``, и проверка живёт внутри неё; оркестратор идёт мимо
        (база у него из конверта, не из конфига), поэтому правило зовётся явно — то
        же самое, из ``observability_refs``. Оставь мы эту развилку без него, опечатка
        в спутнике была бы громкой у всех детей и тихой у одного PM — и «у кого
        сломалось» решалось бы тем, чей журнал открыли первым.

        Returns:
            ``(тело слоя, источник)``. Источник — конкретный файл (спутник или
            рецепт): при паре оператор иначе не знает, какой из двух править.
        """
        from ...process_module.configs.observability_companion import compose_over_base
        from ...process_module.configs.observability_layers import resolve_recipe_section
        from ...process_module.configs.observability_refs import report_unknown_refs

        base = resolve_recipe_section(recipe.get("observability_recipe"), self.name)
        recipe_path = str(recipe.get("observability_recipe_path") or "")
        try:
            body, source = compose_over_base(base, recipe_path, self.name)
        except Exception as exc:  # noqa: BLE001 — битый спутник не роняет switch
            self._log_error(
                f"[observability] спутник нового рецепта не прочитан ({recipe_path}): {exc} — свой слой без него"
            )
            body, source = base, recipe_path
        report_unknown_refs(self, body, source=source)
        return body, source

    def _reset_observability_sessions(self, reason: str, *, recipe: dict | None = None) -> dict:
        """Обнулить слой сессии наблюдаемости (L3) у себя и у всех живых детей.

        Switch рецепта — это новый конвейер, а L3 отвечает на вопрос «что я кручу
        руками ПРЯМО СЕЙЧАС». Пережившая switch ручка отвечала бы на него про
        прошлый конвейер. Хуже того, пережила бы она НЕ у всех: protected-процессы
        не перезапускаются и сохранили бы L3, пересозданные стартуют чистыми — и
        ``introspect.observability`` соседей начал бы врать по-разному.

        **Что здесь честно, а что нет.** Свои ключи PM называет поимённо — он их
        знает. Ключи детей он НЕ собирает: ``_broadcast_command`` — fire-and-forget,
        а собирать N ответов внутри ``topology.apply`` значит ждать в потоке, где
        уже ловили дедлоки. Поэтому в ответе — охват рассылки, а не выдуманный
        список: проверяемое утверждение «после switch у всех пусто» доказывается
        опросом ``introspect.observability``, не эхом этой команды.
        """
        own: list = []
        own_recipe: dict | None = None
        try:
            from ...process_module.configs.observability_layers import (
                LAYER_RECIPE,
                process_observability_layers,
            )
            from ...process_module.managers.observability_reload import (
                apply_observability_layers,
                telemetry_targets,
            )

            # Task 5.9: `reason` в origin, а не «switch» литералом — сброс L3
            # инициируют разные события (switch рецепта, пересборка топологии), и
            # в разборе инцидента вопрос ровно этот: чем именно унесло ручки.
            layers = process_observability_layers(self)
            origin = f"switch:{reason}"
            own = list(layers.session_clear(origin=origin))
            # Task 5.13: свой слой L2 — из ТОГО ЖЕ конверта и ТЕМ ЖЕ резолвером,
            # что у детей (`resolve_recipe_section` по собственному имени). До
            # 5.13 оркестратор себе дольку не выдавал — сознательно, чтобы не
            # развести switch и boot, потому что boot её тоже не выдавал. Теперь
            # выдают оба, и исключение снято с ОБОИХ концов провода сразу.
            #
            # Место выбрано на ОБЩЕМ пути, а не внутри app_module-хука ретаргета:
            # PM без этого хука идёт другой развилкой (`_retarget_recipe_address`),
            # и правка там оставила бы такую сборку без слоя. Один код на обе
            # развилки вместо двух похожих.
            if recipe is not None:
                own_recipe, own_source = self._compose_own_recipe_layer(recipe)
                layers.replace_layer(
                    LAYER_RECIPE,
                    own_recipe,
                    source=own_source,
                    origin=origin,
                )
            # R6 (живой switch, 2026-07-29): снять ключ со слоя — половина дела.
            # Без пересборки менеджеры остаются на СНЯТОМ значении, а readback
            # честно отвечает «сессия пуста» — то есть провенанс и действующий
            # конфиг расходятся, и расходятся молча. Живьём: PM после switch
            # держал DEBUG при пустом L3, тогда как ребёнок (у него пересборку
            # делает `config.reload`) вернулся на INFO. Асимметрия ровно та, от
            # которой эта функция и должна была защищать.
            # Пересборка нужна, если изменился ЛЮБОЙ слой: снятая ручка сессии
            # или новый слой рецепта. Условие «только own» оставило бы switch без
            # ручек молча неприменённым — рецепт сменился, менеджеры прежние.
            if own or recipe is not None:
                apply_observability_layers(
                    layers,
                    logger=getattr(self, "logger_manager", None),
                    error=getattr(self, "error_manager", None),
                    stats=getattr(self, "stats_manager", None),
                    log_info=None,  # своё сообщение об охвате ниже
                    **telemetry_targets(self),
                    # Ф4 (4.1): свой селектор широких записей — по тому же
                    # доводу, что телеметрия рядом. Switch чистит L3, и отбор
                    # обязан вернуться к нижнему слою вместе со всем остальным.
                    event_selector=getattr(self, "event_selector", None),
                    # Ф5 (5.1): свой рекордер дампов — тем же доводом. Switch
                    # чистит L3, и политика дампа обязана вернуться к нижнему
                    # слою вместе со всем остальным: иначе на оркестраторе она
                    # держалась бы на снятой правке, а readback честно отвечал
                    # бы «сессия пуста» — расхождение молча.
                    flight_recorder=getattr(self, "flight_recorder", None),
                    origin=origin,
                )
            # Advisory A2 ревью 5.9: у детей та же смена подписана `switch:broadcast`
            # (см. `_ORIGIN_SWITCH`) — оба написания начинаются с `switch:`, и
            # grep по одному находит другое. Разными они остаются намеренно:
            # оркестратор чистит СВОЙ слой, ребёнок — по рассылке, и в разборе
            # «у кого не сбросилось» это первый различающий признак.
        except Exception as exc:  # noqa: BLE001 — сброс не имеет права ронять switch
            self._log_error(f"_reset_observability_sessions({reason}): свой L3 не сброшен: {exc}")

        # R6-E: сброс L3 и новый слой L2 едут ОДНИМ конвертом. Двумя рассылками
        # каждый ребёнок делал две полные пересборки на один switch, а между ними
        # существовало окно, где сессия уже пуста, а слой рецепта ещё прежний —
        # состояние, которого не описывает ни один слой. Обработчик ребёнка умеет
        # оба ключа сразу и делает ОДНУ пересборку, порядок «снизу вверх» (слой
        # рецепта въезжает до сброса сессии) держит он же.
        payload: dict = {"observability_session_clear": True}
        if recipe:
            payload.update(recipe)
        reached = 0
        try:
            reached = self._broadcast_command("config.reload", payload)
        except Exception as exc:  # noqa: BLE001
            self._log_error(f"_reset_observability_sessions({reason}): рассылка не удалась: {exc}")

        if own or reached or own_recipe is not None:
            self._log_info(
                f"[observability] слой сессии сброшен ({reason}): свои ключи={own or '—'}, "
                f"свой слой рецепта={sorted(own_recipe) if own_recipe is not None else 'не менялся'}, "
                f"рассылка детям reached={reached}, слой рецепта={'в том же конверте' if recipe else 'не менялся'}"
            )
        result = {"orchestrator": own, "broadcast_reached": int(reached)}
        # Task 5.13: свой слой называется отдельно от детского. «Раздал всем» и
        # «применил себе» — разные утверждения, и до 5.13 второе было ложным при
        # истинном первом; слить их в одно поле значило бы снова сделать этот
        # разрыв ненаблюдаемым.
        if own_recipe is not None:
            result["orchestrator_recipe_keys"] = sorted(own_recipe)
        # Что именно уехало детям — в ответе: «раздал» и «раздал ЭТО» — разные
        # утверждения, а проверяется потом второе. Читаем ИЗ КОНВЕРТА, а не из
        # аргумента (находка 3 ревью 5.11): по аргументу ответ называл слой даже
        # тогда, когда тот не попал в рассылку, — то есть отвечал за намерение,
        # выдавая это за доставку.
        if "observability_recipe" in payload:
            result["recipe_path"] = payload.get("observability_recipe_path", "")
            result["recipe_keys"] = sorted(payload.get("observability_recipe") or {})
        return result

    def _broadcast_command(self, command: str, data: dict, *, queue_type: str = "system") -> int:
        """Единый примитив рассылки command-билета всем детям (Ф3.1 / PC 3.3).

        Строит command-конверт и отправляет существующим путём
        ``ProcessCommunication.broadcast(exclude_self=True)`` (system-очереди детей) —
        ТЕМ ЖЕ, которым едет routing.refresh: после hot-swap рассылка идёт по СВЕЖИМ
        очередям PM (он держатель актуального PSR), поэтому долетает и до процессов,
        пересозданных заменой рецепта.

        Исключения НЕ глотает (пробрасывает вызывающему) — так routing.refresh
        сохраняет своё поведение error-пути (лог «упал» + return False), а fan-out
        телеметрии решает по-своему. ``communication`` недоступен (минимальный/тестовый
        PM) → 0 (тихий no-op).

        **Резидуал 5.11-R4 — досылка не-готовым.** Ребёнок читает system-очередь с
        шага 7 ``initialize()``, а команды регистрирует в ``run()``: попавшее в это
        окно сообщение читается и выбрасывается (``No handler for key ...``), а
        отправитель fire-and-forget об этом не узнаёт никогда. Живой лог switch'а
        показал так и ``routing.refresh``, и ``config.reload``. Поэтому рассылка
        идёт как прежде — всем и сразу, — а тем, кто на этот момент готовности не
        объявил, тот же конверт досылается адресно за readiness-гейтом. Досылка
        живёт ЗДЕСЬ, а не в трёх вызывающих: список «не забыть» из трёх пунктов —
        ровно та форма, которой дефект уже воскресал на соседней развилке.

        Все команды этого пути идемпотентны (``routing.refresh`` — guard по epoch,
        ``config.reload`` — пересборка слоёв, ``telemetry.reconfigure`` —
        replace/merge, ``observability.tail.*`` — идемпотентны по подписчику),
        поэтому ребёнок, успевший стать готовым в зазоре, безопасно переживает
        двойную доставку.

        Returns:
            Число успешных доставок (охват) от ``comm.broadcast`` — доставок В
            ОЧЕРЕДЬ на момент рассылки. Досланные позже здесь НЕ учитываются:
            «раздал» и «применилось» — разные утверждения, и складывать их в одно
            число значило бы отвечать за второе, измерив первое.
        """
        comm = getattr(self, "communication", None)
        if comm is None:
            return 0
        msg = {
            "type": "command",
            "command": command,
            "sender": self.name,
            "queue_type": queue_type,
            "data": data,
        }
        reached = int(comm.broadcast(msg, exclude_self=True))
        self._redeliver_to_unready_children(command, data, queue_type=queue_type)
        return reached

    #: Дорожка поколений для конверта БЕЗ содержимого. Пустой ``config.reload`` —
    #: не «ничего», а самостоятельное намерение «перечитай свой источник»
    #: (фан-аут watcher'а L1, ``app_module/orchestrator.py``). Своя дорожка ему
    #: нужна в обе стороны: без неё он либо гасит чужие конверты (дефект ФР-1),
    #: либо перестаёт гасить сам себя и копится дублями.
    _EMPTY_ENVELOPE_KEY = "\x00empty"

    @staticmethod
    def _envelope_content_keys(data) -> tuple[str, ...]:
        """Из чего состоит конверт — верхнеуровневые ключи его payload'а.

        Гранулярность по КЛЮЧАМ, а не по значениям — намеренно: «свежее того же
        рода» — про то, какие ручки конверт трогает, а не какие значения везёт.
        По значениям каждый switch оказался бы «новым родом» и не гасил бы
        предыдущий, то есть стейл-после-свежего вернулся бы с другой стороны.
        """
        if isinstance(data, dict) and data:
            return tuple(sorted(str(key) for key in data))
        return (ProcessManagerProcess._EMPTY_ENVELOPE_KEY,)

    def _next_broadcast_generation(self, command: str, data) -> dict:
        """Начать новое поколение рассылки и вернуть отметки поколений её содержимого.

        Дорожка поколений — на пару ``(команда, ключ содержимого)``, а не на одно
        лишь имя команды (ФР-1 сквозного ревью Ф5, находка B-4-1). Имя команды
        одно, а конверты под ним разные: конверт switch'а едет как
        ``config.reload`` с ключами ``observability_session_clear`` /
        ``observability_recipe`` / ``observability_recipe_path``, а фан-аут
        watcher'а — как тот же ``config.reload`` с ПУСТЫМ payload'ом. На общей
        дорожке поздний пустой конверт получал более свежее поколение и гасил
        досылку switch-конверта, содержимого которого сам не нёс: protected-процесс,
        рестартующий в момент switch, навсегда оставался на слое покинутого рецепта.

        Returns:
            ``{(команда, ключ): номер}`` — отметка для :meth:`_broadcast_envelope_relevant`.
        """
        marks: dict = {}
        with self._broadcast_generations_lock:
            for key in self._envelope_content_keys(data):
                lane = (command, key)
                nxt = self._broadcast_generations.get(lane, 0) + 1
                self._broadcast_generations[lane] = nxt
                marks[lane] = nxt
        return marks

    def _broadcast_envelope_relevant(self, marks: dict) -> bool:
        """Конверт ещё актуален, пока ХОТЬ ОДНА его ручка не перекрыта свежей рассылкой.

        Правило «any», а не «all», потому что снимать досылку имеет право только
        тот, кто везёт то же самое: конверт из двух ключей, перекрытый рассылкой
        по одному из них, во второй половине остаётся единственным носителем
        содержимого. «all» здесь означало бы «частичное перекрытие считаем полным»
        — ровно та потеря содержимого, ради которой дорожки и разделены.

        Обратная сторона осознанная: богатый конверт переживает бедный и приедет
        после него. Это дубль (безвредный — все команды этого пути идемпотентны),
        а не стейл-после-свежего: перекрытые ключи у него уже сняты, неперекрытые
        свежее ничем не заменены.
        """
        if not marks:  # отметок нет — гасить нечем, конверт считается актуальным
            return True
        with self._broadcast_generations_lock:
            return any(self._broadcast_generations.get(lane, 0) == generation for lane, generation in marks.items())

    @property
    def _broadcast_generations(self) -> dict:
        """Ленивый реестр поколений (та же философия, что ``_ensure_routing_state``:
        unit-тесты строят PM с no-op ``__init__``)."""
        gens = self.__dict__.get("_broadcast_generations_map")
        if gens is None:
            gens = {}
            self.__dict__["_broadcast_generations_map"] = gens
        return gens

    @property
    def _broadcast_generations_lock(self) -> threading.Lock:
        lock = self.__dict__.get("_broadcast_generations_lock_obj")
        if lock is None:
            lock = threading.Lock()
            self.__dict__["_broadcast_generations_lock_obj"] = lock
        return lock

    def _late_delivery_deadline(self) -> float:
        """Сколько ждать готовности ребёнка перед досылкой (``child_command_ready_timeout_s``).

        Отдельный ключ от ``observability_replay_ready_timeout_s`` намеренно:
        механизм ожидания один (:meth:`_run_when_child_ready`), а политика разная.
        Раздача подписок может ждать долго — подписчик всё равно молчит, пока не
        дождётся. Досылка lifecycle-команды ждать столько же не должна: рассылка
        привязана к событию (switch, рестарт), и через минуту она уже про прошлое.
        ``0`` → досылка выключена (аварийный откат к поведению до R4).
        """
        raw = self.get_config("child_command_ready_timeout_s")
        return 15.0 if raw is None else float(raw)

    def _log_redelivery(self, name: str, command: str, data: dict, *, queue_type: str) -> bool:
        """Отправить досылку и сказать вслух, чем она кончилась.

        Механизм, о котором нельзя спросить, через час неотличим от сломанного:
        «запланировал» и «доставил» — разные утверждения, а без второго в логе
        остаётся только намерение. Пара строк ЗАПЛАНИРОВАНА/ДОСТАВЛЕНА — то, по
        чему живой прогон отличает работающую досылку от заведённого потока.
        """
        delivered = self._send_child_command(name, command, data, queue_type=queue_type)
        if delivered:
            self._log_info(f"[ready-gate] '{command}' → '{name}': досылка доставлена (инкарнация готова)")
        else:
            self._log_error(f"[ready-gate] '{command}' → '{name}': досылка НЕ доставлена — команда потеряна")
        return delivered

    def _redeliver_to_unready_children(self, command: str, data: dict, *, queue_type: str) -> list[str]:
        """Досылать конверт тем детям, кто на момент рассылки ещё не готов её принять.

        Отбор — по ``ready_event``: событие есть и НЕ взведено. Нет события
        (mock-реестр, не-ProcessModule) → спрашивать не у кого, досылка не
        заводится: гадать «наверное, не готов» значило бы слать вторую копию
        всем и всегда.

        Returns:
            Имена, которым досылка запланирована (для лога и тестов).
        """
        deadline = self._late_delivery_deadline()
        if deadline <= 0:
            return []
        registry = getattr(self, "_process_registry", None)
        if registry is None:
            return []
        # Поколение рассылки ЭТОГО конверта. Досылка обязана нести содержимое своего
        # конверта — но только пока он последний: конверт switch'а A→B, доставленный
        # после конверта B→C, пересобирает у ребёнка слой ПОКИНУТОГО рецепта.
        # Идемпотентность тут не спасает: дубль безвреден, стейл-после-свежего нет
        # (ревью Fable, находка 1 — воспроизведено двумя switch подряд).
        # «Последний» считается по СОДЕРЖИМОМУ, а не по имени команды (ФР-1): под
        # одним `config.reload` едут и конверт switch'а, и пустой фан-аут watcher'а,
        # и второй гасил первый, ничего взамен не привозя.
        marks = self._next_broadcast_generation(command, data)
        late: list[str] = []
        snapshot: dict | None = None
        for proc in list(getattr(registry, "os_processes", None) or []):
            name = getattr(proc, "name", None)
            if not name:
                continue
            event = self._child_ready_event(name)
            if event is None or event.is_set():
                continue
            if snapshot is None:
                # Досылка уходит секундами позже, а вызывающий волен переиспользовать
                # свой payload (так делает fan-out телеметрии). Уезжает СНИМОК того,
                # что реально ушло в рассылке, а не то, во что он превратился потом.
                snapshot = copy.deepcopy(data)
            late.append(name)
            self._run_when_child_ready(
                name,
                lambda n=name, d=snapshot: self._log_redelivery(n, command, d, queue_type=queue_type),
                label=f"redeliver:{command}",
                deadline_s=deadline,
                still_relevant=lambda m=marks: self._broadcast_envelope_relevant(m),
            )
        if late:
            self._log_info(
                f"[ready-gate] '{command}': досылка запланирована не-готовым {sorted(late)} "
                f"(дедлайн {deadline}s) — рассылка их обработчика не застала бы"
            )
        return late

    def _send_child_command(self, target: str, command: str, data: dict, *, queue_type: str = "system") -> bool:
        """Адресная отправка command-билета ОДНОМУ ребёнку (аналог :meth:`_broadcast_command`).

        Тот же конверт, что broadcast, но через ``comm.send_to_process(target, msg)`` —
        свежий PSR PM (долетает и до пересозданных hot-swap'ом процессов). Fire-and-forget:
        возвращает факт ДОСТАВКИ в очередь (bool), НЕ подтверждение применения — синхронный
        сбор ответа ребёнка в хендлере PM заблокировал бы message_processor (тот же дедлок,
        что описан в ``driver.capabilities``). ``communication`` недоступен / без
        ``send_to_process`` (минимальный/тестовый PM) → ``False`` (тихий no-op).

        Returns:
            ``True`` — билет доставлен в очередь адресата, иначе ``False``.
        """
        comm = getattr(self, "communication", None)
        if comm is None or not hasattr(comm, "send_to_process"):
            return False
        msg = {
            "type": "command",
            "command": command,
            "sender": self.name,
            "queue_type": queue_type,
            "data": data,
        }
        return bool(comm.send_to_process(target, msg))

    # -------------------------------------------------------------------------
    # Брокер подписки на наблюдаемость (Task 5.11)
    # -------------------------------------------------------------------------

    def _observability_broker_obj(self):
        """Ленивый брокер подписки (та же философия, что ``_ensure_routing_state``).

        Строится на уже существующих примитивах рассылки: ``_broadcast_command``
        (fan-out всем детям тем же путём, что routing.refresh — по СВЕЖИМ
        очередям PM, значит долетает и до пересозданных switch'ем) и
        ``_send_child_command`` (адресно одному). Свой хвост оркестратор ставит
        тем же ``subscribe_observability_tail``, что и любой процесс.
        """
        broker = getattr(self, "_observability_broker", None)
        if broker is not None:
            return broker
        with _BROKER_INIT_LOCK:
            broker = getattr(self, "_observability_broker", None)
            if broker is not None:
                return broker
            from .observability_broker import ObservabilitySubscriptionBroker

            broker = ObservabilitySubscriptionBroker(
                broadcast=lambda command, data: self._broadcast_command(command, data),
                send_to=lambda target, command, data: self._send_child_command(target, command, data),
                subscribe_self=getattr(self, "subscribe_observability_tail", None),
                unsubscribe_self=getattr(self, "unsubscribe_observability_tail", None),
                log_info=self._log_info,
                log_error=self._log_error,
            )
            self._observability_broker = broker
        return broker

    def _note_point_request(self, msg: dict, sid, result) -> None:
        """Наблюдатель запросов driver'а (4.4): запомнить точечную подписку/снятие.

        Зовётся из read-потока сокета ПОСЛЕ ответа ребёнка: только правка словаря
        брокера, ничего блокирующего. Отказ ребёнка на ПОДПИСКУ (``success: False``
        на любом уровне конверта — тот же спуск по ``result``, что ``_leaf_result``
        драйвера) не запоминается — кроме тайм-аута (``error == "timeout"``): ребёнок
        мог подписку уже поставить, лишний replay идемпотентен, а ``forget_session``
        снимет её с закрытием сессии. СНЯТИЕ учитывается при любом ответе: клиент
        подписку больше не хочет, и намерение, оставленное из-за отказа/тайм-аута,
        воскресло бы у следующей инкарнации. Многоадресное сообщение не учитывается
        (точечное = одна цель).
        """
        try:
            command = msg.get("command")
            if command not in POINT_COMMANDS and command not in POINT_COMMANDS.values():
                return
            targets = msg.get("targets")
            if isinstance(targets, str):
                targets = [targets]
            if not isinstance(targets, (list, tuple)) or len(targets) != 1:
                return
            node = result if command in POINT_COMMANDS else None
            for _ in range(4):  # защита от бесконечного спуска на кривом ответе
                if not isinstance(node, dict):
                    break
                if node.get("success") is False:
                    if node.get("error") == "timeout":
                        break  # пере-запись дешевле потерянной подписки
                    return
                node = node.get("result")
            self._observability_broker_obj().note_point(str(targets[0]), command, dict(msg.get("data") or {}))
        except Exception as exc:  # noqa: BLE001 — наблюдатель не роняет канал
            self._log_error(f"[observability] точечный запрос сессии '{sid}' не учтён: {exc}")

    def _forget_closed_session(self, session_id: str) -> None:
        """Снять подписки ВСЕХ плоскостей у адресов закрытой сессии (сигнал SocketChannel).

        Зовётся из read-потока канала. Ничего блокирующего здесь делать нельзя и не
        нужно: снятие — это правка словарей брокера и реестра подписок под их же локами.

        Задача Т-2 (находка Н3-1). Прежняя редакция звалась
        ``_forget_observability_session`` и чистила ровно одну плоскость — намерения
        хвоста. Подписка ``state.**`` того же мёртвого адреса оставалась жить, и
        оркестратор пушил ей ``state.changed`` до собственного рестарта: замер
        жёсткого ревью 2026-08-12 — ``errors_delivery_failed`` 0 → 1486 за 30 с
        (~39/с) при НУЛЕ живых клиентов. Штатные формы завершения дефект не
        показывали (клиент сам шлёт снятие), аварийная — RST без FIN — показывала
        с первой попытки: зонд ``backend_ctl/probes/probe_n3_1_ghost_rst.py``.

        Плоскости чистятся НЕЗАВИСИМО: падение одной уборки не имеет права отменить
        соседнюю (иначе ремонт одной плоскости молча вернул бы призрака в другой).

        Прежний residual закрыт задачей 4.4: подписки, взятые клиентом НАПРЯМУЮ у
        ребёнка (``log.tail.subscribe``, прицельный ``observability.tail.subscribe``,
        ``ui.tap.subscribe``), теперь попадают в точечный реестр брокера через
        :meth:`_note_point_request`, и ``forget_session`` снимает их адресно тем же
        сигналом. Тесты: ``test_point_intents_acceptance.py::
        test_forget_session_drops_only_that_session_points_and_sends_unsubscribe``,
        ``test_point_intents_hazards.py``. Не покрыты: подписки, взятые МИМО канала
        backend_ctl (GUI через свою очередь) — наблюдатель их не видит.
        """
        for plane, forget in (
            # 4.4: брокер строится и здесь (не getattr) — он помнит закрытые сессии,
            # чтобы запоздавший ответ на подписку этой сессии не записал сироту.
            ("observability", lambda sid: self._observability_broker_obj().forget_session(sid)),
            ("state", getattr(getattr(self, "_state_store_manager", None), "forget_session", None)),
        ):
            if forget is None:
                continue  # плоскость не заведена — снимать нечего
            try:
                forget(session_id)
            except Exception as exc:  # noqa: BLE001 — сигнал не имеет права ронять канал
                self._log_error(f"[{plane}] снятие подписок сессии '{session_id}' упало: {exc}")

    def _cmd_observability_tail_subscribe_all(self, data=None, **kwargs) -> dict:
        """Подписать адрес на хвост ВСЕХ процессов одним вызовом (Task 5.11).

        До брокера потребитель сам опрашивал топологию, сам крутил цикл подписок
        и сам ловил рестарты — каждый по-своему и каждый неполно (GUI не видел
        ручного рестарта, драйвер получил дедлок автоподписки из reader-потока).
        Здесь намерение записывается один раз, а разворачивает его тот, у кого
        есть сигнал «поднялась свежая инкарнация», — оркестратор.

        Параметры (data): ``subscriber`` (адрес получателя пушей, обяз.),
        ``level`` (порог хвоста; не задан → дефолт применяет процесс).

        A1 (Б-1б): до этого ``level`` здесь терялся — намерение уезжало без
        порога, процесс подставлял свой ERROR, и живой хвост молчал на здоровом
        стенде при подписке с INFO. Константу дефолта это звено не знает
        намеренно: она одна и живёт у процесса.
        """
        args = _merge_cmd_args(data, kwargs)
        return self._observability_broker_obj().subscribe_all(
            str(args.get("subscriber") or ""),
            level=args.get("level"),
        )

    def _cmd_observability_tail_unsubscribe_all(self, data=None, **kwargs) -> dict:
        """Снять намерение подписчика и разослать снятие хвоста всем процессам.

        ``subscriber`` обязателен: пустой адрес у процесса означает «снять всех»,
        и та же вольность здесь снесла бы хвост соседнего потребителя.
        """
        args = _merge_cmd_args(data, kwargs)
        return self._observability_broker_obj().unsubscribe_all(str(args.get("subscriber") or ""))

    def observability_introspect_extra(self) -> dict:
        """Хук ``introspect.observability``: секция брокера (Task 5.11).

        Оркестраторская часть readback'а — единственное место, где видно,
        КТО подписан на всё и доехала ли последняя раздача. Без неё «хвоста нет»
        неотличимо от «намерение снято».
        """
        return {"broker": self._observability_broker_obj().snapshot()}

    def _replay_observability_subscriptions(self, reason: str, *, target: str | None = None) -> dict:
        """Доиграть намерения подписки (шов инкарнации / смена топологии).

        Fire-and-forget по построению: PM не ждёт ответа ребёнка ни здесь, ни в
        хендлере команды. Именно это, а не договорённость «не звать из такого-то
        потока», делает дедлок-путь автоподписки невоспроизводимым.
        """
        broker = getattr(self, "_observability_broker", None)
        if broker is None:
            # Ни одного намерения не записано — строить брокер ради пустой
            # раздачи значит платить на КАЖДОМ старте процесса.
            return {"subscribers": [], "reached": 0}
        try:
            return broker.replay(target=target, reason=reason)
        except Exception as exc:  # noqa: BLE001 — раздача не имеет права ронять старт
            self._log_error(f"_replay_observability_subscriptions({reason}) упал: {exc}")
            return {"subscribers": [], "reached": 0, "error": str(exc)}

    def _refresh_after_topology(self, reason: str, executed: list | None) -> int | None:
        """Если топология что-то исполнила (executed непуст) — bump epoch + broadcast.

        Успех И rollback пересоздают очереди → в обоих случаях выжившие соседи
        обязаны сверить снимок. Возвращает новый epoch (или None, если нечего слать).
        """
        if not executed:
            return None
        epoch = self._bump_routing_epoch()
        self._broadcast_routing_refresh(reason)
        return epoch

    def _drain_process_queues(self, name: str) -> None:
        """Дренаж мусора прошлой жизни из очередей процесса (get_nowait до Empty).

        Осознанно НЕ ``clear_queue`` (тот спит ~0.2с/очередь на macOS). Нужен при
        откате ``restart_reuse_queues: true``: переиспользуемые очереди могут держать
        недочитанные билеты убитого процесса — сливаем их, чтобы новый инстанс
        стартовал с чистыми очередями. На свежих очередях (умолчание, ADR-PMM-054)
        сливать нечего. Best-effort, за guard'ами.
        """
        sr = getattr(self, "shared_resources", None)
        if sr is None:
            return
        try:
            pd = sr.get_process_data(name)
            queues = getattr(pd, "queues", None) if pd is not None else None
            if queues is None:
                return
            for q in list(queues.values()):
                if q is None:
                    continue
                for _ in range(10_000):
                    try:
                        q.get_nowait()
                    except Exception:  # noqa: BLE001 — Empty (и прочее) → стоп дренажа
                        break
        except Exception:  # noqa: BLE001 — дренаж не критичен
            pass

    #: C-36: сколько раз пробовать замок чтения и пауза между пробами. Живой писатель,
    #: вытесняющий старейший элемент (``QueueRegistry.remove_old_if_full`` → ``get_nowait``),
    #: держит замок микросекунды; 5 × 10 мс отличают его от замка убитого читателя.
    _RLOCK_PROBE_ATTEMPTS = 5
    _RLOCK_PROBE_PAUSE_S = 0.01
    #: C-36: общий срок на метку брошенных очередей (все типы вместе).
    _MARK_GONE_DEADLINE_S = 2.0

    def _process_queues_snapshot(self, name: str) -> dict[str, Any]:
        """Копия ``{qtype: queue}`` процесса из PSR (``{}`` — нет SRM или записи)."""
        sr = getattr(self, "shared_resources", None)
        if sr is None:
            return {}
        pd = sr.get_process_data(name)
        return dict(getattr(pd, "queues", None) or {}) if pd is not None else {}

    def _probe_orphaned_read_locks(self, name: str, reuse_queues: bool) -> list[str]:
        """Найти очереди процесса с замком чтения, занятым без живого читателя (C-36).

        Зовётся из рестарта ПОСЛЕ подтверждённой смерти воплощения и ДО ``register_process``:
        в PSR ещё очереди убитого. Читатель ``mp.Queue`` держит межпроцессный ``_rlock`` всё
        время ``get(timeout)``; убитый внутри, он оставляет замок занятым навсегда (ядро
        семафор не освобождает). Каждая такая очередь — +1 к ``orphaned_read_locks``
        (``supervision.status``) и строка лога; уровень и текст зависят от режима: свежие
        очереди (``reuse_queues=False``) вреда не несут — WARNING; переиспользование
        оставило бы воплощение глухим — ERROR.

        Returns:
            Отсортированные типы очередей с занятым замком.
        """
        try:
            queues = self._process_queues_snapshot(name)
        except Exception as exc:  # noqa: BLE001 — проба не роняет рестарт
            self._log_warning(f"restart '{name}': проба замков чтения не выполнена: {exc!r}")
            return []
        stuck: list[str] = []
        for qtype, q in sorted(queues.items()):
            lock = getattr(q, "_rlock", None)
            if lock is None:  # не mp.Queue (двойник, queue.Queue) — проверять нечего
                continue
            if not self._read_lock_free(lock):
                stuck.append(qtype)
        if not stuck:
            return stuck
        counters = getattr(self, "_orphaned_read_locks", None)
        if counters is None:
            counters = self._orphaned_read_locks = {}
        for qtype in stuck:
            counters[name] = counters.get(name, 0) + 1
            head = f"C-36: очередь '{qtype}' процесса '{name}': "
            tail = f"; orphaned_read_locks[{name}]={counters[name]}"
            if reuse_queues:
                self._log_error(
                    head + "замок чтения занят без живого читателя (воплощение убито внутри get) — "
                    "на этой очереди новое воплощение было бы глухо" + tail
                )
            else:
                self._log_warning(head + "замок чтения осиротел, очередь брошена и пересоздаётся" + tail)
        return stuck

    def _read_lock_free(self, lock: Any) -> bool:
        """Свободен ли замок: ``acquire(False)`` с повтором (см. ``_RLOCK_PROBE_ATTEMPTS``)."""
        for attempt in range(self._RLOCK_PROBE_ATTEMPTS):
            try:
                if lock.acquire(False):
                    lock.release()
                    return True
            except Exception:  # noqa: BLE001 — сломанный семафор = не свободен
                return False
            if attempt + 1 < self._RLOCK_PROBE_ATTEMPTS:
                time.sleep(self._RLOCK_PROBE_PAUSE_S)
        return False

    def _mark_abandoned_queues_gone(self, name: str) -> None:
        """Взвести метку «читатель ушёл» на очередях, которые рестарт бросает (ADR-PMM-054).

        Метка — ``mp.Event``; ``set()`` берёт его межпроцессный замок. Читатель, убитый внутри
        ``is_set()``, оставляет замок занятым, и ``set()`` не возвращается никогда. Поэтому
        каждая очередь метится своим daemon-потоком, а срок ``_MARK_GONE_DEADLINE_S`` общий:
        зависшая метка одной очереди не оставляет без метки остальные и не держит рестарт.
        Зависший поток остаётся жить до выхода PM (отменить ``acquire`` нечем).
        """
        try:
            queues = self._process_queues_snapshot(name)
        except Exception as exc:  # noqa: BLE001 — метка вторична, рестарт продолжается
            self._log_warning(f"restart '{name}': метка «читатель ушёл» на брошенных очередях не взведена: {exc!r}")
            return
        failures: dict[str, str] = {}

        def _mark(qtype: str, q: Any) -> None:
            try:
                set_reader_gone([q], True)
            except Exception as exc:  # noqa: BLE001 — переносим в поток рестарта
                failures[qtype] = repr(exc)

        threads: dict[str, threading.Thread] = {}
        for qtype, q in queues.items():
            threads[qtype] = threading.Thread(target=_mark, args=(qtype, q), name=f"c36-mark-{qtype}", daemon=True)
            threads[qtype].start()
        deadline = time.monotonic() + self._MARK_GONE_DEADLINE_S
        for qtype, thread in threads.items():
            thread.join(max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                self._log_error(
                    f"restart '{name}': метка «читатель ушёл» на брошенной очереди '{qtype}' не взведена за "
                    f"{self._MARK_GONE_DEADLINE_S} с — замок Event занят убитым процессом; рестарт продолжается"
                )
            elif qtype in failures:
                self._log_warning(
                    f"restart '{name}': метка «читатель ушёл» на очереди '{qtype}' не взведена: {failures[qtype]}"
                )

    def _process_queue_ids(self, name: str) -> dict[str, int]:
        """id() очередей процесса из PSR — для сверки identity до/после рестарта."""
        sr = getattr(self, "shared_resources", None)
        if sr is None:
            return {}
        try:
            pd = sr.get_process_data(name)
            queues = getattr(pd, "queues", None) if pd is not None else None
            if queues is None:
                return {}
            return {qt: id(q) for qt, q in queues.items()}
        except Exception:  # noqa: BLE001
            return {}

    # -------------------------------------------------------------------------
    # Router endpoint — приём команд от других процессов (AD-8)
    # -------------------------------------------------------------------------

    def _cmd_process_relay(self, data=None, **kwargs) -> dict:
        """Relay команды в целевой процесс через АКТУАЛЬНЫЙ PSR PM.

        Зачем: GUI (protected) НЕ пересоздаётся при hot-swap рецепта и держит
        стейл-копию маршрутов (своя pickle-копия PSR с очередями убитых процессов).
        Прямой GUI→процесс ``send_command`` после switch кладёт билет в мёртвую
        очередь → ``put_nowait`` возвращает True → ТИХАЯ потеря. PM провижинит
        процессы и держит СВЕЖИЕ очереди, поэтому доставка идёт через него:
        ``GUI → process.relay → PM.send_message(target, inner)`` (тот же путь
        доставки, что и у прямой отправки, но на актуальном реестре).

        Контракт ``data``::

            {"target_process": "vision", "inner_message": {<полный билет>}}

        ``inner_message`` доставляется приёмнику «как есть» — контракт до плагина
        (CommandManager target → handler) не меняется. Результат возвращается
        штатным ``reply_to_request`` (process.command.response, ADR-COMM-005):
        потеря/ошибка ВИДИМА инициатору, а не тихий дроп.
        """
        if isinstance(data, dict):
            kwargs.update(data)
        target = kwargs.get("target_process") or ""
        inner = kwargs.get("inner_message")
        if not target or not isinstance(inner, dict):
            return {"success": False, "error": "process.relay: нужны target_process и inner_message (dict)"}

        # Существование цели по СВЕЖЕМУ реестру PM — видимая ошибка вместо тихого дропа.
        pd = self.shared_resources.get_process_data(target) if self.shared_resources else None
        if pd is None:
            return {"success": False, "error": f"process.relay: процесс '{target}' не зарегистрирован в PM"}

        # Задача 1.3g (поправка 93): send_to_process перепишет sender на ProcessManager
        # (process_communication.py), поэтому отправитель едет ключом верха author. sender не str —
        # ключ снимается: чужое значение author дальше не едет.
        sender = inner.get("sender")
        if isinstance(sender, str):
            inner["author"] = sender
        else:
            inner.pop("author", None)

        try:
            # send_message PM → ProcessCommunication → RouterManager → queue_registry
            # на АКТУАЛЬНОМ PSR PM (qtype выбирает роутер, как при обычной доставке).
            self.send_message(target, inner)
        except Exception as exc:  # noqa: BLE001 — вернуть видимую ошибку инициатору
            self._log_error(f"process.relay в '{target}' не удался: {exc}")
            return {"success": False, "error": str(exc)}
        return {"success": True, "target_process": target}

    def _live_child_names(self) -> list[str]:
        """Имена живых процессов-детей из PSR (для охвата fan-out), кроме себя.

        Тот же источник, что снимок routing.refresh (``get_process_names``) — после
        hot-swap отражает СВЕЖИЙ набор процессов. Best-effort: нет shared_resources /
        сбой → пустой список (охват = 0, видно в результате).
        """
        sr = getattr(self, "shared_resources", None)
        if sr is None:
            return []
        try:
            return sorted(n for n in sr.get_process_names() if n != self.name)
        except Exception:  # noqa: BLE001 — охват не критичен для применения
            return []

    def _cmd_telemetry_broadcast(self, data=None, **kwargs) -> dict:
        """Fan-out ИЛИ адресная telemetry-переконфигурация через PM + центральный троттл (PC 3.3 / Task 1.4).

        Закрывает пробел адресного ``telemetry.reconfigure`` (PC 3.1): рантайм-правка
        publisher-gate детей ОДНИМ вызовом (не по одному). Task 1.1: опциональный
        ``data["telemetry_mode"]`` (``"replace"`` по умолчанию | ``"merge"``) — общий
        режим применения обеих плоскостей; ``merge`` прокидывается детям и в central-throttle
        как дельта (точечная правка не стирает соседние правила/метрики). Контракт ``data``
        (обе под-секции опциональны, но нужна хотя бы одна — проверяем НАЛИЧИЕ ключа, т.к.
        ``publish=None`` валиден):

          - ``publish`` → ``telemetry.reconfigure {publish}`` детям. Адресация задаётся
            ``data["target"]`` (Task 1.4):

              * ``None`` / ``""`` / ``"all"`` / ``"*"`` → **fan-out ВСЕМ живым детям** через
                ``comm.broadcast(exclude_self=True)`` (:meth:`_broadcast_command` — тот же
                надёжный путь, что routing.refresh: свежие очереди PM после hot-swap);
              * имя процесса → **адресно ОДНОМУ ребёнку** через
                :meth:`_send_child_command` (``comm.send_to_process``). Транзит через PM —
                а не driver→child напрямую — чтобы PM (единственный держатель central-троттла)
                мог детектить ``capped_by_throttle`` на per-process пути (ADR-PM-017 Task 1.4).

            ``publish=None`` → выключить gate. **Fire-and-forget:** сообщается ОХВАТ
            ДОСТАВКИ (``reached`` / ``target_count``, «no silent caps»), НЕ per-child
            подтверждение применения (синхронный сбор ответа ребёнка дедлочил бы
            message_processor — см. :meth:`_send_child_command`).
          - ``throttle`` → применяется к ЦЕНТРАЛЬНОМУ ``ThrottleMiddleware`` самого
            оркестратора (держатель StateStoreManager) через единый
            ``apply_telemetry_reconfigure``; детям НЕ рассылается (у них нет
            StateStoreManager). ``target`` throttle НЕ касается — троттл оркестратор-глобален.
            Нет state-plane → ``applied=False`` (видно «нет приёмника»).

        Returns:
            Агрегированный dict (Dict at Boundary): ``publish``-охват (+ ``capped_by_throttle``
            при срезе) и/или ``throttle``-применение — по каждой ЗАПРОШЕННОЙ под-секции.
        """
        from ...process_module.managers.telemetry_reload import (
            VALID_MODES,
            apply_telemetry_reconfigure,
            detect_throttle_caps,
            resolve_store_throttle,
        )

        args = _merge_cmd_args(data, kwargs)
        has_publish = "publish" in args
        has_throttle = "throttle" in args
        if not has_publish and not has_throttle:
            return {"success": False, "reason": "нужна хотя бы одна под-секция: publish и/или throttle"}

        # Task 1.1: режим применения (replace|merge) — общий для обеих плоскостей.
        # Прокидывается детям в publish-broadcast и в central-throttle apply. На проводе
        # присутствует ТОЛЬКО при merge (replace = дефолт → бит-в-бит прежний конверт).
        # Task 1.2 (замечание ревьюера): валидируем mode ЗДЕСЬ, ДО fan-out — broadcast
        # fire-and-forget (ошибку детей никто не соберёт), поэтому битый mode не должен
        # уйти детям и молча «похорониться». Явная ошибка вместо тихого no-op.
        mode = str(args.get("telemetry_mode", "replace"))
        if mode not in VALID_MODES:
            return {
                "success": False,
                "process": self.name,
                "mode": mode,
                "reason": f"неизвестный telemetry mode={mode!r} (ожидается {VALID_MODES}); секция НЕ применена",
            }

        result: dict[str, Any] = {"success": True, "process": self.name}

        # Task 1.4: адресация publish. Пусто/all/* → fan-out всем; имя процесса → адресно
        # одному ребёнку транзитом через PM (throttle-плоскость от target не зависит —
        # троттл оркестратор-глобален, см. блок has_throttle ниже).
        target = args.get("target")
        addressed = target not in (None, "", "all", "*")

        if has_publish:
            publish_payload: dict[str, Any] = {"publish": args["publish"]}
            if mode != "replace":
                publish_payload["telemetry_mode"] = mode
            if addressed:
                # Адресно ОДНОМУ ребёнку (Task 1.4): fire-and-forget, охват = 0/1.
                try:
                    delivered = self._send_child_command(target, "telemetry.reconfigure", publish_payload)
                except Exception as exc:  # noqa: BLE001 — отправка не роняет применение throttle
                    self._log_error(f"telemetry.broadcast: publish адресно target={target!r} упал: {exc}")
                    delivered = False
                targets = [target]
                reached = 1 if delivered else 0
            else:
                targets = self._live_child_names()
                try:
                    reached = self._broadcast_command("telemetry.reconfigure", publish_payload)
                except Exception as exc:  # noqa: BLE001 — рассылка не роняет применение throttle
                    self._log_error(f"telemetry.broadcast: publish fan-out упал: {exc}")
                    reached = 0
            result["publish"] = {
                "requested": True,
                "target_count": len(targets),
                "reached": int(reached),
                "targets": targets,
                # Полный охват = доставили всем адресатам (иначе сигнал наверх).
                "complete": int(reached) >= len(targets),
                # Ф4 Task 4.2 (plans/truth-holes-closure.md): ЧЕСТНОЕ имя того, что
                # измеряет reached. Путь fire-and-forget (сбор ответов детей дедлочил бы
                # message_processor), поэтому reached = «сообщение положено в очередь
                # адресата», а НЕ «gate перестроен». Читатель, принимавший reached за
                # применение, ошибался в пользу системы — теперь семантика объявлена
                # в самом ответе. Проверка применения — readback introspect.telemetry
                # (Task 4.1) / driver telemetry_set(verify=True).
                "semantics": "delivered",
            }
            self._log_info(f"telemetry.broadcast: publish → target={target!r} reached={reached}/{len(targets)}")
            # Task 3.2 + 3.4: правка пишется в ЖУРНАЛ (порядок записи = порядок доигрывания) —
            # иначе пересозданный ребёнок взял бы boot-конфиг, потеряв рантайм-правку
            # publisher-gate. Адресная и фан-аутная правки ложатся в ОДИН журнал, а не на два
            # уровня с приоритетом: у приёмника (ребёнка) модели уровней нет, у него есть
            # только порядок приёма — см. :meth:`_replay_telemetry_runtime_delta`.
            #
            # ADR-PMM-028 (Task 3.4): адресные правки переживают respawn своего адресата —
            # РАЗВОРОТ прежнего решения «адресные НЕ персистятся, они per-child, а не системный
            # runtime». Довод снят: per-child правка тоже переживает своего ребёнка (оператор
            # правил ЖИВУЮ систему, а respawn — деталь реализации, а не отмена его намерения);
            # живое репро 2026-08-16 показало, что после respawn ключ метрики исчезал из gate.
            if not addressed and args["publish"] is None:
                # Фан-аутный сброс «выключить gate у ВСЕХ» гасит журнал целиком, включая
                # адресные записи: пережив сброс, они воскресили бы gate у своих детей при
                # следующем respawn — то есть ровно то, что оператор только что выключил,
                # и только у части системы. ЗАПИСИ ПОСЛЕ СЕБЯ НЕ ОСТАВЛЯЕТ (контракт Task 3.2:
                # «сброс → доигрывать нечего»), и у этого есть названная цена — см. ADR-PMM-028,
                # раздел про ребёнка с boot-секцией telemetry.publish.
                self._telemetry_runtime_delta = None
            else:
                # Адресный publish=None — tombstone-ЗАПИСЬ, а не забвение: забыть значило бы
                # доиграть ребёнку одни лишь фан-аутные правки и воскресить gate, который
                # оператор выключил ИМЕННО У НЕГО (выживший сосед остался бы с gate off).
                self._record_telemetry_delta(target if addressed else None, args["publish"], mode)

        if has_throttle:
            try:
                applied = apply_telemetry_reconfigure(
                    {"throttle": args["throttle"]},
                    mode=mode,  # Task 1.1: merge → per-правило update/remove, replace → set_rules
                    heartbeat=None,  # publisher-gate детей идёт broadcast'ом (publish), не здесь
                    store_throttle=resolve_store_throttle(self),
                    log_info=getattr(self, "_log_info", None),
                )
                result["throttle"] = {"requested": True, "applied": bool(applied.get("throttle"))}
            except Exception as exc:  # noqa: BLE001 — ошибка throttle не должна терять уже совершённый publish-fan-out
                self._log_error(f"telemetry.broadcast: применение throttle упало: {exc}")
                result["throttle"] = {"requested": True, "applied": False, "error": str(exc)}

        if has_publish:
            # ADR-PM-017 (Task 1.3): «no silent caps». Если поднятие частоты метрики через
            # publisher уходит НИЖЕ действующего central-правила той же метрики — троттл
            # молча срезал бы его. Не режем тихо и не ослабляем страховку авто-магически:
            # возвращаем ЯВНЫЙ отчёт, чтобы инициатор увидел потолок и осознанно ослабил
            # central-правило (telemetry_set plane=throttle). Дефолт-троттл теперь мягче
            # публикатора (manager_setup), поэтому в дефолтном сценарии caps пуст и частота
            # реально растёт; флаг всплывает лишь при операторском строгом правиле.
            #
            # Ревью-фикс (#3): детектор зовётся ПОСЛЕ применения throttle-под-секции (блок
            # выше), а не до — иначе комбинированная команда {publish: raise, throttle: relax}
            # ловила бы ложноположительный cap по PRE-relax central-правилу (детектор читает
            # store_throttle.rules ЖИВЬЁМ — тот же объект, что мутирует _apply_throttle).
            caps = detect_throttle_caps(args["publish"], resolve_store_throttle(self))
            if caps:
                result["publish"]["capped_by_throttle"] = caps
                self._log_info(f"telemetry.broadcast: publish частично ограничен central-троттлом: {caps}")

        return result

    def _handle_process_command(self, msg: dict) -> None:
        """Обработчик Router-сообщений с command='process.command'.

        Извлекает вложенную команду из msg['data'], делегирует в CommandManager
        и отправляет ответ обратно через Router.

        Формат запроса::

            {
                "command": "process.command",
                "data": {
                    "cmd": "process.start",
                    "process_name": "camera_3",
                    "config": {...},            # опционально, для process.create
                    "correlation_id": "uuid"    # для сопоставления ответа
                }
            }

        Формат ответа (дженерик ``reply_to_request``, ADR-COMM-005)::

            {
                "type": "response",
                "command": "process.command.response",
                "request_id": "<correlation>",   # top-level (driver/инициатор)
                "success": True/False,
                "result": {...}                  # результат вложенной команды
            }
        """
        data = msg.get("data") or {}
        cmd = data.get("cmd", "")

        def reply(result: Any) -> None:
            # Ответ инициатору через дженерик reply_to_request (absorb bespoke-reply,
            # comm-system §9.4 / ADR-COMM-005). Корреляция — _extract_correlation_id:
            # top-level request_id (driver) → data.correlation_id (legacy-обёртка). No-op
            # без correlation (GUI fire-and-forget, паритет). Адресат — data.reply_to /
            # reply_to / sender. manages_own_reply=True у регистрации команды → kind-router
            # НЕ авто-reply'ит (иначе двойной ответ).
            if not self.router_manager:
                return
            try:
                self.router_manager.reply_to_request(
                    msg,
                    result,
                    success=self._process_command_success(result),
                    response_command="process.command.response",
                )
            except Exception as send_exc:
                self._log_error(f"Не удалось отправить process.command.response: {send_exc}")

        try:
            if not cmd:
                result = {"status": "error", "reason": "поле 'cmd' обязательно"}
            elif not self.command_manager:
                result = {"status": "error", "reason": "command_manager недоступен"}
            else:
                # Собираем внутреннее сообщение для CommandManager
                inner_msg: dict[str, Any] = {"command": cmd, "data": {}}
                # Задача 1.3g (поправка 92): отправитель и вход — с верха внешнего конверта, только str.
                # Одноимённые ключи data остаются в data и сюда не поднимаются.
                for envelope_key in ("sender", "origin"):
                    envelope_value = msg.get(envelope_key)
                    if isinstance(envelope_value, str):
                        inner_msg[envelope_key] = envelope_value
                # Пробрасываем все поля кроме служебных
                for key, value in data.items():
                    if key not in ("cmd", "correlation_id"):
                        inner_msg["data"][key] = value
                if cmd == "system.shutdown":
                    # Task 1.2a (ADR-PMM-041): инициатор стопа — отправитель конверта. Только этой команде:
                    # другие обработчики получают ``data`` как раньше. Ключ из ``data`` снаружи перекрыт.
                    sender = msg.get("sender")
                    inner_msg["data"][_SHUTDOWN_SENDER_KEY] = (
                        _EnvelopeSender(sender) if isinstance(sender, str) else None
                    )

                # Task 1.9b (D2): команда с исполнителем (L/T) отвечает через ``reply`` сама, позже,
                # с потока исполнителя; обёртка тогда не отвечает (``DEFERRED``).
                result = self.command_manager.handle_command(inner_msg, reply=reply)
                if result is DEFERRED:
                    return

        except Exception as exc:
            self._log_error(f"Router process.command ошибка при выполнении '{cmd}': {exc}")
            result = {"status": "error", "reason": str(exc)}

        reply(result)

    @staticmethod
    def _process_command_success(result: Any) -> bool:
        """Success ответа ``process.command.response``. Приоритет — явному self-report команды
        (``result["success"]``): PM-методы (``replace_blueprint``, lifecycle) кладут ``"error": None``
        даже на успехе, из-за чего эвристика ``"error" not in result`` ложно дала бы success=False
        (успешная горячая замена транслировалась бы как ошибка — ломает command-result-bridge
        «GUI узнаёт результат»). Эвристика остаётся фолбэком для результатов без явного ``"success"``."""
        if isinstance(result, dict):
            if "success" in result:
                return bool(result["success"])
            return "error" not in result and result.get("status") != "error"
        return True

    def _handle_critical_error(self, exc: Exception, context: str) -> None:
        """Логировать критическую ошибку через error_module и запустить shutdown."""
        error_manager = self._get_error_manager()
        if error_manager:
            error_manager.log_exception(
                exc,
                f"Critical error in ProcessManagerProcess.{context}",
                module="process_manager",
            )
        else:
            import traceback

            self._log_error(f"Critical error in {context}: {exc}")
            traceback.print_exc()
        self.shutdown()

    def _get_error_manager(self):
        """Получить ErrorManager из shared_resources если доступен."""
        if not self.shared_resources:
            return None
        try:
            process_data = self.shared_resources.get_process_data(self.name)
            if process_data and process_data.custom:
                return process_data.custom.get("error_manager")
        except Exception:  # nosec B110 — error_manager опционален, None безопасен
            pass
        return None

    def _create_processes_from_config(self, processes_config: dict[str, dict[str, Any]]) -> None:
        """Двухфазно: очереди для всех, затем create + start волнами по depends_on.

        Провал create → конфиг и provisioned-ресурсы (очереди/PSR) процесса
        откатываются: «призрак» (конфиг без Process-объекта) не должен
        попадать в ``_topology_current_names``/stop-фазу, а его очереди —
        в routing_map остальных детей.

        Ф5 3.9: если ``FW_DEPENDS_ON_BOOT_ORDER`` включён и хоть один процесс задал
        ``depends_on``, старт идёт волнами топосорта — перед каждой волной ждём
        self-reported ready её апстримов (``_wait_processes_ready``). Без depends_on
        (или флаг off / цикл) — одна плоская волна = прежнее поведение.
        """
        valid = [(n, c) for n, c in processes_config.items() if isinstance(c, dict) and c.get("class")]
        if not valid:
            return

        for name, proc_config in valid:
            self._process_configs[name] = copy.deepcopy(proc_config)
            if self.shared_resources:
                self.shared_resources.register_process(name, proc_config)

        self._boot_total = len(valid)  # N шкалы загрузки: процессы, прошедшие валидацию
        ordered_names = [n for n, _ in valid]
        config_by_name = {n: c for n, c in valid}
        waves = self._plan_boot_waves(ordered_names, config_by_name)

        started: set[str] = set()
        timeout_s = self._boot_ready_timeout()
        for wave_index, wave in enumerate(waves):
            if wave_index > 0 and timeout_s > 0:
                # Гейт: дождаться ready апстримов этой волны, реально стартовавших.
                upstreams = sorted(
                    {d for name in wave for d in (config_by_name[name].get("depends_on") or []) if d in started}
                )
                if upstreams:
                    ready = self._wait_processes_ready(upstreams, timeout_s, "boot-deps")
                    self._boot_progress_ready(ready)
                    # Не глотать сигнал: подтверждённо не-ready апстрим → зависимые
                    # волны стартуют ВСЁ РАВНО (boot не блокируем), но это должно быть
                    # видно на уровне гейта, а не тонуть в generic-warning примитива.
                    not_ready = sorted(n for n, ok in ready.items() if not ok)
                    if not_ready:
                        self._log_warning(
                            f"boot-deps: волна {wave_index} ({wave}) стартует при не-ready "
                            f"апстримах {not_ready} — зависимые могут не получить данные апстрима"
                        )
            for name in wave:
                if self._boot_create_and_start(config_by_name[name], name):
                    started.add(name)
                    self._boot_progress_started(len(started))

    def _boot_create_and_start(self, proc_config: dict[str, Any], name: str) -> bool:
        """Создать+стартовать один процесс на boot. ``True`` если реально стартован.

        Провал create → откат конфига и ресурсов (не «призрак»), ``False``.
        """
        priority = proc_config.get("priority", "normal")
        if self._process_registry.create_and_register(name, proc_config["class"], proc_config, priority):
            self._priority.register_priority(name, priority)
            process = self._process_registry.get_process_by_name(name)
            if process:
                process.start()
                self._mark_instance_started(name)
                self._priority.apply_priority(process)
                return True
            return False
        self._log_error(f"boot: создание '{name}' не удалось — конфиг и ресурсы откатываются (не призрак)")
        self._cleanup_process_resources(name)
        self._process_configs.pop(name, None)
        return False

    def _boot_ready_timeout(self) -> float:
        """Таймаут ожидания ready на boot (``boot_ready_timeout_s``, дефолт 5.0с; 0 → без ожидания)."""
        raw = self.get_config("boot_ready_timeout_s")
        return 5.0 if raw is None else float(raw)

    def _plan_boot_waves(self, ordered_names: list[str], config_by_name: dict[str, dict[str, Any]]) -> list[list[str]]:
        """Волны старта по ``depends_on`` (Ф5 3.9).

        Флаг ``FW_DEPENDS_ON_BOOT_ORDER`` off / нет зависимостей / цикл в графе →
        одна плоская волна (исходный порядок, прежнее поведение). Рёбра на
        несуществующий процесс или сам-на-себя — отброшены с WARNING (boot не рушим).
        """
        if not is_enabled("FW_DEPENDS_ON_BOOT_ORDER"):
            return [ordered_names]
        valid_set = set(ordered_names)
        deps_map: dict[str, list[str]] = {}
        any_deps = False
        for name in ordered_names:
            deps: list[str] = []
            for d in config_by_name[name].get("depends_on") or []:
                if d == name:
                    self._log_warning(f"boot: '{name}' depends_on сам на себя — ребро отброшено")
                elif d not in valid_set:
                    self._log_warning(f"boot: '{name}' depends_on '{d}' — нет такого процесса, ребро отброшено")
                elif d not in deps:
                    deps.append(d)
            if deps:
                any_deps = True
            deps_map[name] = deps
        if not any_deps:
            return [ordered_names]
        waves, had_cycle = self._compute_boot_waves(ordered_names, deps_map)
        if had_cycle:
            self._log_error("boot: цикл в depends_on — плоский старт (порядок не гарантирован)")
            return [ordered_names]
        self._log_info(f"boot: depends_on-порядок, волн {len(waves)} (размеры {[len(w) for w in waves]})")
        return waves

    @staticmethod
    def _compute_boot_waves(ordered_names: list[str], deps_map: dict[str, list[str]]) -> tuple[list[list[str]], bool]:
        """Топосорт (Kahn) на волны. Внутри волны — исходный порядок ``ordered_names``.

        ``deps_map`` — уже отфильтрован (рёбра только на валидные процессы, без self).
        Возвращает ``(waves, had_cycle)``: при цикле ``([], True)`` — вызывающий
        делает плоский фолбэк.
        """
        remaining = {n: set(deps_map.get(n, ())) for n in ordered_names}
        waves: list[list[str]] = []
        placed: set[str] = set()
        while remaining:
            wave = [n for n in ordered_names if n in remaining and not (remaining[n] - placed)]
            if not wave:
                return [], True  # ни один узел не разрешим → цикл
            waves.append(wave)
            for n in wave:
                del remaining[n]
            placed.update(wave)
        return waves, False

    def _publish_stop_summary(self, stop_results: dict[str, bool]) -> None:
        """Task 1.6 (ADR-PMM-033): ОДНА запись сводки стопа в стор наблюдаемости.

        Собирает ``ProcessRegistry.exit_report(name)`` по каждому имени из ``stop_results``
        (этот ``stop_all`` остановил именно их) и публикует ОДНИМ логом — WARNING при
        `released>0`/`buffered_dropped>0`/`reported=False` у кого-либо, иначе INFO.

        Зовётся из ``_stop_summary()`` — записи ``work/summary`` корня PM (Task 1.2a, ADR-PMM-036)
        ДО того, как ``_flush_observability()`` в ``transport`` снимет store-tap: логгер PM (и его tap
        в стор) ещё жив только на этом отрезке. Обёрнуто целиком — публикация сводки НЕ имеет права
        сорвать сам shutdown.

        ``extra["context"]["stop_summary"]``, не ``extra["stop_summary"]`` (поправка
        контракта 2026-09-25 по эскалации developer): ``ObservableMixin``/стор кладут
        структурные kwargs ЛЮБОЙ записи PM в ``extra.context`` — это не решение этой
        задачи, а существующее устройство ``StoreTapChannel`` (см. ADR-PMM-033).
        """
        try:
            summary = {name: self._process_registry.exit_report(name) for name in stop_results}
            bad_names = sorted(
                name
                for name, entry in summary.items()
                if entry.get("released", 0) > 0
                or entry.get("buffered_dropped", 0) > 0
                or entry.get("reported") is False
            )
            total_released = sum(entry.get("released", 0) for entry in summary.values())
            total_dropped = sum(entry.get("buffered_dropped", 0) for entry in summary.values())
            msg = f"stop summary: released={total_released}, buffered_dropped={total_dropped}, children={len(summary)}"
            if bad_names:
                msg += f", not reported/lost: {bad_names}"
            if bad_names:
                self._log_warning(msg, stop_summary=summary)
            else:
                self._log_info(msg, stop_summary=summary)
        except Exception as e:  # noqa: BLE001 — публикация сводки не имеет права сорвать shutdown
            self._log_error(f"shutdown: публикация сводки стопа упала: {e}")

    # ========================================================================
    # КОРЕНЬ PM (Task 1.2a, ADR-PMM-036)
    # ========================================================================

    def _root_budget(self, budget: dict) -> tuple[float, float]:
        """Корень PM: ``(pm_total_s, infra_s)`` (О6) — дети со сроком ``G`` и резервом эскалации.

        Task 1.11 (DESIGN 7): словарь раннера проходит через тот же потолок, что ``_budget()``.
        """
        budget = self._ceiled_budget(budget)
        return float(budget["pm_total_s"]), float(budget["infra_s"])

    def _ceiled_budget(self, base: dict) -> dict:
        """``stop_budget(G(g_att, C))`` из словаря ``base``; без потолка — ``base`` как есть (Task 1.11).

        Task 1.3 (ADR-PMM-043): при волне ``last`` пересчёт ВСЕГДА — ``stop_budget(G, has_last=True)``: словарь
        раннера ``last_wave_s`` не несёт.
        """
        ceiling = getattr(self, "_stop_window_ceiling_s", None)
        has_last = bool(getattr(self, "_has_last", False))
        graceful = float(base["pm_graceful_s"])
        if has_last:
            outer = graceful if ceiling is None else outer_graceful_s(graceful, ceiling)
            return stop_budget(outer, has_last=True)
        if ceiling is None:
            return base
        outer = outer_graceful_s(graceful, ceiling)
        return base if outer == graceful else stop_budget(outer)

    def _budget(self) -> dict:
        """Словарь ``stop_budget`` PM: ``stop_budget(G(g_att, C))`` (Task 1.11, DESIGN 7).

        ``g_att`` — ``pm_graceful_s`` словаря от раннера (иначе ``DEFAULT_STOP_BUDGET``), ``C`` —
        годный ``max_stop_window_s`` PM. Без потолка — словарь раннера как есть. Конфиг не перечитывается.
        """
        base = self._stop_budget if self._stop_budget is not None else self.DEFAULT_STOP_BUDGET
        return self._ceiled_budget(base)

    def _read_stop_window_ceiling(self) -> float | None:
        """``max_stop_window_s`` PM (Task 1.11, DESIGN 2): годный — число, иначе ``None`` (+ WARNING без значения)."""
        raw = self.get_config(MAX_STOP_WINDOW_KEY)
        if raw is None:
            return None
        ceiling = valid_window_s(raw)
        if ceiling is None:
            self._log_warning(
                f"{MAX_STOP_WINDOW_KEY} негоден (нужно конечное число секунд > 0) — потолок окон стопа не задан"
            )
        return ceiling

    def _own_work(self, work) -> None:
        """``work`` PM: ``summary`` (закрывается после детей, воркеров, watcher'ов и SSM — LIFO)."""
        super()._own_work(work)
        work.own(self._self_call("_stop_summary"), name="summary", kind="callable")

    def _own_work_late(self, work) -> None:
        """``work`` PM, поздние записи: область ``children`` (Task 1.1a, ADR-PMM-040).

        Регистрация после ``workers`` — закрытие раньше них (LIFO): ``message_processor``
        PM отвечает на команды всё окно остановки детей.
        """
        super()._own_work_late(work)
        self._children_stop = _ChildrenStop(self)
        # Task 1.3 (ADR-PMM-043): при волне ``last`` область длиннее на ``last_wave_s``: ``D − last_wave_s`` — прежнее
        # окно ``main``, предел фазы 3 = ``pm_total_s``. Без ``last`` ключа нет — срок прежний.
        budget = self._budget()
        budget_s = float(budget["pm_graceful_s"]) + float(budget.get("last_wave_s", 0.0))
        children = work.child("children", budget_s=budget_s, kill_reserve_s=KILL_RESERVE_S)
        children.own(self._children_stop, name="processes", kind="process")

    def _own_transport(self, transport) -> None:
        """``transport`` PM: ``backend_ctl``, затем ``console_close`` (закрытие обратное).

        Оба поздно связаны: канал и консоль PM создаются ПОСЛЕ ``super().initialize()``.
        backend_ctl закрывается ПОСЛЕ остановки детей (они в ``work``): ответ на
        ``system.shutdown`` уходит через этот сокет (Task 1.1 lifecycle-stop-ownership).
        """
        super()._own_transport(transport)
        transport.own(self._self_call("_close_backend_ctl"), name="backend_ctl", kind="callable")
        transport.own(self._self_call("_close_console"), name="console_close", kind="callable")

    def _close_backend_ctl(self) -> None:
        """Запись ``transport/backend_ctl``: PID-специфичное закрытие канала, без глобального kill."""
        teardown_backend_ctl_channel(
            getattr(self, "_backend_ctl_channel", None),
            getattr(self, "router_manager", None),
        )
        self._backend_ctl_channel = None

    def _close_console(self) -> None:
        """Запись ``transport/console_close``: консоль PM (``close_all`` или ``shutdown``)."""
        console = getattr(self, "_console_manager", None)
        if console is None:
            return
        if hasattr(console, "close_all"):
            console.close_all()
        elif hasattr(console, "shutdown"):
            console.shutdown()

    def _stop_summary(self) -> None:
        """Запись ``work/summary`` (ADR-PMM-033 п.4): итог детей — строка о выживших и сводка.

        Закрывается после области ``children`` (LIFO) и до ``transport``: store-tap PM ещё жив.
        """
        children = getattr(self, "_children_stop", None)
        result = children.result() if children is not None else {}
        survivors = sorted(n for n, ok in result.items() if not ok)
        if survivors:
            self._log_error(
                f"shutdown: дети ВЫЖИЛИ после остановки: {survivors} — смерть не подтверждена "
                f"(ручное вмешательство/утечка процессов)"
            )
        self._publish_stop_summary(result)

    def create_process(
        self,
        name: str,
        class_path: str,
        config: dict[str, Any] | None = None,
        priority: str = "normal",
    ):
        """Создать и зарегистрировать процесс.

        Конфиг пишется в ``_process_configs`` ТОЛЬКО после успешного
        создания — иначе остаётся «призрак» (конфиг без Process-объекта),
        который попадает в ``_topology_current_names`` и в stop-фазу switch.
        """
        if self._spawn_refused_after_system_stop("create_process", name):
            return None
        process = self._process_registry.create_and_register(name, class_path, config, priority)
        if process:
            merged = copy.deepcopy(config) if config else {}
            merged["class"] = class_path
            self._process_configs[name] = merged
            self._priority.register_priority(name, priority)
        return process

    def _spawn_refused_after_system_stop(self, what: str, name: str | None) -> bool:
        """ADR-PMM-030: после системного стопа PM не порождает детей — рождение сняло бы
        метку «читатель ушёл», поставленную на пути к выходу, и писатели зависли бы снова."""
        if not self._pm_stopping():
            return False
        self._log_warning(f"{what}({name or '*'}): отказ — системный стоп уже взведён")
        return True

    def start_process(self, process_name: str | None = None) -> bool:
        """Запустить процесс или все."""
        if self._spawn_refused_after_system_stop("start_process", process_name):
            return False
        if process_name:
            process = self._process_registry.get_process_by_name(process_name)
            if not process:
                return False
            if process.is_alive():
                self._log_warning(f"Процесс '{process_name}' уже запущен")
                return True
            # Нельзя стартовать процесс повторно (multiprocessing ограничение)
            if process.pid is not None:
                self._log_warning(
                    f"Процесс '{process_name}' уже был запущен ранее (pid={process.pid}), "
                    f"для перезапуска используйте process.restart"
                )
                return False
            process.start()
            self._mark_instance_started(process_name)
            self._priority.apply_priority(process)
            return True
        # Ф2 Task 2.1: отметку старта получают ТОЛЬКО реально стартовавшие.
        # start_all пропускает живых — если бы мы метили всех подряд, у живого
        # процесса started_at «омолаживался» бы без замены инстанса (pid тот же),
        # т.е. маркер врал бы ровно в ту сторону, против которой задача.
        was_dead = {p.name for p in self._process_registry.os_processes if not p.is_alive()}
        self._process_registry.start_all()
        for process in self._process_registry.os_processes:
            self._priority.apply_priority(process)
        # RS-2: boot-путь — опубликовать pid+config всех стартованных процессов.
        for process in self._process_registry.os_processes:
            if process.name in was_dead:
                self._mark_instance_started(process.name)
            self._publish_process_identity(process.name)
        return True

    def _stop_wait_idle(self, pause_s: float) -> None:
        """Пауза между проходами ожидания стопа ребёнка (Task 1.8, L-9, ADR-PMM-037).

        Выходящий ребёнок ждёт без срока, пока хвост его очереди кто-то прочитает; единственный
        читатель каналов PM — этот же поток, занятый ожиданием. Пока ждём, переносим входящее
        в буфер роутера (``pump_inbound``): без разбора и диспетчеризации — команды исполнит
        следующий ``receive()`` после возврата обработчика. Остаток паузы досыпаем. Не бросает.
        """
        end = time.monotonic() + pause_s
        router = self.router_manager
        if router is not None:
            try:
                router.pump_inbound()
            except Exception as exc:  # noqa: BLE001 — ожидание стопа не должно падать из-за вычерпывания
                if not self._stop_wait_pump_error_logged:
                    self._stop_wait_pump_error_logged = True
                    self._log_error(f"stop wait: pump_inbound не удался: {exc}")
        rest = end - time.monotonic()
        if rest > 0:
            time.sleep(rest)

    def stop_process(self, process_name: str | None = None, *, mark_reader_gone: bool = True) -> bool:
        """
        Остановить один процесс (per-process stop_event) или все.

        ``mark_reader_gone`` (ADR-PMM-030) — пробрасывается в реестр: подтверждённо мёртвым
        ставится метка «читатель ушёл». ``restart_process`` передаёт ``False``.

        Итог стопа (Task 1.10, D1) метод не возвращает и канал не трогает: его пишет реестр
        (``call_stop_outcome``), сбрасывают и читают ``_cmd_process_stop`` / ``_cmd_process_restart``.
        """
        if process_name:
            process = self._process_registry.get_process_by_name(process_name)
            if not process:
                return True
            if not process.is_alive():
                return True
            stop_timeout = float(self.get_config("stop_process_timeout") or 5.0)
            return self._process_registry.stop_one(process_name, stop_timeout, mark_reader_gone=mark_reader_gone)
        shutdown_timeout = stop_budget(self.get_config(SHUTDOWN_TIMEOUT_KEY))["pm_graceful_s"]
        self._process_registry.stop_all(timeout=shutdown_timeout, mark_reader_gone=mark_reader_gone)
        return True

    def restart_process(self, process_name: str) -> bool:
        """Перезапустить процесс: stop → снять с реестра → очереди → create → start.

        C-36 (ADR-PMM-054): новое воплощение получает СВЕЖИЕ очереди, соседям поднимается
        incarnation; выжившие сбрасывают стейл-ссылку и шлют через hub-relay PM.
        Откат — конфиг ``restart_reuse_queues: true``: очереди переиспользуются и
        дренируются; если замок чтения хотя бы одной занят без читателя, пересоздаются
        все очереди процесса. Что лежало в брошенных очередях, теряется.
        В конце — bump epoch + broadcast refresh (декларативная сверка снимка).
        """
        if self._spawn_refused_after_system_stop("restart_process", process_name):
            return False
        config = self._process_configs.get(process_name)
        if not config:
            self._log_error(f"No saved config for '{process_name}'")
            return False
        # Task 1.7c: с этого момента процесс «перезапускается» (pid прежнего воплощения запоминается до замены) —
        # лист и поздний heartbeat прежнего воплощения не допускают ``ack`` / START. Авто-рестарт монитора уже
        # поставил пометку при решении; повтор здесь идемпотентен (реестр ещё держит то же воплощение).
        mark = getattr(getattr(self, "_process_monitor", None), "mark_restarting", None)
        if callable(mark):
            mark(process_name)
        if process_name in self._run_expected_names():
            with self._run_lock:
                self._invalidate_consumers_locked()
        # fix-B3 (F4): у пометки два владельца исхода — успех (heartbeat нового pid) и провал (здесь): любой выход без
        # ``True`` (``stop_process`` ложь, воплощение не создано, исключение) снимает пометку, иначе живой процесс
        # остаётся «перезапускающимся» навсегда, а его heartbeat отбрасывается как чужой.
        replaced = False
        try:
            replaced = self._restart_process_replace(process_name, config)
            return replaced
        finally:
            unmark = getattr(getattr(self, "_process_monitor", None), "unmark_restarting", None)
            if not replaced and callable(unmark):
                unmark(process_name)

    def _restart_process_replace(self, process_name: str, config: dict[str, Any]) -> bool:
        """Замена воплощения после пометки ``mark_restarting``: stop -> снять с реестра -> create -> start -> ready."""
        # ADR-PMM-030: на стопе метку НЕ ставить — режим очередей решается ниже; при свежих
        # очередях брошенные метит ``_mark_abandoned_queues_gone`` (ADR-PMM-054).
        if not self.stop_process(process_name, mark_reader_gone=False):
            return False
        # A dead client cannot send its final unsubscribe. Retire only that
        # instance, before installing its successor under the same address.
        store = getattr(self, "_state_store_manager", None)
        if store is not None:
            store.subscription_manager.forget_process(process_name)
        self._process_registry.remove_process(process_name)

        # Ф3.5: старый инстанс мёртв → задетые wire-провода реально оборваны.
        # Помечаем broken ДО пересоздания — монитор публикует broken_wires ≠ 0
        # в это окно (honest-статус, acceptance). Re-issue ниже вернёт «active».
        if self._wire_reissue_enabled():
            self._mark_wires_broken_for(process_name)

        # C-36 (ADR-PMM-054): дефолт False — очереди убитого воплощения не переиспользуются.
        # ``restart_reuse_queues: true`` — откат к поведению Ф3.1.
        reuse_cfg = self.get_config("restart_reuse_queues")
        reuse_queues = False if reuse_cfg is None else bool(reuse_cfg)
        # Проба ДО register_process: в PSR ещё очереди убитого. Идёт в обоих режимах.
        stuck = self._probe_orphaned_read_locks(process_name, reuse_queues)
        if stuck and reuse_queues:
            # Переиспользованная очередь с занятым замком глуха навсегда. Incarnation одна на
            # процесс, поэтому свежими становятся ВСЕ его очереди.
            self._log_error(
                f"restart '{process_name}': restart_reuse_queues=true, но замок чтения {stuck} занят — "
                "очереди всего процесса пересоздаются (C-36)"
            )
            reuse_queues = False
        if not reuse_queues:
            # Брошенные очереди никто не прочтёт: метка ДО замены их в PSR PM.
            self._mark_abandoned_queues_gone(process_name)
        # C-36: старые объекты — чтобы после register_process отпустить заменённые (PM сам писал в них).
        try:
            old_queues = self._process_queues_snapshot(process_name)
        except Exception as exc:  # noqa: BLE001 — отпуск не роняет рестарт
            old_queues = {}
            self._log_warning(f"restart '{process_name}': брошенные очереди не отпущены: {exc!r}")
        ids_before = self._process_queue_ids(process_name)
        if self.shared_resources:
            self.shared_resources.register_process(process_name, config, reuse_queues=reuse_queues)
            # Task 1.8b: новое воплощение рождается со статусом нового воплощения (как boot и switch: запись PSR
            # создаётся с ``initializing``). Здесь запись переживает замену (очереди/metadata/custom), а
            # ``register_process`` существующей записи статус не трогает — без сброса воплощение наследует
            # ``crashed`` / ``unresponsive`` / ``stopped`` прежнего и супервизор пропускает его следующий сбой.
            self.shared_resources.process_state_registry.update_state(process_name, status="initializing")
            # Дренаж переиспользованных очередей: новый инстанс стартует чистым (свежие — пусты).
            self._drain_process_queues(process_name)
        ids_after = self._process_queue_ids(process_name)
        # C-36: отпуск ПОСЛЕ замены в PSR. До неё параллельный router.relay берёт из PSR старые объекты, и
        # закрытая очередь отвечала бы отказом; тип, который не пересоздался, остаётся рабочим. Без отпуска
        # выход PM ждал бы feeder брошенной очереди без срока.
        for qtype, q in old_queues.items():
            if qtype in ids_after and ids_after[qtype] != id(q):
                try:
                    retire_queue(q)
                except Exception as exc:  # noqa: BLE001 — отпуск не роняет рестарт
                    self._log_warning(f"restart '{process_name}': очередь '{qtype}' не отпущена: {exc!r}")
        unknown = sorted(qtype for qtype in old_queues if qtype not in ids_after)
        if unknown:
            self._log_warning(
                f"restart '{process_name}': очереди не отпущены: identity после замены неизвестна; типы: {unknown}"
            )

        # Identity очередей сменилась → соседи должны сбросить стейл-ссылки. Bump
        # ДО create_and_register (как в _topology_provision): create_and_register
        # захватывает routing_meta-снимок (_routing_meta_snapshot) в bundle нового
        # инстанса. Если бампить ПОСЛЕ create, инстанс рождается со СТЕЙЛ incarnation
        # и штампует её в исходящие → PM/соседи дропают его легитимные сообщения как
        # stale (fence false-positive, ADR-PMM-014). Порядок обязан совпадать с seed.
        if ids_before != ids_after:
            self._bump_incarnation(process_name)

        priority = config.get("priority", "normal")
        process = self._process_registry.create_and_register(process_name, config["class"], config, priority)
        if not process:
            self._log_error(f"Failed to recreate process '{process_name}'")
            return False
        process.start()
        self._mark_instance_started(process_name)
        # Ф2 Task 2.1: инкремент БЕЗУСЛОВНЫЙ — в отличие от _bump_incarnation выше,
        # который срабатывает только при смене identity очередей.
        # Именно этот счётчик + новый pid делают reuse-рестарт (откат) видимым в supervision.
        # Считает ЛЮБУЮ замену инстанса через restart_process, включая авто-рестарт
        # монитора (он приходит той же командой process.restart) — см. __init__.
        restarts = getattr(self, "_instance_restarts", None)
        if restarts is None:
            restarts = {}
            self._instance_restarts = restarts
        restarts[process_name] = restarts.get(process_name, 0) + 1
        self._priority.register_priority(process_name, priority)
        self._priority.apply_priority(process)
        # Ф3.2: дождаться self-reported ready пересозданного инстанса (тот же
        # барьер на один процесс). Свежий ready_event создан create_and_register;
        # старый (у прежнего инстанса) не мешает — это другой объект.
        raw_timeout = self.get_config("start_ready_timeout_s")
        restart_timeout = 0.5 if raw_timeout is None else float(raw_timeout)
        if restart_timeout > 0:
            self._wait_processes_ready([process_name], restart_timeout, "restart")
        # Ф3.5: инстанс готов принимать команды (после _wait_processes_ready) —
        # переигрываем wire.configure в него (путь B: GUI-провода). Ортогонально
        # epoch/ready Ф3.1/Ф3.2 — не трогает их инварианты. Путь A (generic
        # data-path) самовосстанавливается через refresh ниже.
        if self._wire_reissue_enabled():
            self._reissue_wires_for(process_name)
        # Обновить epoch и разослать refresh: incarnation выросла → выжившие сбросят стейл-
        # ссылку и пойдут через hub-relay; при reuse не менялась → оставят прежнюю очередь.
        self._bump_routing_epoch()
        self._broadcast_routing_refresh("process.restart")
        # RS-2: пересозданный инстанс имеет НОВЫЙ pid — обновить identity в state,
        # иначе в дереве навсегда остаётся pid мёртвого инстанса (нарушение инварианта).
        self._publish_process_identity(process_name)
        # Task 3.2: single-process respawn — доиграть runtime telemetry-дельту АДРЕСНО
        # пересозданному ребёнку (иначе он взял бы boot-конфиг, потеряв рантайм-правку
        # publisher-gate; тот же silent-loss, что закрыт для apply_topology).
        self._replay_telemetry_runtime_delta("process.restart", target=process_name)
        self._log_info(f"Process '{process_name}' restarted")
        return True

    def _send_worker_command(self, process_name: str, command: str) -> bool:
        """Отправить worker-команду процессу (pause/resume/etc).

        Проверяет что процесс существует и жив, отправляет IPC-команду.
        """
        process = self._process_registry.get_process_by_name(process_name)
        if not process:
            self._log_warning(f"{command}: процесс '{process_name}' не найден")
            return False
        if not process.is_alive():
            self._log_warning(f"{command}: процесс '{process_name}' не жив")
            return False
        cmd = {"type": "system", "command": command, "sender": self.name}
        try:
            self.send_message(process_name, cmd)
            self._log_info(f"Команда {command} отправлена процессу '{process_name}'")
            return True
        except Exception as exc:
            self._log_error(f"Не удалось отправить {command} процессу '{process_name}': {exc}")
            return False

    def pause_process(self, process_name: str) -> bool:
        """Поставить процесс на паузу через IPC-команду worker.pause_all."""
        return self._send_worker_command(process_name, "worker.pause_all")

    def resume_process(self, process_name: str) -> bool:
        """Возобновить процесс через IPC-команду worker.resume_all."""
        return self._send_worker_command(process_name, "worker.resume_all")

    def get_process_status(self, process_name: str | None = None) -> dict[str, Any]:
        """Статус процесса или всех."""
        if process_name:
            process = self._process_registry.get_process_by_name(process_name)
            if not process:
                return {}
            status = self._status.get_status_for_process(process)
            if self.shared_resources:
                process_data = self.shared_resources.get_process_data(process_name)
                if process_data:
                    status["state"] = process_data.to_dict() if hasattr(process_data, "to_dict") else {}
            return status
        return self._status.get_all_status()

    def get_all_processes_status(self) -> dict[str, dict[str, Any]]:
        """Статусы всех процессов."""
        return self._status.get_all_status()

    # -------------------------------------------------------------------------
    # Snapshot / current — хелперы для apply_topology и планировщика
    # -------------------------------------------------------------------------

    def _snapshot_processes(self) -> dict[str, dict]:
        """Вернуть deep-copy конфигов non-protected процессов (для rollback).

        Вынос инлайн-паттерна из ``replace_blueprint`` (``old_configs =
        copy.deepcopy(to_replace)``). Protected исключаются — их не нужно
        откатывать (они не трогаются при замене).
        """
        protected = self._get_protected_names()
        return copy.deepcopy({name: cfg for name, cfg in self._process_configs.items() if name not in protected})

    def _topology_current_names(self) -> set[str]:
        """Живые non-protected имена процессов (current_provider для планировщика).

        Источник истины «что снести» при switch: PM._process_configs
        минус protected. Нельзя брать из
        TopologyManager._current_topology — на первом switch она None
        (boot шёл дорогой A).
        """
        return set(self._process_configs) - self._get_protected_names()

    # -------------------------------------------------------------------------
    # apply_topology — транзакционная обёртка (Task 2.2)
    # -------------------------------------------------------------------------

    def apply_topology(self, blueprint: dict | None) -> dict:
        """Транзакционно применить топологию: snapshot → pause → apply → rollback-on-fail → resume.

        **Единственный владелец побочных эффектов** замены процессов.
        ``_cmd_topology_apply`` маршрутизирует сюда, а не напрямую
        в ``TopologyManager.apply`` — чтобы debounce, snapshot и rollback
        не обходились.

        Debounce (in-flight guard + cooldown) — единственная точка коалесинга.
        GUI вызывает через ``topology.apply`` (IPC) → ``_cmd_topology_apply`` → сюда.

        Args:
            blueprint: dict-представление топологии (или None → пустая).

        Returns:
            dict с ключами ``success``, ``rolled_back``, ``debounced``, ``error``
            и полями результата ``TopologyManager.apply``.
        """
        # --- Debounce: in-flight guard + cooldown (одна реализация, R6-G) ---
        debounced = self._topology_debounce_reject()
        if debounced is not None:
            return debounced

        # --- Проверка конфигурации ---
        if self._topology_manager is None:
            return {"success": False, "error": "TopologyManager not initialized"}
        if self._topology_manager._commands_fn is None:
            return {"success": False, "error": "topology not configured (no commands_fn)"}

        with self._run_lock:
            self._replace_in_progress = True
            self._invalidate_consumers_locked()
            self._consumers_since = time.time()
        # B-3 (RS-3): собираем неостановимые имена этого apply — поднимем в ответ
        # (согласованность с cleanup_failures/protected_conflicts). Обновляется в
        # _publish_unstoppable_alert (rollback/stop_all-fail) и чистится на успехе.
        self._last_unstoppable = []
        try:
            # Snapshot (non-protected) для rollback
            snapshot = self._snapshot_processes()

            # Ф3.5: switch сносит/пересоздаёт non-protected процессы → их
            # wire-провода на время замены оборваны. Помечаем broken ДО apply
            # (honest broken_wires в окне switch); success-ветка ниже переиграет
            # wire.configure в пересозданные инстансы и вернёт «active».
            # C-64: прежние статусы запоминаем ДО пометки — отказ до команд и
            # пустое переключение вернут их (процессы живы, провода не мертвы).
            wire_status_before = self._wire_statuses_for(snapshot)
            if self._wire_reissue_enabled():
                for _sname in snapshot:
                    self._mark_wires_broken_for(_sname)

            # Pause monitor
            monitor_was_running = getattr(self._process_monitor, "_monitoring", False)
            if monitor_was_running:
                try:
                    self._process_monitor.stop()
                except Exception as exc:
                    self._log_warning(f"apply_topology: ошибка остановки ProcessMonitor: {exc}")

            try:
                result = self._topology_manager.apply(blueprint or {})

                if not result.get("success"):
                    executed = result.get("results") or []
                    if executed:
                        # Часть команд исполнилась — откат тем же 5-фазным
                        # конвейером (stop живых → cleanup → provision →
                        # create → start, см. _rollback_to_snapshot)
                        self._rollback_to_snapshot(snapshot, executed, blueprint)
                    else:
                        # Провал ДО исполнения команд (валидация blueprint,
                        # BlueprintInvalid и т.п.) — топология НЕ тронута,
                        # старые процессы работают: откат не требуется.
                        # Прежний код здесь пересоздавал ЖИВЫЕ процессы
                        # поверх самих себя (дубли + зомби).
                        self._log_info(
                            "apply_topology: провал до исполнения команд — топология не тронута, откат не требуется"
                        )
                        # C-64: процессы живы, middleware в детях целы — пометка
                        # broken была ложной, вернуть прежние статусы проводов.
                        self._restore_wire_statuses(wire_status_before)
                    resp = {
                        "success": False,
                        "rolled_back": True,
                        **{k: v for k, v in result.items() if k != "success"},
                    }
                    # B-3: неостановимые имена этого rollback — в ответ (согласовано
                    # с cleanup_failures/protected_conflicts; retry на след. switch).
                    if self._last_unstoppable:
                        resp["unstoppable"] = list(self._last_unstoppable)
                    # Ф3.1: rollback тоже пересоздаёт очереди — разослать refresh.
                    epoch = self._refresh_after_topology("rollback", executed)
                    if epoch is not None:
                        resp["routing_epoch"] = epoch
                    return resp

                # C-64: успех без исполненных команд (diff без изменений) — процессы
                # не тронуты, пометка broken ложна: вернуть прежние статусы.
                if not result.get("results"):
                    self._restore_wire_statuses(wire_status_before)

                # Успех: readiness-барьер (Task 2.2) + ответ, совместимый с GUI
                ready = self._wait_started_ready(result.get("results") or [])
                # Ф3.5: пересозданные switch-ем процессы готовы → переиграть их
                # wire-провода (путь B). Провода, чьи endpoint'ы switch НЕ вернул,
                # остаются broken — это честный статус (монитор их учтёт).
                if self._wire_reissue_enabled():
                    for _rname in ready:
                        self._reissue_wires_for(_rname)
                response = {
                    "success": True,
                    "rolled_back": False,
                    "ready": ready,
                    **{k: v for k, v in result.items() if k != "success"},
                }
                not_ready = sorted(n for n, ok in ready.items() if not ok)
                if not_ready:
                    # Task 1.3b (shape 2): не исключение — readiness-барьер вернул
                    # список имён, объекта отказа нет. SubsystemStartFailed
                    # (её докстринг называет именно "initialize вернул отказ").
                    self.report_error(
                        SubsystemStartFailed("apply_topology: процессы умерли на старте (initialize-провал?)"),
                        context="process_manager.apply_topology.not_ready",
                        not_ready=not_ready,
                    )
                # B-4 (RS-2): cleanup-хвост доисполнился, но часть старых ресурсов не
                # освободилась — громко (не тихий WARNING) наверх и в ObservabilityHub
                # (self._log_error → logger_manager → store-tap → вкладка Наблюдаемость).
                cleanup_failures = result.get("cleanup_failures") or []
                if cleanup_failures:
                    failed_names = sorted(r.get("process_name", "?") for r in cleanup_failures if isinstance(r, dict))
                    # Task 1.3b (shape 2): cleanup_failures — данные из результата
                    # topology_manager.apply(), не исключение.
                    self.report_error(
                        SubsystemStartFailed(
                            "apply_topology: cleanup не подтверждён — ресурсы/state могли остаться (ghost-риск)"
                        ),
                        context="process_manager.apply_topology.cleanup",
                        failed_names=failed_names,
                    )
                # B-2 (RS-3): расхождение конфига protected-процесса между живым и
                # новым blueprint — switch НЕ «тихо успешен»: конфликты в ответе + громко.
                conflicts = self._collect_protected_conflicts()
                if conflicts:
                    response["protected_conflicts"] = conflicts
                    # Task 1.3b (shape 2): не исключение — расхождение конфига
                    # protected-процесса. SubsystemStartFailed её докстринг
                    # называет буквально этот случай: "конфигурация не сошлась".
                    self.report_error(
                        SubsystemStartFailed(
                            "apply_topology: protected-процессы с изменённым конфигом в новом рецепте — "
                            "protected не перезапускается, изменения НЕ применены (switch не тихо успешен)"
                        ),
                        context="process_manager.apply_topology.protected_conflicts",
                        conflicts=sorted(conflicts),
                    )
                # B-3 (RS-3): успешный switch без зависших — снять stale unstoppable-alert.
                self._publish_unstoppable_alert([])
                # Ф3.1: switch пересоздал очереди — bump epoch + broadcast refresh.
                epoch = self._refresh_after_topology("topology.apply", result.get("results") or [])
                if epoch is not None:
                    response["routing_epoch"] = epoch
                # Task 3.2: доиграть сохранённую runtime telemetry-дельту пересозданным
                # детям — runtime-состояние publisher-gate ≡ до свитча (не boot-дефолт).
                self._replay_telemetry_runtime_delta("topology.apply")
                # Task 5.12: наблюдаемость — НАОБОРОТ. Телеметрия доигрывается (её
                # runtime-дельта переживает switch намеренно), а слой сессии
                # наблюдаемости обнуляется: switch = новый конвейер = новая сессия.
                # Асимметрия осознанная — у телеметрии PM хранит дельту централизованно
                # и может её честно восстановить всем, а L3 живёт у каждого процесса
                # свой; «восстановить частично» дало бы лоскутное состояние.
                # R6-E: сброс сессии и слой нового рецепта — один конверт, одна
                # пересборка у ребёнка. Адрес берётся из конфига (его положил
                # ретаргет ДО сборки), а не приезжает вторым аргументом: при
                # прямом вызове `apply_topology` второй аргумент разошёлся бы с
                # тем, что реально записано в процессе.
                response["observability_session_reset"] = self._reset_observability_sessions(
                    "topology.apply",
                    recipe=self._recipe_layer_payload(blueprint),
                )
                return response

            except Exception as exc:
                # Task 1.3b: было _log_error + self.error_manager.track_error(...)
                # за hasattr/try-except-pass — тот же инцидент двумя коннекторами,
                # причём второй молча терялся при отсутствующем error_manager.
                # report_error — один вызов, деградирует безопасно сам (ObservableMixin).
                self.report_error(exc, context="process_manager.apply_topology.exception")
                # Состояние исполнения неизвестно (exception вне manager.apply,
                # который свои ошибки ловит сам) — консервативный полный откат:
                # stop живых → cleanup → пересоздание snapshot двухфазно.
                self._rollback_to_snapshot(snapshot, None, blueprint)
                # Ф3.1: rollback пере-провижинил snapshot (новые incarnation) —
                # разослать refresh, чтобы выжившие сверили снимок.
                self._bump_routing_epoch()
                self._broadcast_routing_refresh("rollback")
                exc_resp = {
                    "success": False,
                    "rolled_back": True,
                    "error": str(exc),
                }
                if self._last_unstoppable:
                    exc_resp["unstoppable"] = list(self._last_unstoppable)
                return exc_resp

            finally:
                self._resume_monitor(monitor_was_running)

        finally:
            with self._run_lock:
                self._replace_in_progress = False
                self._invalidate_consumers_locked()
            self._last_replace_ts = time.monotonic()

    def _wait_processes_ready(self, names: list[str], timeout_s: float, reason: str) -> dict[str, bool]:
        """Ф3.2: ждать self-reported ready указанных процессов (event + death-watch).

        Общий примитив барьеров switch и boot. Цикл poll 0.05с до дедлайна:

        - ready_event ребёнка выставлен → ``True`` **немедленно** (ранний выход,
          здоровый процесс больше НЕ ждёт весь settle-window — acceptance Ф3.2);
        - процесс ПОДТВЕРЖДЁННО умер (нет в реестре / ``not is_alive``) → ``False``;
        - иначе процесс остаётся в ``pending`` до дедлайна.

        На дедлайне живые-без-event → ``True`` с WARNING «фолбэк по liveness»
        (прежнее death-watch поведение; так же ведёт себя mock без ready_event —
        существующие тесты зелёные без правок ожиданий).

        Строгую готовность здесь ждать НЕЛЬЗЯ через IPC: и heartbeat, и
        ``topology.apply`` обрабатываются ОДНИМ message_processor-потоком —
        ожидание заблокировало бы само себя. ready_event живёт ВНЕ message-loop
        (mp.Event, inheritance при spawn) → дедлок исключён.

        Args:
            names: имена процессов, чью готовность ждать.
            timeout_s: дедлайн ожидания (секунды).
            reason: метка контекста для логов («switch» / «boot» / «restart»).

        Returns:
            ``{name: bool}`` — ``True`` готов (по event или liveness-фолбэку),
            ``False`` подтверждённо мёртв.
        """
        # Guard: mock-реестр может не иметь get_ready_event → чистый death-watch.
        get_ready_event = getattr(self._process_registry, "get_ready_event", None)

        ready: dict[str, bool] = {}
        pending = set(names)
        deadline = time.monotonic() + timeout_s
        # Task 1.9b (D4): системный стоп прерывает ожидание (исполнитель не держит стоп корня).
        while pending and time.monotonic() < deadline and not self._pm_stopping():
            for name in list(pending):
                event = get_ready_event(name) if get_ready_event is not None else None
                if event is not None and event.is_set():
                    ready[name] = True
                    pending.discard(name)
                    # Ф1.4: штатная готовность РВЁТ серию фолбэков. Без этого
                    # порог эскалации однажды берётся накопленным за жизнь
                    # процесса шумом и больше никогда не опускается — то есть
                    # «подряд» молча превращается в «всего», и WARNING снова
                    # звучит всегда, только с задержкой.
                    self._voices().reset_repeat(self._LIVENESS_FALLBACK_KEY)
                    self._log_info(f"{reason}: '{name}' ready via event")
                    continue
                proc = self._process_registry.get_process_by_name(name)
                if proc is None or not proc.is_alive():
                    ready[name] = False
                    pending.discard(name)
                    self._log_warning(f"{reason}: '{name}' умер до готовности → not-ready")
            if pending:
                time.sleep(0.05)
        stopping = self._pm_stopping()
        for name in pending:
            ready[name] = True  # пережил окно — считаем работающим
            if not stopping:  # прерванное системным стопом ожидание — не «фолбэк по liveness»
                self._voice_liveness_fallback(name, reason, timeout_s)
        return ready

    #: Ключ серии фолбэков готовности. Один на все процессы СОЗНАТЕЛЬНО: симптом,
    #: ради которого заведена эскалация, — «ready-event перестал приходить вообще»,
    #: а он общий. Ключ на имя процесса дал бы серию длины 1 у каждого, и порог не
    #: сработал бы никогда при поголовном отказе — то есть ровно в худшем случае.
    _LIVENESS_FALLBACK_KEY = "pm.ready.liveness_fallback"

    def _voice_liveness_fallback(self, name: str, reason: str, timeout_s: float) -> None:
        """Ф1.4 (m2): фолбэк готовности — INFO; WARNING только за серию подряд.

        Единичный фолбэк — НОРМА старта, а не отклонение: ready-event может не
        успеть при холодном импорте тяжёлого процесса, и процесс при этом жив
        (`is_alive()` проверен выше — иначе сюда бы не дошли). Безусловный
        WARNING на каждое имя делал старт постоянно «жёлтым» и обесценивал
        уровень: в списке WARNING-констант бута (ревью m2) эта строка была самой
        частой.

        Отклонение — СЕРИЯ подряд: когда фолбэк перестаёт быть единичным, ready
        не приходит системно, и это уже симптом. Порог — из конфига
        (``observability.voices.escalate_after_repeats``), не литерал; строго
        «больше порога», то есть при 3 громко говорит четвёртый подряд.

        Серия рвётся о любой штатный ready (см. вызывающего): считается именно
        «подряд», а не «всего за жизнь процесса», иначе порог однажды берётся
        накопленным шумом и больше никогда не опускается.
        """
        from ...logger_module.core.windowed_voice import escalate_after_repeats

        in_a_row = self._voices().note_repeat(self._LIVENESS_FALLBACK_KEY)
        text = (
            f"{reason}: '{name}' ready via liveness-fallback (event не получен за {timeout_s}s; "
            f"подряд таких: {in_a_row})"
        )
        if in_a_row > escalate_after_repeats():
            self._log_warning(text + " — ready-события не приходят системно, это уже не единичный случай")
        else:
            self._log_info(text)

    def _wait_boot_ready(self) -> None:
        """Ф3.2: boot-барьер — дождаться ready всех стартованных на boot детей.

        Вызывается в ``initialize()`` PM (initialize-поток, НЕ message_processor),
        ПЕРЕД тем как готовность будет объявлена в конце ``run()`` (B-1-1: сигнал
        ``system_ready_event`` взводит сам PM через ``_announce_ready``, а не эта
        фаза). Ждёт до ``boot_ready_timeout_s``
        (дефолт 5.0с; 0 → барьер выключен). По таймауту система стартует ВСЁ
        РАВНО (boot не блокировать навсегда) — не-ready логируются WARNING'ом.
        Медленный ребёнок (ML-веса) не ломает boot: liveness-фолбэк → ready.
        """
        timeout_s = self._boot_ready_timeout()
        if timeout_s <= 0:
            return
        names = [p.name for p in self._process_registry.os_processes]
        if not names:
            return
        ready = self._wait_processes_ready(names, timeout_s, "boot")
        self._boot_progress_ready(ready)
        not_ready = sorted(n for n, ok in ready.items() if not ok)
        if not_ready:
            self._log_warning(
                f"boot: процессы не сообщили ready за {timeout_s}s: {not_ready} — система стартует всё равно"
            )

    def _wait_started_ready(self, applied_results: list[dict]) -> dict[str, bool]:
        """Readiness-барьер после start-фазы switch: ready_event + death-watch.

        Ф3.2: ребёнок сам сигналит готовность (``ready_event`` после успешного
        ``initialize()``) — здоровый switch закрывается по факту, НЕ по таймеру.
        Ребёнок, упавший в ``initialize()``, выходит с exitcode 0 → death-watch
        ловит его как ``False`` (типовой случай: камера ещё занята предыдущим
        владельцем). Окно ``start_ready_timeout_s`` (дефолт 0.5с; 0 → выключен)
        остаётся фолбэком: медленный ребёнок, не успевший поставить event, но
        живой на дедлайне, считается работающим (WARNING).

        Строгую готовность (первый heartbeat) через IPC здесь ждать НЕЛЬЗЯ:
        heartbeat и ``topology.apply`` — один message_processor-поток; ready_event
        живёт вне message-loop (см. ``_wait_processes_ready``).

        Args:
            applied_results: ``result["results"]`` успешного TopologyManager.apply.

        Returns:
            ``{name: bool}`` по именам команд ``process.start`` (пустой dict —
            барьер выключен или нечего проверять).
        """
        started = [
            r.get("process_name", "")
            for r in applied_results
            if r.get("cmd") == "process.start" and r.get("success") and r.get("process_name")
        ]
        if not started:
            return {}
        # НЕ «or 0.5»: явный 0 в конфиге = барьер выключен, or съел бы его
        raw_timeout = self.get_config("start_ready_timeout_s")
        timeout_s = 0.5 if raw_timeout is None else float(raw_timeout)
        if timeout_s <= 0:
            return {}
        return self._wait_processes_ready(started, timeout_s, "switch")

    # -------------------------------------------------------------------------
    # Сиды TopologyManager — single-purpose методы (Task 2.0)
    #
    # Каждый метод мутирует РОВНО ОДНУ вещь. Wiring в _setup_topology_manager
    # делается в Task 2.2 — здесь только определения.
    # -------------------------------------------------------------------------

    def _topology_stop(self, name: str) -> bool:
        """Сид stop: остановить один процесс (halt).

        Делегирует в ``stop_process`` (per-process stop через stop_event).
        """
        return self.stop_process(name)

    def _topology_stop_all(self, names: list[str]) -> bool:
        """Сид stop_all: остановить несколько процессов ПАРАЛЛЕЛЬНО (bulk).

        Паритет дороги B: ``stop_many`` с одним общим таймаутом на все
        процессы, а не N×timeout последовательно. Без этого switch
        рецепта занимает N×5с (4 процесса → 20с вместо ~5с).

        Семантика «ensure stopped» (контракт stop_many): «нет в реестре /
        не был жив» — успех (идемпотентно); ``False`` только если процесс
        ПОДТВЕРЖДЁННО жив после эскалации stop_event → terminate → kill —
        тогда cleanup/provision небезопасны и switch обязан остановиться.
        """
        if not names:
            return True
        timeout = float(self.get_config("stop_process_timeout") or 5.0)
        results = self._process_registry.stop_many(list(names), timeout)
        failed = sorted(n for n in names if not results.get(n, False))
        if failed and self._pm_stopping():
            # Системный стоп прервал стоп (``stop_abort``, ADR-PMM-039 D4): имена не «зависли», их гасит корень.
            # Ни ERROR, ни alert «unstoppable»; ``False`` — операция не выполнена, откат не пересоздаёт.
            self._log_warning(f"topology stop_all: system stop: children handed to the root stop: {failed}")
            return False
        if failed:
            self._log_error(f"topology stop_all: остановка НЕ подтверждена для {failed}; карта результатов: {results}")
            # B-3 (RS-3): alert в state/hub — зависшие имена видны, retry на след. switch.
            self._publish_unstoppable_alert(failed)
            return False
        return True

    def _topology_cleanup(self, name: str) -> bool:
        """Сид cleanup: снять с реестра + освободить SHM + удалить конфиг.

        Единственная мутация: удаление процесса из реестра, освобождение
        его SHM-ресурсов и удаление записи из ``_process_configs``.

        Порядок обязателен: конфиг снимается ПЕРВЫМ, и только потом идёт
        cleanup (внутри которого — ``_delete_process_state``). Иначе между
        удалением поддерева и снятием конфига остаётся окно, в котором процесс
        ещё «известен» гейту топологии, и поздний ``state.set`` от умирающего
        инстанса воскрешает узел — ровно та гонка, ради которой гейт заведён.
        """
        self._process_configs.pop(name, None)
        self._cleanup_process_resources(name)
        return True

    def _topology_provision(self, name: str, proc_dict: dict) -> bool:
        """Сид provision: зарегистрировать очереди + аллоцировать SHM.

        Двухфазная регистрация (урок Task 7 / 5cd23192): очереди ВСЕХ
        процессов регистрируются ДО старта любого из них. SHM аллоцируется
        здесь же, в фазе provision, а НЕ при create.

        НЕ стартует процесс, НЕ создаёт экземпляр.
        """
        # Очереди
        if self.shared_resources:
            self.shared_resources.register_process(name, proc_dict)
            # Ф3.1: провижининг создаёт свежие очереди → новая incarnation
            # (выжившие соседи по расхождению сбросят стейл-ссылку на них).
            self._bump_incarnation(name)

        # SHM (если секция memory задана)
        memory = proc_dict.get("memory")
        if memory and self.shared_resources:
            mm = getattr(self.shared_resources, "memory_manager", None)
            if mm and hasattr(mm, "create_memory_dict"):
                try:
                    mem_names = {k: v for k, v in memory.items() if k != "coll"}
                    coll = memory.get("coll", 2)
                    if mem_names:
                        mm.create_memory_dict(name, mem_names, coll)
                except Exception as exc:
                    self._log_warning(f"topology_provision: SHM-аллокация для '{name}' не удалась: {exc}")
        return True

    def _topology_create(self, name: str, proc_dict: dict) -> bool:
        """Сид create: создать экземпляр процесса БЕЗ старта.

        Регистрирует процесс в ``ProcessRegistry``, применяет приоритет,
        сохраняет конфиг в ``_process_configs``.

        НЕ стартует процесс (это ``_topology_start``).
        НЕ аллоцирует SHM (это ``_topology_provision``).
        """
        class_path = proc_dict.get("class", "")
        priority = proc_dict.get("priority", "normal")
        process = self._process_registry.create_and_register(name, class_path, proc_dict, priority)
        if not process:
            return False
        self._priority.apply_priority(process)
        self._priority.register_priority(name, priority)
        self._process_configs[name] = copy.deepcopy(proc_dict)
        return True

    def _topology_start(self, name: str) -> bool:
        """Сид start: запустить ранее созданный процесс.

        Делегирует в ``start_process`` (находит в реестре, зовёт process.start).
        RS-2: после успешного старта публикует ОС-идентичность (pid + config
        нового рецепта) в StateStore — state сходится с ОС-реальностью.
        """
        started = self.start_process(name)
        if started:
            self._publish_process_identity(name)
        return started


def _takes_argument(fn: Any) -> bool:
    """Принимает ли ``fn`` позиционный аргумент (Task 1.3): двойники ``signalled_at()`` в тестах — без параметров.

    Проверка сигнатуры до вызова, а не ``except TypeError``: настоящий ``TypeError`` внутри геттера не скрывается.
    Сигнатуру не прочесть — ``True`` (вызов с аргументом, как у настоящей группы).
    """
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL) for p in params)


class _ChildrenStop:
    """Единственный Stoppable детей PM в области ``work/children`` (Task 1.2a, ADR-PMM-036).

    ``request_stop()`` СНАЧАЛА синхронно ставит монитор на паузу (срок ``infra_s``):
    иначе итерация в полёте перезапустила бы ребёнка, которому уже взвели ``stop_event``.
    Это осознанное исключение из «фаза 1 не блокирует» — ``cancel()`` PM ждёт ≤ ``infra_s``.
    Затем реестр читается ЗДЕСЬ, поздно (тесты и смена топологии подменяют его), и группе
    отдаётся фаза 1. Повтор — no-op.

    ``set_force_deadline(at)`` (``system.shutdown mode=force``, ADR-PMM-038) обрезает срок, который
    ``join_until`` отдаёт группе, до ``at`` — пока не было ``kill()``: фаза 3 области зовёт тот же
    ``join_until`` после ``kill()``, и там срок обрезаться не должен. Своего потока и своего kill нет.
    """

    #: Срок ``force`` (``time.monotonic()``); ``None`` — срок не ставился. Уровень класса — чтобы
    #: атрибут был у любого экземпляра, в том числе собранного в тестах через ``__new__``.
    _force_at: float | None = None
    #: ``kill()`` уже звали — срок ``force`` больше не применяется.
    _killed: bool = False
    #: Ожидание наблюдателя статуса (C-88) уже было — один раз на экземпляр, в том числе у ``__new__``-двойников.
    _linger_done: bool = False

    def __init__(self, pm: ProcessManagerProcess) -> None:
        self._pm = pm
        self._group: Any = None
        self._start_failed = False
        self._phase1_error: Exception | None = None
        self._lock = threading.Lock()

    def _start(self, deadline: float | None = None) -> Any:
        """Пауза монитора и сборка группы детей. ``deadline`` (``monotonic``) — общий срок с исполнителем
        (монитору остаток); без него — ``infra_s``, как раньше."""
        with self._lock:
            if self._group is not None or self._start_failed:
                return None
            pm = self._pm
            try:
                monitor = getattr(pm, "_process_monitor", None)
                if monitor is not None:
                    infra_s = float(pm._budget()["infra_s"])
                    budget = infra_s if deadline is None else max(0.0, deadline - time.monotonic())
                    monitor.stop(wait=True, timeout=budget)
                self._group = pm._process_registry.children_stop(mark_reader_gone=True)
                # Task 1.3 (ADR-PMM-043): слушатель волны last; двойник группы без метода — пропуск.
                setter = getattr(self._group, "set_wave_listener", None)
                if callable(setter):
                    setter(self._on_last_wave)
            except Exception as exc:
                # Одна попытка: повтор в join_until/фазе 3 не лечит и множит ошибки.
                self._start_failed = True
                pm._log_error(f"shutdown: не удалось начать остановку детей PM: {exc}")
                raise
            return self._group

    def request_stop(self) -> None:
        """Фаза 1. Исключение запоминается и один раз повторяется из ``join_until``: на пути раннера
        (``stop()`` → ``cancel()``) область не пишет ошибки фазы 1 в отчёт, на ``join_until`` пишет.

        Task 1.9b (D4, I1): СНАЧАЛА исполнитель операций жизненного цикла — флаг «PM гасится», снятие
        очереди и ожидание операции в полёте; потом монитор (остаток общего срока ``infra_s``) и дети.
        Ожидание здесь, а не в ``join_until``: область закрывает фазу 1 по ВСЕМ записям до фазы 2, и в
        ``join_until`` у ребёнка, которого ещё держит операция, было бы два владельца стопа.
        """
        pm = self._pm
        # Task 1.2a (ADR-PMM-041): фаза ``children`` объявлена ПЕРВОЙ — до флага «PM гасится», исполнителя
        # и паузы монитора (каждое до ``infra_s``). Стоп без команды (внешнее событие) — инициатор ``event``.
        self._announce_phase("children", begin=True)
        pm._children_stopping = True
        # Один срок на исполнитель и паузу монитора (монитору — остаток).
        deadline = time.monotonic() + float(pm._budget()["infra_s"])
        try:
            try:
                self._stop_lifecycle_executor(deadline)
            finally:
                # Стоп детей идёт всегда; BaseException пробрасывается после него.
                group = self._start(deadline)
                if group is not None:
                    group.request_stop()
        except Exception as exc:
            self._phase1_error = exc
            raise

    def _stop_lifecycle_executor(self, deadline: float) -> None:
        """Снять очередь исполнителя и дождаться операции в полёте до ``deadline`` (``monotonic``).

        С потока самого исполнителя — только ``request_stop`` (ждать себя нельзя). ``False`` от
        ``join_until`` — ERROR в лог: I1 условен, при ``False`` один владелец не гарантирован.
        """
        pm = self._pm
        executor = getattr(pm, "_lifecycle_executor", None)
        if executor is None:
            return
        try:
            executor.request_stop()
            manager = getattr(pm, "executor_manager", None)
            if manager is not None and manager.is_executor_thread("pm-lifecycle"):
                return
            if not executor.join_until(deadline):
                pm._log_error(
                    "shutdown: операция жизненного цикла не завершилась к сроку infra_s — "
                    "стоп ребёнка может идти параллельно со стопом корня"
                )
        except Exception as exc:  # noqa: BLE001 — стоп детей идёт всегда
            pm._log_error(f"shutdown: ожидание исполнителя жизненного цикла: {exc}")

    def set_force_deadline(self, at: float) -> bool:
        """Поставить срок ``force`` (абсолютный, ``time.monotonic()``). Первый вызов выигрывает:
        повтор срок не сдвигает и возвращает ``False``."""
        with self._lock:
            if self._force_at is not None:
                return False
            self._force_at = at
            return True

    def join_until(self, deadline: float) -> bool:
        """Дети остановлены к сроку? Ошибка фазы 1 — один раз повторяется здесь (попадёт в ``errors`` корня);
        реестр упал (группы нет) — ``False`` без исключения. Срок ``force`` (если стоит и ``kill()``
        ещё не звали) обрезает ``deadline`` — в том числе для группы, созданной здесь же.

        ``done`` ставится при ``True`` или после ``kill()`` (вызов фазы 3 — последний до закрытия
        message_processor; ``close()`` область зовёт только при ``True``)."""
        error, self._phase1_error = self._phase1_error, None
        if error is not None:
            raise error
        if self._group is None and not self._start_failed:
            self.request_stop()
        if self._group is None:
            # F1 (Task 1.2, ADR-PMM-042): группа не собралась, ``kill()`` уже звали — вызов фазы 3 последний,
            # ``done`` ставится здесь, иначе «после ``done`` ``null`` = PM не подтвердил» не исполнится.
            if self._killed:
                self._announce_phase("done")
                self._linger_for_status_observer(deadline)
            return False
        force_at = self._force_at
        if force_at is not None and not self._killed:
            deadline = min(deadline, force_at)
        stopped = self._group.join_until(deadline)
        if stopped or self._killed:
            # Task 1.2a: дети ушли — ``done`` в момент факта (до закрытия message_processor и стора).
            # После ``kill()`` этот вызов — последний ход области до закрытия message_processor
            # (``_finish_stoppable`` зовёт ``close()`` только при ``True``): выжившие получают ``done``
            # здесь, потребитель судит по ``alive``.
            self._announce_phase("done")
            self._linger_for_status_observer(deadline)
        return stopped

    def _on_last_wave(self, wave: str, deadline: float) -> None:
        """Слушатель волны (Task 1.3, ADR-PMM-043): сдвиг ``deadline_at`` на срок области, затем фаза ``last_wave``.

        Зовётся потоком группы сразу после сигнала ``last``, вне её лока. Сбой — ERROR, стоп идёт.
        """
        pm = self._pm
        try:
            pm._shift_system_stop_deadline(deadline)
        except Exception as exc:  # noqa: BLE001 — стоп детей идёт всегда
            pm._log_error(f"shutdown: срок волны {wave!r} не сдвинут: {exc}")
        self._announce_phase("last_wave")

    def signalled_at(self, name: str | None = None) -> float | None:
        """Момент сигнала стопа детям (``time.time()``) от группы реестра (Task 1.2); нет — ``None``.

        Task 1.3: ``name`` — момент сигнала волны имени; геттер двойника без параметров (сигнатура) — без имени.
        """
        getter = getattr(self._group, "signalled_at", None)
        if not callable(getter):
            return None
        value = getter(name) if _takes_argument(getter) else getter()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    def kill(self) -> None:
        # Флаг ДО делегирования: join_until фазы 3 после kill() получает срок как есть.
        self._killed = True
        if self._group is not None:
            self._group.kill()

    def close(self) -> None:
        try:
            if self._group is not None:
                self._group.close()
        finally:
            # Task 1.2a: запасной путь ``done`` (основной — ``join_until`` после ``kill()``). Уже ``done`` —
            # ни изменения, ни записи в стор.
            self._announce_phase("done")
            self._linger_for_status_observer(None)

    def _linger_for_status_observer(self, deadline: float | None) -> None:
        """Дать наблюдателю забрать снимок ``supervision.status`` с фазой ``done`` (C-88, ADR-PMM-045).

        Без неё последний итог ребёнка не доходит: ``done`` объявлен сразу после записи итога, область
        закрывает message_processor через ~1 мс, и ответ со снимком уже не отдаётся. Ждём, только если
        статус опрашивают прямо сейчас (последний ответ во время стопа моложе ``_STATUS_OBSERVER_FRESH_S``);
        иначе выход сразу — цена нулевая. Ждём событие «снимок с ``done`` отдан» не дольше
        ``min(_STATUS_LINGER_S, остаток срока)``; после него пауза ``_STATUS_FLUSH_S`` (ответ уходит
        потоком адаптера моста уже после возврата обработчика: это время, не гарантия доставки).
        ``deadline=None`` (путь ``close``) — только потолок. Один раз на экземпляр: флаг берётся
        независимо от результата. Лок PM не держим. Сбой — ERROR в лог, стоп идёт (принцип 5).
        """
        if self._linger_done:
            return
        self._linger_done = True
        pm = self._pm
        try:
            stamp = getattr(pm, "_status_served_during_stop_at", None)
            if stamp is None or time.monotonic() - stamp > _STATUS_OBSERVER_FRESH_S:
                return
            wait_s = _STATUS_LINGER_S
            if deadline is not None:
                wait_s = min(wait_s, max(0.0, deadline - time.monotonic()))
            if wait_s <= 0.0 or not pm._status_done_served_event.wait(wait_s):
                return
            flush_s = _STATUS_FLUSH_S
            if deadline is not None:
                flush_s = min(flush_s, max(0.0, deadline - time.monotonic()))
            if flush_s > 0.0:
                time.sleep(flush_s)
        except Exception as exc:  # noqa: BLE001 — стоп детей идёт всегда
            pm._log_error(f"shutdown: ожидание наблюдателя supervision.status: {exc}")

    def _announce_phase(self, phase: str, *, begin: bool = False) -> None:
        """Фаза хода стопа PM + публикация в стор. Сбой не ломает стоп детей (ERROR в лог)."""
        pm = self._pm
        try:
            if begin:
                pm._begin_system_stop("graceful", "event", None)
            pm._set_system_stop_phase(phase)
            pm._publish_system_stop()
        except Exception as exc:  # noqa: BLE001 — стоп детей идёт всегда
            pm._log_error(f"shutdown: фаза стопа {phase!r} не объявлена: {exc}")

    def result(self) -> dict[str, bool]:
        return self._group.result() if self._group is not None else {}


# Потолки очереди ``pm-lifecycle`` (вердикт CTO по L/T, ADR-PMM-039 D2/I5). Один FIFO, ёмкость раздельная:
# ``max_pending = _L_CAP + _T_CAP``; T сверх ``_T_CAP`` отказывает шлюз, поэтому поток T не вытесняет L.
# ``_T_CAP = 64`` — ОЦЕНКА до замера S3 на стенде (число — владельцу), не вывод из измерения.
_L_CAP = 64
_T_CAP = 64


class _LifecycleSubmit:
    """Считающий адаптер ``OrderedExecutor.submit`` над исполнителем ``pm-lifecycle`` (Task 1.9b, D1).

    Класс L регистрируется с ним (``executor="pm-lifecycle-submit"``). Считает операции в переходе:
    ``+1`` по каждой цели до подачи, ``-1`` в ``finally`` вокруг ``reply`` (в том числе на отказах —
    исполнитель зовёт ``reply`` ровно раз). Счётчики — под ``_routing_lock`` PM (только арифметика).
    Объект, а не метод: ``ExecutorManager.register`` и ``CommandManager`` требуют вызываемый ``submit``.
    """

    name = "pm-lifecycle-submit"

    def __init__(self, pm: ProcessManagerProcess, executor: Any) -> None:
        self._pm = pm
        self._executor = executor
        self._count_all = 0
        self._count: dict[str, int] = {}

    def _shift(self, key: frozenset[str] | None, delta: int) -> None:
        with self._pm._routing_lock:
            if key is None:
                self._count_all += delta
                return
            for name in key:
                value = self._count.get(name, 0) + delta
                if value > 0:
                    self._count[name] = value
                else:
                    self._count.pop(name, None)

    def in_transition(self, name: str) -> bool:
        with self._pm._routing_lock:
            return self._count_all > 0 or self._count.get(name, 0) > 0

    def busy(self) -> bool:
        with self._pm._routing_lock:
            return self._count_all > 0 or bool(self._count)

    def submit(self, action, key, reply, *, inline_if_idle: bool = False) -> bool:
        if key is not None:
            key = frozenset(key)
        self._shift(key, +1)
        released = [False]

        def release() -> None:
            # Ровно один раз: и на ответе исполнителя, и на сбое самой подачи.
            if not released[0]:
                released[0] = True
                self._shift(key, -1)

        def counted_reply(result: Any) -> None:
            try:
                reply(result)
            finally:
                release()

        try:
            return self._executor.submit(action, key, counted_reply, inline_if_idle=inline_if_idle)
        except BaseException:
            release()
            raise


class _TransitionGate:
    """Адаптер класса T (Task 1.9b, D1/D2): исполнитель — только если цель в переходе.

    Цель в переходе (``key`` — её имя; ``key=None`` — идёт любая операция жизненного цикла) → подача в
    ``_LifecycleSubmit`` (исполнится после перехода). Иначе ``action()`` и ``reply`` на вызывающем
    потоке, возврат ``False`` (ADR-CMD-006 это допускает). Развилка здесь, не в обработчике.

    Свой счётчик отложенных T (отдельно от счётчиков перехода ``_LifecycleSubmit``): проверка и ``+1`` под
    ``_routing_lock`` до подачи, ``-1`` в ``finally`` вокруг ``reply`` (и на отказе исполнителя, и на исключении).
    Сверх ``t_cap`` — ``executor_busy`` из шлюза тем же ``reply``: поток T не занимает места L (ADR-PMM-039, I5).
    Строку WARNING пишет ``CommandManager`` — шлюз свою не добавляет.
    """

    name = "pm-transition-gate"

    def __init__(self, pm: ProcessManagerProcess, lifecycle_submit: _LifecycleSubmit, *, t_cap: int = _T_CAP) -> None:
        self._pm = pm
        self._lifecycle_submit = lifecycle_submit
        self._t_cap = t_cap
        self._t_pending = 0

    def t_pending(self) -> int:
        with self._pm._routing_lock:
            return self._t_pending

    def _reserve(self) -> bool:
        """Check-and-increment под одним локом: место T есть → занято."""
        with self._pm._routing_lock:
            if self._t_pending >= self._t_cap:
                return False
            self._t_pending += 1
            return True

    def _release(self) -> None:
        with self._pm._routing_lock:
            self._t_pending -= 1

    def _reply_safely(self, reply, result: Any) -> None:
        try:
            reply(result)
        except Exception as exc:  # noqa: BLE001 — сбой ответа не должен ронять приёмный поток
            self._pm._log_error(f"transition-gate: reply упал: {exc}")

    def _defer(self, action, key, reply) -> bool:
        if not self._reserve():
            self._reply_safely(reply, {"success": False, "error": "executor_busy"})
            return False
        released = [False]

        def release() -> None:
            # Ровно один раз: и на ответе исполнителя, и на сбое самой подачи.
            if not released[0]:
                released[0] = True
                self._release()

        def counted_reply(result: Any) -> None:
            try:
                reply(result)
            finally:
                release()

        try:
            return self._lifecycle_submit.submit(action, key, counted_reply)
        except BaseException:
            release()
            raise

    def submit(self, action, key, reply, *, inline_if_idle: bool = False) -> bool:
        submit = self._lifecycle_submit
        busy = submit.busy() if key is None else any(submit.in_transition(name) for name in key)
        if busy:
            return self._defer(action, key, reply)
        try:
            result = action()
        except Exception as exc:  # noqa: BLE001 — тот же конверт, что у исполнителя
            result = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
        self._reply_safely(reply, result)
        return False
