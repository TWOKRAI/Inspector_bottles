"""Hazard-тесты автора 1.5m-race (D): учёт заданий ``robot_io`` при останове.

``PluginContext`` настоящий; инциденты снимаются на ``services.track_error``. Всё, что может зависнуть, идёт в
daemon-потоке с ``join(timeout)``.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_io.plugin import RobotIoPlugin

_DEADLINE_S = 5.0
_IN_FLIGHT = "robot_io.forward.in_flight_at_stop"
_CANCELLED = "robot_io.forward.cancelled"


class _Services:
    def __init__(self) -> None:
        self.name = "layout"
        self.worker_manager = None
        self.state_proxy = None
        self.incidents: list[tuple[str, str]] = []
        self.hold_context: str | None = None
        self.held = threading.Event()
        self.release = threading.Event()

    def log_debug(self, message: str, **kw: Any) -> None:
        return None

    def log_info(self, message: str, **kw: Any) -> None:
        return None

    def log_warning(self, message: str, **kw: Any) -> None:
        return None

    def log_error(self, message: str, **kw: Any) -> None:
        return None

    def log_critical(self, message: str, **kw: Any) -> None:
        return None

    def track_error(self, exc: BaseException, payload: Any = None) -> None:
        context = dict(payload or {}).get("context")
        self.incidents.append((context, str(exc)))
        if context == self.hold_context:
            self.held.set()
            self.release.wait(_DEADLINE_S)

    def contexts(self) -> list[str]:
        return [context for context, _text in list(self.incidents)]


class _Client:
    """``reply``: словарь — ответ, исключение — бросается, ``None`` — негодный ответ хаба."""

    def __init__(self, reply: Any, hang: bool = False) -> None:
        self.reply = reply
        self.entered = threading.Event()
        self.release = threading.Event()
        if not hang:
            self.release.set()

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> Any:
        self.entered.set()
        self.release.wait(_DEADLINE_S)
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def _make() -> tuple[RobotIoPlugin, PluginContext, _Services]:
    services = _Services()
    ctx = PluginContext(services=services, config={"device_id": "robot_main"}, plugin_name="robot_io")
    plugin = RobotIoPlugin()
    plugin.configure(ctx)
    return plugin, ctx, services


def _job(slot: int) -> list[dict]:
    return [{"robot_job": {"x_mm": 1.0, "y_mm": 0.0, "char": "Г", "slot": slot}}]


def _start(call: Any) -> tuple[threading.Thread, list[BaseException]]:
    failures: list[BaseException] = []

    def run() -> None:
        try:
            call()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            failures.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, failures


def _done(thread: threading.Thread, timeout: float = _DEADLINE_S) -> bool:
    thread.join(timeout)
    return not thread.is_alive()


def _wait(predicate: Any, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


@pytest.mark.parametrize(
    "client, counted",
    [
        (_Client({"status": "ok"}), (1, 0)),
        (_Client({"status": "error", "message": "серво"}), (0, 1)),
        (_Client(RuntimeError("таймаут")), (0, 1)),
        (None, (0, 1)),
    ],
    ids=["ok", "refused", "raised", "no_client"],
)
def test_s9_finished_job_is_not_reported_in_flight_by_later_shutdown(client: Any, counted: tuple[int, int]) -> None:
    plugin, ctx, services = _make()
    plugin._client = client
    plugin.process(_job(1))
    stop = threading.Event()
    forwarder, failures = _start(lambda: plugin._forwarder_loop(stop, threading.Event()))
    reg = plugin._reg
    assert _wait(lambda: reg.jobs_forwarded + reg.jobs_dropped >= 1)
    stop.set()
    assert _done(forwarder) and failures == []

    assert _done(_start(lambda: plugin.shutdown(ctx))[0])

    assert (reg.jobs_forwarded, reg.jobs_dropped) == counted
    assert _IN_FLIGHT not in services.contexts()


def test_unexpected_failure_before_accounting_still_removes_in_flight_mark() -> None:
    """Негодный ответ хаба роняет проход до учёта: пометка не переживает задание."""
    plugin, ctx, services = _make()
    plugin._client = _Client(None)
    plugin.process(_job(1))
    forwarder, failures = _start(lambda: plugin._forwarder_loop(threading.Event(), threading.Event()))
    assert _done(forwarder)
    assert [type(exc) for exc in failures] == [AttributeError]

    assert _done(_start(lambda: plugin.shutdown(ctx))[0])

    assert _IN_FLIGHT not in services.contexts()


def test_shutdown_during_failure_report_of_counted_job_does_not_call_it_unknown() -> None:
    """Пометка снимается вместе со счётом, а не после health и публикации."""
    plugin, ctx, services = _make()
    plugin._client = _Client({"status": "error", "message": "серво"})
    services.hold_context = "robot_io.forward.refused"
    plugin.process(_job(1))
    stop = threading.Event()
    forwarder, failures = _start(lambda: plugin._forwarder_loop(stop, threading.Event()))
    try:
        assert services.held.wait(_DEADLINE_S)
        assert _done(_start(lambda: plugin.shutdown(ctx))[0], 1.0)
        assert _IN_FLIGHT not in services.contexts()
        assert plugin._reg.jobs_dropped == 1
    finally:
        stop.set()
        services.release.set()
    assert _done(forwarder) and failures == []


def test_second_shutdown_during_request_does_not_name_the_job_twice() -> None:
    plugin, ctx, services = _make()
    client = _Client(RuntimeError("таймаут"), hang=True)
    plugin._client = client
    plugin.process(_job(1))
    stop = threading.Event()
    forwarder, failures = _start(lambda: plugin._forwarder_loop(stop, threading.Event()))
    try:
        assert client.entered.wait(_DEADLINE_S)
        for _ in range(2):
            assert _done(_start(lambda: plugin.shutdown(ctx))[0], 1.0)
        assert services.contexts() == [_IN_FLIGHT]
    finally:
        stop.set()
        client.release.set()
    assert _done(forwarder) and failures == []
    assert (plugin._reg.jobs_forwarded, plugin._reg.jobs_dropped) == (0, 1)
    assert services.contexts() == [_IN_FLIGHT, "robot_io.forward"]


class _PauseAfterFirstSection:
    """Настоящий замок; поток-производитель после ПЕРВОГО выхода из секции ждёт ``go``."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.producer: threading.Thread | None = None
        self.left = threading.Event()
        self.go = threading.Event()

    def __enter__(self) -> None:
        self.real.acquire()

    def __exit__(self, *exc_info: object) -> None:
        self.real.release()
        if threading.current_thread() is self.producer and not self.left.is_set():
            self.left.set()
            self.go.wait(_DEADLINE_S)


def test_closed_check_and_append_are_one_critical_section() -> None:
    """Разнеси проверку ``_closed`` и вставку по двум секциям — задание ляжет в уже отменённую очередь."""
    plugin, ctx, services = _make()
    lock = _PauseAfterFirstSection(plugin._deque_lock)
    plugin._deque_lock = lock
    producer = threading.Thread(target=lambda: plugin.process(_job(1)), daemon=True)
    lock.producer = producer
    producer.start()
    try:
        assert lock.left.wait(_DEADLINE_S)
        assert _done(_start(lambda: plugin.shutdown(ctx))[0], 1.0)
    finally:
        lock.go.set()
    assert _done(producer)

    assert list(plugin._deque) == []
    assert (plugin._reg.jobs_forwarded, plugin._reg.jobs_dropped) == (0, 1)
    assert services.contexts() == [_CANCELLED]


def test_hanging_cancel_report_does_not_hold_deque_lock() -> None:
    plugin, ctx, services = _make()
    services.hold_context = _CANCELLED
    plugin.process(_job(1))
    stopper, failures = _start(lambda: plugin.shutdown(ctx))
    try:
        assert services.held.wait(_DEADLINE_S)
        assert _done(_start(lambda: plugin.process(_job(2)))[0], 1.0), "_deque_lock удержан на время health"
    finally:
        services.release.set()
    assert _done(stopper) and failures == []
    assert plugin._reg.jobs_dropped == 2
