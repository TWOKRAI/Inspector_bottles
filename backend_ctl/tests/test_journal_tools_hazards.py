# -*- coding: utf-8 -*-
"""Задача 1.3b: авторские тесты опасных краёв (поверх слепой приёмки ``test_journal_tools.py``).

Фейк провода — из приёмки (настоящий ``BackendDriver``). Последний тест ставит за провод
настоящие ``BuiltinCommands`` и настоящий ``Journal``: формы ответов не написаны руками.
"""

from __future__ import annotations

import math
import threading
from typing import Any

import pytest

from backend_ctl.dispatch import dispatch_tool
from backend_ctl.driver import BackendDriver
from backend_ctl.journal_ops import overview_hints
from backend_ctl.mcp_driver_session import DriverSession
from backend_ctl.tests.test_journal_tools import _call, _documents, _fake, _observability, _ok
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    DOCUMENT_SINK_ATTR,
    document_plane_report,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Services.journal.wiring import make_journal_sink, reset_current_journal

_SECRET = "SECRETVALUE"


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("journal_admin", {"op": "flush", "flush_timeout": _SECRET}),
        ("journal_admin", {"op": "flush", "flush_timeout": True}),
        ("journal_admin", {"op": "flush", "flush_timeout": math.inf}),
        ("journal_admin", {"op": "flush", "flush_timeout": math.nan}),
        ("journal_admin", {"op": "flush", "flush_timeout": 10**400}),
        ("journal_admin", {"op": "flush", "timeout": _SECRET}),
        ("journal", {"op": "journals", "process": {_SECRET: 1}}),
        ("journal", {"op": "journals", "process": [_SECRET, 7]}),
        ("journal", {"op": "journals", "process": ""}),
        ("journal", {"op": "read", "process": f"{_SECRET}*"}),
        ("journal", {"op": "read", "process": f"{_SECRET}?"}),
        ("journal", {"op": "read", "process": f"{_SECRET}["}),
        ("journal", {"op": [_SECRET]}),
        ("journal_admin", {"op": "purge", "journal": [_SECRET]}),
    ],
)
def test_bad_argument_is_refused_before_ipc(monkeypatch: pytest.MonkeyPatch, tool: str, args: dict) -> None:
    drv, wire = _fake(monkeypatch, ["alpha"], lambda t, c, d: _ok(t))

    res = _call(drv, tool, args)

    assert set(res) == {"success", "error"} and res["success"] is False, res
    assert _SECRET not in res["error"]
    assert wire.sent == [] and wire.catalog_calls == 0


def test_short_timeout_does_not_shrink_the_expected_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """``timeout`` вызова в ``capabilities()`` не уходит: иначе молчащие выпали бы из ожидаемых."""
    drv, _wire = _fake(monkeypatch, ["alpha"], lambda t, c, d: _ok(t, written=0, lost=0, pending=0))
    original = drv.capabilities
    seen: list[tuple[tuple, dict]] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append((args, kwargs))
        return original()

    monkeypatch.setattr(drv, "capabilities", spy)

    assert _call(drv, "journal_admin", {"op": "flush", "timeout": 0.01})["success"] is True
    assert seen == [((), {})]


def test_name_outside_capabilities_is_not_sent_even_if_live(monkeypatch: pytest.MonkeyPatch) -> None:
    drv, wire = _fake(monkeypatch, ["alpha"], lambda t, c, d: _ok(t, journals={}), topology=["alpha", "stray"])

    res = _call(drv, "journal", {"op": "journals", "process": ["stray", "alpha", "alpha", "*"]})

    assert list(res["by_process"]) == ["stray", "alpha", "*"]
    assert res["missing"] == ["stray", "*"]
    assert res["by_process"]["stray"] == {"success": False, "error": "not_in_topology"}
    assert wire.targets() == ["alpha"]


def test_purge_walks_past_name_outside_topology(monkeypatch: pytest.MonkeyPatch) -> None:
    drv, wire = _fake(
        monkeypatch,
        ["ghost", "alpha"],
        lambda t, c, d: _ok(t, journal="ops", removed=2),
        topology=["alpha"],
    )

    res = _call(drv, "journal_admin", {"op": "purge", "journal": "ops"})

    assert (res["success"], res["missing"], list(res["by_process"])) == (True, [], ["ghost", "alpha"])
    assert wire.targets() == ["alpha"]

    # Пригодного ответа нет ни у кого: все спрошенные в ``missing``.
    res = _call(drv, "journal_admin", {"op": "purge", "journal": "ops", "process": "ghost"})
    assert (res["success"], res["missing"]) == (False, ["ghost"])


def test_stats_without_journal_is_compacted_and_names_survive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Поправка 32: ответ пришёл, но ``documents.journal`` нет — в ``missing`` и всё равно сжат."""
    names = ["p0", "p1", "p2", "p3", "p4", "p5", "p6", "p7"]
    drv, _wire = _fake(monkeypatch, names, lambda t, c, d: _observability(t, _documents(None)))

    res = dispatch_tool(DriverSession(driver_factory=lambda: drv, log=lambda _m: None), "journal", {"op": "stats"})

    assert "_truncated" not in res, res.get("_bytes")
    assert list(res["by_process"]) == ["p0", "p1", "p2", "p3", "p4", "p5", "p6", "p7"]
    assert res["missing"] == ["p0", "p1", "p2", "p3", "p4", "p5", "p6", "p7"]
    assert res["success"] is False
    assert res["by_process"]["p0"] == {"success": True, "process": "p0", "documents": {"declared": True}}


def test_stats_with_empty_journal_section_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Поправка 32: ``documents.journal == {}`` (сбой ``Journal.stats()``) равно отсутствию ключа."""
    drv, _wire = _fake(monkeypatch, ["alpha"], lambda t, c, d: _observability(t, _documents({})))

    res = _call(drv, "journal", {"op": "stats"})

    assert (res["success"], res["missing"]) == (False, ["alpha"])


# ---------------------------------------------------------------------------
# Поправка 33: настоящий драйвер, подменён только ``request`` (провод)
# ---------------------------------------------------------------------------

_ALL = ["ProcessManager", "camera_0", "processor", "storage_db"]
_NO_TOPOLOGY = {"success": False, "error": "топология не получена", "by_process": {}, "missing": []}
_ADMIN_AND_READ_FAN_OUT = [
    ("journal", {"op": "journals"}),
    ("journal", {"op": "stats"}),
    ("journal_admin", {"op": "flush"}),
    ("journal_admin", {"op": "record", "journal": "ops", "process": "all"}),
    ("journal_admin", {"op": "purge", "journal": "ops"}),
]


def _wired_driver(
    monkeypatch: pytest.MonkeyPatch, *, pm_card: str = "ok", topology_timeouts: int = 0
) -> tuple[BackendDriver, list[tuple[str, str]]]:
    """``pm_card``: ``ok`` | ``timeout`` | ``no_processes``; первые ``topology_timeouts`` запросов дерева молчат."""
    drv = BackendDriver()
    sent: list[tuple[str, str]] = []
    left = [topology_timeouts]
    lock = threading.Lock()
    timeout_reply = {"success": False, "error": "timeout", "request_id": "r-1"}

    def request(message: dict, timeout: float | None = None) -> dict:
        command, target = message["command"], message["targets"][0]
        if command == "state.get_subtree":
            with lock:
                silent, left[0] = left[0] > 0, left[0] - 1
            if silent:
                return dict(timeout_reply)
            return {"success": True, "result": {"subtree": {name: {} for name in _ALL}}}
        if command == "introspect.capabilities":
            card = {"success": True, "process": target, "commands": [], "router_handlers": [], "registers": {}}
            if target == "ProcessManager":
                if pm_card == "timeout":
                    return dict(timeout_reply)
                if pm_card == "ok":
                    card["processes"] = {name: {"class": "x.Y"} for name in _ALL[1:]}
                    card["channels"] = []
            return {"success": True, "result": card}
        sent.append((target, command))
        return {
            "success": True,
            "result": _ok(target, journals={}, journal="ops", removed=1, seq=1, records=[])["result"],
        }

    monkeypatch.setattr(drv, "request", request)
    return drv, sent


@pytest.mark.parametrize("pm_card", ["timeout", "no_processes"])
@pytest.mark.parametrize(("tool", "args"), _ADMIN_AND_READ_FAN_OUT)
def test_without_process_list_nothing_is_sent(
    monkeypatch: pytest.MonkeyPatch, tool: str, args: dict, pm_card: str
) -> None:
    drv, sent = _wired_driver(monkeypatch, pm_card=pm_card)

    assert _call(drv, tool, args) == _NO_TOPOLOGY
    assert sent == []

    # ``read`` списка процессов не спрашивает.
    page = _call(drv, "journal", {"op": "read", "process": "camera_0"})
    assert (page["status"], sent) == ("ok", [("camera_0", "journal.read")])


def test_with_process_list_the_wired_driver_reaches_everyone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Контроль к двум соседним тестам: тот же провод без поломок даёт полный свод."""
    drv, sent = _wired_driver(monkeypatch)

    res = _call(drv, "journal_admin", {"op": "flush"})

    assert (res["success"], res["missing"], list(res["by_process"])) == (True, [], _ALL)
    assert sorted(target for target, _ in sent) == _ALL


def test_failed_topology_request_is_not_called_not_in_topology(monkeypatch: pytest.MonkeyPatch) -> None:
    drv, sent = _wired_driver(monkeypatch, topology_timeouts=1)

    res = _call(drv, "journal_admin", {"op": "flush"})

    assert (res["success"], res["missing"]) == (False, _ALL)
    assert [entry["error"] for entry in res["by_process"].values()] == ["topology_unavailable"] * 4
    assert sent == []


def test_purge_walks_past_failed_topology_request(monkeypatch: pytest.MonkeyPatch) -> None:
    drv, sent = _wired_driver(monkeypatch, topology_timeouts=1)

    res = _call(drv, "journal_admin", {"op": "purge", "journal": "ops"})

    assert (res["success"], res["missing"], list(res["by_process"])) == (True, [], ["ProcessManager", "camera_0"])
    assert res["by_process"]["ProcessManager"] == {"success": False, "error": "topology_unavailable"}
    assert sent == [("camera_0", "journal.purge")]


@pytest.mark.parametrize(("tool", "args"), _ADMIN_AND_READ_FAN_OUT)
def test_empty_process_list_argument_costs_no_backend_call(
    monkeypatch: pytest.MonkeyPatch, tool: str, args: dict
) -> None:
    drv, wire = _fake(monkeypatch, ["alpha"], lambda t, c, d: _ok(t))

    res = _call(drv, tool, {**args, "process": []})

    assert res == {"success": False, "error": "список процессов пуст", "by_process": {}, "missing": []}
    assert wire.sent == [] and wire.catalog_calls == 0


def test_real_commands_and_journal_behind_the_wire(monkeypatch: pytest.MonkeyPatch) -> None:
    """Настоящие хендлеры ``journal.*`` и настоящий ``Journal``: ключи ответов те, что читает MCP."""
    journal = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": {"ops": {"cap_rows": 1}},
        }
    )
    try:
        journal.bind_process("alpha")
        svc = MockProcessServices(name="alpha")
        svc._log_debug = svc.log_debug
        svc.command_manager = CommandManager(manager_name="cmd_journal_mcp")
        BuiltinCommands(svc).register()
        setattr(svc, DOCUMENT_SINK_ATTR, journal)

        def reply(target: str, command: str, data: dict) -> dict:
            if command == "introspect.observability":
                report = document_plane_report(svc)
                return {"success": True, "result": {"success": True, "process": target, "counters": {}, **report}}
            box: list[dict] = []
            thread = threading.Thread(
                target=lambda: box.append(svc.command_manager.handle_command({"command": command, "data": data})),
                daemon=True,
            )
            thread.start()
            thread.join(5.0)
            assert box, f"{command} не вернулась"
            return {"success": box[0].get("status") == "ok", "result": box[0]}

        drv, _wire = _fake(monkeypatch, ["alpha"], reply)

        catalog = _call(drv, "journal", {"op": "journals"})
        assert catalog["success"] is True, catalog
        assert "ops" in catalog["by_process"]["alpha"]["journals"]

        for _ in range(3):
            written = _call(drv, "journal_admin", {"op": "record", "journal": "ops", "process": "alpha"})
            assert written["success"] is True, written

        assert _call(drv, "journal_admin", {"op": "flush", "flush_timeout": 1.0})["success"] is True

        page = _call(drv, "journal", {"op": "read", "process": "alpha", "journal": "ops"})
        assert (page["status"], len(page["records"])) == ("ok", 3), page

        purged = _call(drv, "journal_admin", {"op": "purge", "journal": "ops"})
        assert (purged["success"], purged["by_process"]["alpha"]["removed"]) == (True, 2), purged

        stats = _call(drv, "journal", {"op": "stats"})
        assert stats["success"] is True, stats
        assert stats["by_process"]["alpha"]["documents"]["journal"]["journals"]["ops"]["accepted"] == 3

        # Имена счётчиков подсказок — настоящие ключи ``Journal.stats()``.
        real = journal.stats()
        assert "verifier_failed" in real
        assert {"lost_sink", "dropped_queue"} <= set(real["journals"]["ops"])
        real["journals"]["ops"]["lost_sink"] = 2
        monkeypatch.setattr(journal, "stats", lambda: real)
        hints = overview_hints("alpha", {"success": True, "result": document_plane_report(svc)})
        assert hints == [{"kind": "journal_loss", "process": "alpha", "detail": "lost_sink[ops]=2"}]
    finally:
        journal.close()
        reset_current_journal()
