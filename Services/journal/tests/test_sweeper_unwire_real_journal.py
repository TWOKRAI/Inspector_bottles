"""Настоящий ``Journal`` под швом фреймворка: снятие плоскости при идущем проходе уборки (1.5i, ревью этапа 5, п. 5а).

Сток — ``make_journal_sink`` на маленьком SQLite-файле в ``tmp_path``. Вызывающий — шов фреймворка, как в
процессе: ``wire_document_sink`` → ``start_document_sweeper`` → ``unwire_document_sink``. Проход растянут
настройкой кусков хранилища (``PURGE_CHUNK_ROWS``, ``PURGE_CHUNK_PAUSE_SEC``), код прохода не подменяется.

Ожидания: общий срок плоскости — 2,0 с от входа в ``unwire`` (0,5 с ожидания потока, остаток — ``close``);
WARNING ``не остановился за 0.5 с`` — только при долгом проходе; после ``close`` — не больше одного куска.
"""

from __future__ import annotations

import copy
import sqlite3
import threading
import time
from contextlib import closing
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.managers import observability_wiring as wiring
from Services.documents import store as store_module
from Services.documents.wiring import make_journal_storage
from Services.journal import policy
from Services.journal.wiring import reset_current_journal

_SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
_SQL_FACTORY = "Services.documents.wiring:make_journal_storage"
_STUCK = "[observability] поток уборки документов не остановился за 0.5 с"
_THREAD = "documents-sweep-"


class _Proc:
    """Минимальный процесс для шва: конфиг, имя, WARNING отдельным списком."""

    def __init__(self, config: dict, name: str) -> None:
        self._config = config
        self.name = name
        self.warnings: list[str] = []

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._config
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_warning(self, message: str, module: str = "") -> None:
        self.warnings.append(message)

    def _log_info(self, message: str, module: str = "") -> None:
        return None


def _sql(path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(str(path), timeout=10.0)) as conn:
        return conn.execute(query).fetchall()


def _rows(db) -> int:
    return _sql(db, "SELECT COUNT(*) FROM documents WHERE kind = 'verdict'")[0][0]


def _until(predicate, timeout: float) -> bool:
    deadline = time.perf_counter() + timeout
    while not predicate():
        if time.perf_counter() >= deadline:
            return False
        time.sleep(0.01)
    return True


def _alive(name: str) -> bool:
    return any(t.name == f"{_THREAD}{name}" and t.is_alive() for t in threading.enumerate())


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
def plane(tmp_path, monkeypatch):
    """``plane(rows, chunk, pause, name)`` — файл с ``rows`` записями ``verdict`` сверх потолка 0, процесс со швом.

    После теста: плоскость снята, поток уборки вышел, текущий журнал сброшен.
    """
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    made: list[_Proc] = []

    def build(rows: int, chunk: int, pause: float, name: str):
        db = tmp_path / f"{name}.db"
        seed = make_journal_storage({"db_path": str(db)})
        try:
            assert seed.write_batch([{"journal": "verdict", "event": "e"} for _ in range(rows)]) == rows
        finally:
            seed.close()
        section = {
            "factory": _SINK_FACTORY,
            "config": {
                "default_storage": "main",
                "storages": {"main": {"factory": _SQL_FACTORY, "config": {"db_path": str(db)}}},
                "journals": {"verdict": {"delivery": "sync", "cap_rows": 0}},
            },
        }
        resolved = policy.resolve_journal_config(section, None)
        published = policy.publish_policy(resolved)
        assert published["failed"] == {} and published["published"], published
        monkeypatch.setattr(store_module, "PURGE_CHUNK_ROWS", chunk)
        monkeypatch.setattr(store_module, "PURGE_CHUNK_PAUSE_SEC", pause)
        config = copy.deepcopy(resolved["config"])
        svc = _Proc({"observability_app": {"documents": {"factory": _SINK_FACTORY, "config": config}}}, name)
        sink = wiring.wire_document_sink(svc)
        assert sink is not None and callable(getattr(sink, "purge_periodic", None)), svc.warnings
        made.append(svc)
        return svc, db

    yield build
    for svc in made:
        _bounded(lambda svc=svc: wiring.unwire_document_sink(svc))
    for svc in made:
        assert _until(lambda svc=svc: not _alive(svc.name), 10.0), "поток уборки пережил тест"
    reset_current_journal()


def test_unwire_during_a_long_pass_keeps_the_shared_deadline(plane):
    """Проход 2000 строк кусками по 100 с паузой 0,3 с (~6 с): снятие укладывается в общие 2,0 с, а не 2,5.

    0,5 с — ожидание потока (WARNING), остаток ~1,5 с — ``Journal.close`` ждёт идущий шаг и закрывает хранилище;
    кусок, начатый до закрытия, дописывается, следующий не начинается.
    """
    svc, db = plane(rows=2000, chunk=100, pause=0.3, name="jrn-long")
    assert _rows(db) == 2000
    assert wiring.start_document_sweeper(svc) is True
    assert _until(lambda: _rows(db) <= 1900, 5.0), "проход не начался за 5 с"

    elapsed = _bounded(lambda: wiring.unwire_document_sink(svc))
    at_close = _rows(db)

    assert 1.9 <= elapsed <= 2.3, elapsed
    assert svc.warnings.count(_STUCK) == 1, svc.warnings
    assert _until(lambda: not _alive("jrn-long"), 3.0), "поток уборки не вышел после закрытия хранилища"
    final = _rows(db)
    assert 0 <= at_close - final <= 100, (at_close, final)
    assert final > 0, "проход дошёл до конца: close не прервал его"


def test_unwire_during_a_short_pass_is_quiet_and_lets_it_finish(plane):
    """Проход 300 строк кусками по 100 с паузой 0,03 с (~0,1 с): снятие ждёт его конца, WARNING нет, строк 0."""
    svc, db = plane(rows=300, chunk=100, pause=0.03, name="jrn-short")
    assert wiring.start_document_sweeper(svc) is True
    assert _until(lambda: _rows(db) <= 200, 5.0), "проход не начался за 5 с"

    elapsed = _bounded(lambda: wiring.unwire_document_sink(svc))

    assert 0.03 <= elapsed <= 0.8, (
        elapsed
    )  # нижняя граница: проход шёл на входе, снятие его дождалось (замер 0,10–0,14 с)
    assert not any(_STUCK in line for line in svc.warnings), svc.warnings
    assert _rows(db) == 0
    assert _until(lambda: not _alive("jrn-short"), 2.0)
