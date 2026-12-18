"""
ProcessRegistry — реестр процессов ОС + lifecycle + создание.

Per-process stop_event: остановка одного процесса не трогает остальные.
"""

import math
import os
import threading
import time
from uuid import uuid4
from typing import Any, Callable, Dict, List, Optional

from multiprocessing import Event, Process, RawArray

from .bundle_contract import build_bundle
from .child_process_stop import ChildProcessStop
from .stop_budget import (
    DEFAULT_SHUTDOWN_TIMEOUT_S,
    KILL_RESERVE_S,
    LAST_WAVE_S,
    MAX_STOP_WINDOW_KEY,
    STOP_WAVE_KEY,
    STOP_WAVE_LAST,
    STOP_WAVE_MAIN,
    STOP_WINDOW_KEY,
    stop_budget,
    valid_window_s,
)
from ..runner import run_process_function
from ...base_manager import open_scope
from ...shared_resources_module.queues.core.reader_gone import set_reader_gone

# Task 1.10 (D1/D3): итоги стопа, при которых смерть ребёнка подтверждена.
_CONFIRMED_OUTCOMES = frozenset({"exited", "terminated", "killed"})
# Task 1.2 (ADR-PMM-042): ранг итога стопа. Писателей два (``_stop_many`` и группа корня), порядок их записей
# не гарантирован: новый итог пишется, только если его ранг >= сохранённого.
_OUTCOME_RANK = {"handed_over": 1, "survived": 2, "exited": 3, "terminated": 4, "killed": 5}

# Окна эскалации стопа детей (STOP_POLL_S, TERMINATE_GRACE_S, KILL_CONFIRM_S) и формула
# бюджета живут в ``core/stop_budget.py`` (Task 1.1, ADR-PMM-035): реестр, спавнер и
# ребёнок читают одни числа.


class ProcessRegistry:
    """Реестр процессов ОС: хранение + lifecycle + создание."""

    def __init__(
        self,
        logger=None,
        queue_registry=None,
        config_manager=None,
        shared_resources=None,
        system_stop_event: Optional[Event] = None,
        routing_meta_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        system_ready_event: Optional[Event] = None,
        child_stop_budget: Optional[Dict[str, float]] = None,
        max_stop_window_s: float | None = None,
        run_event: Optional[Event] = None,
        run_active: Optional[
            Event
        ] = None,  # ``Event`` тут — функция multiprocessing: ``Event | None`` падает при импорте
        consumers_ready_event: Optional[Event] = None,
    ) -> None:
        self.logger = logger
        # Task 1.1 (ADR-PMM-035): словарь ``stop_budget(shutdown_timeout PM)`` — каждый ребёнок
        # получает его копию в конфиге под ключом ``stop_budget`` (явный ключ процесса сильнее).
        # Только числа: объекты стопа не пиклятся и в конфиг не едут.
        self._child_stop_budget: Optional[Dict[str, float]] = (
            dict(child_stop_budget) if child_stop_budget is not None else None
        )
        # Task 1.11: потолок окон ``stop_window_s`` (``C``); не задан или негоден — ``g`` системного стопа.
        ceiling = valid_window_s(max_stop_window_s)
        self._stop_window_ceiling_s: float = ceiling if ceiling is not None else self._system_window_s()
        # Task 1.11: карта ``{имя: w_i}`` — окно воплощения после проверки и потолка; только имена с ключом.
        self._stop_windows: Dict[str, float] = {}
        # Task 1.3 (ADR-PMM-043): волна системного стопа воплощения ``{имя: "main" | "last"}``.
        self._stop_waves: dict[str, str] = {}
        # Task 1.8 (L-9, ADR-PMM-037): чем ждать между проходами опроса остановки детей.
        # None — ``time.sleep``; PM ставит сюда «вычерпать свои каналы и доспать остаток», чтобы
        # выходящий ребёнок не ждал без срока, пока PM прочитает хвост его очереди.
        self.stop_wait_idle: Optional[Callable[[float], None]] = None
        # Task 1.9b (D4, I1): «системный стоп идёт» — прерывает ожидание стопа во временной области
        # ``_stop_many`` (стоп ребёнка по одному). Группа корня (``_ChildrenGroupStop``) его НЕ получает:
        # она и есть стоп после прерывания. None — не прерывается.
        self.stop_abort: Callable[[], bool] | None = None
        self.queue_registry = queue_registry
        self.config_manager = config_manager
        self.shared_resources = shared_resources
        self.os_processes: List[Process] = []
        self._stop_events: Dict[str, Event] = {}
        # Ф3.2 (self-reported ready): per-process mp.Event готовности. PM создаёт
        # event при спавне, кладёт его в bundle custom (inheritance при spawn, как
        # stop_event) и хранит ссылку у себя. Ребёнок ставит event сразу после
        # успешного initialize() → барьер PM видит готовность НЕМЕДЛЕННО, не
        # message-loop'ом (дедлок message_processor исключён). См. DECISIONS.md.
        self._ready_events: Dict[str, Event] = {}
        # Task 1.6 (ADR-PMM-033): слот разделяемой памяти на ВОПЛОЩЕНИЕ — итог хука
        # выхода ребёнка (release_queues_at_exit) для PM. Свежий на каждый (пере)спавн,
        # как и ready_event: старый инстанс не может подложить отчёт новому.
        self._exit_reports: Dict[str, Any] = {}
        # Task 1.10 (D3): итог последнего стопа ТЕКУЩЕГО воплощения по имени (D1: exited | terminated |
        # killed | handed_over | survived). Пишет только ``_record_stop_outcome`` (Task 1.2: ``_stop_many`` и группа
        # корня, правило ранга); ``add_process`` того же имени сбрасывает. Читатель ``stop_outcome()`` — без лока.
        self._stop_outcomes: Dict[str, str] = {}
        # Листовой лок записи итога (Task 1.2, ADR-PMM-042): под ним только проверка ранга и запись.
        self._stop_outcome_lock = threading.Lock()
        # Единственный канал итога стопа ДЛЯ ОТВЕТА PM (Task 1.10, D4): итоги ТЕКУЩЕГО вызова ``_stop_many``
        # на этом потоке. Отличает «стоп прошёл и записал итог» от «имя не дошло до ChildProcessStop» (запись
        # ``_stop_outcomes`` тогда от прошлого стопа). Поток исполнителя переиспользуется, поэтому читатель
        # сбрасывает канал ДО вызова (``reset_call_stop_outcomes``). ``add_process`` канал не трогает. Без лока.
        self._stop_call = threading.local()
        # ОБЩИЙ system-wide stop: кладётся в bundle КАЖДОГО ребёнка → его lifecycle
        # наблюдает общий event наравне со своим per-process stop_event.
        self._system_stop_event: Optional[Event] = system_stop_event
        # Task 5.4 (ADR-PMM-034): событие готовности системы — его взводит ТОЛЬКО PM
        # (_announce_ready). Ребёнок получает то же событие и только читает: источники
        # (SourceProducer) ждут его перед первым produce(). Едет Process-kwargs
        # (inheritance при spawn), не в bundle custom и не позиционно.
        self._system_ready_event: Optional[Event] = system_ready_event
        # Task 1.1 (system-run-state): событие работы системы — взводит и снимает ТОЛЬКО PM
        # (``_run_apply``). Ребёнок его только читает (``SourceProducer``). Тот же путь, что
        # у ``system_ready_event``: Process-kwargs (inheritance при spawn), не bundle custom.
        self._run_event: Optional[Event] = run_event
        # Task 2.7d (ADR-PMM-051): флаг запрета команд плагина «``running`` и нет хода стопа» — пишет ТОЛЬКО PM
        # (``_run_active_sync_locked``), ребёнок читает (обёртка ``run_locked_commands``). Путь ``run_event``.
        self._run_active: Optional[Event] = run_active
        # H11: разрешение захвата по готовности потребителей. Пишет только PM.
        self._consumers_ready_event: Optional[Event] = consumers_ready_event
        # Ф3.1 (routing-epoch): поставщик routing_meta для bundle нового ребёнка
        # ({"epoch": N, "incarnations": {...}}). None → пустой meta (совместимость).
        self._routing_meta_fn: Optional[Callable[[], Dict[str, Any]]] = routing_meta_fn
        self.document_channels: Optional[Callable[[], dict]] = None
        self._inspection_epochs: dict[str, str] = {}
        self._issued_sources: set[str] = set()

    def add_process(self, process: Process) -> None:
        self.os_processes.append(process)
        # Новое воплощение — итога стопа у него ещё нет (двойники без ``name`` терпим).
        name = getattr(process, "name", None)
        if name is not None:
            with self._stop_outcome_lock:
                self._stop_outcomes.pop(name, None)

    def _record_stop_outcome(self, name: str, outcome: str) -> None:
        """Единственный писатель итога стопа (Task 1.2, ADR-PMM-042): пишет, если ранг нового >= сохранённого.

        Зовётся из ``ChildProcessStop._confirm`` (колбэк ``on_outcome``) обоих путей, из цикла ``_stop_many``
        и из группы корня (``exited`` умершему до стопа, ``survived`` после ``kill()`` и срока). Не ждёт.
        """
        rank = _OUTCOME_RANK.get(outcome, 0)
        with self._stop_outcome_lock:
            current = self._stop_outcomes.get(name)
            if current is not None and _OUTCOME_RANK.get(current, 0) > rank:
                return
            self._stop_outcomes[name] = outcome

    def stop_window_s(self, name: str) -> float:
        """Окно стопа имени (Task 1.11): ``stop_window_s`` воплощения, иначе ``g`` системного стопа (Task 1.2)."""
        return self._stop_windows.get(name, self._system_window_s())

    def stop_wave(self, name: str) -> str:
        """Волна системного стопа имени (Task 1.3, ADR-PMM-043): ``"main"`` (по умолчанию) или ``"last"``."""
        return self._stop_waves.get(name, STOP_WAVE_MAIN)

    def stop_outcome(self, name: str) -> str | None:
        """Итог последнего стопа текущего воплощения ``name`` (D1) или ``None`` — не стопался."""
        return self._stop_outcomes.get(name)

    def reset_call_stop_outcomes(self) -> None:
        """Сбросить канал итога вызова на этом потоке: читатель зовёт ДО стопа и читает после."""
        self._stop_call.outcomes = {}

    def call_stop_outcome(self, name: str) -> str | None:
        """Итог ``name`` в последнем ``_stop_many`` ЭТОГО потока; ``None`` — имя до ребёнка не дошло."""
        return getattr(self._stop_call, "outcomes", {}).get(name)

    def get_process_by_name(self, name: str) -> Optional[Process]:
        for p in self.os_processes:
            if p.name == name:
                return p
        return None

    def _system_window_s(self) -> float:
        """Окно имени без ключа на системном стопе (``g``): ``pm_graceful_s`` бюджета ребёнка, иначе 5,0."""
        budget = self._child_stop_budget
        if budget is not None:
            value = valid_window_s(budget.get("pm_graceful_s"))
            if value is not None:
                return value
        return DEFAULT_SHUTDOWN_TIMEOUT_S

    def _register_stop_window(self, name: str, process_config: Dict[str, Any]) -> float | None:
        """Окно воплощения из ``stop_window_s`` (Task 1.11, DESIGN 2–4): проверка, потолок, запись в карту.

        Негодное значение — ключа нет (WARNING без значения); выше потолка — потолок (WARNING с числами).
        Не бросает: ошибка конфига не роняет создание процесса.
        """
        self._stop_windows.pop(name, None)
        if STOP_WINDOW_KEY not in process_config:
            return None
        window = valid_window_s(process_config.get(STOP_WINDOW_KEY))
        if window is None:
            if self.logger:
                self.logger._log_warning(
                    f"{STOP_WINDOW_KEY} процесса '{name}' негоден (нужно конечное число секунд > 0) — "
                    f"ключ проигнорирован, окно стопа по умолчанию"
                )
            return None
        ceiling = self._stop_window_ceiling_s
        if window > ceiling:
            if self.logger:
                self.logger._log_warning(
                    f"{STOP_WINDOW_KEY} процесса '{name}' = {window} выше потолка "
                    f"{MAX_STOP_WINDOW_KEY} = {ceiling} — окно обрезано до {ceiling}"
                )
            window = ceiling
        self._stop_windows[name] = window
        return window

    def _register_stop_wave(self, name: str, process_config: dict[str, Any]) -> str:
        """Волна воплощения из ``stop_wave`` (Task 1.3, ADR-PMM-043): годно ровно ``"main"`` или ``"last"``.

        Нет ключа или ``None`` — ``main``. Негодное значение — WARNING без значения, процесс в ``main``.
        Не бросает: ошибка конфига не роняет создание процесса (принцип 5). Запись одна, без ``pop``: читатель
        ``stop_wave(name)`` (группа корня) не видит окна «ключа нет» при пересоздании воплощения.
        """
        raw = process_config.get(STOP_WAVE_KEY)
        if raw is None:
            wave = STOP_WAVE_MAIN
        elif isinstance(raw, str) and raw in (STOP_WAVE_MAIN, STOP_WAVE_LAST):
            wave = raw
        else:
            wave = STOP_WAVE_MAIN
            if self.logger:
                self.logger._log_warning(f"{STOP_WAVE_KEY} процесса '{name}' негоден — волна {STOP_WAVE_MAIN}")
        self._stop_waves[name] = wave
        return wave

    def _group_windows(
        self, names: List[str], default_window_s: float, *, force: bool = False
    ) -> Dict[str, float] | None:
        """``windows_s`` группы: все имена, если хоть у одного есть ключ; иначе ``None`` (прежний путь).

        ``force=True`` — карта по всем именам и без ключей (область ``children`` считается от ``G``,
        имя без ключа обязано получить ``g``, а не дожить до ``G``).
        """
        windows = self._stop_windows
        if not force and not any(name in windows for name in names):
            return None
        return {name: windows.get(name, default_window_s) for name in names}

    def remove_process(self, name: str) -> None:
        self._stop_windows.pop(name, None)  # Task 1.11: окно живёт с воплощением
        self._stop_waves.pop(name, None)  # Task 1.3: волна живёт с воплощением
        # B-5 (RS-2): мутация СПИСКА НА МЕСТЕ (slice-assign), а НЕ ребиндинг
        # `self.os_processes = [...]`. ProcessStatusMonitor захватывает ссылку на
        # ЭТОТ list-объект в конструкторе (PM: ProcessStatusMonitor(registry.os_processes));
        # ребиндинг оставлял монитору стейл-алиас старого списка → он перечислял
        # процессы, снесённые давно (ghost в get_all_status). Slice-assign сохраняет
        # объект → все держатели алиаса (монитор и пр.) видят снятие немедленно.
        self.os_processes[:] = [p for p in self.os_processes if p.name != name]
        self._stop_events.pop(name, None)
        # Ф3.2: снять ссылку на ready_event. При restart create_and_register
        # создаст СВЕЖИЙ event (новый объект, а не .clear() — у старого ребёнка
        # могла остаться ссылка на прежний).
        self._ready_events.pop(name, None)
        # Task 1.6: снять ссылку на слот отчёта выхода — тем же доводом, что у ready_event:
        # свежий слот на каждый спавн, а не переживший .clear() старый.
        self._exit_reports.pop(name, None)

    def _set_reader_gone(self, name: str, gone: bool) -> None:
        """ADR-PMM-030: взвести/снять метку «читатель ушёл» на очередях ``name``.

        Никогда не бросает: сбой метки не должен ломать stop/spawn (худшее — писатель
        ждёт на выходе, как до ADR-PMM-030)."""
        if self.queue_registry is None:
            return
        try:
            set_reader_gone(self.queue_registry.get_process_queues(name).values(), gone)
        except Exception as e:  # noqa: BLE001 — метка вторична к факту остановки/спавна
            if self.logger:
                self.logger._log_warning(f"reader_gone={gone} для '{name}' не выставлен: {e}")

    def _mark_confirmed_dead(self, name: str, observed: Optional[Process]) -> None:
        """Метка за воплощение, чья смерть подтверждена (итерация 3 Task 1.2).

        Метит, только если под именем сейчас зарегистрирован этот же объект, никого нет или
        зарегистрированный не жив. Живое воплощение с тем же именем (рестарт успел
        зарегистрировать преемника) — не метится: это живой читатель. Зарегистрированный,
        но ещё не запущенный (``pid is None``: между ``create_and_register`` и ``start()``)
        — тоже будущий живой читатель, мёртвым не считается."""
        current = self.get_process_by_name(name)
        if current is None or current is observed or (current.pid is not None and not current.is_alive()):
            self._set_reader_gone(name, True)

    def get_ready_event(self, name: str) -> Optional[Event]:
        """Ф3.2: event готовности процесса (``None`` — процесс не создавался).

        Ставится ребёнком после успешного ``initialize()``; барьеры switch/boot
        читают ``is_set()`` для раннего выхода без ожидания settle-window.
        """
        return self._ready_events.get(name)

    def exit_report(self, name: str) -> Dict[str, Any]:
        """Task 1.6 (ADR-PMM-033): итог хука выхода ребёнка ``name`` — слот разделяемой памяти.

        Слот — [reported(0/1), released, buffered_dropped]; ``runner`` пишет ``reported``
        ПОСЛЕДНИМ (см. ``run_process_function``), поэтому ребёнок, умерший посреди записи,
        читается как «не знаю», а не как ложные нулевые числа. Нет слота (имя не создавалось
        через ``_create_process``) или ``reported`` не выставлен — то же «не знаю».
        Никогда не бросает: зовётся из ``PM.shutdown()``, где отказ недопустим.
        """
        slot = self._exit_reports.get(name)
        if slot is None:
            return {"released": 0, "buffered_dropped": 0, "reported": False}
        try:
            if not int(slot[0]):
                return {"released": 0, "buffered_dropped": 0, "reported": False}
            return {"released": int(slot[1]), "buffered_dropped": int(slot[2]), "reported": True}
        except Exception:  # noqa: BLE001 — отчёт вторичен к самой остановке
            return {"released": 0, "buffered_dropped": 0, "reported": False}

    def _create_process(
        self,
        name: str,
        class_path: str,
        config: Dict[str, Any],
        priority: str,
        stop_event: Event,
        ready_event: Optional[Event] = None,
    ) -> Optional[Process]:
        try:
            if self.logger:
                self.logger._log_info(f"Creating process '{name}' from '{class_path}'")

            process_config = dict(config or {})
            process_config["name"] = name
            process_config["class"] = class_path
            # Task 1.11 (DESIGN 6): ребёнок с окном — бюджет от своего окна; явный stop_budget сильнее.
            window = self._register_stop_window(name, process_config)
            # Task 1.3 (ADR-PMM-043): волна стопа; пересоздание (рестарт, ``topology.apply``) обновляет запись.
            self._register_stop_wave(name, process_config)
            if window is not None:
                process_config.setdefault("stop_budget", stop_budget(window))
            if self._child_stop_budget is not None:
                process_config.setdefault("stop_budget", dict(self._child_stop_budget))

            if self.config_manager:
                try:
                    process_config_obj = self.config_manager.get_config("processes")
                    if process_config_obj:
                        processes_dict = process_config_obj.data.copy()
                        processes_dict[name] = process_config
                        process_config_obj.data.update(processes_dict)
                    else:
                        self.config_manager.create_config("processes", {name: process_config})
                except Exception as e:
                    if self.logger:
                        self.logger._log_error(f"ConfigManager update failed for '{name}': {e}")

            if self.queue_registry and not self.queue_registry.get_process_queues(name):
                queue_config = process_config.get("queues", {})
                self.queue_registry.create_and_register_queues(name, queue_config)

            queues = self.queue_registry.get_process_queues(name) if self.queue_registry else {}
            routing_map: Dict[str, Any] = {}
            if self.queue_registry:
                for pname in self.queue_registry.get_registered_processes():
                    routing_map[pname] = self.queue_registry.get_process_queues(pname)
            process_data = self.shared_resources.get_process_data(name) if self.shared_resources else None
            custom = dict(process_data.custom) if process_data and process_data.custom else {}
            custom.setdefault("process_config", process_config)
            # Сырые Event/менеджеры НЕ кладём в bundle custom: custom регистрируется в
            # process_state_registry и сериализуется через Queue внутри
            # _build_shared_resources_from_bundle (у детей есть очереди с feeder-потоками).
            # mp.Event/Condition на Windows-spawn пиклится только через inheritance →
            # иначе RuntimeError "should only be shared ... through inheritance".
            # system_stop_event передаётся отдельным Process-аргументом (см. ниже).
            for key in (
                "stop_event",
                "error_manager",
                "pause_event",
                "system_ready_event",
                "system_stop_event",
                "run_event",
                "run_active",
                "consumers_ready_event",
            ):
                custom.pop(key, None)

            all_process_memory: Dict[str, Dict[str, Any]] = {}
            if self.shared_resources:
                for pname in self.shared_resources.get_process_names():
                    pd = self.shared_resources.get_process_data(pname)
                    if pd and pd.custom and pd.custom.get("memory_names"):
                        mem = {
                            k: v
                            for k, v in pd.custom.items()
                            if k
                            in (
                                "memory_names",
                                "memory_params",
                                "memory_coll",
                            )
                        }
                        if mem:
                            all_process_memory[pname] = mem
            custom["_all_process_memory"] = all_process_memory

            # Ф3.1: снимок epoch/incarnations на момент спавна — новый ребёнок
            # рождается с актуальными значениями соседей (сверка с routing.refresh).
            routing_meta: Dict[str, Any] = {}
            if self._routing_meta_fn is not None:
                try:
                    routing_meta = self._routing_meta_fn() or {}
                except Exception as e:  # noqa: BLE001 — meta не критична для спавна
                    if self.logger:
                        self.logger._log_warning(f"routing_meta_fn для '{name}' упал: {e}")

            # Ф3.2: ready_event кладём в bundle custom ПОСЛЕ pop-фильтра выше.
            # Легально в отличие от stop_event/system_stop_event: bundle целиком
            # передаётся Process-аргументом (inheritance при spawn) и НИКОГДА не
            # ре-сериализуется на стороне PM. Ключ занесён в EXCLUDE монитора
            # (process_monitor.py) — при broadcast'е состояния он не пиклится.
            if ready_event is not None:
                custom["ready_event"] = ready_event

            bundle = build_bundle(
                queues=queues,
                config=process_config,
                custom=custom,
                routing_map=routing_map,
                routing_meta=routing_meta,
            )

            # Task 1.6 (ADR-PMM-033): слот отчёта выхода — свежий на ВОПЛОЩЕНИЕ, как и
            # ready_event/stop_event выше. RawArray, не Value: три поля одним блоком,
            # без отдельного lock — пишет ровно один процесс (runner этого ребёнка),
            # читает PM уже ПОСЛЕ подтверждённой смерти (гонки записи нет).
            exit_report_slot = RawArray("q", 3)
            self._exit_reports[name] = exit_report_slot

            # Assign the expected epoch even when the terminal is spawned first.
            # A replacement source must not inherit the previous stream's authority.
            app = process_config.get("config") or {}
            epochs = {}
            if app.get("drain_source"):
                if name in self._issued_sources:
                    self._inspection_epochs[name] = uuid4().hex
                self._issued_sources.add(name)
                epochs[name] = self._inspection_epochs.setdefault(name, uuid4().hex)
            for source in app.get("drain_sources") or ():
                if source in self._issued_sources:
                    old = self.get_process_by_name(source)
                    if old is None or (old.pid is not None and not old.is_alive()):
                        # The terminal is first in a new spawn wave. Reserve the
                        # successor now so all its subscribers receive one epoch.
                        self._issued_sources.discard(source)
                        self._inspection_epochs[source] = uuid4().hex
                epochs[source] = self._inspection_epochs.setdefault(source, uuid4().hex)
            process = Process(
                target=run_process_function,
                # system_stop_event — отдельным аргументом (inheritance), НЕ в bundle custom.
                args=(class_path, name, stop_event, bundle, self._system_stop_event),
                # ADR-PMM-032: единственная точка, взводящая сторожа смерти родителя.
                # os.getpid() здесь — pid PM (Process() создаётся в нём при любом потоке).
                # ADR-PMM-033: exit_report — тем же путём (inheritance), что и parent_pid.
                # Task 5.4 (ADR-PMM-034): system_ready_event — тем же путём; в bundle custom
                # его нет (см. pop-фильтр выше), позиционно нельзя (шестой — new_session).
                kwargs={
                    "parent_pid": os.getpid(),
                    "exit_report": exit_report_slot,
                    "system_ready_event": self._system_ready_event,
                    # Task 1.1 (system-run-state): событие работы — тем же путём.
                    "run_event": self._run_event,
                    # Task 2.7d (ADR-PMM-051): флаг запрета команд плагина — тем же путём.
                    "run_active": self._run_active,
                    "consumers_ready_event": self._consumers_ready_event,
                    **({"document_channels": self.document_channels()} if self.document_channels else {}),
                    **({"inspection_epochs": epochs} if epochs else {}),
                },
                name=name,
            )
            if self.logger:
                self.logger._log_info(f"Process '{name}' created (priority: {priority})")
            return process
        except Exception as e:
            if self.logger:
                self.logger._log_error(f"Failed to create process '{name}': {e}")
            import traceback

            traceback.print_exc()
            return None

    def create_and_register(
        self,
        name: str,
        class_path: str,
        config: Optional[Dict[str, Any]] = None,
        priority: str = "normal",
    ) -> Optional[Process]:
        # ADR-PMM-030 (итерация 3): единая точка отказа в спавне после системного стопа.
        # Проверки PM на входе start/restart/create дешевле (не делают бесполезный стоп),
        # но гарантией не являются: рестарт доходит сюда через 0.1–7 с своей stop-фазы.
        if self._system_stop_event is not None and self._system_stop_event.is_set():
            if self.logger:
                self.logger._log_warning(f"create_and_register('{name}'): отказ — системный стоп уже взведён")
            return None
        process_stop_event = Event()
        self._stop_events[name] = process_stop_event
        # Ф3.2: свежий ready_event на каждый (пере)спавн. При restart старый
        # инстанс мог держать ссылку на прежний event — новый объект её обнуляет.
        process_ready_event = Event()
        self._ready_events[name] = process_ready_event
        # ADR-PMM-030: снять метку ДО спавна — новое воплощение на переиспользованных
        # очередях есть живой читатель (в его bundle едет та же Event). Новые очереди
        # создаются внутри _create_process уже без метки — здесь их ещё нет, no-op.
        self._set_reader_gone(name, False)
        process = self._create_process(
            name, class_path, config or {}, priority, process_stop_event, process_ready_event
        )
        if process:
            self.add_process(process)
        else:
            self._stop_events.pop(name, None)
            self._ready_events.pop(name, None)
            self._exit_reports.pop(name, None)
        return process

    def start_all(self) -> None:
        if self.logger:
            self.logger._log_info("Starting all processes...")
        for process in self.os_processes:
            try:
                process.start()
                if self.logger:
                    self.logger._log_info(f"Started OS process: {process.name} (PID: {process.pid})")
            except Exception as e:
                if self.logger:
                    self.logger._log_error(f"Failed to start process {process.name}: {e}")

    def stop_one(
        self, name: str, timeout: float = DEFAULT_SHUTDOWN_TIMEOUT_S, *, mark_reader_gone: bool = True
    ) -> bool:
        """Остановить один процесс с подтверждением смерти («ensure stopped»).

        Идемпотентная семантика: процесса нет в реестре или он не жив —
        уже остановлен → ``True``. Иначе эскалация stop_event → graceful-срок
        ``timeout`` → terminate → kill (Task 1.1: тот же путь, что ``stop_many``,
        через ``ChildProcessStop`` и область ``pm/stop``). Результат — ФАКТ
        смерти, а не «сигнал подан»: cleanup/unlink SHM безопасен только по
        подтверждённой остановке.

        ``mark_reader_gone`` (ADR-PMM-030): при ``True`` подтверждённо мёртвому
        (результат ``True``) ребёнку взводится метка «читатель ушёл» на его очередях —
        писатели не зависнут на выходе. Выживший не маркируется. Рестарт передаёт
        ``False``: очереди переиспользуются новым воплощением.
        """
        return self._stop_many([name], timeout, mark_reader_gone)[name]

    def stop_many(
        self, names: List[str], timeout: float = DEFAULT_SHUTDOWN_TIMEOUT_S, *, mark_reader_gone: bool = True
    ) -> Dict[str, bool]:
        """Остановить НЕСКОЛЬКО процессов ПАРАЛЛЕЛЬНО (один общий дедлайн).

        В отличие от ``stop_one`` в цикле (N×timeout ≈ 35с для 7 процессов),
        взводит все ``stop_event`` разом, затем ждёт graceful-выхода с ОБЩИМ
        дедлайном ``time.monotonic()+timeout`` → суммарно ~timeout. Стрэгглеры —
        ``terminate`` → ``kill`` (тоже параллельно) с confirmed-death. ``stop_all``
        делегирует сюда (shutdown-дорога тоже подтверждает смерть).

        Args:
            names: имена процессов для остановки.
            timeout: общий дедлайн graceful-остановки (секунды). ≤ 0 — сразу эскалация;
                NaN, ±inf, ``bool``, ``None`` и нечисловое — ``DEFAULT_SHUTDOWN_TIMEOUT_S``
                с предупреждением в лог (новых исключений на пути стопа нет).

        Returns:
            Карта ``{name: stopped}`` — семантика «ensure stopped»:
            ``True`` — процесса нет в реестре / он не был жив (идемпотентно:
            «нечего останавливать» — успех) ИЛИ смерть ПОДТВЕРЖДЕНА
            (graceful/terminate/kill);
            ``False`` — процесс всё ещё жив после полной эскалации
            (cleanup для него небезопасен).

        ``mark_reader_gone``: см. ``stop_one`` — маркируются только имена с ``True``, каждое
        в момент подтверждения ЕГО смерти, а не после всей эскалации (ADR-PMM-030).
        """
        return self._stop_many(names, timeout, mark_reader_gone)

    def _stop_timeout_s(self, timeout: object) -> float:
        """Привести graceful-срок стопа: путь стопа не бросает (Task 1.1, DESIGN 7).

        Конечное > 0 — как есть; ≤ 0 — ``0.0`` (сразу эскалация, как прежде с отрицательным);
        NaN, ±inf, ``bool``, ``None`` и нечисловое — умолчание с предупреждением: ``inf`` не
        превращается в немедленный terminate, который оборвал бы graceful-выход.
        """
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout):
            if self.logger:
                self.logger._log_warning(
                    f"stop: timeout типа {type(timeout).__name__} не конечное число секунд — "
                    f"взято умолчание {DEFAULT_SHUTDOWN_TIMEOUT_S}s"
                )
            return DEFAULT_SHUTDOWN_TIMEOUT_S
        return float(timeout) if timeout > 0 else 0.0

    def _build_child_stop(
        self,
        names: List[str],
        mark_reader_gone: bool,
        *,
        should_abort: Callable[[], bool] | None = None,
        default_window_s: float | None = None,
        all_windows: bool = False,
    ) -> tuple[Dict[str, bool], ChildProcessStop | None]:
        """Шаг (а) стопа и сборка группы живых (шов для Task 1.2: область ``children``).

        Нет в реестре / уже мёртв → ``True`` и метка СРАЗУ (идемпотентность, паритет
        ``PM.stop_process``: «призрак» в конфигах не валит switch). Живые — в одну группу
        ``ChildProcessStop``; ``None`` — живых нет.

        Task 1.11: есть ``stop_window_s`` хоть у одного живого — группа получает ``windows_s`` по
        всем именам; имя без ключа — ``default_window_s`` (скаляр вызова), ``None`` — ``g``
        системного стопа (область ``children``).

        Task 1.3 (ADR-PMM-043): ``all_windows=True`` — карта окон по всем именам (как ``children_from_g``):
        при волне ``last`` область ``children`` длиннее ``g``, и имя без ключа обязано получить ``terminate``
        на ``сигнал + g``, а не дожить до срока области.
        """
        result: Dict[str, bool] = {}
        procs: Dict[str, Process] = {}
        for name in names:
            process = self.get_process_by_name(name)
            if process is None:
                if self.logger:
                    self.logger._log_info(f"stop_many: '{name}' нет в реестре — считается остановленным")
                result[name] = True
                if mark_reader_gone:
                    self._mark_confirmed_dead(name, None)
                continue
            if not process.is_alive():
                result[name] = True
                if mark_reader_gone:
                    self._mark_confirmed_dead(name, process)
                continue
            procs[name] = process
        if not procs:
            return result, None
        keyless_s = default_window_s if default_window_s is not None else self._system_window_s()
        # Task 1.11 (DESIGN 4, исключение): путь children (скаляра вызова нет) при потолке C > g — область от G,
        # поэтому windows_s строится по всем именам, даже если ключей нет ни у кого.
        children_from_g = all_windows or (default_window_s is None and self._stop_window_ceiling_s > keyless_s)
        stop = ChildProcessStop(
            procs,
            self._stop_events,
            on_confirmed_dead=self._mark_confirmed_dead if mark_reader_gone else None,
            on_outcome=self._record_stop_outcome,
            logger=self.logger,
            idle=self.stop_wait_idle,
            should_abort=should_abort,
            windows_s=self._group_windows(list(procs), keyless_s, force=children_from_g),
        )
        return result, stop

    def children_stop(self, *, mark_reader_gone: bool) -> "_ChildrenGroupStop":
        """Stoppable всех детей для области ``children`` корня PM (Task 1.2a, ADR-PMM-036).

        Ленивый: группа строится в ``request_stop()`` (дети создаются и удаляются на
        лету — смена топологии), не при вызове. ``result()`` — карта ``{имя: остановлен}``
        после закрытия области (как ``_stop_many`` после ``scope.close()``).
        """
        return _ChildrenGroupStop(self, mark_reader_gone)

    def _stop_many(self, names: List[str], timeout: object, mark_reader_gone: bool) -> Dict[str, bool]:
        """Единственный путь стопа детей: группа ``ChildProcessStop`` во временной области.

        Порядок фаз (stop_event → graceful ``timeout`` → terminate → ``TERMINATE_GRACE_S`` →
        kill → ``KILL_CONFIRM_S``) живёт один раз — в ``Scope``; метка ставится в момент
        подтверждения смерти каждого имени (``on_confirmed_dead``), выжившие — без метки.
        """
        timeout_s = self._stop_timeout_s(timeout)
        self.reset_call_stop_outcomes()
        result, stop = self._build_child_stop(
            names, mark_reader_gone, should_abort=self.stop_abort, default_window_s=timeout_s
        )
        if stop is None:
            return result

        group = [name for name in dict.fromkeys(names) if name not in result]
        if self.logger:
            self.logger._log_info(f"Stopping {len(group)} processes in parallel (timeout={timeout_s}s): {list(group)}")
        # Task 1.11 (DESIGN 4): срок области не короче окна любого имени — иначе ``min(…, deadline)`` его обрежет.
        windows = stop.windows_s
        budget_s = max(timeout_s, max(windows.values())) if windows else timeout_s
        scope = open_scope("pm/stop", budget_s=budget_s, kill_reserve_s=KILL_RESERVE_S)
        try:
            scope.own(stop, name="children", kind="process")
        finally:
            report = scope.close()
        if self.logger:
            for path, error in report.errors:
                self.logger._log_error(f"stop_many: {path}: {error}")

        outcomes = stop.outcomes()
        for name in group:
            outcome = outcomes[name]
            self._record_stop_outcome(name, outcome)
            # Канал ответа вызова — итог ЭТОГО вызова как есть, без правила ранга (Task 1.10, D4).
            self._stop_call.outcomes[name] = outcome
            result[name] = outcome in _CONFIRMED_OUTCOMES
        survivors = [name for name in group if not result[name]]
        for name in survivors:
            if not self.logger:
                continue
            if stop.aborted:
                # Task 1.9b (D4): ребёнка ведёт стоп корня — это не отказ эскалации.
                self.logger._log_warning(f"стоп '{name}' прерван системным стопом")
            else:
                self.logger._log_error(f"stop_many: '{name}' всё ещё жив после kill — остановка НЕ подтверждена")
        return result

    def stop_all(
        self, timeout: float = DEFAULT_SHUTDOWN_TIMEOUT_S, *, mark_reader_gone: bool = True
    ) -> Dict[str, bool]:
        """Остановить ВСЕ процессы с ПОДТВЕРЖДЕНИЕМ смерти (Ж-4, RS-3).

        Прежняя версия после ``kill`` НЕ делала финальный join и НЕ проверяла факт
        смерти — на shutdown это оставляло живого ребёнка (наблюдалось дважды за
        сессию). Теперь делегирует в ``stop_many`` (тот же confirmed-death путь,
        что switch-дорога B-1): graceful → terminate → kill → ФИНАЛЬНЫЙ join →
        сверка ``is_alive()``. Возвращает карту ``{name: stopped}`` — caller
        (``PM.shutdown``) обязан проверить выживших и заявить громко.
        """
        if self.logger:
            self.logger._log_info(f"Stopping all processes (timeout={timeout}s)...")
        # Делегируем в stop_many (per-process stop_event + confirmed-death). НЕ трогаем
        # ОБЩИЙ system_stop_event: он system-wide, в PM не сбрасывается, а stop_all
        # зовётся и вне shutdown (stop_process(None)) — его установка заглушила бы
        # последующий start. Подтверждения смерти достаточно per-process эскалации.
        names = [p.name for p in self.os_processes]
        results = self.stop_many(names, timeout, mark_reader_gone=mark_reader_gone)
        survivors = sorted(n for n, stopped in results.items() if not stopped)
        if survivors and self.logger:
            self.logger._log_error(
                f"stop_all: процессы ВЫЖИЛИ после полной эскалации (graceful→terminate→kill): "
                f"{survivors} — смерть НЕ подтверждена"
            )
        elif self.logger:
            self.logger._log_info("All processes stopped (смерть подтверждена)")
        return results


class _ChildrenGroupStop:
    """Stoppable над шагом (а) и группой ``ChildProcessStop`` всех детей реестра (Task 1.2a).

    Группа строится один раз, в ``request_stop()`` (или в ``join_until``, если фаза 1
    не звалась): имена берутся из ``os_processes`` В ЭТОТ момент. Сборка и сигнал детям
    идут под одним локом, ``_group`` виден только после успешной сборки; ``join_until``
    из другого потока ждёт этот лок. Пустая группа — ``join_until`` ``True``,
    ``kill``/``close`` ничего не делают. Сбой сборки — fail-closed: ``join_until`` ``False``,
    ``result()`` ``False`` по всем именам ``os_processes`` (смерть не подтверждена).

    Итог стопа (Task 1.2, ADR-PMM-042) пишется в реестр: подтверждённым — в момент ``_confirm``
    (колбэк группы), умершим до стопа — ``exited`` в ``request_stop``, выжившим после ``kill()`` и
    срока — ``survived`` одним снимком в конце ``join_until``.

    Волны (Task 1.3, ADR-PMM-043): имена с ``stop_wave(name) == "last"`` — вторая сборка ``_last``
    (обе с картой окон по всем именам). Фаза 1 сигналит только ``main`` (``_group``); ``join_until(D)``
    одним потоком крутит ``poll`` обеих и сигналит ``last`` один раз — когда ``main`` пуст или в
    ``D − LAST_WAVE_S``. Имён ``last`` нет — вторая сборка не строится, путь прежний.
    """

    def __init__(self, registry: "ProcessRegistry", mark_reader_gone: bool) -> None:
        self._registry = registry
        self._mark_reader_gone = mark_reader_gone
        self._lock = threading.Lock()
        self._requested = False
        self._build_failed = False
        self._failed_names: List[str] = []
        self._done: Dict[str, bool] = {}
        self._group: ChildProcessStop | None = None  # волна main
        self._last: ChildProcessStop | None = None  # волна last (Task 1.3); None — имён last нет
        self._last_names: list[str] = []
        self._last_signalled = False
        self._wave_listener: Callable[[str, float], None] | None = None
        self._names: List[str] = []
        # ``kill()`` уже звали: ``False`` следующего ``join_until`` — срок фазы 3, выжившим пишется ``survived``.
        self._kill_requested = False

    @property
    def wave(self) -> str:
        """Текущая волна (Task 1.3): ``"main"``, после сигнала ``last`` — ``"last"``. Только для чтения."""
        return STOP_WAVE_LAST if self._last_signalled else STOP_WAVE_MAIN

    def set_wave_listener(self, callback: Callable[[str, float], None] | None) -> None:
        """Слушатель перехода волны (Task 1.3): ``callback("last", D)`` сразу после сигнала ``last``, вне лока."""
        self._wave_listener = callback

    def request_stop(self) -> None:
        with self._lock:
            if self._requested or self._build_failed:
                return
            names: List[str] = []
            try:
                names = [p.name for p in self._registry.os_processes]
                unique = list(dict.fromkeys(names))
                # Двойники реестра в тестах ``stop_wave`` не имеют — getattr, иначе все имена в main.
                wave_of = getattr(self._registry, "stop_wave", None)
                last_names = [name for name in unique if wave_of(name) == STOP_WAVE_LAST] if callable(wave_of) else []
                last: ChildProcessStop | None = None
                if last_names:
                    main_names = [name for name in unique if name not in set(last_names)]
                    done, group = self._registry._build_child_stop(main_names, self._mark_reader_gone, all_windows=True)
                    done_last, last = self._registry._build_child_stop(
                        last_names, self._mark_reader_gone, all_windows=True
                    )
                    done = {**done, **done_last}
                else:
                    done, group = self._registry._build_child_stop(list(names), self._mark_reader_gone)
            except Exception:
                self._build_failed = True
                self._failed_names = list(dict.fromkeys(names))
                raise
            self._done, self._group, self._last = done, group, last
            self._names = [name for name in dict.fromkeys(names) if name not in done]
            self._last_names = [name for name in last_names if name not in done] if last is not None else []
            self._requested = True
            # Task 1.2 (решение лида 2026-11-07): умерший ДО стопа в группу не попал — его итог ``exited``.
            # Имя без объекта в реестре («нет в реестре») не пишется.
            for name in done:
                if self._registry.get_process_by_name(name) is not None:
                    self._registry._record_stop_outcome(name, "exited")
            # Фаза 1 — только волна main (Task 1.3): last сигналит ``join_until``.
            if group is not None:
                group.request_stop()

    def join_until(self, deadline: float) -> bool:
        self.request_stop()  # ждёт лок чужой сборки; после сбоя сборки — тихий возврат
        with self._lock:
            group, last, failed = self._group, self._last, self._build_failed
        if failed:
            return False
        if last is None:
            if group is None:
                return True
            stopped = group.join_until(deadline)
        else:
            stopped = self._join_waves(group, last, deadline)
        if not stopped and self._kill_requested:
            # Task 1.2: срок фазы 3 вышел — выжившим ``survived`` одним снимком (поток-владелец группы).
            for build in (group, last):
                if build is None:
                    continue
                for name in build.survivors():
                    self._registry._record_stop_outcome(name, "survived")
        return stopped

    def _join_waves(self, main: ChildProcessStop | None, last: ChildProcessStop, deadline: float) -> bool:
        """Цикл двух волн (Task 1.3, ADR-PMM-043): ``poll(D)`` обеих одним потоком, сигнал ``last`` один раз.

        Сборка, вернувшая ``True``/``False``, в этом вызове больше не опрашивается. Итог ``True`` — обе ``True``.
        """
        signal_at = deadline - LAST_WAVE_S
        main_done: bool | None = True if main is None else None
        last_done: bool | None = None
        while True:
            pauses: list[float] = []
            if main is not None and main_done is None:
                main_done, pause = main.poll(deadline)
                if main_done is None:
                    pauses.append(pause)
            if not self._last_signalled:
                # До сигнала last — только наблюдение (без сигналов и эскалации): смерть ребёнка last в основной
                # волне метится (ReaderGone, итог) в момент факта, а не в момент сигнала last (О2, Task 1.1).
                last.survivors()
            if not self._last_signalled and (main_done is True or time.monotonic() >= signal_at):
                self._signal_last(last, deadline)
            if self._last_signalled and last_done is None:
                last_done, pause = last.poll(deadline)
                if last_done is None:
                    pauses.append(pause)
            if main_done is not None and last_done is not None:
                return main_done is True and last_done is True
            if not self._last_signalled:
                pauses.append(signal_at - time.monotonic())
            waiter = main if main is not None and main_done is None else last
            waiter.wait(max(0.0, min(pauses)))

    def _signal_last(self, last: ChildProcessStop, deadline: float) -> None:
        """Сигнал волне ``last`` — один раз, вне лока группы; затем строка INFO и слушатель волны."""
        with self._lock:
            if self._last_signalled:
                return
            self._last_signalled = True
            names = list(self._last_names)
            listener = self._wave_listener
        last.request_stop()
        logger = self._registry.logger
        if logger:
            logger._log_info(f"stop: волна last — сигнал: {names}")
        if listener is None:
            return
        try:
            listener(STOP_WAVE_LAST, deadline)
        except Exception as exc:  # noqa: BLE001 — слушатель вторичен к стопу
            if logger:
                logger._log_error(f"stop: слушатель волны last упал: {exc} — стоп продолжается")

    def kill(self) -> None:
        self._kill_requested = True
        # Task 1.3: last — только если уже сигналили, иначе terminate пришёл бы раньше stop_event.
        # Один вызов на обе сборки: храповик G6 R4 держит число ``.kill()`` вне child_process_stop.py.
        last = self._last if self._last_signalled else None
        for build in (self._group, last):
            if build is not None:
                build.kill()

    def signalled_at(self, name: str | None = None) -> float | None:
        """Момент сигнала стопа в ``time.time()`` (Task 1.2); группы нет или сигнала не было — ``None``.

        Task 1.3: имя из волны ``last`` — момент сигнала ``last`` (до него ``None``); иначе — волны ``main``.
        """
        if name is not None and self._last is not None and name in self._last_names:
            return self._last.stop_requested_wall
        return getattr(self._group, "stop_requested_wall", None)

    def close(self) -> None:
        for build in (self._group, self._last):
            if build is not None:
                build.close()

    def result(self) -> Dict[str, bool]:
        """Карта шага (а) + для имён групп ``False``, если имя среди выживших.

        Не опирается на ``close()``: область выжившему ``close()`` не зовёт.
        """
        if self._build_failed:
            return {name: False for name in self._failed_names}
        result = dict(self._done)
        builds = [build for build in (self._group, self._last) if build is not None]
        if not builds:
            return result
        survivors: set[str] = set()
        for build in builds:
            survivors.update(build.survivors())
        for name in self._names:
            result[name] = name not in survivors
        return result
