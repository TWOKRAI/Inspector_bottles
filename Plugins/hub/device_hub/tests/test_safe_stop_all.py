"""Тесты исполнителя F1t: ``DeviceManager.safe_stop_all`` и команда хаба ``device_safe_stop_all``.

Purpose:
    Имена REDS задачи F1t (``plans/2026-11-30_device-signal-foundation/tasks/F1t.md``) и опасные случаи, которых нет
    в слепой приёмке: ``safe_stop_all`` не трогает ``_pause_inflight`` вовсе (ни чтения, ни записи); ``spawn`` нет
    или он отказал — драйвер не зовётся; два одновременных вызова — один вызов драйвера; пауза рядом с висящим
    ``safe_stop``; обрыв связи между отбором и вызовом; поздний итог потока не меняет отданный словарь.
    Уровень менеджера — настоящий ``DeviceManager`` над настоящей областью ``open_scope``; уровень хаба — настоящие
    ``DeviceHubPlugin``, ``CommandManager``, ``ExecutorManager``. Двойники — только драйверы приборов. Время
    реальное: замёрзшие часы спрятали бы срок.

Public API:
    Только тесты.

Stability: lite
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.base_manager.interfaces import ScopeClosedError
from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import FakeDriver, Rig, bounded
from Services.device_hub.manager import DeviceManager

_WAIT_S = 15.0  # сторож зависания, не критерий
_OK = {"status": "ok"}
_NO_SAFE_STOP = {"status": "skipped", "reason": "no_safe_stop"}
_STOPPED = {"status": "skipped", "reason": "stopped"}
_PREEMPTED = {"success": False, "error": "preempted"}
_BAD_TIMEOUT = {"status": "error", "message": "timeout_s: число от 1 до 32"}
_NO_EXECUTOR = {"status": "error", "message": "device_safe_stop_all: нет исполнителя device_stop"}
_CODES = {
    "device.safe_stop.park_failed",
    "device.safe_stop.deadline",
    "device.safe_stop.refused",
    "device.safe_stop.error",
}
_SYSTEM_YAML = Path(__file__).resolve().parents[4] / "multiprocess_prototype" / "backend" / "config" / "system.yaml"
_EXECUTORS = {
    "device_io": {"max_workers": 4, "max_pending": 64, "max_pending_per_key": 8, "preempt_on_pause": True},
    "device_stop": {"max_workers": 1, "max_pending": 4},
}
_TRANSPORT = {"type": "tcp", "host": "127.0.0.1", "port": 50999, "unit_id": 2}


# --------------------------------------------------------------------------------------------------
# Двойники приборов
# --------------------------------------------------------------------------------------------------


class _Dev(FakeDriver):
    """Двойник прибора: ``wire`` — что ушло на провод; ``safe_stop`` и ``call`` управляются событиями."""

    kind = "robot"
    pause_action = ("stop", {"level": "SOFT"})

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.wire: list[str] = []
        self.deadlines: list[float] = []  # аргументы safe_stop; длина — число вызовов
        self.entered = threading.Event()
        self.finished = threading.Event()
        self.acted = threading.Event()
        self.release = threading.Event()
        self.hold = False  # safe_stop ждёт release (не дольше 20 с), срок не смотрит
        self.before: Callable[[], None] | None = None
        self.answer: Callable[[], Any] | None = None
        self.call_gate: threading.Event | None = None  # call ждёт его (не дольше 20 с)
        self.call_entered = threading.Event()

    def safe_stop(self, deadline: float) -> Any:
        self.deadlines.append(deadline)
        self.entered.set()
        try:
            if self.before is not None:
                self.before()
            if self.hold:
                self.release.wait(20.0)
            if not self.up:
                raise ConnectionError("связь с прибором потеряна")
            return self.answer() if self.answer is not None else self.act()
        finally:
            self.finished.set()

    def act(self) -> dict | None:
        self.wire.append("park")
        self.acted.set()
        return {"status": "ok"}

    def call(self, op: str, args: dict) -> dict:
        self.call_entered.set()
        if self.call_gate is not None:
            self.call_gate.wait(20.0)
        self.wire.append(op)
        return {"status": "ok"}


class _Vfd(_Dev):
    kind = "vfd"
    pause_action = ("stop", {})

    def act(self) -> dict | None:
        return None


class _GateKind(_Dev):
    kind = "gate"
    pause_action = None

    def act(self) -> dict | None:
        self.wire.append("close")
        self.acted.set()
        return {"status": "ok"}


# --------------------------------------------------------------------------------------------------
# Стенд менеджера: настоящий DeviceManager над настоящей областью
# --------------------------------------------------------------------------------------------------


class _Spawn:
    """Обёртка ``scope.spawn``: ``refuse(name) -> True`` — отказ ``ScopeClosedError``; имена пишутся."""

    def __init__(self, scope: Any, refuse: Callable[[str], bool] = lambda _name: False) -> None:
        self.scope = scope
        self.refuse = refuse
        self.names: list[str] = []

    def __call__(self, target: Callable[[threading.Event], None], *, name: str) -> Any:
        self.names.append(name)
        if self.refuse(name):
            raise ScopeClosedError("отказ spawn (тест)")
        return self.scope.spawn(target, name=name)


class _MgrRig:
    def __init__(self, *, spawn: str | Callable[[str], bool] = "scope") -> None:
        self.scope = open_scope("f1t_test", budget_s=2.5)
        self.spawn = _Spawn(self.scope, spawn) if callable(spawn) else _Spawn(self.scope)
        self.drivers: dict[str, _Dev] = {}
        self.mgr = DeviceManager(None, spawn=None if spawn == "none" else self.spawn)
        assert self.mgr.initialize() is True
        for kind, cls in (("robot", _Dev), ("vfd", _Vfd), ("gate", _GateKind)):
            self.mgr.register_driver_factory(kind, self._builder(cls))

    def _builder(self, cls: type[_Dev]) -> Callable[[Any, Any], _Dev]:
        def build(entry: Any, protocol: Any) -> _Dev:
            driver = self.drivers[entry.id] = cls(entry, protocol)
            return driver

        return build

    def add(self, dev_id: str, kind: str = "robot") -> _Dev:
        self.mgr.upsert({"id": dev_id, "name": dev_id, "kind": kind, "protocol": "", "transport": dict(_TRANSPORT)})
        assert self.mgr.connect(dev_id) is True
        return self.drivers[dev_id]

    def in_thread(self, fn: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
        out: list[Any] = []
        thread = threading.Thread(target=lambda: out.append(fn()), daemon=True)
        thread.start()
        return thread, out

    def close(self) -> None:
        for driver in self.drivers.values():
            driver.release.set()
            if driver.call_gate is not None:
                driver.call_gate.set()
        self.scope.close(5.0)


@pytest.fixture
def mrig() -> Iterator[Callable[..., _MgrRig]]:
    rigs: list[_MgrRig] = []

    def make(**kwargs: Any) -> _MgrRig:
        rig = _MgrRig(**kwargs)
        rigs.append(rig)
        return rig

    yield make
    for rig in reversed(rigs):
        rig.close()


# --------------------------------------------------------------------------------------------------
# Стенд хаба: настоящие плагин, менеджер команд и исполнители
# --------------------------------------------------------------------------------------------------


class _Reply:
    def __init__(self) -> None:
        self.items: list[Any] = []
        self.at = 0.0
        self.done = threading.Event()

    def __call__(self, result: Any) -> None:
        self.at = time.monotonic()
        self.items.append(result)
        self.done.set()

    def wait(self, timeout_s: float = _WAIT_S) -> Any:
        assert self.done.wait(timeout_s), "ответ команды не пришёл"
        return self.items[0]


class _HubRig(Rig):
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, executors: dict | None = None) -> None:
        super().__init__(tmp_path, monkeypatch, boot=False, executors=copy.deepcopy(executors or _EXECUTORS))
        self.drivers: dict[str, _Dev] = {}
        services = MockProcessServices(name="devices")
        services.executor_manager = self.em
        self.ctx.services = services
        for level in ("debug", "info", "warning", "error"):
            setattr(self.ctx, f"log_{level}", lambda message, level=level: self.lines.add(level.upper(), message))
        self.boot()
        for kind, cls in (("robot", _Dev), ("vfd", _Vfd), ("gate", _GateKind)):
            self.factory(kind, self._builder(cls))

    def _builder(self, cls: type[_Dev]) -> Callable[[Any, Any], _Dev]:
        def build(entry: Any, protocol: Any) -> _Dev:
            driver = self.drivers[entry.id] = cls(entry, protocol)
            return driver

        return build

    def add(self, dev_id: str, kind: str = "robot") -> _Dev:
        protocol = {"robot": "delta_v2", "vfd": "gd20_bridge", "gate": ""}[kind]
        self.upsert(dev_id, kind, protocol)
        assert self.connect(dev_id) is True
        return self.drivers[dev_id]

    def send(self, command: str, data: dict | None = None) -> tuple[Any, _Reply]:
        reply = _Reply()
        message = {"command": command, "data": dict(data or {})}
        return bounded(lambda: self.cm.handle_command(message, reply=reply), 10.0), reply

    def safe_all(self, data: dict | None = None) -> _Reply:
        result, reply = self.send("device_safe_stop_all", data)
        assert result is DEFERRED, result
        return reply

    def stop_robot(self, dev_id: str) -> None:
        result, _ = self.send("robot_stop", {"device_id": dev_id, "level": "SOFT"})
        assert result == _OK, result

    def occupy_stop_worker(self) -> threading.Event:
        started, release = threading.Event(), threading.Event()

        def blocker() -> dict:
            started.set()
            release.wait(10.0)
            return _OK

        self.em.get("device_stop").submit(blocker, None, _Reply())
        assert started.wait(_WAIT_S)
        return release

    def close(self) -> None:
        for driver in self.drivers.values():
            driver.release.set()
            if driver.call_gate is not None:
                driver.call_gate.set()
        super().close()


@pytest.fixture
def make_hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., _HubRig]]:
    rigs: list[_HubRig] = []

    def make(**kwargs: Any) -> _HubRig:
        path = tmp_path / f"h{len(rigs)}"
        path.mkdir()
        rig = _HubRig(path, monkeypatch, **kwargs)
        rigs.append(rig)
        return rig

    yield make
    for rig in reversed(rigs):
        rig.close()


@pytest.fixture
def hub(make_hub: Callable[..., _HubRig]) -> _HubRig:
    return make_hub()


def _spec_devices(rig: Any) -> tuple[_Dev, _Dev, _Dev, _Dev]:
    a = rig.add("a")
    a.hold = True
    return a, rig.add("b"), rig.add("p1", "vfd"), rig.add("g1", "gate")


# --------------------------------------------------------------------------------------------------
# REDS задачи: литералы, срок, итог
# --------------------------------------------------------------------------------------------------


def test_literals_a_b_p1_g1(hub: _HubRig) -> None:
    """П.1: A — ``deadline``, B — ``ok``, p1 — ``no_safe_stop``, g1 — ``ok`` и ``close``; итог ``error`` про A."""
    _, _, _, g1 = _spec_devices(hub)
    answer = hub.safe_all({"timeout_s": 1.0}).wait()
    devices = answer["devices"]
    assert set(devices) == {"a", "b", "p1", "g1"}
    assert devices["a"]["status"] == "error"
    assert devices["a"]["code"] == "device.safe_stop.deadline"
    assert (devices["b"], devices["p1"], devices["g1"]) == (_OK, _NO_SAFE_STOP, _OK)
    assert g1.wire == ["close"]
    assert answer["status"] == "error"
    assert answer["message"] == answer["error"] == "безопасная остановка не выполнена: a"
    assert "success" not in answer


def test_reply_under_1_5s(hub: _HubRig) -> None:
    """П.1: ответ < 1,5 с, хотя ``safe_stop`` A висит до 20 с."""
    a, *_ = _spec_devices(hub)
    t0 = time.monotonic()
    reply = hub.safe_all({"timeout_s": 1.0})
    reply.wait()
    assert reply.at - t0 < 1.5, reply.at - t0
    assert a.entered.is_set() and not a.finished.is_set()


def test_total_status(mrig: Callable[..., _MgrRig]) -> None:
    """Д1в: ``no_safe_stop`` итог не портит; ``error`` и ``skipped/stopped`` портят; id через ``", "`` по порядку."""
    rig = mrig()
    rig.add("b")
    rig.add("p1", "vfd")
    assert rig.mgr.safe_stop_all(5.0) == {"status": "ok", "devices": {"b": _OK, "p1": _NO_SAFE_STOP}}

    rig.add("c").answer = lambda: {"status": "error", "code": "device.safe_stop.refused", "message": "m"}
    answer = rig.mgr.safe_stop_all(5.0, stopped=lambda dev_id: dev_id == "b")
    assert answer["devices"] == {
        "b": _STOPPED,
        "c": {"status": "error", "code": "device.safe_stop.refused", "message": "m"},
        "p1": _NO_SAFE_STOP,
    }
    assert answer["status"] == "error"
    assert answer["message"] == answer["error"] == "безопасная остановка не выполнена: b, c"
    assert "success" not in answer


def test_no_devices_literal(mrig: Callable[..., _MgrRig]) -> None:
    """Д1: приборов нет -> ``{"status": "ok", "devices": {}}``."""
    assert mrig().mgr.safe_stop_all(5.0) == {"status": "ok", "devices": {}}


@pytest.mark.parametrize("case", ["t1", "t2", "t3"])
def test_t1_t2_t3_stop_after_accept(make_hub: Callable[..., _HubRig], case: str) -> None:
    """П.3: СТОП прибора D после приёма общей команды -> D пропущен ``stopped``; СТОП до приёма — не пропуск."""
    hub = make_hub()
    if case == "t1":
        a, d = hub.add("a"), hub.add("d")
        a.hold = True
        first = hub.safe_all()
        assert d.acted.wait(_WAIT_S) and a.entered.wait(_WAIT_S)
        second = hub.safe_all()
        hub.stop_robot("d")
        a.release.set()
        assert first.wait()["devices"]["d"] == _OK
        answer = second.wait()
        assert answer["devices"] == {"a": _OK, "d": _STOPPED}
        assert answer["message"] == "безопасная остановка не выполнена: d"
        assert d.wire == ["park", "stop"]
    elif case == "t2":
        d = hub.add("d")
        release = hub.occupy_stop_worker()
        reply = hub.safe_all()
        hub.stop_robot("d")
        release.set()
        answer = reply.wait()
        assert answer["devices"] == {"d": _STOPPED}
        assert answer["status"] == "error"
        assert (d.wire, d.deadlines) == (["stop"], [])
    else:
        d = hub.add("d")
        hub.stop_robot("d")
        answer = hub.safe_all().wait()
        assert answer == {"status": "ok", "devices": {"d": _OK}}
        assert d.wire == ["stop", "park"]


@pytest.mark.parametrize(
    "value",
    [0.5, 0.999, 32.001, 33, True, False, "5", None, float("nan"), float("inf")],
    ids=["0.5", "0.999", "32.001", "33", "True", "False", "str5", "None", "nan", "inf"],
)
def test_timeout_s_validation(mrig: Callable[..., _MgrRig], value: Any) -> None:
    """Д1: негодный ``timeout_s`` -> литерал отказа; ни потока, ни вызова драйвера."""
    rig = mrig()
    b = rig.add("b")
    assert rig.mgr.safe_stop_all(value) == _BAD_TIMEOUT
    assert (b.deadlines, rig.spawn.names) == ([], [])


@pytest.mark.parametrize("value", [1, 1.0, 32, 32.0])
def test_timeout_s_bounds_accepted(mrig: Callable[..., _MgrRig], value: Any) -> None:
    rig = mrig()
    b = rig.add("b")
    t0 = time.monotonic()
    assert rig.mgr.safe_stop_all(value) == {"status": "ok", "devices": {"b": _OK}}
    assert t0 + value <= b.deadlines[0] <= time.monotonic() + value


def test_hub_stopping_on_entry(mrig: Callable[..., _MgrRig]) -> None:
    rig = mrig()
    b = rig.add("b")
    assert rig.mgr.safe_stop_all(5.0, should_stop=lambda: True) == {
        "status": "error",
        "message": "идёт остановка хаба",
    }
    assert (b.deadlines, rig.spawn.names) == ([], [])


def test_hub_stopping_during_wait_cuts_reply(mrig: Callable[..., _MgrRig]) -> None:
    """Д1: ``should_stop`` стал истинен в ожидании -> ответ не позже ~0,5 с после этого, не через 32 с."""
    rig = mrig()
    a = rig.add("a")
    a.hold = True
    flag = threading.Event()
    thread, out = rig.in_thread(lambda: rig.mgr.safe_stop_all(32, should_stop=flag.is_set))
    assert a.entered.wait(_WAIT_S)
    t0 = time.monotonic()
    flag.set()
    thread.join(_WAIT_S)
    assert time.monotonic() - t0 < 2.0
    assert out[0]["devices"]["a"]["code"] == "device.safe_stop.deadline"


# --------------------------------------------------------------------------------------------------
# REDS: пауза, исключения, регистрация, сторож, device_io, system.yaml
# --------------------------------------------------------------------------------------------------


def test_pause_reaches_device_with_hanging_safe_stop(hub: _HubRig) -> None:
    """П.5: ``safe_stop`` A висит в потоке общей команды — ``pause_all`` всё равно шлёт A ``stop``."""
    a = hub.add("a")
    a.hold = True
    reply = hub.safe_all({"timeout_s": 32})
    assert a.entered.wait(_WAIT_S)
    got = bounded(lambda: hub.plugin._manager.pause_all(time.monotonic() + 5.0))
    assert got["a"] == {"status": "ok", "op": "stop"}
    assert a.wire == ["stop"]
    a.release.set()
    assert reply.wait()["devices"]["a"] == _OK


def test_exception_does_not_break_neighbours(mrig: Callable[..., _MgrRig]) -> None:
    """П.6: исключение ``safe_stop`` и исключение ``stopped`` — ``error`` только этому прибору."""
    rig = mrig()

    def boom() -> Any:
        raise RuntimeError("boom")

    rig.add("a").answer = boom
    b, c = rig.add("b"), rig.add("c")

    def stopped(dev_id: str) -> bool:
        if dev_id == "c":
            raise ValueError("boom")
        return False

    answer = rig.mgr.safe_stop_all(5.0, stopped=stopped)
    assert answer["devices"]["b"] == _OK
    for dev_id in ("a", "c"):
        assert answer["devices"][dev_id]["status"] == "error"
        assert answer["devices"][dev_id]["code"] == "device.safe_stop.error"
        assert isinstance(answer["devices"][dev_id]["message"], str) and answer["devices"][dev_id]["message"]
    assert answer["message"] == "безопасная остановка не выполнена: a, c"
    assert (b.wire, c.deadlines) == (["park"], [])


def test_registered_device_stop_targets_all(hub: _HubRig) -> None:
    """П.9, Д2: опции регистрации; хендлер получает всё сообщение (номер приёма есть — ``stopped`` работает)."""
    assert DeviceHubPlugin.commands["device_safe_stop_all"] == "cmd_device_safe_stop_all"
    metadata = hub.cm.get_command_info("device_safe_stop_all")["metadata"]
    assert (metadata["executor"], metadata["targets"], metadata["preempts"]) == ("device_stop", "all", "device_io")
    assert metadata["args"] == ["timeout_s?"]
    assert isinstance(metadata["description"], str) and metadata["description"]
    assert hub.plugin.readiness(hub.ctx) == []
    hub.add("b")
    assert hub.safe_all({"timeout_s": 2}).wait() == {"status": "ok", "devices": {"b": _OK}}


class _NoDataMessage(dict):
    """Сообщение, чьё поле ``data`` нельзя читать: чтение пишется в ``reads`` и бросает."""

    def __init__(self) -> None:
        super().__init__(command="device_safe_stop_all")
        self.reads: list[str] = []

    def __getitem__(self, key: str) -> Any:
        if key == "data":
            self.reads.append(key)
            raise AssertionError("data прочитано до сторожа")
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "data":
            self.reads.append(key)
            raise AssertionError("data прочитано до сторожа")
        return super().get(key, default)


def test_no_executor_guard(make_hub: Callable[..., _HubRig]) -> None:
    """П.8: без исполнителя ``device_stop`` — литерал; сторож стоит раньше чтения ``message["data"]``."""
    hub = make_hub(executors={"device_io": _EXECUTORS["device_io"]})
    b = hub.add("b")
    result, _ = hub.send("device_safe_stop_all", {"timeout_s": 2})
    assert result == _NO_EXECUTOR
    message = _NoDataMessage()
    assert bounded(lambda: hub.plugin.cmd_device_safe_stop_all(message)) == _NO_EXECUTOR
    assert message.reads == []
    assert (b.deadlines, b.wire) == ([], [])


def test_waiting_device_io_preempted(hub: _HubRig) -> None:
    """П.7: ждущий ``vfd_run`` снят ``preempted``, ``run`` на провод не ушёл."""
    p1 = hub.add("p1", "vfd")
    p1.call_gate = threading.Event()
    hub.send("vfd_get_status", {"device_id": "p1"})
    assert p1.call_entered.wait(_WAIT_S)
    _, run = hub.send("vfd_run", {"device_id": "p1"})
    reply = hub.safe_all()
    assert run.wait() == _PREEMPTED
    p1.call_gate.set()
    assert reply.wait() == {"status": "ok", "devices": {"p1": _NO_SAFE_STOP}}
    assert "run" not in p1.wire


def test_system_yaml_step() -> None:
    config = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
    assert config["shutdown"]["pre_stop"] == [
        {"process": "devices", "command": "device_safe_stop_all", "args": {}, "timeout_s": 35}
    ]


# --------------------------------------------------------------------------------------------------
# Опасные случаи исполнителя (их нет в слепой приёмке)
# --------------------------------------------------------------------------------------------------


class _Tripwire(set):
    """``_pause_inflight``, записывающий любое обращение (чтение, запись, перебор)."""

    def __init__(self, *items: str) -> None:
        super().__init__(items)
        self.touched: list[str] = []

    def __contains__(self, item: object) -> bool:
        self.touched.append(f"in {item}")
        return super().__contains__(item)

    def add(self, item: str) -> None:
        self.touched.append(f"add {item}")
        super().add(item)

    def discard(self, item: str) -> None:
        self.touched.append(f"discard {item}")
        super().discard(item)

    def __iter__(self) -> Any:
        self.touched.append("iter")
        return super().__iter__()

    def __len__(self) -> int:
        self.touched.append("len")
        return super().__len__()


def test_never_touches_pause_inflight(mrig: Callable[..., _MgrRig]) -> None:
    """Д1а: ``safe_stop_all`` не читает и не пишет ``_pause_inflight`` — прибор «на паузе» получает ``safe_stop``."""
    rig = mrig()
    a = rig.add("a")
    wire = rig.mgr._pause_inflight = _Tripwire("a")
    assert rig.mgr.safe_stop_all(5.0) == {"status": "ok", "devices": {"a": _OK}}
    assert wire.touched == []
    assert len(a.deadlines) == 1


def test_safe_stop_reaches_device_while_pause_hangs(mrig: Callable[..., _MgrRig]) -> None:
    """Обратный порядок к П.5: ``stop`` паузы A висит — общая команда всё равно зовёт ``safe_stop`` A."""
    rig = mrig()
    a = rig.add("a")
    a.call_gate = threading.Event()
    pause, got = rig.in_thread(lambda: rig.mgr.pause_all(time.monotonic() + 10.0))
    assert a.call_entered.wait(_WAIT_S)
    assert rig.mgr.safe_stop_all(5.0) == {"status": "ok", "devices": {"a": _OK}}
    a.call_gate.set()
    pause.join(_WAIT_S)
    assert got == [{"a": {"status": "ok", "op": "stop"}}]
    assert a.wire == ["park", "stop"]


def test_no_spawn_driver_not_called(mrig: Callable[..., _MgrRig]) -> None:
    """Д1а: менеджер без ``spawn`` — по очереди звать нельзя: ``error`` с кодом, драйвер не зван."""
    rig = mrig(spawn="none")
    a, b = rig.add("a"), rig.add("b")
    answer = rig.mgr.safe_stop_all(5.0)
    for dev_id in ("a", "b"):
        assert answer["devices"][dev_id]["status"] == "error"
        assert answer["devices"][dev_id]["code"] == "device.safe_stop.error"
    assert answer["message"] == "безопасная остановка не выполнена: a, b"
    assert (a.deadlines, b.deadlines) == ([], [])


def test_spawn_refusal_driver_not_called(mrig: Callable[..., _MgrRig]) -> None:
    """Д1а: отказ ``spawn`` прибору A — его драйвер не зван (не в этом потоке), сосед B идёт своим потоком."""
    rig = mrig(spawn=lambda name: "-a-" in name)
    a, b = rig.add("a"), rig.add("b")
    answer = rig.mgr.safe_stop_all(5.0)
    assert answer["devices"]["a"]["status"] == "error"
    assert answer["devices"]["a"]["code"] == "device.safe_stop.error"
    assert answer["devices"]["b"] == _OK
    assert a.deadlines == []
    assert b.wire == ["park"]


def test_pause_all_still_runs_inline_on_spawn_refusal(mrig: Callable[..., _MgrRig]) -> None:
    """Поведение ``pause_all`` не меняется: при отказе ``spawn`` пауза идёт в вызывающем потоке."""
    rig = mrig(spawn=lambda name: True)
    a = rig.add("a")
    assert rig.mgr.pause_all(time.monotonic() + 5.0) == {"a": {"status": "ok", "op": "stop"}}
    assert a.wire == ["stop"]


def test_two_concurrent_calls_one_driver_call(mrig: Callable[..., _MgrRig]) -> None:
    """Два одновременных вызова: драйвер A зовётся один раз, итог его вызова получают оба; B — по разу на вызов."""
    rig = mrig()
    a, b = rig.add("a"), rig.add("b")
    a.hold = True
    first, out1 = rig.in_thread(lambda: rig.mgr.safe_stop_all(10.0))
    assert a.entered.wait(_WAIT_S)
    second, out2 = rig.in_thread(lambda: rig.mgr.safe_stop_all(10.0))
    deadline = time.monotonic() + _WAIT_S
    while len(b.deadlines) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    a.release.set()
    first.join(_WAIT_S)
    second.join(_WAIT_S)
    assert out1 == out2 == [{"status": "ok", "devices": {"a": _OK, "b": _OK}}]
    assert (len(a.deadlines), len(b.deadlines)) == (1, 2)
    assert out1[0]["devices"]["a"] is not out2[0]["devices"]["a"]


def test_connection_lost_between_filter_and_call(mrig: Callable[..., _MgrRig]) -> None:
    """Обрыв связи после отбора ``is_connected``: ``error`` с кодом из ``SAFE_STOP_CODES``, сосед ``ok``."""
    rig = mrig()
    a = rig.add("a")
    rig.add("b")

    def stopped(dev_id: str) -> bool:
        if dev_id == "a":
            a.up = False  # отбор уже прошёл; safe_stop видит оборванную связь
        return False

    answer = rig.mgr.safe_stop_all(5.0, stopped=stopped)
    assert answer["devices"]["a"]["status"] == "error"
    assert answer["devices"]["a"]["code"] in _CODES
    assert answer["devices"]["b"] == _OK


def test_late_result_does_not_mutate_returned_dict(mrig: Callable[..., _MgrRig]) -> None:
    """Поздний итог висевшего потока не меняет отданный словарь; следующий вызов снова зовёт драйвер."""
    rig = mrig()
    a = rig.add("a")
    a.hold = True
    answer = rig.mgr.safe_stop_all(1.0)
    frozen = copy.deepcopy(answer)
    assert answer["devices"]["a"]["code"] == "device.safe_stop.deadline"
    a.release.set()
    assert a.finished.wait(_WAIT_S)
    time.sleep(0.2)  # поток A успевает записать свой поздний итог, если пишет
    assert answer == frozen
    a.hold = False
    assert rig.mgr.safe_stop_all(5.0) == {"status": "ok", "devices": {"a": _OK}}
    assert len(a.deadlines) == 2


def test_devices_run_in_parallel(mrig: Callable[..., _MgrRig]) -> None:
    """Каждому прибору свой поток: два ``safe_stop`` проходят барьер на двоих."""
    rig = mrig()
    barrier = threading.Barrier(2)
    for dev_id in ("a", "b"):
        rig.add(dev_id).before = lambda: barrier.wait(5.0)
    assert rig.mgr.safe_stop_all(10.0) == {"status": "ok", "devices": {"a": _OK, "b": _OK}}


def test_one_warning_per_failed_device(mrig: Callable[..., _MgrRig], caplog: pytest.LogCaptureFixture) -> None:
    """Д1в: по одной WARNING на неуспешный прибор с id и кодом или причиной; успешный не упомянут."""
    rig = mrig()
    rig.add("alpha7").hold = True
    rig.add("bravo7")
    rig.add("okey7")
    rig.mgr.safe_stop_all(1.0, stopped=lambda dev_id: dev_id == "bravo7")
    texts = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len([t for t in texts if "alpha7" in t and "device.safe_stop.deadline" in t]) == 1
    assert len([t for t in texts if "bravo7" in t and "stopped" in t]) == 1
    assert [t for t in texts if "okey7" in t] == []


# --------------------------------------------------------------------------------------------------
# Ревью F1t, круг 1: присоединившийся вызов и итог deadline чужого вызова
# --------------------------------------------------------------------------------------------------

_DEADLINE_REPLY = {"status": "error", "code": "device.safe_stop.deadline", "message": "park идёт дальше"}


def _slow_park(dev: _Dev, *, accept_s: float, end_s: float) -> None:
    """Модель park робота: первый приём длится ``accept_s`` без оглядки на срок; park кончается в ``t0 + end_s``;
    ``safe_stop`` ждёт конца park до своего срока: кончился -> ``ok``, нет -> код ``device.safe_stop.deadline``."""
    t0 = time.monotonic()
    accepted = threading.Event()

    def answer() -> dict:
        deadline = dev.deadlines[-1]
        if not accepted.is_set():
            time.sleep(accept_s)
            accepted.set()
        end = t0 + end_s
        while time.monotonic() < min(end, deadline):
            time.sleep(0.01)
        return dict(_OK) if time.monotonic() >= end else dict(_DEADLINE_REPLY)

    dev.answer = answer


def _second_call_true(sleep_until: Callable[[], float] | None = None) -> Callable[[str], bool]:
    """``stopped`` второй команды: первый вопрос (в начале её потока) — ``False``; следующий — ``True``, либо (если
    задано ``sleep_until``) сон до этого момента и ``False``."""
    asked: list[str] = []

    def stopped(dev_id: str) -> bool:
        asked.append(dev_id)
        if len(asked) == 1:
            return False
        if sleep_until is None:
            return True
        while time.monotonic() < sleep_until():
            time.sleep(0.01)
        return False

    return stopped


def test_join_deadline_result_retries_once_with_own_deadline(mrig: Callable[..., _MgrRig]) -> None:
    """(а) Сценарий ревьюера: первый вызов кончился сроком, у второго срок впереди -> один свой вызов, ``ok``."""
    rig = mrig()
    a = rig.add("a")
    _slow_park(a, accept_s=2.0, end_s=4.0)
    first = rig.mgr.safe_stop_all(1.0)
    assert first["devices"]["a"]["code"] == "device.safe_stop.deadline"
    second = rig.mgr.safe_stop_all(10.0)
    assert second == {"status": "ok", "devices": {"a": _OK}}
    assert len(a.deadlines) == 2
    assert a.deadlines[1] - a.deadlines[0] > 5.0  # второй вызов драйвера — со сроком второй команды


def test_join_retry_skipped_when_device_stopped_meanwhile(mrig: Callable[..., _MgrRig]) -> None:
    """(б) СТОП прибора принят после второй команды, пока она ждала первую: повтора нет, ``skipped/stopped``."""
    rig = mrig()
    a = rig.add("a")
    _slow_park(a, accept_s=2.0, end_s=4.0)
    rig.mgr.safe_stop_all(1.0)
    second = rig.mgr.safe_stop_all(10.0, stopped=_second_call_true())
    assert second["devices"] == {"a": _STOPPED}
    assert second["status"] == "error"
    assert len(a.deadlines) == 1


def test_join_retry_skipped_when_own_deadline_passed(mrig: Callable[..., _MgrRig]) -> None:
    """(в) Свой срок второй команды вышел к моменту решения о повторе: драйвер второй раз не зовётся."""
    rig = mrig()
    a = rig.add("a")
    _slow_park(a, accept_s=1.5, end_s=6.0)
    rig.mgr.safe_stop_all(1.0)
    t_second = time.monotonic()
    second = rig.mgr.safe_stop_all(1.0, stopped=_second_call_true(lambda: t_second + 1.2))
    assert second["devices"]["a"]["code"] == "device.safe_stop.deadline"
    time.sleep(0.6)  # решение о повторе принято после сна в stopped (до t_second + 1,2)
    assert len(a.deadlines) == 1


def test_join_retry_deadline_again_is_returned_as_is(mrig: Callable[..., _MgrRig]) -> None:
    """(г) Драйвер оба раза отвечает ``deadline``: вызовов ровно 2, итог повтора — как есть."""
    rig = mrig()
    a = rig.add("a")
    replies: list[float] = []

    def answer() -> dict:
        replies.append(time.monotonic())
        if len(replies) == 1:
            time.sleep(1.5)  # приём park первого вызова длиннее его срока
        return dict(_DEADLINE_REPLY)

    a.answer = answer
    rig.mgr.safe_stop_all(1.0)
    second = rig.mgr.safe_stop_all(5.0)
    assert second["devices"]["a"] == _DEADLINE_REPLY
    assert len(a.deadlines) == 2


def test_join_two_waiters_one_owner_of_the_retry(mrig: Callable[..., _MgrRig]) -> None:
    """Два присоединившихся: повтор делает один (владелец записи), второй ждёт его итог; вызовов драйвера 2."""
    rig = mrig()
    a = rig.add("a")
    _slow_park(a, accept_s=2.0, end_s=4.0)
    rig.mgr.safe_stop_all(1.0)
    one, out1 = rig.in_thread(lambda: rig.mgr.safe_stop_all(10.0))
    two, out2 = rig.in_thread(lambda: rig.mgr.safe_stop_all(10.0))
    one.join(_WAIT_S)
    two.join(_WAIT_S)
    assert out1 == out2 == [{"status": "ok", "devices": {"a": _OK}}]
    assert len(a.deadlines) == 2


def test_driver_error_without_code_gets_code_and_reason(
    mrig: Callable[..., _MgrRig], caplog: pytest.LogCaptureFixture
) -> None:
    """Ревью п.4: ``{"status": "error"}`` без ``code``/``message`` -> код ``device.safe_stop.error`` и причина."""
    rig = mrig()
    rig.add("a").answer = lambda: {"status": "error"}
    answer = rig.mgr.safe_stop_all(5.0)
    record = answer["devices"]["a"]
    assert (record["status"], record["code"]) == ("error", "device.safe_stop.error")
    assert isinstance(record["message"], str) and record["message"]
    texts = [r.getMessage() for r in caplog.records if r.levelname == "WARNING" and " a " in f" {r.getMessage()} "]
    assert len(texts) == 1 and "device.safe_stop.error" in texts[0] and "None" not in texts[0], texts


def test_guard_exception_becomes_error_reply(hub: _HubRig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ревью п.3: исключение сторожа исполнителя -> ответ ``status: "error"``, ``data`` не прочитано, приборы целы."""
    b = hub.add("b")

    def boom(_name: str) -> Any:
        raise RuntimeError("сбой реестра команд")

    monkeypatch.setattr(hub.cm, "get_command_info", boom)
    message = _NoDataMessage()
    try:
        result = bounded(lambda: hub.plugin.cmd_device_safe_stop_all(message))
    finally:
        monkeypatch.undo()
    assert result["status"] == "error", result
    assert message.reads == []
    assert (b.deadlines, b.wire) == ([], [])
