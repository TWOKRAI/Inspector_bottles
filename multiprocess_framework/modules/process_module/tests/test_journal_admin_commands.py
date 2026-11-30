# -*- coding: utf-8 -*-
"""Приёмка задачи 1.3a (слепой RED): команды ``journal.*`` и их след в ``audit``.

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.3a.md`` и ``contract-v1.md``
(«Команды и ``backend_ctl``», «Дополнения поправки 18»; расхождение — в пользу поправки 18).
Написано до реализации. Команды регистрируются обычной полной регистрацией
``BuiltinCommands`` и зовутся через настоящий ``CommandManager``. Ожидаемые значения —
литералы. ``Services`` не импортируется: стоки здесь — фейки; проверки на настоящем ``Journal`` —
``Services/journal/tests/test_command_coverage.py``.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.configs.observability_layers import (
    process_observability_layers,
)
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    DOCUMENT_SINK_ATTR,
)
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices

SVC_NAME = "svc-proc"
# Три ключа из ``stats()`` фейк-стока; имя процесса нарочно не совпадает с SVC_NAME.
THREE = {"process": "stat-proc", "boot": "boot-7", "config_rev": "rev-0a1b2c"}
# Они же, когда ``stats()`` недоступен.
FALLBACK = {"process": "svc-proc", "boot": "", "config_rev": ""}
CALL_DEADLINE_SEC = 5.0

_UNSET = "<timeout не передан>"


@pytest.fixture(autouse=True)
def _default_contract_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Строгий режим контрактов молча отбрасывает негодные аргументы — судим обычный."""
    monkeypatch.delenv("FW_CONTRACTS_STRICT", raising=False)


# ---------------------------------------------------------------------------
# Фейк-стоки
# ---------------------------------------------------------------------------


def _entry(*, declared: bool, protected: bool) -> dict:
    return {
        "declared": declared,
        "passport": {"protected": protected},
        "storage": "mem",
        "capabilities": {},
        "unknown_keys": [],
    }


def _catalog() -> dict:
    return {
        "v": 1,
        **THREE,
        "default_storage": "mem",
        "journals": {
            "alpha": _entry(declared=True, protected=False),
            "vault": _entry(declared=True, protected=True),
            "ghost": _entry(declared=False, protected=False),
            "ghost_vault": _entry(declared=False, protected=True),
        },
        "storages": {"mem": {"factory": "m:make", "status": "ok", "shared": False}},
    }


def _page() -> dict:
    return {"v": 1, "records": [], "next": "c0", "has_more": False, "lost": False, "dropped": 0, "error": None}


class _Sink:
    """Полный фейк-сток: помнит вызовы; методы из ``raises`` бросают."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.raises: set[str] = set()
        self.stats_result: Any = {**THREE, "journals": {}}
        self.read_result: Any = _page()
        self.journals_result: Any = _catalog()
        self.seq: int = 7

    def _enter(self, method: str) -> None:
        if method in self.raises:
            raise RuntimeError(f"{method} отказал")

    def called(self, method: str) -> list[tuple]:
        return [call[1:] for call in self.calls if call[0] == method]

    def append(self, document: dict) -> bool:
        return True

    def stats(self) -> Any:
        self._enter("stats")
        return self.stats_result

    def read(self, q: dict) -> Any:
        self.calls.append(("read", dict(q)))
        self._enter("read")
        return self.read_result

    def journals(self) -> Any:
        self.calls.append(("journals",))
        self._enter("journals")
        return self.journals_result

    def flush(self, timeout: Any = _UNSET) -> dict:
        self.calls.append(("flush", timeout))
        self._enter("flush")
        return {"written": 3, "lost": 1, "pending": 0}

    def purge_expired(self, now: float | None = None, *, journal: str | None = None) -> int:
        self.calls.append(("purge_expired", now, journal))
        self._enter("purge_expired")
        return 3

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        self.calls.append(("record", journal, event, fields))
        self._enter("record")
        return self.seq


class _PlainSink:
    """Сток без методов журнала: только ``append`` и ``stats``."""

    def append(self, document: dict) -> bool:
        return True

    def stats(self) -> dict:
        return {**THREE, "journals": {}}


class _NoStatsSink(_Sink):
    stats = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Стенд и вызов
# ---------------------------------------------------------------------------


def _stand(sink: Any) -> MockProcessServices:
    """Процесс-дублёр с настоящим ``CommandManager`` и обычной полной регистрацией."""
    svc = MockProcessServices(name=SVC_NAME)
    svc._log_debug = svc.log_debug
    svc.command_manager = CommandManager(manager_name="cmd_journal_admin")
    BuiltinCommands(svc).register()
    setattr(svc, DOCUMENT_SINK_ATTR, sink)
    return svc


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


def _refusal(reason: str, three: dict = THREE) -> dict:
    return {"status": "error", "reason": reason, **three}


def _assert_wrong_type_refused(response: dict) -> None:
    """Чужой тип: разбор фреймворка (``success: False``) или ``bad_params`` — но отказ.

    Какая из двух форм, контракт не решает (эскалация в отчёте тестера).
    """
    by_framework = response.get("success") is False
    by_handler = response.get("status") == "error" and response.get("reason") == "bad_params"
    assert by_framework or by_handler, response


def _warnings(svc: MockProcessServices) -> int:
    return sum(1 for entry in svc.logs if entry["level"] == "WARNING")


def _nest(levels: int) -> dict:
    """Цепочка из ``levels`` вложенных dict; самый глубокий — ``{"leaf": "дно"}``."""
    node: dict = {"leaf": "дно"}
    for _ in range(levels - 1):
        node = {"n": node}
    return node


# ---------------------------------------------------------------------------
# journal.journals
# ---------------------------------------------------------------------------


def test_journals_keeps_nested_lists() -> None:
    """Каталог доезжает целиком: списки паспорта и способностей остаются списками."""
    sink = _Sink()
    sink.journals_result = {
        "v": 1,
        **THREE,
        "default_storage": "mem",
        "journals": {
            "alpha": {
                "declared": True,
                # ``deep`` стоит на глубине 4 от корня ответа; dict на 39 разбирается, на 40 — строка.
                "passport": {"columns": ["subject", "level"], "events": ["start"], "deep": _nest(37)},
                "storage": "mem",
                "capabilities": {"filter": ["journal", "seq"], "filter_ops": ["gte", "lt"], "sort": ["pos"]},
                "unknown_keys": ["colour"],
            }
        },
        "storages": {"mem": {"factory": "m:make", "status": "ok", "shared": False}},
    }
    svc = _stand(sink)

    response = _call(svc, "journal.journals", {})

    assert response.get("status") == "ok", response
    assert response["v"] == 1
    assert response["default_storage"] == "mem"
    assert response["storages"] == {"mem": {"factory": "m:make", "status": "ok", "shared": False}}
    info = response["journals"]["alpha"]
    assert info["passport"]["columns"] == ["subject", "level"]
    assert info["passport"]["events"] == ["start"]
    assert info["capabilities"]["filter"] == ["journal", "seq"]
    assert info["capabilities"]["filter_ops"] == ["gte", "lt"]
    assert info["unknown_keys"] == ["colour"]
    node = info["passport"]["deep"]
    for _ in range(35):  # с 4-го уровня ответа на 39-й
        node = node["n"]
    assert isinstance(node, dict), node
    assert node["n"] == "{'leaf': 'дно'}"


# ---------------------------------------------------------------------------
# Три ключа в каждом ответе
# ---------------------------------------------------------------------------

_GOOD_CALLS = (
    ("journal.read", {"journal": "alpha"}),
    ("journal.journals", {}),
    ("journal.flush", {}),
    ("journal.purge", {"journal": "alpha"}),
    ("journal.record", {"journal": "alpha"}),
)


def test_every_answer_carries_process_boot_rev() -> None:
    """``process``, ``boot``, ``config_rev`` — в успехах, во всех отказах и при сбое ``stats``."""
    problems: list[str] = []

    def check(label: str, sink: Any, command: str, data: dict, status: str, reason: str | None, three: dict) -> None:
        response = _call(_stand(sink), command, data)
        got = {key: response.get(key, "<нет ключа>") for key in ("process", "boot", "config_rev")}
        if got != three:
            problems.append(f"{label}: {command} {data!r}: ключи {got}, ожидались {three}")
        if response.get("status") != status:
            problems.append(f"{label}: {command} {data!r}: status {response.get('status')!r}, ожидался {status!r}")
        if reason is not None and response.get("reason") != reason:
            problems.append(f"{label}: {command} {data!r}: reason {response.get('reason')!r}, ожидался {reason!r}")

    for command, data in _GOOD_CALLS:
        check("успех", _Sink(), command, data, "ok", None, THREE)

    check("отказ", _Sink(), "journal.flush", {"timeout": 0}, "error", "bad_params", THREE)
    check("отказ", _Sink(), "journal.purge", {}, "error", "bad_params", THREE)
    check("отказ", _Sink(), "journal.record", {}, "error", "bad_params", THREE)
    check("отказ", _Sink(), "journal.record", {"journal": "nope"}, "error", "undeclared", THREE)
    check("отказ", _Sink(), "journal.record", {"journal": "vault"}, "error", "protected", THREE)

    silent = _Sink()
    silent.seq = 0
    check("отказ", silent, "journal.record", {"journal": "alpha"}, "error", "not_written", THREE)

    bad_page = _Sink()
    bad_page.read_result = ["не", "страница"]
    check("отказ", bad_page, "journal.read", {"journal": "alpha"}, "error", "bad_page", THREE)

    for command, data in _GOOD_CALLS:
        broken = _Sink()
        broken.raises = {"read", "journals", "flush", "purge_expired", "record"}
        check("метод бросил", broken, command, data, "error", "journal_failed", THREE)
        check("стока нет", None, command, data, "error", "journal_not_wired", FALLBACK)
        # ``reason`` для journal.read без ``read`` здесь не судится (расхождение 1.3 и поправки 18).
        reason = None if command == "journal.read" else "unsupported"
        check("метода нет", _PlainSink(), command, data, "error", reason, THREE)

        # Сбой ``stats`` не меняет ``status``.
        raising = _Sink()
        raising.raises = {"stats"}
        check("stats бросил", raising, command, data, "ok", None, FALLBACK)
        not_dict = _Sink()
        not_dict.stats_result = ["не", "словарь"]
        check("stats не dict", not_dict, command, data, "ok", None, FALLBACK)
        not_str = _Sink()
        not_str.stats_result = {"process": 1, "boot": None, "config_rev": ["x"]}
        check("значения не str", not_str, command, data, "ok", None, FALLBACK)
        check("stats нет", _NoStatsSink(), command, data, "ok", None, FALLBACK)

    assert problems == [], "\n".join(problems)


# ---------------------------------------------------------------------------
# journal.flush
# ---------------------------------------------------------------------------


def test_flush_timeout_bounded() -> None:
    """``timeout`` — только ``0 < t <= 5``; без ключа сток получает 2.0."""
    sink = _Sink()
    svc = _stand(sink)

    response = _call(svc, "journal.flush", {})

    assert response == {"status": "ok", "written": 3, "lost": 1, "pending": 0, **THREE}
    assert sink.called("flush") == [(2.0,)]

    for good in (0.001, 1, 4.999, 5, 5.0):
        sink.calls.clear()
        response = _call(svc, "journal.flush", {"timeout": good})
        assert response.get("status") == "ok", (good, response)
        assert sink.called("flush") == [(good,)], good

    sink.calls.clear()
    for bad in (None, 0, 0.0, -1, 5.001, 6, 3600, float("nan"), float("inf")):
        response = _call(svc, "journal.flush", {"timeout": bad})
        assert response == _refusal("bad_params"), (bad, response)
        assert sink.called("flush") == [], bad

    for wrong_type in (True, "2", [2]):
        _assert_wrong_type_refused(_call(svc, "journal.flush", {"timeout": wrong_type}))
        assert sink.called("flush") == [], wrong_type

    assert _call(svc, "journal.flush", {"timeout": 3.0}).get("status") == "ok"
    assert sink.called("flush") == [(3.0,)]


# ---------------------------------------------------------------------------
# journal.purge
# ---------------------------------------------------------------------------


def test_purge_requires_journal_and_passes_it() -> None:
    """Без непустого имени не убирается ничего; имя уходит в ``purge_expired(journal=)``."""
    sink = _Sink()
    svc = _stand(sink)

    for data in ({}, {"journal": ""}, {"journal": None}, {"jurnal": "alpha"}):
        response = _call(svc, "journal.purge", data)
        assert response == _refusal("bad_params"), (data, response)
        assert sink.called("purge_expired") == [], data

    for data in ({"journal": 7}, {"journal": ["alpha"]}, {"journal": True}):
        _assert_wrong_type_refused(_call(svc, "journal.purge", data))
        assert sink.called("purge_expired") == [], data

    response = _call(svc, "journal.purge", {"journal": "alpha"})

    assert response == {"status": "ok", "journal": "alpha", "removed": 3, **THREE}
    assert sink.called("purge_expired") == [(None, "alpha")]  # (now, journal)


# ---------------------------------------------------------------------------
# journal.record
# ---------------------------------------------------------------------------


def test_record_undeclared_and_protected_refused() -> None:
    """Необъявленный и защищённый журнал — отказ без записи; объявленный принят."""
    sink = _Sink()
    svc = _stand(sink)

    for name, reason in (
        ("nope", "undeclared"),  # имени в каталоге нет
        ("ghost", "undeclared"),  # declared ложно
        ("ghost_vault", "undeclared"),  # необъявленность судится раньше защиты
        ("vault", "protected"),
    ):
        response = _call(svc, "journal.record", {"journal": name})
        assert response == _refusal(reason), (name, response)
        assert sink.called("record") == [], name

    for data in (
        {},
        {"journal": ""},
        {"journal": None},
        {"journal": "alpha", "event": None},
        {"journal": "alpha", "summary": None},
    ):
        response = _call(svc, "journal.record", data)
        assert response == _refusal("bad_params"), (data, response)
        assert sink.called("record") == [], data

    for data in ({"journal": 5}, {"journal": "alpha", "event": 5}, {"journal": "alpha", "summary": ["x"]}):
        _assert_wrong_type_refused(_call(svc, "journal.record", data))
        assert sink.called("record") == [], data

    accepted = _call(svc, "journal.record", {"journal": "alpha"})

    assert accepted.get("status") == "ok", accepted
    assert [call[0] for call in sink.called("record")] == ["alpha"]


def test_record_forces_origin_and_names_not_written() -> None:
    """``origin`` всегда ``backend_ctl``; ``record`` вернул 0 — отказ ``not_written``."""
    sink = _Sink()
    svc = _stand(sink)

    response = _call(
        svc,
        "journal.record",
        {"journal": "alpha", "origin": "operator", "author": "mallory", "correlation_id": "c-9"},
    )

    assert response == {"status": "ok", "journal": "alpha", "seq": 7, **THREE}
    assert sink.called("record") == [("alpha", "diag", {"summary": "", "origin": "backend_ctl"})]

    sink.calls.clear()
    response = _call(svc, "journal.record", {"journal": "alpha", "event": "probe", "summary": "ручная проверка"})

    assert response.get("status") == "ok", response
    assert sink.called("record") == [("alpha", "probe", {"summary": "ручная проверка", "origin": "backend_ctl"})]

    sink.seq = 0
    response = _call(svc, "journal.record", {"journal": "alpha"})

    assert response == _refusal("not_written")


# ---------------------------------------------------------------------------
# Отказы: нет стока, нет метода, исключение
# ---------------------------------------------------------------------------

_ADMIN_CALLS = (
    ("journal.journals", {}),
    ("journal.flush", {}),
    ("journal.flush", {"timeout": 0}),  # негодные аргументы: отказ о стоке идёт раньше
    ("journal.purge", {"journal": "alpha"}),
    ("journal.purge", {}),
    ("journal.record", {"journal": "alpha"}),
    ("journal.record", {}),
)

_METHOD_OF = (
    ("journal.journals", {}, "journals"),
    ("journal.flush", {}, "flush"),
    ("journal.purge", {"journal": "alpha"}, "purge_expired"),
    ("journal.record", {"journal": "alpha"}, "record"),
)


def test_missing_sink_and_missing_method_named() -> None:
    """Стока нет — ``journal_not_wired``; нет метода — ``unsupported``."""
    no_sink = _stand(None)
    for command, data in _ADMIN_CALLS:
        response = _call(no_sink, command, data)
        assert response == _refusal("journal_not_wired", FALLBACK), (command, data, response)
    assert _call(no_sink, "journal.read", {"journal": "alpha"}) == _refusal("journal_not_wired", FALLBACK)

    plain = _stand(_PlainSink())
    for command, data in _ADMIN_CALLS:
        response = _call(plain, command, data)
        assert response == _refusal("unsupported"), (command, data, response)

    # Не вызываемый атрибут — тоже «метода нет»; соседние команды при этом работают.
    for command, data, method in _METHOD_OF:
        sink = _Sink()
        setattr(sink, method, "не функция")
        svc = _stand(sink)

        assert _call(svc, command, data) == _refusal("unsupported"), command

        neighbour = "journal.flush" if method != "flush" else "journal.purge"
        assert _call(svc, neighbour, {"journal": "alpha"} if neighbour == "journal.purge" else {})["status"] == "ok"

    full = _stand(_Sink())
    for command, data, _method in _METHOD_OF:
        response = _call(full, command, data)
        assert response.get("status") == "ok", (command, response)


def test_exception_is_named_refusal() -> None:
    """Метод стока бросил — ``journal_failed`` и WARNING; исключение наружу не идёт."""
    for command, data, method in _METHOD_OF:
        sink = _Sink()
        svc = _stand(sink)
        sink.raises = {method}
        warned_before = _warnings(svc)

        response = _call(svc, command, data)

        assert response == _refusal("journal_failed"), (command, response)
        assert _warnings(svc) > warned_before, (command, svc.logs)

        sink.raises = set()
        warned_before = _warnings(svc)
        assert _call(svc, command, data).get("status") == "ok", command
        assert _warnings(svc) == warned_before, (command, svc.logs)

    # Каталог бросил при проверке объявленности: записи нет.
    sink = _Sink()
    svc = _stand(sink)
    sink.raises = {"journals"}
    warned_before = _warnings(svc)

    assert _call(svc, "journal.record", {"journal": "alpha"}) == _refusal("journal_failed")
    assert sink.called("record") == []
    assert _warnings(svc) > warned_before, svc.logs

    for result in (None, ["не", "словарь"], "каталог"):
        sink = _Sink()
        sink.journals_result = result
        response = _call(_stand(sink), "journal.journals", {})
        assert response == _refusal("journal_failed"), (result, response)


# ---------------------------------------------------------------------------
# След в audit
# ---------------------------------------------------------------------------


def test_mutating_commands_write_audit_each_call() -> None:
    """``purge`` и ``record`` пишут в ``audit`` на каждый вызов, без схлопывания."""
    sink = _Sink()
    svc = _stand(sink)
    audit = process_observability_layers(svc).audit
    documents: list[dict] = []
    audit.sink = documents.append

    def trail() -> list[dict]:
        return audit.entries(action="journal")

    def documents_of_audit() -> int:
        return sum(1 for document in documents if document.get("kind") == "audit")

    def twice(command: str, key: str, reason: str | None) -> None:
        """Два одинаковых вызова — две записи кольца и два документа."""
        before, documents_before = len(trail()), documents_of_audit()
        for _ in range(2):
            response = _call(svc, command, {"journal": key})
            assert response.get("reason") == reason, (command, key, response)
            assert response.get("status") == ("ok" if reason is None else "error"), (command, key, response)
        added = trail()[before:]
        assert len(added) == 2, (command, key, reason, trail())
        for entry in added:
            got = {name: entry.get(name) for name in ("action", "origin", "key", "ok", "error", "op")}
            assert got == {
                "action": "journal",
                "origin": f"command:{command}",
                "key": key,
                "ok": reason is None,
                "error": reason,
                "op": command,
            }
            assert "action_unknown" not in entry, entry
        assert documents_of_audit() - documents_before == 2, (command, key, reason, documents)

    twice("journal.purge", "alpha", None)
    twice("journal.record", "alpha", None)
    twice("journal.record", "nope", "undeclared")
    twice("journal.record", "vault", "protected")
    sink.seq = 0
    twice("journal.record", "alpha", "not_written")
    sink.seq = 7
    sink.raises = {"record", "purge_expired"}
    twice("journal.record", "alpha", "journal_failed")
    twice("journal.purge", "alpha", "journal_failed")
    sink.raises = set()

    # Без следа: чтение и flush, негодные аргументы, нет стока, нет метода.
    count, documents_count = len(trail()), documents_of_audit()
    for command, data in (("journal.read", {"journal": "alpha"}), ("journal.journals", {}), ("journal.flush", {})):
        assert _call(svc, command, data).get("status") == "ok", command
    for command, data in (
        ("journal.purge", {}),
        ("journal.record", {}),
        ("journal.record", {"journal": "alpha", "event": None}),
    ):
        assert _call(svc, command, data).get("reason") == "bad_params", (command, data)
    _assert_wrong_type_refused(_call(svc, "journal.purge", {"journal": 7}))
    for absent, reason in ((None, "journal_not_wired"), (_PlainSink(), "unsupported")):
        setattr(svc, DOCUMENT_SINK_ATTR, absent)
        for command in ("journal.purge", "journal.record"):
            assert _call(svc, command, {"journal": "alpha"}).get("reason") == reason, command
    assert len(trail()) == count, trail()
    assert documents_of_audit() == documents_count, documents

    setattr(svc, DOCUMENT_SINK_ATTR, sink)
    assert _call(svc, "journal.purge", {"journal": "alpha"}).get("status") == "ok"
    assert len(trail()) == count + 1
