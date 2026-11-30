# -*- coding: utf-8 -*-
"""Задача 1.3b: приёмка MCP-инструментов ``journal`` / ``journal_admin`` и подсказок обзора.

Слепой тестер, ДО реализации. Источник: ``plans/2026-11-27_journal-unified-service/tasks/1.3b.md``
и ``contract-v1.md`` («MCP backend_ctl», дополнения поправок 18, 26, 29).

Фейк — настоящий ``BackendDriver``: подменены только ``request`` (провод), ``_discover_processes``
и ``capabilities``. ``send_command_many`` настоящий, поэтому timeout и отказ команды попадают в
``not_ok``, а не в ``failed``, как на живой системе. Проверяется наблюдаемое: ответ инструмента,
отправленные команды с их ``data``, ``anomalies`` обзора.
"""

from __future__ import annotations

import copy
import importlib.util
from collections.abc import Callable
from typing import Any

import pytest

from backend_ctl.dispatch import dispatch_tool
from backend_ctl.driver import BackendDriver
from backend_ctl.mcp_driver_session import DriverSession
from backend_ctl.mcp_tools import TOOL_SAFETY, build_registry, call_tool, is_tool_allowed
from backend_ctl.protocol import Capabilities, ProcessCapabilities
from backend_ctl.tests.test_overview import _healthy_responses

Reply = Callable[[str, str, dict], dict]


# ---------------------------------------------------------------------------
# Фейк
# ---------------------------------------------------------------------------


class _Wire:
    """Что ушло на провод: ``(процесс, команда, data, timeout)`` и обращения к каталогу."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict, float | None]] = []
        self.catalog_calls = 0

    def targets(self) -> list[str]:
        return sorted(item[0] for item in self.sent)

    def clear(self) -> None:
        self.sent.clear()
        self.catalog_calls = 0


def _fake(
    monkeypatch: pytest.MonkeyPatch,
    procs: list[str],
    reply: Reply,
    *,
    topology: list[str] | None = None,
    default_timeout: float = 5.0,
) -> tuple[BackendDriver, _Wire]:
    """``procs`` — имена из ``capabilities``; ``topology`` — живые (по умолчанию те же)."""
    drv = BackendDriver(default_timeout=default_timeout)
    wire = _Wire()
    live = list(procs if topology is None else topology)

    def request(message: dict, timeout: float | None = None) -> dict:
        command = message["command"]
        target = message["targets"][0]
        if command == "state.get_subtree":
            return {"success": True, "result": {"subtree": {name: {} for name in live}}}
        data = copy.deepcopy(message["data"])
        wire.sent.append((target, command, data, timeout))
        return reply(target, command, data)

    def discover(*, timeout: float | None = None) -> list[str]:
        wire.catalog_calls += 1
        return sorted(live)

    def capabilities(*args: Any, **kwargs: Any) -> Capabilities:
        wire.catalog_calls += 1
        cards = {
            name: ProcessCapabilities(ok=True, process=name, commands=[], router_handlers=[], registers={})
            for name in procs
        }
        return Capabilities(ok=True, processes=cards, topology={name: {} for name in live}, channels=[])

    monkeypatch.setattr(drv, "request", request)
    monkeypatch.setattr(drv, "_discover_processes", discover)
    monkeypatch.setattr(drv, "capabilities", capabilities)
    return drv, wire


def _call(drv: BackendDriver, tool: str, args: dict) -> Any:
    assert tool in build_registry(), f"инструмент {tool!r} не зарегистрирован"
    return call_tool(drv, tool, args)


def _ok(process: str, **fields: Any) -> dict:
    leaf = {"status": "ok", "process": process, "boot": f"boot-{process}", "config_rev": "rev1", **fields}
    return {"success": True, "result": leaf}


def _refused(process: str, reason: str) -> dict:
    leaf = {"status": "error", "reason": reason, "process": process, "boot": "", "config_rev": ""}
    return {"success": False, "result": leaf}


def _no_handler(command: str) -> dict:
    return {"success": False, "result": {"status": "error", "reason": f"No handler for key '{command}'"}}


def _timeout() -> dict:
    return {"success": False, "error": "timeout", "request_id": "r-1"}


def _journal_stats(**counters: Any) -> dict:
    """Лист ``documents.journal`` формы ``Journal.stats()``; ``counters`` — правки журнала ``audit``."""
    audit = {
        "delivery": "sync",
        "accepted": 5,
        "written": 5,
        "dropped_queue": 0,
        "lost_sink": 0,
        "retried": 0,
        "queue_depth": 0,
        "disabled": 0,
        "rejected_closed": 0,
        **counters,
    }
    return {
        "process": "p",
        "boot": "b1",
        "journals": {"audit": audit},
        "storages": {"mem": {"path": "", "policy_rev": None, "shared": False}},
        "unknown_journal_writes": 0,
        "bad_records": 0,
        "verifier_failed": 0,
        "last_sweep_ts": 0.0,
        "config_rev": "rev1",
    }


def _observability(process: str, documents: dict | None) -> dict:
    """Ответ ``introspect.observability`` в конверте, с посторонними секциями."""
    leaf = copy.deepcopy(_healthy_responses()["introspect.observability"])
    leaf["process"] = process
    leaf["provenance"] = {f"key_{i}": "L1:system.yaml" for i in range(60)}
    leaf["audit"] = [{"action": "config.reload", "origin": "x" * 80} for _ in range(10)]
    if documents is not None:
        leaf["documents"] = documents
    return {"success": True, "result": leaf}


def _documents(journal: dict | None, *, dropped: int = 0) -> dict:
    documents: dict[str, Any] = {"declared": True, "without_sink": 0, "dropped": dropped}
    if journal is not None:
        documents["journal"] = journal
    return documents


# ---------------------------------------------------------------------------
# 1. Свод по процессам
# ---------------------------------------------------------------------------

_FIVE = ["alpha", "beta", "gamma", "delta", "ghost"]
_FOUR_LIVE = ["alpha", "beta", "gamma", "delta"]


def _journal_command_reply(ok_fields: dict) -> Reply:
    def reply(target: str, command: str, data: dict) -> dict:
        if target == "beta":
            return _timeout()
        if target == "gamma":
            return _no_handler(command)
        if target == "delta":
            return _refused(target, "journal_not_wired")
        return _ok(target, **ok_fields)

    return reply


def _stats_reply(target: str, command: str, data: dict) -> dict:
    if target == "beta":
        return _timeout()
    if target == "gamma":
        return _observability(target, _documents(None))  # нет documents.journal
    if target == "delta":
        return _observability(target, _documents({"error": "RuntimeError('boom')"}))
    return _observability(target, _documents(_journal_stats()))


_CATALOG_SMALL = {"journals": {"audit": {"declared": True}}}


@pytest.mark.parametrize(
    ("tool", "args", "command", "data", "reply"),
    [
        ("journal", {"op": "journals"}, "journal.journals", {}, _journal_command_reply(_CATALOG_SMALL)),
        ("journal", {"op": "stats"}, "introspect.observability", {}, _stats_reply),
        (
            "journal_admin",
            {"op": "flush"},
            "journal.flush",
            {},
            _journal_command_reply({"written": 3, "lost": 0, "pending": 0}),
        ),
        (
            "journal_admin",
            {"op": "record", "journal": "ops", "process": "all"},
            "journal.record",
            {"journal": "ops"},
            _journal_command_reply({"journal": "ops", "seq": 7}),
        ),
    ],
    ids=["journals", "stats", "flush", "record"],
)
def test_process_scope_fans_out_with_missing(
    monkeypatch: pytest.MonkeyPatch, tool: str, args: dict, command: str, data: dict, reply: Reply
) -> None:
    drv, wire = _fake(monkeypatch, _FIVE, reply, topology=_FOUR_LIVE)

    res = _call(drv, tool, args)

    assert set(res) == {"success", "by_process", "missing"}, res  # суммы нет
    assert res["success"] is False
    assert sorted(res["by_process"]) == ["alpha", "beta", "delta", "gamma", "ghost"]
    assert sorted(res["missing"]) == ["beta", "delta", "gamma", "ghost"]
    assert res["by_process"]["ghost"] == {"success": False, "error": "not_in_topology"}
    assert res["by_process"]["beta"]["error"] == "timeout"
    assert wire.targets() == ["alpha", "beta", "delta", "gamma"]
    assert [item[1] for item in wire.sent] == [command] * 4
    assert [item[2] for item in wire.sent] == [data] * 4

    # Все ожидаемые ответили успехом → missing пуст, success True; ``process`` сужает ожидаемых.
    wire.clear()
    res = _call(drv, tool, {**args, "process": ["alpha"]})
    assert res["success"] is True, res
    assert res["missing"] == []
    assert list(res["by_process"]) == ["alpha"]
    assert wire.targets() == ["alpha"]


# ---------------------------------------------------------------------------
# 2. Пустой список ожидаемых
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("journal", {"op": "journals"}),
        ("journal", {"op": "stats"}),
        ("journal_admin", {"op": "flush"}),
        ("journal_admin", {"op": "record", "journal": "ops", "process": "all"}),
    ],
    ids=["journals", "stats", "flush", "record"],
)
def test_empty_process_set_is_refusal(monkeypatch: pytest.MonkeyPatch, tool: str, args: dict) -> None:
    def reply(target: str, command: str, data: dict) -> dict:
        if command == "introspect.observability":
            return _observability(target, _documents(_journal_stats()))
        return _ok(target, journals={})

    drv, wire = _fake(monkeypatch, [], reply)

    res = _call(drv, tool, args)

    assert res == {"success": False, "error": "список процессов пуст", "by_process": {}, "missing": []}
    assert wire.sent == []

    # Положительный контроль: тот же фейк с непустым списком вызов получает.
    drv, wire = _fake(monkeypatch, ["alpha"], reply)
    assert _call(drv, tool, args)["success"] is True
    assert wire.targets() == ["alpha"]


# ---------------------------------------------------------------------------
# 3. Область storage
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("skip", ["timeout", "journal_not_wired", "unsupported", "no_handler"])
def test_storage_scope_asks_one(monkeypatch: pytest.MonkeyPatch, skip: str) -> None:
    # Порядок ожидаемых намеренно не алфавитный: уборка идёт по нему, а не по сортировке.
    procs = ["zeta", "mid", "alpha"]
    first: dict[str, Callable[[str, str], dict]] = {
        "timeout": lambda target, command: _timeout(),
        "journal_not_wired": lambda target, command: _refused(target, "journal_not_wired"),
        "unsupported": lambda target, command: _refused(target, "unsupported"),
        "no_handler": lambda target, command: _no_handler(command),
    }

    def reply(target: str, command: str, data: dict) -> dict:
        if target == "zeta":
            return first[skip](target, command)
        return _ok(target, journal=data.get("journal"), removed=4)

    drv, wire = _fake(monkeypatch, procs, reply)

    res = _call(drv, "journal_admin", {"op": "purge", "journal": "ops"})

    assert [(t, c, d) for t, c, d, _ in wire.sent] == [
        ("zeta", "journal.purge", {"journal": "ops"}),
        ("mid", "journal.purge", {"journal": "ops"}),
    ]
    assert set(res) == {"success", "by_process", "missing"}, res
    assert sorted(res["by_process"]) == ["mid", "zeta"]  # только спрошенные
    assert res["by_process"]["mid"]["removed"] == 4
    assert "alpha" not in res["missing"]
    assert "mid" not in res["missing"]

    # Первый ответ вне списка пропуска (journal_failed, ok) останавливает обход.
    for stop in (_refused("zeta", "journal_failed"), _ok("zeta", journal="ops", removed=0)):
        drv, wire = _fake(monkeypatch, procs, lambda target, command, data, stop=stop: stop)
        res = _call(drv, "journal_admin", {"op": "purge", "journal": "ops"})
        assert wire.targets() == ["zeta"]
        assert list(res["by_process"]) == ["zeta"]


# ---------------------------------------------------------------------------
# 4. Граница класса
# ---------------------------------------------------------------------------


def test_class_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = build_registry()
    assert {"journal", "journal_admin"} <= set(registry), "инструменты журнала не зарегистрированы"
    assert TOOL_SAFETY["journal"] == "read"
    assert TOOL_SAFETY["journal_admin"] == "write"
    assert [is_tool_allowed("journal_admin", m) for m in ("full", "read-only", "no-destructive")] == [
        True,
        False,
        False,
    ]
    assert [is_tool_allowed("journal", m) for m in ("full", "read-only", "no-destructive")] == [True, True, True]

    read_schema = registry["journal"].input_schema
    admin_schema = registry["journal_admin"].input_schema
    assert set(read_schema["properties"]) == {
        "op",
        "process",
        "journal",
        "where",
        "since",
        "until",
        "text",
        "after",
        "order",
        "limit",
        "timeout",
        "full",
    }
    assert set(admin_schema["properties"]) == {
        "op",
        "journal",
        "event",
        "summary",
        "process",
        "flush_timeout",
        "timeout",
        "full",
    }
    assert read_schema["required"] == ["op"]
    assert admin_schema["required"] == ["op"]

    drv, wire = _fake(monkeypatch, ["alpha"], lambda t, c, d: _ok(t, journal="ops", removed=1, journals={}))

    # Изменяющий op через читающий инструмент и читающий через изменяющий — отказ без IPC.
    for tool, args in (
        ("journal", {"op": "purge", "journal": "SECRETVALUE", "process": "alpha"}),
        ("journal", {"op": "flush"}),
        ("journal", {"op": "record", "journal": "SECRETVALUE", "process": "alpha"}),
        ("journal_admin", {"op": "read", "journal": "SECRETVALUE", "process": "alpha"}),
        ("journal", {"op": "SECRETVALUE"}),
    ):
        res = _call(drv, tool, args)
        assert res["success"] is False, (tool, args, res)
        assert isinstance(res["error"], str) and res["error"]
        assert "SECRETVALUE" not in res["error"], "текст отказа повторяет значение аргумента"
    assert wire.sent == []

    # Положительный контроль + аудит MCP: пишется только изменяющий инструмент.
    audited: list[str] = []
    session = DriverSession(driver_factory=lambda: drv, log=lambda _m: None)
    session.record_audit = lambda tool, *a, **kw: audited.append(tool)  # type: ignore[method-assign]
    dispatch_tool(session, "journal_admin", {"op": "purge", "journal": "ops"})
    assert [(t, c) for t, c, _, _ in wire.sent] == [("alpha", "journal.purge")]
    dispatch_tool(session, "journal", {"op": "journals"})
    assert audited == ["journal_admin"]


# ---------------------------------------------------------------------------
# 5. Таблица OPS
# ---------------------------------------------------------------------------


def test_every_journal_command_has_op(monkeypatch: pytest.MonkeyPatch) -> None:
    assert importlib.util.find_spec("backend_ctl.journal_ops") is not None, "нет модуля backend_ctl.journal_ops"
    from backend_ctl import journal_ops
    from multiprocess_framework.modules.process_module.commands.builtin_commands import (
        OBSERVABILITY_TYPED_COMMANDS,
    )

    assert journal_ops.OPS == {
        "journals": ("journal.journals", "process"),
        "read": ("journal.read", "by_storage"),
        "stats": ("introspect.observability", "process"),
        "flush": ("journal.flush", "process"),
        "purge": ("journal.purge", "storage"),
        "record": ("journal.record", "process"),
    }
    typed = {name for name in OBSERVABILITY_TYPED_COMMANDS if name.startswith("journal.")}
    assert typed, "контроль: типизированные journal.* есть"
    assert typed <= {command for command, _scope in journal_ops.OPS.values()}

    # Каждый op доходит до своей команды; в data — только параметры самой команды без None.
    def reply(target: str, command: str, data: dict) -> dict:
        if command == "introspect.observability":
            return _observability(target, _documents(_journal_stats()))
        return _ok(target, journals={}, records=[], removed=0, journal="ops", seq=1)

    drv, wire = _fake(monkeypatch, ["alpha"], reply)
    extra = {"timeout": 3.0, "full": True}
    query = {"where": {"event": "x"}, "since": 1.0, "until": 2.0, "text": "q", "order": [["pos", "asc"]]}
    cases: list[tuple[str, dict, str, dict]] = [
        ("journal", {"op": "journals", "journal": "ops", "after": None}, "journal.journals", {}),
        ("journal", {"op": "stats", "journal": "ops"}, "introspect.observability", {}),
        (
            "journal",
            {"op": "read", "process": "alpha", "journal": "ops", "after": None, "limit": 5, **query},
            "journal.read",
            {"journal": "ops", "limit": 5, **query},
        ),
        ("journal_admin", {"op": "flush", "journal": "ops", "flush_timeout": None}, "journal.flush", {}),
        ("journal_admin", {"op": "purge", "journal": "ops", "event": "e"}, "journal.purge", {"journal": "ops"}),
        (
            "journal_admin",
            {"op": "record", "process": "alpha", "journal": "ops", "event": "mark", "summary": "hi"},
            "journal.record",
            {"journal": "ops", "event": "mark", "summary": "hi"},
        ),
        (
            "journal_admin",
            {"op": "record", "process": "alpha", "journal": "ops", "event": None, "summary": None},
            "journal.record",
            {"journal": "ops"},
        ),
    ]
    for tool, args, command, data in cases:
        wire.clear()
        _call(drv, tool, {**args, **extra})
        assert wire.sent == [("alpha", command, data, 3.0)], (args["op"], wire.sent)


# ---------------------------------------------------------------------------
# 6. Чтение
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_process",
    [None, ["alpha"], ["alpha", "beta"], "all"],
    ids=["absent", "list-of-one", "list-of-two", "all"],
)
def test_read_needs_one_process_and_passes_after(monkeypatch: pytest.MonkeyPatch, bad_process: Any) -> None:
    page = {
        "v": 1,
        "records": [{"journal": "audit", "seq": 2, "cursor": "c2", "event": "mark"}],
        "next": "c2",
        "has_more": False,
        "lost": False,
        "dropped": 0,
        "error": None,
        "status": "ok",
        "process": "alpha",
        "boot": "b1",
        "config_rev": "rev1",
    }
    drv, wire = _fake(monkeypatch, ["alpha", "beta"], lambda t, c, d: {"success": True, "result": dict(page)})
    args: dict[str, Any] = {"op": "read", "journal": "audit", "after": "c1"}
    if bad_process is not None:
        args["process"] = bad_process

    res = _call(drv, "journal", args)

    assert res["success"] is False, res
    assert isinstance(res["error"], str) and res["error"]
    assert wire.sent == []
    assert wire.catalog_calls == 0, "отказ read обязан быть без IPC"

    res = _call(drv, "journal", {**args, "process": "alpha"})
    assert [(t, c, d) for t, c, d, _ in wire.sent] == [
        ("alpha", "journal.read", {"journal": "audit", "after": "c1", "limit": 20})
    ]
    assert res == page  # страница процесса как есть, не свод


# ---------------------------------------------------------------------------
# 7. Изменяющие требуют имя журнала
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["purge", "record"])
@pytest.mark.parametrize("name_args", [{}, {"journal": ""}, {"journal": None}], ids=["absent", "empty", "null"])
def test_mutations_require_journal_name(monkeypatch: pytest.MonkeyPatch, op: str, name_args: dict) -> None:
    drv, wire = _fake(monkeypatch, ["alpha"], lambda t, c, d: _ok(t, journal="ops", removed=1, seq=1))
    base: dict[str, Any] = {"op": op, "summary": "SECRETVALUE"}
    if op == "record":
        base["process"] = "alpha"

    res = _call(drv, "journal_admin", {**base, **name_args})

    assert res["success"] is False, res
    assert isinstance(res["error"], str) and res["error"]
    assert "SECRETVALUE" not in res["error"]
    assert wire.sent == []
    assert wire.catalog_calls == 0, "отказ без имени журнала обязан быть без IPC"

    # ``record`` без ``process`` — тоже отказ без отправки.
    if op == "record":
        res = _call(drv, "journal_admin", {"op": "record", "journal": "ops"})
        assert res["success"] is False, res
        assert wire.sent == []

    # Положительный контроль: с именем тот же фейк вызов получает.
    _call(drv, "journal_admin", {**base, "journal": "ops"})
    assert [(t, c) for t, c, _, _ in wire.sent] == [("alpha", f"journal.{op}")]


# ---------------------------------------------------------------------------
# 8. Размер ответа
# ---------------------------------------------------------------------------

_EIGHT = [f"proc_{i}" for i in range(8)]
_DECLARED = ["audit", "config", "defect", "device_command", "diag"]


def _full_catalog(process: str) -> dict:
    passport = {
        "title": "Журнал с длинным человеческим заголовком",
        "storage": "mem",
        "delivery": "sync",
        "queue": 1024,
        "retry": 3,
        "retention_sec": 604800,
        "cap_rows": 100000,
        "columns": ["ts", "event", "summary", "author", "subject"],
        "events": ["mark", "diag", "refuse", "admit", "outcome"],
        "protected": False,
        "enabled": True,
        "exclude_ops": [],
    }
    caps = {"shared": False, "durable": False, "filter": ["ts", "event"], "filter_ops": ["gte", "lte"]}
    entry = {"declared": True, "passport": passport, "storage": "mem", "capabilities": caps, "unknown_keys": []}
    journals = {name: entry for name in _DECLARED}
    journals["seen_on_write_only"] = {**entry, "declared": False}
    return _ok(
        process,
        v=1,
        default_storage="mem",
        journals=journals,
        storages={"mem": {"factory": "Services.journal.memory_storage:make", "status": "ok", "shared": False}},
        envelope=[{"field": f"field_{i}", "title": "Заголовок поля", "type": "str", "order": i} for i in range(27)],
    )


@pytest.mark.parametrize("op", ["journals", "stats"])
def test_large_answer_keeps_process_names(monkeypatch: pytest.MonkeyPatch, op: str) -> None:
    def reply(target: str, command: str, data: dict) -> dict:
        if target == "proc_7":
            return _timeout()
        if command == "introspect.observability":
            journal = _journal_stats(lost_sink=0)
            journal["verifier_failed"] = 2
            return _observability(target, _documents(journal))
        return _full_catalog(target)

    drv, _wire = _fake(monkeypatch, _EIGHT, reply)
    assert "journal" in build_registry(), "инструмент 'journal' не зарегистрирован"
    session = DriverSession(driver_factory=lambda: drv, log=lambda _m: None)

    res = dispatch_tool(session, "journal", {"op": op})

    assert "_truncated" not in res, "свод 8 процессов обязан помещаться без усечения"
    assert sorted(res["by_process"]) == _EIGHT
    assert res["missing"] == ["proc_7"]
    assert res["success"] is False
    entry = res["by_process"]["proc_0"]
    if op == "journals":
        assert set(entry) == {"status", "boot", "config_rev", "journals"}, entry
        assert (entry["status"], entry["boot"], entry["config_rev"]) == ("ok", "boot-proc_0", "rev1")
        assert sorted(entry["journals"]) == _DECLARED  # только объявленные имена
    else:
        # Только success/process/documents; числовые нули внутри documents опущены, bool остаются.
        assert entry == {
            "success": True,
            "process": "proc_0",
            "documents": {
                "declared": True,
                "journal": {
                    "process": "p",
                    "boot": "b1",
                    "journals": {"audit": {"delivery": "sync", "accepted": 5, "written": 5}},
                    "storages": {"mem": {"path": "", "policy_rev": None, "shared": False}},
                    "verifier_failed": 2,
                    "config_rev": "rev1",
                },
            },
        }
        assert entry["documents"]["journal"]["storages"]["mem"]["shared"] is False

    # ``full`` отдаёт несжатый ответ процесса.
    full = dispatch_tool(session, "journal", {"op": op, "full": True})
    assert "_truncated" not in full
    if op == "journals":
        assert len(full["by_process"]["proc_0"]["envelope"]) == 27
    else:
        assert full["by_process"]["proc_0"]["documents"]["journal"]["bad_records"] == 0
        assert "counters" in full["by_process"]["proc_0"]


# ---------------------------------------------------------------------------
# 9. Подсказки обзора
# ---------------------------------------------------------------------------


def _overview(monkeypatch: pytest.MonkeyPatch, documents: dict[str, dict]) -> tuple[list[dict], _Wire]:
    """``documents`` — секция на процесс; ответы прочих ручек здоровые."""
    healthy = _healthy_responses()

    def reply(target: str, command: str, data: dict) -> dict:
        if command == "introspect.observability":
            return _observability(target, documents[target])
        return copy.deepcopy(healthy[command])

    drv, wire = _fake(monkeypatch, sorted(documents), reply)
    return drv.system_overview()["anomalies"], wire


def _journal_hints(anomalies: list[dict]) -> list[dict]:
    return [a for a in anomalies if a["kind"] in ("journal_loss", "journal_stats_failed")]


def _with_counter(name: str, value: int) -> dict:
    journal = _journal_stats()
    journal[name] = value
    return _documents(journal)


@pytest.mark.parametrize(
    ("documents", "kind", "fragments"),
    [
        (_documents(_journal_stats(lost_sink=3)), "journal_loss", ["lost_sink[audit]=3"]),
        (_documents(_journal_stats(dropped_queue=2)), "journal_loss", ["dropped_queue[audit]=2"]),
        (_documents(_journal_stats(), dropped=4), "journal_loss", ["dropped", "4"]),
        (_documents(None, dropped=4), "journal_loss", ["dropped", "4"]),
        (_with_counter("verifier_failed", 6), "journal_loss", ["verifier_failed", "6"]),
        (_with_counter("sweep_without_policy", 9), "journal_loss", ["sweep_without_policy", "9"]),
        (
            _documents(_journal_stats(lost_sink=3, dropped_queue=2), dropped=5),
            "journal_loss",
            ["lost_sink[audit]=3", "dropped_queue[audit]=2"],
        ),
        (_documents({"error": "RuntimeError('boom')"}), "journal_stats_failed", ["boom"]),
    ],
    ids=[
        "lost_sink",
        "dropped_queue",
        "documents-dropped",
        "dropped-without-journal-key",
        "verifier_failed",
        "sweep_without_policy",
        "several-counters-one-hint",
        "stats-error",
    ],
)
def test_overview_flags_journal_losses(
    monkeypatch: pytest.MonkeyPatch, documents: dict, kind: str, fragments: list[str]
) -> None:
    # Соседи тихие: нули и процесс без ключа journal при dropped=0 подсказок не дают.
    scene = {"bad": documents, "quiet": _documents(_journal_stats()), "no_journal": _documents(None)}

    anomalies, wire = _overview(monkeypatch, scene)

    hints = _journal_hints(anomalies)
    assert [(h["kind"], h["process"]) for h in hints] == [(kind, "bad")], anomalies
    for fragment in fragments:
        assert fragment in hints[0]["detail"], hints[0]["detail"]

    # Нового IPC нет: introspect.observability спрошен ровно по разу на процесс.
    asked = [t for t, c, _, _ in wire.sent if c == "introspect.observability"]
    assert sorted(asked) == ["bad", "no_journal", "quiet"]
    assert {c for _, c, _, _ in wire.sent} <= {
        "introspect.status",
        "introspect.router_stats",
        "introspect.queues",
        "introspect.memory",
        "introspect.observability",
    }


# ---------------------------------------------------------------------------
# 10. flush_timeout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "min_wait"),
    [
        ({"flush_timeout": 4.0}, 6.0),
        ({"flush_timeout": 4.0, "timeout": 0.5}, 6.0),
        ({"flush_timeout": 4.0, "timeout": 30.0}, 30.0),
        ({"flush_timeout": 0.5}, 2.5),
    ],
    ids=["no-timeout", "short-timeout", "long-timeout-kept", "small-flush-timeout"],
)
def test_flush_timeout_goes_to_command_and_stretches_wait(
    monkeypatch: pytest.MonkeyPatch, extra: dict, min_wait: float
) -> None:
    # Умолчание драйвера мало: «положиться на умолчание» не проходит.
    drv, wire = _fake(
        monkeypatch,
        ["alpha", "beta"],
        lambda t, c, d: _ok(t, written=0, lost=0, pending=0),
        default_timeout=1.0,
    )

    res = _call(drv, "journal_admin", {"op": "flush", **extra})

    assert res["success"] is True, res
    assert wire.targets() == ["alpha", "beta"]
    for _target, command, data, wait in wire.sent:
        assert command == "journal.flush"
        assert data == {"timeout": extra["flush_timeout"]}
        effective = 1.0 if wait is None else wait
        assert effective >= min_wait, (effective, min_wait)
        if "timeout" in extra and extra["timeout"] >= min_wait:
            assert effective == extra["timeout"]
