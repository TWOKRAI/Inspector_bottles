"""Слепые приёмочные тесты задачи 1.3f: неизвестная команда в журнале.

Написаны ДО реализации по ``tasks/1.3f.md`` (REDS 4-10) и ``contract-v1.md`` «Дополнения
поправки 86», «Неизвестная команда». ``CommandManager`` и ``Journal`` настоящие; журнал
собирает ``make_journal_sink``, хранилище в памяти. Ожидаемые значения - литералы.
Наблюдается только внешнее: записи из ``journal.read``, ``stats()``, ``publish_policy``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.keyed_executor import KeyedExecutor
from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal

MEMORY_FACTORY = "Services.journal.memory_storage:make"
SINK_FACTORY = "Services.journal.wiring:make_journal_sink"
# Форма журнала приложения из контракта: queued, отказы схлопываются.
PASSPORT = {"delivery": "queued", "collapse_events": ["refuse"]}
ROUTES = {"default": "refusals", "unknown": "unknown_cmds"}


def _bounded(call: Callable[[], Any], timeout: float = 10.0) -> Any:
    """Вызвать в daemon-потоке со сроком: зависший вызов - красный тест, а не зависший прогон."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as exc:  # noqa: BLE001 - переносится в поток теста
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

    def build(commands: dict, passports: dict | None = None) -> tuple[CommandManager, Any]:
        if passports is None:
            passports = {"refusals": dict(PASSPORT), "unknown_cmds": dict(PASSPORT)}
        journal = make_journal_sink(
            {
                "default_storage": "mem",
                "storages": {"mem": {"factory": MEMORY_FACTORY, "config": {}}},
                "journals": passports,
                "commands": commands,
            }
        )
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


def _unknown(cm: CommandManager, name: str, **message: Any) -> None:
    """Вызвать команду без обработчика и убедиться, что ответ - «нет обработчика»."""
    response = _bounded(lambda: cm.handle_command({"command": name, **message}))
    assert response == {"status": "error", "reason": f"No handler for key '{name}'"}


def _records(journal: Any, name: str, **query: Any) -> list[dict]:
    outcome = _bounded(lambda: journal.flush(timeout=5.0))
    assert outcome["pending"] == 0, outcome
    page = _bounded(lambda: journal.read({"journal": name, **query}))
    assert page["error"] is None, page
    return page["records"]


def _picked(records: list[dict], *keys: str) -> list[dict]:
    return [{key: record[key] for key in keys} for record in records]


def _counter(journal: Any, key: str) -> Any:
    return _bounded(journal.stats)[key]


# ---------------------------------------------------------------------------


def test_unknown_row_found_by_reason_code(stand) -> None:
    """RED 4: одна строка в журнале неизвестных; объект - в ``data``, не в колонке."""
    cm, journal = stand(dict(ROUTES))

    _unknown(cm, "stand_no_such_command", sender="backend_ctl", data={"subject": "bottle-7", "secret": "не пишется"})

    records = _records(journal, "unknown_cmds", where={"reason_code": "unknown_command"})
    assert _picked(records, "event", "op", "reason_code", "origin", "subject", "repeats", "data") == [
        {
            "event": "refuse",
            "op": "stand_no_such_command",
            "reason_code": "unknown_command",
            "origin": "system",
            "subject": "",
            "repeats": 1,
            "data": {"refused_by": "unknown_command", "subject": "bottle-7"},
        }
    ]
    assert _records(journal, "refusals") == []
    assert _counter(journal, "command_route_bad") == 0
    assert _counter(journal, "command_route_off") == 0
    assert _counter(journal, "command_untagged") == 0


def test_repeats_collapse_regardless_of_subject(stand) -> None:
    """RED 5: объект в ключ серии не идёт - 5 вызовов дают первую запись и сводку на 4."""
    cm, journal = stand(dict(ROUTES))

    for index in range(5):
        _unknown(cm, "no.such", sender="s1", data={"subject": f"s{index}"})

    records = _records(journal, "unknown_cmds")
    assert [record["repeats"] for record in records] == [1, 4]
    assert [record["op"] for record in records] == ["no.such", "no.such"]
    assert [record["subject"] for record in records] == ["", ""]
    assert records[0]["data"] == {"refused_by": "unknown_command", "subject": "s0"}


@pytest.mark.parametrize(
    ("commands", "bad"),
    [
        ({"default": "refusals"}, 0),
        ({"default": "refusals", "unknown": ""}, 0),
        ({"default": "refusals", "unknown": 5}, 1),
    ],
    ids=["no_key", "empty_string", "not_str"],
)
def test_without_unknown_key_goes_to_default(stand, commands: dict, bad: int) -> None:
    """RED 6: нет ключа, пустой или не ``str`` - запись идёт в ``default``; не ``str`` - брак."""
    cm, journal = stand(commands)

    _unknown(cm, "no.such", sender="s1")

    assert _picked(_records(journal, "refusals"), "op", "reason_code", "origin") == [
        {"op": "no.such", "reason_code": "unknown_command", "origin": "system"}
    ]
    assert _records(journal, "unknown_cmds") == []
    assert _counter(journal, "command_route_bad") == bad


def test_flood_keeps_real_refusals(stand) -> None:
    """RED 7: 10 000 разных неизвестных не вытесняют настоящий отказ; их журнал держит потолок."""
    cm, journal = stand(
        dict(ROUTES),
        {
            "refusals": {**PASSPORT, "queue": 20000},
            "unknown_cmds": {**PASSPORT, "queue": 20000, "cap_rows": 100},
        },
    )

    # Настоящий отказ известной команды: до обработчика, key_missing.
    workers = WorkerManager("wm-command-unknown")
    workers.initialize()
    executor = KeyedExecutor("unknown-flood", worker_manager=workers)
    try:
        assert cm.register_command("recipe.apply", lambda data: {"status": "ok"}, executor=executor, key_from="robot")
        refusal = _bounded(
            lambda: cm.handle_command({"command": "recipe.apply", "data": {"subject": "bottle-7"}, "sender": "gui"})
        )
        assert refusal == {"success": False, "error": "key_missing", "command": "recipe.apply"}

        def flood() -> None:
            for index in range(10000):
                cm.handle_command({"command": f"no.such.{index}", "sender": "noise"})

        _bounded(flood, timeout=60.0)
        assert _bounded(lambda: journal.flush(timeout=30.0), timeout=40.0)["pending"] == 0
        flooded = _bounded(journal.stats)["journals"]["unknown_cmds"]
        assert (flooded["written"], flooded["dropped_queue"]) == (10000, 0)

        _bounded(journal.purge_expired, timeout=30.0)

        page = _bounded(lambda: journal.read({"journal": "unknown_cmds", "limit": 1000}))
        assert page["error"] is None, page
        assert (len(page["records"]), page["has_more"]) == (100, False)
        assert page["records"][-1]["op"] == "no.such.9999"
        assert _picked(_records(journal, "refusals"), "op", "reason_code", "origin", "subject", "data") == [
            {
                "op": "recipe.apply",
                "reason_code": "key_missing",
                "origin": "system",
                "subject": "bottle-7",
                "data": {"refused_by": "key_missing"},
            }
        ]
    finally:
        _bounded(executor.request_stop)
        _bounded(workers.shutdown)


def test_long_name_and_sender_cut_to_128(stand) -> None:
    """RED 8: имя, отправитель и объект режутся до 128; ``name_len`` - только при имени длиннее 128."""
    cm, journal = stand(dict(ROUTES))

    _unknown(cm, "n" * 100000, sender="o" * 50000, data={"subject": "s" * 300})
    _unknown(cm, "b" * 128, sender="p" * 128)
    _unknown(cm, "c" * 129, sender="q" * 129)

    assert _picked(_records(journal, "unknown_cmds"), "op", "author", "data") == [
        {
            "op": "n" * 128,
            "author": "o" * 128,
            "data": {"refused_by": "unknown_command", "subject": "s" * 128, "name_len": 100000},
        },
        {"op": "b" * 128, "author": "p" * 128, "data": {"refused_by": "unknown_command"}},
        {"op": "c" * 128, "author": "q" * 128, "data": {"refused_by": "unknown_command", "name_len": 129}},
    ]


def test_route_false_silences_one_name(stand) -> None:
    """RED 9: ``routes[имя] = false`` глушит одно имя; соседнее идёт в журнал неизвестных."""
    cm, journal = stand({**ROUTES, "routes": {"routing.refresh": False}})

    _unknown(cm, "routing.refresh")

    assert _records(journal, "unknown_cmds") == []
    assert _records(journal, "refusals") == []
    assert _counter(journal, "command_route_off") == 1

    _unknown(cm, "config.reload")

    assert [record["op"] for record in _records(journal, "unknown_cmds")] == ["config.reload"]
    assert _records(journal, "refusals") == []
    assert _counter(journal, "command_route_off") == 1


def test_policy_names_unknown_target(tmp_path, monkeypatch) -> None:
    """RED 10: ``publish_policy`` проверяет и цель ``commands.unknown``."""
    from Services.journal import policy

    monkeypatch.chdir(tmp_path)

    def publish(target: str, journals: dict) -> dict:
        config = {"storages": {}, "journals": journals, "commands": {"unknown": target}}
        return _bounded(lambda: policy.publish_policy({"factory": SINK_FACTORY, "config": config}))

    assert publish("nowhere", {}) == {"published": [], "failed": {}, "bad_routes": ["nowhere"]}
    # Не queued - тоже негодная цель; объявленная queued - годная.
    assert publish("s", {"s": {"delivery": "sync"}})["bad_routes"] == ["s"]
    assert publish("q", {"q": {"delivery": "queued"}})["bad_routes"] == []


# -- сверх списка REDS: строки контракта, у которых в REDS нет своего теста ----


def test_record_without_sender_or_usable_subject(stand) -> None:
    """Контракт «Запись»: без отправителя - ``system``; объект не непустая ``str`` - ключа нет."""
    cm, journal = stand(dict(ROUTES))

    _unknown(cm, "a.no_data")
    _unknown(cm, "b.empty_subject", sender="", data={"subject": ""})
    _unknown(cm, "c.int_subject", sender=42, data={"subject": 7})
    _unknown(cm, "d.list_data", data=["subject"])

    assert _picked(_records(journal, "unknown_cmds"), "op", "origin", "subject", "data") == [
        {"op": op, "origin": "system", "subject": "", "data": {"refused_by": "unknown_command"}}
        for op in ("a.no_data", "b.empty_subject", "c.int_subject", "d.list_data")
    ]


def test_named_route_beats_unknown_key(stand) -> None:
    """Контракт «порядок выбора цели»: ``routes[имя]`` раньше ``commands.unknown``."""
    cm, journal = stand(
        {**ROUTES, "routes": {"named.cmd": "named", "muted.cmd": ""}},
        {"refusals": dict(PASSPORT), "unknown_cmds": dict(PASSPORT), "named": dict(PASSPORT)},
    )

    for name in ("named.cmd", "muted.cmd", "other.cmd"):
        _unknown(cm, name)

    assert [record["op"] for record in _records(journal, "named")] == ["named.cmd"]
    assert [record["op"] for record in _records(journal, "unknown_cmds")] == ["other.cmd"]
    assert _records(journal, "refusals") == []
    assert _counter(journal, "command_route_off") == 1
