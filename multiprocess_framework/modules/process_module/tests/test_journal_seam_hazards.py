# -*- coding: utf-8 -*-
"""Задача 1.3, тесты автора: опасности шва журнала (то, что слепая приёмка не видит).

Забытый вызов регистрации, смена стока между вызовами, чужие значения на границе
(``repr`` бросает, вложенность на тысячи уровней), порча входного словаря вызывающего.
``Services`` не импортируется: сток — фейк этого файла.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.commands.command_contracts import (
    BUILTIN_COMMAND_CONTRACTS,
)
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    DOCUMENT_SINK_ATTR,
    document_plane_report,
    wire_document_sink,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices

# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------


class _Reader:
    """Фейк-сток чтения: отдаёт заданную страницу и помнит запросы."""

    def __init__(self, page: Any) -> None:
        self.page = page
        self.queries: list[dict] = []

    def append(self, document: dict) -> bool:
        return True

    def journals(self) -> dict:  # признак журнала: голое хранилище не читается (поправка 60)
        return {}

    def read(self, q: dict) -> Any:
        self.queries.append(q)
        return self.page


def _page(records: list | None = None) -> dict:
    return {
        "v": 1,
        "records": records if records is not None else [],
        "next": "c0",
        "has_more": False,
        "lost": False,
        "dropped": 0,
        "error": None,
    }


def _command(sink: Any) -> tuple[MockProcessServices, Any]:
    svc = MockProcessServices()
    svc._log_debug = svc.log_debug
    BuiltinCommands(svc)._register_journal_commands()
    setattr(svc, DOCUMENT_SINK_ATTR, sink)
    return svc, svc.command_manager.commands["journal.read"]


class _WiringSvc:
    """Процесс для сшивки: плоский конфиг с точечной адресацией, имя, WARNING."""

    name = "camera_proc"

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self._data = {
            "observability_app": {"documents": {"factory": f"{__name__}:_sink_factory", "config": {}}},
        }

    def get_config(self, key: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def _log_warning(self, message: str, **kwargs: Any) -> None:
        self.warnings.append(str(message))


def _sink_factory(config: dict) -> Any:
    raise AssertionError("тест не подставил сток")


def _wire(monkeypatch: pytest.MonkeyPatch, svc: _WiringSvc, sink: Any) -> Any:
    monkeypatch.setattr(sys.modules[__name__], "_sink_factory", lambda config: sink)
    return wire_document_sink(svc)


class _ReprRaises:
    def __repr__(self) -> str:
        raise RuntimeError("repr отказал")


# ---------------------------------------------------------------------------
# Регистрация
# ---------------------------------------------------------------------------


def test_full_registration_yields_journal_read() -> None:
    """Обычная полная регистрация даёт ``journal.read`` — типизированную, с контрактом.

    Забытый вызов ``_register_journal_commands`` из ``register()`` не краснил бы ни
    одного другого теста: все они зовут метод напрямую.
    """
    svc = MockProcessServices()
    svc._log_debug = svc.log_debug

    BuiltinCommands(svc).register()

    assert "journal.read" in svc.command_manager.commands
    assert "journal.read" in BUILTIN_COMMAND_CONTRACTS
    reader = _Reader(_page())
    setattr(svc, DOCUMENT_SINK_ATTR, reader)

    refused = svc.command_manager.commands["journal.read"]({"journal": "verdict", "limit": True})

    assert refused.get("success") is False, refused
    assert refused.get("command") == "journal.read", refused
    assert reader.queries == []


# ---------------------------------------------------------------------------
# Сток меняется между вызовами; вход вызывающего не портится
# ---------------------------------------------------------------------------


def test_sink_is_resolved_on_every_call() -> None:
    """Сток не запоминается при регистрации: замена и снятие видны следующим вызовом."""
    first, second = _Reader(_page([{"seq": 1}])), _Reader(_page([{"seq": 2}]))
    svc, handler = _command(first)

    assert handler({"journal": "verdict"})["records"] == [{"seq": 1}]
    setattr(svc, DOCUMENT_SINK_ATTR, second)
    assert handler({"journal": "verdict"})["records"] == [{"seq": 2}]
    setattr(svc, DOCUMENT_SINK_ATTR, None)  # так делает teardown плоскости
    assert handler({"journal": "verdict"}) == {
        "status": "error",
        "reason": "journal_not_wired",
        "process": "mock",
        "boot": "",
        "config_rev": "",
    }
    assert len(first.queries) == 1
    assert len(second.queries) == 1


@pytest.mark.parametrize("road", ["data", "kwargs"])
def test_caller_input_keeps_correlation_id(road: str) -> None:
    """``correlation_id`` снимается из копии: по нему транспорт отвечает инициатору."""
    reader = _Reader(_page())
    _svc, handler = _command(reader)
    data = {"journal": "verdict", "correlation_id": "c-1"}

    response = handler(data) if road == "data" else handler(**data)

    assert response["status"] == "ok", response
    assert data == {"journal": "verdict", "correlation_id": "c-1"}
    assert reader.queries == [{"journal": "verdict"}]


def test_page_own_status_does_not_leak_into_answer() -> None:
    """Ключ ``status`` внутри страницы не перебивает статус команды."""
    _svc, handler = _command(_Reader({**_page(), "status": "error"}))

    assert handler({"journal": "verdict"})["status"] == "ok"


# ---------------------------------------------------------------------------
# Чужие значения на границе
# ---------------------------------------------------------------------------


def test_huge_page_passes_whole() -> None:
    """Размер страницы команда не режет: предел задаёт журнал."""
    records = [{"seq": number, "data": {"n": number}} for number in range(20_000)]
    _svc, handler = _command(_Reader(_page(records)))

    response = handler({"journal": "verdict"})

    assert response["status"] == "ok"
    assert len(response["records"]) == 20_000
    assert response["records"][-1] == {"seq": 19_999, "data": {"n": 19_999}}


@pytest.mark.parametrize("case", ["repr_raises", "nested_100000"])
def test_unconvertible_page_is_named_refusal(case: str) -> None:
    """Страница, которую нельзя привести к переносимому виду, — отказ, а не исключение."""
    if case == "repr_raises":
        value: Any = _ReprRaises()
    else:
        value = {}
        for _ in range(100_000):
            value = {"n": value}
    svc, handler = _command(_Reader(_page([{"data": value}])))

    response = handler({"journal": "verdict"})

    assert response == {"status": "error", "reason": "journal_failed", "process": "mock", "boot": "", "config_rev": ""}
    assert any(entry["level"] == "WARNING" for entry in svc.logs), svc.logs


def test_self_referencing_page_returns() -> None:
    """Цикл ссылок кончается на пределе глубины, а не рекурсией без дна."""
    loop: dict = {}
    loop["self"] = loop
    _svc, handler = _command(_Reader(_page([loop])))

    response = handler({"journal": "verdict"})

    assert response["status"] == "ok", response
    node = response["records"][0]
    steps = 0
    while isinstance(node, dict) and steps < 100:
        node = node["self"]
        steps += 1
    # запись стоит на глубине 2, разбираются глубины 2..39 — 38 dict, дальше repr
    assert steps == 38
    assert node == "{'self': {...}}"


# ---------------------------------------------------------------------------
# bind_process
# ---------------------------------------------------------------------------


class _OldSignatureSink:
    """``bind_process`` без параметра: несовпадение сигнатуры, а не падение тела."""

    def append(self, document: dict) -> bool:
        return True

    def bind_process(self) -> None:
        return None


class _CountingSink:
    def __init__(self) -> None:
        self.bound: list[str] = []

    def append(self, document: dict) -> bool:
        return True

    def bind_process(self, name: str) -> None:
        self.bound.append(name)


def test_bind_signature_mismatch_keeps_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = _WiringSvc()
    sink = _OldSignatureSink()

    assert _wire(monkeypatch, svc, sink) is sink

    assert getattr(svc, DOCUMENT_SINK_ATTR) is sink
    assert process_observability_layers(svc).audit.sink == sink.append
    assert process_observability_layers(svc).audit.source == "camera_proc"
    assert len(svc.warnings) == 1
    assert "observability.documents.factory" in svc.warnings[0]
    assert "TypeError" in svc.warnings[0]


def test_rewire_binds_the_new_sink(monkeypatch: pytest.MonkeyPatch) -> None:
    """Повторная сшивка того же процесса привязывает новый сток, старый не трогает."""
    svc = _WiringSvc()
    first, second = _CountingSink(), _CountingSink()

    _wire(monkeypatch, svc, first)
    _wire(monkeypatch, svc, second)

    assert first.bound == ["camera_proc"]
    assert second.bound == ["camera_proc"]


# ---------------------------------------------------------------------------
# Отчёт плоскости
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("result", "journal"),
    [
        (None, {"error": "stats вернул NoneType"}),
        ({}, {}),
        # Предел глубины отчёта прежний (4): пятый уровень уезжает строкой.
        ({"a": {"b": {"c": {"d": {"e": 1}}}}}, {"a": {"b": {"c": {"d": "{'e': 1}"}}}}),
        ({"odd": _ReprRaises()}, {"error": "RuntimeError('repr отказал')"}),
    ],
    ids=["none", "empty", "depth_stays_4", "repr_raises"],
)
def test_report_survives_odd_stats(result: Any, journal: dict) -> None:
    sink = _CountingSink()
    sink.stats = lambda: result  # type: ignore[attr-defined]
    svc = _WiringSvc()
    setattr(svc, DOCUMENT_SINK_ATTR, sink)

    documents = document_plane_report(svc)["documents"]

    assert documents["journal"] == journal
    assert documents["declared"] is True


def test_introspect_observability_carries_journal_section() -> None:
    """Секция доезжает до ответа ``introspect.observability``, а не только до функции."""
    svc = MockProcessServices()
    svc._log_debug = svc.log_debug
    BuiltinCommands(svc).register()
    sink = _CountingSink()
    sink.stats = lambda: {"process": "camera_proc"}  # type: ignore[attr-defined]
    setattr(svc, DOCUMENT_SINK_ATTR, sink)

    response = svc.command_manager.commands["introspect.observability"]({})

    assert response["documents"]["journal"] == {"process": "camera_proc"}, response


# ---------------------------------------------------------------------------
# 1.3a: управление журналом
# ---------------------------------------------------------------------------


class _Admin(_Reader):
    """Сток с ``journals`` / ``record`` / ``purge_expired``; помнит вызовы."""

    def __init__(self) -> None:
        super().__init__(_page())
        self.recorded: list[str] = []
        self.info: Any = {"declared": True, "passport": {"protected": False}}
        self.removed: Any = 0

    def journals(self) -> dict:
        return {"journals": {"alpha": self.info}}

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        self.recorded.append(journal)
        return 1

    def purge_expired(self, now: float | None = None, *, journal: str | None = None) -> Any:
        return self.removed


def _admin(sink: Any) -> tuple[MockProcessServices, dict]:
    svc = MockProcessServices()
    svc._log_debug = svc.log_debug
    BuiltinCommands(svc)._register_journal_commands()
    setattr(svc, DOCUMENT_SINK_ATTR, sink)
    return svc, svc.command_manager.commands


@pytest.mark.parametrize("info", [{"declared": True}, {"declared": True, "passport": {}}, {}, "alpha"])
def test_record_with_unreadable_catalog_entry_writes_nothing(info: Any) -> None:
    """Защищённость не читается из чужого каталога — записи нет, а не запись по умолчанию."""
    sink = _Admin()
    sink.info = info
    svc, commands = _admin(sink)

    response = commands["journal.record"]({"journal": "alpha"})

    assert response["status"] == "error", response
    assert response["reason"] == "journal_failed", response
    assert sink.recorded == []
    [entry] = process_observability_layers(svc).audit.entries(action="journal")
    assert (entry["ok"], entry["error"]) == (False, "journal_failed")


@pytest.mark.parametrize("removed", [None, "много", object()])
def test_purge_with_non_number_result_is_named_refusal(removed: Any) -> None:
    sink = _Admin()
    sink.removed = removed
    _svc, commands = _admin(sink)

    response = commands["journal.purge"]({"journal": "alpha"})

    assert (response["status"], response["reason"]) == ("error", "journal_failed"), response


def test_journal_entries_do_not_collapse_other_actions_still_do() -> None:
    """Отмена схлопывания касается только ``journal``: повторы прочих действий склеиваются."""
    audit = process_observability_layers(MockProcessServices()).audit

    for _ in range(3):
        audit.record("journal", origin="command:journal.purge", key="alpha", op="journal.purge")
        audit.record("journal", origin="command:journal.purge", key="alpha", op="journal.purge")
    for _ in range(3):
        audit.record("rebuild", origin="test")

    assert len(audit.entries(action="journal")) == 6
    [rebuild] = audit.entries(action="rebuild")
    assert rebuild["repeats"] == 3


def test_flush_timeout_wrong_type_message_names_float() -> None:
    """Строгий тип не должен называться в отказе служебным ``Annotated``."""
    svc = MockProcessServices()
    svc._log_debug = svc.log_debug
    BuiltinCommands(svc)._register_journal_commands()

    refused = svc.command_manager.commands["journal.flush"]({"timeout": "2"})

    assert refused["success"] is False, refused
    assert "ожидается float" in refused["reason"], refused


def test_journal_audit_key_is_bounded() -> None:
    """Имя журнала от вызывающего не раздувает кольцо аудита: ключ — первые 256 символов."""
    svc, commands = _admin(_Admin())

    commands["journal.purge"]({"journal": "x" * 900_000})

    [entry] = process_observability_layers(svc).audit.entries(action="journal")
    assert entry["key"] == "x" * 256
