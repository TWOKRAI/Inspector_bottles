"""Приёмка задачи 1.3e (слепой RED): маршрут отказов команд по журналам.

Источники: ``plans/2026-11-27_journal-unified-service/tasks/1.3e.md``, ``contract-v1.md``
(«Маршрут отказов команд», «Дополнения поправки 62» — новее). Написано до реализации.
``CommandManager``, ``KeyedExecutor`` и ``Journal`` настоящие; журнал собирает
``make_journal_sink``. Ожидаемые значения — литералы. Наблюдается только то, что видно
снаружи: записи из ``journal.read``, счётчики ``stats()``, ``journals()["commands"]``, лог.

Каждое «записи нет» стоит рядом с положительным контролем «запись есть».
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from types import MappingProxyType
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor
from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

MEMORY_FACTORY = "Services.journal.memory_storage:make"
QUEUED = {"delivery": "queued"}
_ABSENT = object()


def _bounded(call: Callable[[], Any], timeout: float = 10.0) -> Any:
    """Вызвать в daemon-потоке со сроком: зависший вызов — красный тест, а не зависший прогон."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), f"вызов не вернулся за {timeout} с"
    if "error" in box:
        raise box["error"]
    return box["value"]


@pytest.fixture
def stand():
    """``CommandManager`` + ``Journal`` из ``make_journal_sink``, подписанный напрямую."""
    journals: list[Any] = []

    def build(passports: dict, commands: Any = _ABSENT) -> tuple[CommandManager, Any]:
        config = {
            "default_storage": "mem",
            "storages": {"mem": {"factory": MEMORY_FACTORY, "config": {}}},
            "journals": passports,
        }
        if commands is not _ABSENT:
            config["commands"] = commands
        journal = make_journal_sink(config)
        journals.append(journal)
        cm = CommandManager(manager_name="proc_cmd")
        assert cm.initialize()
        cm.add_observer("documents", journal.command_observer)
        return cm, journal

    try:
        yield build
    finally:
        for journal in journals:
            _bounded(journal.close)
        reset_current_journal()


@pytest.fixture(scope="module")
def stopped_executor():
    """Настоящий ``KeyedExecutor`` после ``request_stop``: любой ``submit`` отвечает ``system_stopping``."""
    workers = WorkerManager("wm-command-routes")
    workers.initialize()
    executor = KeyedExecutor("stopped-routes", worker_manager=workers)
    executor.request_stop()
    try:
        yield executor
    finally:
        _bounded(lambda: executor.shutdown(time.monotonic() + 2.0))
        _bounded(workers.shutdown)


def _keyed(cm: CommandManager, executor: Any, *names: str, **metadata: Any) -> None:
    """Команды с исполнителем и ключом ``data["robot"]``: без ключа — отказ ``key_missing``."""
    for name in names:
        assert cm.register_command(
            name, lambda data: {"status": "ok"}, metadata=dict(metadata), executor=executor, key_from="robot"
        )


def _refuse(cm: CommandManager, name: str, data: Any = None, **message: Any) -> None:
    """Отказ ``key_missing`` до обработчика."""
    request = {"command": name, "data": {} if data is None else data, **message}
    response = _bounded(lambda: cm.handle_command(request))
    assert response == {"success": False, "error": "key_missing", "command": name}


def _refuse_stopping(cm: CommandManager, name: str, **message: Any) -> None:
    """Отказ исполнителя ``system_stopping``: ключ есть, исполнитель остановлен."""
    replies: list[Any] = []
    request = {"command": name, "data": {"robot": "r1"}, **message}
    assert _bounded(lambda: cm.handle_command(request, reply=replies.append)) is DEFERRED
    assert [reply["error"] for reply in replies] == ["system_stopping"], replies


def _records(journal: Any, name: str, **query: Any) -> list[dict]:
    outcome = _bounded(lambda: journal.flush(timeout=5.0))
    assert outcome["pending"] == 0, outcome
    page = _bounded(lambda: journal.read({"journal": name, **query}))
    assert page["error"] is None, page
    return page["records"]


def _ops(journal: Any, name: str) -> list[str]:
    return [record["op"] for record in _records(journal, name)]


def _counts(journal: Any) -> dict:
    stats = _bounded(journal.stats)
    return {key: stats.get(key) for key in ("command_untagged", "command_route_off", "command_route_bad")}


def _expected(untagged: int = 0, off: int = 0, bad: int = 0) -> dict:
    return {"command_untagged": untagged, "command_route_off": off, "command_route_bad": bad}


def _catalog(journal: Any) -> Any:
    return _bounded(journal.journals).get("commands")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Строки WARNING сервиса журнала (строки фреймворка о самой команде сюда не входят)."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("Services.journal") and record.levelno == logging.WARNING
    ]


def _journal_log(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("Services.journal"))


# ---------------------------------------------------------------------------


def test_untagged_refusal_goes_to_default_journal(stand, stopped_executor) -> None:
    """``config["commands"]["default"]`` доходит через фабрику шва: отказ без ``tag`` пишется туда."""
    cm, journal = stand({"command_refusal": dict(QUEUED)}, {"default": "command_refusal"})
    _keyed(cm, stopped_executor, "recipe.apply")

    _refuse(cm, "recipe.apply", {"subject": "bottle-7", "secret": "не пишется"}, sender="gui")
    _refuse_stopping(cm, "recipe.apply")

    picked = [
        {key: r[key] for key in ("journal", "event", "op", "reason_code", "origin", "subject", "data")}
        for r in _records(journal, "command_refusal")
    ]
    assert picked == [
        {
            "journal": "command_refusal",
            "event": "refuse",
            "op": "recipe.apply",
            "reason_code": "key_missing",
            "origin": "system",
            "subject": "bottle-7",
            "data": {"refused_by": "key_missing"},
        },
        {
            "journal": "command_refusal",
            "event": "refuse",
            "op": "recipe.apply",
            "reason_code": "system_stopping",
            "origin": "system",
            "subject": "",
            "data": {"refused_by": "system_stopping"},
        },
    ]
    assert _counts(journal) == _expected()


def test_route_beats_tag_and_tag_beats_default(stand, stopped_executor) -> None:
    """``routes`` → ``tag`` → ``default``; негодная и выключенная цель к следующему источнику не переходит."""
    cm, journal = stand(
        {"r": dict(QUEUED), "t": dict(QUEUED), "d": dict(QUEUED), "off": {"delivery": "queued", "enabled": False}},
        {
            "default": "d",
            "routes": {"routed.cmd": "r", "routed.runs": "r", "routed.nobody": "nobody", "routed.off": "off"},
        },
    )
    _keyed(cm, stopped_executor, "routed.cmd", "tagged.cmd", "routed.nobody", "routed.off", observe_tag="t")
    _keyed(cm, stopped_executor, "tag.empty", observe_tag="")
    _keyed(cm, stopped_executor, "tag.none", observe_tag=None)
    _keyed(cm, stopped_executor, "tag.absent")
    _keyed(cm, stopped_executor, "tag.off", observe_tag="off")
    _keyed(cm, stopped_executor, "tag.int", observe_tag=5)
    _keyed(cm, stopped_executor, "tag.nobody", observe_tag="nobody_by_tag")
    ran: list[Any] = []
    assert cm.register_command(
        "routed.runs",
        lambda data: ran.append(data) or {"status": "ok"},
        metadata={"observe": "full", "observe_tag": "t"},
    )

    for name in ("routed.cmd", "tagged.cmd", "tag.empty", "tag.none", "tag.absent"):
        _refuse(cm, name)
    # Фазы received/finished маршрутом не пишутся.
    assert _bounded(lambda: cm.handle_command({"command": "routed.runs", "data": {}})) == {"status": "ok"}
    assert len(ran) == 1

    assert _ops(journal, "r") == ["routed.cmd"]
    assert _ops(journal, "t") == ["tagged.cmd"]
    assert _ops(journal, "d") == ["tag.empty", "tag.none", "tag.absent"]
    assert _counts(journal) == _expected()

    # Выбранная цель выключена: ни записи в следующий источник, ни счётчиков маршрута.
    _refuse(cm, "routed.off")
    _refuse(cm, "tag.off")
    assert _counts(journal) == _expected()
    # Выбранная цель негодна (необъявленный через маршрут и через tag; tag не str): перехода дальше нет.
    _refuse(cm, "routed.nobody")
    _refuse(cm, "tag.int")
    _refuse(cm, "tag.nobody")

    assert _ops(journal, "r") == ["routed.cmd"]
    assert _ops(journal, "t") == ["tagged.cmd"]
    assert _ops(journal, "d") == ["tag.empty", "tag.none", "tag.absent"]
    assert _ops(journal, "off") == []
    assert _counts(journal) == _expected(bad=3)
    stats = _bounded(journal.stats)
    assert stats["journals"]["off"]["disabled"] == 0
    assert (stats["bad_records"], stats["unknown_journal_writes"]) == (0, 0)


def test_route_off_not_written_counted(stand, stopped_executor) -> None:
    """``""`` и ``False`` — «не писать»: ни ``tag``, ни ``default`` не смотрятся, ``command_route_off`` +1."""
    from Services.journal.interfaces import STATS_KEYS

    cm, journal = stand(
        {"t": dict(QUEUED), "d": dict(QUEUED)},
        {"default": "d", "routes": {"off.empty": "", "off.false": False, "off.bare": False}},
    )
    _keyed(cm, stopped_executor, "off.empty", "off.false", "control.tag", observe_tag="t")
    _keyed(cm, stopped_executor, "off.bare", "control.default")

    _refuse(cm, "off.empty")
    _refuse(cm, "off.empty")
    _refuse(cm, "off.false")
    _refuse(cm, "off.bare")
    _refuse(cm, "control.tag")
    _refuse(cm, "control.default")

    assert _ops(journal, "t") == ["control.tag"]
    assert _ops(journal, "d") == ["control.default"]
    assert _counts(journal) == _expected(off=4)
    assert "command_route_off" in STATS_KEYS


def test_bad_target_not_written_counted(stand, stopped_executor, caplog) -> None:
    """Цель необъявлена, ``sync`` или на ``_``: записи нет, ``command_route_bad`` +1, WARNING раз на цель."""
    from Services.journal.interfaces import STATS_KEYS

    caplog.set_level(logging.DEBUG, logger="Services.journal")
    cm, journal = stand(
        {"q": dict(QUEUED), "s": {"delivery": "sync"}, "off": {"delivery": "queued", "enabled": False}},
        {
            "default": "q",
            "routes": {
                "route.nobody": "nobody",
                "route.sync": "s",
                "route.policy": "_policy",
                "route.off": "off",
            },
        },
    )
    # У команд маршрута годный tag и годный default: ни один из них негодную цель не подменяет.
    _keyed(cm, stopped_executor, "route.nobody", "route.sync", "route.policy", "route.off", observe_tag="q")
    _keyed(cm, stopped_executor, "tag.nobody", observe_tag="nobody")
    _keyed(cm, stopped_executor, "tag.sync", observe_tag="s")
    _keyed(cm, stopped_executor, "tag.policy", observe_tag="_policy")
    _keyed(cm, stopped_executor, "tag.int_five", observe_tag=5)
    _keyed(cm, stopped_executor, "tag.int_six", observe_tag=6)
    _keyed(cm, stopped_executor, "control.cmd", observe_tag="q")
    caplog.clear()

    refused = ("route.nobody", "tag.nobody", "route.sync", "tag.sync", "route.policy", "tag.policy")
    for name in refused:
        _refuse(cm, name, {"subject": "SECRET-SUBJECT"}, sender="SECRET-SENDER")
    _refuse(cm, "control.cmd")

    assert _ops(journal, "q") == ["control.cmd"]
    assert _records(journal, "s") == []
    assert _counts(journal) == _expected(bad=6)
    stats = _bounded(journal.stats)
    assert (stats["bad_records"], stats["unknown_journal_writes"], stats["reserved_rejected"]) == (0, 0, 0)
    assert stats["journals"]["s"]["accepted"] == 0
    assert "nobody" not in stats["journals"]
    lines = _warnings(caplog)
    assert len(lines) == 3, lines
    text = _journal_log(caplog)
    for leaked in (*refused, "SECRET-SUBJECT", "SECRET-SENDER"):
        assert leaked not in text, leaked
    assert "command_route_bad" in STATS_KEYS

    # Цель не str: ключ предупреждения — имя типа, значит два разных int дают одну строку.
    caplog.clear()
    _refuse(cm, "tag.int_five")
    _refuse(cm, "tag.int_six")
    assert _counts(journal) == _expected(bad=8)
    assert len(_warnings(caplog)) == 1, _warnings(caplog)

    # Выключенная годная цель — как 1.3c: ничего не растёт.
    _refuse(cm, "route.off")
    assert _counts(journal) == _expected(bad=8)
    assert _bounded(journal.stats)["journals"]["off"]["disabled"] == 0

    # После close правила те же; годная цель даёт rejected_closed.
    _bounded(journal.close)
    _refuse(cm, "route.sync")
    _refuse(cm, "control.cmd")
    assert _counts(journal) == _expected(bad=9)
    assert _bounded(journal.stats)["journals"]["q"]["rejected_closed"] == 1

    # То же правило для цели из default: sync не годится.
    other_cm, other = stand({"q": dict(QUEUED), "s": {"delivery": "sync"}}, {"default": "s"})
    _keyed(other_cm, stopped_executor, "default.sync")
    _keyed(other_cm, stopped_executor, "default.control", observe_tag="q")
    _refuse(other_cm, "default.sync")
    _refuse(other_cm, "default.control")
    assert _ops(other, "q") == ["default.control"]
    assert _records(other, "s") == []
    assert _counts(other) == _expected(bad=1)


def test_bad_route_entry_drops_only_itself(stand, stopped_executor, caplog) -> None:
    """Битая строка ``routes`` выбрасывается одна; в логе нет ни ключей, ни значений."""
    raw = {
        "default": "q",
        "routes": {
            "ok.cmd": "q",
            True: "СЕКРЕТ-A",
            "b.five": 5,
            "b.zero": 0,
            "b.true": True,
            "b.none": None,
            "b.list": ["СЕКРЕТ-B"],
            "": "СЕКРЕТ-C",
        },
    }
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    cm, journal = stand({"q": dict(QUEUED), "t": dict(QUEUED)}, raw)

    assert _counts(journal) == _expected(bad=7)
    assert _catalog(journal) == {"default": "q", "routes": {"ok.cmd": "q"}, "unknown": ""}
    lines = _warnings(caplog)
    assert len(lines) == 7, lines
    text = _journal_log(caplog)
    assert "СЕКРЕТ" not in text
    assert "b.five" not in text

    _keyed(cm, stopped_executor, "ok.cmd", "b.five", observe_tag="t")
    _keyed(cm, stopped_executor, "b.zero", "b.true", "b.none", "b.list")
    for name in ("ok.cmd", "b.five", "b.zero", "b.true", "b.none", "b.list"):
        _refuse(cm, name)

    assert _ops(journal, "q") == ["ok.cmd", "b.zero", "b.true", "b.none", "b.list"]
    assert _ops(journal, "t") == ["b.five"]
    assert _counts(journal) == _expected(bad=7)

    # 0.0 равен False по ==, но «не писать» не означает.
    _, floats = stand({"q": dict(QUEUED)}, {"routes": {"b.float": 0.0}})
    assert _counts(floats) == _expected(bad=1)
    assert _catalog(floats) == {"default": "", "routes": {}, "unknown": ""}

    from Services.journal.command_events import build_routes

    routes = build_routes(raw)
    assert (routes.default, dict(routes.routes), routes.bad) == ("q", {"ok.cmd": "q"}, 7)
    assert isinstance(routes.routes, MappingProxyType)
    with pytest.raises(AttributeError):
        routes.default = "t"


def test_no_commands_section_keeps_1_3c(stand, stopped_executor, caplog) -> None:
    """Секции нет: поведение 1.3c (``command_untagged``), молча, каталог — пустая таблица."""
    from Services.journal.interfaces import JournalSinkConfig

    caplog.set_level(logging.DEBUG, logger="Services.journal")
    cm, journal = stand({"verdict": dict(QUEUED), "command_refusal": dict(QUEUED)})
    assert _warnings(caplog) == []
    _keyed(cm, stopped_executor, "plain.no_tag")
    _keyed(cm, stopped_executor, "control.cmd", observe_tag="verdict")

    _refuse(cm, "plain.no_tag")
    _refuse(cm, "control.cmd")

    assert _ops(journal, "verdict") == ["control.cmd"]
    assert _records(journal, "command_refusal") == []
    assert _counts(journal) == _expected(untagged=1)
    assert _catalog(journal) == {"default": "", "routes": {}, "unknown": ""}
    assert JournalSinkConfig().commands == {}


def test_catalog_shows_effective_routes(stand) -> None:
    """``journals()["commands"]`` — таблица после разбора, свежий обычный ``dict``."""
    _, journal = stand(
        {"command_refusal": dict(QUEUED), "verdict": dict(QUEUED)},
        {"default": "command_refusal", "routes": {"a.b": "verdict", "c.d": False}},
    )
    expected = {"default": "command_refusal", "routes": {"a.b": "verdict", "c.d": ""}, "unknown": ""}

    first = _catalog(journal)
    assert first == expected
    assert type(first) is dict
    assert type(first["routes"]) is dict

    # Правка ответа вызывающим действующую таблицу не меняет.
    first["routes"]["a.b"] = "подмена"
    first["default"] = "подмена"
    assert _catalog(journal) == expected

    # Негодные при отказе цели показываются как разобраны и при сборке не считаются.
    _, unfit = stand({"s": {"delivery": "sync"}}, {"default": "nobody", "routes": {"x.y": "_policy", "z.w": "s"}})
    assert _catalog(unfit) == {"default": "nobody", "routes": {"x.y": "_policy", "z.w": "s"}, "unknown": ""}
    assert _counts(unfit) == _expected()


@pytest.mark.parametrize(
    ("commands", "bad", "warnings", "type_name", "absent"),
    [
        ({"default": 5, "routes": [], "defualt": "q"}, 3, 3, "", "defualt"),
        ({True: 1}, 1, 1, "bool", ""),
        ({"default": None, "routes": None}, 2, 2, "NoneType", ""),
        ({}, 0, 0, "", ""),
        ("СЕКРЕТ", 0, 1, "str", "СЕКРЕТ"),
        (None, 0, 1, "NoneType", ""),
        (["СЕКРЕТ"], 0, 1, "list", "СЕКРЕТ"),
    ],
    ids=["three_bad_keys", "bool_key", "none_values", "empty_dict", "str_section", "none_section", "list_section"],
)
def test_bad_section_shapes(
    stand, stopped_executor, caplog, commands: Any, bad: int, warnings: int, type_name: str, absent: str
) -> None:
    """Кривая секция: журнал построен и пишет, таблица пуста, в логе типы, а не значения."""
    caplog.set_level(logging.DEBUG, logger="Services.journal")
    cm, journal = stand({"q": dict(QUEUED)}, commands)

    assert _counts(journal) == _expected(bad=bad)
    assert _catalog(journal) == {"default": "", "routes": {}, "unknown": ""}
    lines = _warnings(caplog)
    assert len(lines) == warnings, lines
    if type_name:
        assert any(type_name in line for line in lines), lines
    if absent:
        assert absent not in _journal_log(caplog)

    _keyed(cm, stopped_executor, "control.cmd", observe_tag="q")
    _refuse(cm, "control.cmd")
    assert _ops(journal, "q") == ["control.cmd"]


def test_filter_refusals_by_op_and_reason(stand, stopped_executor) -> None:
    """Журнал по умолчанию отбирается ``where`` по ``op`` и по ``reason_code``."""
    cm, journal = stand({"command_refusal": dict(QUEUED)}, {"default": "command_refusal"})
    _keyed(cm, stopped_executor, "a.one", "b.two")

    _refuse(cm, "a.one")
    _refuse(cm, "b.two")
    _refuse_stopping(cm, "a.one")
    _refuse_stopping(cm, "b.two")

    def picked(**where: str) -> list[tuple[str, str]]:
        return [(r["op"], r["reason_code"]) for r in _records(journal, "command_refusal", where=where)]

    assert picked(op="a.one") == [("a.one", "key_missing"), ("a.one", "system_stopping")]
    assert picked(reason_code="system_stopping") == [("a.one", "system_stopping"), ("b.two", "system_stopping")]
    assert picked(op="b.two", reason_code="key_missing") == [("b.two", "key_missing")]
    assert picked(op="нет.такой") == []
