"""Тесты рисков Task 2.15a2 (автор реализации): причина серво хаба в ``readiness()`` — гонки, флаг паузы, снятие.

Purpose:
    Свойства, которые слепая приёмка не держит. (1) ``readiness`` из другого потока, пока записи серво других
    устройств добавляются и снимаются, не бросает и не даёт «состояние недоступно» (словари не обходятся).
    (2) ``pause()``, вышедший исключением не от ``Exception`` (``BaseException``), снимает флаг паузы.
    (3) Удалённое устройство: ``readiness`` не читает ``servo_state`` его прежнего драйвера.
    (4) Два робота — причина и степень у каждого свои, порядок рецепта.
    (5) ``readiness`` не берёт замков плагина, менеджера и драйвера и не ходит к транспорту.
    Двойник робота — наследник ``Double`` приёмки 2.2a2 с ``servo_state`` по полю теста; в (5) — настоящий
    ``RobotDriverV2`` на транспорте ``_Link`` приёмки R2-S1. Тексты и степени — литералы.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from multiprocess_framework.modules.process_module.plugins import PluginState

from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.conftest import make_ctx
from Plugins.hub.device_hub.tests.test_readiness_pause_v2 import Double, Scene, bounded, until
from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import _Link
from Services.robot_comm.core.registers import ROBOT_UNIT_ID
from Services.robot_comm.server.sim_core_v2 import RobotSimCoreV2

_WAIT_S = 8.0
_TCP = {"type": "tcp", "host": "127.0.0.1", "port": 50999, "unit_id": ROBOT_UNIT_ID}
# Настоящий v2 (тест 5): сторож sim выключен, такт частый (как в слепой приёмке 2.15a2)
_V2_PARAMS: dict[str, Any] = {
    "robot_params": {"P_WDG_TIMEOUT_MS": 0},
    "config_epoch": 7,
    "client_poll_interval_s": 0.001,
    "poll_interval_s": 0.05,
}
_LOCK_TYPES = (type(threading.Lock()), type(threading.RLock()))


def _off(dev_id: str, severity: str) -> dict:
    return {"severity": severity, "reason": f"{dev_id}: серво выключено — нажмите «Серво ВКЛ»"}


def _locked(dev_id: str, severity: str) -> dict:
    return {"severity": severity, "reason": f"{dev_id}: движение заблокировано — нажмите «Серво ВКЛ»"}


class ServoDouble(Double):
    """Робот-двойник: ``servo_state`` — поле ``servo`` при связи; считает вызовы (кто читал драйвер)."""

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.servo: str | None = "off"
        self.servo_calls = 0

    def servo_state(self) -> str | None:
        self.servo_calls += 1
        return self.servo if self.up else None


class HubScene(Scene):
    """``Scene`` приёмки 2.2a2: уборка без ``cmd_gate`` (у настоящего v2 его нет), остановка воркеров по одному."""

    entries: dict[str, dict]

    def stop_worker_threads(self) -> None:
        for evt in self.stop_events:
            evt.set()
        for thread in self.threads:
            thread.join(3.0)
            assert not thread.is_alive(), f"воркер {thread.name} не вышел"

    def close(self) -> None:
        for evt in self.stop_events:
            evt.set()
        for thread in self.threads:
            thread.join(3.0)


@pytest.fixture
def make_hub(tmp_path: Path) -> Iterator[Callable[..., HubScene]]:
    scenes: list[HubScene] = []

    def make(devices: list[tuple[str, dict]], *, state: PluginState, real_v2: bool = False) -> HubScene:
        registry = tmp_path / "devices.yaml"
        recipe = [
            {
                "id": dev_id,
                "name": dev_id,
                "kind": "robot",
                "protocol": "delta_v2",
                "transport": dict(_TCP),
                "params": {**(_V2_PARAMS if real_v2 else {"poll_interval_s": 0.02}), **params},
            }
            for dev_id, params in devices
        ]
        ctx = make_ctx({"registry_path": str(registry), "recipe_devices": recipe}, tmp_registry=registry)
        ctx.health = MagicMock()
        ctx.log_warning = MagicMock()
        plugin = DeviceHubPlugin()
        plugin.configure(ctx)
        scene = HubScene(plugin=plugin, ctx=ctx, ids=[d["id"] for d in recipe])
        scene.entries = {d["id"]: d for d in recipe}
        scenes.append(scene)
        links: dict[str, _Link] = {}

        def build(entry: Any, protocol: Any = None) -> Any:
            if real_v2:
                links[entry.id] = _Link(RobotSimCoreV2())
                drv: Any = RobotDriverV2(entry, protocol, transport=links[entry.id])
            else:
                drv = ServoDouble(entry, protocol)
            scene.drivers[entry.id] = drv
            return drv

        plugin._manager.register_driver_factory("robot", build)
        plugin.start(ctx)
        scene.connect_all()
        scene.links = links  # type: ignore[attr-defined]
        plugin.state = state
        return scene

    yield make
    for scene in reversed(scenes):
        scene.close()


# --- (1) гонка: записи серво меняются, пока readiness читает ------------------------------------------


def test_readiness_survives_concurrent_servo_dict_churn(make_hub: Callable[..., HubScene]) -> None:
    """Поток-«такты» пишет и снимает тысячи записей серво других устройств (как старт и снятие воркеров);
    ``readiness`` в это время всё время отвечает точной причиной своего устройства: словари не обходятся, итерация
    по ним дала бы «dictionary changed size» -> «состояние устройств недоступно»."""
    sc = make_hub([("r_a", {})], state=PluginState.PAUSED)
    sc.start_worker("r_a")
    expected = [_off("r_a", "failure")]
    sc.wait_readiness(expected, _WAIT_S)

    plugin = sc.plugin
    stop = threading.Event()
    rounds = [0]
    ghost = ServoDouble(sc.drivers["r_a"].entry)
    keys = [f"ghost_{i}" for i in range(2000)]

    def churn() -> None:
        while not stop.is_set():
            for key in keys:
                plugin._servo_run_stop[key] = True
                plugin._servo_drivers[key] = ghost
            for key in keys:
                plugin._servo_drivers.pop(key, None)
                plugin._servo_run_stop.pop(key, None)
            rounds[0] += 1

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    thread = threading.Thread(target=churn, daemon=True, name="s215a2-churn")
    thread.start()
    answers: list[list[dict]] = []
    try:
        t0 = time.monotonic()
        while (time.monotonic() - t0 < 1.5 or rounds[0] < 20) and time.monotonic() - t0 < 10.0:
            answers.append(sc.readiness())
    finally:
        stop.set()
        thread.join(5.0)
        sys.setswitchinterval(old_interval)
    assert not thread.is_alive(), "поток-«такты» не вышел"
    assert rounds[0] >= 20, f"смен словарей мало для гонки: {rounds[0]}"
    bad = [a for a in answers if a != expected]
    assert bad == [], f"{len(bad)} из {len(answers)} ответов не совпали, первый: {bad[0]}"


# --- (2) флаг паузы снимается при выходе любым исключением --------------------------------------------


class _Abort(BaseException):
    """Не ``Exception``: ``pause()`` его не ловит — уходит наружу как есть."""


def test_pause_base_exception_clears_flag(make_hub: Callable[..., HubScene], monkeypatch: pytest.MonkeyPatch) -> None:
    sc = make_hub([("r_a", {})], state=PluginState.RUNNING)
    sc.start_worker("r_a")
    sc.wait_readiness([_off("r_a", "out_of_spec")], _WAIT_S)
    during: list[list[dict]] = []

    def aborting_pause_all(deadline: float, *args: Any, **kwargs: Any) -> dict:
        during.append(sc.readiness())
        raise _Abort()

    monkeypatch.setattr(sc.plugin._manager, "pause_all", aborting_pause_all)
    run = sc.pause()
    assert isinstance(run.error, _Abort), f"pause вместо _Abort дал {run.error!r}"
    assert during == [[_off("r_a", "failure")]]
    assert sc.plugin.state == PluginState.RUNNING
    sc.wait_readiness([_off("r_a", "out_of_spec")], _WAIT_S)
    for _ in range(20):
        assert sc.readiness() == [_off("r_a", "out_of_spec")]


# --- (3) удалённое устройство: прежний драйвер не читается ---------------------------------------------


def test_removed_device_old_driver_not_read(make_hub: Callable[..., HubScene]) -> None:
    sc = make_hub([("r_a", {})], state=PluginState.PAUSED)
    sc.start_worker("r_a")
    sc.wait_readiness([_off("r_a", "failure")], _WAIT_S)
    old = sc.drivers["r_a"]
    sc.stop_worker_threads()  # как ``remove_worker`` настоящего менеджера воркеров: поток вышел

    assert bounded(lambda: sc.plugin.cmd_device_remove({"device_id": "r_a"}))["status"] == "ok"
    assert bounded(lambda: sc.plugin.cmd_device_upsert(dict(sc.entries["r_a"])))["status"] == "ok"
    sc.connect_all(["r_a"])
    new = sc.drivers["r_a"]
    assert new is not old, "обвязка: после удаления фабрика должна дать новый драйвер"
    assert sc.plugin._conn_snapshot.get("r_a") == "connected"  # связь есть, воркера ещё нет

    calls = old.servo_calls
    for _ in range(10):
        sc.readiness()
    assert old.servo_calls == calls, "readiness читал драйвер удалённого устройства"

    new.servo = "locked"
    sc.start_worker("r_a")
    sc.wait_readiness([_locked("r_a", "failure")], _WAIT_S)
    assert old.servo_calls == calls


# --- (4) два робота: причина и степень у каждого свои --------------------------------------------------


def test_two_robots_reason_per_device(make_hub: Callable[..., HubScene]) -> None:
    sc = make_hub([("r_a", {}), ("r_b", {"servo_off_running": "stop"})], state=PluginState.RUNNING)
    sc.drivers["r_b"].servo = "locked"
    sc.start_worker("r_a")
    sc.start_worker("r_b")
    sc.wait_readiness([_off("r_a", "out_of_spec"), _locked("r_b", "failure")], _WAIT_S)

    sc.drivers["r_a"].servo = "ready"
    sc.wait_readiness([_locked("r_b", "failure")], _WAIT_S)

    sc.drivers["r_a"].servo = "off"
    sc.drivers["r_b"].servo = "ready"
    sc.wait_readiness([_off("r_a", "out_of_spec")], _WAIT_S)

    sc.drivers["r_b"].servo = "off"
    sc.plugin.state = PluginState.PAUSED
    sc.wait_readiness([_off("r_a", "failure"), _off("r_b", "failure")], _WAIT_S)
    assert [c.args[0] for c in sc.ctx.log_warning.call_args_list if "servo_off_running" in str(c)] == []


# --- (5) без замков и без транспорта -------------------------------------------------------------------


def test_readiness_takes_no_lock_and_no_transport(make_hub: Callable[..., HubScene]) -> None:
    """Все замки плагина, менеджера и драйвера v2 держит чужой поток; ``readiness`` (в daemon-потоке с дедлайном)
    отвечает причиной серво и не пишет и не читает транспорт."""
    sc = make_hub([("robot_main", {})], state=PluginState.PAUSED, real_v2=True)
    sc.start_worker("robot_main")
    expected = [_off("robot_main", "failure")]
    sc.wait_readiness(expected, _WAIT_S)
    sc.stop_worker_threads()  # такты транспорта больше не идут: прирост журнала дал бы только readiness

    drv = sc.drivers["robot_main"]
    link = sc.links["robot_main"]  # type: ignore[attr-defined]
    held = [
        value
        for owner in (sc.plugin, sc.plugin._manager, drv)
        for value in vars(owner).values()
        if isinstance(value, _LOCK_TYPES)
    ]
    assert any(lock is sc.plugin._workers_lock for lock in held), "обход замков слеп: нет замка воркеров"
    assert any(lock is sc.plugin._manager._registry_lock for lock in held), "обход замков слеп: нет замка реестра"
    assert len(held) >= 8, f"обход замков нашёл мало: {len(held)}"

    taken, release = threading.Event(), threading.Event()

    def holder() -> None:
        for lock in held:
            lock.acquire()
        taken.set()
        release.wait(30.0)
        for lock in reversed(held):
            lock.release()

    thread = threading.Thread(target=holder, daemon=True, name="s215a2-locks")
    thread.start()
    try:
        assert taken.wait(5.0), "обвязка: замки не взяты"
        log_len, cmd_len = len(link.log), len(link.commands)
        answers = bounded(lambda: [sc.readiness() for _ in range(20)], 3.0)
        assert (len(link.log), len(link.commands)) == (log_len, cmd_len), "readiness ходил к транспорту"
    finally:
        release.set()
        thread.join(5.0)
    assert answers == [expected] * 20
    until(lambda: not thread.is_alive(), 5.0, "поток замков вышел")
