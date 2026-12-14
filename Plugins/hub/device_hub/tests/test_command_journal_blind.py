"""Слепая приёмка 4.1: журнал команд хаба приборов (``device_command``). Написана ДО реализации, по критериям приёмки.

Purpose:
    Каждая команда прибора, прошедшая хаб, пишет в журнал ``device_command`` пару ``admit`` -> ``outcome``
    (``outcome.ref_seq == admit.seq``); отказ хаба — одну запись ``refuse``, драйвер не вызван. Тесты читают то,
    что реально легло в журнал (``flush`` + ``read``), и то, что вернул хаб (ответ, счётчики плагина, провод драйвера).

Стенд:
    Настоящие: ``DeviceHubPlugin``, ``CommandManager``, ``ExecutorManager``, ``DeviceManager``, ``Journal``
    (``MemoryStorage``, ``delivery: queued``). Двойники: только драйверы приборов (``_ControlledDriver`` из
    ``test_stop_not_blocked.py``) и один бросающий сток ``_ThrowingSink`` (для отказа самого журнала). Журнал
    подставляется атрибутом ``document_sink`` у ``services`` контекста плагина: у ``MockProcessServices`` он
    ставится в ``__init__`` (то есть и до ``configure``). Любой вызов, который может повиснуть, идёт под
    daemon-дедлайном (``bounded``). Ожидаемые значения — литералы критериев.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

# ruff: noqa: F401, F811  (make_rig / bridge — фикстуры из соседних файлов: ре-импорт и параметр теста)
from __future__ import annotations

__all__ = []

import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.process_module.health.codes import FRAMEWORK_CODES, is_valid_code, merge_codes
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Plugins.hub.device_hub.tests.test_hold_immediate import _close_intake, _rig_with_quiet_robot
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import (
    _ROBOT_DATA_COMMANDS,
    _ROBOT_V1_COMMANDS,
    _ROBOT_V2_COMMANDS,
    _VFD_COMMANDS,
    bounded,
)
from Plugins.hub.device_hub.tests.test_stop_not_blocked import (
    _WAIT_S,
    _Bridge,
    _ControlledDriver,
    _Reply,
    _Rig,
    bridge,
    make_rig,
)
from Services.device_hub.spi import SAFE_STOP_CODES
from Services.journal import make_journal_sink

_JOURNAL = "device_command"
_MEMORY_FACTORY = "Services.journal.memory_storage:make"


# --------------------------------------------------------------------------------------------------
# Журнал и стенд
# --------------------------------------------------------------------------------------------------


def _new_journal(**passport: Any) -> Any:
    """Настоящий ``Journal``: память, журнал ``device_command`` ``queued``; привязан к процессу ``devices``."""
    journal = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": _MEMORY_FACTORY, "config": {}}},
            "journals": {_JOURNAL: {"delivery": "queued", **passport}},
        }
    )
    journal.bind_process("devices")
    return journal


def _attach(monkeypatch: pytest.MonkeyPatch, sink: Any) -> None:
    """``services.document_sink = sink`` у каждого ``MockProcessServices``, созданного после вызова."""
    original = MockProcessServices.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self.document_sink = sink

    monkeypatch.setattr(MockProcessServices, "__init__", init)


@pytest.fixture
def journal(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    sink = _new_journal()
    _attach(monkeypatch, sink)
    yield sink
    sink.close(timeout=2.0)


def _records(sink: Any, subject: str | None = None) -> list[dict]:
    """Записи ``device_command`` по возрастанию ``seq`` после ``flush``; ``subject`` — отбор по прибору."""
    outcome = bounded(lambda: sink.flush(timeout=5.0), 10.0)
    assert outcome["pending"] == 0, outcome
    page = bounded(lambda: sink.read({"journal": _JOURNAL, "limit": 1000}), 10.0)
    assert page["error"] is None, page
    rows = sorted(page["records"], key=lambda row: row["seq"])
    return [row for row in rows if subject is None or row["subject"] == subject]


def _events(rows: list[dict]) -> list[str]:
    return [row["event"] for row in rows]


def _first_admit(sink: Any, subject: str | None = None) -> dict:
    admits = [row for row in _records(sink, subject) if row["event"] == "admit"]
    assert admits, "в журнале нет записи admit"
    return admits[0]


class _Spy(_ControlledDriver):
    """Драйвер-двойник: помнит аргументы ``call``; ``safe_stop`` без действия (``skipped/no_safe_stop``)."""

    pause_action = None

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.args_seen: list[dict] = []

    def call(self, op: str, args: dict) -> dict:
        self.args_seen.append(dict(args))
        return super().call(op, args)

    def safe_stop(self, deadline: float) -> None:
        return None


class _UnconfirmedVfd(_Spy):
    """ПЧ со «стоп не подтверждён»: свойство драйвера, которое читает хаб."""

    stop_unconfirmed = True
    stop_unconfirmed_text = "стоп не подтверждён"


def _rig(make_rig: Callable[..., _Rig], *, robot: type = _Spy, vfd: type = _Spy) -> _Rig:
    rig = make_rig()

    def builder(cls: type) -> Callable[[Any, Any], Any]:
        def build(entry: Any, protocol: Any) -> Any:
            driver = cls(entry, protocol)
            rig.drivers[entry.id] = driver
            return driver

        return build

    rig.factory("robot", builder(robot))
    rig.factory("vfd", builder(vfd))
    return rig


def _send(rig: _Rig, command: str, data: dict | None = None, **message: Any) -> Any:
    """Команда через ``CommandManager.handle_command`` (с полями сообщения ``message``); итог — ответ команды."""
    reply = _Reply()
    envelope = {"command": command, "data": data if data is not None else {}, **message}
    result = bounded(lambda: rig.cm.handle_command(envelope, reply=reply), 8.0)
    if result is DEFERRED:
        return reply.wait()[0]
    return result


def _counters(rig: _Rig) -> tuple[int, int]:
    return rig.plugin._reg.commands_ok, rig.plugin._reg.commands_err


def _wait_until(check: Callable[[], bool], limit_s: float = _WAIT_S) -> bool:
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return check()


# --------------------------------------------------------------------------------------------------
# Допуск и исход
# --------------------------------------------------------------------------------------------------


def test_outcome_refers_admit_seq(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """Команда робота: ``admit``, затем ``outcome done`` с ``ref_seq`` = ``seq`` допуска; ``subject`` — прибор."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")

    _send(rig, "robot_servo", {"device_id": "r1", "on": True})
    rows = _records(journal, "r1")

    assert _events(rows) == ["admit", "outcome"]
    admit, outcome = rows
    assert admit["seq"] > 0
    assert outcome["ref_seq"] == admit["seq"]
    assert outcome["outcome"] == "done"
    assert (admit["op"], outcome["op"]) == ("servo", "servo")
    assert (admit["subject_kind"], outcome["subject_kind"]) == ("device", "device")


def test_vfd_command_journaled_same_path(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """Команда ПЧ: те же две записи, ``subject`` = ПЧ, ``op`` без префикса команды."""
    rig = _rig(make_rig)
    rig.add("v1", "vfd")

    _send(rig, "vfd_stop", {"device_id": "v1"})
    rows = _records(journal, "v1")

    assert _events(rows) == ["admit", "outcome"]
    admit, outcome = rows
    assert outcome["ref_seq"] == admit["seq"] != 0
    assert outcome["outcome"] == "done"
    assert (admit["op"], outcome["op"]) == ("stop", "stop")
    assert (admit["subject_kind"], outcome["subject_kind"]) == ("device", "device")


@pytest.mark.parametrize(
    ("case", "command", "data", "code"),
    [
        ("no_id", "robot_servo", {"on": True}, "device.id_required"),
        ("unknown", "robot_servo", {"device_id": "ghost", "on": True}, "device.not_found"),
        ("kind", "vfd_run", {"device_id": "r1"}, "device.kind_mismatch"),
        ("not_connected", "robot_servo", {"device_id": "r2", "on": True}, "device.not_connected"),
        ("driver_missing", "robot_exchange_log_get", {"device_id": "r3"}, "device.driver_missing"),
    ],
)
def test_refuse_written_before_driver(
    make_rig: Callable[..., _Rig], journal: Any, case: str, command: str, data: dict, code: str
) -> None:
    """Отказ хаба: ровно одна запись ``refuse`` с кодом по таблице, ``admit`` нет, драйвер не вызван."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")
    rig.add("r2", "robot")
    rig.plugin._manager.disconnect("r2")  # прибор есть, связи нет
    rig.upsert("r3", "robot", "delta_v2")  # прибор есть, драйвера нет (не подключали)

    if case == "no_id":
        # без device_id отказ даёт сам CommandManager (key_missing) до обработчика; код хаба — прямой вызов обработчика
        getattr(rig.plugin, f"cmd_{command}")(data)
    else:
        _send(rig, command, data)
    rows = _records(journal)

    assert _events(rows) == ["link", "refuse"], rows
    assert rows[0]["subject"] == "r2"
    assert rows[0]["data"] == {"from": "up", "to": "down"}
    assert rows[1]["reason_code"] == code
    assert rows[1]["op"] == command.split("_", 1)[1]
    assert all(driver.args_seen == [] and driver.wire == [] for driver in rig.drivers.values()), rig.drivers


def test_refuse_preempted_when_pause_closed_intake(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """Пауза закрыла приём: ``robot_jog_hold`` -> одна ``refuse`` ``preempted``, провод робота пуст."""
    rig = _rig_with_quiet_robot(make_rig)
    _close_intake(rig)

    _send(rig, "robot_jog_hold", {"device_id": "r", "dir": 1, "spd": 10})
    rows = _records(journal, "r")

    assert _events(rows) == ["refuse"], rows
    assert rows[0]["reason_code"] == "preempted"
    assert rows[0]["op"] == "jog_hold"
    assert rig.drivers["r"].wire == []


def test_stop_never_refused(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """СТОП при закрытом паузой приёме: дошёл до драйвера и записан парой ``admit``/``outcome``, не отказом."""
    rig = _rig_with_quiet_robot(make_rig)
    _close_intake(rig)

    _send(rig, "robot_stop", {"device_id": "r", "level": "SOFT"})
    rows = _records(journal, "r")

    assert rig.drivers["r"].wire == ["stop"]
    assert _events(rows) == ["admit", "outcome"], rows
    assert rows[1]["ref_seq"] == rows[0]["seq"]


def test_stop_overtakes_queue_as_before(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """«Стоп» обгоняет общую очередь, как до задачи: ждущий ``run`` снят, ``stop`` исполнен и записан."""
    rig = _rig(make_rig)
    a = rig.add("a", "vfd")
    a.arm("get_status", 1.0)
    rig.device("a", "vfd_get_status")
    assert a.entered["get_status"].wait(_WAIT_S)
    run = rig.device("a", "vfd_run")[1]

    assert rig.device("a", "vfd_stop")[0]["status"] == "ok"
    rig.drain_io()

    assert run.wait() == [{"success": False, "error": "preempted"}]
    assert a.wire == ["stop", "get_status", "stop"]
    stops = [row for row in _records(journal, "a") if row["op"] == "stop"]
    assert _events(stops)[:2] == ["admit", "outcome"], stops


def test_repeat_stop_writes_two_pairs(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """СТОП оператора при занятом ключе: две пары записей; у второй (повтор движка) ``data["repeat"]`` истинно."""
    rig = _rig(make_rig)
    a = rig.add("a", "vfd")
    a.arm("run", 0.5)
    rig.device("a", "vfd_run")
    assert a.entered["run"].wait(_WAIT_S)

    rig.device("a", "vfd_stop")
    rig.drain_io()
    assert _wait_until(lambda: a.wire == ["stop", "run", "stop"]), a.wire
    stops = [row for row in _records(journal, "a") if row["op"] == "stop"]

    assert _events(stops) == ["admit", "outcome", "admit", "outcome"], stops
    assert not stops[0]["data"].get("repeat")
    assert not stops[1]["data"].get("repeat")
    assert stops[2]["data"].get("repeat")
    assert stops[3]["data"].get("repeat")
    assert stops[3]["ref_seq"] == stops[2]["seq"]


# --------------------------------------------------------------------------------------------------
# Исход по ответу драйвера и счётчики
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "driver_reply",
    [{"status": "error", "message": "boom"}, {"success": False, "error": "boom"}],
    ids=["status_error", "success_false"],
)
def test_error_status_is_failed_outcome_and_commands_err(
    make_rig: Callable[..., _Rig], journal: Any, driver_reply: dict
) -> None:
    """Ответ драйвера ``status: error`` / ``success: False``: ``outcome failed``, ``commands_err`` +1, ``ok`` стоит."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")
    rig.drivers["r1"].reply = driver_reply
    ok_before, err_before = _counters(rig)

    _send(rig, "robot_servo", {"device_id": "r1", "on": True})
    rows = _records(journal, "r1")

    assert _events(rows) == ["admit", "outcome"]
    assert rows[1]["outcome"] == "failed"
    assert rows[1]["ref_seq"] == rows[0]["seq"]
    assert _counters(rig) == (ok_before, err_before + 1)


def test_reply_without_status_is_success(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """Ответ драйвера без ``status`` — успех: ``outcome done``, ``commands_ok`` +1, ``commands_err`` стоит."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")
    rig.drivers["r1"].reply = {"value": 7}
    ok_before, err_before = _counters(rig)

    _send(rig, "robot_servo", {"device_id": "r1", "on": True})
    rows = _records(journal, "r1")

    assert _events(rows) == ["admit", "outcome"]
    assert rows[1]["outcome"] == "done"
    assert _counters(rig) == (ok_before + 1, err_before)


@pytest.mark.parametrize(
    ("command", "data"),
    [("device_read", {"device_id": "d1", "name": "x"}), ("device_write", {"device_id": "d1", "values": {"x": 1}})],
    ids=["read_register", "write_registers"],
)
def test_register_ops_on_unconnected_device_admit_then_failed(
    make_rig: Callable[..., _Rig], journal: Any, command: str, data: dict
) -> None:
    """``device_read``/``device_write`` по не подключённому прибору: ``admit`` + ``outcome failed``, не ``refuse``."""
    rig = _rig(make_rig)
    rig.upsert("d1", "vfd", "gd20_bridge")  # в реестре, не подключён

    _send(rig, command, data)
    rows = _records(journal, "d1")

    assert _events(rows) == ["admit", "outcome"], rows
    assert rows[1]["outcome"] == "failed"
    assert rows[1]["ref_seq"] == rows[0]["seq"]
    assert rows[0]["op"] == {"device_read": "read_register", "device_write": "write_registers"}[command]
    assert rows[0]["subject_kind"] == "device"


def test_real_vfd_stop_unconfirmed_is_failed_outcome(journal: Any, bridge: _Bridge) -> None:
    """Настоящие драйвер ПЧ и ``ModbusDevice`` (``journal`` строится до ``bridge``): стоп через мост -> failed."""
    ok_before, err_before = _counters(bridge.rig)
    bridge.hold_lock()

    result, _reply = bridge.rig.device("vfd_belt", "vfd_stop")
    bridge.release_lock()
    rows = _records(journal, "vfd_belt")

    assert result["code"] == "stop_unconfirmed"
    assert _events(rows) == ["admit", "outcome"], rows
    assert rows[1]["outcome"] == "failed"
    assert rows[1]["ref_seq"] == rows[0]["seq"]
    assert _counters(bridge.rig) == (ok_before, err_before + 1)


# --------------------------------------------------------------------------------------------------
# Отказ самого журнала, ответ, кто и откуда, job_id, исключения паспорта
# --------------------------------------------------------------------------------------------------


class _ThrowingSink:
    """Сток, бросающий на каждой записи; ``read`` отвечает пустой страницей (``journal_of`` берёт его за журнал)."""

    def read(self, q: dict) -> dict:
        return {"records": [], "error": None}

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(f"журнал отказал: {name}")

        return boom


@pytest.mark.parametrize(
    ("command", "data", "kind", "wire"),
    [
        ("robot_servo", {"on": True}, "robot", ["servo"]),
        ("robot_abort", {"mode": 1}, "robot", ["abort"]),
        ("vfd_stop", {}, "vfd", ["stop"]),
    ],
)
def test_journal_failure_does_not_drop_command(
    make_rig: Callable[..., _Rig],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    data: dict,
    kind: str,
    wire: list[str],
) -> None:
    """Журнал бросает всегда: команда выполнена, ответ прежний без ``journal_*``, ``_journal_errors`` растёт."""
    _attach(monkeypatch, _ThrowingSink())
    rig = _rig(make_rig)
    rig.add("d", kind)
    before = getattr(rig.plugin, "_journal_errors", None)

    answer = _send(rig, command, {"device_id": "d", **data})

    assert answer == {"status": "ok"}
    assert rig.drivers["d"].wire == wire
    assert isinstance(before, int), "у плагина нет счётчика _journal_errors"
    assert rig.plugin._journal_errors > before


def test_journal_seq_and_boot_in_reply(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """Живой журнал: ``journal_seq`` = ``seq`` допуска, ``journal_boot`` — непустая строка; ``seq`` драйвера цел."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")
    rig.drivers["r1"].reply = {"status": "ok", "seq": 424242}

    answer = _send(rig, "robot_servo", {"device_id": "r1", "on": True})
    admit = _first_admit(journal, "r1")

    assert answer["journal_seq"] == admit["seq"]
    assert isinstance(answer["journal_boot"], str) and answer["journal_boot"]
    assert answer["seq"] == 424242


@pytest.mark.parametrize(("command", "kind"), [("robot_abort", "robot"), ("vfd_stop", "vfd")])
def test_stop_reply_carries_journal_seq(make_rig: Callable[..., _Rig], journal: Any, command: str, kind: str) -> None:
    """У ``abort``/``vfd_stop`` в ответе ``journal_seq`` = ``seq`` допуска (``journal_boot`` может отсутствовать)."""
    rig = _rig(make_rig)
    rig.add("d", kind)

    answer = _send(rig, command, {"device_id": "d"})
    admit = _first_admit(journal, "d")

    assert answer["journal_seq"] == admit["seq"]


def test_device_safe_stop_all_reply_carries_journal_seq(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """У ``device_safe_stop_all`` в ответе ``journal_seq`` = ``seq`` допуска."""
    rig = _rig(make_rig)
    rig.add("v1", "vfd")

    answer = _send(rig, "device_safe_stop_all")
    admit = _first_admit(journal)

    assert answer["journal_seq"] == admit["seq"]


@pytest.mark.parametrize(
    ("message", "origin", "author"),
    [
        ({"origin": "gui", "author": "op_ivanov", "sender": "w1"}, "gui", "op_ivanov"),
        ({"origin": "backend_ctl", "sender": "w1"}, "backend_ctl", "w1"),
    ],
    ids=["author_wins", "sender_when_no_author"],
)
def test_origin_author_from_message_not_data(
    make_rig: Callable[..., _Rig], journal: Any, message: dict, origin: str, author: str
) -> None:
    """Вход и отправитель — из сообщения; те же имена в ``data`` команды запись не меняют (обе записи пары)."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")

    _send(rig, "robot_servo", {"device_id": "r1", "on": True, "origin": "spoof", "author": "spoof"}, **message)
    rows = _records(journal, "r1")

    assert _events(rows) == ["admit", "outcome"]
    assert [(row["origin"], row["author"]) for row in rows] == [(origin, author)] * 2


def test_direct_call_origin_is_system(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """Прямой вызов ``cmd_*`` без сообщения: ``origin == "system"``."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")

    rig.cmd("robot_servo", {"device_id": "r1", "on": True})
    rows = _records(journal, "r1")

    assert _events(rows) == ["admit", "outcome"]
    assert [row["origin"] for row in rows] == ["system", "system"]


def test_job_id_in_both_records_and_not_passed_to_driver(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """``job_id="j1"``: ``admit`` и ``outcome`` несут его, драйвер не получил ``job_id`` в аргументах."""
    rig = _rig(make_rig)
    rig.add("r1", "robot")

    _send(rig, "robot_servo", {"device_id": "r1", "on": True, "job_id": "j1"})
    rows = _records(journal, "r1")

    assert _events(rows) == ["admit", "outcome"]
    assert [row["job_id"] for row in rows] == ["j1", "j1"]
    assert rig.drivers["r1"].args_seen == [{"on": True}]


def test_excluded_op_not_written_refuse_is(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """Операция из ``exclude_ops`` паспорта: успешная команда не пишет ничего, а отказ хаба по ней записывается."""
    sink = _new_journal(exclude_ops=["servo"])
    _attach(monkeypatch, sink)
    try:
        rig = _rig(make_rig)
        rig.add("r1", "robot")

        _send(rig, "robot_servo", {"device_id": "r1", "on": True})
        assert rig.drivers["r1"].wire == ["servo"]
        assert _records(sink) == []

        _send(rig, "robot_servo", {"device_id": "ghost", "on": True})
        rows = _records(sink)
        assert _events(rows) == ["refuse"], rows
        assert (rows[0]["op"], rows[0]["reason_code"]) == ("servo", "device.not_found")
    finally:
        sink.close(timeout=2.0)


# --------------------------------------------------------------------------------------------------
# Общие команды: safe_stop_all / park_all
# --------------------------------------------------------------------------------------------------


def _last_outcome(rows: list[dict]) -> dict:
    outcomes = [row for row in rows if row["event"] == "outcome"]
    assert len(outcomes) == 1, rows
    return outcomes[0]


def test_safe_stop_all_unconfirmed_vfd_not_done(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """ПЧ с ``stop_unconfirmed`` истинным: ``outcome failed``, ``reason_code="device.safe_stop.incomplete"``."""
    rig = _rig(make_rig, vfd=_UnconfirmedVfd)
    rig.add("v1", "vfd")

    _send(rig, "device_safe_stop_all")
    rows = _records(journal)

    assert _events(rows) == ["admit", "outcome"]
    outcome = _last_outcome(rows)
    assert outcome["outcome"] == "failed"
    assert outcome["reason_code"] == "device.safe_stop.incomplete"
    assert outcome["ref_seq"] == rows[0]["seq"]
    assert (rows[0]["op"], rows[0]["subject_kind"], rows[0]["subject"]) == ("device_safe_stop_all", "hub", "")


def test_safe_stop_all_confirmed_even_if_skipped_is_done(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """ПЧ подключён, ``stop_unconfirmed`` ложно (в том числе ``skipped/no_safe_stop``): ``outcome done``."""
    rig = _rig(make_rig)
    rig.add("v1", "vfd")

    answer = _send(rig, "device_safe_stop_all")
    outcome = _last_outcome(_records(journal))

    assert answer["devices"]["v1"] == {"status": "skipped", "reason": "no_safe_stop"}
    assert outcome["outcome"] == "done"


def test_safe_stop_all_manager_error_is_failed(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """Любой ``status: error`` ответа менеджера (здесь — негодный ``timeout_s``): ``outcome failed``."""
    rig = _rig(make_rig)
    rig.add("v1", "vfd")

    answer = _send(rig, "device_safe_stop_all", {"timeout_s": 100})
    outcome = _last_outcome(_records(journal))

    assert answer["status"] == "error"
    assert outcome["outcome"] == "failed"


def test_park_all_with_unconfirmed_vfd_only_is_done(make_rig: Callable[..., _Rig], journal: Any) -> None:
    """``robot_park_all`` при ``stop_unconfirmed`` только у ПЧ: ``outcome done`` (роботов нет — ответ ``ok``)."""
    rig = _rig(make_rig, vfd=_UnconfirmedVfd)
    rig.add("v1", "vfd")

    answer = _send(rig, "robot_park_all")
    rows = _records(journal)

    assert answer["status"] == "ok"
    assert _events(rows) == ["admit", "outcome"]
    assert _last_outcome(rows)["outcome"] == "done"
    assert (rows[0]["op"], rows[0]["subject_kind"], rows[0]["subject"]) == ("robot_park_all", "hub", "")


# --------------------------------------------------------------------------------------------------
# Коды и регистрация
# --------------------------------------------------------------------------------------------------

_REASON_CODES = (
    "device.id_required",
    "device.not_found",
    "device.kind_mismatch",
    "device.not_connected",
    "device.driver_missing",
    "device.safe_stop.incomplete",
)


def test_codes_pass_merge_codes() -> None:
    """``HUB_COMMAND_CODES`` есть; ``merge_codes(FRAMEWORK_CODES, SAFE_STOP_CODES, HUB_COMMAND_CODES)`` не бросает."""
    from Plugins.hub.device_hub import plugin as hub_plugin  # noqa: PLC0415

    table = getattr(hub_plugin, "HUB_COMMAND_CODES", None)
    assert isinstance(table, dict), "в Plugins.hub.device_hub.plugin нет словаря HUB_COMMAND_CODES"

    merged = merge_codes(FRAMEWORK_CODES, SAFE_STOP_CODES, table)

    assert all(code in merged and is_valid_code(code) for code in _REASON_CODES), sorted(merged)


_NAMED_TAGGED = (
    "hik_open hik_close hik_get_params hik_set_params hik_release device_read device_write "
    "robot_park_all device_safe_stop_all"
).split()


@pytest.mark.parametrize("name", _ROBOT_V1_COMMANDS + _ROBOT_V2_COMMANDS + _VFD_COMMANDS + _NAMED_TAGGED)
def test_registration_carries_observe_tag_and_full(make_rig: Callable[..., _Rig], name: str) -> None:
    """Команды прибора в регистрации: ``observe_tag == "device_command"`` и ``observe == "full"``."""
    metadata = make_rig().cm.get_command_info(name)["metadata"]

    assert (metadata.get("observe_tag"), metadata.get("observe")) == ("device_command", "full")


@pytest.mark.parametrize("name", _ROBOT_DATA_COMMANDS)
def test_data_route_registration_has_tag_only(make_rig: Callable[..., _Rig], name: str) -> None:
    """``robot_*`` маршрута данных: ``observe_tag`` есть, ``observe`` не задан."""
    metadata = make_rig().cm.get_command_info(name)["metadata"]

    assert metadata.get("observe_tag") == "device_command"
    assert "observe" not in metadata
