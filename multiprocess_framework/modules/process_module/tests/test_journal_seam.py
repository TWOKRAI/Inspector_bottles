# -*- coding: utf-8 -*-
"""Приёмка задачи 1.3 (слепой RED): шов фреймворка для журнала.

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.3.md``, ``contract-v1.md``
(раздел «Команда ``journal.read`` и шов»), ``design.md`` Д1, Д4, Д5. Написано до
реализации. Тесты ``Services`` не импортируют: сток — фейк этого файла. Все ожидаемые
значения — литералы.

Три места: ``bind_process`` в ``wire_document_sink``, секция ``documents.journal`` в
``document_plane_report``, встроенная команда ``journal.read``.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    DOCUMENT_SINK_ATTR,
    document_plane_report,
    wire_document_sink,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices

# Ключи страницы v1 (contract-v1.md, «Константы») — литерал, не импорт из Services.
PAGE_KEYS = ("v", "records", "next", "has_more", "lost", "dropped", "error")


# ---------------------------------------------------------------------------
# Стенд сшивки: процесс с плоским конфигом и фабрика, отдающая заданный сток
# ---------------------------------------------------------------------------


class _WiringSvc:
    """Дублёр процесса для сшивки: конфиг с точечной адресацией, имя, список WARNING."""

    def __init__(self, name: Any) -> None:
        self.name = name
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

    def _log_info(self, message: str, **kwargs: Any) -> None:
        return None


def _sink_factory(config: dict) -> Any:
    raise AssertionError("тест не подставил сток: monkeypatch _sink_factory")


def _install_sink(monkeypatch: pytest.MonkeyPatch, sink: Any) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_sink_factory", lambda config: sink)


class _PlainSink:
    """Старый сток: только ``append``, без ``bind_process`` и ``stats``."""

    dropped = 0

    def append(self, document: dict) -> bool:
        return True


class _BindSink(_PlainSink):
    """Сток с ``bind_process``: помнит имена и состояние аудита в момент вызова."""

    def __init__(self, svc: Any, error: Exception | None = None) -> None:
        self._svc = svc
        self._error = error
        self.bound_names: list[str] = []
        self.audit_sink_at_bind: list[Any] = []

    def bind_process(self, name: str) -> None:
        self.bound_names.append(name)
        self.audit_sink_at_bind.append(process_observability_layers(self._svc).audit.sink)
        if self._error is not None:
            raise self._error


class _BindWithoutAppend:
    """Объект с ``bind_process``, но без ``append``: до привязки дело не доходит."""

    def __init__(self) -> None:
        self.bound_names: list[str] = []

    def bind_process(self, name: str) -> None:
        self.bound_names.append(name)


# ---------------------------------------------------------------------------
# bind_process
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("svc_name", "bound_name", "bind_error"),
    [
        ("camera_proc", "camera_proc", None),
        (None, "", None),
        ("camera_proc", "camera_proc", RuntimeError("привязка отказала")),
    ],
    ids=["named", "name_none", "bind_raises"],
)
def test_bind_process_called_with_svc_name(
    monkeypatch: pytest.MonkeyPatch, svc_name: Any, bound_name: str, bind_error: Exception | None
) -> None:
    """``bind_process(имя)`` зовётся один раз, до подключения аудита; отказ не снимает плоскость."""
    svc = _WiringSvc(svc_name)
    sink = _BindSink(svc, bind_error)
    _install_sink(monkeypatch, sink)

    result = wire_document_sink(svc)

    assert sink.bound_names == [bound_name]
    assert sink.audit_sink_at_bind == [None], "bind_process обязан идти ДО layers.audit.sink = append"
    assert result is sink
    assert getattr(svc, DOCUMENT_SINK_ATTR, None) is sink
    assert process_observability_layers(svc).audit.sink == sink.append
    if bind_error is None:
        assert svc.warnings == []
    else:
        assert any("observability.documents.factory" in w for w in svc.warnings), svc.warnings

    # Порядок «после проверки append»: объект без append не привязывается.
    broken = _BindWithoutAppend()
    _install_sink(monkeypatch, broken)
    assert wire_document_sink(_WiringSvc("camera_proc")) is None
    assert broken.bound_names == []


@pytest.mark.parametrize(
    "extra_attrs",
    [{}, {"bind_process": "не функция", "stats": {"journals": {}}}],
    ids=["no_attrs", "attrs_not_callable"],
)
def test_sink_without_bind_still_wired(monkeypatch: pytest.MonkeyPatch, extra_attrs: dict) -> None:
    """Сторож (зелёный до и после): без вызываемых ``bind_process``/``stats`` всё по-старому."""
    svc = _WiringSvc("camera_proc")
    sink = _PlainSink()
    for attr, value in extra_attrs.items():
        setattr(sink, attr, value)
    _install_sink(monkeypatch, sink)

    result = wire_document_sink(svc)

    assert result is sink
    assert process_observability_layers(svc).audit.sink == sink.append
    assert svc.warnings == []
    assert "journal" not in document_plane_report(svc)["documents"]


# ---------------------------------------------------------------------------
# Отчёт плоскости документов
# ---------------------------------------------------------------------------


class _Opaque:
    """Значение, которое не должно уехать через границу процессов как есть."""

    def __repr__(self) -> str:
        return "<непереносимое>"


class _StatsSink(_PlainSink):
    dropped = 3

    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error

    def stats(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._result


def _plane_report(sink: Any) -> dict:
    svc = _WiringSvc("camera_proc")
    setattr(svc, DOCUMENT_SINK_ATTR, sink)
    return document_plane_report(svc)["documents"]


def test_plane_report_carries_journal_stats() -> None:
    """``stats()`` стока едет в ``documents.journal`` и приводится к переносимому виду."""
    sink = _StatsSink(
        {
            "process": "camera_proc",
            "journals": {"verdict": {"accepted": 2, "written": 2}},
            "odd": _Opaque(),
            "pair": (1, 2),
        }
    )

    documents = _plane_report(sink)

    assert documents.get("journal") == {
        "process": "camera_proc",
        "journals": {"verdict": {"accepted": 2, "written": 2}},
        "odd": "<непереносимое>",
        "pair": [1, 2],
    }
    assert documents["declared"] is True
    assert documents["without_sink"] == 0
    assert documents["dropped"] == 3


@pytest.mark.parametrize("case", ["stats_raises", "stats_not_dict"])
def test_plane_report_stats_failure_keeps_report(case: str) -> None:
    """Отказ ``stats()`` виден строкой в ``journal.error``, остальной отчёт цел."""
    if case == "stats_raises":
        sink = _StatsSink(error=RuntimeError("статистика недоступна"))
    else:
        sink = _StatsSink(result=["не", "словарь"])

    documents = _plane_report(sink)

    assert documents["declared"] is True
    assert documents["without_sink"] == 0
    assert documents["dropped"] == 3
    journal = documents.get("journal")
    if case == "stats_raises":
        assert journal == {"error": "RuntimeError('статистика недоступна')"}
    else:
        assert journal == {"error": "stats вернул list"}


# ---------------------------------------------------------------------------
# Команда journal.read (стенд — tasks/1.3.md, DESIGN п. 6)
# ---------------------------------------------------------------------------


class _Reader:
    """Фейк-сток чтения: отдаёт заданный объект и помнит запросы."""

    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.queries: list[Any] = []

    def append(self, document: dict) -> bool:
        return True

    def journals(self) -> dict:  # признак журнала: голое хранилище не читается (поправка 60)
        return {}

    def read(self, q: dict) -> Any:
        self.queries.append(dict(q))
        if self._error is not None:
            raise self._error
        return self._result


def _command(sink: Any) -> tuple[MockProcessServices, Any]:
    svc = MockProcessServices()
    svc._log_debug = svc.log_debug
    register = getattr(BuiltinCommands(svc), "_register_journal_commands", None)
    assert callable(register), (
        "нет BuiltinCommands._register_journal_commands: команда journal.read не зарегистрирована"
    )
    register()
    assert "journal.read" in svc.command_manager.commands, "команда journal.read не зарегистрирована"
    setattr(svc, DOCUMENT_SINK_ATTR, sink)
    return svc, svc.command_manager.commands["journal.read"]


def _page(records: list | None = None, **overrides: Any) -> dict:
    page = {
        "v": 1,
        "records": records if records is not None else [],
        "next": "c0",
        "has_more": False,
        "lost": False,
        "dropped": 0,
        "error": None,
    }
    page.update(overrides)
    return page


def _warnings(svc: MockProcessServices) -> list[dict]:
    return [entry for entry in svc.logs if entry["level"] == "WARNING"]


@pytest.mark.parametrize(
    "sink",
    [None, _PlainSink(), type("_ReadNotCallable", (_PlainSink,), {"read": "не функция"})()],
    ids=["no_sink", "sink_without_read", "read_not_callable"],
)
def test_not_wired_named_refusal(sink: Any) -> None:
    """Нет вызываемого ``read`` — именованный отказ ``journal_not_wired``."""
    _svc, handler = _command(sink)

    response = handler({"journal": "verdict"})

    assert response.get("status") == "error", response
    assert response.get("reason") == "journal_not_wired", response


@pytest.mark.parametrize(
    ("query", "page"),
    [
        (
            {"journal": "verdict", "limit": 1},
            _page(
                [{"journal": "verdict", "seq": 1, "cursor": "c1", "data": {"score": 91}}],
                next="c1",
                has_more=True,
                dropped=2,
            ),
        ),
        # Без journal команда сама не отказывает: ошибку называет журнал, status = ok.
        ({}, _page(next="", error={"code": "bad_query", "detail": "нет journal"})),
    ],
    ids=["records", "page_with_error"],
)
def test_page_returned(query: dict, page: dict) -> None:
    """Успех — страница журнала целиком плюс ``status = "ok"``."""
    expected = {key: page[key] for key in PAGE_KEYS}
    reader = _Reader(page)
    _svc, handler = _command(reader)

    response = handler(dict(query))

    assert response.get("status") == "ok", response
    assert {key: response.get(key, "<нет ключа>") for key in PAGE_KEYS} == expected
    assert reader.queries == [query]


def test_reader_exception_is_refusal() -> None:
    """``read`` бросил: ответ ``journal_failed`` и WARNING, исключение наружу не идёт."""
    reader = _Reader(error=RuntimeError("хранилище отказало"))
    svc, handler = _command(reader)
    warned_before = len(_warnings(svc))

    response = handler({"journal": "verdict"})

    assert response.get("status") == "error", response
    assert response.get("reason") == "journal_failed", response
    assert len(_warnings(svc)) > warned_before, svc.logs


@pytest.mark.parametrize("result", [None, [], "страница", 7], ids=["none", "list", "str", "int"])
def test_bad_page_is_refusal(result: Any) -> None:
    """``read`` вернул не dict: отказ ``bad_page``."""
    _svc, handler = _command(_Reader(result))

    response = handler({"journal": "verdict"})

    assert response.get("status") == "error", response
    assert response.get("reason") == "bad_page", response


def _nest(levels: int) -> dict:
    """Цепочка из ``levels`` вложенных dict; самый глубокий — ``{"leaf": "дно"}``."""
    node: dict = {"leaf": "дно"}
    for _ in range(levels - 1):
        node = {"n": node}
    return node


def _nest_mixed() -> dict:
    """Ровно 32 уровня вложенности (предел ``data`` журнала), dict и list вперемежку."""
    node: Any = {"leaf": "дно"}  # уровень 32
    for level in range(31, 1, -1):  # уровни 31..2
        node = [node] if level % 2 == 0 else {"n": node}
    return {"n": node}  # уровень 1 — сам data


@pytest.mark.parametrize("case", ["data_32_levels", "limit_is_40"])
def test_nested_data_survives_command(case: str) -> None:
    """Страница идёт с глубиной 40: ``data`` на пределе журнала доезжает как есть.

    Уровни от корня страницы: страница 0, ``records`` 1, запись 2, ``data`` 3. Значит,
    dict на 37-м уровне ``data`` стоит на глубине 39 и разбирается, а на 38-м — на
    глубине 40 и уходит строкой.
    """
    data = _nest_mixed() if case == "data_32_levels" else _nest(38)
    _svc, handler = _command(_Reader(_page([{"journal": "verdict", "data": data}])))

    response = handler({"journal": "verdict"})

    assert response.get("status") == "ok", response
    received = response["records"][0]["data"]
    if case == "data_32_levels":
        assert received == _nest_mixed()
    else:
        for _ in range(36):  # с 1-го уровня data на 37-й
            received = received["n"]
        assert isinstance(received, dict), received
        assert received["n"] == "{'leaf': 'дно'}"


def test_wrong_param_type_refused() -> None:
    """Чужой тип параметра — отказ разбора фреймворка, журнал не зовётся."""
    reader = _Reader(_page())
    _svc, handler = _command(reader)

    refused = handler({"journal": "verdict", "limit": "много"})

    assert refused.get("success") is False, refused
    assert refused.get("command") == "journal.read", refused
    assert refused.get("process") == "mock", refused
    assert isinstance(refused.get("reason"), str) and refused["reason"], refused
    assert reader.queries == []

    # Пара на том же стенде: годный запрос до журнала доходит.
    accepted = handler({"journal": "verdict", "limit": 5})

    assert accepted.get("status") == "ok", accepted
    assert reader.queries == [{"journal": "verdict", "limit": 5}]


def test_correlation_id_not_passed_to_read() -> None:
    """``correlation_id`` снимается; прочие ключи, и неизвестные тоже, доходят до журнала."""
    reader = _Reader(_page())
    _svc, handler = _command(reader)

    response = handler({"journal": "verdict", "limit": 5, "bogus": 1, "correlation_id": "c-42"})

    assert response.get("status") == "ok", response
    assert reader.queries == [{"journal": "verdict", "limit": 5, "bogus": 1}]
