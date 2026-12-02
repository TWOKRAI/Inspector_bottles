"""Опасности потока уборки документов (задача 1.5i, часть C): тесты автора реализации.

Повторный старт, исключение в теле цикла, расписание по ``due``, остановка при идущем проходе,
пульс без уборки, отсев периода. Сток — двойник, подключается настоящим ``wire_document_sink``
по строке фабрики. Каждый поток уборки останавливается в teardown фикстуры; вызовы, которые
могут зависнуть, идут в daemon-потоке со сроком.
"""

from __future__ import annotations

import math
import threading
import time

import pytest

from multiprocess_framework.modules.process_module.heartbeat.process_heartbeat import ProcessHeartbeat
from multiprocess_framework.modules.process_module.managers import observability_wiring as wiring
from multiprocess_framework.modules.process_module.tests.test_observability_documents_hazards import _section, _Svc
from multiprocess_framework.modules.worker_module import WorkerManager

_PREFIX = "documents-sweep-"
_STUCK = "[observability] поток уборки документов не остановился за 0.5 с"
_BODY = "[observability] поток уборки документов: RuntimeError"

_NEXT_SINK: list = []


class _ExpiredOnlySink:
    """Сток без ``purge_periodic``: вызовы пишутся ``(имя потока, аргумент)``, проход ждёт ``release``."""

    def __init__(self, *, hold: bool = False) -> None:
        self.calls: list[tuple[str, object]] = []
        self.called = threading.Event()
        self.release = threading.Event()
        if not hold:
            self.release.set()
        self.closed_at: float | None = None

    def append(self, document: dict) -> bool:
        return True

    def _note(self, argument: object) -> int:
        self.calls.append((threading.current_thread().name, argument))
        self.called.set()
        self.release.wait(8.0)
        return 0

    def purge_expired(self, now: float | None = None) -> int:
        return self._note("purge_expired")

    def close(self) -> None:
        self.closed_at = time.perf_counter()


class _PeriodicSink(_ExpiredOnlySink):
    def purge_periodic(self, interval: float) -> int:
        return self._note(interval)


class _DeafSvc(_Svc):
    """Процесс, чей логгер сам бросает."""

    def _log_warning(self, message: str, module: str = "") -> None:
        raise RuntimeError("логгер упал")


def _factory(config: dict):
    return _NEXT_SINK.pop()


def _sweepers(name: str) -> list[str]:
    return [t.name for t in threading.enumerate() if t.name == f"{_PREFIX}{name}" and t.is_alive()]


def _gone(timeout: float) -> bool:
    deadline = time.perf_counter() + timeout
    while [t for t in threading.enumerate() if t.name.startswith(_PREFIX) and t.is_alive()]:
        if time.perf_counter() >= deadline:
            return False
        time.sleep(0.02)
    return True


def _until(predicate, timeout: float) -> bool:
    deadline = time.perf_counter() + timeout
    while not predicate():
        if time.perf_counter() >= deadline:
            return False
        time.sleep(0.01)
    return True


def _bounded(fn, timeout: float = 15.0) -> float:
    """Вызов в daemon-потоке со сроком; возврат — длительность по ``perf_counter``."""
    box: dict = {}

    def run() -> None:
        started = time.perf_counter()
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc
        box["elapsed"] = time.perf_counter() - started

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box["elapsed"]


@pytest.fixture
def plant(monkeypatch):
    """``plant(sink, interval, name, svc_class)`` — процесс с настоящей сшивкой; после теста потоки сняты.

    ``monkeypatch`` запрошен здесь, чтобы его откат шёл ПОСЛЕ остановки потоков: поток не должен
    увидеть настоящую функцию на полпути.
    """
    made: list = []
    _NEXT_SINK.clear()

    def wire(sink, interval: object = 60, name: str = "haz", svc_class=_Svc):
        _NEXT_SINK.append(sink)
        svc = svc_class({"observability_app": _section(f"{__name__}:_factory", purge_interval_sec=interval)}, name=name)
        assert wiring.wire_document_sink(svc) is sink, svc.warnings
        made.append((svc, sink))
        return svc

    yield wire
    for _, sink in made:
        sink.release.set()
    for svc, _ in made:
        _bounded(lambda svc=svc: wiring.unwire_document_sink(svc))
    _NEXT_SINK.clear()
    assert _gone(5.0), "поток уборки пережил тест"


# -- повторный старт ---------------------------------------------------------------------


def test_repeat_and_concurrent_start_keep_one_thread(plant):
    """Восемь одновременных стартов и повторный старт: прежний поток остановлен, живой — один, лишнего прохода нет."""
    assert wiring.start_document_sweeper(_Svc({}, name="haz_none")) is False
    assert _sweepers("haz_none") == []

    sink = _PeriodicSink()
    svc = plant(sink, name="haz1")
    gate = threading.Barrier(8)
    results: list = []

    def start() -> None:
        gate.wait(5.0)
        results.append(wiring.start_document_sweeper(svc))

    starters = [threading.Thread(target=start, daemon=True) for _ in range(8)]
    for t in starters:
        t.start()
    for t in starters:
        t.join(5.0)
    assert sink.called.wait(1.0)
    assert results == [True] * 8
    assert _until(lambda: _sweepers("haz1") == ["documents-sweep-haz1"], 2.0), _sweepers("haz1")

    # Повторный старт при живом простаивающем потоке: остановка мгновенная, без WARNING.
    box: dict = {}
    elapsed = _bounded(lambda: box.setdefault("started", wiring.start_document_sweeper(svc)))
    assert box["started"] is True
    assert elapsed <= 0.2, elapsed
    time.sleep(0.2)
    assert _sweepers("haz1") == ["documents-sweep-haz1"]
    assert sink.calls == [("documents-sweep-haz1", 60.0)], "перезапуск обошёл срок уборки"
    assert not any(_STUCK in line for line in svc.warnings), svc.warnings

    # После остановки новый старт на том же процессе заводит свежий поток на новом стоке.
    _bounded(lambda: wiring.unwire_document_sink(svc))
    assert _until(lambda: _sweepers("haz1") == [], 2.0)
    fresh = _PeriodicSink()
    _NEXT_SINK.append(fresh)
    assert wiring.wire_document_sink(svc) is fresh
    assert wiring.start_document_sweeper(svc) is True
    assert fresh.called.wait(1.0)
    assert fresh.calls == [("documents-sweep-haz1", 60.0)]
    assert sink.calls == [("documents-sweep-haz1", 60.0)]


def test_restart_during_a_stuck_pass_never_sweeps_twice_at_once(plant):
    """Пересшивка и перезапуск при висящем проходе: стоп ждёт 0,5 с и говорит, новый поток ждёт выхода прежнего."""
    first = _PeriodicSink(hold=True)
    svc = plant(first, name="haz12")
    wiring.start_document_sweeper(svc)
    assert first.called.wait(1.0)

    second = _PeriodicSink()
    _NEXT_SINK.append(second)
    assert wiring.wire_document_sink(svc) is second
    box: dict = {}
    elapsed = _bounded(lambda: box.setdefault("started", wiring.start_document_sweeper(svc)))
    assert box["started"] is True
    assert 0.45 <= elapsed <= 2.5, elapsed
    assert sum(_STUCK in line for line in svc.warnings) == 1, svc.warnings

    time.sleep(0.3)
    assert second.calls == [], "новый поток убирал, пока прежний в проходе"
    first.release.set()
    assert second.called.wait(2.0), "после выхода прежнего новый поток не убрал"
    assert second.calls == [("documents-sweep-haz12", 60.0)]
    assert first.calls == [("documents-sweep-haz12", 60.0)]
    assert _until(lambda: _sweepers("haz12") == ["documents-sweep-haz12"], 2.0), _sweepers("haz12")


class _CountingSink(_PeriodicSink):
    """Сток со счётчиком одновременных проходов, общим для нескольких стоков одного процесса."""

    def __init__(self, gauge: dict, *, hold: bool = False) -> None:
        super().__init__(hold=hold)
        self.gauge = gauge

    def _note(self, argument: object) -> int:
        with self.gauge["lock"]:
            self.gauge["active"] += 1
            self.gauge["peak"] = max(self.gauge["peak"], self.gauge["active"])
        try:
            return super()._note(argument)
        finally:
            with self.gauge["lock"]:
                self.gauge["active"] -= 1


def test_stop_then_start_with_a_hung_pass_never_overlaps(plant):
    """Снятие при висящем проходе, пересшивка, новый старт: новый поток ждёт замка прохода, пик одновременных — 1."""
    gauge = {"lock": threading.Lock(), "active": 0, "peak": 0}
    first = _CountingSink(gauge, hold=True)
    svc = plant(first, name="haz14")
    wiring.start_document_sweeper(svc)
    assert first.called.wait(1.0)
    _bounded(lambda: wiring.unwire_document_sink(svc))
    assert sum(_STUCK in line for line in svc.warnings) == 1, svc.warnings

    second = _CountingSink(gauge)
    _NEXT_SINK.append(second)
    assert wiring.wire_document_sink(svc) is second
    elapsed = _bounded(lambda: wiring.start_document_sweeper(svc))
    assert elapsed <= 0.2, elapsed
    time.sleep(0.3)
    assert second.calls == [], "новый поток убирал при висящем проходе прежнего"
    first.release.set()
    assert second.called.wait(2.0), "после конца висящего прохода новый поток не убрал"
    assert second.calls == [("documents-sweep-haz14", 60.0)]
    assert gauge["peak"] == 1, gauge


def test_unwire_waits_for_a_hung_pass_of_a_replaced_thread(plant):
    """Висит проход заменённого потока, новый ждёт замка: снятие ждёт проход 0,5 с и говорит, новый не убирает."""
    first = _PeriodicSink(hold=True)
    svc = plant(first, name="haz15")
    wiring.start_document_sweeper(svc)
    assert first.called.wait(1.0)
    second = _PeriodicSink()
    _NEXT_SINK.append(second)
    assert wiring.wire_document_sink(svc) is second
    _bounded(lambda: wiring.start_document_sweeper(svc))
    assert sum(_STUCK in line for line in svc.warnings) == 1, svc.warnings

    elapsed = _bounded(lambda: wiring.unwire_document_sink(svc))
    assert 0.4 <= elapsed <= 2.5, elapsed
    assert sum(_STUCK in line for line in svc.warnings) == 2, svc.warnings
    assert second.closed_at is not None
    first.release.set()
    assert _until(lambda: _sweepers("haz15") == [], 2.0), _sweepers("haz15")
    assert second.calls == []


def test_start_without_purge_stops_the_previous_thread(plant):
    """Сток без ``purge_expired``: потока нет, прежний поток процесса остановлен."""
    svc = plant(_PeriodicSink(), name="haz13")
    assert wiring.start_document_sweeper(svc) is True
    assert _until(lambda: _sweepers("haz13") == ["documents-sweep-haz13"], 1.0)
    setattr(svc, wiring.DOCUMENT_SINK_ATTR, object())
    assert wiring.start_document_sweeper(svc) is False
    assert _until(lambda: _sweepers("haz13") == [], 2.0), _sweepers("haz13")
    assert not any(_STUCK in line for line in svc.warnings), svc.warnings


# -- исключение в теле цикла -------------------------------------------------------------


def test_body_exception_is_heard_and_the_loop_goes_on(plant, monkeypatch):
    """Отказ прохода — WARNING с классом, поток жив, следующий проход — через период от срока, а не от конца отказа.

    Отказавший проход длится 0,03 с: часы ``time.monotonic()`` на Windows тикают по 15,6 мс, и мгновенный
    отказ не отличил бы расписание «от срока» (0,2 с) от расписания «от конца прохода» (0,23 с).
    """
    seen: list[float] = []

    def flaky(svc, now=None):
        seen.append(now)
        if len(seen) == 1:
            time.sleep(0.03)
            raise RuntimeError("boom")
        return 0

    monkeypatch.setattr(wiring, "sweep_process_documents", flaky)
    svc = plant(_PeriodicSink(), interval=0.2, name="haz2")
    assert wiring.start_document_sweeper(svc) is True
    assert _until(lambda: len(seen) >= 3, 3.0), f"проходов {len(seen)}"
    assert _BODY in svc.warnings, svc.warnings
    assert _sweepers("haz2") == ["documents-sweep-haz2"]
    assert seen[1] - seen[0] == pytest.approx(0.2, abs=1e-6)


def test_throwing_logger_does_not_kill_the_loop(plant, monkeypatch):
    """Отказ прохода при логгере, который сам бросает: поток жив и продолжает по расписанию."""
    seen: list[float] = []

    def failing(svc, now=None):
        seen.append(now)
        raise RuntimeError("boom")

    monkeypatch.setattr(wiring, "sweep_process_documents", failing)
    svc = plant(_PeriodicSink(), interval=0.1, name="haz3", svc_class=_DeafSvc)
    assert wiring.start_document_sweeper(svc) is True
    assert _until(lambda: len(seen) >= 3, 2.0), f"проходов {len(seen)}"
    assert _sweepers("haz3") == ["documents-sweep-haz3"]


# -- расписание по due -------------------------------------------------------------------


def test_schedule_steps_by_interval_from_due(plant, monkeypatch):
    """Быстрые проходы: ``now`` растёт ровно на период — расписание по сроку, не по концу прохода."""
    seen: list[float] = []

    def quick(svc, now=None):
        seen.append(now)
        time.sleep(0.03)
        return 0

    monkeypatch.setattr(wiring, "sweep_process_documents", quick)
    svc = plant(_PeriodicSink(), interval=0.2, name="haz4")
    wiring.start_document_sweeper(svc)
    assert _until(lambda: len(seen) >= 4, 3.0), f"проходов {len(seen)}"
    steps = [b - a for a, b in zip(seen[:3], seen[1:4])]
    assert steps == [pytest.approx(0.2, abs=1e-6)] * 3, steps


def test_slow_pass_does_not_trigger_catch_up_burst(plant, monkeypatch):
    """Проход дольше периода: срок в прошлом → ``monotonic()``, догоняющей пачки проходов нет."""
    seen: list[float] = []

    def slow_first(svc, now=None):
        seen.append(now)
        if len(seen) == 1:
            time.sleep(0.4)
        return 0

    monkeypatch.setattr(wiring, "sweep_process_documents", slow_first)
    svc = plant(_PeriodicSink(), interval=0.1, name="haz5")
    wiring.start_document_sweeper(svc)
    assert _until(lambda: len(seen) >= 3, 3.0), f"проходов {len(seen)}"
    assert seen[1] - seen[0] >= 0.3, seen
    assert seen[2] - seen[1] == pytest.approx(0.1, abs=1e-6), seen


def test_real_sweep_is_not_skipped_by_its_own_deadline(plant):
    """Поток и ``sweep_process_documents`` считают срок одинаково: за 0,9 с при периоде 0,2 проходов не меньше 4."""
    sink = _PeriodicSink()
    svc = plant(sink, interval=0.2, name="haz6")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    time.sleep(0.9)
    calls = list(sink.calls)
    assert len(calls) >= 4, calls
    assert {argument for _, argument in calls} == {0.2}


# -- остановка ---------------------------------------------------------------------------


def test_stop_while_a_pass_runs(plant):
    """Висящий проход: стоп ждёт 0,5 с, говорит об этом, закрывает сток; после отпускания нового прохода нет."""
    sink = _PeriodicSink(hold=True)
    svc = plant(sink, interval=0.05, name="haz7")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    elapsed = _bounded(lambda: wiring.unwire_document_sink(svc))
    assert 0.45 <= elapsed <= 2.5, elapsed
    assert sum(_STUCK in line for line in svc.warnings) == 1, svc.warnings
    assert sink.closed_at is not None
    sink.release.set()
    assert _until(lambda: _sweepers("haz7") == [], 2.0)
    assert len(sink.calls) == 1, sink.calls


def test_concurrent_unwire_during_a_pass(plant):
    """Два снятия одновременно при висящем проходе: оба возвращаются, исключений нет, WARNING один."""
    sink = _PeriodicSink(hold=True)
    svc = plant(sink, name="haz8")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    errors: list = []

    def unwire() -> None:
        try:
            wiring.unwire_document_sink(svc)
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            errors.append(exc)

    pair = [threading.Thread(target=unwire, daemon=True) for _ in range(2)]
    for t in pair:
        t.start()
    for t in pair:
        t.join(5.0)
    assert [t.is_alive() for t in pair] == [False, False]
    assert errors == []
    assert sum(_STUCK in line for line in svc.warnings) == 1, svc.warnings
    sink.release.set()
    assert _until(lambda: _sweepers("haz8") == [], 2.0)


def test_idle_stop_is_immediate_and_quiet(plant):
    """Поток ждёт следующего часа: стоп прерывает ожидание сразу и без WARNING."""
    sink = _PeriodicSink()
    svc = plant(sink, name="haz9")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    time.sleep(0.1)
    elapsed = _bounded(lambda: wiring.unwire_document_sink(svc))
    assert elapsed <= 0.2, elapsed
    assert not any(_STUCK in line for line in svc.warnings), svc.warnings
    assert _until(lambda: _sweepers("haz9") == [], 2.0)


# -- общий срок остановки: close получает остаток (ревью этапа 5, п. 4) -------------------


class _BudgetSink(_PeriodicSink):
    """Сток с ``close(timeout=2.0)`` как у ``Journal``: каждый вызов пишет полученный срок."""

    def __init__(self, *, hold: bool = False) -> None:
        super().__init__(hold=hold)
        self.close_args: list[float] = []

    def close(self, timeout: float = 2.0) -> None:
        self.close_args.append(timeout)
        super().close()


class _InnerTypeErrorSink(_PeriodicSink):
    """``close(timeout)`` принимает срок, но сам бросает ``TypeError`` изнутри."""

    def __init__(self) -> None:
        super().__init__()
        self.close_args: list[float] = []

    def close(self, timeout: float = 2.0) -> None:
        self.close_args.append(timeout)
        raise TypeError("отказ внутри close")


def test_unwire_passes_remaining_budget_to_close(plant):
    """Висящий проход: 0,5 с ушло на ожидание потока, ``close`` получает остаток общих 2,0 с — 1,5 с."""
    sink = _BudgetSink(hold=True)
    svc = plant(sink, name="haz10")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    elapsed = _bounded(lambda: wiring.unwire_document_sink(svc))
    assert 0.45 <= elapsed <= 2.5, elapsed
    assert sum(_STUCK in line for line in svc.warnings) == 1, svc.warnings
    assert len(sink.close_args) == 1, sink.close_args
    assert sink.close_args[0] == pytest.approx(1.5, abs=0.05), sink.close_args
    sink.release.set()
    assert _until(lambda: _sweepers("haz10") == [], 2.0)


def test_quick_stop_leaves_close_almost_the_whole_budget(plant):
    """Поток ждёт следующего часа: стоп мгновенный, ``close`` получает почти все 2,0 с."""
    sink = _BudgetSink()
    svc = plant(sink, name="haz11")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    time.sleep(0.1)
    _bounded(lambda: wiring.unwire_document_sink(svc))
    assert len(sink.close_args) == 1, sink.close_args
    assert 1.7 <= sink.close_args[0] <= 2.0, sink.close_args
    assert not any(_STUCK in line for line in svc.warnings), svc.warnings


def test_old_form_close_is_called_without_argument(plant):
    """Сток старой формы ``close(self)``: зовётся без аргумента, закрыт, отказа в логе нет."""
    sink = _PeriodicSink()
    svc = plant(sink, name="haz12")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    _bounded(lambda: wiring.unwire_document_sink(svc))
    assert sink.closed_at is not None
    assert svc.warnings == [], svc.warnings


def test_type_error_inside_close_is_not_retried(plant):
    """``TypeError`` изнутри ``close(timeout)``: вызов ровно один, второго «без аргумента» нет."""
    sink = _InnerTypeErrorSink()
    svc = plant(sink, name="haz13")
    wiring.start_document_sweeper(svc)
    assert sink.called.wait(1.0)
    _bounded(lambda: wiring.unwire_document_sink(svc))
    assert len(sink.close_args) == 1, sink.close_args
    assert 1.7 <= sink.close_args[0] <= 2.0, sink.close_args
    assert getattr(svc, "document_sink", None) is None


# -- отсев периода -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (60, 60.0),
        (0.5, 0.5),
        (604_800, 604_800.0),
        (604_800.5, 3600.0),
        (1e10, 3600.0),
        (True, 3600.0),
        (False, 3600.0),
        (0, 3600.0),
        (-1, 3600.0),
        (math.nan, 3600.0),
        (math.inf, 3600.0),
        (-math.inf, 3600.0),
        ("часто", 3600.0),
        ("60", 3600.0),
        (None, 3600.0),
    ],
)
def test_interval_is_sanitised_before_purge_periodic(plant, raw, expected):
    sink = _PeriodicSink()
    svc = plant(sink, interval=raw, name="haz10")
    assert wiring.sweep_process_documents(svc, now=1000.0) == 0
    assert sink.calls == [(threading.current_thread().name, expected)]
    assert svc.warnings == []


def test_poisoned_interval_attribute_is_sanitised_too(plant):
    """Период, записанный в процесс мимо сшивки, тоже отсеивается: ``purge_periodic`` не получает ``nan``."""
    sink = _PeriodicSink()
    svc = plant(sink, name="haz11")
    setattr(svc, wiring._PURGE_INTERVAL_ATTR, math.nan)
    assert wiring.sweep_process_documents(svc, now=1000.0) == 0
    assert sink.calls == [(threading.current_thread().name, 3600.0)]


# -- пульс без уборки --------------------------------------------------------------------


class _PulseServices:
    """Минимальный процесс для настоящего ``ProcessHeartbeat``: пульс 0,05 с, сток лежит прямо на процессе."""

    def __init__(self, worker_manager: WorkerManager, sink) -> None:
        self.name = "pulse_haz"
        self.worker_manager = worker_manager
        self.document_sink = sink
        self.sends = 0
        self._config = {"heartbeat_interval": 0.05}

    def get_config(self, key: str, default=None):
        return self._config.get(key, default)

    def send_message(self, target: str, message: dict) -> bool:
        self.sends += 1
        return True

    def log_info(self, msg: str, **kw) -> None: ...

    def log_debug(self, msg: str, **kw) -> None: ...

    def log_warning(self, msg: str, **kw) -> None: ...

    def log_error(self, msg: str, **kw) -> None: ...


def test_heartbeat_does_not_sweep_on_any_thread():
    """Пульс уборку не зовёт вовсе (не только на своём потоке); замороженный ``_sweep_documents`` цел."""
    sink = _PeriodicSink()
    manager = WorkerManager(manager_name="wm_pulse_haz")
    manager.initialize()
    services = _PulseServices(manager, sink)
    heartbeat = ProcessHeartbeat(services)
    try:
        heartbeat.start()
        time.sleep(0.6)
        sends = services.sends
        calls = list(sink.calls)
    finally:
        manager.stop_all_workers()
    assert sends >= 3, sends
    assert calls == []

    heartbeat._sweep_documents()
    assert sink.calls == [(threading.current_thread().name, 3600.0)]
