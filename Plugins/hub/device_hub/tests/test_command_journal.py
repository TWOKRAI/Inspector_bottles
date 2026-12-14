"""Тесты автора 4.1: гонки и устойчивость журнала команд хаба (``device_command``).

Purpose:
    Пара «вход, отправитель» живёт на потоке обработчика и не доживает до следующей команды; повтор СТОП даёт вторую
    пару; выключенный наблюдатель — ``origin == "system"``; ``journal_boot`` не кэшируется пустым; бросающий журнал не
    роняет ни команду, ни «Стоп», а одно предупреждение приходит один раз. Ожидания — литералы.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

# ruff: noqa: F401, F811  (make_rig — фикстура из соседнего файла: ре-импорт и параметр теста)
from __future__ import annotations

__all__ = []

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.process_module.managers.observability_wiring import _document_observer
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Plugins.hub.device_hub.plugin import HUB_COMMAND_CODES, DeviceHubPlugin, _origin_observer
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import bounded
from Plugins.hub.device_hub.tests.test_stop_not_blocked import _WAIT_S, _Reply, _Rig, make_rig
from Services.journal import make_journal_sink

_MEMORY_FACTORY = "Services.journal.memory_storage:make"


class _Journal:
    """Журнал-двойник: ``record`` складывает вызовы и отдаёт ``seq`` с 1; ``boot`` берётся из очереди ответов."""

    def __init__(
        self, boots: list[str], *, delivery: str = "queued", record_sleep: float = 0.0, passport_fails: bool = False
    ) -> None:
        self.delivery = delivery
        self.record_sleep = record_sleep
        self.passport_fails = passport_fails
        self.guard = threading.Lock()
        self.rows: list[tuple[str, dict]] = []
        self.boots = list(boots)
        self.journals_calls = 0

    def record(self, journal: str, event: str, /, **fields: Any) -> int:
        time.sleep(self.record_sleep)  # медленная синхронная запись (доставка не queued)
        with self.guard:
            self.rows.append((event, fields))
            return len(self.rows)

    def read(self, q: dict) -> dict:
        return {"records": [], "error": None}

    def passport(self, journal: str) -> dict:
        if self.passport_fails:
            raise RuntimeError("паспорт не читается")
        return {"delivery": self.delivery}

    def journals(self, q: dict | None = None, /) -> dict:
        with self.guard:
            self.journals_calls += 1
            return {"boot": self.boots.pop(0) if self.boots else self.boots_last()}

    def boots_last(self) -> str:
        return "b-last"


def _attach(monkeypatch: pytest.MonkeyPatch, sink: Any) -> None:
    """``services.document_sink = sink`` у каждого ``MockProcessServices``, созданного после вызова."""
    original = MockProcessServices.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        self.document_sink = sink

    monkeypatch.setattr(MockProcessServices, "__init__", init)


def _real_journal(monkeypatch: pytest.MonkeyPatch) -> Any:
    sink = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": _MEMORY_FACTORY, "config": {}}},
            "journals": {"device_command": {"delivery": "queued"}},
        }
    )
    sink.bind_process("devices")
    _attach(monkeypatch, sink)
    return sink


def _rows(sink: Any) -> list[dict]:
    assert bounded(lambda: sink.flush(timeout=5.0), 10.0)["pending"] == 0
    page = bounded(lambda: sink.read({"journal": "device_command", "limit": 1000}), 10.0)
    return sorted(page["records"], key=lambda row: row["seq"])


def _rig(make_rig: Callable[..., _Rig]) -> _Rig:
    rig = make_rig()
    rig.factory("robot", rig._build)
    rig.factory("vfd", rig._build)
    return rig


def _send(rig: _Rig, command: str, data: dict | None = None, **message: Any) -> Any:
    reply = _Reply()
    envelope = {"command": command, "data": data if data is not None else {}, **message}
    result = bounded(lambda: rig.cm.handle_command(envelope, reply=reply), 8.0)
    return reply.wait()[0] if result is DEFERRED else result


def test_two_threads_with_different_origin_each_keep_their_own(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Две нити одновременно, у каждой свой ``origin``: запись каждой несёт своё, чужое не подмешивается."""
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        rig.add("r1", "robot")
        rig.add("r2", "robot")
        for dev in ("r1", "r2"):
            rig.drivers[dev].arm("servo", 0.2)  # окно, в котором обе команды идут одновременно
        start = threading.Barrier(2)
        sent = [("r1", "gui", "op_a"), ("r2", "backend_ctl", "op_b")]

        def run(dev: str, origin: str, author: str) -> None:
            start.wait(5.0)
            _send(rig, "robot_servo", {"device_id": dev, "on": True}, origin=origin, sender=author)

        threads = [threading.Thread(target=run, args=item, daemon=True) for item in sent]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10.0)
        assert not any(thread.is_alive() for thread in threads)

        rows = _rows(sink)
        got = sorted((row["subject"], row["event"], row["origin"], row["author"]) for row in rows)
        assert got == [
            ("r1", "admit", "gui", "op_a"),
            ("r1", "outcome", "gui", "op_a"),
            ("r2", "admit", "backend_ctl", "op_b"),
            ("r2", "outcome", "backend_ctl", "op_b"),
        ]
    finally:
        sink.close(timeout=2.0)


def test_command_without_received_after_command_with_received_is_system(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """На одном потоке: команда с ``received`` (``gui``), затем команда без него -> вторая ``origin == "system"``."""
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        rig.add("r1", "robot")

        def two_commands() -> None:
            _origin_observer(
                "received", {"tag": "device_command", "origin": "gui", "sender": "op", "preempt_repeat": False}
            )
            rig.plugin.cmd_robot_servo({"device_id": "r1", "on": True})  # забирает пару первой строкой
            rig.plugin.cmd_robot_servo({"device_id": "r1", "on": False})  # received не было

        bounded(two_commands, 8.0)
        rows = [row for row in _rows(sink) if row["event"] == "admit"]

        assert [(row["origin"], row["author"]) for row in rows] == [("gui", "op"), ("system", "")]
    finally:
        sink.close(timeout=2.0)


def test_pair_is_taken_even_when_command_is_refused_early(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ранний отказ (чужой ``kind``) тоже забирает пару: следующая команда потока её не наследует."""
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        rig.add("r1", "robot")

        def commands() -> None:
            _origin_observer("received", {"tag": "device_command", "origin": "gui", "sender": "op"})
            rig.plugin.cmd_vfd_run({"device_id": "r1"})  # kind_mismatch: refuse, драйвер не вызван
            rig.plugin.cmd_robot_servo({"device_id": "r1", "on": True})

        bounded(commands, 8.0)
        rows = _rows(sink)

        assert [(row["event"], row["origin"]) for row in rows] == [
            ("refuse", "gui"),
            ("admit", "system"),
            ("outcome", "system"),
        ]
    finally:
        sink.close(timeout=2.0)


def test_repeat_stop_writes_two_pairs_second_marked(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """СТОП при занятом ключе: две пары, у второй и ``admit``, и ``outcome`` с ``data["repeat"]``."""
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        a = rig.add("a", "vfd")
        a.arm("run", 0.5)
        rig.device("a", "vfd_run")
        assert a.entered["run"].wait(_WAIT_S)

        rig.device("a", "vfd_stop")
        rig.drain_io()
        deadline = time.monotonic() + _WAIT_S
        while a.wire != ["stop", "run", "stop"] and time.monotonic() < deadline:
            time.sleep(0.02)
        stops = [row for row in _rows(sink) if row["op"] == "stop"]

        assert [row["event"] for row in stops] == ["admit", "outcome", "admit", "outcome"]
        assert [bool(row["data"].get("repeat")) for row in stops] == [False, False, True, True]
    finally:
        sink.close(timeout=2.0)


def test_observers_disabled_gives_system_origin(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """``set_observers_enabled(False)``: ``received`` не приходит, запись команды с ``origin: gui`` — ``system``."""
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        rig.add("r1", "robot")
        rig.cm.set_observers_enabled(False)

        _send(rig, "robot_servo", {"device_id": "r1", "on": True}, origin="gui", sender="op")
        rows = _rows(sink)

        assert [(row["event"], row["origin"], row["author"]) for row in rows] == [
            ("admit", "system", ""),
            ("outcome", "system", ""),
        ]
    finally:
        sink.close(timeout=2.0)


def test_journal_boot_not_cached_when_empty(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """Пустой ``boot`` не кэшируется: ключа нет, ``journals()`` зовётся снова; непустой — кэш, больше не зовётся."""
    journal = _Journal(boots=["", "b1"])
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    rig.add("r1", "robot")

    first = _send(rig, "robot_servo", {"device_id": "r1", "on": True})
    second = _send(rig, "robot_servo", {"device_id": "r1", "on": True})
    third = _send(rig, "robot_servo", {"device_id": "r1", "on": True})

    assert "journal_boot" not in first
    assert (second["journal_boot"], third["journal_boot"]) == ("b1", "b1")
    assert journal.journals_calls == 2


def test_stop_class_does_not_call_journals(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """У стоп-класса ``journals()`` не зовётся (кэша нет — ключа нет); у обычной команды зовётся."""
    journal = _Journal(boots=["b1"])
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    rig.add("v1", "vfd")

    stop = _send(rig, "vfd_stop", {"device_id": "v1"})
    assert journal.journals_calls == 0
    assert "journal_boot" not in stop and stop["journal_seq"] == 1

    run = _send(rig, "vfd_run", {"device_id": "v1"})
    assert run["journal_boot"] == "b1"


class _Throwing:
    """Журнал, бросающий на каждом вызове (``read`` отвечает пустой страницей: ``journal_of`` берёт его за журнал)."""

    def read(self, q: dict) -> dict:
        return {"records": [], "error": None}

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(f"журнал отказал: {name}")

        return boom


@pytest.mark.parametrize("command", ["device_safe_stop_all", "robot_park_all"])
def test_throwing_journal_does_not_stop_multi_device_stop(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """Журнал бросает: общий «Стоп» исполнен, ответ без ``journal_*``, ошибки считаются, WARNING один."""
    _attach(monkeypatch, _Throwing())
    rig = _rig(make_rig)
    rig.add("v1", "vfd")  # роботов нет: park_all отвечает ok, а двойники не мешают проверке журнала

    first = _send(rig, command)
    second = _send(rig, command)

    assert first["status"] == "ok" and second["status"] == "ok"
    assert not any(key.startswith("journal_") for key in first)
    assert rig.plugin._journal_errors >= 2
    assert len(rig.lines.matching("WARNING", "журнал команд отказал")) == 1


def test_hub_command_codes_are_valid_literals() -> None:
    """Таблица кодов хаба: ровно восемь литералов (в том числе приборный ``stop_unconfirmed``)."""
    assert sorted(HUB_COMMAND_CODES) == [
        "device.call_failed",
        "device.driver_missing",
        "device.id_required",
        "device.kind_mismatch",
        "device.not_connected",
        "device.not_found",
        "device.safe_stop.incomplete",
        "stop_unconfirmed",
    ]


def test_admit_is_in_journal_before_driver_call(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """Драйвер внутри ``call`` уже видит ``admit`` этой команды в журнале и ещё не видит ``outcome``."""
    journal = _Journal(boots=["b1"])
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    driver = rig.add("r1", "robot")
    seen: list[tuple[bool, bool]] = []
    original = driver.call

    def spy(op: str, args: dict) -> dict:
        with journal.guard:
            events = [event for event, _fields in journal.rows]
        seen.append(("admit" in events, "outcome" in events))
        return original(op, args)

    driver.call = spy  # type: ignore[method-assign]

    answer = _send(rig, "robot_servo", {"device_id": "r1", "on": True})

    assert seen == [(True, False)]
    assert [event for event, _fields in journal.rows] == ["admit", "outcome"]
    assert answer["journal_seq"] == 1


def test_origin_pairs_of_interleaved_threads_do_not_mix() -> None:
    """Нить A ставит пару (``gui``), нить B ставит свою (``api``) ПОСЛЕ неё; потом каждая забирает: каждая — свою."""
    a_set, b_set, a_done = threading.Event(), threading.Event(), threading.Event()
    taken: dict[str, tuple[str, str, bool]] = {}

    def thread_a() -> None:
        _origin_observer("received", {"tag": "device_command", "origin": "gui", "sender": "op_a"})
        a_set.set()
        assert b_set.wait(5.0)  # B уже перезаписала бы общее хранилище
        taken["a"] = DeviceHubPlugin._take_origin()
        a_done.set()

    def thread_b() -> None:
        assert a_set.wait(5.0)
        _origin_observer(
            "received", {"tag": "device_command", "origin": "api", "sender": "op_b", "preempt_repeat": True}
        )
        b_set.set()
        assert a_done.wait(5.0)  # A забрала первой; у общего хранилища B осталась бы пустая пара
        taken["b"] = DeviceHubPlugin._take_origin()

    threads = [threading.Thread(target=fn, daemon=True) for fn in (thread_a, thread_b)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10.0)
    assert not any(thread.is_alive() for thread in threads)

    assert taken == {"a": ("gui", "op_a", False), "b": ("api", "op_b", True)}


@pytest.mark.parametrize(
    ("command", "kind"),
    [("robot_park_all", "robot"), ("device_safe_stop_all", "vfd")],
    ids=["park_all", "safe_stop_all"],
)
def test_multi_device_admit_is_in_journal_before_driver_call(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch, command: str, kind: str
) -> None:
    """Пока драйвер внутри вызова общей команды, в журнале ровно один ``admit`` (``hub``) и ещё нет ``outcome``."""
    journal = _Journal(boots=["b1"])
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    driver = rig.add("d1", kind)
    seen: list[tuple[int, int, list[str]]] = []

    def observe() -> None:
        with journal.guard:
            rows = list(journal.rows)
        admits = [fields for event, fields in rows if event == "admit"]
        seen.append(
            (len(admits), sum(event == "outcome" for event, _fields in rows), [a["subject_kind"] for a in admits])
        )

    original_call = driver.call

    def spy_call(op: str, args: dict) -> dict:
        observe()
        return original_call(op, args)

    def spy_safe_stop(deadline: float) -> None:
        observe()
        return None

    if command == "robot_park_all":
        driver.call = spy_call  # type: ignore[method-assign]
    else:
        driver.safe_stop = spy_safe_stop  # type: ignore[method-assign]

    _send(rig, command)

    assert seen == [(1, 0, ["hub"])]
    assert [event for event, _fields in journal.rows] == ["admit", "outcome"]


@pytest.mark.parametrize(
    ("terminal", "row"),
    [
        (None, {"result": "timeout", "seq": 7}),
        (
            {"state": "failed", "step": "home", "reason": "no_echo"},
            {"result": "failed", "seq": 7, "step": "home", "reason": "no_echo"},
        ),
    ],
    ids=["timeout", "failed"],
)
def test_park_all_robot_timeout_or_failed_is_incomplete(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch, terminal: dict | None, row: dict
) -> None:
    """Строка робота ``timeout``/``failed`` (``result``, без ``status``): ``failed``, ``safe_stop.incomplete``."""
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        robot = rig.add("r1", "robot")
        robot.call = lambda op, args: {"accepted": True, "seq": 7}  # type: ignore[method-assign]
        robot.park_wait = lambda seq, timeout_s: terminal  # type: ignore[attr-defined]

        answer = _send(rig, "robot_park_all", {"timeout_s": 1})
        outcome = [record for record in _rows(sink) if record["event"] == "outcome"][0]

        assert answer["status"] == "error"
        assert outcome["outcome"] == "failed"
        assert outcome["reason_code"] == "device.safe_stop.incomplete"
        assert outcome["data"]["robots"] == {"r1": row}
    finally:
        sink.close(timeout=2.0)


def test_journal_keys_go_to_copy_of_driver_reply(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``journal_seq`` не попадает в dict, который отдал драйвер: ответ команды — копия."""
    journal = _Journal(boots=["b1"])
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    robot = rig.add("r1", "robot")
    own = {"status": "ok", "value": 5}
    robot.call = lambda op, args: own  # type: ignore[method-assign]

    answer = _send(rig, "robot_servo", {"device_id": "r1", "on": True})

    assert answer["journal_seq"] == 1 and answer["value"] == 5
    assert own == {"status": "ok", "value": 5}


@pytest.mark.parametrize(
    ("robots", "status", "outcome", "code"),
    [
        ({"r1": {"result": "skipped", "reason": "no_time"}}, "error", "failed", "device.safe_stop.incomplete"),
        ({"r1": {"result": "skipped", "reason": "stopping"}}, "error", "failed", "device.safe_stop.incomplete"),
        (
            {"r1": {"result": "done", "seq": 1}, "r2": {"result": "skipped", "reason": "not_connected"}},
            "ok",
            "done",
            None,
        ),
        ({"r1": {"result": "skipped", "reason": "not_v2"}}, "ok", "done", None),
    ],
    ids=["skipped_no_time", "skipped_stopping", "done_and_not_connected", "not_v2"],
)
def test_park_all_skipped_rows_classified_like_manager(
    make_rig: Callable[..., _Rig],
    monkeypatch: pytest.MonkeyPatch,
    robots: dict,
    status: str,
    outcome: str,
    code: str | None,
) -> None:
    """Строки: ``skipped/no_time``, ``skipped/stopping`` — отказ; ``not_connected``, ``not_v2``, ``done`` — нет."""
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        answer = {"status": status, "robots": robots}

        rig.plugin._journaled_all(
            ("system", "", False), "robot_park_all", lambda: dict(answer), key="robots", robots_only=True
        )
        row = [record for record in _rows(sink) if record["event"] == "outcome"][0]

        assert row["outcome"] == outcome
        assert (row["reason_code"] or None) == code
        assert row["data"]["robots"] == robots
    finally:
        sink.close(timeout=2.0)


def _spy_stop(rig: _Rig, journal: _Journal, command: str, dev: str) -> list[tuple[float, bool, bool]]:
    """Шпион на вызове прибора стоп-команды: ``(момент, есть admit, есть outcome)`` в журнале-двойнике."""
    seen: list[tuple[float, bool, bool]] = []
    driver = rig.drivers[dev]

    def observe() -> None:
        with journal.guard:
            events = [event for event, _fields in journal.rows]
        seen.append((time.monotonic(), "admit" in events, "outcome" in events))

    if command == "device_safe_stop_all":

        def safe_stop(deadline: float) -> None:
            observe()

        driver.safe_stop = safe_stop  # type: ignore[method-assign]
    else:
        original = driver.call

        def call(op: str, args: dict) -> dict:
            observe()
            return original(op, args)

        driver.call = call  # type: ignore[method-assign]
    return seen


@pytest.mark.parametrize("command", ["vfd_stop", "device_safe_stop_all"])
def test_stop_does_not_wait_for_slow_sync_record(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """Доставка ``sync``, ``record`` спит 1 с: драйвер СТОП вызван в пределах 0,3 с, ``admit`` пишется после."""
    journal = _Journal(boots=["b1"], delivery="sync", record_sleep=1.0)
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    rig.add("v1", "vfd")
    seen = _spy_stop(rig, journal, command, "v1")
    started = time.monotonic()

    _send(rig, command, {"device_id": "v1"} if command == "vfd_stop" else None)

    assert len(seen) == 1
    moment, admit_seen, outcome_seen = seen[0]
    assert moment - started < 0.3
    assert (admit_seen, outcome_seen) == (False, False)
    events = [(event, fields.get("ref_seq")) for event, fields in journal.rows]
    assert events == [("admit", None), ("outcome", 1)]


def test_stop_sync_delivery_warns_once(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """Доставка не ``queued``: одно WARNING на плагин, сколько бы СТОПов ни прошло."""
    journal = _Journal(boots=["b1"], delivery="sync")
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    rig.add("v1", "vfd")

    _send(rig, "vfd_stop", {"device_id": "v1"})
    _send(rig, "vfd_stop", {"device_id": "v1"})

    assert len(rig.lines.matching("WARNING", "не queued")) == 1


def test_non_stop_command_keeps_admit_before_driver_on_sync(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Не-стоп-команда при доставке ``sync``: ``admit`` до драйвера, как при ``queued``; предупреждения нет."""
    journal = _Journal(boots=["b1"], delivery="sync")
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    driver = rig.add("r1", "robot")
    seen: list[tuple[bool, bool]] = []
    original = driver.call

    def spy(op: str, args: dict) -> dict:
        with journal.guard:
            events = [event for event, _fields in journal.rows]
        seen.append(("admit" in events, "outcome" in events))
        return original(op, args)

    driver.call = spy  # type: ignore[method-assign]

    _send(rig, "robot_servo", {"device_id": "r1", "on": True})

    assert seen == [(True, False)]
    assert rig.lines.matching("WARNING", "не queued") == []


def test_stop_runs_when_passport_read_fails(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """Паспорт не читается: ветка «не queued», СТОП исполнен, записи на месте (после драйвера), ошибки считаются."""
    journal = _Journal(boots=["b1"], passport_fails=True)
    _attach(monkeypatch, journal)
    rig = _rig(make_rig)
    rig.add("v1", "vfd")
    seen = _spy_stop(rig, journal, "vfd_stop", "v1")

    answer = _send(rig, "vfd_stop", {"device_id": "v1"})

    assert answer["status"] == "ok"
    assert rig.drivers["v1"].wire == ["stop"]
    assert [(admit, outcome) for _moment, admit, outcome in seen] == [(False, False)]
    assert [event for event, _fields in journal.rows] == ["admit", "outcome"]
    assert rig.plugin._journal_errors >= 1


@pytest.mark.parametrize("command,kind", [("vfd_set_freq", "vfd"), ("robot_servo", "robot")])
def test_preempted_sync_identity_preserved(make_rig, monkeypatch, command, kind):
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        rig.cm.add_observer("documents", _document_observer(rig.cm, sink.command_observer))
        drive = rig.add("dev", kind)
        rig.em.get("device_io").hold()
        data = dict(device_id="dev", job_id="test-job", correlation_id="rq")
        assert _send(rig, command, data, origin="gui", sender="operator")["error"] == "preempted"
        (row,) = _rows(sink)
        assert row["event"] == "refuse" and not drive.wire
        actual = (row["job_id"], row["subject"], row["data"].get("request_id"))
        assert actual == ("test-job", "dev", "rq")
    finally:
        sink.close(timeout=2)


def test_refuse_async_preserves_non_line_origin(make_rig, monkeypatch):
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        drive = rig.add("r1", "robot")
        data = dict(device_id="r1", job_id="test-job", run_token="bad", correlation_id="rq")
        reply = _send(rig, "robot_enqueue_job", data, origin="gui", sender="operator")
        assert reply["stage"] == "refused"
        (row,) = _rows(sink)
        assert row["event"] == "refuse" and not drive.wire
        assert (row["origin"], row["author"], row["job_id"]) == ("gui", "operator", "test-job")
    finally:
        sink.close(timeout=2)


@pytest.mark.parametrize("bad_id", [3, ["x"], {"device_id": "x"}])
def test_stop_malformed_identity_is_refusal(make_rig, monkeypatch, bad_id):
    sink = _real_journal(monkeypatch)
    try:
        rig = _rig(make_rig)
        drive = rig.add("dev", "vfd")
        data = dict(device_id=bad_id, job_id="test-job", correlation_id="rq")
        answer = _send(rig, "vfd_stop", data, origin="gui", sender="operator")
        rows = _rows(sink)
        assert not drive.wire
        assert [(r["event"], r["reason_code"], r["job_id"]) for r in rows] == [
            ("refuse", "device.id_required", "test-job")
        ], (rows, answer)
    finally:
        sink.close(timeout=2)
