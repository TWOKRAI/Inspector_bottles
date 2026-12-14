"""Hazard-тесты автора 1.5m-fix (B): замок публикации state ``robot_io``.

``PluginContext`` настоящий. Всё, что может зависнуть, идёт в daemon-потоке с ``join(timeout)``.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from multiprocess_framework.modules.router_module.core.router_manager import RouterManager
from multiprocess_framework.modules.state_store_module.proxy.state_proxy import StateProxy
from Plugins.io.robot_io.plugin import RobotIoPlugin

_DEADLINE_S = 5.0
_BLOCKED_WINDOW_S = 0.2


class _Services:
    def __init__(self) -> None:
        self.name = "layout"
        self.worker_manager = None
        self.state_proxy: Any = None
        self.warnings: list[str] = []
        self.warning_gate: threading.Event | None = None
        self.warning_entered = threading.Event()

    def log_debug(self, message: str, **kw: Any) -> None:
        return None

    def log_info(self, message: str, **kw: Any) -> None:
        return None

    def log_warning(self, message: str, **kw: Any) -> None:
        self.warnings.append(str(message))
        if self.warning_gate is not None:
            self.warning_entered.set()
            self.warning_gate.wait(_DEADLINE_S)

    def log_error(self, message: str, **kw: Any) -> None:
        self.warnings.append(str(message))

    def log_critical(self, message: str, **kw: Any) -> None:
        self.warnings.append(str(message))

    def track_error(self, exc: BaseException, context: Any = None) -> None:
        return None


class _HoldingProxy:
    """Первый ``merge`` стоит до ``release``; остальные проходят сразу."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.written: list[dict] = []
        self._first = threading.Lock()

    def merge(self, path: str, data: dict) -> None:
        if self._first.acquire(blocking=False):
            self.entered.set()
            self.release.wait(_DEADLINE_S)
        self.written.append(dict(data))


def _make(proxy: Any, maxlen: int = 1, cls: type[RobotIoPlugin] = RobotIoPlugin) -> tuple[Any, _Services]:
    services = _Services()
    services.state_proxy = proxy
    ctx = PluginContext(
        services=services,
        config={"device_id": "robot_main", "forward_deque_maxlen": maxlen},
        plugin_name="robot_io",
    )
    ctx.state_proxy = proxy
    plugin = cls()
    plugin.configure(ctx)
    return plugin, services


def _job(x: float) -> list[dict]:
    return [{"robot_job": {"x_mm": x, "y_mm": 0.0}}]


def _start(call: Any) -> threading.Thread:
    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    return thread


def _done(thread: threading.Thread, timeout: float = _DEADLINE_S) -> bool:
    thread.join(timeout)
    return not thread.is_alive()


def test_enqueue_passes_while_forwarder_publish_hangs_in_merge() -> None:
    """Публикация не держит ``_deque_lock``: задание без вытеснения ложится в очередь, пока ``merge`` висит."""
    proxy = _HoldingProxy()
    plugin, _ = _make(proxy, maxlen=2)
    publisher = _start(plugin._publish_state)
    try:
        assert proxy.entered.wait(_DEADLINE_S)
        assert _done(_start(lambda: plugin.process(_job(1.0))), 1.0), "process() встал за чужой публикацией"
        assert _done(_start(plugin._count_dropped), 1.0), "счётчик потерь встал за чужой публикацией"
        assert [job["x_mm"] for job in plugin._deque] == [1.0]
    finally:
        proxy.release.set()
    assert _done(publisher)


def test_synchronous_merge_callback_can_request_fresh_snapshot():
    written = []

    class Proxy:
        def merge(self, path, value):
            written.append(value["jobs_dropped"])
            if len(written) == 1:
                plugin._count_dropped()
            plugin._publish_state()

    plugin, _ = _make(Proxy())
    assert _done(_start(plugin._publish_state), 1.0)
    assert written == [0, 1]


def test_evicting_process_puts_job_first_then_waits_only_for_publish_order() -> None:
    """С вытеснением ``process()`` ждёт ``_publish_lock``, но новое задание уже в очереди и очередь свободна."""
    proxy = _HoldingProxy()
    plugin, _ = _make(proxy, maxlen=1)
    plugin._deque.append({"x_mm": 1.0})
    publisher = _start(plugin._publish_state)
    try:
        assert proxy.entered.wait(_DEADLINE_S)
        producer = _start(lambda: plugin.process(_job(2.0)))
        assert not _done(producer, _BLOCKED_WINDOW_S), "вытеснение опубликовало state мимо порядка"
        assert [job["x_mm"] for job in plugin._deque] == [2.0]
        assert _done(_start(plugin._count_dropped), 1.0), "_deque_lock удержан на время ожидания публикации"
    finally:
        proxy.release.set()
    assert _done(publisher) and _done(producer)
    assert proxy.written[-1]["jobs_dropped"] == 2


class _SlowFlagPlugin(RobotIoPlugin):
    """Чтение ``_publish_failed`` ждёт соперника на барьере: без сериализации оба увидят ``False``."""

    flag_barrier: threading.Barrier | None = None
    flag_value = False

    @property
    def _publish_failed(self) -> bool:
        value = self.flag_value
        if self.flag_barrier is not None:
            try:
                self.flag_barrier.wait(_BLOCKED_WINDOW_S)
            except threading.BrokenBarrierError:
                pass
        return value

    @_publish_failed.setter
    def _publish_failed(self, value: bool) -> None:
        self.flag_value = value


class _FailingProxy:
    def merge(self, path: str, data: dict) -> None:
        raise RuntimeError("state недоступен")


def _warnings_of_two_failing_publishes(publish_lock: Any = None) -> list[str]:
    plugin, services = _make(_FailingProxy(), cls=_SlowFlagPlugin)
    if publish_lock is not None:
        plugin._publish_lock = publish_lock
    plugin.flag_barrier = threading.Barrier(2)
    threads = [_start(plugin._publish_state), _start(plugin._publish_state)]
    assert all(_done(thread) for thread in threads)
    return services.warnings


def test_concurrent_publish_failures_give_one_warning() -> None:
    """P1. Флаг «раз на переход» проверяется и ставится под замком публикации: два потока — одна строка."""
    assert _warnings_of_two_failing_publishes() == [
        "RobotIoPlugin: сбой публикации state robot_io: RuntimeError: state недоступен"
    ]


def test_concurrent_publish_failures_control_without_publish_lock_gives_two() -> None:
    """P1, контроль приёма: без замка тот же сценарий даёт две строки, значит тест выше замок держит."""
    assert len(_warnings_of_two_failing_publishes(contextlib.nullcontext())) == 2


def test_hanging_failure_log_does_not_hold_publish_lock() -> None:
    plugin, services = _make(_FailingProxy())
    services.warning_gate = threading.Event()
    first = _start(plugin._publish_state)
    try:
        assert services.warning_entered.wait(_DEADLINE_S)
        assert _done(_start(plugin._publish_state), 2.0), "вторая публикация встала за чужим логом"
    finally:
        services.warning_gate.set()
    assert _done(first)


def test_real_state_proxy_merge_returns_while_router_sender_is_stuck() -> None:
    """Настоящие ``StateProxy`` и ``RouterManager``: отправка висит в потоке отправителя, публикации идут."""
    router = RouterManager(manager_name="layout_router")
    entered, release = threading.Event(), threading.Event()

    def stuck(message: dict) -> dict:
        entered.set()
        release.wait(_DEADLINE_S)
        return message

    router.add_send_middleware(stuck)
    assert router.initialize()
    try:
        proxy = StateProxy("layout", router=router)
        assert proxy.initialize()
        plugin, services = _make(proxy)
        assert _done(_start(plugin._publish_state), 1.0)
        assert entered.wait(_DEADLINE_S), "сообщение не дошло до потока отправителя"

        def publish_many() -> None:
            for _ in range(50):
                plugin._publish_state()

        assert _done(_start(publish_many), 2.0), "merge ждёт отправку"
        assert services.warnings == []
    finally:
        release.set()
        router.shutdown()
