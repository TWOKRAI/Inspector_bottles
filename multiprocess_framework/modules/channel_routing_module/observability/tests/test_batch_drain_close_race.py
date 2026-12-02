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

import pytest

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
    # Корзины, а не только пара totals(): «в полёте» минусом сумму пары не меняет.
    at_close = worker.counters()
    drain_thread.join(5.0)
    assert not drain_thread.is_alive()
    assert worker.totals() == (1, 3)
    # Снимок сразу после close гоняется с поздним ответом (1 запись — «в полёте» или уже written):
    # точно сверяется только итог, здесь — баланс и знак.
    assert (min(at_close.values()), sum(at_close.values())) == (0, 4)
    assert worker.counters() == {
        "written": 1,
        "sink_failed": 0,
        "lost_on_close": 3,
        "inflight_on_close": 0,
        "dropped": 0,
    }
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


class _HookCondition:
    """Обёртка ``threading.Condition``: вход потока с именем ``owner`` зовёт ``hook()`` ДО взятия замка.

    ``hook`` возвращает ``True``, когда сработал, — дальше он не зовётся.
    """

    def __init__(self, inner: threading.Condition, owner: str, hook) -> None:
        self._inner = inner
        self._owner = owner
        self._hook = hook

    def __enter__(self):
        if self._hook is not None and threading.current_thread().name == self._owner and self._hook():
            self._hook = None
        return self._inner.__enter__()

    def __exit__(self, *exc):
        return self._inner.__exit__(*exc)

    def wait(self, timeout=None):
        return self._inner.wait(timeout)

    def notify_all(self) -> None:
        self._inner.notify_all()


def test_close_between_abandon_check_and_handing_never_reaches_sink_or_goes_negative():
    """close встаёт между «брошено?» и «отдан» куска 2: сток после решения не зовётся, корзины не < 0.

    Одна пачка из 4 записей, куски по 2. Крюк — на входе потока дренажа в ``_progress`` перед куском 2
    (сток зван 1 раз, ``written`` 2), ДО взятия замка; в нём ``close(0)`` в другом потоке доходит до
    конца. Проверка брошенности внутри секции видит решение. Вынесенная из секции, она уже пройдена:
    кусок 2 уходит стоку после решения, а поздний ответ уводит ``inflight_on_close`` в −2 при
    сходящейся сумме ``totals()`` — её сверка этого не видит. Детерминированно: окно держит крюк.
    """
    calls: list[int] = []
    after_decision: list[int] = []
    seen: list[dict] = []  # каждый снимок counters(): в стоке, после решения close, после потока
    decided = threading.Event()
    box: dict = {}
    worker: BatchDrainWorker

    def sink(batch: list[dict]) -> int:
        calls.append(len(batch))
        if decided.is_set():
            after_decision.append(len(batch))
        seen.append(worker.counters())
        return len(batch)

    def close_before_chunk_two() -> bool:
        if len(calls) != 1 or worker.counters()["written"] != 2:
            return False  # ещё не перед куском 2

        def run() -> None:
            box["outcome"] = worker.close(0)
            seen.append(worker.counters())
            decided.set()

        closer = threading.Thread(target=run, daemon=True)
        closer.start()
        closer.join(5.0)
        box["closer_alive"] = closer.is_alive()
        return True

    worker = BatchDrainWorker(sink, 64, counter_name="dropped", batch_size=2, flush_interval_sec=5.0, name="hook_race")
    worker._progress = _HookCondition(worker._progress, "batch-drain-hook_race", close_before_chunk_two)
    worker._ensure_thread = lambda: None  # 4 записи ложатся до подъёма потока: одна пачка, два куска
    for n in range(4):
        worker.write({"n": n})
    del worker._ensure_thread
    worker._ensure_thread()
    drain_thread = worker._thread
    assert drain_thread is not None
    drain_thread.join(10.0)
    assert not drain_thread.is_alive()
    seen.append(worker.counters())

    assert box.get("closer_alive") is False, "крюк не сработал или close не вернулся"
    assert box["outcome"] == (2, 2)
    assert after_decision == [], "сток зван после решения close"
    assert calls == [2]
    assert [snapshot for snapshot in seen if min(snapshot.values()) < 0] == []
    assert worker.counters() == _buckets(2, 0, 2, 0)


def test_thread_start_failure_keeps_records_queued_and_voices_once(monkeypatch):
    """Поток дренажа не поднялся: write не бросает, записи ждут в очереди, голос один; flush дожимает сам.

    Повтор старта — на следующей записи не раньше чем через 1 с; поднявшийся поток пишет дальше.
    """
    from multiprocess_framework.modules.logger_module.core import windowed_voice

    voiced: list[str] = []
    monkeypatch.setattr(windowed_voice, "log_windowed", lambda key, *args, **kwargs: voiced.append(key))
    original_start = threading.Thread.start

    def refuse(thread: threading.Thread) -> None:
        if thread.name == "batch-drain-no_thread":
            raise RuntimeError("can't start new thread")
        original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    received: list[int] = []
    worker = BatchDrainWorker(
        lambda batch: received.append(len(batch)), 64, counter_name="dropped", flush_interval_sec=5.0, name="no_thread"
    )

    statuses = [worker.write({"n": n})["status"] for n in range(50)]

    assert statuses == ["success"] * 50
    assert (worker.depth, worker.counters()) == (50, _buckets(0, 0, 0, 0))
    assert voiced == ["batch_drain.no_thread.thread"]
    assert _bounded(lambda: worker.flush(1.0)) == (50, 0)  # потока нет — дожимает сам flush

    monkeypatch.setattr(threading.Thread, "start", original_start)
    time.sleep(1.1)  # пауза повтора старта
    worker.write({"n": 50})
    assert _bounded(lambda: worker.flush(2.0)) == (51, 0)
    assert any(thread.name == "batch-drain-no_thread" for thread in threading.enumerate())
    assert _bounded(lambda: worker.close(2.0)) == (51, 0)
    assert sum(received) == 51
    assert voiced == ["batch_drain.no_thread.thread"]


class _WindowCondition:
    """Обёртка ``threading.Condition`` с крюками ``(имя потока, "enter"|"exit")``.

    ``enter`` — до взятия замка, ``exit`` — после его отпуска. Крюк, вернувший ``True``, снимается.
    """

    def __init__(self, inner: threading.Condition, hooks: dict) -> None:
        self._inner = inner
        self._hooks = hooks

    def _fire(self, phase: str) -> None:
        key = (threading.current_thread().name, phase)
        hook = self._hooks.get(key)
        if hook is not None and hook():
            self._hooks.pop(key, None)

    def __enter__(self):
        self._fire("enter")
        return self._inner.__enter__()

    def __exit__(self, *exc):
        result = self._inner.__exit__(*exc)
        self._fire("exit")
        return result

    def wait(self, timeout=None):
        return self._inner.wait(timeout)

    def notify_all(self) -> None:
        self._inner.notify_all()


def test_abandoned_flag_is_part_of_close_decision_section():
    """Окно сразу после секции решения close: поток дренажа уже видит брошенность, сток не зовётся.

    Пачка из 4 записей, куски по 2. Поток дренажа перед куском 2 (до замка) запускает close(0) в
    потоке ``closer-window`` и ждёт конца его секции решения. Close, отпустив ``_progress``, стоит,
    пока поток дренажа не пройдёт свою секцию перед куском 2. Флаг ``_abandoned`` в секции — кусок 2
    не отдаётся. Флаг после секции — кусок 2 уходит стоку после решения: детерминированно, без
    статистики; поздний ответ ещё и разводит корзины (минус или двойной счёт).
    """
    calls: list[int] = []
    after_decision: list[int] = []
    seen: list[dict] = []
    section_done, drain_passed = threading.Event(), threading.Event()
    box: dict = {}
    hooks: dict = {}
    worker: BatchDrainWorker

    def sink(batch: list[dict]) -> int:
        calls.append(len(batch))
        if section_done.is_set():
            after_decision.append(len(batch))
        seen.append(worker.counters())
        return len(batch)

    def closer_after_section() -> bool:
        section_done.set()  # решение close принято, замок отпущен
        drain_passed.wait(5.0)
        return True

    def drain_left_section() -> bool:
        drain_passed.set()
        return True

    def drain_before_chunk_two() -> bool:
        if len(calls) != 1 or worker.counters()["written"] != 2:
            return False  # ещё не перед куском 2

        def run() -> None:
            box["outcome"] = worker.close(0)
            seen.append(worker.counters())

        hooks[("closer-window", "exit")] = closer_after_section
        hooks[("batch-drain-window", "exit")] = drain_left_section
        threading.Thread(target=run, name="closer-window", daemon=True).start()
        box["section_done"] = section_done.wait(5.0)
        return True

    hooks[("batch-drain-window", "enter")] = drain_before_chunk_two
    worker = BatchDrainWorker(sink, 64, counter_name="dropped", batch_size=2, flush_interval_sec=5.0, name="window")
    worker._progress = _WindowCondition(worker._progress, hooks)
    worker._ensure_thread = lambda: None  # 4 записи ложатся до подъёма потока: одна пачка, два куска
    for n in range(4):
        worker.write({"n": n})
    del worker._ensure_thread
    worker._ensure_thread()
    drain_thread = worker._thread
    assert drain_thread is not None
    drain_thread.join(10.0)
    assert not drain_thread.is_alive()
    closers = [thread for thread in threading.enumerate() if thread.name == "closer-window"]
    for thread in closers:
        thread.join(10.0)
    seen.append(worker.counters())

    assert box.get("section_done") is True, "крюк не сработал или секция close не кончилась"
    assert box["outcome"] == (2, 2)
    assert after_decision == [], "сток зван после решения close"
    assert calls == [2]
    assert [snapshot for snapshot in seen if min(snapshot.values()) < 0] == []
    assert worker.counters() == _buckets(2, 0, 2, 0)  # сумма корзин = 4 принятым, очередь и полёт пусты


def test_write_without_voice_reports_thread_start_failure_instead_of_voicing(monkeypatch):
    """write(voice=False): отказ старта потока — ключ ответа, не голос; голос подаёт зовущий (ревью 1.5j)."""
    from multiprocess_framework.modules.logger_module.core import windowed_voice

    voiced: list[str] = []
    monkeypatch.setattr(windowed_voice, "log_windowed", lambda key, *args, **kwargs: voiced.append(key))
    original_start = threading.Thread.start

    def refuse(thread: threading.Thread) -> None:
        if thread.name == "batch-drain-silent":
            raise RuntimeError("can't start new thread")
        original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse)
    worker = BatchDrainWorker(
        lambda batch: len(batch), 64, counter_name="dropped", flush_interval_sec=5.0, name="silent"
    )
    first = worker.write({"n": 0}, voice=False)
    second = worker.write({"n": 1}, voice=False)  # пауза повтора: старта нет — и метки нет

    assert (first, second, voiced) == (
        {"status": "success", "channel": "silent", "dropped": 0, "thread_failed": True},
        {"status": "success", "channel": "silent", "dropped": 0},
        [],
    )
    worker.voice_thread_failure()
    assert voiced == ["batch_drain.silent.thread"]
    assert _bounded(lambda: worker.close(1.0)) == (2, 0)


@pytest.mark.parametrize("race", [RuntimeError, AssertionError])
def test_stdlib_join_race_on_finished_drain_thread_reads_as_gone(race):
    """join/is_alive кончившегося потока бросает (гонка CPython 3.12, ревью 1.5j) — flush и close не падают.

    Гонку stdlib не вызвать по заказу: поток дренажа подменён кончившимся потоком, чьи join и
    is_alive бросают так же, как при гонке на его tstate-замке. Записи дожимаются в своём потоке.
    """
    received: list[int] = []
    worker = BatchDrainWorker(
        lambda batch: received.append(len(batch)), 64, counter_name="dropped", flush_interval_sec=5.0, name="join_race"
    )
    worker._ensure_thread = lambda: None
    for n in range(3):
        worker.write({"n": n})
    gone = threading.Thread(target=lambda: None, daemon=True)
    gone.start()
    gone.join(5.0)

    def racing(*args, **kwargs):
        raise race("гонка на tstate-замке")

    gone.join = racing
    gone.is_alive = racing
    worker._thread = gone

    assert _bounded(lambda: worker.flush(1.0)) == (3, 0)
    worker.write({"n": 3})
    assert _bounded(lambda: worker.close(1.0)) == (4, 0)
    assert sum(received) == 4
