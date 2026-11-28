"""Приёмка задачи 1.3a (слепой RED): команды карты журнала и они же на настоящем ``Journal``.

``tasks/1.3a.md`` DESIGN п. 5, ``contract-v1.md`` «Команды и ``backend_ctl``». Настоящая
полная регистрация ``BuiltinCommands`` в настоящем ``CommandManager``; дублёр только процесс.
Сшивку ``config.reload`` с журналом этот сторож не судит (1.5b). Ниже сторожа — команды
``journal.*`` на настоящем ``Journal`` с хранилищем в памяти (отказы на фейковых стоках —
``process_module/tests/test_journal_admin_commands.py``). Ожидаемые значения — литералы.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import (
    OBSERVABILITY_TYPED_COMMANDS,
    BuiltinCommands,
)
from multiprocess_framework.modules.process_module.commands.command_contracts import (
    BUILTIN_COMMAND_CONTRACTS,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    DOCUMENT_SINK_ATTR,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Services.journal.interfaces import JOURNAL_COMMAND_MAP, JOURNAL_COMMAND_SCOPES
from Services.journal.wiring import make_journal_sink, reset_current_journal

# Команда -> область (литерал контракта).
EXPECTED_SCOPES = {
    "journal.read": "by_storage",
    "journal.journals": "process",
    "journal.flush": "process",
    "journal.purge": "storage",
    "journal.record": "process",
    "introspect.observability": "process",
    "config.reload": "process",
}
# Единственная команда карты без параметров: в охват проверки типов не входит.
WITHOUT_PARAMS = {"journal.journals"}


def test_every_mapped_command_registered_with_scope() -> None:
    """Команды карты зарегистрированы, имеют область и контракт; с параметрами — типизированы."""
    svc = MockProcessServices(name="proc_cov")
    svc._log_debug = svc.log_debug
    svc.command_manager = CommandManager(manager_name="cmd_journal_coverage")
    BuiltinCommands(svc).register()
    commands = set(JOURNAL_COMMAND_MAP.values())

    assert commands == set(EXPECTED_SCOPES)
    assert sorted(c for c in commands if svc.command_manager.get_command_info(c) is None) == []
    assert {c: JOURNAL_COMMAND_SCOPES.get(c) for c in commands} == EXPECTED_SCOPES
    assert sorted(c for c in commands if c not in BUILTIN_COMMAND_CONTRACTS) == []

    assert sorted(c for c in commands if not BUILTIN_COMMAND_CONTRACTS[c].model_fields) == ["journal.journals"]
    assert set(BUILTIN_COMMAND_CONTRACTS["journal.flush"].model_fields) == {"timeout"}
    assert set(BUILTIN_COMMAND_CONTRACTS["journal.purge"].model_fields) == {"journal"}
    assert set(BUILTIN_COMMAND_CONTRACTS["journal.record"].model_fields) == {"journal", "event", "summary"}

    assert sorted(commands - WITHOUT_PARAMS - set(OBSERVABILITY_TYPED_COMMANDS)) == []
    assert "journal.journals" not in OBSERVABILITY_TYPED_COMMANDS


# ---------------------------------------------------------------------------
# Команды на настоящем журнале
# ---------------------------------------------------------------------------

CALL_DEADLINE_SEC = 5.0


@pytest.fixture(autouse=True)
def _default_contract_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Строгий режим контрактов молча отбрасывает негодные аргументы — судим обычный."""
    monkeypatch.delenv("FW_CONTRACTS_STRICT", raising=False)


@contextmanager
def _real_journal(journals: dict) -> Iterator[tuple[Any, MockProcessServices]]:
    """Настоящий ``Journal`` (память) и процесс-дублёр, где он — сток команд."""
    journal = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": journals,
        }
    )
    try:
        journal.bind_process("proc_real")
        svc = MockProcessServices(name="svc-proc")
        svc._log_debug = svc.log_debug
        svc.command_manager = CommandManager(manager_name="cmd_journal_real")
        BuiltinCommands(svc).register()
        setattr(svc, DOCUMENT_SINK_ATTR, journal)
        yield journal, svc
    finally:
        journal.close()
        reset_current_journal()


def _call(svc: MockProcessServices, command: str, data: dict) -> dict:
    """``handle_command`` в daemon-потоке с дедлайном."""
    assert svc.command_manager.get_command_info(command) is not None, f"команда {command} не зарегистрирована"
    box: list[tuple[bool, Any]] = []

    def run() -> None:
        try:
            box.append((True, svc.command_manager.handle_command({"command": command, "data": dict(data)})))
        except BaseException as exc:  # noqa: BLE001 — переносим в поток теста
            box.append((False, exc))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(CALL_DEADLINE_SEC)
    assert not thread.is_alive(), f"{command} {data!r} не вернулась за {CALL_DEADLINE_SEC} с"
    ok, value = box[0]
    if not ok:
        raise value
    assert isinstance(value, dict), f"{command} {data!r} -> {value!r}"
    return value


def _records(journal: Any, name: str) -> list[dict]:
    page = journal.read({"journal": name})
    assert page["error"] is None, page
    return page["records"]


def test_real_journal_catalog_keeps_lists() -> None:
    """Списки паспорта и способностей настоящего каталога доезжают списками."""
    with _real_journal({"alpha": {"columns": ["subject", "level"], "events": ["start"]}}) as (_journal, svc):
        response = _call(svc, "journal.journals", {})

        assert response.get("status") == "ok", response
        assert response["process"] == "proc_real"
        assert response["journals"]["alpha"]["declared"] is True
        assert response["journals"]["alpha"]["passport"]["columns"] == ["subject", "level"]
        assert response["journals"]["alpha"]["passport"]["events"] == ["start"]
        assert isinstance(response["journals"]["alpha"]["capabilities"]["sort"], list), response


def test_real_journal_purge_leaves_neighbour() -> None:
    """Оба журнала сверх потолка: убран только названный, без имени не убран никто."""
    with _real_journal({"alpha": {"cap_rows": 1}, "beta": {"cap_rows": 1}}) as (journal, svc):
        for name in ("alpha", "beta"):
            for number in (1, 2, 3):
                assert journal.record(name, "tick", subject=f"{name}-{number}") == number

        refused = _call(svc, "journal.purge", {})

        assert refused.get("reason") == "bad_params", refused
        assert len(_records(journal, "alpha")) == 3
        assert len(_records(journal, "beta")) == 3

        done = _call(svc, "journal.purge", {"journal": "alpha"})

        assert done.get("status") == "ok", done
        assert done["removed"] == 2
        assert [r["subject"] for r in _records(journal, "alpha")] == ["alpha-3"]
        assert [r["subject"] for r in _records(journal, "beta")] == ["beta-1", "beta-2", "beta-3"]
        assert journal.purge_expired() == 2  # у соседа было что убирать


def test_real_journal_record_refuses_undeclared_and_protected() -> None:
    """Отказ не оставляет записи; объявленный журнал её получает."""
    with _real_journal({"alpha": {}, "vault": {"protected": True}}) as (journal, svc):
        assert journal.record("ghost", "seen") == 1  # увиден на записи, паспортом не объявлен

        for name, reason in (("nope", "undeclared"), ("ghost", "undeclared"), ("vault", "protected")):
            response = _call(svc, "journal.record", {"journal": name})
            assert response.get("reason") == reason, (name, response)

        assert _records(journal, "nope") == []
        assert [r["event"] for r in _records(journal, "ghost")] == ["seen"]
        assert _records(journal, "vault") == []

        done = _call(svc, "journal.record", {"journal": "alpha"})

        assert done.get("status") == "ok", done
        assert done["seq"] == 1
        assert len(_records(journal, "alpha")) == 1


def test_real_journal_record_origin_and_not_written() -> None:
    """В записи ``origin`` = ``backend_ctl``; выключенный журнал — ``not_written``."""
    with _real_journal({"alpha": {}, "off": {"enabled": False}}) as (journal, svc):
        done = _call(svc, "journal.record", {"journal": "alpha", "origin": "operator", "author": "mallory"})

        assert done.get("status") == "ok", done
        [record] = _records(journal, "alpha")
        assert record["origin"] == "backend_ctl"
        assert record["author"] == ""
        assert record["event"] == "diag"
        assert record["summary"] == ""

        refused = _call(svc, "journal.record", {"journal": "off"})

        assert refused.get("status") == "error", refused
        assert refused.get("reason") == "not_written", refused
        assert _records(journal, "off") == []
