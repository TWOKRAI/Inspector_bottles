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
    entered, release = threading.Event(), threading.Event()
    batches: list[list[dict]] = []

    def sink(batch: list[dict]) -> int:
        batches.append(list(batch))
        entered.set()
        release.wait(5.0)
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
        drain_thread.join(5.0)

    worker._counters_lock = _HookLock(threading.current_thread(), open_window)
    started = time.monotonic()
    outcome = worker.close(timeout=0)
    elapsed = time.monotonic() - started

    assert outcome == (0, 4)
    assert worker.totals() == (0, 4)
    assert batches == [[{"n": 1}]]
    assert elapsed < 3.0
    assert not drain_thread.is_alive()
