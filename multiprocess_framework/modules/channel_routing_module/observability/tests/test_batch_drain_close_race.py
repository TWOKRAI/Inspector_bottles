"""Гонка ``BatchDrainWorker.close`` с потоком дренажа, застрявшим в стоке (CTO, отчёт журнала §A).

Сток стоит на первой пачке (одна запись), в канале ещё три. ``close(timeout=0)`` объявляет
пачку в полёте потерянной; сток отвечает ВНУТРИ окна между этим решением и хвостовым
``drain()`` останова. Без правки поток успевал забрать три записи из канала в ту же
брошенную корзину, и они исчезали: ``close`` → ``(0, 1)`` при четырёх принятых.

Окно открывается детерминированно, без ``setswitchinterval``: сток отпускается из
``_counters_lock`` в момент, когда ``close`` идёт зачесть потерю.
"""

from __future__ import annotations

import threading
import time

from multiprocess_framework.modules.channel_routing_module.observability.batch_drain import BatchDrainWorker


class _HookLock:
    """Замок, который при первом входе потока ``owner`` сначала зовёт ``hook``."""

    def __init__(self, owner: threading.Thread, hook) -> None:
        self._lock = threading.Lock()
        self._owner = owner
        self._hook = hook

    def __enter__(self):
        if threading.current_thread() is self._owner and self._hook is not None:
            hook, self._hook = self._hook, None
            hook()
        self._lock.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self._lock.release()


def test_close_zero_timeout_counts_every_accepted_record():
    # 1.5j: секция решения close держит `_progress`, поэтому ответ стока внутри окна ждёт её конца:
    # отданная пачка (1) — «в полёте на закрытии», остаток канала (3) — lost_on_close; поздний ответ
    # переносит пачку в written.
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()
    batches: list[list[dict]] = []

    def sink(batch: list[dict]) -> int:
        batches.append(list(batch))
        entered.set()
        release.wait(5.0)
        returned.set()
        return len(batch)

    worker = BatchDrainWorker(sink, 16, counter_name="dropped", flush_interval_sec=0.01, name="close_race")
    worker.write({"n": 1})
    assert entered.wait(5.0)
    for n in (2, 3, 4):
        worker.write({"n": n})
    drain_thread = worker._thread
    assert drain_thread is not None

    def open_window() -> None:
        release.set()  # сток отвечает внутри окна
        assert returned.wait(5.0)
        drain_thread.join(0.2)

    worker._counters_lock = _HookLock(threading.current_thread(), open_window)
    started = time.monotonic()
    outcome = worker.close(timeout=0)
    elapsed = time.monotonic() - started

    assert outcome == (0, 4)
    drain_thread.join(5.0)
    assert not drain_thread.is_alive()
    assert worker.totals() == (1, 3)
    assert batches == [[{"n": 1}]]
    assert elapsed < 3.0


# --- автор 1.5j: опасности «в полёте на закрытии» ------------------------------------------
#
# Слепой набор (Р1–Р5) — в test_batch_drain_inflight_on_close.py; здесь то, что он не трогает:
# повторный вход close из стока, чужой и свой полёт, поздний частичный ответ, голос после
# брошенности, flush с пачкой в полёте. Всё, что может зависнуть, — в daemon-потоке с дедлайном.


def _bounded(fn, timeout: float = 10.0):
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box.get("value")


class _GateSink:
    """Сток ждёт ``release`` (до 10 с) и отвечает ``answer(batch)`` (умолчание — длина)."""

    def __init__(self, answer=None) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.sizes: list[int] = []
        self._answer = answer

    def __call__(self, batch: list[dict]) -> int:
        self.sizes.append(len(batch))
        self.entered.set()
        self.release.wait(10.0)
        return len(batch) if self._answer is None else self._answer(batch)


def _buckets(written: int, sink_failed: int, lost_on_close: int, inflight_on_close: int) -> dict:
    return {
        "written": written,
        "sink_failed": sink_failed,
        "lost_on_close": lost_on_close,
        "inflight_on_close": inflight_on_close,
        "dropped": 0,
    }


def _raise_late(batch: list[dict]) -> int:
    raise RuntimeError("поздний отказ")


def test_close_from_inside_sink_returns_without_waiting_for_itself():
    """close(5.0) из стока потока дренажа: свою пачку не ждёт (было бы 5 с), она — «в полёте»."""
    box: dict = {}
    worker: BatchDrainWorker

    def sink(batch: list[dict]) -> int:
        started = time.monotonic()
        box["outcome"] = worker.close(5.0)
        box["elapsed"] = time.monotonic() - started
        return len(batch)

    worker = BatchDrainWorker(sink, 64, counter_name="dropped", batch_size=10, flush_interval_sec=5.0)
    for n in range(5):
        worker.write({"n": n})
    drain_thread = worker._thread
    worker.flush(0)  # будит поток: 5 записей ниже порога batch_size
    assert drain_thread is not None
    drain_thread.join(10.0)
    assert not drain_thread.is_alive()

    assert box["outcome"] == (0, 5)
    assert box["elapsed"] < 1.0
    assert worker.counters() == _buckets(5, 0, 0, 0)


def test_close_from_own_inline_drain_waits_only_for_foreign_flight():
    """close из стока своего flush (без потока) ждёт чужую пачку, но не нерешённую часть своей.

    Поток B держит у стока запись 0; поток A сливает записи 1–4 кусками по одной и на куске 4
    зовёт close(5.0). Чужой полёт — 1 запись (её отпускают через 0,3 с), свой нерешённый — 1.
    Вычти close всю свою пачку (4) — чужую он бы не ждал: (3, 2) за ~0 с вместо (4, 1).
    """
    box: dict = {}
    b_entered, b_gate = threading.Event(), threading.Event()
    worker: BatchDrainWorker

    def sink(batch: list[dict]) -> int:
        first = batch[0]["n"]
        if first == 0:  # пачка потока B
            b_entered.set()
            b_gate.wait(10.0)
        elif first == 4:  # последний кусок своей пачки потока A
            timer = threading.Timer(0.3, b_gate.set)
            timer.daemon = True
            timer.start()
            started = time.monotonic()
            box["outcome"] = worker.close(5.0)
            box["elapsed"] = time.monotonic() - started
        return len(batch)

    worker = BatchDrainWorker(sink, 64, counter_name="dropped", batch_size=1, flush_interval_sec=5.0)
    worker._ensure_thread = lambda: None  # потока дренажа нет: сливает сам flush
    worker.write({"n": 0})
    flusher_b = threading.Thread(target=lambda: worker.flush(0), daemon=True)
    try:
        flusher_b.start()
        assert b_entered.wait(5.0)
        for n in (1, 2, 3, 4):
            worker.write({"n": n})

        _bounded(lambda: worker.flush(0))  # поток A
        flusher_b.join(5.0)
        assert not flusher_b.is_alive()
    finally:
        b_gate.set()

    assert box["outcome"] == (4, 1)
    assert 0.2 <= box["elapsed"] < 3.0
    assert worker.counters() == _buckets(5, 0, 0, 0)


def test_late_partial_answer_splits_into_written_and_sink_failed():
    """Поздний ответ «принято 3 из 5»: written +3, sink_failed +2, «в полёте» — 0."""
    sink = _GateSink(answer=lambda batch: 3)
    worker = BatchDrainWorker(sink, 64, counter_name="dropped", batch_size=10, flush_interval_sec=5.0)
    try:
        for n in range(5):
            worker.write({"n": n})
        worker.flush(0)
        assert sink.entered.wait(5.0)
        drain_thread = worker._thread

        assert _bounded(lambda: worker.close(0.2)) == (0, 5)
        assert worker.counters() == _buckets(0, 0, 0, 5)

        sink.release.set()
        drain_thread.join(5.0)
        assert not drain_thread.is_alive()
        assert worker.counters() == _buckets(3, 2, 0, 0)
        assert worker.totals() == (3, 2)
    finally:
        sink.release.set()


def test_no_sink_voice_after_close_abandoned_the_batch(monkeypatch):
    """Отказ стока после брошенности считается (sink_failed), но голоса о нём нет; до неё — есть."""
    from multiprocess_framework.modules.logger_module.core import windowed_voice

    voiced: list[str] = []
    monkeypatch.setattr(windowed_voice, "log_windowed", lambda key, *args, **kwargs: voiced.append(key))

    def failing(batch: list[dict]) -> int:
        raise RuntimeError("отказ")

    # Контроль: отказ ДО закрытия звучит — щуп голоса работает.
    control = BatchDrainWorker(failing, 64, counter_name="dropped", flush_interval_sec=5.0, name="voice_ctl")
    control.write({"n": 0})
    control.flush(2.0)
    assert voiced == ["batch_drain.voice_ctl.sink"]
    control.close(1.0)

    sink = _GateSink(answer=_raise_late)
    worker = BatchDrainWorker(sink, 64, counter_name="dropped", flush_interval_sec=5.0, name="voice_late")
    try:
        for n in range(3):
            worker.write({"n": n})
        worker.flush(0)
        assert sink.entered.wait(5.0)
        drain_thread = worker._thread
        _bounded(lambda: worker.close(0.2))
        sink.release.set()
        drain_thread.join(5.0)
        assert not drain_thread.is_alive()
    finally:
        sink.release.set()

    assert worker.counters() == _buckets(0, 3, 0, 0)
    assert voiced == ["batch_drain.voice_ctl.sink"]


def test_flush_with_batch_in_flight_returns_by_deadline_and_decides_nothing():
    """flush(0.2) при пачке у стока: возврат к сроку, (0, 0) и «в полёте на закрытии» 0 — решает только close."""
    sink = _GateSink()
    worker = BatchDrainWorker(sink, 64, counter_name="dropped", batch_size=10, flush_interval_sec=5.0)
    try:
        for n in range(4):
            worker.write({"n": n})
        worker.flush(0)
        assert sink.entered.wait(5.0)

        started = time.monotonic()
        assert _bounded(lambda: worker.flush(0.2)) == (0, 0)
        assert 0.15 <= time.monotonic() - started < 2.0
        assert worker.counters() == _buckets(0, 0, 0, 0)

        sink.release.set()
        assert _bounded(lambda: worker.flush(2.0)) == (4, 0)
        assert _bounded(lambda: worker.close(1.0)) == (4, 0)
        assert worker.counters() == _buckets(4, 0, 0, 0)
    finally:
        sink.release.set()
