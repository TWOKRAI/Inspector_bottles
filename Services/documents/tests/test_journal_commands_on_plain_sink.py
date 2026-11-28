"""Команды ``journal.*`` на процессе без журнала: сток — настоящий ``DocumentStore``.

Так работает приложение, пока журнал не включён конфигом. ``DocumentStore`` — хранилище, а не журнал:
у него есть ``read`` порта и старый ``purge_expired(now=None)`` без ``journal=``, поэтому наличия одного
имени метода мало. Дефекты найдены 2026-11-28: ``journal.purge`` отвечал ``journal_failed`` (``TypeError``,
живой стенд), ``journal.read`` отдавал строки файла мимо журнала (ревью). Признак журнала — ``journals``.
"""

from __future__ import annotations

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.managers.observability_wiring import DOCUMENT_SINK_ATTR
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Services.documents.wiring import make_document_sink


@pytest.mark.parametrize(
    ("command", "data", "reason"),
    [
        ("journal.read", {"journal": "audit"}, "journal_not_wired"),
        ("journal.journals", {}, "unsupported"),
        ("journal.flush", {}, "unsupported"),
        ("journal.purge", {"journal": "audit"}, "unsupported"),
        ("journal.record", {"journal": "audit"}, "unsupported"),
    ],
)
def test_plain_document_store_is_not_a_journal(tmp_path, monkeypatch, command, data, reason) -> None:
    monkeypatch.delenv("FW_CONTRACTS_STRICT", raising=False)
    # Срок задан: позови команда старый ``purge_expired``, строка с ``ts=1.0`` удалилась бы.
    store = make_document_sink({"db_path": str(tmp_path / "documents.db"), "retention_sec": {"audit": 1.0}})
    try:
        assert store.append({"kind": "audit", "ts": 1.0, "summary": "старая запись"}) is True
        svc = MockProcessServices(name="proc_plain")
        svc._log_debug = svc.log_debug
        svc.command_manager = CommandManager(manager_name="cmd_journal_plain_sink")
        BuiltinCommands(svc).register()
        setattr(svc, DOCUMENT_SINK_ATTR, store)

        reply = svc.command_manager.handle_command({"command": command, "data": dict(data)})

        assert (reply["status"], reply["reason"]) == ("error", reason)
        assert "records" not in reply
        assert len(store.query("audit")) == 1  # ничего не удалено и не дописано
    finally:
        store.close()
