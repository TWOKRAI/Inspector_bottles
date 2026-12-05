"""Hazard-тесты автора 1.5m-race (D): замок счётчиков ``robot_draw`` не держится на health, логе и IPC.

Всё, что может зависнуть, идёт в daemon-потоке с ``join(timeout)``.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_draw.plugin import RobotDrawPlugin

_DEADLINE_S = 5.0


class _Services:
    """``hold`` — точка зависания: ``"health"`` (инцидент) или ``"log"`` (строка об отправке)."""

    def __init__(self) -> None:
        self.name = "drawing"
        self.worker_manager = None
        self.state_proxy = None
        self.hold = ""
        self.held = threading.Event()
        self.release = threading.Event()

    def _maybe_hold(self, point: str) -> None:
        if self.hold == point and not self.held.is_set():
            self.held.set()
            self.release.wait(_DEADLINE_S)

    def log_debug(self, message: str, **kw: Any) -> None:
        return None

    def log_info(self, message: str, **kw: Any) -> None:
        if "задание отправлено" in message:
            self._maybe_hold("log")

    def log_warning(self, message: str, **kw: Any) -> None:
        return None

    def log_error(self, message: str, **kw: Any) -> None:
        return None

    def log_critical(self, message: str, **kw: Any) -> None:
        return None

    def track_error(self, exc: BaseException, payload: Any = None) -> None:
        self._maybe_hold("health")


class _Client:
    def __init__(self, services: _Services) -> None:
        self.services = services

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        self.services._maybe_hold("ipc")
        return {"status": "ok"}


def _make() -> tuple[RobotDrawPlugin, _Services]:
    services = _Services()
    ctx = PluginContext(services=services, config={"device_id": "robot_main"}, plugin_name="robot_draw")
    plugin = RobotDrawPlugin()
    plugin.configure(ctx)
    return plugin, services


def _push(plugin: RobotDrawPlugin) -> None:
    plugin._armed = True
    plugin.process([{"draw_points": [{"x_mm": 1.0, "y_mm": 2.0, "pen": 1}]}])


def _start(call: Any) -> threading.Thread:
    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    return thread


def _done(thread: threading.Thread, timeout: float = _DEADLINE_S) -> bool:
    thread.join(timeout)
    return not thread.is_alive()


def _wait(predicate: Any) -> bool:
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def test_hanging_enqueue_incident_does_not_hold_counters_lock() -> None:
    plugin, services = _make()
    for _ in range(8):
        _push(plugin)
    services.hold = "health"
    producer = _start(lambda: _push(plugin))
    stop = threading.Event()
    try:
        assert services.held.wait(_DEADLINE_S)
        forwarder = _start(lambda: plugin._forwarder_loop(stop, threading.Event()))
        assert _wait(lambda: plugin._reg.jobs_dropped >= 2), "форвардер встал за чужим health"
    finally:
        stop.set()
        services.release.set()
    assert _done(producer) and _done(forwarder)


@pytest.mark.parametrize("point", ["ipc", "log"])
def test_hanging_forwarder_does_not_hold_counters_lock(point: str) -> None:
    plugin, services = _make()
    plugin._client = _Client(services)
    services.hold = point
    _push(plugin)
    stop = threading.Event()
    forwarder = _start(lambda: plugin._forwarder_loop(stop, threading.Event()))
    try:
        assert services.held.wait(_DEADLINE_S)
        for _ in range(8):
            _push(plugin)
        assert _done(_start(lambda: _push(plugin)), 1.0), f"счёт потери встал за форвардером ({point})"
        assert plugin._reg.jobs_dropped == 1
    finally:
        stop.set()
        services.release.set()
    assert _done(forwarder)
