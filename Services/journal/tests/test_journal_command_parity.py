"""Приёмка задачи 1.3 (слепой RED): один запрос в процессе и командой даёт одну страницу.

design.md Д5, ``contract-v1.md`` «Команда ``journal.read`` и шов». Настоящий ``Journal``
с хранилищем в памяти, настоящая команда фреймворка; дублёр только процесс. Прямое
чтение проверяется литералами ДО команды: так тест не пройдёт на двух пустых страницах.
"""

from __future__ import annotations

from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.managers.observability_wiring import DOCUMENT_SINK_ATTR
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Services.journal.wiring import make_journal_sink, reset_current_journal

PAGE_KEYS = ("v", "records", "next", "has_more", "lost", "dropped", "error")


def _data(number: int) -> dict:
    """``data`` глубже четырёх уровней: прежний предел глубины ответа её бы исказил."""
    return {"a": {"b": {"c": {"d": [{"e": number}]}}}}


def test_same_page_in_process_and_by_command() -> None:
    journal = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": {"verdict": {}},
        }
    )
    try:
        journal.bind_process("proc_a")
        for number in (1, 2, 3):
            assert journal.record("verdict", "verdict", subject=f"item-{number}", data=_data(number)) == number

        first_query = {"journal": "verdict", "limit": 2}
        first = journal.read(dict(first_query))
        assert first["error"] is None
        assert [r["subject"] for r in first["records"]] == ["item-1", "item-2"]
        assert first["records"][0]["data"] == {"a": {"b": {"c": {"d": [{"e": 1}]}}}}
        assert first["has_more"] is True

        second_query = {"journal": "verdict", "after": first["next"]}
        second = journal.read(dict(second_query))
        assert [r["subject"] for r in second["records"]] == ["item-3"]

        bad_query = {"journal": "verdict", "bogus": 1}
        bad = journal.read(dict(bad_query))
        assert bad["error"]["code"] == "bad_query"

        svc = MockProcessServices(name="proc_a")
        svc._log_debug = svc.log_debug
        register = getattr(BuiltinCommands(svc), "_register_journal_commands", None)
        assert callable(register), (
            "нет BuiltinCommands._register_journal_commands: команда journal.read не зарегистрирована"
        )
        register()
        assert "journal.read" in svc.command_manager.commands, "команда journal.read не зарегистрирована"
        setattr(svc, DOCUMENT_SINK_ATTR, journal)
        handler = svc.command_manager.commands["journal.read"]

        for query, direct in ((first_query, first), (second_query, second), (bad_query, bad)):
            # correlation_id зеркалит в data транспорт request-response; журнал его не видит.
            response = handler({**query, "correlation_id": "c-1"})
            assert response.get("status") == "ok", response
            assert {k: response.get(k, "<нет ключа>") for k in PAGE_KEYS} == {k: direct[k] for k in PAGE_KEYS}, query
    finally:
        journal.close()
        reset_current_journal()
