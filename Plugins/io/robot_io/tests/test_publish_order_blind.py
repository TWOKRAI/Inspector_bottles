"""Слепая приёмка 1.5m-fix, B4: поздняя публикация state robot_io не затирает новую старой.

Тесты написаны до реализации по файлу приёмки. ``PluginContext`` настоящий, дублёр — только
``state_proxy``: он записывает значение на ВОЗВРАТЕ из ``merge``. Потоки — daemon с join(timeout).
"""

from __future__ import annotations

import threading
import time
from typing import Any

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_io.plugin import RobotIoPlugin


class _HoldingStateProxy:
    """``merge`` из потока ``held`` задерживается до ``release``; значение пишется на возврате."""

    def __init__(self) -> None:
        self.held: threading.Thread | None = None
        self.entered = threading.Event()
        self.release = threading.Event()
        self.written: list[int] = []

    def merge(self, path: str, data: dict, *args: Any, **kwargs: Any) -> None:
        value = data["jobs_dropped"]
        if threading.current_thread() is self.held:
            self.entered.set()
            self.release.wait(5.0)
        self.written.append(value)


class _Services:
    def __init__(self) -> None:
        self.name = "layout"
        self.worker_manager = None
        self.state_proxy: Any = None
        self.warnings: list[str] = []

    def log_debug(self, message: str, **kw: Any) -> None:
        return None

    def log_info(self, message: str, **kw: Any) -> None:
        return None

    def log_warning(self, message: str, **kw: Any) -> None:
        self.warnings.append(str(message))

    def log_error(self, message: str, **kw: Any) -> None:
        self.warnings.append(str(message))

    def log_critical(self, message: str, **kw: Any) -> None:
        self.warnings.append(str(message))

    def track_error(self, exc: BaseException, context: Any = None) -> None:
        return None


def test_b4_delayed_older_publish_does_not_overwrite_newer_value() -> None:
    proxy = _HoldingStateProxy()
    services = _Services()
    services.state_proxy = proxy
    ctx = PluginContext(
        services=services,
        config={"device_id": "robot_main", "forward_deque_maxlen": 2},
        plugin_name="robot_io",
    )
    ctx.state_proxy = proxy
    plugin = RobotIoPlugin()
    plugin.configure(ctx)

    first = threading.Thread(target=plugin._publish_state, daemon=True)
    second = threading.Thread(target=plugin._publish_state, daemon=True)
    proxy.held = first

    plugin._reg.jobs_dropped = 1
    started = time.monotonic()
    first.start()
    try:
        assert proxy.entered.wait(1.0), f"поток A не дошёл до merge: {services.warnings}"
        plugin._reg.jobs_dropped = 2
        second.start()
        second.join(0.5)
    finally:
        proxy.release.set()
    for thread in (first, second):
        thread.join(max(0.0, started + 2.0 - time.monotonic()))

    assert not first.is_alive() and not second.is_alive(), "потоки не завершились за 2 с"
    assert proxy.written, f"ни одной публикации: {services.warnings}"
    assert proxy.written[-1] == 2, f"записано по порядку возвратов: {proxy.written}"
