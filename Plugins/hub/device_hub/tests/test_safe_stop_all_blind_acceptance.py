"""Слепая приёмка F1t: команда хаба ``device_safe_stop_all``. Написана ДО реализации, ожидаемо красная.

Purpose:
    Строки ACCEPTANCE 1-9 задачи ``plans/2026-11-30_device-signal-foundation/tasks/F1t.md`` и литералы Д1, Д1б,
    Д1в, Д2, Д3. Обвязка: настоящие ``DeviceHubPlugin``, ``CommandManager``, ``ExecutorManager`` и
    ``DeviceManager``; двойники — только драйверы приборов. Команда зовётся так, как её зовёт роутер:
    ``handle_command(message, reply=...)``. Новые имена ищутся внутри тестов, ошибки сбора нет.
    Тесты ``test_harness_*`` проверяют саму обвязку на сегодняшнем поведении и зелёные уже сейчас.

Public API:
    Только тесты.

Допущения (спека не говорит или не даёт сделать буквально):
    1. Фабрики видов регистрируются после ``configure``, а не «до ``initialize()``»: менеджер плагина создаётся и
       инициализируется внутри ``configure``, реестр в этот момент пуст, а вид проверяется при ``device_upsert``.
    2. Порядок id в ``message`` не задан: сравнивается множество.
    3. WARNING по прибору принимается и из логгера менеджера (stdlib), и из ``ctx.log_warning``.
    4. «A спит 3,0 с» — ``Event.wait(3.0)``: уборка теста может отпустить поток раньше.
    5. Моменты t=0 / 0,1 / 0,3 в T1 заменены событиями: A держит ``safe_stop``, пока СТОП D не принят.
    6. В общем ответе с приборами сверяются ``status``, ``devices`` и отсутствие ``success``; прочие ключи не судятся.
    7. Приборы A, B, D спеки названы ``a``, ``b``, ``d``: реестр принимает только id вида ``[a-z0-9_]+``.

Stability: lite
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import FakeDriver, Rig, bounded

_COMMAND = "device_safe_stop_all"
_WAIT_S = 15.0  # только сторож зависания, не критерий
_PREEMPTED = {"success": False, "error": "preempted"}
_BAD_TIMEOUT = {"status": "error", "message": "timeout_s: число от 1 до 32"}
_HUB_STOPPING = {"status": "error", "message": "идёт остановка хаба"}
_NO_EXECUTOR = {"status": "error", "message": "device_safe_stop_all: нет исполнителя device_stop"}
_FAILED_PREFIX = "безопасная остановка не выполнена: "
_NO_SAFE_STOP = {"status": "skipped", "reason": "no_safe_stop"}
_STOPPED = {"status": "skipped", "reason": "stopped"}
_OK = {"status": "ok"}
_SYSTEM_YAML = Path(__file__).resolve().parents[4] / "multiprocess_prototype" / "backend" / "config" / "system.yaml"

_EXECUTORS = {
    "device_io": {"max_workers": 4, "max_pending": 64, "max_pending_per_key": 8, "preempt_on_pause": True},
    "device_stop": {"max_workers": 1, "max_pending": 4},
}


# --------------------------------------------------------------------------------------------------
# Двойники приборов
# --------------------------------------------------------------------------------------------------


class _Gate:
    """Затвор одной операции ``call``: вошли -> ждём отпускания."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()


class _Double(FakeDriver):
    """Двойник прибора: провод ``wire``, управляемый ``safe_stop`` и затворы операций ``call``."""

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.wire: list[str] = []
        self.deadlines: list[float] = []  # аргументы safe_stop; длина — число вызовов
        self.entered = threading.Event()
        self.finished = threading.Event()
        self.acted = threading.Event()
        self.release = threading.Event()
        self.hold_s = 0.0  # сколько safe_stop спит, не глядя на срок
        self.before: Callable[[], None] | None = None
        self.answer: Callable[[], Any] | None = None
        self.gates: dict[str, _Gate] = {}

    def safe_stop(self, deadline: float) -> Any:
        self.deadlines.append(deadline)
        self.entered.set()
        try:
            if self.before is not None:
                self.before()
            if self.hold_s:
                self.release.wait(self.hold_s)
            return self.answer() if self.answer is not None else self.act()
        finally:
            self.finished.set()

    def act(self) -> dict | None:
        return None

    def call(self, op: str, args: dict) -> dict:
        gate = self.gates.get(op)
        if gate is not None:
            gate.entered.set()
            gate.release.wait(10.0)
        self.wire.append(op)
        return {"status": "ok"}


class _RobotDouble(_Double):
    kind = "robot"
    pause_action = ("stop", {"level": "SOFT"})

    def act(self) -> dict:
        self.wire.append("park")
        self.acted.set()
        return {"status": "ok"}


class _VfdDouble(_Double):
    kind = "vfd"
    pause_action = ("stop", {})


class _GateKindDouble(_Double):
    kind = "gate"

    def act(self) -> dict:
        self.wire.append("close")
        self.acted.set()
        return {"status": "ok"}


# --------------------------------------------------------------------------------------------------
# Стенд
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


class _Rig(Rig):
    """Настоящий хаб с исполнителями; метки лога пишутся в ``lines``."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, executors: dict | None = None, boot: bool = True
    ) -> None:
        super().__init__(tmp_path, monkeypatch, boot=False, executors=copy.deepcopy(executors or _EXECUTORS))
        self.drivers: dict[str, _Double] = {}
        self.releases: list[threading.Event] = []
        services = MockProcessServices(name="devices")
        services.executor_manager = self.em
        self.ctx.services = services
        for level in ("debug", "info", "warning", "error"):
            setattr(self.ctx, f"log_{level}", lambda message, level=level: self.lines.add(level.upper(), message))
        if boot:
            self.start_hub()

    def start_hub(self) -> None:
        self.boot()
        for kind, cls in (("robot", _RobotDouble), ("vfd", _VfdDouble), ("gate", _GateKindDouble)):
            self.factory(kind, self._builder(cls))

    def _builder(self, cls: type[_Double]) -> Callable[[Any, Any], _Double]:
        def build(entry: Any, protocol: Any) -> _Double:
            driver = cls(entry, protocol)
            self.drivers[entry.id] = driver
            self.releases.append(driver.release)
            return driver

        return build

    def add(self, dev_id: str, kind: str = "robot", *, connect: bool = True, **extra: Any) -> _Double | None:
        protocol = {"robot": "delta_v2", "vfd": "gd20_bridge", "gate": ""}[kind]
        self.upsert(dev_id, kind, protocol, **extra)
        if not connect:
            return None
        assert self.connect(dev_id) is True
        return self.drivers[dev_id]

    def gate(self, driver: _Double, op: str) -> _Gate:
        gate = driver.gates[op] = _Gate()
        self.releases.append(gate.release)
        return gate

    def send(self, command: str, data: dict | None = None) -> tuple[Any, _Reply]:
        reply = _Reply()
        message = {"command": command, "data": dict(data or {})}
        result = bounded(lambda: self.cm.handle_command(message, reply=reply), 10.0)
        return result, reply

    def safe_all(self, data: dict | None = None) -> _Reply:
        result, reply = self.send(_COMMAND, data)
        assert result is DEFERRED, f"{_COMMAND} не принята в исполнитель: {result!r}"
        return reply

    def stop_robot(self, dev_id: str) -> None:
        result, _ = self.send("robot_stop", {"device_id": dev_id, "level": "SOFT"})
        assert result == {"status": "ok"}, result

    def occupy_stop_worker(self) -> threading.Event:
        """Занять единственного рабочего ``device_stop``; вернуть событие отпускания."""
        started, release = threading.Event(), threading.Event()
        self.releases.append(release)

        def blocker() -> dict:
            started.set()
            release.wait(10.0)
            return {"status": "ok"}

        self.em.get("device_stop").submit(blocker, None, _Reply())
        assert started.wait(_WAIT_S), "настройка теста: рабочий device_stop не занят"
        return release

    def drain_io(self) -> None:
        done = _Reply()
        self.em.get("device_io").submit(lambda: {"status": "ok"}, None, done, sticky="test-drain")
        done.wait()

    def close(self) -> None:
        for release in self.releases:
            release.set()
        super().close()


@pytest.fixture
def make_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., _Rig]]:
    rigs: list[_Rig] = []

    def make(**kwargs: Any) -> _Rig:
        path = tmp_path / f"r{len(rigs)}"
        path.mkdir()
        rig = _Rig(path, monkeypatch, **kwargs)
        rigs.append(rig)
        return rig

    yield make
    for rig in reversed(rigs):
        rig.close()


@pytest.fixture
def rig(make_rig: Callable[..., _Rig]) -> _Rig:
    return make_rig()


def _warnings(rig: _Rig, caplog: pytest.LogCaptureFixture, *needles: str) -> list[str]:
    with rig.lines.guard:
        texts = [text for level, text in rig.lines.records if level == "WARNING"]
    texts += [record.getMessage() for record in list(caplog.records) if record.levelno == logging.WARNING]
    return [text for text in texts if all(needle in text for needle in needles)]


def _failed_ids(answer: dict) -> set[str]:
    assert answer["message"] == answer["error"], answer
    assert answer["message"].startswith(_FAILED_PREFIX), answer
    return set(answer["message"].removeprefix(_FAILED_PREFIX).split(", "))


def _spec_devices(rig: _Rig, *, with_a: bool = True) -> tuple[_Double | None, _Double, _Double, _Double]:
    """Приборы ACCEPTANCE: A (спит 3,0 с), B — роботы; p1 — ПЧ; g1 — вид ``gate``."""
    a = None
    if with_a:
        a = rig.add("a")
        a.hold_s = 3.0
    return a, rig.add("b"), rig.add("p1", "vfd"), rig.add("g1", "gate")


# --------------------------------------------------------------------------------------------------
# Проверка обвязки на сегодняшнем поведении (зелёные до реализации)
# --------------------------------------------------------------------------------------------------


def test_harness_robot_stop_is_written_on_the_wire(rig: _Rig) -> None:
    """Обвязка: сегодняшний ``robot_stop D`` доходит до провода двойника."""
    d = rig.add("d")
    rig.stop_robot("d")
    assert d.wire == ["stop"]


def test_harness_stopped_after_sees_the_hub_robot_stop(rig: _Rig) -> None:
    """Обвязка: на этом хабе ``robot_stop D``, принятый после общей команды, виден ``stopped_after``; до неё — нет."""
    rig.add("d")
    seen: list[bool] = []
    assert rig.cm.register_command(
        "probe_all",
        lambda message: seen.append(rig.cm.stopped_after(message, "device_io", "d")) or {"status": "ok"},
        executor="device_stop",
        targets="all",
        preempts="device_io",
        expects_full_message=True,
    )
    release = rig.occupy_stop_worker()
    _, first = rig.send("probe_all")
    rig.stop_robot("d")
    release.set()
    first.wait()
    _, second = rig.send("probe_all")
    second.wait()
    assert seen == [True, False]


def test_harness_waiting_vfd_run_is_preempted_by_todays_park_all(rig: _Rig) -> None:
    """Обвязка: ``vfd_run`` за идущей операцией того же ПЧ ждёт в ``device_io`` и снимается общей стоп-командой."""
    p1 = rig.add("p1", "vfd")
    gate = rig.gate(p1, "get_status")
    rig.send("vfd_get_status", {"device_id": "p1"})
    assert gate.entered.wait(_WAIT_S)
    _, run = rig.send("vfd_run", {"device_id": "p1"})
    assert not run.done.is_set()
    rig.send("robot_park_all")
    assert run.wait() == _PREEMPTED
    gate.release.set()
    rig.drain_io()
    assert p1.wire == ["get_status"]


def test_harness_pause_all_reaches_robot_double(rig: _Rig) -> None:
    """Обвязка: ``pause_all`` шлёт двойнику робота ``stop``."""
    a = rig.add("a")
    got = bounded(lambda: rig.plugin._manager.pause_all(time.monotonic() + 5.0))
    assert got["a"] == {"status": "ok", "op": "stop"}
    assert a.wire == ["stop"]


def test_harness_manager_warning_is_captured_once(rig: _Rig, caplog: pytest.LogCaptureFixture) -> None:
    """Обвязка: WARNING логгера менеджера виден сборщику ровно один раз."""
    rig.add("alpha7", params={"pause_action": {"op": "park"}})
    bounded(lambda: rig.plugin._manager.pause_all(time.monotonic() + 5.0))
    assert len(_warnings(rig, caplog, "alpha7", "pause_action")) == 1


def test_harness_unprotected_stop_command_gives_readiness_reason(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Обвязка: подмена метаданных ``robot_park_all`` (без ``preempts``) даёт причину неготовности с его именем."""
    rig = make_rig(boot=False)
    _hide_preempts(rig, monkeypatch, "robot_park_all")
    rig.start_hub()
    assert rig.plugin.readiness(rig.ctx) == [
        {
            "severity": "failure",
            "code": "config.invalid",
            "subject": rig.ctx.process_name,
            "reason": "СТОП не защищён: очередь команд приборов не снимается (robot_park_all)",
        }
    ]


def _hide_preempts(rig: _Rig, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    real = rig.cm.get_command_info

    def info(name: str) -> Any:
        found = real(name)
        if name != command or not found:
            return found
        return {**found, "metadata": {k: v for k, v in found["metadata"].items() if k != "preempts"}}

    monkeypatch.setattr(rig.cm, "get_command_info", info)


# --------------------------------------------------------------------------------------------------
# 1 — литералы A, B, p1, g1 и общий срок
# --------------------------------------------------------------------------------------------------


def test_1_literals_per_device_and_total(rig: _Rig) -> None:
    """П.1: B ``ok``; A — ``error``/``deadline``; p1 ``no_safe_stop``; g1 ``ok`` и ``close``; общий ``error`` про A."""
    _, _, _, g1 = _spec_devices(rig)
    answer = rig.safe_all({"timeout_s": 1.0}).wait()

    devices = answer["devices"]
    assert set(devices) == {"a", "b", "p1", "g1"}, answer
    assert devices["b"] == _OK
    assert devices["a"]["status"] == "error"
    assert devices["a"]["code"] == "device.safe_stop.deadline"
    assert isinstance(devices["a"]["message"], str) and devices["a"]["message"], devices["a"]
    assert devices["p1"] == _NO_SAFE_STOP
    assert devices["g1"] == _OK
    assert g1.wire == ["close"]
    assert answer["status"] == "error"
    assert "a" in answer["message"] and "b" not in answer["message"], answer
    assert _failed_ids(answer) == {"a"}
    assert "success" not in answer, answer


def test_1_reply_under_1_5_s_with_hanging_device(rig: _Rig) -> None:
    """П.1: от вызова до ответа < 1,5 с, хотя ``safe_stop`` прибора A спит 3,0 с и срок не смотрит."""
    a, *_ = _spec_devices(rig)
    t0 = time.monotonic()
    reply = rig.safe_all({"timeout_s": 1.0})
    reply.wait()
    assert reply.at - t0 < 1.5, reply.at - t0
    assert a.entered.is_set(), "A не вызван вовсе"
    assert not a.finished.is_set(), "ответ ждал выхода зависшего safe_stop"


def test_1_late_result_does_not_change_the_returned_reply(rig: _Rig) -> None:
    """Д1б: поздний итог потока A не меняет уже отданный ответ и не даёт второго ответа."""
    a, *_ = _spec_devices(rig)
    reply = rig.safe_all({"timeout_s": 1.0})
    at_reply = copy.deepcopy(reply.wait())
    a.release.set()
    assert a.finished.wait(_WAIT_S)
    rig.safe_all({"timeout_s": 1.0}).wait()  # барьер: следующая команда того же исполнителя уже прошла
    assert reply.items == [at_reply]
    assert reply.items[0]["devices"]["a"]["code"] == "device.safe_stop.deadline"


def test_1_devices_are_stopped_in_parallel(rig: _Rig) -> None:
    """П.1: два ``safe_stop`` идут одновременно: оба проходят барьер на двоих (по очереди — не прошли бы)."""
    barrier = threading.Barrier(2)
    for dev_id in ("a", "b"):
        rig.add(dev_id).before = lambda: barrier.wait(5.0)
    answer = rig.safe_all({"timeout_s": 10}).wait()
    assert answer["devices"] == {"a": _OK, "b": _OK}, answer


@pytest.mark.parametrize(("data", "seconds"), [({}, 30.0), ({"timeout_s": 7}, 7.0)], ids=["default30", "seven"])
def test_1_one_common_deadline_is_passed_to_every_device(rig: _Rig, data: dict, seconds: float) -> None:
    """Д1: один ``deadline = monotonic() + timeout_s`` (по умолчанию 30) получает каждый прибор."""
    a, b, g1 = rig.add("a"), rig.add("b"), rig.add("g1", "gate")
    t0 = time.monotonic()
    reply = rig.safe_all(data)
    reply.wait()
    got = [a.deadlines, b.deadlines, g1.deadlines]
    assert [len(item) for item in got] == [1, 1, 1], got
    assert got[0] == got[1] == got[2], got
    assert t0 + seconds <= got[0][0] <= reply.at + seconds, (got[0][0] - t0, seconds)


# --------------------------------------------------------------------------------------------------
# 2 — без A общий ok; отбор приборов
# --------------------------------------------------------------------------------------------------


def test_2_without_a_total_status_is_ok(rig: _Rig) -> None:
    """П.2: без A общий ``ok``; ``no_safe_stop`` у p1 успех не портит."""
    _, b, p1, g1 = _spec_devices(rig, with_a=False)
    answer = rig.safe_all().wait()
    assert answer["status"] == "ok", answer
    assert answer["devices"] == {"b": _OK, "p1": _NO_SAFE_STOP, "g1": _OK}
    assert "success" not in answer, answer
    assert (b.wire, p1.wire, g1.wire) == (["park"], [], ["close"])


def test_2_no_devices_literal_reply(rig: _Rig) -> None:
    """Д1: приборов нет -> ``{"status": "ok", "devices": {}}``."""
    assert rig.safe_all().wait() == {"status": "ok", "devices": {}}


def test_2_only_connected_devices_are_called_and_listed(rig: _Rig) -> None:
    """Д1: берутся приборы с драйвером и ``is_connected``; отключённый и без драйвера в ``devices`` отсутствуют."""
    rig.add("b")
    lost = rig.add("lost")
    lost.up = False
    rig.add("never", connect=False)
    answer = rig.safe_all().wait()
    assert answer["devices"] == {"b": _OK}, answer
    assert answer["status"] == "ok", answer
    assert lost.deadlines == []


# --------------------------------------------------------------------------------------------------
# 3 — порядок со СТОП прибора D
# --------------------------------------------------------------------------------------------------


def test_3_t1_second_common_skips_stopped_device(rig: _Rig) -> None:
    """П.3 T1: общая, вторая общая, ``robot_stop D`` -> провод D ``park, stop``; во второй D — ``skipped/stopped``."""
    a, d = rig.add("a"), rig.add("d")
    a.hold_s = 10.0
    first = rig.safe_all()
    assert d.acted.wait(_WAIT_S), "первая общая не дошла до D"
    assert a.entered.wait(_WAIT_S), "первая общая не дошла до A"
    second = rig.safe_all()
    rig.stop_robot("d")
    a.release.set()

    assert first.wait()["devices"]["d"] == _OK
    answer = second.wait()
    assert answer["devices"]["d"] == _STOPPED, answer
    assert answer["devices"]["a"] == _OK, answer
    assert answer["status"] == "error", answer
    assert _failed_ids(answer) == {"d"}
    assert d.wire == ["park", "stop"]


def test_3_t2_stop_while_common_waits_for_worker(rig: _Rig) -> None:
    """П.3 T2: общая ждёт занятого рабочего, ``robot_stop D`` -> провод D только ``stop``, D — ``skipped/stopped``."""
    d, b = rig.add("d"), rig.add("b")
    release = rig.occupy_stop_worker()
    reply = rig.safe_all()
    rig.stop_robot("d")
    release.set()

    answer = reply.wait()
    assert answer["devices"]["d"] == _STOPPED, answer
    assert answer["devices"]["b"] == _OK, answer
    assert answer["status"] == "error", answer
    assert _failed_ids(answer) == {"d"}
    assert d.wire == ["stop"]
    assert d.deadlines == [], "safe_stop остановленного прибора позван"
    assert b.wire == ["park"]


def test_3_t3_stop_before_common_does_not_skip(rig: _Rig) -> None:
    """П.3 T3: ``robot_stop D``, затем общая -> провод D ``stop, park``."""
    d = rig.add("d")
    rig.stop_robot("d")
    answer = rig.safe_all().wait()
    assert answer["devices"]["d"] == _OK, answer
    assert answer["status"] == "ok", answer
    assert d.wire == ["stop", "park"]


# --------------------------------------------------------------------------------------------------
# 4 — timeout_s; остановка хаба
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [0.5, 33, True, "5", float("nan"), 0.999, 32.001],
    ids=["0.5", "33", "True", "str5", "nan", "0.999", "32.001"],
)
def test_4_bad_timeout_s_literal_and_no_device_touched(rig: _Rig, value: Any) -> None:
    """П.4: негодный ``timeout_s`` -> литерал отказа, ``safe_stop`` не зван."""
    _, b, p1, g1 = _spec_devices(rig, with_a=False)
    assert rig.safe_all({"timeout_s": value}).wait() == _BAD_TIMEOUT
    assert [len(x.deadlines) for x in (b, p1, g1)] == [0, 0, 0]
    assert (b.wire, g1.wire) == ([], [])


@pytest.mark.parametrize("value", [1, 32])
def test_4_boundary_timeout_s_is_accepted(rig: _Rig, value: int) -> None:
    """Д1: границы отрезка ``[1, 32]`` годны."""
    b = rig.add("b")
    answer = rig.safe_all({"timeout_s": value}).wait()
    assert answer["devices"] == {"b": _OK}, answer
    assert answer["status"] == "ok", answer
    assert b.wire == ["park"]


def test_4_hub_stopping_on_entry_literal(rig: _Rig) -> None:
    """Д1: после ``request_stop`` хаба команда отвечает «идёт остановка хаба» и приборы не трогает."""
    b = rig.add("b")
    bounded(lambda: rig.plugin.request_stop(rig.ctx))
    assert rig.safe_all().wait() == _HUB_STOPPING
    assert b.deadlines == []


def test_4_hub_stop_during_wait_cuts_the_deadline(rig: _Rig) -> None:
    """Д1: остановка хаба во время ожидания сокращает срок ответа до ~0,5 с (общий срок 32 с не ждётся)."""
    a = rig.add("a")
    a.hold_s = 20.0
    reply = rig.safe_all({"timeout_s": 32})
    assert a.entered.wait(_WAIT_S)
    t0 = time.monotonic()
    bounded(lambda: rig.plugin.request_stop(rig.ctx))
    answer = reply.wait()
    assert reply.at - t0 < 3.0, reply.at - t0
    assert answer["devices"]["a"]["code"] == "device.safe_stop.deadline", answer
    assert answer["status"] == "error", answer


# --------------------------------------------------------------------------------------------------
# 5 — пауза доходит до прибора с висящим safe_stop
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("moment", ["while_waiting", "after_reply"])
def test_5_pause_reaches_device_with_hanging_safe_stop(rig: _Rig, moment: str) -> None:
    """П.5: пока поток ``safe_stop`` прибора A висит, ``pause_all`` даёт для A ``{"status": "ok", "op": "stop"}``."""
    a = rig.add("a")
    a.hold_s = 20.0
    reply = rig.safe_all({"timeout_s": 1.0 if moment == "after_reply" else 32})
    assert a.entered.wait(_WAIT_S)
    if moment == "after_reply":
        reply.wait()
    got = bounded(lambda: rig.plugin._manager.pause_all(time.monotonic() + 5.0))
    assert not a.finished.is_set(), "настройка теста: safe_stop A уже вышел"
    assert got["a"] == {"status": "ok", "op": "stop"}, got
    assert a.wire == ["stop"]
    a.release.set()
    reply.wait()


# --------------------------------------------------------------------------------------------------
# 6 — исключения и негодные ответы; итог и журнал
# --------------------------------------------------------------------------------------------------


def _raise_runtime() -> Any:
    raise RuntimeError("boom")


def test_6_exception_does_not_break_neighbours(rig: _Rig) -> None:
    """П.6: ``RuntimeError`` у A -> ``device.safe_stop.error``; соседи ``ok``."""
    _, b, p1, g1 = _spec_devices(rig, with_a=False)
    rig.add("a").answer = _raise_runtime
    answer = rig.safe_all().wait()
    devices = answer["devices"]
    assert devices["a"]["status"] == "error", answer
    assert devices["a"]["code"] == "device.safe_stop.error", answer
    assert (devices["b"], devices["p1"], devices["g1"]) == (_OK, _NO_SAFE_STOP, _OK)
    assert (b.wire, g1.wire) == (["park"], ["close"])
    assert answer["status"] == "error", answer
    assert _failed_ids(answer) == {"a"}


@pytest.mark.parametrize(
    "bad", ["ok", True, {}, {"status": "done"}, {"status": []}], ids=["str", "bool", "empty", "done", "list"]
)
def test_6_unusable_driver_answer_is_safe_stop_error(rig: _Rig, bad: Any) -> None:
    """Д1б: не dict или другой ``status`` -> ``device.safe_stop.error``; сосед не задет."""
    rig.add("a").answer = lambda: bad
    rig.add("b")
    answer = rig.safe_all().wait()
    assert answer["devices"]["a"]["status"] == "error", answer
    assert answer["devices"]["a"]["code"] == "device.safe_stop.error", answer
    assert answer["devices"]["b"] == _OK, answer
    assert _failed_ids(answer) == {"a"}


def test_6_driver_ok_and_error_dicts_pass_as_is(rig: _Rig) -> None:
    """Д1б: dict со ``status`` ``ok`` или ``error`` идёт в ответ как есть."""
    rig.add("a").answer = lambda: {"status": "error", "code": "device.safe_stop.refused", "message": "m1", "x": 1}
    rig.add("b").answer = lambda: {"status": "ok", "home": "already"}
    answer = rig.safe_all().wait()
    assert answer["devices"] == {
        "a": {"status": "error", "code": "device.safe_stop.refused", "message": "m1", "x": 1},
        "b": {"status": "ok", "home": "already"},
    }
    assert answer["status"] == "error", answer


def test_6_manager_stopped_callback_raising_is_safe_stop_error(rig: _Rig) -> None:
    """Д1, Д1б: ``DeviceManager.safe_stop_all`` — исключение из ``stopped`` даёт ``error`` только этому прибору."""
    a, b = rig.add("a"), rig.add("b")

    def stopped(dev_id: str) -> bool:
        if dev_id == "a":
            raise ValueError("boom")
        return False

    answer = bounded(lambda: rig.plugin._manager.safe_stop_all(5.0, stopped=stopped))
    assert answer["devices"]["a"]["status"] == "error", answer
    assert answer["devices"]["a"]["code"] == "device.safe_stop.error", answer
    assert answer["devices"]["b"] == _OK, answer
    assert (a.deadlines, b.wire) == ([], ["park"])


def test_6_one_warning_per_failed_device(rig: _Rig, caplog: pytest.LogCaptureFixture) -> None:
    """Д1в: два неуспешных прибора — оба id в ``message``/``error`` и по одной WARNING с кодом или причиной."""
    rig.add("alpha7").hold_s = 20.0
    rig.add("bravo7")
    rig.add("okey7")
    release = rig.occupy_stop_worker()
    reply = rig.safe_all({"timeout_s": 1.0})
    rig.stop_robot("bravo7")
    release.set()
    answer = reply.wait()
    assert answer["status"] == "error", answer
    assert _failed_ids(answer) == {"alpha7", "bravo7"}
    assert len(_warnings(rig, caplog, "alpha7", "device.safe_stop.deadline")) == 1
    assert len(_warnings(rig, caplog, "bravo7", "stopped")) == 1
    assert _warnings(rig, caplog, "okey7") == []


# --------------------------------------------------------------------------------------------------
# 7 — ждущая команда device_io снимается
# --------------------------------------------------------------------------------------------------


def test_7_waiting_vfd_run_is_preempted(rig: _Rig) -> None:
    """П.7: ждущий ``vfd_run`` получает ``preempted``; ``run`` на проводе p1 нет."""
    p1 = rig.add("p1", "vfd")
    gate = rig.gate(p1, "get_status")
    rig.send("vfd_get_status", {"device_id": "p1"})
    assert gate.entered.wait(_WAIT_S)
    _, run = rig.send("vfd_run", {"device_id": "p1"})
    assert not run.done.is_set()

    reply = rig.safe_all()
    assert run.wait() == _PREEMPTED
    gate.release.set()
    reply.wait()
    rig.drain_io()
    assert run.items == [_PREEMPTED]
    assert p1.wire == ["get_status"]


# --------------------------------------------------------------------------------------------------
# 8 — нет исполнителя device_stop
# --------------------------------------------------------------------------------------------------


def test_8_no_executor_guard(make_rig: Callable[..., _Rig]) -> None:
    """П.8: без исполнителя ``device_stop`` — литерал отказа, ``safe_stop`` не зван."""
    rig = make_rig(executors={"device_io": _EXECUTORS["device_io"]})
    b, g1 = rig.add("b"), rig.add("g1", "gate")
    result, _ = rig.send(_COMMAND)
    assert result == _NO_EXECUTOR
    assert (b.deadlines, g1.deadlines, b.wire, g1.wire) == ([], [], [], [])


# --------------------------------------------------------------------------------------------------
# 9 — регистрация и system.yaml
# --------------------------------------------------------------------------------------------------


def test_9_registered_on_device_stop_targets_all(rig: _Rig) -> None:
    """П.9, Д2: строка в ``commands`` и опции регистрации; ``robot_park_all`` остаётся."""
    assert DeviceHubPlugin.commands.get(_COMMAND) == "cmd_device_safe_stop_all"
    info = rig.cm.get_command_info(_COMMAND)
    assert info is not None, f"{_COMMAND} не зарегистрирована"
    metadata = info["metadata"]
    assert metadata["executor"] == "device_stop"
    assert metadata["targets"] == "all"
    assert metadata["preempts"] == "device_io"
    assert metadata["args"] == ["timeout_s?"]
    assert isinstance(metadata["description"], str) and metadata["description"]
    assert rig.cm.get_command_info("robot_park_all") is not None
    assert rig.lines.matching("ERROR", _COMMAND) == []


def test_9_command_is_in_stop_protection_check(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """Д2: имя команды проверяет защита СТОП — без ``preempts`` в регистрации хаб не готов и называет её."""
    rig = make_rig(boot=False)
    _hide_preempts(rig, monkeypatch, _COMMAND)
    rig.start_hub()
    assert rig.plugin.readiness(rig.ctx) == [
        {
            "severity": "failure",
            "reason": "СТОП не защищён: очередь команд приборов не снимается (device_safe_stop_all)",
            "code": "config.invalid",
            "subject": rig.ctx.process_name,
        }
    ]


def test_9_system_yaml_pre_stop_step() -> None:
    """П.9, Д3: единственный шаг ``pre_stop`` в ``system.yaml``."""
    config = yaml.safe_load(_SYSTEM_YAML.read_text(encoding="utf-8"))
    assert config["shutdown"]["pre_stop"] == [
        {"process": "devices", "command": "device_safe_stop_all", "args": {}, "timeout_s": 35}
    ]
