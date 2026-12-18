"""DataReceiver — компонент приёма IPC и трансформации в items.

Receive loop:
  IPC msg → FrameShmMiddleware.restore_frame() → item → ItemCollector.on_item()
  Периодически: ItemCollector.check_timeouts()

Используется GenericProcess как LOOP worker.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

from . import frame_trace
from . import perf_probes
from .cycle_metrics import CycleMetricsRecorder
from ...router_module.middleware.frame_shm_middleware import (
    SHM_DROPPED_KEY,
    SHM_REFS_KEY,
    SHM_VIEWS_KEY,
    FrameShmMiddleware,
    loan_ref_identity,
    loan_release_ticket,
    send_loan_releases,
)
from ...router_module.middleware.not_inspected_marker import (
    GAP_CHUNK,
    GAP_MAX_BYTES,
    build_marker,
    is_marker,
    marker_payload_bytes,
    meta_from_msg,
)
from .collector_registry import ItemCollector


class _StampedBatch(list):
    """Коллекция items с меткой постановки в очередь (``perf_counter``).

    Метку читает PipelineExecutor, чтобы посчитать ожидание в chain_queue. Остаётся
    обычным ``list`` для всех потребителей.
    """

    __slots__ = ("enq_ts",)


class _MarkerBatch(_StampedBatch):
    """Коллекция ИЗ ОДНИХ маркеров ``not_inspected`` (4.7d-2).

    Любая маркер-коллекция, которую приёмник кладёт в ``chain_queue`` (замена при lag, stale_restore, IPC-маркер,
    результат склейки), — этого типа. Тип заменяет проход по items под ``chain.mutex``: ``_bound_lag`` и
    ``_coalesce_markers`` спрашивают ``isinstance`` — O(1) вместо O(число маркеров) на каждый кадр.
    """

    __slots__ = ("payload_bytes",)

    def __init__(self, items):
        super().__init__(items)
        self.payload_bytes = sum(marker_payload_bytes(item) for item in self)

    def can_merge(self, other: _MarkerBatch) -> bool:
        return len(self) + len(other) <= GAP_CHUNK and self.payload_bytes + other.payload_bytes <= GAP_MAX_BYTES

    def merge(self, other: _MarkerBatch) -> None:
        self.extend(other)
        self.payload_bytes += other.payload_bytes


class DataReceiver:
    """Приём data-plane IPC → item → ItemCollector → chain_queue.

    Args:
        receive_fn: callable для получения IPC сообщений (process.receive_message)
        shm_middleware: FrameShmMiddleware для восстановления frame из SHM
        item_collector: ItemCollector (буфер fan-in/join, DI из Plugins/_shared/fanin)
        chain_queue: очередь для готовых коллекций items → PipelineExecutor
        lag_alert_threshold_sec: порог для backpressure alert (Q6)
        log_info: callback для логирования
        log_error: callback для ошибок
    """

    def __init__(
        self,
        receive_fn: Callable,
        shm_middleware: FrameShmMiddleware | None,
        item_collector: ItemCollector,
        chain_queue: queue.Queue,
        lag_alert_threshold_sec: float = 2.0,
        log_info: Callable[[str], None] | None = None,
        log_error: Callable[[str], None] | None = None,
        log_debug: Callable[[str], None] | None = None,
        node_name: str = "",
        max_lag_items: int = 0,
        clock: Callable[[], float] | None = None,
        inflight_budget: int = 0,
        ipc_depth_fn: Callable[[], int | None] | None = None,
        overflow: str = "latest",
        release_send_fn: Callable | None = None,
    ) -> None:
        self._receive = receive_fn
        # Ф7 G.5.a — снятие двойной конверсии на data-plane. Флаг читается ОДИН раз
        # (не на кадр): FW_DATA_PLANE_DICTS on → просим router отдавать plain dict
        # (return_messages=False), без пересборки Message.from_dict → to_dict() ниже.
        # Дефолт off = бит-в-бит прежнее (router рождает Message, guard to_dict его
        # разбирает). Откат = флаг off.
        from multiprocess_framework.modules.config_module.feature_flags import is_enabled

        self._return_messages = not is_enabled("FW_DATA_PLANE_DICTS")
        # Имя процесса-узла — для frame-trace transport-спана (from -> node).
        self._node = node_name
        self._shm = shm_middleware
        # Возвращаем займы кадров, вытесненных из chain_queue до PipelineExecutor.
        # Без loan-протокола даже сбор ссылок с вытесненных items не нужен.
        self._release_send = (
            release_send_fn if getattr(shm_middleware, "loan_protocol_enabled", False) is True else None
        )
        self._collector = item_collector
        if self._release_send is not None:
            set_discard_callback = getattr(item_collector, "set_discard_callback", None)
            if callable(set_discard_callback):
                set_discard_callback(self._release_discarded_items)
        self._chain_queue = chain_queue
        self._queue_closed = False
        self._lag_threshold = lag_alert_threshold_sec
        # Потолок отставания: сколько коллекций разрешено копить перед исполнителем.
        # 0 = прежнее поведение (блокировать и ждать, Q6). >0 = «догоняющий буфер»:
        # держим не более N свежих, самые старые выбрасываем. См. _bound_lag.
        self._max_lag_items = max(0, int(max_lag_items))
        self._clock = clock or time.monotonic
        self._lag_dropped_total = 0
        self._lag_dropped_since_log = 0
        self._lag_log_window = 5.0
        self._lag_last_log = 0.0
        # Task 4.7c (C3): бюджет кадров в полёте B и чтение глубины СВОЕЙ IPC data-очереди.
        # Транзит (кадры между очередью и приёмником) не навязывается размером очереди, а
        # меряется: глубина > B - lag -> счётчик. B = 0 — получатель не за кольцом, не меряем.
        self._inflight_budget = max(0, int(inflight_budget))
        self._ipc_depth_fn = ipc_depth_fn
        if overflow not in ("latest", "every"):
            raise ValueError(f"overflow={overflow!r} — expected 'latest' or 'every'")
        self._overflow = overflow
        # Task 4.7d-2a: сколько items (не коллекций) выбросил потолок; под every — сколько из них
        # заменено маркерами lag / сколько сообщений с нечитаемой SHM-ссылкой стали маркерами.
        self._lag_dropped_items = 0
        self._not_inspected_lag = 0
        self._not_inspected_stale_restore = 0
        self._ipc_queue_depth: int | None = None
        self._transit_over_budget = 0
        self._log_info = log_info or (lambda msg: None)
        self._log_error = log_error or (lambda msg: None)
        # Kwargs-safe no-op по умолчанию (F6d, ревью 2026-07-13): реальный
        # ProcessModule._log_debug тоже kwargs-safe (несёт trace_id=... как extra
        # для LogRecord, Ф7 G.6). Периодический per-frame TRACE снят в Ф7 G.1 —
        # latency этапов теперь через perf_probes (см. self._perf ниже).
        self._log_debug = log_debug or frame_trace.noop_log

        # Метрики
        self._overload_events = 0
        self._last_timeout_check = 0.0

        # Тайминг цикла приёма для телеметрии GUI. Воркер receive-driven:
        # меряем только итерации с реально полученным сообщением, а не
        # холостые spin'ы при пустом receive (иначе effective_hz отражал бы
        # частоту опроса, а не реальный поток данных).
        self._cycle_metrics = CycleMetricsRecorder(target_interval_s=0.0)
        # Task 4.5d: EMA времени транспорта между процессами (первый отсчёт задаёт значение).
        self._transport_ms = 0.0
        self._transport_seen = False
        # HP-1 (Ф7 G.1): per-stage latency (receive/restore), за флагом
        # FW_PERF_PROBES, дефолт OFF — см. perf_probes.py.
        self._perf = perf_probes.LatencyProbes()

        # stop_event текущего run_loop — сохраняется при запуске воркера,
        # используется в on_items_ready для stop-aware backpressure.
        self._stop_event: threading.Event | None = None

    @property
    def overflow(self) -> str:
        """Политика переполнения latest|every (Task 4.7d-1: пока только хранится, поведения нет)."""
        return self._overflow

    def get_cycle_metrics(self) -> dict:
        """Снимок тайминга цикла приёма (потокобезопасно).

        WorkerManager.get_worker_status подмешивает результат в статус воркера →
        heartbeat → ProcessMonitor.state.fps/latency_ms → GUI. При включённых
        perf-пробах (FW_PERF_PROBES=1) дополнительно несёт ``perf_probes``:
        p50/p99/count по этапам receive/restore (HP-1, Ф7 G.1).
        """
        metrics = self._cycle_metrics.get_cycle_metrics()
        if perf_probes.enabled():
            metrics["perf_probes"] = self._perf.get_stats()
        # Task 4.5d: ключ есть всегда (0.0 до первого отсчёта) — ноль здесь показание.
        metrics["transport_ms"] = round(self._transport_ms, 2)
        # Task 4.7c (C3): gauge глубины IPC data-очереди; ключа нет, пока глубину ни разу не прочли.
        if self._ipc_queue_depth is not None:
            metrics["ipc_queue_depth"] = self._ipc_queue_depth
        # Task 4.7c (C3): число для планирования мощности; ключ только у получателя за кольцом (B > 0).
        if self._inflight_budget > 0:
            metrics["transit_over_budget"] = self._transit_over_budget
        # Task 4.7d-2a: items, выброшенные потолком (в любом режиме); маркерные счётчики — только every.
        if self._max_lag_items > 0:
            metrics["lag_dropped_items"] = self._lag_dropped_items
        if self._overflow == "every":
            metrics["not_inspected_lag"] = self._not_inspected_lag
            metrics["not_inspected_stale_restore"] = self._not_inspected_stale_restore
        return metrics

    def _note_ipc_depth(self) -> None:
        """Снять глубину IPC data-очереди и учесть превышение транзитного запаса (C3).

        Зовётся на каждое полученное сообщение. Глубина > ``B - max_lag_items`` значит, что
        кадров в пути больше запаса, и самый старый из них рискует пережить свой кадр.
        Падение чтения глубины не должно ронять приём: платформа без qsize даёт None.
        """
        if self._ipc_depth_fn is None:
            return
        try:
            depth = self._ipc_depth_fn()
        except Exception as exc:  # noqa: BLE001 — измерение не вправе остановить приём
            self._log_error(f"DataReceiver: не удалось прочитать глубину IPC-очереди: {exc}")
            return
        self._ipc_queue_depth = depth
        if depth is not None and self._inflight_budget > 0 and depth > self._inflight_budget - self._max_lag_items:
            self._transit_over_budget += 1

    @property
    def ipc_queue_depth(self) -> int | None:
        """Последняя прочитанная глубина IPC data-очереди (None — не читали / узнать нельзя)."""
        return self._ipc_queue_depth

    @property
    def transit_over_budget(self) -> int:
        """Сколько раз глубина IPC data-очереди превысила транзитный запас ``B - lag``."""
        return self._transit_over_budget

    def _note_transport(self, msg: dict) -> None:
        """Снять штамп отправки ``_t_sent_ns`` с сообщения и обновить EMA ``transport_ms``.

        Штамп вынимается ВСЕГДА, даже испорченный: ключ не должен дойти до коллектора и
        далее до отправки вниз по цепочке (там штамп ставит уже свой отправитель).

        Почему ``perf_counter_ns``: на Windows он общесистемный, поэтому штамп родителя
        сопоставим с часами дочернего процесса (замер лида: дельта родитель/потомок
        0.6-0.8 мс); ``time.time()`` ходит шагами по 15.6 мс и для миллисекунд не годится.

        Что входит в число: отправка -> межпроцессная очередь данных -> unpickle ->
        SHM-restore. Вместе с ``queue_wait_ms`` (ожидание в chain_queue) и ``plugin_ms``
        объясняет, из чего сложилась задержка кадра (цель владельца - требования к мощности).
        Затор исполнителя сюда тоже попадает: пока приём блокирован на ``put`` в chain_queue,
        следующий кадр ждёт во входящей очереди. Рост вместе с ``queue_wait_ms`` = упор в
        исполнитель получателя, а не в транспорт (ревью 4.5, итерация 2, N1).
        """
        data = msg.get("data", msg)
        sent = data.pop("_t_sent_ns", None) if isinstance(data, dict) else None
        if not isinstance(sent, int) or isinstance(sent, bool):
            return
        ms = (time.perf_counter_ns() - sent) / 1e6
        if self._transport_seen:
            self._transport_ms += 0.1 * (ms - self._transport_ms)
        else:
            self._transport_ms = ms
            self._transport_seen = True

    def _bound_lag(self, items: list[dict]) -> bool:
        """Догоняющий буфер: держать не более ``max_lag_items`` свежих коллекций.

        Зачем. Живой стенд 2026-08-12 (`webcam_sketch`): исполнитель `lines` тянет
        3.3 к/с, источник даёт 21 к/с. Внутренняя очередь (64) и очередь транспорта
        (50) наполнялись доверху, и картинка Line-art отставала от реальности
        примерно на **34 секунды** — при том что кадры всё равно терялись: транспорт
        вытеснил 1646 штук (``queue_data_evicted`` у `seg`). То есть гарантия «не
        дропаем» уже не действовала, а платили за неё задержкой.

        Что делает. Перед укладкой новой КАДРОВОЙ коллекции выбрасывает самые СТАРЫЕ
        кадровые коллекции, пока их в очереди не останется меньше потолка. Отставание
        сверху ограничено ``max_lag_items / темп исполнителя``: 4 коллекции при 3.3 к/с —
        1.2 с, «несколько кадров, чтобы догнать пробку», а не секунды накопления.

        **Считаются только кадры (Task 4.7c, C1).** Бюджет кольца — про кадры: потолок
        должен держать «в полёте» не больше B кадров, а сигнал без кадра (кнопка, команда)
        слот кольца не занимает. Раньше потолок считал сообщения и вытеснял сигнал вместе
        с кадрами. Коллекция кадровая, если хоть один её item несёт ``_shm_views`` или
        ``frame`` — в том числе join, где сигнал склеен с кадром. Сигнальная коллекция
        потолком не вытесняется и в счёт не идёт (идёт обычным ``put``).

        Потеря — со счётом и голосом: счётчик ``lag_dropped_total`` растёт всегда,
        WARNING печатается не чаще раза в 5 с и несёт число выброшенных за окно
        (иначе строка на кадр сама стала бы нагрузкой — тот же приём, что у
        ``drop_oldest`` транспорта).

        Returns:
            True — коллекция уложена (вызывающему делать нечего).
            False — потолок не применим (сигнал) либо уложить не удалось (гонка с
            потребителем): пусть работает прежняя дорога с блокировкой, а не тихая потеря.
        """
        if not self._is_frame_collection(items):
            return False
        dropped = 0
        dropped_views: list[dict] | None = None
        chain = self._chain_queue
        # Выборочное удаление из середины очереди — только под mutex Queue (иначе гонка
        # с get() потребителя), и после него обязательно not_full.notify(): блокированный в
        # put() производитель ждёт на not_full и без сигнала не узнал бы, что место освободилось.
        with chain.mutex:
            pending = chain.queue
            frame_idx = [i for i, coll in enumerate(pending) if self._is_frame_collection(coll)]
            excess = len(frame_idx) - self._max_lag_items + 1
            if excess > 0:
                if self._release_send is not None:
                    dropped_views = []
                for i in reversed(frame_idx[:excess]):  # с конца: индексы оставшихся не плывут
                    victim = pending[i]
                    self._lag_dropped_items += len(victim)  # считаем ДО замены/удаления
                    if dropped_views is not None:
                        for item in victim:
                            if isinstance(item, dict):
                                dropped_views.extend(item.get(SHM_VIEWS_KEY) or ())
                    if self._overflow == "every":
                        # Кадр заменяется на месте легкими маркерами (4.7d-2a): длина очереди не меняется.
                        markers = _MarkerBatch(
                            build_marker(it if isinstance(it, dict) else {}, reason="lag", source=self._node)
                            for it in victim
                        )
                        markers.enq_ts = time.perf_counter()
                        pending[i] = markers
                        self._not_inspected_lag += len(victim)
                    else:
                        del pending[i]
                dropped = excess
                if self._overflow == "every":
                    freed = self._coalesce_markers(pending)
                    if freed:
                        chain.not_full.notify(freed)  # склейка освободила место блокированному put
                else:
                    # Приёмник — единственный производитель chain_queue, поэтому notify защитный и сегодня
                    # ненаблюдаем (замер: без него все тесты зелёные).
                    chain.not_full.notify(dropped)
        try:
            chain.put_nowait(items)
        except queue.Full:
            # Гонка: место заняли между удалением и put (или очередь забита сигналами). Не теряем
            # молча — уходим на прежнюю дорогу (блокирующий put с алертом).
            self._note_lag_drops(dropped)
            return False
        finally:
            if dropped_views:
                # Отправка может ждать SYSTEM-очередь. chain.mutex уже отпущен:
                # исполнитель не должен ждать IPC при извлечении следующего item.
                self._release_discarded_views(dropped_views)
        self._note_lag_drops(dropped)
        return True

    def _release_discarded_views(self, refs: list[dict]) -> None:
        """Вернуть займы вытесненных view с проверкой поколения у владельца."""
        by_owner: dict[str, list[dict]] = {}
        seen: set[tuple] = set()
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            owner, slot, index, gen = (ref.get(key) for key in ("owner", "slot", "idx", "gen"))
            if (
                not isinstance(owner, str)
                or not owner
                or not isinstance(slot, str)
                or not slot
                or type(index) is not int
                or index < 0
                or type(gen) is not int
            ):
                continue
            key = loan_ref_identity(ref)
            if key in seen:
                continue
            seen.add(key)
            by_owner.setdefault(owner, []).append(loan_release_ticket(ref, self._node))
        for owner, releases in by_owner.items():
            send_loan_releases(self._release_send, owner, releases, self._log_error, "DataReceiver: lag release")

    def _release_discarded_items(self, discarded: list[dict], retained: list[dict]) -> None:
        retained_refs = {loan_ref_identity(ref) for item in retained for ref in item.get(SHM_VIEWS_KEY, ())}
        refs = [
            ref
            for item in discarded
            for ref in item.get(SHM_VIEWS_KEY, ())
            if loan_ref_identity(ref) not in retained_refs
        ]
        self._release_discarded_views(refs)

    def _merge_into_tail(self, markers: _MarkerBatch) -> bool:
        """Дописать маркер-коллекцию в хвост очереди, если хвост — тоже ``_MarkerBatch`` (Task 5.3, оба режима).

        Зачем. ``_bound_lag`` на маркер-коллекции не срабатывает (она не кадровая), поэтому поток маркеров и
        записей о разрыве без кадров занимал ``chain_queue`` по слоту на сообщение и упирался в блокирующий
        ``put``. На слот склеиваем до GAP_CHUNK записей. Далее действует обычный backpressure очереди.

        Только хвост: запись после кадровой коллекции открывает новую маркер-коллекцию — порядок очереди
        не меняется. Под ``chain.mutex``: ``get()`` исполнителя снимает голову под тем же замком, поэтому
        коллекция, которую исполнитель уже забрал, в ``pending`` не лежит и дописана быть не может.
        ``enq_ts`` хвоста сохраняется (он старше). ``not_empty.notify`` не нужен: очередь и так непуста.

        Returns:
            True — дописано (вызывающему делать нечего); False — хвоста-маркера нет, идти обычным ``put``.
        """
        chain = self._chain_queue
        with chain.mutex:
            pending = chain.queue
            if not pending or not isinstance(pending[-1], _MarkerBatch) or not pending[-1].can_merge(markers):
                return False
            pending[-1].merge(markers)
        return True

    @staticmethod
    def _coalesce_markers(pending) -> int:
        """Склеить соседние ``_MarkerBatch`` в ту, что раньше (её ``enq_ts`` и тип сохраняются).

        Склейка СОСЕДЕЙ в середине очереди происходит только здесь, внутри ``_bound_lag`` сразу после замены кадра
        маркерами. Маркер-коллекция, пришедшая на вход (IPC-маркер, запись о разрыве, stale_restore), с 5.3
        дописывается в хвост, если хвост — ``_MarkerBatch`` (``_merge_into_tail``). Зовётся под ``chain.mutex``;
        проверка — по типу (O(1)), не по содержимому. Возвращает, сколько коллекций убрано из очереди.
        """
        freed = 0
        j = 0
        while j < len(pending) - 1:
            if (
                isinstance(pending[j], _MarkerBatch)
                and isinstance(pending[j + 1], _MarkerBatch)
                and pending[j].can_merge(pending[j + 1])
            ):
                pending[j].merge(pending[j + 1])
                del pending[j + 1]
                freed += 1
            else:
                j += 1
        return freed

    @staticmethod
    def _is_frame_collection(items: list[dict]) -> bool:
        """Кадровая ли коллекция: хоть один item несёт ``_shm_views`` или ``frame`` (C1).

        ``_MarkerBatch`` — нет, по типу: маркер кадра не несёт, а проход по длинной голове из маркеров под
        ``chain.mutex`` (``_bound_lag`` зовёт это на КАЖДОЙ коллекции очереди) — ровно то, что тип устраняет.
        """
        if isinstance(items, _MarkerBatch):
            return False
        return any(isinstance(it, dict) and (SHM_VIEWS_KEY in it or "frame" in it) for it in items)

    def _note_lag_drops(self, dropped: int) -> None:
        """Учесть выброшенные коллекции; голос — не чаще раза в окно, с числом."""
        if not dropped:
            return
        self._lag_dropped_total += dropped
        self._lag_dropped_since_log += dropped
        now = self._clock()
        if now - self._lag_last_log < self._lag_log_window:
            return
        self._lag_last_log = now
        count, self._lag_dropped_since_log = self._lag_dropped_since_log, 0
        self._log_error(
            f"DataReceiver: исполнитель не успевает — выброшено {count} устаревших коллекций "
            f"за последние {self._lag_log_window:g} с (всего {self._lag_dropped_total}); "
            f"потолок отставания {self._max_lag_items}"
        )

    @property
    def lag_dropped_total(self) -> int:
        """Сколько устаревших коллекций выброшено потолком отставания."""
        return self._lag_dropped_total

    def close_queue(self) -> None:
        """Stop admission and discard queued batches at process teardown, after worker stop."""
        self._queue_closed = True
        self._discard_queued()

    def _discard_queued(self) -> None:
        chain = self._chain_queue
        with chain.mutex:
            discarded = list(chain.queue)
            chain.queue.clear()
            chain.unfinished_tasks -= len(discarded)
            if chain.unfinished_tasks == 0:
                chain.all_tasks_done.notify_all()
            chain.not_full.notify_all()
        # A batch already taken by the executor is absent from the queue and
        # remains its responsibility. Release delivery is outside chain.mutex.
        if self._release_send is not None:
            self._release_discarded_items([item for batch in discarded for item in batch], [])

    def on_items_ready(self, items: list[dict]) -> None:
        if self._queue_closed:
            if self._release_send is not None:
                self._release_discarded_items(items, [])
            return
        try:
            self._enqueue_items(items)
        finally:
            # If worker stop timed out and teardown raced a late put, discard
            # the newly admitted batches as well.
            if self._queue_closed:
                self._discard_queued()

    def _enqueue_items(self, items: list[dict]) -> None:
        """Callback от ItemCollector — коллекция готова, кладём в chain_queue.

        Backpressure (Q6): block + alert. Никогда не дропаем в нормальной работе.

        При взведённом stop_event (shutdown) — прекращаем ожидание освобождения
        очереди: downstream consumer уже остановлен, ждать бессмысленно. Item
        дропается (единственный случай) чтобы воркер мог выйти gracefully.
        """
        # Метка ставится один раз, до всех путей put: ожидание из-за backpressure
        # считается ожиданием исполнителя намеренно.
        if not isinstance(items, _MarkerBatch):  # _MarkerBatch уже штампованный список: тип не теряем
            items = _StampedBatch(items)
        items.enq_ts = time.perf_counter()
        if isinstance(items, _MarkerBatch) and self._merge_into_tail(items):
            return
        if self._max_lag_items and self._bound_lag(items):
            return
        try:
            self._chain_queue.put(items, timeout=self._lag_threshold)
        except queue.Full:
            # Алерт: pipeline overload
            self._overload_events += 1
            self._log_error(
                f"DataReceiver: pipeline overload (queue full > {self._lag_threshold}s), "
                f"events={self._overload_events}. Ждём освобождения..."
            )
            # Stop-aware backpressure: chunked put с проверкой stop_event.
            # В нормальной работе блокируем до освобождения (Q6 — не дропаем).
            # При shutdown (stop_event взведён) — выходим, чтобы не зависнуть:
            # downstream consumer уже гасится и очередь никто не дочитает.
            while True:
                if self._queue_closed or (self._stop_event is not None and self._stop_event.is_set()):
                    # Downstream остановлен — дропаем и выходим (shutdown path)
                    if self._release_send is not None:
                        self._release_discarded_views([ref for item in items for ref in item.get(SHM_VIEWS_KEY, ())])
                    self._log_error("DataReceiver: stop_event set during backpressure wait — dropping item (shutdown)")
                    return
                try:
                    self._chain_queue.put(items, timeout=0.1)
                    return  # успешно положили
                except queue.Full:
                    continue  # ещё не освободилась — проверим stop_event снова

    def run_loop(self, stop_event: threading.Event, pause_event: threading.Event) -> None:
        """LOOP worker: receive IPC → restore frame → ItemCollector.

        Args:
            stop_event: сигнал остановки
            pause_event: сигнал паузы
        """
        # Сохраняем stop_event для on_items_ready (stop-aware backpressure).
        self._stop_event = stop_event
        self._last_timeout_check = time.monotonic()

        try:
            while not stop_event.is_set():
                if pause_event.is_set():
                    time.sleep(0.05)
                    continue

                # Периодическая проверка timeouts (каждые ~100ms)
                now = time.monotonic()
                if now - self._last_timeout_check > 0.1:
                    self._collector.check_timeouts()
                    self._last_timeout_check = now

                # Receive IPC с timeout. return_messages=False (флаг FW_DATA_PLANE_DICTS)
                # → router отдаёт plain dict без пересборки Message (Ф7 G.5.a).
                msg = self._receive(
                    timeout=0.05,
                    channel_types=["data"],
                    return_messages=self._return_messages,
                )
                if msg is None:
                    continue

                # Task 4.7c (C3): глубина IPC-очереди на каждое полученное сообщение.
                self._note_ipc_depth()

                # Тайминг полезной итерации (restore + build + on_item), без учёта
                # ожидания на пустом receive. perf_counter (не monotonic): работа
                # subмиллисекундная, а monotonic на Windows имеет ~15мс гранулярность.
                t_start = time.perf_counter()

                # Message → dict: middleware и pipeline работают с plain dict.
                # HP-1 (Ф7 G.1): perf-проба этапа "receive" (десериализация, БЕЗ
                # учёта времени блокирующего ожидания в self._receive() выше) — за
                # флагом FW_PERF_PROBES, дефолт OFF, см. perf_probes.py.
                with self._perf.measure("receive"):
                    if hasattr(msg, "to_dict"):
                        msg = msg.to_dict()

                # Восстановить frame из SHM. HP-1: perf-проба этапа "restore".
                if self._shm:
                    with self._perf.measure("restore"):
                        msg = self._shm.restore_frame(msg)
                    # 4.4c: item атомарен — сообщение с нечитаемой SHM-ссылкой отброшено целиком
                    # (метку ставит restore_frame, счётчик уже учтён там). Ни item, ни ``mask=None``.
                    if self._is_shm_dropped(msg):
                        if self._release_send is not None:
                            # The atomic restore aborted. Return even the valid secondary
                            # slots that the reader did not reach after the broken ref.
                            refs = msg.get("data", msg).get(SHM_REFS_KEY)
                            if isinstance(refs, dict):
                                self._release_discarded_views(list(refs.values()))
                        if self._overflow == "every":
                            # 4.7d-2a: потерянный кадр не исчезает молча — вместо него идёт маркер, мимо коллектора.
                            marker = build_marker(meta_from_msg(msg), reason="stale_restore", source=self._node)
                            self._not_inspected_stale_restore += 1
                            self.on_items_ready(_MarkerBatch([marker]))
                        continue

                # Task 4.5d: время транспорта — до построения item, чтобы штамп не утёк в него.
                self._note_transport(msg)

                # Построить item из msg
                item = self._build_item(msg)

                # Ф3.3: приём идёт в СВОЁМ потоке, и его записи (восстановление из
                # SHM, отказы fan-in) без этого остались бы без следа кадра —
                # ContextVar границу потока не пересекает.
                with frame_trace.log_correlation(item):
                    # frame-trace: время передачи от предыдущего узла к этому.
                    frame_trace.record_transport(item, self._node)

                    if is_marker(item):
                        # 4.7d-2a: пришедший по IPC маркер не склеивается коллектором — отдельной коллекцией.
                        self.on_items_ready(_MarkerBatch([item]))
                    else:
                        # Передать в коллектор
                        self._collector.on_item(item)

                # Полный цикл обработки одного сообщения → телеметрия.
                self._cycle_metrics.record(time.perf_counter() - t_start)
        finally:
            discard_pending = getattr(self._collector, "discard_pending", None)
            if callable(discard_pending):
                discard_pending()

    @staticmethod
    def _is_shm_dropped(msg: dict) -> bool:
        """Есть ли на сообщении метка ``_shm_dropped`` (её ставит ``restore_frame``, 4.4c)."""
        data = msg.get("data", msg)
        return isinstance(data, dict) and bool(data.get(SHM_DROPPED_KEY))

    def _build_item(self, msg: dict) -> dict:
        """Построить item из IPC сообщения.

        Извлекает data-поля из msg, сохраняет frame.
        """
        # msg может содержать "data" dict или быть flat
        data = msg.get("data", {})
        if isinstance(data, dict):
            item = dict(data)
        else:
            item = {}

        # frame восстановлен SHM middleware и лежит в msg["frame"]
        if "frame" in msg:
            item["frame"] = msg["frame"]

        # Стандартные поля из msg-уровня.
        # sender/data_type — для корреляции в join-коллекторе (Этап 1) и io-debug:
        # sender ставится на msg-уровне (process_communication.send_to_process) и иначе
        # потерялся бы при build; data_type помечает поток (frame/overlay/detections/...).
        for key in (
            "camera_id",
            "seq_id",
            "total_regions",
            "region_name",
            "frame_id",
            "timestamp",
            "sender",
            "data_type",
        ):
            if key in msg and key not in item:
                item[key] = msg[key]

        return item

    @property
    def overload_events(self) -> int:
        """Количество событий backpressure overload."""
        return self._overload_events
