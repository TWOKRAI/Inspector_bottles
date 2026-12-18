"""GenericProcess — backward-compat shim + data pipeline.

DEPRECATED: Используйте ProcessModule напрямую с config.plugins.
ProcessModule теперь нативно поддерживает плагины через PluginOrchestrator.

GenericProcess добавляет только app-specific data pipeline
(DataReceiver, PipelineExecutor, SourceProducer) — это не часть
фреймворка, а прикладная логика конкретного приложения.
"""

from __future__ import annotations

import queue

from ...base_manager.types import ProcessStatus
from ..commands.builtin_commands import BuiltinCommands
from ..core.process_module import ProcessModule
from ..plugins.base import PluginState
from .data_receiver import DataReceiver
from .inbox_watch import INBOX_STALL_KEY, InboxWatch, parse_stall_s
from ...router_module.middleware.frame_shm_middleware import FrameShmMiddleware
from .collector_registry import build_collector
from .pipeline_executor import PipelineExecutor
from .inspection_progress import InspectionProgress
from .plugin_runner import PluginRunner
from .source_producer import SourceProducer


# Ф7 G.7: copy-out терминалы кадрового fan-out — display/GUI-читатели. Они КОПИРУЮТ кадр
# и release loan-протокола (В3) НЕ шлют, поэтому в num_consumers (refcount владельца) НЕ
# входят. Владелец, чей fan-out состоит ТОЛЬКО из них, работает по В1 (round-robin) без
# loan (иначе refcount застревает → free-list исчерпание → drop-на-источнике).
# Ф7 ревью фазы G: ДЕФОЛТ, а не истина — имя процесса-дисплея принадлежит приложению,
# не framework'у. Рецепт/конфиг процесса перекрывает списком ``copy_out_targets``
# (мульти-дисплей: display_0/display_1/hmi — иначе они считались бы loan-aware, release
# от них не пришёл бы → free-list исчерпание). Полный вынос в топологию (роль
# потребителя на wire, не имя) — G.7/G.F.
_COPY_OUT_TARGETS: frozenset[str] = frozenset({"gui"})


def _count_loan_aware_consumers(chain_targets, copy_out_targets=None) -> int:
    """Число loan-aware потребителей кадра (шлют release) среди ``chain_targets``.

    copy-out терминалы исключаются — они кадр копируют и release НЕ шлют.
    ``copy_out_targets`` — из конфига процесса (``app_cfg["copy_out_targets"]``,
    рецепт-перекрытие для мульти-дисплеев); None → дефолт :data:`_COPY_OUT_TARGETS`.
    Цели дедуплицируются: дубль-target шлёт release ОДИН раз (dedup по reader в пуле),
    а завышенный refcount застрял бы навсегда. Результат = ``num_consumers``
    (refcount владельца, дизайн §8.2 G.5): занижение безопасно (В1 re-check дропнет),
    завышение → loan-exhaustion, поэтому считаем ТОЛЬКО реально релизящих потребителей.
    """
    copy_out = _COPY_OUT_TARGETS if copy_out_targets is None else frozenset(copy_out_targets)
    return len({t for t in (chain_targets or []) if t not in copy_out})


class GenericProcess(ProcessModule):
    """DEPRECATED: ProcessModule теперь поддерживает плагины нативно.

    GenericProcess = ProcessModule + data pipeline (app-specific).
    Plugin lifecycle (load → configure → start → shutdown) полностью
    обрабатывается ProcessModule через PluginOrchestrator.

    StateProxy (ADR-PM-049): процесс сам заводит клиент дерева состояния в
    ``_init_custom_managers`` — плагин получает ``ctx.state_proxy``, heartbeat пишет
    ``processes.<p>.health``/``state`` в дерево. Раньше это делал только прототипный
    ``GenericProcessApp``. Плагин НЕ зовёт синхронный ``get``/``subscribe(sync=True)``
    из message-handler: на приёмном потоке роутера это ``RouterReentrantRequestError``
    (контракт StateProxy, не глотать).
    """

    #: Task 2.2e: сторожа застоя входа и обработки; ``None`` — выключено (ключ ``inbox_stall_s``).
    _inbox_watch: InboxWatch | None = None
    _pipeline_watch: InboxWatch | None = None

    def _init_custom_managers(self) -> None:
        """Завести StateProxy ДО super(): оркестратор кладёт ``_state_proxy`` в PluginContext.

        Приоритет у прокси из конструктора (``state_proxy=...``): тогда свой не создаётся
        и ``state.changed`` здесь не регистрируется — это сделает шаг 10
        ``_init_state_proxy``. Свой прокси в ``self.state_proxy`` НЕ присваивается, иначе
        шаг 10 зарегистрировал бы обработчик второй раз (дубликат молча проигрывает).
        Нет ``router_manager`` → прокси нет, ``_state_proxy`` остаётся None.
        """
        # getattr: подклассы/стенды, собранные через __new__, могут не иметь атрибута.
        injected = getattr(self, "state_proxy", None)
        if injected is not None:
            self._state_proxy = injected
        elif getattr(self, "router_manager", None) is not None:
            from ...state_store_module.proxy.state_proxy import StateProxy

            # logger=self.logger_manager, а НЕ logger=self (Task Т.1). StateProxy —
            # носитель ObservableMixin: он кладёт этот объект в слот 'logger' и зовёт
            # каноничный протокол warning()/error()/…, а сам процесс экспонирует
            # только log_warning()/log_error(). При logger=self КАЖДАЯ запись
            # StateProxy исчезала (измерено: 0 строк на 60 живых лог-файлах).
            # Порядок безопасен: _init_custom_managers — шаг 6 initialize(), а
            # logger_manager присваивается на шаге 3 (_init_managers) — пины:
            # test_generic_process_state_proxy.py::test_logger_slot_is_logger_manager_not_process,
            # test_logger_slot_wiring_order.py.
            self._state_proxy = StateProxy(
                process_name=self.name,
                router=self.router_manager,
                server_target="ProcessManager",
                logger=self.logger_manager,
            )
            self._state_proxy.initialize()
            # Шаг 6, до старта message_processor (шаг 7): окна без обработчика нет.
            self.router_manager.register_message_handler("state.changed", self._state_proxy.on_state_changed)
        else:
            self._state_proxy = None

        super()._init_custom_managers()

    @property
    def plugin_runner(self) -> PluginRunner:
        """Единый раннер плагинов процесса (read-only; heartbeat читает из него ``plugin_ms()``)."""
        return self._plugin_runner

    @property
    def chain_queue(self) -> "queue.Queue | None":
        """Очередь DataReceiver -> PipelineExecutor (read-only; ``None`` до сборки data-плоскости)."""
        return getattr(self, "_chain_queue", None)

    def _own_work(self, work) -> None:
        """``work``: ``state_proxy`` (шлёт state.unsubscribe_all) — закрывается ПОКА роутер жив.

        Task 1.2a (ADR-PM-054): роутер в ``transport``, он закрывается после ``work``.
        """
        super()._own_work(work)
        work.own(self._attr_call("_state_proxy", "shutdown"), name="state_proxy", kind="callable")
        receiver = getattr(self, "_data_receiver", None)
        if receiver is not None:
            # The worker stop entry is registered later and closes first (LIFO).
            # Return queued input loans while the transport is still available.
            work.own(receiver.close_queue, name="chain_queue", kind="callable")

    def _init_application_threads(self) -> None:
        """super() делает plugin boot, здесь только data pipeline."""
        super()._init_application_threads()

        # Data pipeline — только если orchestrator загрузил плагины
        if self._orchestrator is not None:
            self._init_data_pipeline()

    # --- Data Pipeline (Phase 5) — остаётся без изменений ---

    def _data_queue_depth(self) -> int | None:
        """Глубина собственной IPC data-очереди процесса (Task 4.7c, C3); None — узнать нельзя."""
        q = (self.queues or {}).get("data")
        return None if q is None else BuiltinCommands._queue_size(q)

    def _process_readiness_reasons(self) -> list[dict]:
        """Task 2.2e: «кадры не принимаются» / «обработка стоит»; зовёт поток снимка готовности."""
        if target := getattr(self, "_failed_delivery", ""):
            return [
                {
                    "node": self.name,
                    "source": "report",
                    "severity": "failure",
                    "reason": f"отказ отправки обязательного кадра в {target}",
                }
            ]
        capture_error = getattr(self, "_capture_error", None)
        if capture_error is not None and (error := capture_error()):
            return [
                {
                    "node": self.name,
                    "source": "report",
                    "severity": "failure",
                    "reason": f"нарушена целостность захвата: {error}",
                }
            ]
        progress = getattr(self, "_inspection_progress", None)
        # A stalled executor cannot read its own gap marker. Report the loss
        # on the readiness thread without mutating the executor's progress.
        receiver = getattr(self, "_data_receiver", None)
        failure = progress.error if progress is not None else ""
        if not failure and (progress is not None or getattr(self, "_drain_targets", ())):
            if getattr(receiver, "lag_dropped_total", 0):
                failure = "not_inspected"
        if failure:
            return [
                {
                    "node": self.name,
                    "source": "report",
                    "severity": "failure",
                    "reason": f"не подтверждена инспекция: {failure}",
                }
            ]
        inbox, pipe = self._inbox_watch, self._pipeline_watch
        if inbox is None and pipe is None:
            return []  # выключено: ни qsize, ни метрик
        event = getattr(self, "_run_event", None)
        running = (
            bool(self._readiness_announced)
            and self._current_process_status != ProcessStatus.PAUSED.value  # пауза оператора — молчим
            and (event is None or event.is_set())
        )
        got_in: list[dict] = []
        got_pipe: list[dict] = []
        receiver = getattr(self, "_data_receiver", None)
        if inbox is not None and receiver is not None:
            cycles = receiver.get_cycle_metrics().get("cycles")
            got_in = inbox.observe(running, cycles if type(cycles) is int else None, self._data_queue_depth())
        executor = getattr(self, "_pipeline_executor", None)
        if pipe is not None and executor is not None:
            got_pipe = pipe.observe(running, executor.progress_count, self._chain_queue.qsize())
        # одна причина: при lag=0 приём стоит из-за обработки (Q6); при lag>0 отказы независимы
        return got_pipe or got_in

    def _readiness_details(self, snapshot: dict) -> dict:
        callback = getattr(self, "_drain_snapshot", None)
        run = getattr(self, "_run_event", None)
        consumers = getattr(self, "_consumers_ready_event", None)
        if run is not None and run.is_set():
            live = getattr(self, "_inspection_snapshot", None)
            if live is not None or getattr(self, "_drain_targets", ()):
                inspection = live() if live is not None else {}
                if target := getattr(self, "_failed_delivery", ""):
                    inspection["error"] = f"failed_delivery:{target}"
                chain = getattr(self, "_chain_queue", None)
                limit = getattr(self, "_inspection_queue_limit", 0)
                if chain is not None and limit:
                    inspection["pressure"] = inspection.get("pressure", False) or chain.qsize() >= max(
                        2, (3 * limit + 3) // 4
                    )
                snapshot["inspection"] = inspection
            if callback is not None and consumers is not None and not consumers.is_set():
                # STOP closes SDK access before pausing the processing chain.
                snapshot["drain"] = callback()
        return snapshot

    def _validate_inspection_targets(self, targets: list[str]) -> None:
        missing = self._drain_targets.difference(targets)
        if missing:
            self._failed_delivery = ", ".join(sorted(missing))

    def _send_inspection(self, target: str, message: dict):
        """A refused last frame must be visible even when no further frame follows."""
        required = target in self._drain_targets and message.get("type") == "data"
        try:
            sent = self.send_message(target, message)
        except Exception:
            if required:
                self._failed_delivery = target
            raise
        if required and sent is False:
            self._failed_delivery = target
        return sent

    def _init_data_pipeline(self) -> None:
        """Bootstrap data pipeline: DataReceiver, PipelineExecutor, SourceProducer."""
        app_cfg = self.get_config("config") or {}

        # Pipeline config
        chain_targets = app_cfg.get("chain_targets", [])
        self._drain_targets = frozenset(app_cfg.get("drain_targets", ()))
        self._failed_delivery = ""
        send_data = self._send_inspection if self._drain_targets else self.send_message
        queue_size = app_cfg.get("queue_size", 64)
        lag_threshold = app_cfg.get("lag_alert_threshold_sec", 2.0)
        # Потолок отставания исполнителя (0 = прежнее «копим и блокируем», Q6).
        # Ставится узлам живого тракта, где ценна СВЕЖЕСТЬ: кадр, обработанный
        # через 30 секунд, бесполезен, а очередь всё равно теряет — см.
        # DataReceiver._bound_lag. Дефолт 0 — поведение не меняется молча.
        max_lag_items = app_cfg.get("chain_max_lag_items", 0)
        # Task 4.7d-1: политика переполнения latest|every (пока только проводка, поведения нет).
        overflow = app_cfg.get("overflow", "latest")
        # Task 4.7c: бюджет кадров в полёте B (0 = получатель не за кольцом — транзит не меряем).
        inflight_budget = app_cfg.get("inflight_budget", 0)
        source_fps = app_cfg.get("source_target_fps", 25.0)
        max_fails = app_cfg.get("error_max_consecutive_fails", 5)
        auto_reset = app_cfg.get("error_auto_reset_sec", 60.0)
        critical = app_cfg.get("error_critical_plugins", [])

        # Плагины через orchestrator. Список — реестр для shutdown (инвариант H-2),
        # а НЕ «живые»: в нём остаётся и плагин, не дошедший до RUNNING/PAUSED (бросил
        # configure() ИЛИ start() — RUNNING ставится ПОСЛЕ вызова start,
        # plugins/base.py::_do_start; PAUSED — первая пауза boot(), Task 1.2).
        all_plugins = self._orchestrator.plugins
        if app_cfg.get("drain_source") or app_cfg.get("drain_sources") or self._drain_targets:
            if len(all_plugins) != len(app_cfg.get("plugins", [])) or any(
                plugin.state not in (PluginState.RUNNING, PluginState.PAUSED) for plugin in all_plugins
            ):
                raise ValueError(f"{self.name}: mandatory inspection plugin failed to load or start")

        # Разделить плагины на source и processing.
        #
        # Фильтр «поднят» стоит ТОЛЬКО на источниках, и это граница, а не экономия
        # (ревью Ф0 Task 0.2, блокер): источнику неподнятость означает «нечем
        # производить» — рабочий поток ему не создаётся вовсе (воспроизведено: при
        # упавшем configure() проводка создавала воркер source_producer_<имя>, и
        # SourceProducer звал produce() у плагина в IDLE, 7 вызовов за 0.2 с).
        # А processing-плагину его позиция в списке — ШТАТНАЯ ДОРОГА
        # ПРЕДОХРАНИТЕЛЯ: PipelineExecutor._build_active_steps ставит SuspectTagStep
        # НА ПОЗИЦИЮ критического bypassed-плагина, а PluginOperationStep тегирует
        # items `inspection_status="not_inspected"`. Убери его из списка — и
        # пропадут и позиция, и тег: батч уедет молча, как будто инспекция была.
        # Поэтому processing идёт списком оркестратора, как и до правки.
        #
        # «Поднят» = RUNNING ИЛИ PAUSED (Task 1.2 плана system-run-state, Н1): ребёнок,
        # рождённый при снятом run_event, получает первую паузу в boot() оркестратора
        # (источник к этому месту уже в PAUSED); отбросить его здесь значило бы не
        # создать воркер source_producer_<имя> — и после START кадров не будет.
        # IDLE/READY (упавший configure/start) по-прежнему отбрасываются.
        source_plugins = []
        for plugin in all_plugins:
            if not plugin.is_source:
                continue
            if plugin.state not in (PluginState.RUNNING, PluginState.PAUSED):
                # Громко и поимённо: молчаливое выпадение источника выглядит как
                # «камера просто не отдаёт кадры».
                self._log_error(
                    f"GenericProcess[{self.name}]: источник '{plugin.name}' не поднят "
                    f"(состояние {plugin.state.value}) — рабочий поток ему НЕ создаётся"
                )
                continue
            source_plugins.append(plugin)
        processing_plugins = [p for p in all_plugins if not p.is_source]
        drain_source = app_cfg.get("drain_source", False)
        sources = app_cfg.get("drain_sources")
        self._drain_snapshot = None
        self._inspection_snapshot = None
        self._inspection_queue_limit = min(queue_size, max_lag_items) if max_lag_items > 0 else queue_size
        self._capture_error = None
        progress = None
        if drain_source and (
            len(source_plugins) != 1
            or not callable(getattr(source_plugins[0], "capture_watermark", None))
            or not callable(getattr(source_plugins[0], "capture_status", None))
            or self._orchestrator.config_of(source_plugins[0]).get("run_gated") is False
        ):
            raise ValueError(f"{self.name}: STOP drain requires one gated source with capture_watermark")
        if sources:
            confirms = getattr(processing_plugins[-1], "confirms_inspection", None) if processing_plugins else None
            if not callable(confirms) or source_plugins or overflow != "every":
                raise ValueError(f"{self.name}: drain_sources requires a terminal inspection plugin and overflow=every")
            prepare = getattr(processing_plugins[-1], "prepare_inspection_commits", None)
            commits = None
            if callable(prepare):
                confirms, commits = prepare()
            progress = InspectionProgress(
                sources, confirms, commits=commits, epochs=getattr(self, "_inspection_epochs", None)
            )
            self._drain_snapshot = progress.snapshot
            self._inspection_snapshot = progress.snapshot
        if sources or self._drain_targets:
            # Every processing stage on the mandatory path must actually execute.
            critical = [p.name for p in processing_plugins]
        self._inspection_progress = progress

        # Если нет ни source, ни processing — pipeline не нужен
        if not source_plugins and not processing_plugins:
            return

        # FrameShmMiddleware — регистрируется НЕЗАВИСИМО от наличия memory_manager
        # (Ф7 G.6 ревью 2026-07-13, F3): без mm strip_and_write сам деградирует в
        # pickle-fallback (try/except внутри уже это делает), но middleware ДОЛЖЕН
        # быть на месте — иначе счётчик границ (frame_boundary_crossings) на этом
        # пути вообще не считает, а wire.configure-путь (builtin_commands.py) считает
        # всегда — раньше была асимметрия.
        router = getattr(self, "router_manager", None)
        # Ф7 G.4.b: глубина кольца per-camera из конфига процесса (рецепт). Task 4.7c: гейта
        # FW_QOS_PROFILES нет — 0/не задана → middleware даёт DEFAULT_FRAME_RING_DEPTH (8).
        # Каждый source-процесс = свой owner = своё независимое кольцо (изоляция per-camera).
        frame_ring_depth = app_cfg.get("frame_ring_depth")
        # Ф7 G.7: num_consumers loan-протокола (В3) = число loan-aware потребителей кадра
        # этого owner'а из топологии (chain_targets минус copy-out/GUI). 0 → middleware
        # не создаёт пул (round-robin В1), исключая исчерпание free-list на GUI-only fan-out.
        # ``copy_out_targets`` из конфига процесса (рецепт: extras.copy_out_targets)
        # перекрывает дефолт {"gui"} — мульти-дисплей (display_0/hmi) объявляет своих
        # copy-out читателей сам. Пусто/отсутствует = «не задано» → дефолт (typed-поле
        # конфига даёт [] всем процессам — иначе дефолт {"gui"} молча отключился бы).
        copy_out_targets = app_cfg.get("copy_out_targets") or None
        num_consumers = _count_loan_aware_consumers(chain_targets, copy_out_targets)
        copy_out_view = sorted(_COPY_OUT_TARGETS if copy_out_targets is None else set(copy_out_targets))
        self._log_debug(
            f"GenericProcess[{self.name}]: loan num_consumers={num_consumers} "
            f"(chain_targets={list(chain_targets)}, copy-out {copy_out_view} исключены)"
        )
        shm_middleware = FrameShmMiddleware(
            memory_manager=self.memory_manager,
            owner=self.name,
            slot="output_frames",
            coll=frame_ring_depth,
            log_error=self._log_error,
            num_consumers=num_consumers,
            overflow=overflow,
        )
        if router is not None:
            # P3.1.2: Claim Check кадров — забота хаба, а не producer'ов. Регистрируем
            # send-middleware: SourceProducer/PipelineExecutor шлют msg с frame в data,
            # router сам выносит его в SHM (strip_and_write по generic-семантике). Guard
            # внутри метода (type=="data") — no-op для команд/heartbeat/state.
            router.add_send_middleware(shm_middleware.strip_data_frame_on_send)
            # Ф7 G.6 (F5): агрегация счётчика границ через RouterManager.get_stats()
            # (introspect.router_stats), БЕЗ колбэка — см. класс-докстринг middleware.
            router.register_frame_middleware(shm_middleware)
            # Ф7 G.5.d-2 (В3): owner-handler release'ов zero-copy займов. Consumer,
            # дочитав view, шлёт пачку тикетов (type="shm_release" на system-канал) →
            # event_dispatcher → сюда → декремент refcount владельца (release_slots
            # само no-op без loan-протокола). Регистрируем всегда (срабатывает только на
            # shm_release-сообщениях, которых нет без флага).
            router.register_message_handler("shm_release", lambda msg: self._handle_shm_release(msg, shm_middleware))
            # Ф7 G.5.e (В3): owner-handler reclaim'а займов мёртвого читателя. Supervisor
            # (confirmed-death соседа) шлёт {type:"shm_reclaim", data:{dead_reader}} →
            # сюда → reclaim_reader освобождает зависшие займы. Без авто-триггера мёртвый
            # держатель В1-безопасен (исчербание→drop, не corruption), но кадры теряются;
            # reclaim — штатное восстановление free-list.
            router.register_message_handler("shm_reclaim", lambda msg: self._handle_shm_reclaim(msg, shm_middleware))

        # Единый PluginRunner на процесс — общий шов вызова process()/produce() для
        # PipelineExecutor И SourceProducer. io-debug post-хук регистрируется ОДИН
        # раз здесь → наблюдение покрывает все плагины процесса.
        self._plugin_runner = PluginRunner(log_error=self._log_error)
        self._attach_io_peek(app_cfg)

        # chain_queue: DataReceiver -> PipelineExecutor
        self._chain_queue: queue.Queue = queue.Queue(maxsize=queue_size)

        # --- DataReceiver (если есть processing плагины) ---
        if processing_plugins:
            # Домен fan-in/join живёт в Plugins/_shared/fanin (C6 b); framework получает
            # готовый буфер через реестр (build_collector), не зная конкретный класс.
            collector = build_collector(app_cfg, self._log_info, self._log_error, self._log_debug)
            self._data_receiver = DataReceiver(
                receive_fn=self.receive_message,
                shm_middleware=shm_middleware,
                item_collector=collector,
                chain_queue=self._chain_queue,
                lag_alert_threshold_sec=lag_threshold,
                log_info=self._log_info,
                log_error=self._log_error,
                log_debug=self._log_debug,
                node_name=self.name,
                max_lag_items=max_lag_items,
                inflight_budget=inflight_budget,
                ipc_depth_fn=self._data_queue_depth,
                overflow=overflow,
                release_send_fn=self.send_message,
            )
            # Подключить callback
            collector._on_ready = self._data_receiver.on_items_ready

            # PipelineExecutor
            self._pipeline_executor = PipelineExecutor(
                plugins=processing_plugins,
                chain_targets=chain_targets,
                shm_middleware=shm_middleware,
                send_fn=send_data,
                max_consecutive_fails=max_fails,
                auto_reset_sec=auto_reset,
                critical_plugins=critical,
                progress=progress,
                validate_targets=self._validate_inspection_targets if self._drain_targets else None,
                log_info=self._log_info,
                log_error=self._log_error,
                log_debug=self._log_debug,
                node_name=self.name,
                plugin_runner=self._plugin_runner,
                overflow=overflow,
            )

            # Task 2.2e: сторожа застоя — opt-in ключом процесса (умолчание framework — выключено).
            stall_s, problem = parse_stall_s(app_cfg.get(INBOX_STALL_KEY))
            if problem:
                self._log_warning(f"Process '{self.name}': {problem}")
            elif stall_s is not None and self._data_queue_depth() is None:
                self._log_warning(
                    f"Process '{self.name}': {INBOX_STALL_KEY}: глубина data-очереди недоступна — "
                    "предупреждение выключено"
                )
            elif stall_s is not None:
                self._inbox_watch = InboxWatch(self.name, f"{self.name}: кадры не принимаются", "inbox", stall_s)
                if getattr(self, "_pipeline_executor", None) is not None:
                    self._pipeline_watch = InboxWatch(self.name, f"{self.name}: обработка стоит", "pipeline", stall_s)

            # Запуск workers через WorkerManager
            if self.worker_manager:
                self.worker_manager.create_worker(
                    worker_name="data_receiver",
                    target=self._data_receiver.run_loop,
                    config={"execution_mode": "loop", "priority": "REALTIME"},
                    auto_start=True,
                )
                # bound-метод (не lambda): иначе WorkerManager.get_worker_status
                # не найдёт get_cycle_metrics через target.__self__ → нет FPS в GUI.
                self._pipeline_executor.bind_queue(self._chain_queue)
                self.worker_manager.create_worker(
                    worker_name="pipeline_executor",
                    target=self._pipeline_executor.run,
                    config={"execution_mode": "loop", "priority": "REALTIME"},
                    auto_start=True,
                )
                self._log_info(
                    f"GenericProcess[{self.name}]: data pipeline started ({len(processing_plugins)} processing plugins)"
                )

        # --- SourceProducer (для каждого source-плагина) ---
        # Общий на процесс HealthReporter (Task 2.2): produce()-фейлы кормят тот же
        # честный breaker, что и плагины через ctx.health — единый агрегат здоровья
        # процесса (тот же _health_state, что читает heartbeat).
        from ..health import HealthReporter, get_or_create_health_state

        health_state = get_or_create_health_state(self)
        breaker_backoff = app_cfg.get("source_breaker_backoff_sec", 1.0)

        self._source_producers: list[SourceProducer] = []
        for i, source_plugin in enumerate(source_plugins):
            producer = SourceProducer(
                plugin=source_plugin,
                shm_middleware=shm_middleware,
                send_fn=send_data,
                chain_targets=chain_targets,
                target_fps=source_fps,
                log_info=self._log_info,
                log_error=self._log_error,
                log_debug=self._log_debug,
                node_name=self.name,
                plugin_runner=self._plugin_runner,
                health=HealthReporter(health_state, source=source_plugin.name),
                breaker_backoff_sec=breaker_backoff,
                # Task 5.4 (ADR-PMM-034): runner кладёт событие готовности системы на
                # экземпляр до initialize(); нет (юниты, SRM-mode) → без ожидания.
                ready_event=getattr(self, "_sources_ready_event", None),
                log_warning=self._log_warning,
                # Task 1.1 (system-run-state): событие работы системы — runner кладёт его
                # атрибутом ``_run_event`` до initialize(); нет → гейта нет. ``run_gated: false``
                # в конфиге source-плагина — источник гейт не смотрит (превью).
                run_event=getattr(self, "_run_event", None),
                run_gated=self._orchestrator.config_of(source_plugin).get("run_gated", True) is not False,
                drain_source=drain_source,
                source_epoch=getattr(self, "_inspection_epochs", {}).get(self.name),
                validate_targets=self._validate_inspection_targets if self._drain_targets else None,
            )
            if drain_source:
                self._drain_snapshot = producer.drain_snapshot
                self._inspection_snapshot = producer.inspection_snapshot
                self._capture_error = producer.capture_error
            self._source_producers.append(producer)

            if self.worker_manager:
                worker_name = f"source_producer_{source_plugin.name}"
                self.worker_manager.create_worker(
                    worker_name=worker_name,
                    target=producer.run_loop,
                    config={"execution_mode": "loop", "priority": "REALTIME"},
                    auto_start=True,
                )
                self._log_info(f"GenericProcess[{self.name}]: source '{source_plugin.name}' producer started")

    def _handle_shm_release(self, msg: dict, shm_middleware) -> None:
        """Ф7 G.5.d-2 (В3): owner-handler release-пачки zero-copy займов.

        Consumer, дочитав view, шлёт ``{type:"shm_release", data:{releases:[...]}}`` →
        event_dispatcher → сюда. Делегируем в middleware (release_slots само no-op без
        loan-протокола). Ошибка/битый конверт не роняет процесс (наблюдаемость через
        лог); потеря release покрыта В1-страховкой + reclaim (G.5.e).

        LIVE-2: ``data.evicted=True`` — пачка пришла от транспорта, вытеснившего кадр из
        полной очереди до прочтения (RouterManager._on_frame_evicted), а не от дочитавшего
        потребителя. Современные тикеты содержат имя сегмента и поколение записи;
        ``evicted=True`` сохраняет отдельный счётчик вытеснений.
        """
        try:
            data = msg.get("data", {}) if isinstance(msg, dict) else {}
            releases = data.get("releases", []) if isinstance(data, dict) else []
            evicted = bool(data.get("evicted")) if isinstance(data, dict) else False
            if releases:
                shm_middleware.release_slots(releases, evicted=evicted)
        except Exception as exc:  # noqa: BLE001 — release не критичен для такта
            self._log_error(f"GenericProcess[{self.name}]: shm_release handler error: {exc}")

    def _handle_shm_reclaim(self, msg: dict, shm_middleware) -> None:
        """Ф7 G.5.e (В3): owner-handler reclaim'а. Supervisor по confirmed-death соседа
        шлёт ``{data:{dead_reader}}`` → освобождаем зависшие займы мёртвого читателя.
        Битый конверт не роняет процесс."""
        try:
            data = msg.get("data", {}) if isinstance(msg, dict) else {}
            dead_reader = data.get("dead_reader", "") if isinstance(data, dict) else ""
            if dead_reader:
                shm_middleware.reclaim_reader(dead_reader)
        except Exception as exc:  # noqa: BLE001 — reclaim не критичен для такта
            self._log_error(f"GenericProcess[{self.name}]: shm_reclaim handler error: {exc}")

    def _attach_io_peek(self, app_cfg: dict) -> None:
        """Подключить io-debug publisher к PluginRunner (opt-in, по умолчанию вкл).

        Читает секцию процесса ``io_peek: {enabled, rate_hz, head_len}``. Когда
        включено — вешает pre/post-хуки IoPeekPublisher, публикующие O(1) сводку
        in/out каждого плагина в ``processes.{proc}.plugins.{plugin}.io_peek``
        (throttle rate_hz). Выключено или нет state_proxy → хуки не вешаются,
        раннер остаётся пустым (нулевой overhead, гарантия Этапа 4).
        """
        cfg = app_cfg.get("io_peek", {}) or {}
        if not cfg.get("enabled", True):
            return
        # Живой StateProxy — в self._state_proxy (GenericProcess._init_custom_managers,
        # шаг 6, ДО _init_application_threads; конструкторный прокси туда же). Публичный
        # self.state_proxy — страховка для подклассов, обходящих _init_custom_managers.
        state_proxy = getattr(self, "_state_proxy", None) or getattr(self, "state_proxy", None)
        if state_proxy is None:
            self._log_info(f"GenericProcess[{self.name}]: io-debug отключён (нет state_proxy)")
            return
        from ..plugins.io_peek import IoPeekPublisher

        publisher = IoPeekPublisher(
            state_proxy=state_proxy,
            process_name=self.name,
            rate_hz=cfg.get("rate_hz", 1.0),
            head_len=cfg.get("head_len", 3),
            log_error=self._log_error,
        )
        publisher.attach(self._plugin_runner)
        # Держим ссылку (хуки — bound-методы publisher, иначе GC).
        self._io_peek_publisher = publisher
        self._log_info(f"GenericProcess[{self.name}]: io-debug publisher активен (rate={cfg.get('rate_hz', 1.0)} Гц)")
