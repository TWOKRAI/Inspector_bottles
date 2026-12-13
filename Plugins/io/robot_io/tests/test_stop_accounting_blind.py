"""Слепая приёмка до реализации: останов robot_io не теряет задания молча.

Строки S1–S8 приёмки, по тесту на строку. Дизайна исправления автор тестов не видел.
Судим только наблюдаемое: регистры, инциденты на ``services.track_error``, публикации
``state_proxy.merge``, запросы к клиенту хаба, длительность и завершение потоков.
Ожидаемые значения — литералы. ``PluginContext`` настоящий; фейки — только слоты services,
state_proxy, worker_manager и клиент хаба.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_io.plugin import RobotIoPlugin

_DEADLINE_S = 5.0
_CLIENT_PATH = "Plugins.io.robot_io.plugin.DeviceHubClient"


# ------------------------------------------------------------------ #
# Стенд
# ------------------------------------------------------------------ #


class _StateProxy:
    def __init__(self) -> None:
        self.merges: list[tuple[str, dict]] = []

    def merge(self, path: str, data: dict, *args: Any, **kwargs: Any) -> None:
        self.merges.append((path, dict(data)))


class _WorkerManager:
    """Запоминает воркеры, сам их не запускает."""

    def __init__(self) -> None:
        self.workers: dict[str, Callable[..., None]] = {}

    def create_worker(self, name: str, target: Callable[..., None], config: Any = None, **kwargs: Any) -> None:
        self.workers[name] = target


class _Services:
    def __init__(self) -> None:
        self.name = "layout"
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
    """Клиент хаба: помнит запросы, отвечает ok."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        self.calls.append((command, dict(args or {})))
        return {"status": "ok"}


class _BlockingClient(_Client):
    """Запрос висит до ``release``; ``entered`` — форвардер уже внутри request."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        reply = super().request(command, args, timeout)
        self.entered.set()
        self.release.wait(10.0)
        return reply


def _make(cls: type[RobotIoPlugin] = RobotIoPlugin) -> tuple[Any, PluginContext, _Services]:
    services = _Services()
    ctx = PluginContext(services=services, config={"device_id": "robot_main"}, plugin_name="robot_io")
    plugin = cls()
    plugin.configure(ctx)
    return plugin, ctx, services


def _job(char: str, slot: int) -> dict:
    return {"robot_job": {"x_mm": 1.0, "y_mm": 0.0, "char": char, "slot": slot}}


def _spawn(fn: Callable[[], object]) -> tuple[threading.Thread, list[BaseException]]:
    failures: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            failures.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, failures


def _join(thread: threading.Thread, failures: list[BaseException], what: str) -> None:
    thread.join(timeout=_DEADLINE_S)
    assert not thread.is_alive(), f"{what}: поток завис"
    if failures:
        raise failures[0]


def _call(fn: Callable[[], object], what: str) -> float:
    """Вызов, который может зависнуть: daemon-поток и join с дедлайном. Возвращает длительность."""
    started = time.monotonic()
    thread, failures = _spawn(fn)
    _join(thread, failures, what)
    return time.monotonic() - started


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _sent_by_probe_forwarder(plugin: Any) -> int:
    """Что ещё лежит в очереди по факту: прогнать форвардер с новым клиентом, посчитать запросы."""
    probe = _Client()
    plugin._client = probe
    stop = threading.Event()
    thread, failures = _spawn(lambda: plugin._forwarder_loop(stop, threading.Event()))
    time.sleep(0.3)
    stop.set()
    _join(thread, failures, "пробный форвардер")
    return len(probe.calls)


def _contexts(services: _Services) -> list[Any]:
    return [payload.get("context") for _exc, payload in list(services.incidents)]


def _by_context(services: _Services, context: str) -> list[tuple[BaseException, dict]]:
    return [(exc, payload) for exc, payload in list(services.incidents) if payload.get("context") == context]


def _snapshot(plugin: Any, services: _Services) -> dict:
    reg = plugin._reg
    return {
        "jobs_dropped": reg.jobs_dropped,
        "queue_len": reg.queue_len,
        "forward_ok": reg.forward_ok,
        "last_dropped_job": reg.last_dropped_job,
        "incidents": [(type(exc).__name__, payload.get("context"), str(exc)) for exc, payload in services.incidents],
        "merges": [(data.get("jobs_dropped"), data.get("forward_ok")) for _path, data in services.state_proxy.merges],
    }


# ------------------------------------------------------------------ #
# S1–S3: что делает shutdown с очередью
# ------------------------------------------------------------------ #


def test_s1_shutdown_accounts_for_queued_jobs_once() -> None:
    plugin, ctx, services = _make()
    for slot in (1, 2, 3):
        plugin.process([_job("А", slot)])

    _call(lambda: plugin.shutdown(ctx), "shutdown")

    expected = {
        "jobs_dropped": 3,
        "queue_len": 0,
        "forward_ok": False,
        "last_dropped_job": "буква 'А', ячейка 3: отменено при останове",
        "incidents": [
            (
                "ResourceUnavailable",
                "robot_io.forward.cancelled",
                "RobotIoPlugin: отменено при останове заданий: 3: "
                "буква 'А', ячейка 1; буква 'А', ячейка 2; буква 'А', ячейка 3",
            )
        ],
        "merges": [(3, False)],
    }
    assert _snapshot(plugin, services) == expected

    _call(lambda: plugin.shutdown(ctx), "второй shutdown")

    assert _snapshot(plugin, services) == expected


def test_s2_shutdown_names_first_five_of_seven_jobs() -> None:
    plugin, ctx, services = _make()
    for slot in (1, 2, 3, 4, 5, 6, 7):
        plugin.process([_job("А", slot)])

    _call(lambda: plugin.shutdown(ctx), "shutdown")

    messages = [str(exc) for exc, _payload in services.incidents]
    assert len(messages) == 1, f"инциденты: {messages}"
    text = messages[0]
    assert ": 7: " in text
    assert text.endswith("буква 'А', ячейка 5 и ещё 2")
    assert "ячейка 6" not in text
    assert "ячейка 7" not in text


def test_s3_shutdown_with_empty_queue_is_silent() -> None:
    plugin, ctx, services = _make()

    _call(lambda: plugin.shutdown(ctx), "shutdown")

    assert _snapshot(plugin, services) == {
        "jobs_dropped": 0,
        "queue_len": 0,
        "forward_ok": True,
        "last_dropped_job": "",
        "incidents": [],
        "merges": [],
    }


# ------------------------------------------------------------------ #
# S4–S5b: приём задания после останова
# ------------------------------------------------------------------ #


def test_s4_process_after_shutdown_drops_loudly_until_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin, ctx, services = _make()
    _call(lambda: plugin.shutdown(ctx), "shutdown")
    dropped_before = plugin._reg.jobs_dropped
    incidents_before = len(services.incidents)

    _call(lambda: plugin.process([_job("Б", 1)]), "process после shutdown")

    new = services.incidents[incidents_before:]
    assert {
        "queue_len": plugin._reg.queue_len,
        "dropped_delta": plugin._reg.jobs_dropped - dropped_before,
        "new_incidents": [(payload.get("context"), payload.get("job")) for _exc, payload in new],
    } == {
        "queue_len": 0,
        "dropped_delta": 1,
        "new_incidents": [("robot_io.forward.after_stop", "буква 'Б', ячейка 1")],
    }

    monkeypatch.setattr(_CLIENT_PATH, lambda _ctx, *, target_process, origin: _Client())
    _call(lambda: plugin.start(ctx), "start")
    dropped_before = plugin._reg.jobs_dropped
    incidents_before = len(services.incidents)

    _call(lambda: plugin.process([_job("Б", 2)]), "process после start")

    assert plugin._reg.queue_len == 1
    assert services.incidents[incidents_before:] == []
    assert plugin._reg.jobs_dropped - dropped_before == 0


class _GateLock:
    """Обёртка над настоящим замком: первый вход потока-производителя ждёт ``go``."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.producer: threading.Thread | None = None
        self.at_lock = threading.Event()
        self.go = threading.Event()

    def _gate(self) -> None:
        if threading.current_thread() is self.producer and not self.at_lock.is_set():
            self.at_lock.set()
            self.go.wait(2.0)

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        self._gate()
        return self.real.acquire(*args, **kwargs)

    def release(self) -> None:
        self.real.release()

    def locked(self) -> bool:
        return self.real.locked()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc_info: object) -> None:
        self.release()


def test_s5_shutdown_between_process_and_enqueue_drops_as_after_stop() -> None:
    plugin, ctx, services = _make()
    gate = _GateLock(plugin._deque_lock)
    plugin._deque_lock = gate
    failures: list[BaseException] = []

    def produce() -> None:
        try:
            plugin.process([_job("А", 1)])
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            failures.append(exc)

    producer = threading.Thread(target=produce, daemon=True)
    gate.producer = producer
    producer.start()
    assert gate.at_lock.wait(_DEADLINE_S), "производитель не дошёл до _deque_lock"

    _call(lambda: plugin.shutdown(ctx), "shutdown")
    gate.go.set()
    _join(producer, failures, "производитель")

    observed = {
        "queue_len": plugin._reg.queue_len,
        "jobs_dropped": plugin._reg.jobs_dropped,
        "incident_contexts": _contexts(services),
    }
    observed["sent_by_probe"] = _sent_by_probe_forwarder(plugin)
    assert observed == {
        "queue_len": 0,
        "jobs_dropped": 1,
        "incident_contexts": ["robot_io.forward.after_stop"],
        "sent_by_probe": 0,
    }


def test_s5b_thousand_jobs_around_shutdown_are_all_accounted() -> None:
    plugin, ctx, _services = _make()
    half = threading.Event()
    stopped = threading.Event()
    produced: list[int] = []

    def produce() -> None:
        for i in range(1000):
            if i == 500:
                half.set()
            if i == 750:
                # Гарантия «посередине»: последние 250 заданий приходят уже после возврата shutdown.
                assert stopped.wait(_DEADLINE_S), "shutdown не вернулся"
            plugin.process([_job("А", i)])
            produced.append(i)

    producer, failures = _spawn(produce)
    assert half.wait(_DEADLINE_S), "производитель не дошёл до середины"
    _call(lambda: plugin.shutdown(ctx), "shutdown")
    stopped.set()
    _join(producer, failures, "производитель")

    assert len(produced) == 1000
    observed = {
        "accounted": plugin._reg.jobs_forwarded + plugin._reg.jobs_dropped,
        "queue_len": plugin._reg.queue_len,
    }
    observed["sent_by_probe"] = _sent_by_probe_forwarder(plugin)
    assert observed == {"accounted": 1000, "queue_len": 0, "sent_by_probe": 0}


# ------------------------------------------------------------------ #
# S6: клиент исчезает между проверкой и запросом
# ------------------------------------------------------------------ #


class _VanishingClientPlugin(RobotIoPlugin):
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


def test_s6_forwarder_uses_the_client_it_checked() -> None:
    plugin, _ctx, _services = _make(_VanishingClientPlugin)
    plugin.process([_job("А", 1)])
    client = _Client()
    plugin.probe_client = client

    stop = threading.Event()
    thread, failures = _spawn(lambda: plugin._forwarder_loop(stop, threading.Event()))
    reg = plugin._reg
    handled = _wait_until(lambda: reg.jobs_forwarded + reg.jobs_dropped >= 1)
    time.sleep(0.05)
    stop.set()
    _join(thread, failures, "форвардер")

    assert handled, "форвардер не обработал задание"
    assert {
        "requests": len(client.calls),
        "jobs_forwarded": reg.jobs_forwarded,
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "last_error": reg.last_error,
    } == {"requests": 1, "jobs_forwarded": 1, "jobs_dropped": 0, "hub_errors": 0, "last_error": ""}


# ------------------------------------------------------------------ #
# S7–S8: задание в отправке на момент останова
# ------------------------------------------------------------------ #


def test_s7_shutdown_during_request_reports_unknown_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin, ctx, services = _make()
    client = _BlockingClient()
    monkeypatch.setattr(_CLIENT_PATH, lambda _ctx, *, target_process, origin: client)
    _call(lambda: plugin.start(ctx), "start")
    target = services.worker_manager.workers["job_forwarder"]
    plugin.process([_job("В", 2)])
    stop = threading.Event()
    forwarder, failures = _spawn(lambda: target(stop, threading.Event()))
    try:
        assert client.entered.wait(_DEADLINE_S), "форвардер не вошёл в request"

        elapsed = _call(lambda: plugin.shutdown(ctx), "shutdown")

        assert elapsed < 1.0, f"shutdown занял {elapsed:.2f} с"
        in_flight = _by_context(services, "robot_io.forward.in_flight_at_stop")
        assert [str(exc) for exc, _payload in in_flight] == [
            "RobotIoPlugin: останов во время отправки задания (буква 'В', ячейка 2): исход неизвестен"
        ]
        assert plugin._reg.jobs_dropped == 0
    finally:
        stop.set()
        client.release.set()
    _join(forwarder, failures, "форвардер")

    assert plugin._reg.jobs_forwarded == 1
    assert plugin._reg.jobs_dropped == 0


def test_s8_shutdown_without_job_in_flight_reports_nothing_in_flight() -> None:
    """Контроль: может быть зелёным и до исправления."""
    plugin, ctx, services = _make()

    _call(lambda: plugin.shutdown(ctx), "shutdown")

    assert _by_context(services, "robot_io.forward.in_flight_at_stop") == []
