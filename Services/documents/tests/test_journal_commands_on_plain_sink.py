"""Команды ``journal.*`` на процессе без журнала: сток — настоящий ``DocumentStore``.

Так работает приложение, пока журнал не включён конфигом. У ``DocumentStore`` есть старый
``purge_expired(now=None)`` без ``journal=``: наличия имени мало, чтобы считать сток журналом.
Дефект найден живой проверкой 2026-11-28: ``journal.purge`` отвечал ``journal_failed``
(``TypeError``) и оставлял в аудите «не удалось» вместо отказа ``unsupported``.
"""

from __future__ import annotations

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.managers.observability_wiring import DOCUMENT_SINK_ATTR
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Services.documents.wiring import make_document_sink


def test_purge_on_plain_document_store_is_unsupported(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("FW_CONTRACTS_STRICT", raising=False)
    store = make_document_sink({"db_path": str(tmp_path / "documents.db")})
    try:
        assert store.append({"kind": "audit", "ts": 1.0, "summary": "старая запись"}) is True
        svc = MockProcessServices(name="proc_plain")
        svc._log_debug = svc.log_debug
        svc.command_manager = CommandManager(manager_name="cmd_journal_plain_sink")
        BuiltinCommands(svc).register()
        setattr(svc, DOCUMENT_SINK_ATTR, store)

        reply = svc.command_manager.handle_command({"command": "journal.purge", "data": {"journal": "audit"}})

        assert (reply["status"], reply["reason"]) == ("error", "unsupported")
        assert len(store.query("audit")) == 1  # ничего не удалено
    finally:
        store.close()
