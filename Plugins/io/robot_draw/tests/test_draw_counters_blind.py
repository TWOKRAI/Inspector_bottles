"""Слепая приёмка до реализации: счётчики robot_draw не врут при двух потоках.

Строки D1–D2 приёмки, по тесту на строку. Дизайна исправления автор тестов не видел.
Судим только регистры плагина и запросы к клиенту хаба. Ожидаемые значения — литералы.
``PluginContext`` настоящий; фейки — только слоты services, state_proxy, worker_manager
и клиент хаба. Очередь заполняется через ``process()``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_draw.plugin import RobotDrawPlugin

_DEADLINE_S = 5.0


class _StateProxy:
    def merge(self, path: str, data: dict, *args: Any, **kwargs: Any) -> None:
        pass


class _WorkerManager:
    def create_worker(self, name: str, target: Callable[..., None], config: Any = None, **kwargs: Any) -> None:
        pass


class _Services:
    def __init__(self) -> None:
        self.name = "drawing"
        self.worker_manager = _WorkerManager()
        self.state_proxy = _StateProxy()
        self.incidents: list[tuple[BaseException, dict]] = []

    def log_debug(self, message: str, **kw: Any) -> None:
        pass

    def log_info(self, message: str, **kw: Any) -> None:
        pass

    def log_warning(self, message: str, **kw: Any) -> None:
        pass

    def log_error(self, message: str, **kw: Any) -> None:
        pass

    def log_critical(self, message: str, **kw: Any) -> None:
        pass

    def track_error(self, exc: BaseException, payload: Any = None) -> None:
        self.incidents.append((exc, dict(payload or {})))


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        self.calls.append((command, dict(args or {})))
        return {"status": "ok"}


def _make(cls: type[RobotDrawPlugin] = RobotDrawPlugin) -> Any:
    services = _Services()
    ctx = PluginContext(services=services, config={"device_id": "robot_main"}, plugin_name="robot_draw")
    plugin = cls()
    plugin.configure(ctx)
    return plugin


def _items() -> list[dict]:
    return [{"draw_points": [{"x_mm": 1.0, "y_mm": 2.0, "pen": 1}]}]


def _spawn(fn: Callable[[], object]) -> tuple[threading.Thread, list[BaseException]]:
    failures: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            failures.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    return thread, failures


def _join(thread: threading.Thread, failures: list[BaseException], what: str) -> None:
    thread.join(timeout=_DEADLINE_S)
    assert not thread.is_alive(), f"{what}: поток завис"
    if failures:
        raise failures[0]


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


class _SlowDropCounter:
    """Обёртка регистра: чтение ``jobs_dropped`` снимает значение и ждёт соперника на барьере.

    Остальные атрибуты — настоящего регистра. Первое обращение форвардера к счётчику взводит
    его ``stop``: цикл доделывает текущий проход и выходит, второй проход не начинается.
    """

    def __init__(self, real: Any) -> None:
        object.__setattr__(self, "real", real)
        object.__setattr__(self, "barrier", threading.Barrier(2))
        object.__setattr__(self, "forwarder", None)
        object.__setattr__(self, "forwarder_stop", threading.Event())

    def _end_pass_if_forwarder(self) -> None:
        if threading.current_thread() is self.forwarder:
            self.forwarder_stop.set()

    def __getattr__(self, name: str) -> Any:
        value = getattr(self.real, name)
        if name == "jobs_dropped":
            self._end_pass_if_forwarder()
            try:
                self.barrier.wait(0.2)
            except threading.BrokenBarrierError:
                pass
        return value

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("forwarder", "forwarder_stop"):
            object.__setattr__(self, name, value)
            return
        setattr(self.real, name, value)
        if name == "jobs_dropped":
            self._end_pass_if_forwarder()


def test_d1_concurrent_drops_from_process_and_forwarder_are_both_counted() -> None:
    plugin = _make()
    for _ in range(8):
        plugin._armed = True
        plugin.process(_items())
    real = plugin._reg
    assert (real.queue_len, real.jobs_dropped) == (8, 0), "предусловие: очередь полна, потерь ещё нет"
    wrapper = _SlowDropCounter(real)
    plugin._reg = wrapper
    plugin._armed = True
    plugin._client = None

    producer, producer_failures = _spawn(lambda: plugin.process(_items()))
    forwarder, forwarder_failures = _spawn(lambda: plugin._forwarder_loop(wrapper.forwarder_stop, threading.Event()))
    wrapper.forwarder = forwarder
    producer.start()
    time.sleep(0.05)
    forwarder.start()
    try:
        _join(producer, producer_failures, "process")
        _join(forwarder, forwarder_failures, "форвардер")
    finally:
        wrapper.forwarder_stop.set()

    assert real.jobs_dropped == 2


class _VanishingClientPlugin(RobotDrawPlugin):
    """После взвода первое чтение ``_client`` отдаёт клиента, все следующие — None."""

    probe_client: _Client | None = None
    probe_reads = 0
    stored_client: Any = None

    @property
    def _client(self) -> Any:
        if self.probe_client is None:
            return self.stored_client
        self.probe_reads += 1
        return self.probe_client if self.probe_reads == 1 else None

    @_client.setter
    def _client(self, value: Any) -> None:
        self.stored_client = value


def test_d2_forwarder_uses_the_client_it_checked() -> None:
    plugin = _make(_VanishingClientPlugin)
    plugin._armed = True
    plugin.process(_items())
    reg = plugin._reg
    assert reg.queue_len == 1, "предусловие: одно задание в очереди"
    client = _Client()
    plugin.probe_client = client

    stop = threading.Event()
    thread, failures = _spawn(lambda: plugin._forwarder_loop(stop, threading.Event()))
    thread.start()
    handled = _wait_until(lambda: reg.jobs_sent + reg.jobs_dropped >= 1)
    time.sleep(0.05)
    stop.set()
    _join(thread, failures, "форвардер")

    assert handled, "форвардер не обработал задание"
    assert {
        "requests": len(client.calls),
        "jobs_sent": reg.jobs_sent,
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
    } == {"requests": 1, "jobs_sent": 1, "jobs_dropped": 0, "hub_errors": 0}
