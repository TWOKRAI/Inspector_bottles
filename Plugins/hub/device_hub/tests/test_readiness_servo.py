"""Слепая приёмка Task 2.15a2: хаб даёт причину «серво не готово» в ``readiness()``.

Purpose:
    A1-A7 задачи 2.15a2 через настоящий плагин на ``make_ctx``. Робот ``robot_main`` — настоящий ``RobotDriverV2`` +
    ядро sim v2; подменён только транспорт (``_Link`` приёмки R2-S1). Состояние серво ``off`` / ``locked`` / ``ready``
    достигается подключением, регистром ``TLM_SERVO`` и командой плагина ``robot_servo``. Воркер ``dev_<id>``
    запускается руками в daemon-потоке; причину тест ждёт опросом с дедлайном. ``plugin.state`` ставит сам тест.
    Тексты и степени — литералы. Приватные поля драйвера не читаются.

Public API:
    Только тесты ``test_*``.

Stability: lite
"""

from __future__ import annotations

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
from Plugins.hub.device_hub.tests.test_readiness_pause_v2 import Scene, bounded, until
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import FakeDriver, PlainObjectDriver
from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.tests.test_r2s1_servo_intent_acceptance import _Link
from Services.robot_comm.core.protocol_v2 import REG
from Services.robot_comm.core.registers import ROBOT_UNIT_ID
from Services.robot_comm.server.sim_core_v2 import RobotSimCoreV2

_DEV = "robot_main"
_WAIT_S = 8.0

_OFF_TEXT = "robot_main: серво выключено — нажмите «Серво ВКЛ» на вкладке «Пульт»"
_LOCKED_TEXT = "robot_main: движение заблокировано — нажмите «Серво ВКЛ» на вкладке «Пульт»"
_BAD_KEY_WARNING = "device_hub: robot_main: params.servo_off_running негоден — в работе остановка"

_OFF_FAILURE = [
    {
        "severity": "failure",
        "code": "servo.off",
        "subject": "robot_main",
        "reason": "robot_main: серво выключено — нажмите «Серво ВКЛ» на вкладке «Пульт»",
    }
]
_OFF_OUT_OF_SPEC = [
    {
        "severity": "out_of_spec",
        "code": "servo.off",
        "subject": "robot_main",
        "reason": "robot_main: серво выключено — нажмите «Серво ВКЛ» на вкладке «Пульт»",
    }
]
_LOCKED_FAILURE = [
    {
        "severity": "failure",
        "code": "servo.locked",
        "subject": "robot_main",
        "reason": "robot_main: движение заблокировано — нажмите «Серво ВКЛ» на вкладке «Пульт»",
    }
]
_NOT_CONNECTED = [
    {"severity": "failure", "code": "link.down", "subject": "robot_main", "reason": "robot_main не подключено"}
]

# сторож робота в sim выключен; такт частый; лимит переподключений снят (обрыв длится, пока тест не разрешит связь)
_ROBOT_PARAMS: dict[str, Any] = {
    "robot_params": {"P_WDG_TIMEOUT_MS": 0},
    "config_epoch": 7,
    "client_poll_interval_s": 0.001,
    "poll_interval_s": 0.05,
    "max_reconnect_attempts": 0,
}


class Link(_Link):
    """Транспорт приёмки R2-S1 плюс переключатель «связь не поднимается»."""

    def __init__(self) -> None:
        super().__init__(RobotSimCoreV2())
        self.refuse = False

    def connect(self) -> bool:
        if self.refuse:
            return False
        return super().connect()


class PlainDriver(PlainObjectDriver):
    """Не наследник базы и без ``servo_state``; ``last_io`` — поле протокола ``DeviceDriver``, нужное такту хаба."""

    last_io = None

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.tick_count = 0

    def tick(self, stop_event: Any = None) -> None:
        self.tick_count += 1
        return None


class VfdDouble(FakeDriver):
    """ПЧ: наследник базы, ``servo_state`` не переопределён (у вида нет серво)."""

    kind = "vfd"
    last_io = None

    def __init__(self, entry: Any, protocol: Any = None) -> None:
        super().__init__(entry, protocol)
        self.tick_count = 0

    def tick(self, stop_event: Any = None) -> None:
        self.tick_count += 1
        return None


class ServoScene(Scene):
    """``Scene`` приёмки 2.2a2 с настоящим драйвером v2 вместо двойника."""

    links: dict[str, Link]

    def close(self) -> None:
        for evt in self.stop_events:
            evt.set()
        for thread in self.threads:
            thread.join(3.0)

    @property
    def link(self) -> Link:
        return self.links[_DEV]

    def heartbeats(self) -> int:
        """Число тактов настоящего драйвера: каждый такт пишет ``HB_PC``."""
        return sum(1 for kind, address in list(self.link.log) if kind == "write" and address == REG["HB_PC"])

    def run_ticks(self, n: int = 5) -> None:
        start = self.heartbeats()
        until(lambda: self.heartbeats() >= start + n, _WAIT_S, f"{n} тактов воркера {_DEV}")

    def servo_on(self) -> None:
        """«Серво ВКЛ» оператора — командой плагина."""
        method = getattr(self.plugin, self.plugin.commands["robot_servo"])
        reply = bounded(lambda: method({"device_id": _DEV, "on": True}))
        assert reply["status"] == "ok", reply

    def servo_values(self, since: int) -> list[int]:
        """Значения всех команд SERVO, ушедших роботу после отметки."""
        return [args[0] for name, args, _ack in list(self.link.commands)[since:] if name == "SERVO"]

    def stays(self, expected: list[dict], seconds: float = 0.4) -> None:
        """``readiness`` равен ``expected`` на всём окне (несколько тактов воркера)."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            assert self.readiness() == expected
            time.sleep(0.02)


@pytest.fixture
def make_servo_scene(tmp_path: Path) -> Iterator[Callable[..., ServoScene]]:
    scenes: list[ServoScene] = []

    def make(
        *,
        state: PluginState,
        params: dict[str, Any] | None = None,
        plain: bool = False,
        with_vfd: bool = False,
    ) -> ServoScene:
        registry = tmp_path / "devices.yaml"
        recipe: list[dict] = [
            {
                "id": _DEV,
                "name": _DEV,
                "kind": "robot",
                "protocol": "delta_v2",
                "transport": {"type": "tcp", "host": "127.0.0.1", "port": 50999, "unit_id": ROBOT_UNIT_ID},
                "params": {**_ROBOT_PARAMS, **(params or {})},
            }
        ]
        if with_vfd:
            recipe.append(
                {
                    "id": "belt",
                    "name": "belt",
                    "kind": "vfd",
                    "protocol": "gd20_bridge",
                    "transport": {"type": "bridge", "bridge": _DEV},
                    "params": {"poll_interval_s": 0.05},
                }
            )
        ctx = make_ctx({"registry_path": str(registry), "recipe_devices": recipe}, tmp_registry=registry)
        ctx.health = MagicMock()
        ctx.log_warning = MagicMock()
        plugin = DeviceHubPlugin()
        plugin.configure(ctx)
        scene = ServoScene(plugin=plugin, ctx=ctx, ids=[d["id"] for d in recipe])
        scene.links = {}
        scenes.append(scene)

        def build_robot(entry: Any, protocol: Any = None) -> Any:
            if plain:
                drv: Any = PlainDriver(entry, protocol)
            else:
                scene.links[entry.id] = Link()
                drv = RobotDriverV2(entry, protocol, transport=scene.links[entry.id])
            scene.drivers[entry.id] = drv
            return drv

        def build_vfd(entry: Any, protocol: Any = None) -> Any:
            drv = VfdDouble(entry)
            scene.drivers[entry.id] = drv
            return drv

        plugin._manager.register_driver_factory("robot", build_robot)
        plugin._manager.register_driver_factory("vfd", build_vfd)
        plugin.start(ctx)
        scene.connect_all()
        plugin.state = state
        return scene

    yield make
    for scene in reversed(scenes):
        scene.close()


def _servo_key_warnings(sc: ServoScene) -> list[Any]:
    return [c.args[0] for c in sc.ctx.log_warning.call_args_list if "servo_off_running" in str(c)]


# --- A1, A2: пауза ------------------------------------------------------------------------------------


def test_paused_failure_literal(make_servo_scene: Callable[..., ServoScene]) -> None:
    sc = make_servo_scene(state=PluginState.PAUSED)
    sc.start_worker()
    assert sc.drivers[_DEV].servo_state() == "off"  # предусловие стенда
    sc.wait_readiness(_OFF_FAILURE, _WAIT_S)
    sc.stays(_OFF_FAILURE)


def test_locked_text(make_servo_scene: Callable[..., ServoScene]) -> None:
    sc = make_servo_scene(state=PluginState.PAUSED)
    sc.start_worker()
    sc.run_ticks(2)
    sc.link.core.regs[REG["TLM_SERVO"]] = 1  # серво поднял сам робот, защёлка подключения стоит
    sc.wait_readiness(_LOCKED_FAILURE, _WAIT_S)
    assert sc.drivers[_DEV].servo_state() == "locked"
    sc.stays(_LOCKED_FAILURE)
    sc.servo_on()
    sc.wait_readiness([], _WAIT_S)
    assert sc.drivers[_DEV].servo_state() == "ready"
    sc.stays([])


# --- A3: в работе степень по ключу ---------------------------------------------------------------------


def test_no_key_running_is_failure(make_servo_scene: Callable[..., ServoScene]) -> None:
    """F2: нет ключа ``servo_off_running`` -> в работе остановка, без WARNING о ключе."""
    sc = make_servo_scene(state=PluginState.RUNNING)
    sc.start_worker()
    until(lambda: sc.readiness() != [], _WAIT_S, "причина серво в readiness")
    assert [r["severity"] for r in sc.readiness()] == ["failure"]
    sc.wait_readiness(_OFF_FAILURE, _WAIT_S)
    sc.stays(_OFF_FAILURE)
    assert _servo_key_warnings(sc) == []


@pytest.mark.parametrize("params", [{"servo_off_running": "warning"}], ids=["warning"])
def test_running_warning_default(make_servo_scene: Callable[..., ServoScene], params: dict) -> None:
    sc = make_servo_scene(state=PluginState.RUNNING, params=params)
    sc.start_worker()
    sc.wait_readiness(_OFF_OUT_OF_SPEC, _WAIT_S)
    sc.stays(_OFF_OUT_OF_SPEC)
    assert _servo_key_warnings(sc) == []


def test_running_stop_key(make_servo_scene: Callable[..., ServoScene]) -> None:
    sc = make_servo_scene(state=PluginState.RUNNING, params={"servo_off_running": "stop"})
    sc.start_worker()
    sc.wait_readiness(_OFF_FAILURE, _WAIT_S)
    sc.stays(_OFF_FAILURE)
    assert _servo_key_warnings(sc) == []


@pytest.mark.parametrize("value", ["halt", True], ids=["halt", "bool_true"])
def test_bad_key_stop_and_warning(make_servo_scene: Callable[..., ServoScene], value: Any) -> None:
    sc = make_servo_scene(state=PluginState.RUNNING, params={"servo_off_running": value})
    sc.start_worker()
    sc.wait_readiness(_OFF_FAILURE, _WAIT_S)
    sc.run_ticks(5)
    for _ in range(20):
        assert sc.readiness() == _OFF_FAILURE
    assert _servo_key_warnings(sc) == [_BAD_KEY_WARNING]


# --- A4: идёт пауза ------------------------------------------------------------------------------------


def test_pausing_flag_failure(make_servo_scene: Callable[..., ServoScene], monkeypatch: pytest.MonkeyPatch) -> None:
    sc = make_servo_scene(state=PluginState.RUNNING, params={"servo_off_running": "warning"})
    sc.start_worker()
    sc.wait_readiness(_OFF_OUT_OF_SPEC, _WAIT_S)

    entered, release = threading.Event(), threading.Event()

    def blocked_pause_all(deadline: float, *args: Any, **kwargs: Any) -> dict:
        entered.set()
        release.wait(30.0)
        return {}

    monkeypatch.setattr(sc.plugin._manager, "pause_all", blocked_pause_all)
    errors: list[BaseException] = []

    def run_pause() -> None:
        try:
            sc.plugin.pause(sc.ctx)
        except BaseException as exc:  # noqa: BLE001 — переносится в поток теста
            errors.append(exc)

    thread = threading.Thread(target=run_pause, daemon=True, name="s215a2-pause")
    thread.start()
    try:
        assert entered.wait(5.0), "pause не дошёл до pause_all"
        assert sc.plugin.state == PluginState.RUNNING
        during = sc.readiness()
    finally:
        release.set()
        thread.join(5.0)
    assert not thread.is_alive(), "pause не вернулся"
    assert errors == []
    assert during == _OFF_FAILURE

    sc.plugin.state = PluginState.PAUSED  # как оркестратор после возврата pause
    assert sc.readiness() == _OFF_FAILURE
    sc.resume()
    sc.plugin.state = PluginState.RUNNING  # как оркестратор после возврата resume
    sc.wait_readiness(_OFF_OUT_OF_SPEC, _WAIT_S)
    sc.stays(_OFF_OUT_OF_SPEC)


@pytest.mark.parametrize("how", ["sweep_raises", "device_error"])
def test_pausing_flag_cleared_when_pause_raises(
    make_servo_scene: Callable[..., ServoScene], monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    sc = make_servo_scene(state=PluginState.RUNNING, params={"servo_off_running": "warning"})
    sc.start_worker()
    sc.wait_readiness(_OFF_OUT_OF_SPEC, _WAIT_S)
    during: list[list[dict]] = []

    def failing_pause_all(deadline: float, *args: Any, **kwargs: Any) -> dict:
        during.append(sc.readiness())
        if how == "sweep_raises":
            raise RuntimeError("pause_all boom")
        return {_DEV: {"status": "error", "op": "stop", "message": "нет ответа к сроку"}}

    monkeypatch.setattr(sc.plugin._manager, "pause_all", failing_pause_all)
    run = sc.pause()
    assert isinstance(run.error, RuntimeError), f"pause вместо RuntimeError дал {run.error!r}"
    assert during == [_OFF_FAILURE]
    assert sc.plugin.state == PluginState.RUNNING
    sc.wait_readiness(_OFF_OUT_OF_SPEC, _WAIT_S)
    sc.stays(_OFF_OUT_OF_SPEC)


# --- A5: рождён в работе, обрыв и новое подключение ----------------------------------------------------


def test_born_running_reconnect_out_of_spec(make_servo_scene: Callable[..., ServoScene]) -> None:
    # resume не вызывается ни разу
    sc = make_servo_scene(state=PluginState.RUNNING, params={"servo_off_running": "warning"})
    sc.start_worker()
    sc.wait_readiness(_OFF_OUT_OF_SPEC, _WAIT_S)
    sc.servo_on()
    sc.wait_readiness([], _WAIT_S)
    assert sc.servo_values(0)[-1:] == [1]  # журнал команд видит «ВКЛ» оператора

    mark = len(sc.link.commands)
    sc.link.refuse = True
    sc.link.fail_next = True  # следующий обмен падает и рвёт связь
    sc.wait_readiness(_NOT_CONNECTED, _WAIT_S)
    sc.link.refuse = False
    sc.wait_readiness(_OFF_OUT_OF_SPEC, _WAIT_S)
    sc.run_ticks(5)
    sc.stays(_OFF_OUT_OF_SPEC)
    values = sc.servo_values(mark)
    assert 0 in values, f"новое подключение не писало SERVO 0: {values}"
    assert 1 not in values, f"после нового подключения роботу ушёл SERVO 1: {values}"


# --- A6: драйвер без servo_state (сторож) --------------------------------------------------------------


@pytest.mark.parametrize("state", [PluginState.RUNNING, PluginState.PAUSED], ids=["running", "paused"])
def test_non_base_driver_no_crash(make_servo_scene: Callable[..., ServoScene], state: PluginState) -> None:
    sc = make_servo_scene(state=state, plain=True)
    drv = sc.drivers[_DEV]
    assert not hasattr(drv, "servo_state")  # предусловие стенда
    sc.start_worker()
    until(lambda: drv.tick_count >= 6, _WAIT_S, "шесть тактов простого драйвера")
    sc.stays([])


# --- A7: связи нет; ПЧ (сторож) ------------------------------------------------------------------------


@pytest.mark.parametrize("state", [PluginState.RUNNING, PluginState.PAUSED], ids=["running", "paused"])
def test_disconnected_and_vfd_no_servo_reason(make_servo_scene: Callable[..., ServoScene], state: PluginState) -> None:
    sc = make_servo_scene(state=state, with_vfd=True)
    sc.start_worker(_DEV)
    sc.start_worker("belt")
    sc.run_ticks(3)
    sc.link.refuse = True
    sc.link.fail_next = True
    sc.wait_readiness(_NOT_CONNECTED, _WAIT_S)
    belt = sc.drivers["belt"]
    seen = belt.tick_count
    until(lambda: belt.tick_count >= seen + 5, _WAIT_S, "пять тактов ПЧ")
    sc.stays(_NOT_CONNECTED)
