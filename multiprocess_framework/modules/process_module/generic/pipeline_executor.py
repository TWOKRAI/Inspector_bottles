"""PipelineExecutor — исполнение chain плагинов по items.

chain_queue.get() → sequential plugin.process(items) → SHM write → IPC send.
Error policy (Q7): pass-through + circuit breaker.
Routing (Q1): item["target"] override, else chain_targets.

Используется GenericProcess как LOOP worker.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from ..plugins.base import ProcessModulePlugin
from . import frame_trace
from .cycle_metrics import CycleMetricsRecorder
from .inspection_progress import InspectionProgress
from .plugin_operation_step import PipelineStepNode, PluginOperationStep, SuspectTagStep
from .plugin_runner import PluginRunner
from ...chain_module import ChainRunnable, RunnableStep
from ...router_module.middleware.frame_shm_middleware import (
    SHM_VIEWS_KEY,
    FrameShmMiddleware,
    loan_release_ticket,
    send_loan_releases,
)
from ...router_module.middleware.not_inspected_marker import build_gap, build_marker, is_marker_collection


class PipelineExecutor:
    """Исполнение pipeline: chain of plugin.process() с error policy.

    Args:
        plugins: упорядоченный список processing-плагинов
        chain_targets: default routing targets (Q1)
        shm_middleware: для записи frame в SHM перед отправкой
        send_fn: callable для отправки IPC (process.send_message)
        max_consecutive_fails: порог circuit breaker (Q7)
        auto_reset_sec: время auto-reset circuit breaker
        critical_plugins: имена критических плагинов
        log_info: callback
        log_error: callback
    """

    def __init__(
        self,
        plugins: list[ProcessModulePlugin],
        chain_targets: list[str],
        shm_middleware: FrameShmMiddleware | None,
        send_fn: Callable,
        max_consecutive_fails: int = 5,
        auto_reset_sec: float = 60.0,
        critical_plugins: list[str] | None = None,
        log_info: Callable[[str], None] | None = None,
        log_error: Callable[[str], None] | None = None,
        log_debug: Callable[[str], None] | None = None,
        node_name: str = "",
        plugin_runner: PluginRunner | None = None,
        overflow: str = "latest",
        progress: InspectionProgress | None = None,
        validate_targets: Callable[[list[str]], None] | None = None,
    ) -> None:
        self._inspection_progress = progress
        self._validate_targets = validate_targets
        self._plugins = plugins
        self._chain_targets = chain_targets
        # Единый шов вызова process() (pre/post-хуки → io-debug, Этап 5). Default —
        # пустой раннер без хуков (поведение идентично прямому plugin.process()).
        self._runner = plugin_runner or PluginRunner(log_error=log_error)
        # Имя процесса-узла — для frame-trace (process-спан node, transport from).
        self._node = node_name
        if overflow not in ("latest", "every"):
            raise ValueError(f"overflow={overflow!r} — expected 'latest' or 'every'")
        self._overflow = overflow
        # Task 4.7d-2b: входы, замененные маркером stale_exec (только every); маркеры, прошедшие через узел.
        self._not_inspected_stale_exec = 0
        self._not_inspected_handled = 0
        # Число отказавших вызовов process(), независимо от размера пачки и breaker-счётчика.
        self._plugin_process_failures = 0
        self._shm = shm_middleware
        self._send = send_fn
        self._max_fails = max_consecutive_fails
        self._auto_reset_sec = auto_reset_sec
        self._critical_plugins = set(critical_plugins or [])
        self._log_info = log_info or (lambda msg: None)
        self._log_error = log_error or (lambda msg: None)
        # Kwargs-safe no-op по умолчанию. Периодический per-frame TRACE-лог снят
        # в Ф7 G.1 (был спамом каждый 30-й batch на hot path).
        self._log_debug = log_debug or (lambda msg: None)

        # Circuit breaker state per plugin
        self._consecutive_fails: dict[str, int] = {}
        self._bypassed: dict[str, bool] = {}
        self._bypassed_since: dict[str, float] = {}

        # Мост к chain_module (C6d): один PluginOperationStep на плагин —
        # stateless-обёртка, переиспользуется между батчами (на батч аллоцируются
        # только ChainRunnable + ChainContext из живых шагов). Порядок = порядок
        # плагинов; breaker-семантика остаётся здесь (см. _execute_chain).
        self._runnable_steps: list[RunnableStep] = [
            RunnableStep(
                node=PipelineStepNode(node_id=p.name, operation_ref=p.name),
                operation=PluginOperationStep(
                    plugin=p,
                    runner=self._runner,
                    on_success=self._on_plugin_success,
                    on_fail=self._on_plugin_fail,
                ),
                on_error="skip",
            )
            for p in self._plugins
        ]
        # Шаг-заглушка на позицию критического bypassed-плагина: тегирует текущие
        # items "suspect" (см. SuspectTagStep). Stateless — один инстанс на все
        # позиции/батчи; переиспользуется в _build_active_steps.
        self._suspect_step = RunnableStep(
            node=PipelineStepNode(node_id="suspect", operation_ref="suspect"),
            operation=SuspectTagStep(),
            on_error="skip",
        )
        # Мемоизация активных шагов: пересборка ТОЛЬКО при смене breaker-состояния
        # (две точки мутации: _on_plugin_fail открывает bypass, _check_auto_reset
        # сбрасывает). В стабильном окне (сотни батчей) переиспользуем один
        # ChainRunnable — happy-path (нет bypass) = частный случай кэша.
        self._active_runnable: ChainRunnable = ChainRunnable(self._build_active_steps())
        self._steps_dirty: bool = False
        # A mandatory terminal can have side effects. Keep its call separate
        # so a preceding detector never commits results from an overwritten view.
        self._inspection_prefix = None
        self._inspection_terminal = None
        if progress is not None and self._runnable_steps:
            if len(self._runnable_steps) > 1:
                self._inspection_prefix = ChainRunnable(self._runnable_steps[:-1])
            self._inspection_terminal = ChainRunnable(self._runnable_steps[-1:])

        # Тайминг цикла обработки для телеметрии GUI. Воркер queue-driven:
        # меряем только итерации с реальной работой (получен batch), а не
        # холостые spin'ы при пустой очереди — иначе effective_hz отражал бы
        # частоту опроса, а не пропускную способность обработки.
        # target_interval=0: воркер не throttle'ится, частота диктуется потоком.
        self._cycle_metrics = CycleMetricsRecorder(target_interval_s=0.0)

        # Очередь для bound-метода run() (worker target). Биндится через
        # bind_queue() — нужно, чтобы target воркера был bound-методом инстанса
        # (а не lambda): иначе WorkerManager.get_worker_status не находит
        # get_cycle_metrics через target.__self__ и FPS/latency не доедут до GUI.
        self._chain_queue: queue.Queue | None = None

        # Task 4.5a: EMA ожидания коллекции в chain_queue (мс); пишет только поток
        # исполнителя. Первый замер задаёт EMA, дальше сглаживание 0.1.
        self._queue_wait_ms = 0.0
        self._queue_wait_seen = False

        # Ф7 G.5.d-2 (В3): накопитель release-тикетов zero-copy займов по владельцам.
        # Флаш пачкой по порогу (амортизация границы; release НЕ на per-frame пути) +
        # на остановке ворки (не потерять хвост). Порог = боевая глубина кольца (≈coll).
        self._pending_releases: dict[str, list[dict]] = {}
        self._pending_release_count = 0
        self._release_batch_threshold = 8

    @property
    def overflow(self) -> str:
        """Политика переполнения latest|every (Task 4.7d-1: пока только хранится, поведения нет)."""
        return self._overflow

    @property
    def progress_count(self) -> int:
        """Task 2.2e: взятые и отработанные коллекции: кадры (``cycles``) плюс маркеры (``_not_inspected_handled``)."""
        return int(self._cycle_metrics.get_cycle_metrics()["cycles"]) + int(self._not_inspected_handled)

    def bind_queue(self, chain_queue: queue.Queue) -> None:
        """Привязать входную очередь для bound-метода run() (worker target)."""
        self._chain_queue = chain_queue

    def run(self, stop_event: threading.Event, pause_event: threading.Event) -> None:
        """Worker target (bound-метод инстанса → get_cycle_metrics подхватывается).

        Требует предварительного bind_queue(). Делегирует в run_loop().
        """
        if self._chain_queue is None:
            raise RuntimeError("PipelineExecutor.run() вызван без bind_queue() — очередь не привязана")
        self.run_loop(self._chain_queue, stop_event, pause_event)

    def get_cycle_metrics(self) -> dict:
        """Снимок тайминга цикла обработки (потокобезопасно).

        WorkerManager.get_worker_status подмешивает результат в статус воркера →
        heartbeat → ProcessMonitor.state.fps/latency_ms → GUI. Отражает только
        итерации с реальной обработкой batch'а (см. CycleMetricsRecorder в __init__).
        """
        metrics = self._cycle_metrics.get_cycle_metrics()
        metrics["queue_wait_ms"] = round(self._queue_wait_ms, 2)
        # Task 4.7d-2b: ключ есть всегда (ноль — показание); stale_exec — только у узла с политикой every.
        metrics["not_inspected_handled"] = self._not_inspected_handled
        metrics["paused_bypass_items"] = self._runner.paused_bypass_items
        metrics["plugin_process_failures"] = self._plugin_process_failures
        if self._overflow == "every":
            metrics["not_inspected_stale_exec"] = self._not_inspected_stale_exec
        return metrics

    def run_loop(
        self,
        chain_queue: queue.Queue,
        stop_event: threading.Event,
        pause_event: threading.Event,
    ) -> None:
        """LOOP worker: get items from queue → execute chain → send results.

        Args:
            chain_queue: очередь items от DataReceiver
            stop_event: сигнал остановки
            pause_event: сигнал паузы
        """
        try:
            while not stop_event.is_set():
                if pause_event.is_set():
                    time.sleep(0.05)
                    continue

                # Auto-reset circuit breakers
                self._check_auto_reset()

                try:
                    items = chain_queue.get(timeout=0.05)
                except queue.Empty:
                    # Ф7 G.5 ревью-фикс 6: idle-флаш — не копить release-тикеты, когда работы
                    # нет (иначе при малом трафике/глубоком кольце тикеты голодают, а
                    # владелец не освобождает слоты). Дёшево: no-op, если копить нечего.
                    if self._pending_release_count:
                        self._flush_releases()
                    continue

                # Task 4.5a: сколько коллекция прождала в очереди (метку ставит DataReceiver).
                # Маркер-коллекция в EMA не входит (4.7d-2): её ожидание — не ожидание кадра, иначе метрика врёт.
                enq = getattr(items, "enq_ts", None)
                if enq is not None and not is_marker_collection(items):
                    wait_ms = (time.perf_counter() - enq) * 1000.0
                    if self._queue_wait_seen:
                        self._queue_wait_ms += 0.1 * (wait_ms - self._queue_wait_ms)
                    else:
                        self._queue_wait_ms = wait_ms
                        self._queue_wait_seen = True

                # Тайминг полезной итерации (chain-обработка + send), без учёта
                # ожидания на пустой очереди. perf_counter (не monotonic): работа
                # субмиллисекундная, а monotonic на Windows имеет ~15мс гранулярность.
                t_start = time.perf_counter()

                # Ф3.3: ЗДЕСЬ главная точка корреляции. Обработка идёт в СВОЁМ
                # LOOP-воркере за очередью, то есть в другом потоке, чем приём, —
                # значит контекст приёмника сюда не долетает (ContextVar по потокам),
                # и записи плагинов остались бы без следа кадра. Накрываем весь такт,
                # включая _send_results: отправка результата — часть работы над этим
                # же кадром.
                with frame_trace.log_correlation(items):
                    self._run_batch(items, t_start)
        finally:
            self._flush_releases()

    def _run_batch(self, items: list[dict], t_start: float) -> None:
        """Один такт: цепочка → проверка view → отправка. Выделен ради Ф3.3.

        Тело такта уехало в метод, а не осталось под ``with``, по одной причине:
        ``continue`` внутри ``with`` в цикле читается как выход из такта, а на
        самом деле выходит и из контекста, и из итерации — при добавлении новой
        ветви это ровно то место, где след кадра протёк бы в следующий такт.
        Ранний ``return`` из метода такой двусмысленности не имеет.
        """
        # Task 4.7d-2b: коллекция из одних маркеров — мимо проверок view и мимо плагинов без accepts_markers.
        if is_marker_collection(items):
            if self._inspection_progress is not None:
                self._inspection_progress.fail("not_inspected")
            self._forward_markers(items, t_start)
            return

        # Единица счёта дропа — ВХОД батча (n_in), в обеих проверках (4.7d-2b). Маркеры stale_exec строим
        # ДО цепочки: плагин вправе заменить или мутировать dict'ы входа, а маркер несёт метаданные входа.
        n_in = len(items)
        every = self._overflow == "every"
        stale_markers = [build_marker(it, reason="stale_exec", source=self._node) for it in items] if every else []

        # Ф7 G.5.c: снять view-тикеты ВХОДНЫХ items ДО прогона — цепочка может
        # заменить item/frame, а re-check/release относятся к ВХОДНОМУ кадру (пока
        # плагины его читали, writer мог обернуть кольцо и перезаписать слот).
        view_tickets = self._collect_view_tickets(items)

        try:
            # Task 4.7c (C4): поколение входных view — ДО цепочки (чтение gen — микросекунды).
            # Кадр, порванный уже на входе (слот перезаписан, пока сообщение ждало в очереди), не
            # должен кормить плагины: цепочка отработала бы на порванных пикселях зря. Единица счёта
            # здесь — ВХОДНЫЕ сообщения батча: reader уже учёл ОДИН stale-дроп (``all()`` остановился на
            # первой ссылке), остальные N-1 входов доначисляем. Пост-проверка ниже считает так же (с 4.7d-2b —
            # по ВХОДАМ, а не по выходам цепочки). Займы освобождаем в любом случае.
            if view_tickets and not self._frame_views_valid(view_tickets):
                if self._inspection_progress is not None:
                    self._inspection_progress.fail("stale_input")
                if n_in > 1:
                    self._shm.note_stale_drops(n_in - 1)
                if every:
                    # Каждый вход заменяется маркером; цепочка идёт только для плагинов с accepts_markers.
                    self._not_inspected_stale_exec += n_in
                    self._forward_markers(stale_markers, t_start)
                    return
                self._cycle_metrics.record(time.perf_counter() - t_start)
                return

            progress = self._inspection_progress
            keys = None
            if progress is not None:
                keys = progress.begin(items)
                if keys is None:
                    self._cycle_metrics.record(time.perf_counter() - t_start)
                    return
                if self._inspection_terminal is None or any(self._bypassed.values()):
                    progress.fail("invalid_result")
                    self._cycle_metrics.record(time.perf_counter() - t_start)
                    return
                if self._inspection_prefix is not None:
                    items = self._inspection_prefix.execute(items, None).frame
                    if progress.begin(items) != keys:
                        progress.fail("changed_identity")
                        self._cycle_metrics.record(time.perf_counter() - t_start)
                        return
                # A result arriving from upstream is never this terminal's confirmation.
                for item in items:
                    item.pop("inspection_result", None)
                valid = not view_tickets or self._frame_views_valid(view_tickets)
                if valid:
                    items = self._inspection_terminal.execute(items, None).frame
            else:
                valid = True
                items = self._execute_chain(items)

            # Ф7 G.5.c (В1-пол): post-use re-check — слот перезаписан под живым view за
            # время обработки → результат на порванных пикселях. Ф7 G.5.d-2 (В3): consumer
            # ДОЧИТАЛ входные views → release займов владельцу (батч/async), НЕЗАВИСИМО от
            # исхода цепочки/re-check (читатель в любом случае закончил с этими слотами).
            valid = valid and (not view_tickets or self._frame_views_valid(view_tickets))

            # Stale view → ДРОП батча (проверяется РАНЬШЕ пустого выхода: вход потерян, даже если плагин вернул []).
            # Единица счётчика — ВХОД: reader уже учёл 1 (первая провалившаяся ссылка, ``all()``
            # останавливается), доначисляем остальные n_in - 1.
            if not valid:
                if progress is not None:
                    progress.fail("stale_result")
                if n_in > 1:
                    self._shm.note_stale_drops(n_in - 1)
                if every:
                    # Цепочка уже отработала на этих входах — маркеры идут прямо в отправку, минуя её.
                    # Task 5.3: n_in маркеров уезжают записью о разрыве (⌈n_in/GAP_CHUNK⌉ сообщений), счёт — по входам.
                    self._not_inspected_stale_exec += n_in
                    self._not_inspected_handled += n_in
                    self._send_results(build_gap(stale_markers))
                self._cycle_metrics.record(time.perf_counter() - t_start)
                return

            if progress is not None and keys is not None:
                progress.complete(keys, items)
            # Если items пустой после chain — ничего не отправляем (но release уже учтён).
            if not items:
                self._cycle_metrics.record(time.perf_counter() - t_start)
                return

            # Дверь отправки проверяет ТОЛЬКО views, что лежат на самом item: плагин, пересобравший dict
            # (например center_crop), их теряет. Каждый выход получает свои views + билеты входного батча
            # (без дублей по (name, gen)) в НОВОМ списке — вход не мутируется. Нет билетов — нет работы.
            if view_tickets:
                self._attach_batch_views(items, view_tickets)

            # Отправить результаты по IPC
            self._send_results(items)

            # Полный цикл обработки batch'а (chain + send) → телеметрия.
            self._cycle_metrics.record(time.perf_counter() - t_start)
        finally:
            # Keep all views leased until the final send has finished reading them.
            self._accumulate_releases(view_tickets)

    def _forward_markers(self, items: list[dict], t_start: float) -> None:
        """Пропустить коллекцию маркеров: без проверок view, цепочка — только для плагинов с accepts_markers.

        Шаги цепочки сами пропускают маркер мимо плагинов без ``accepts_markers`` (PluginOperationStep /
        SuspectTagStep). Маркер не несёт кадра, поэтому ``_attach_batch_views`` не нужен.

        Task 5.3: коллекция схлопывается в записи о разрыве (``build_gap``) ДО цепочки — плагин с
        ``accepts_markers`` и ``send_fn`` видят записи, а не маркер на кадр. Записей ⌈Σ count / GAP_CHUNK⌉ — только
        на входе из одних маркеров (узел рождения). Вход-запись неделим, и жадная упаковка даёт до ~2× больше:
        Σ count 4303 из записей 800/1500 и маркеров уехал 5 записями, а не 3 (``test_t53_hazards.py``).
        ``not_inspected_handled`` растёт на Σ ``count`` ВХОДА (кадры, а не записи): формула ADR-174 п. 5 — в items.

        Цикл в ``_cycle_metrics`` НЕ пишется (4.7d-2): работа над маркером — не обработка кадра, иначе
        ``effective_hz`` / ``cycle_duration_ms`` описывали бы смесь кадров и маркеров. ``t_start`` оставлен
        в сигнатуре ради вызывающих.
        """
        lost = sum(item.get("count", 1) for item in items)  # по входу: build_gap не вправе менять счёт
        out = self._execute_chain(build_gap(items))
        self._not_inspected_handled += lost
        self._send_results(out)

    def _execute_chain(self, items: list[dict]) -> list[dict]:
        """Прогон items через processing-плагины поверх ``ChainRunnable`` (C6d).

        Механика (дизайн §5(d) инкремент 1):
          - breaker-семантика (consecutive_fails/bypass/auto_reset/critical→suspect)
            остаётся ЗДЕСЬ, вне chain_module;
          - шаги строятся по breaker-состоянию (``_build_active_steps``): живые
            плагины + ``SuspectTagStep`` на позициях критических bypassed;
          - ошибку плагина ловит ``PluginOperationStep`` (тег not_inspected +
            ``_on_plugin_fail``-репорт), ``on_error`` шага всегда ``skip`` —
            ``apply_on_error_policy`` chain_module не задействуется.

        Единый вызов ``ChainRunnable.execute`` прогоняет ВСЮ цепочку живых плагинов
        внутри одного воркера, без IPC между звеньями (бюджет границ процесса,
        перф-ревью 2026-07-12): ``_send_results`` вызывается вызывающим ПОСЛЕ, один раз.
        """
        # ChainRunnable — sequential-движок: current_frame стартует как items,
        # каждый шаг возвращает новые items (замена выхода). Пустой батч на входе
        # или после шага → следующие шаги no-op (см. PluginOperationStep).
        if self._steps_dirty:
            self._active_runnable = ChainRunnable(self._build_active_steps())
            self._steps_dirty = False
        result = self._active_runnable.execute(items, None)
        return result.frame

    def _collect_view_tickets(self, items: list[dict]) -> list[dict]:
        """Ф7 G.5.c/d-2: снять входные zero-copy view-ссылки items — для re-check и release.

        Task 4.4: тикет = сама ссылка ``{owner, slot, idx, gen, name}`` из процесс-локального
        ``item["_shm_views"]`` (её пишет ``restore_frame`` для каждого массива, восстановленного
        view; мета view на проводе больше не ездит). Пусто, если zero-copy не использовался
        (нет middleware / нет ``_shm_views``) — ноль оверхеда на не-view пути. Ссылки крупных
        ключей входят в тот же список (C5): re-check и release охватывают и их."""
        if self._shm is None:
            return []
        tickets: list[dict] = []
        for it in items:
            views = it.get(SHM_VIEWS_KEY)
            if isinstance(views, list):
                tickets.extend(ref for ref in views if isinstance(ref, dict) and ref.get("name"))
        return tickets

    @staticmethod
    def _attach_batch_views(items: list[dict], view_tickets: list[dict]) -> None:
        """Записать в каждый выходной item ``_shm_views`` = его собственные views + ``view_tickets``
        батча, без дублей по (name, gen). Новый список на item (общий список между выходами дал бы
        сквозную мутацию при fan-out)."""
        for item in items:
            merged: list[dict] = []
            seen: set[tuple] = set()
            own = item.get(SHM_VIEWS_KEY)
            for ref in [*(own if isinstance(own, list) else ()), *view_tickets]:
                if not isinstance(ref, dict):
                    continue
                key = (ref.get("name"), ref.get("gen"))
                if key not in seen:
                    seen.add(key)
                    merged.append(ref)
            item[SHM_VIEWS_KEY] = merged

    def _frame_views_valid(self, view_tickets: list[dict]) -> bool:
        """Ф7 G.5.c: все ли входные view пережили обработку (слот не перезаписан — поколение
        слота равно ``ref["gen"]``). Любой drift → False (reader уже учёл ОДИН stale-дроп —
        ``all()`` останавливается на первой ссылке; остальные выходы батча доначисляет ``_run_batch``
        через ``note_stale_drops``) → батч дропается."""
        return all(self._shm.frame_view_valid(ref) for ref in view_tickets)

    def _loan_active(self) -> bool:
        """Ф7 G.5 ревью-фикс 13: активен ли loan-протокол (публичный контракт middleware)."""
        return self._shm is not None and getattr(self._shm, "loan_protocol_enabled", False)

    def _release_threshold(self) -> int:
        """Ф7 G.5 ревью-фикс 6: порог флаша НЕ выше реальной глубины кольца owner'а —
        иначе тикеты не набираются (в кольце max coll занятых слотов) и free-list
        голодает перманентно. Плюс idle-флаш на пустой очереди страхует от голодания."""
        depth = getattr(self._shm, "ring_depth", self._release_batch_threshold)
        return max(1, min(self._release_batch_threshold, depth))

    def _accumulate_releases(self, view_tickets: list[dict]) -> None:
        """Ф7 G.5.d-2 (В3): накопить release-тикеты по владельцам; флаш пачкой по порогу
        (амортизация границы — release НЕ на per-frame критическом пути). Активно только
        под loan-протоколом (иначе ноль оверхеда)."""
        if not view_tickets or not self._loan_active():
            return
        for ref in view_tickets:
            owner = ref.get("owner")
            if not owner or ref.get("idx", -1) < 0:
                continue
            self._pending_releases.setdefault(owner, []).append(loan_release_ticket(ref, self._node))
            self._pending_release_count += 1
        if self._pending_release_count >= self._release_threshold():
            self._flush_releases()

    def _flush_releases(self) -> None:
        """Ф7 G.5.d-2: отправить накопленные release пачкой каждому владельцу через
        SYSTEM-очередь (надёжная, её поллит SystemThreads → event_dispatcher → handler).
        Ф7 G.5 ревью-фикс 16: ``queue_type="system"`` ОБЯЗАТЕЛЕН — иначе type="shm_release"
        падает в data-очередь (её поллит DataReceiver как кадр), release НЕ доставляется.
        Один конверт со списком тикетов на владельца."""
        if not self._pending_releases:
            return
        for owner, releases in self._pending_releases.items():
            if not releases:
                continue
            send_loan_releases(self._send, owner, releases, self._log_error, "release flush")
        self._pending_releases = {}
        self._pending_release_count = 0

    def _build_active_steps(self) -> list[RunnableStep]:
        """Шаги chain на текущем breaker-состоянии, в порядке плагинов.

        Позиционная семантика suspect (breaker остаётся вне chain_module):
          - живой (не bypassed) плагин → его ``PluginOperationStep``;
          - критический bypassed → ``SuspectTagStep`` НА ЕГО ПОЗИЦИИ (тегирует items,
            существующие в этот момент прохода, — не выбрасывается из цепочки, иначе
            downstream-плагин или замена списка потеряли бы тег);
          - некритический bypassed → пропуск (просто нет шага).
        """
        steps: list[RunnableStep] = []
        for plugin, step in zip(self._plugins, self._runnable_steps):
            if not self._bypassed.get(plugin.name, False):
                steps.append(step)
            elif plugin.name in self._critical_plugins:
                steps.append(self._suspect_step)
        return steps

    def _on_plugin_success(self, plugin_name: str) -> None:
        """Успешный вызов плагина — сбросить счётчик consecutive fails (breaker)."""
        self._consecutive_fails[plugin_name] = 0

    def _on_plugin_fail(self, plugin_name: str, exc: Exception) -> None:
        """Фейл плагина — инкремент счётчика, открыть breaker при достижении порога.

        Тег ``inspection_status="not_inspected"`` ставит сам ``PluginOperationStep``
        (адаптер); лог фейла — здесь, единым каналом (см. LOW-фикс ревью).
        """
        self._plugin_process_failures += 1
        self._log_error(f"PipelineExecutor: {plugin_name}.process() error: {exc}")
        fails = self._consecutive_fails.get(plugin_name, 0) + 1
        self._consecutive_fails[plugin_name] = fails

        if fails >= self._max_fails:
            self._bypassed[plugin_name] = True
            self._bypassed_since[plugin_name] = time.monotonic()
            self._steps_dirty = True  # breaker открылся → пересобрать шаги
            level = "CRITICAL" if plugin_name in self._critical_plugins else "WARNING"
            self._log_error(
                f"PipelineExecutor [{level}]: circuit breaker OPEN for '{plugin_name}' ({fails} consecutive fails)"
            )

    def _send_results(self, items: list[dict]) -> None:
        """Отправить items по IPC. Routing: item['target'] → per-item, else chain_targets."""
        for item in items:
            # P3.1.2: SHM-write (Claim Check) больше НЕ зовётся здесь явно — frame
            # едет в msg["data"] и выносится в SHM router-send-middleware
            # (FrameShmMiddleware.strip_data_frame_on_send, регистрируется в GenericProcess).
            # Определить targets
            per_item_target = item.pop("target", None)
            targets = [per_item_target] if per_item_target else self._chain_targets
            if self._validate_targets is not None and "inspection_key" in item:
                self._validate_targets(targets)

            # data_type для корреляции в join-коллекторе: кадровый выход плагина
            # (напр. детектор шлёт frame в overlay_draw) помечаем "frame", если плагин
            # не задал свой data_type (line_filter ставит "overlay" — уважаем setdefault).
            if "frame" in item:
                item.setdefault("data_type", "frame")

            # frame-trace: отметить отправителя/время → receiver посчитает transport.
            frame_trace.stamp_send(item, self._node)
            # Task 4.5d: штамп отправки для transport_ms — всегда (не под FW_FRAME_TRACE),
            # один на item до цикла по targets. Читает и вынимает DataReceiver получателя.
            item["_t_sent_ns"] = time.perf_counter_ns()

            # Отправить в каждый target
            for target in targets:
                msg = {
                    "target": target,
                    "type": "data",
                    "channel": "data",
                    "data": item,
                }
                self._send(target, msg)

    def _check_auto_reset(self) -> None:
        """Auto-reset bypassed плагинов после timeout."""
        now = time.monotonic()
        for name in list(self._bypassed.keys()):
            if not self._bypassed[name]:
                continue
            since = self._bypassed_since.get(name, now)
            if now - since >= self._auto_reset_sec:
                self._bypassed[name] = False
                self._consecutive_fails[name] = 0
                self._steps_dirty = True  # breaker сброшен → пересобрать шаги
                self._log_info(f"PipelineExecutor: circuit breaker RESET for '{name}'")

    def is_bypassed(self, plugin_name: str) -> bool:
        """Проверить, обходится ли плагин circuit breaker."""
        return self._bypassed.get(plugin_name, False)
