"""Приёмка задачи 1.5j (слепой RED): «в полёте на закрытии» у ``BatchDrainWorker`` (Р1–Р5).

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.5j.md`` и ``contract/diagnostics.md``,
разделы «Сводка потерь (задача 1.5j)» и «Литералы тестов 1.5j». Написано до реализации.
Все ожидаемые значения — литералы контракта.

Правило: запись, отданная стоку без ответа к сроку ``close``, — ``inflight_on_close``, а не
``lost_on_close``; взятая, но не отданная, — ``lost_on_close``; ни одна не считается дважды.
"""

from __future__ import annotations

import sys
import threading

from multiprocess_framework.modules.channel_routing_module.observability.batch_drain import BatchDrainWorker


class _StopSink:
    """Стоп-сток: каждый вызов ждёт свой ``Event`` (до 30 с), потом отдаёт длину пачки либо бросает."""

    def __init__(self, *, raises: bool = False) -> None:
        self._lock = threading.Lock()
        self._raises = raises
        self.sizes: list[int] = []  # размеры пачек всех вызовов по порядку
        self.entered = [threading.Event() for _ in range(16)]
        self.gates = [threading.Event() for _ in range(16)]

    def __call__(self, batch: list[dict]) -> int:
        with self._lock:
            index = len(self.sizes)
            self.sizes.append(len(batch))
        self.entered[index].set()
        self.gates[index].wait(30.0)
        if self._raises:
            raise RuntimeError("стоп-сток: отказ")
        return len(batch)

    def release_all(self) -> None:
        for gate in self.gates:
            gate.set()


def _bounded(fn, timeout: float = 10.0):
    """Вызов в daemon-потоке с дедлайном: зависание — красный тест, а не вечный прогон."""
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


def _worker(sink, **extra) -> BatchDrainWorker:
    """Воркер стенда контракта: будят порог ``batch_size`` и ``flush(0)``, такт 5 с."""
    return BatchDrainWorker(sink, 1000, counter_name="dropped", flush_interval_sec=5.0, **extra)


def _buckets(written: int, sink_failed: int, lost_on_close: int, inflight_on_close: int, dropped: int) -> dict:
    """Пять корзин контракта одним литералом — чтобы сравнивать ``counters()`` целиком."""
    return {
        "written": written,
        "sink_failed": sink_failed,
        "lost_on_close": lost_on_close,
        "inflight_on_close": inflight_on_close,
        "dropped": dropped,
    }


def _join_drain(thread: threading.Thread | None, timeout: float) -> None:
    assert thread is not None, "поток дренажа не поднимался"
    thread.join(timeout)
    assert not thread.is_alive(), f"поток дренажа не кончился за {timeout} с"


def test_stuck_batch_is_in_flight_not_lost():
    """Р1: пачка у стока без ответа к сроку — «в полёте», после ответа — «записано»."""
    sink = _StopSink()
    worker = _worker(sink)
    try:
        for n in range(50):
            worker.write({"n": n})
        _bounded(lambda: worker.flush(0))
        assert sink.entered[0].wait(5.0), "сток не вошёл за 5 с"
        drain_thread = worker._thread

        outcome = _bounded(lambda: worker.close(0.5))

        assert outcome == (0, 50)
        assert worker.counters() == _buckets(0, 0, 0, 50, 0)
        assert worker.get_info().get("inflight_on_close") == 50

        sink.release_all()
        _join_drain(drain_thread, 5.0)

        assert worker.counters() == _buckets(50, 0, 0, 0, 0)
        assert worker.totals() == (50, 0)
    finally:
        sink.release_all()


def test_taken_not_handed_and_channel_rest_are_lost():
    """Р2: отданное стоку — «в полёте», взятое и не отданное — «потеряно» и стоку после ``close`` не идёт."""
    sink = _StopSink()
    worker = _worker(sink, batch_size=10)
    try:
        worker.write({"n": 0})
        _bounded(lambda: worker.flush(0))
        assert sink.entered[0].wait(5.0), "сток не вошёл за 5 с"
        for n in range(1, 26):
            worker.write({"n": n})
        sink.gates[0].set()  # отпущен только первый вызов
        assert sink.entered[1].wait(5.0), "второй вызов стока не вошёл за 5 с"
        assert sink.sizes == [1, 10]
        drain_thread = worker._thread

        _bounded(lambda: worker.close(0.3))

        assert worker.counters() == _buckets(1, 0, 15, 10, 0)
        assert sink.sizes == [1, 10]

        sink.release_all()
        _join_drain(drain_thread, 2.0)

        assert sink.sizes == [1, 10], "после закрытия по сроку сток зван ещё раз"
        assert worker.counters() == _buckets(11, 0, 15, 0, 0)
        assert worker.totals() == (11, 15)
    finally:
        sink.release_all()


def test_late_failure_after_close_moves_to_sink_failed():
    """Р3: сток бросил уже после ``close`` — запись переезжает из «в полёте» в ``sink_failed``."""
    sink = _StopSink(raises=True)
    worker = _worker(sink)
    try:
        for n in range(50):
            worker.write({"n": n})
        _bounded(lambda: worker.flush(0))
        assert sink.entered[0].wait(5.0), "сток не вошёл за 5 с"
        drain_thread = worker._thread

        _bounded(lambda: worker.close(0.3))
        sink.release_all()
        _join_drain(drain_thread, 5.0)

        assert worker.counters() == _buckets(0, 50, 0, 0, 0)
        assert worker.totals() == (0, 50)
    finally:
        sink.release_all()


def test_close_zero_never_counts_a_record_twice():
    """Р4: 1500 гонок ``close(timeout=0)`` с дренажем — сумма корзин всегда 3, ``written`` = пришедшему в сток."""

    def race() -> tuple[list, list]:
        wrong_sum: list = []
        wrong_written: list = []
        for repeat in range(1500):
            received: list[int] = []

            def sink(batch: list[dict], received: list[int] = received) -> int:
                received.append(len(batch))
                return len(batch)

            worker = BatchDrainWorker(sink, 64, counter_name="dropped", batch_size=1, flush_interval_sec=0.0005)
            for n in range(3):
                worker.write({"n": n})
            drain_thread = worker._thread
            worker.close(timeout=0)
            _join_drain(drain_thread, 2.0)
            totals = worker.totals()
            if sum(totals) != 3:
                wrong_sum.append((repeat, totals))
            if totals[0] != sum(received):
                wrong_written.append((repeat, totals, sum(received)))
        return wrong_sum, wrong_written

    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        wrong_sum, wrong_written = _bounded(race, timeout=180.0)
    finally:
        sys.setswitchinterval(previous)

    assert (len(wrong_sum), len(wrong_written)) == (0, 0), (
        f"из 1500 повторов: sum(totals()) != 3 — {len(wrong_sum)}, первые (повтор, totals) {wrong_sum[:3]}; "
        f"written != пришедшему в сток — {len(wrong_written)}, первые (повтор, totals, в стоке) {wrong_written[:3]}"
    )


def test_flush_inline_racing_close_counts_in_flight():
    """Р5: ``flush`` без потока дренажа держит пачку в своём кадре — ``close`` рядом обязан её видеть."""
    sink = _StopSink()
    worker = _worker(sink)
    worker._ensure_thread = lambda: None  # потока дренажа нет: сливает сам flush
    flusher = threading.Thread(target=lambda: worker.flush(0), daemon=True)
    try:
        for n in range(4):
            worker.write({"n": n})
        flusher.start()
        assert sink.entered[0].wait(5.0), "сток не вошёл за 5 с"

        outcome = _bounded(lambda: worker.close(0.3))

        assert outcome == (0, 4)
        assert worker.counters() == _buckets(0, 0, 0, 4, 0)

        sink.release_all()
        flusher.join(5.0)
        assert not flusher.is_alive(), "flush не вернулся за 5 с после отпуска стока"

        assert worker.counters() == _buckets(4, 0, 0, 0, 0)
    finally:
        sink.release_all()
