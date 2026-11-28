"""Место под права чтения (задача 1.1f): код ``denied``, ключ ``credential``, одна дверь чтения.

Источники ожиданий: ``tasks/1.1f.md`` и ``contract-v1.md`` («Место под права чтения», «Дополнения поправки 53»).
В 1.0 пропуск никто не читает и код ``denied`` никто не отдаёт: проверяется, что место занято, значение до хранилища,
страницы и лога не доходит, а поведение с пропуском то же, что без него.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.managers.observability_wiring import DOCUMENT_SINK_ATTR
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Services.journal import interfaces, memory_storage
from Services.journal.wiring import NullJournal, make_journal_sink, reset_current_journal

SPY_FACTORY = "Services.journal.tests.test_read_reservation:make_spy"
MARKER = "CRED-MARKER-7f3a91"
PAGE_KEYS = {"v", "records", "next", "has_more", "lost", "dropped", "error"}


class Pass:
    """Пропуск-объект вызывающего: любая попытка его прочитать видна в ``touched`` и выдаёт маркер."""

    def __init__(self) -> None:
        self.touched: list[str] = []

    def _touch(self, how: str) -> str:
        self.touched.append(how)
        return MARKER

    def __str__(self) -> str:
        return self._touch("str")

    def __repr__(self) -> str:
        return self._touch("repr")

    def __format__(self, spec: str) -> str:
        return self._touch("format")

    def __bool__(self) -> bool:
        self._touch("bool")
        return True

    def __eq__(self, other: object) -> bool:
        self._touch("eq")
        return self is other

    def __hash__(self) -> int:
        self._touch("hash")
        return id(self)

    def __copy__(self) -> "Pass":
        self._touch("copy")
        return self

    def __deepcopy__(self, memo: dict) -> "Pass":
        self._touch("deepcopy")
        return self


class SpyStorage:
    """Настоящее хранилище в памяти; запоминает запросы ``read``. ``page`` подменяет ответ, ``error`` — бросается."""

    def __init__(self) -> None:
        self._inner = memory_storage.make({})
        self.queries: list[dict] = []
        self.page: dict | None = None
        self.error: Exception | None = None

    def read(self, q: dict) -> dict:
        self.queries.append(dict(q))
        if self.error is not None:
            raise self.error
        if self.page is not None:
            return dict(self.page)
        return self._inner.read(q)

    # Остальные члены порта — явно: ``isinstance(_, IJournalStorage)`` не видит ``__getattr__``.
    def write_batch(self, records: list[dict]) -> int:
        return self._inner.write_batch(records)

    def capabilities(self) -> dict:
        return self._inner.capabilities()

    def purge(self, journal: str, *, older_than_ts: float | None = None, keep_last: int | None = None) -> int:
        return self._inner.purge(journal, older_than_ts=older_than_ts, keep_last=keep_last)

    def policy(self) -> dict:
        return self._inner.policy()

    def set_policy(self, policy: dict, /) -> None:
        self._inner.set_policy(policy)

    def close(self) -> None:
        self._inner.close()


_SPIES: list[SpyStorage] = []


def make_spy(config: dict) -> SpyStorage:
    """Фабрика ``storages.<имя>``."""
    spy = SpyStorage()
    _SPIES.append(spy)
    return spy


@pytest.fixture
def wired():
    """Настоящий журнал с тремя записями ``item-1…3`` поверх хранилища-шпиона."""
    _SPIES.clear()
    journal = make_journal_sink(
        {
            "default_storage": "spy",
            "storages": {"spy": {"factory": SPY_FACTORY, "config": {}}},
            "journals": {"verdict": {}},
        }
    )
    try:
        journal.bind_process("proc_a")
        for number in (1, 2, 3):
            assert journal.record("verdict", "verdict", subject=f"item-{number}") == number
        yield journal, _SPIES[0]
    finally:
        journal.close()
        reset_current_journal()


def _subjects(page: dict) -> list[str]:
    return [record["subject"] for record in page["records"]]


def test_denied_code_and_credential_key_literals() -> None:
    assert interfaces.ERROR_DENIED == "denied"
    assert interfaces.QUERY_KEYS == (
        "journal",
        "where",
        "since",
        "until",
        "text",
        "after",
        "order",
        "fields",
        "limit",
        "credential",
    )


@pytest.mark.parametrize("credential", [Pass(), MARKER, None, ""], ids=["object", "str", "none", "empty"])
def test_credential_not_passed_to_storage(wired, credential: Any) -> None:
    """Ключ снимается всегда (и при ложном значении) с копии: запрос вызывающего цел."""
    journal, spy = wired
    query = {"journal": "verdict", "limit": 2, "credential": credential}

    page = journal.read(query)

    assert page["error"] is None
    assert spy.queries == [{"journal": "verdict", "limit": 2}]
    assert list(query) == ["journal", "limit", "credential"]
    assert query["credential"] is credential
    if isinstance(credential, Pass):
        assert credential.touched == []


@pytest.mark.parametrize("kind", ["object", "str"])
def test_credential_not_echoed_nor_logged(wired, caplog, monkeypatch, kind: str) -> None:
    """Страницы успеха и всех отказов и лог не несут ни ключа, ни значения.

    Два пути журнала пишут строку лога (мера страницы не взята; чтение упало) — они же контроль, что
    ``caplog`` журнал слышит.
    """
    journal, spy = wired
    credential: Any = Pass() if kind == "object" else MARKER
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    pages = {}

    def read(name: str, **query: Any) -> None:
        pages[name] = journal.read({**query, "credential": credential})

    read("ok", journal="verdict")
    read("unknown_key", journal="verdict", bogus=1)
    read("no_journal")
    read("bad_limit", journal="verdict", limit=0)
    read("list", journal=["verdict"])
    read("fields", journal="verdict", fields=["ts"])
    spy.error = RuntimeError("хранилище отказало")
    read("storage_raises", journal="verdict")
    spy.error = None
    loop: dict = {"subject": "loop"}  # ни одной строки cursor и цикл ссылок: мера бросает, журнал пишет в лог
    loop["self"] = loop
    spy.page = {"records": [loop, loop], "next": "c"}
    read("measure_logs", journal="verdict")
    spy.page = None
    monkeypatch.setattr(journal, "_journal_dropped", _raise_once(journal._journal_dropped))
    read("read_raises", journal="verdict")
    monkeypatch.undo()

    assert {name: (page["error"] or {}).get("code") for name, page in pages.items()} == {
        "ok": None,
        "unknown_key": "bad_query",
        "no_journal": "bad_query",
        "bad_limit": "bad_query",
        "list": "unsupported",
        "fields": "unsupported",
        "storage_raises": "storage_error",
        "measure_logs": None,
        "read_raises": "storage_error",
    }
    lines = [record.getMessage() for record in caplog.records]
    assert any("мера записи страницы не взята" in line for line in lines), lines
    assert any("чтение журнала не удалось" in line for line in lines), lines
    for line in lines:
        assert MARKER not in line and "credential" not in line, line
    for name, page in pages.items():
        assert set(page) == PAGE_KEYS, name
        assert MARKER not in repr(page) and "credential" not in repr(page), (name, page)
    if kind == "object":
        assert credential.touched == []


def _raise_once(original):
    """Первый вызов бросает — так чтение доходит до внешнего перехвата ``read`` (у него своя строка лога)."""
    calls: list[int] = []

    def wrapper(journal: str) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("счётчик потерь отказал")
        return original(journal)

    return wrapper


def test_read_with_credential_same_page_as_without(wired) -> None:
    journal, _ = wired
    first_query = {"journal": "verdict", "limit": 2}
    first = journal.read(dict(first_query))
    assert first["error"] is None
    assert _subjects(first) == ["item-1", "item-2"]
    assert first["has_more"] is True

    queries = [
        first_query,
        {"journal": "verdict", "after": first["next"]},
        {"journal": "verdict", "where": {"subject": "item-2"}},
        {"journal": "verdict", "bogus": 1},
        {"journal": "verdict", "limit": 0, "after": "c-7"},
        {"journal": "нет-такого"},
    ]
    expected = [
        (["item-1", "item-2"], None),
        (["item-3"], None),
        (["item-2"], None),
        ([], "bad_query"),
        ([], "bad_query"),
        ([], None),
    ]
    for query, (subjects, code) in zip(queries, expected, strict=True):
        plain = journal.read(dict(query))
        with_pass = journal.read({**query, "credential": Pass()})
        assert (_subjects(plain), (plain["error"] or {}).get("code")) == (subjects, code), query
        assert with_pass == plain, query


def test_journals_accepts_q_and_null_journal_too(wired) -> None:
    journal, _ = wired
    plain = journal.journals()
    assert list(plain["journals"]) == ["verdict"]
    credential = Pass()
    for q in (None, {}, {"credential": credential}, {"credential": MARKER, "bogus": 1}, "не dict", 5):
        assert journal.journals(q) == plain, type(q)
        assert NullJournal().journals(q) == {}, type(q)
    assert credential.touched == []
    assert NullJournal().journals() == {}

    for owner in (interfaces.IJournal, type(journal), NullJournal):
        parameters = list(inspect.signature(owner.journals).parameters.values())
        assert [(p.name, p.kind, p.default) for p in parameters[1:]] == [
            ("q", inspect.Parameter.POSITIONAL_ONLY, None)
        ], owner


def test_command_journal_read_with_credential_is_ok(wired) -> None:
    """Команда принимает пропуск, журнал его снимает (поправка 53); дублёр — только процесс.

    Вызов обработчика прямой, мимо роутера: приёмный фильтр контрактов здесь не проверяется.
    """
    journal, spy = wired
    svc = MockProcessServices(name="proc_a")
    svc._log_debug = svc.log_debug
    BuiltinCommands(svc).register()
    setattr(svc, DOCUMENT_SINK_ATTR, journal)

    response = svc.command_manager.commands["journal.read"](
        {"journal": "verdict", "limit": 2, "credential": MARKER, "correlation_id": "c-1"}
    )

    assert response.get("status") == "ok", response
    assert response.get("error", "<нет ключа>") is None, response
    assert _subjects(response) == ["item-1", "item-2"]
    assert spy.queries == [{"journal": "verdict", "limit": 2}]
    assert MARKER not in repr(response) and "credential" not in repr(response), response
    assert MARKER not in repr(svc.logs) and "credential" not in repr(svc.logs), svc.logs
