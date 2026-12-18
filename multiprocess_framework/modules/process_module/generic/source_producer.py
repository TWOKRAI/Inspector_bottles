"""SourceProducer — produce()-loop для source-плагинов.

plugin.produce() → FrameShmMiddleware.strip_and_write() → IPC send в chain_targets.
Темп target FPS — ``FramePacer`` (perf_counter + абсолютное расписание, Task 4.3a).

Используется GenericProcess как LOOP worker.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from ..plugins.base import ProcessModulePlugin
from uuid import uuid4
from ..health import IHealthReporter
from . import frame_trace
from . import perf_probes
from .cycle_metrics import CycleMetricsRecorder
from .pacing import FramePacer
from .plugin_runner import PluginRunner
from ...router_module.middleware.frame_shm_middleware import FrameShmMiddleware

#: Backoff (сек) при открытом produce-breaker: вместо горячего цикла ошибок на
#: мёртвом источнике спим дольше, отдавая CPU. Держим отзывчивость на stop_event
#: порциями внутри smart-sleep.
DEFAULT_BREAKER_BACKOFF_SEC = 1.0

#: Task 5.4: срок ожидания готовности системы перед первым produce() (сек). Истёк →
#: WARNING «preroll» и старт: сломанный PM не должен держать источник вечно. Читается в
#: момент ожидания (глобал модуля), не зашит дефолтом параметра — тесты подменяют.
DEFAULT_PREROLL_TIMEOUT_S = 10.0

#: Кусок ожидания готовности: между кусками проверяются stop_event и срок.
_PREROLL_SLICE_S = 0.05


class SourceProducer:
    """Produce-loop для source-плагинов.

    Args:
        plugin: source-плагин с методом produce()
        shm_middleware: для записи frame в SHM
        send_fn: callable для отправки IPC
        chain_targets: куда отправлять items
        target_fps: целевой FPS (для throttle)
        log_info: callback
        log_error: callback
        health: honest-репортер здоровья (Task 2.2). produce()-фейлы кормят его
            breaker (report_error), успех — record_success. None → no-op (юниты/
            обратная совместимость): поведение как раньше, только без наблюдаемости.
        breaker_backoff_sec: сон при открытом breaker (вместо target_interval).
        ready_event: событие готовности системы (Task 5.4, ADR-PMM-034). Не None →
            ``run_loop`` до первого ``produce()`` ждёт его (кусками, срок
            ``DEFAULT_PREROLL_TIMEOUT_S``); None → без ожидания, поведение прежнее.
            Источник событие только читает — взводит его один PM.
        log_warning: callback предупреждения (срок preroll истёк). None → строка не пишется.
        run_event: событие работы системы (Task 1.1 плана system-run-state). Не None и
            ``run_gated`` истинен → при снятом событии ``run_loop`` не зовёт ``produce()``
            (ветка паузы: сброс темпа, сон 0.05 с, без срока). None → гейта нет.
            Источник событие только читает — взводит и снимает его один PM.
        run_gated: ключ конфига source-плагина (умолчание ``True``). ``False`` → источник
            не смотрит на ``run_event``, кадры идут и в ``ready`` (превью).
    """

    def __init__(
        self,
        plugin: ProcessModulePlugin,
        shm_middleware: FrameShmMiddleware | None,
        send_fn: Callable,
        chain_targets: list[str],
        target_fps: float = 25.0,
        log_info: Callable[[str], None] | None = None,
        log_error: Callable[[str], None] | None = None,
        log_debug: Callable[[str], None] | None = None,
        node_name: str = "",
        plugin_runner: PluginRunner | None = None,
        health: IHealthReporter | None = None,
        breaker_backoff_sec: float = DEFAULT_BREAKER_BACKOFF_SEC,
        ready_event: Any | None = None,
        log_warning: Callable[[str], None] | None = None,
        run_event: Any | None = None,
        run_gated: bool = True,
        drain_source: bool = False,
        validate_targets: Callable[[list[str]], None] | None = None,
        source_epoch: str | None = None,
    ) -> None:
        self._plugin = plugin
        self._epoch = (source_epoch or uuid4().hex) if drain_source else None
        self._validate_targets = validate_targets
        self._shm = shm_middleware
        # Единый шов вызова produce() (pre/post-хуки → io-debug, Этап 5). Default —
        # пустой раннер без хуков (поведение идентично прямому plugin.produce()).
        self._runner = plugin_runner or PluginRunner(log_error=log_error)
        self._send = send_fn
        self._chain_targets = chain_targets
        # Имя процесса-узла — для frame-trace (transport from/to, process node).
        self._node = node_name
        self._target_interval = 1.0 / max(target_fps, 1.0)
        self._log_info = log_info or (lambda msg: None)
        self._log_error = log_error or (lambda msg: None)
        self._log_warning = log_warning or (lambda msg: None)
        self._ready_event = ready_event
        # Preroll отрабатывает один раз за жизнь продюсера (повторный run_loop — не ждём).
        self._preroll_done = ready_event is None
        # Task 1.1 (system-run-state): гейт работы. Только чтение события, без срока.
        self._run_event = run_event
        self._run_gated = run_gated
        self._has_pending_output = getattr(plugin, "has_pending_output", None)
        output_ready = getattr(plugin, "output_ready_event", None)
        self._output_ready = output_ready if isinstance(output_ready, threading.Event) else None
        # Kwargs-safe no-op по умолчанию (F6d, ревью 2026-07-13): реальный
        # ProcessModule._log_debug тоже kwargs-safe (несёт trace_id=... как extra
        # для LogRecord, Ф7 G.6). Периодический per-frame TRACE снят в Ф7 G.1 —
        # latency этапов теперь через perf_probes (см. self._perf ниже).
        self._log_debug = log_debug or frame_trace.noop_log
        # Honest produce-breaker (Task 2.2). context-тег фиксируем на источнике,
        # чтобы last_error показывал, ЧЕЙ produce() падает.
        self._health = health
        self._health_context = f"produce:{getattr(plugin, 'name', '') or 'source'}"
        self._breaker_backoff = max(0.0, float(breaker_backoff_sec))

        # Тайминг цикла (produce + send + smart-sleep) для телеметрии GUI.
        # target_interval = 1/target_fps, поэтому effective_hz ≈ фактический FPS.
        self._cycle_metrics = CycleMetricsRecorder(target_interval_s=self._target_interval)
        # Task 4.3a: темп по абсолютному расписанию на perf_counter (см. pacing.py).
        self._pacer = FramePacer(self._target_interval)
        # HP-1 (Ф7 G.1): per-stage latency (capture/send), за флагом FW_PERF_PROBES,
        # дефолт OFF — см. perf_probes.py.
        self._perf = perf_probes.LatencyProbes()

    def get_cycle_metrics(self) -> dict:
        """Снимок тайминга цикла (потокобезопасно).

        WorkerManager.get_worker_status подмешивает результат в статус воркера →
        heartbeat → ProcessMonitor.state.fps/latency_ms → GUI. При включённых
        perf-пробах (FW_PERF_PROBES=1) дополнительно несёт ``perf_probes``:
        p50/p99/count по этапам capture/send (HP-1, Ф7 G.1).
        """
        metrics = self._cycle_metrics.get_cycle_metrics()
        metrics["pacer_late"] = self._pacer.late
        if perf_probes.enabled():
            metrics["perf_probes"] = self._perf.get_stats()
        return metrics

    def run_loop(self, stop_event: threading.Event, pause_event: threading.Event) -> None:
        """LOOP worker: produce() → SHM write → IPC send.

        Темп: ``FramePacer`` — дедлайн такта от предыдущего дедлайна, время produce()
        поглощается интервалом, опоздание не досылается пачкой (Task 4.3a).

        КОНТРАКТ КООПЕРАТИВНОСТИ: цикл проверяет ``stop_event`` каждую итерацию,
        но НЕ может прервать блокирующий ``produce()`` извне (Python-потоки не
        прерываемы). Поэтому source-плагин ОБЯЗАН делать produce() кооперативным —
        не блокировать дольше ~2 интервалов кадра (короткий таймаут захвата, возврат
        ``[]`` при отсутствии кадра). Иначе worker не остановится за дедлайн
        ``stop_all_workers`` → ``terminate()`` (5с-лаг switch + утечка ресурса).
        """
        if not self._wait_preroll(stop_event):
            return

        while not stop_event.is_set():
            # Пауза воркера или закрытый гейт работы (Task 1.1): та же ветка, без срока.
            if pause_event.is_set() or (
                self._run_event is not None
                and self._run_gated
                and not self._run_event.is_set()
                and not (self._has_pending_output and self._has_pending_output())
            ):
                self._pacer.reset()  # после паузы расписание — от «сейчас»
                time.sleep(0.05)
                continue

            # B-1 (main d19e09d0): часы темпа — perf_counter, НЕ monotonic. На Windows monotonic =
            # GetTickCount64 с шагом 15.6 мс: 33.3 мс округлялись до трёх тиков → 21 fps вместо 30.
            t_start = time.perf_counter()

            # Снимок кумулятивного счётчика ошибок ДО produce() — чтобы отличить
            # честно-успешную итерацию от той, где плагин ПРОГЛОТИЛ ошибку внутри
            # (contain→report→degrade, M-err-1/2, волна C): такой плагин ловит отказ
            # железа/соседа в своём produce(), зовёт ctx.health.report_error и
            # возвращает [] — produce() НЕ бросает, но итерация НЕ успешна.
            errors_before = self._health.error_count if self._health is not None else 0

            produce_failed = False
            try:
                # Вызов через PluginRunner — единый шов с pre/post-хуками (io-debug).
                # HP-1: perf-проба этапа "capture" — за флагом FW_PERF_PROBES, дефолт
                # OFF (см. perf_probes.py), при off — ноль вызовов perf_counter.
                with self._perf.measure("capture"):
                    items = self._runner.call_produce(self._plugin)
            except NotImplementedError as e:
                # Task 1.3b: раньше отказ шёл ТОЛЬКО в _log_error — источник
                # останавливается НАВСЕГДА (stop_event.set() ниже), а плоскость
                # ошибок об этом не узнавала вовсе. Один коннектор: если health
                # подключён — факт и голос идут туда (тот же держатель окон, что
                # у обычных produce()-фейлов ниже); без health (юниты/legacy) —
                # запасной прямой лог, чтобы отказ не стал немым целиком.
                if self._health is not None:
                    self._health.report_error(e, context=self._health_context)
                else:
                    self._log_error(f"SourceProducer: {self._plugin.name} не реализует produce()")
                stop_event.set()
                return
            except Exception as e:
                items = []
                produce_failed = True
                # Honest produce-breaker (Task 2.2): кормим тот же счётчик, что и
                # плагины — N подряд produce()-фейлов откроют breaker → health degraded.
                # Task 1.3b: _log_error безусловный дублировал этот же инцидент —
                # один коннектор: health.report_error, когда он есть; иначе лог,
                # чтобы отказ остался видимым без health (юниты/legacy).
                if self._health is not None:
                    self._health.report_error(e, context=self._health_context)
                else:
                    self._log_error(f"SourceProducer: {self._plugin.name}.produce() error: {e}")

            # record_success сбрасывает подряд-счётчик breaker → закрывает деградацию.
            # Зовём ТОЛЬКО если итерация честно успешна: produce() не бросил И плагин
            # не отчитался об ошибке внутри (error_count не вырос). Иначе безусловный
            # record_success «съедал» бы report_error флагман-источников
            # (capture/camera_service ловят ошибку внутри и возвращают []) —
            # breaker никогда бы не открылся, degrade не наступил (баг Ф2 prod-пути).
            if not produce_failed and self._health is not None:
                if self._health.error_count == errors_before:
                    self._health.record_success()

            # Штамп времени захвата → метаданные кадра (едут через всю цепочку как
            # item["capture_ts"]). На выходе пайплайна (дисплей) считается
            # сквозная задержка now - capture_ts. time.time() (wall) —
            # кросс-процессно сравнимо на одной машине.
            # produce-спан пишет декоратор frame_trace.traced (авто на produce()).
            # Ф7 G.6: trace_id назначается ЗДЕСЬ — единственное место рождения кадра
            # (звено 1) — до TRACE-лога ниже, чтобы он тоже мог нести trace_id.
            # T8 (ADR-177): запасной штамп ``capture_ns`` = time.perf_counter_ns() (int,
            # монотонная шкала, общая у процессов одной машины), ставится НА ITEM поштучно
            # (не один на пачку, как ``capture_ts``). Штамп плагина-int (включая 0) не
            # перезаписывается; ``None`` или не-int (float, str, bool) = штамп отсутствует,
            # продюсер ставит запасной: кадр без валидного штампа потребитель отверг бы.
            # ``group_id`` не назначается.
            capture_ts = time.time()
            for item in items:
                if isinstance(item, dict):
                    item.setdefault("capture_ts", capture_ts)
                    if type(item.get("capture_ns")) is not int:  # точный int: bool не считается штампом
                        item["capture_ns"] = time.perf_counter_ns()
                    frame_trace.ensure_trace_id(item)

            # Отправить каждый item (HP-1: perf-проба этапа "send" — за флагом
            # FW_PERF_PROBES, дефолт OFF, см. perf_probes.py).
            with self._perf.measure("send"):
                for item in items:
                    # Ф3.3: записи, сделанные при отправке этого кадра, несут его
                    # trace_id. Пер-item, а не на всю пачку: produce может отдать
                    # несколько кадров, и у каждого след свой.
                    with frame_trace.log_correlation(item):
                        self._send_item(item)

            # Backoff при открытом produce-breaker (Task 2.2): не жечь CPU в горячем
            # цикле ошибок на мёртвом источнике — спим breaker_backoff (обычно >>
            # интервала кадра). Иначе — обычный smart-sleep до target FPS.
            if self._health is not None and self._health.breaker_open:
                self._sleep_cooperative(self._breaker_backoff, stop_event)
            elif self._output_ready is not None and not items and not produce_failed:
                # После пустого опроса можно проснуться раньше. После выдачи сохраняем лимит FPS.
                self._pacer.wait(stop_event, self._output_ready)
            else:
                self._pacer.wait(stop_event)

            # Полный цикл (produce + send + sleep) → телеметрия.
            self._cycle_metrics.record(time.perf_counter() - t_start)

    def _wait_preroll(self, stop_event: threading.Event) -> bool:
        """Task 5.4: ждать готовности системы до первого ``produce()``.

        Кусками ``_PREROLL_SLICE_S`` с проверкой ``stop_event`` и срока между ними.
        Возвращает ``False`` — стоп пришёл во время ожидания (выйти без ``produce()`` и без
        WARNING); ``True`` — можно крутить цикл: событие взведено, истёк срок (ровно одна
        строка ``log_warning``) или ожидания не было (``ready_event is None``).
        """
        if self._preroll_done:
            return not stop_event.is_set()
        timeout_s = DEFAULT_PREROLL_TIMEOUT_S  # читаем в момент ожидания, см. константу
        deadline = time.perf_counter() + timeout_s
        ready = self._ready_event
        while not ready.is_set():
            if stop_event.is_set():
                return False
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                self._log_warning(
                    f"SourceProducer: {self._plugin.name} — preroll: событие готовности системы "
                    f"не пришло за {timeout_s} с, продолжаем цикл опроса с проверками готовности плагина"
                )
                break
            ready.wait(min(_PREROLL_SLICE_S, remaining))
        self._preroll_done = True
        return not stop_event.is_set()

    def _sleep_cooperative(self, sleep_time: float, stop_event: threading.Event) -> None:
        """Сон порциями с проверкой stop_event (отзывчивость на остановку).

        max(0.0, ...) защищает от race: между проверкой while и вычислением остатка
        время может «проскочить» за deadline — без max() в time.sleep() уйдёт
        отрицательное значение → ValueError.
        """
        if sleep_time <= 0:
            return
        deadline = time.perf_counter() + sleep_time
        while time.perf_counter() < deadline and not stop_event.is_set():
            time.sleep(max(0.0, min(0.01, deadline - time.perf_counter())))

    def drain_snapshot(self) -> dict:
        return {"epoch": self._epoch, "accepted": self._plugin.capture_watermark(), "error": self.capture_error()}

    def inspection_snapshot(self) -> dict:
        return {"epoch": self._epoch, **self._plugin.capture_status(), "error": self.capture_error()}

    def capture_error(self) -> str:
        check = getattr(self._plugin, "capture_error", None)
        return check() if callable(check) else ""

    def _send_item(self, item: dict) -> None:
        """IPC send одного item.

        P3.1.2: SHM-write (Claim Check) больше НЕ зовётся здесь явно — frame едет
        в ``msg["data"]`` и выносится в SHM router-send-middleware
        (``FrameShmMiddleware.strip_data_frame_on_send``, регистрируется в
        GenericProcess). Producer не знает про SHM.
        """
        # Routing: item["target"] → per-item, else chain_targets
        if self._epoch is not None:
            item["inspection_key"] = (self._node, self._epoch, item["seq_id"])
        per_item_target = item.pop("target", None)
        targets = [per_item_target] if per_item_target else self._chain_targets
        if self._validate_targets is not None:
            self._validate_targets(targets)

        # data_type для корреляции в join-коллекторе: кадровые items от источника
        # помечаем "frame" (точно — только при наличии frame, чтобы не тегать heartbeat
        # и пр.). Плагин мог задать свой data_type — уважаем (setdefault).
        if "frame" in item:
            item.setdefault("data_type", "frame")

        # frame-trace: отметить отправителя/время → receiver посчитает transport.
        frame_trace.stamp_send(item, self._node)
        # Task 4.5d: штамп отправки для transport_ms — всегда (не под FW_FRAME_TRACE).
        # Читает и вынимает DataReceiver получателя.
        item["_t_sent_ns"] = time.perf_counter_ns()

        for target in targets:
            msg = {
                "target": target,
                "type": "data",
                "channel": "data",
                "data": item,
            }
            self._send(target, msg)
