"""Поток уборки документов: жизнь потока и пульс без уборки (задача 1.5i, слепой RED).

Источник ожиданий — ``contract/retention.md`` плана ``plans/2026-11-27_journal-unified-service``, раздел
«Уборка вне пульса», «Литералы тестов 1.5i», пункты 8 и 9. Реализации при написании не было.

Сток — двойник, подключается настоящим ``wire_document_sink`` по строке фабрики. «Зависшая уборка» — ожидание
события не дольше 8 с; в конце теста событие ставится, потоки дожидаются.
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
_THREAD = "documents-sweep-sweep8"
_STUCK_LINE = "[observability] поток уборки документов не остановился за 0.5 с"

# Сток, который отдаст фабрика на следующей сшивке.
_NEXT_SINK: list = []


class _PurgeOnlySink:
    """Сток без ``purge_periodic``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []  # (имя потока, аргумент)
        self.idents: list[int] = []
        self.called = threading.Event()
        self.release = threading.Event()
        self.closed_at: float | None = None

    def append(self, document: dict) -> bool:
        return True

    def _note(self, argument: object) -> int:
        self.calls.append((threading.current_thread().name, argument))
        self.idents.append(threading.get_ident())
        self.called.set()
        self.release.wait(8.0)
        return 0

    def purge_expired(self, now: float | None = None) -> int:
        return self._note("purge_expired")

    def close(self) -> None:
        self.closed_at = time.perf_counter()


class _PeriodicSink(_PurgeOnlySink):
    def purge_periodic(self, interval: float) -> int:
        return self._note(interval)


def _factory(config: dict):
    return _NEXT_SINK.pop()


def _sweepers() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith(_PREFIX) and t.is_alive()]


def _gone(timeout: float) -> bool:
    """Все потоки уборки вышли за ``timeout``."""
    deadline = time.perf_counter() + timeout
    while _sweepers():
        if time.perf_counter() >= deadline:
            return False
        time.sleep(0.02)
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
def wired():
    """``wire(sink, interval)`` — процесс ``sweep8`` с настоящей сшивкой; после теста всё отпущено и снято."""
    made: list = []
    _NEXT_SINK.clear()

    def wire(sink, interval: float = 60):
        _NEXT_SINK.append(sink)
        svc = _Svc({"observability_app": _section(f"{__name__}:_factory", purge_interval_sec=interval)}, name="sweep8")
        assert wiring.wire_document_sink(svc) is sink, svc.warnings
        made.append((svc, sink))
        return svc

    yield wire
    for _, sink in made:
        sink.release.set()
    for svc, _ in made:
        wiring.unwire_document_sink(svc)
    _gone(5.0)
    _NEXT_SINK.clear()


# -- 8 -----------------------------------------------------------------------------------


def test_sweeper_thread_lifecycle(wired):
    """Поток заводится только ``start_document_sweeper``, не держит зовущего и останавливается в своём бюджете."""
    assert _sweepers() == [], "стенд: поток уборки остался от соседа"

    # Плечо 1: старт, вызов на своём потоке, штатный стоп.
    sink = _PeriodicSink()
    svc = wired(sink)
    assert _sweepers() == [], "wire_document_sink завёл поток уборки"
    elapsed = _bounded(lambda: wiring.start_document_sweeper(svc))
    assert elapsed <= 0.5, f"start_document_sweeper держал зовущего {elapsed:.3f} с"
    assert sink.called.wait(1.0), "за 1,0 с уборка не позвана"
    time.sleep(0.3)
    assert sink.calls == [(_THREAD, 60.0)]
    sink.release.set()
    _bounded(lambda: wiring.unwire_document_sink(svc))
    assert _gone(2.0), f"поток уборки жив: {_sweepers()}"

    # Плечо 2: уборка висит — стоп не ждёт её дольше 0,5 с и говорит об этом.
    sink = _PeriodicSink()
    svc = wired(sink)
    _bounded(lambda: wiring.start_document_sweeper(svc))
    assert sink.called.wait(1.0), "плечо 2: за 1,0 с уборка не позвана"
    entered = time.perf_counter()
    elapsed = _bounded(lambda: wiring.unwire_document_sink(svc))
    assert elapsed <= 2.5, f"unwire_document_sink занял {elapsed:.3f} с"
    assert any(_STUCK_LINE in line for line in svc.warnings), svc.warnings
    assert sink.closed_at is not None, "close() стока не вызван"
    assert sink.closed_at - entered >= 0.45, f"close() через {sink.closed_at - entered:.3f} с после входа"
    sink.release.set()
    assert _gone(2.0), f"поток уборки жив после отпускания: {_sweepers()}"

    # Плечо 3: у стока только purge_expired.
    sink = _PurgeOnlySink()
    sink.release.set()
    svc = wired(sink)
    _bounded(lambda: wiring.start_document_sweeper(svc))
    assert sink.called.wait(1.0), "плечо 3: за 1,0 с purge_expired не позван"
    assert sink.calls[0] == (_THREAD, "purge_expired")
    _bounded(lambda: wiring.unwire_document_sink(svc))
    assert _gone(2.0)

    # Плечо 4: негодный период — интервал 3600, поток жив.
    for raw in (math.inf, 1e10, math.nan):
        sink = _PeriodicSink()
        sink.release.set()
        svc = wired(sink, raw)
        _bounded(lambda: wiring.start_document_sweeper(svc))
        assert sink.called.wait(1.0), f"period={raw!r}: за 1,0 с уборка не позвана"
        time.sleep(0.5)
        assert sink.calls == [(_THREAD, 3600.0)], f"period={raw!r}"
        assert _sweepers() == [_THREAD], f"period={raw!r}: поток умер"
        _bounded(lambda: wiring.unwire_document_sink(svc))
        assert _gone(2.0), f"period={raw!r}: поток не остановился"


# -- 9 -----------------------------------------------------------------------------------


class _PulseServices:
    """Минимальный процесс для настоящего ``ProcessHeartbeat``: пульс 0,05 с, потоки отправок записаны."""

    def __init__(self, worker_manager: WorkerManager, sink) -> None:
        self.name = "pulse9"
        self.worker_manager = worker_manager
        self.document_sink = sink
        self.send_idents: list[int] = []
        self._config = {"heartbeat_interval": 0.05}

    def get_config(self, key: str, default=None):
        return self._config.get(key, default)

    def send_message(self, target: str, message: dict) -> bool:
        self.send_idents.append(threading.get_ident())
        return True

    def log_info(self, msg: str, **kw) -> None: ...

    def log_debug(self, msg: str, **kw) -> None: ...

    def log_warning(self, msg: str, **kw) -> None: ...

    def log_error(self, msg: str, **kw) -> None: ...


def test_heartbeat_never_runs_document_sweep():
    """Пульс уборку документов не зовёт: висящая уборка не может задержать признак жизни."""
    sink = _PeriodicSink()
    manager = WorkerManager(manager_name="wm_pulse9")
    manager.initialize()
    services = _PulseServices(manager, sink)
    try:
        ProcessHeartbeat(services).start()
        time.sleep(1.0)
        pulse_threads = set(services.send_idents)
        sends = len(services.send_idents)
        swept_on_pulse = sum(1 for ident in sink.idents if ident in pulse_threads)
    finally:
        sink.release.set()
        manager.stop_all_workers()

    seen = f"отправок пульса {sends}, вызовов уборки на потоке пульса {swept_on_pulse}"
    assert sends >= 5, seen
    assert swept_on_pulse == 0, seen


# -- настоящий шов ProcessModule ---------------------------------------------------------


def test_process_wiring_starts_the_sweeper(tmp_path, monkeypatch):
    """Настоящий шов: ``ProcessModule._wire_observability_hub`` заводит поток, и уборка доходит до файла БД.

    Всё настоящее: процесс, фабрика журнала из боевого ``system.yaml`` (по строке), SQL-файл во временном
    каталоге, политика. Эффект уборки — по содержимому файла: потолок ``cap_rows: 3`` над 8 строками.
    ``Services`` берётся строкой через ``resolve_factory``: статического импорта во фреймворке нет.
    """
    import sqlite3
    from contextlib import closing

    from multiprocess_framework.modules.process_module.core.process_module import ProcessModule

    resolve = wiring.resolve_factory
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "documents.db"
    thread_name = "documents-sweep-sweep_seam"
    section = {
        "factory": "Services.journal.wiring:make_journal_sink",
        "config": {
            "default_storage": "main",
            "storages": {
                "main": {"factory": "Services.documents.wiring:make_journal_storage", "config": {"db_path": str(db)}}
            },
            "journals": {"verdict": {"delivery": "sync", "retention_sec": 2_592_000, "cap_rows": 3}},
            "purge_interval_sec": 60,
        },
    }
    resolved = resolve("Services.journal.policy:resolve_journal_config")(section, None)
    published = resolve("Services.journal.policy:publish_policy")(resolved)
    assert published["failed"] == {} and published["published"], published

    seed = resolve("Services.documents.wiring:make_journal_storage")({"db_path": str(db)})
    try:
        assert seed.write_batch([{"journal": "verdict", "event": f"e{i}"} for i in range(8)]) == 8
    finally:
        seed.close()

    def events() -> list[str]:
        with closing(sqlite3.connect(str(db), timeout=10.0)) as conn:
            query = "SELECT event FROM documents WHERE kind = 'verdict' ORDER BY pos"
            return [row[0] for row in conn.execute(query)]

    assert len(events()) == 8, "стенд: строки не легли в файл"
    assert thread_name not in _sweepers(), "стенд: поток уборки остался от соседа"

    process = ProcessModule("sweep_seam", config={"observability_app": {"documents": resolved}})
    try:
        _bounded(process._wire_observability_hub)
        assert process.document_sink is not None, "стенд: плоскость документов не поднялась"

        deadline = time.perf_counter() + 2.0
        while len(events()) != 3 and time.perf_counter() < deadline:
            time.sleep(0.02)
        assert thread_name in _sweepers(), f"потока {thread_name} нет; строк в файле {len(events())}"
        assert events() == ["e5", "e6", "e7"], "уборка не дошла до хранилища"

        _bounded(process._flush_observability)  # боевой путь снятия
        assert _gone(2.0), f"поток уборки жив после снятия: {_sweepers()}"
    finally:
        _bounded(process._flush_observability)
        resolve("Services.journal.wiring:reset_current_journal")()
