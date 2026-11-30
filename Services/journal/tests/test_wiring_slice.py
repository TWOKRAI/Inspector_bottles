"""Срез через настоящий шов фреймворка (задача 1.1, слепой RED).

Настоящие ``wire_document_sink``, ``ObservabilityAudit``, ``sweep_process_documents``,
``unwire_document_sink``, ``document_plane_report``; дублёр только процесс (плоский
конфиг и список предупреждений). ``bind_process`` зовёт тест: шов фреймворка — задача 1.3.
"""

from __future__ import annotations

import time

from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    document_plane_report,
    sweep_process_documents,
    unwire_document_sink,
    wire_document_sink,
)
from Services.journal import current_journal, journal_of
from Services.journal.wiring import reset_current_journal

JOURNAL_FACTORY = "Services.journal.wiring:make_journal_sink"
MEMORY_FACTORY = "Services.journal.memory_storage:make"
BROKEN_FACTORY = "Services.journal.tests.test_wiring_slice:make_broken_storage"


class BrokenStorage:
    """Хранилище, у которого запись всегда бросает."""

    def write_batch(self, records: list[dict]) -> int:
        raise OSError("диск отказал")

    def read(self, q: dict) -> dict:
        return {"v": 1, "records": [], "next": "", "has_more": False, "lost": False, "dropped": 0, "error": None}

    def capabilities(self) -> dict:
        return {}

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return 0

    def policy(self) -> dict:
        return {}

    def set_policy(self, policy: dict, /) -> None:
        return None

    def close(self) -> None:
        return None


def make_broken_storage(config: dict) -> BrokenStorage:
    return BrokenStorage()


class FlatSvc:
    """Минимальный дублёр процесса: плоский конфиг, имя, список предупреждений."""

    def __init__(self, name: str, documents: dict) -> None:
        self.name = name
        self._data = {"observability_app": {"documents": documents}}
        self.warnings: list[str] = []

    def get_config(self, key, default=None):
        node = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_info(self, message, **kwargs) -> None:
        return None

    def _log_warning(self, message, **kwargs) -> None:
        self.warnings.append(str(message))


def _svc(name: str, storage_factory: str, journals: dict) -> FlatSvc:
    config = {
        "default_storage": "mem",
        "storages": {"mem": {"factory": storage_factory, "config": {}}},
        "journals": journals,
    }
    return FlatSvc(name, {"factory": JOURNAL_FACTORY, "config": config})


def test_audit_through_real_seam():
    svc = _svc("proc_slice", MEMORY_FACTORY, {"audit": {"delivery": "sync", "retention_sec": 31536000}})
    sink = wire_document_sink(svc)
    assert sink is not None, f"шов не поднял сток; предупреждения: {svc.warnings}"
    try:
        sink.bind_process(svc.name)
        assert journal_of(svc) is sink
        assert current_journal() is sink

        audit = process_observability_layers(svc).audit
        entry = audit.record("set", origin="command:config.reload", key="log_level", value="DEBUG")
        assert "document_failed" not in entry, entry

        page = sink.read({"journal": "audit"})
        assert page["error"] is None
        assert len(page["records"]) == 1
        record = page["records"][0]
        assert record["journal"] == "audit"
        assert record["summary"] == "set log_level"
        assert record["origin"] == ""
        assert record["process"] == "proc_slice"
        assert record["source"] == "proc_slice"
        assert record["seq"] == 1
        assert record["ts"] == entry["ts"]
        # свой seq аудита и прочие его поля — в data; kind не хранится
        assert record["data"] == {
            "action": "set",
            "key": "log_level",
            "value": "DEBUG",
            "ok": True,
            "seq": 1,
            "mechanism": "command:config.reload",
        }

        assert sweep_process_documents(svc) == 0  # 0, а не None

        # такт фреймворка зовёт purge_expired() без аргументов и доходит до журнала
        assert sink.append({"kind": "audit", "ts": 1.0, "summary": "expired"}) is True
        assert sweep_process_documents(svc, now=time.monotonic() + 7200.0) == 1

        unwire_document_sink(svc)
        assert sink.record("audit", "x") == 0
        assert sink.append({"kind": "audit"}) is False
        assert sink.stats()["journals"]["audit"]["rejected_closed"] == 2
        after = sink.read({"journal": "audit"})
        assert after["error"] is None
        assert [r["summary"] for r in after["records"]] == ["set log_level"]
    finally:
        unwire_document_sink(svc)
        reset_current_journal()


def test_plane_report_dropped_is_int():
    svc = _svc("proc_broken", BROKEN_FACTORY, {"verdict": {"delivery": "sync"}})
    sink = wire_document_sink(svc)
    assert sink is not None, f"шов не поднял сток; предупреждения: {svc.warnings}"
    try:
        before = document_plane_report(svc)["documents"]
        assert before["declared"] is True
        assert before["dropped"] == 0 and type(before["dropped"]) is int

        assert sink.append({"kind": "verdict", "summary": "брак"}) is False  # и без исключения

        dropped = document_plane_report(svc)["documents"]["dropped"]
        assert type(dropped) is int
        assert dropped == 1
        assert sink.stats()["journals"]["verdict"]["lost_sink"] == 1
    finally:
        unwire_document_sink(svc)
