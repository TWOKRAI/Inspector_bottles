"""P6: вытеснение и отсутствие клиента — одна громкая запись на каждую потерю."""

from __future__ import annotations

import threading

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_io.plugin import RobotIoPlugin
from Plugins.io.robot_io.tests.test_c104_real_objects import _Client, _Services, _run_forwarder


def _make_plugin(maxlen: int = 64) -> tuple[RobotIoPlugin, PluginContext, _Services, _Client]:
    services = _Services()
    ctx = PluginContext(
        services=services,
        config={"device_id": "robot_main", "forward_deque_maxlen": maxlen},
        plugin_name="robot_io",
    )
    ctx.state_proxy = services.state_proxy
    plugin = RobotIoPlugin()
    plugin.configure(ctx)
    client = _Client([])
    plugin._client = client
    return plugin, ctx, services, client


def _job(char: str, slot: int) -> dict:
    return {"robot_job": {"pick_x_mm": 1.0, "pick_y_mm": 2.0, "char": char, "slot": slot}}


def _health_lines(services: _Services) -> list[str]:
    return [text for _level, text in services.logs.records if "RobotIoPlugin: задание потеряно" in text]


def test_evictions_are_loud_with_the_evicted_label() -> None:
    plugin, _ctx, services, _client = _make_plugin(maxlen=2)

    for slot in range(5):
        plugin.process([_job("Е", slot)])

    assert plugin._reg.jobs_dropped == 3
    assert plugin._reg.last_dropped_job == "буква 'Е', ячейка 2: вытеснено из очереди"
    assert [message for _etype, message, _ctx in services.errors.incidents] == [
        "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 0): вытеснено из очереди",
        "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 1): вытеснено из очереди",
        "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): вытеснено из очереди",
    ]
    assert _health_lines(services) == [
        "[health] ResourceUnavailable @ robot_io.forward.evicted: "
        "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 0): вытеснено из очереди",
        "[health] ResourceUnavailable @ robot_io.forward.evicted: "
        "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 1): вытеснено из очереди",
        "[health] ResourceUnavailable @ robot_io.forward.evicted: "
        "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): вытеснено из очереди",
    ]


def test_no_client_is_loud_and_visible_in_state() -> None:
    plugin, _ctx, services, client = _make_plugin()
    plugin._client = None
    plugin.process([_job("Е", 2)])

    _run_forwarder(plugin, client, total_calls=0)

    assert plugin._reg.jobs_dropped == 1
    assert plugin._reg.last_dropped_job == "буква 'Е', ячейка 2: нет клиента хаба"
    assert plugin._reg.forward_ok is False
    assert [(etype, message) for etype, message, _ctx in services.errors.incidents] == [
        ("ResourceUnavailable", "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): нет клиента хаба")
    ]
    assert _health_lines(services) == [
        "[health] ResourceUnavailable @ robot_io.forward.no_client: "
        "RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): нет клиента хаба"
    ]
    assert services.state_proxy.merges[-1][1]["last_dropped_job"] == "буква 'Е', ячейка 2: нет клиента хаба"


def test_two_writers_drop_count_equals_warning_count() -> None:
    plugin, _ctx, services, _client = _make_plugin(maxlen=2)
    errors: list[BaseException] = []

    def write(char: str) -> None:
        try:
            for slot in range(1000):
                plugin.process([_job(char, slot)])
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(char,), daemon=True) for char in ("А", "Б")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10.0)
        assert not thread.is_alive(), "писатель не завершился за 10 с"

    assert errors == []
    assert plugin._reg.jobs_dropped == 1998
    assert len(services.errors.incidents) == 1998
    assert len(_health_lines(services)) == 1998
    assert plugin._reg.jobs_dropped == len(_health_lines(services))


def test_interleaved_evictions_do_not_report_the_same_job_twice() -> None:
    """Второй писатель не входит между чтением вытесняемого и append первого."""
    plugin, _ctx, services, _client = _make_plugin(maxlen=2)
    first_read = threading.Event()
    second_read = threading.Event()
    release_first = threading.Event()

    class InterleavedDeque(type(plugin._deque)):
        def __getitem__(self, index):
            value = super().__getitem__(index)
            if not first_read.is_set():
                first_read.set()
                if not release_first.wait(2.0):
                    raise TimeoutError("первый писатель не отпущен")
            else:
                second_read.set()
            return value

    queue = InterleavedDeque(maxlen=2)
    queue.append({"_label": "исходное 0"})
    queue.append({"_label": "исходное 1"})
    plugin._deque = queue
    errors: list[BaseException] = []

    def write(label: str) -> None:
        try:
            plugin._enqueue({"_label": label})
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=write, args=("новое А",), daemon=True)
    second = threading.Thread(target=write, args=("новое Б",), daemon=True)
    first.start()
    assert first_read.wait(1.0), "первый писатель не дошёл до чтения"
    second.start()
    second_read.wait(0.2)
    release_first.set()
    for thread in (first, second):
        thread.join(timeout=2.0)
        assert not thread.is_alive(), "писатель не завершился за 2 с"

    assert errors == []
    assert [message for _etype, message, _ctx in services.errors.incidents] == [
        "RobotIoPlugin: задание потеряно (исходное 0): вытеснено из очереди",
        "RobotIoPlugin: задание потеряно (исходное 1): вытеснено из очереди",
    ]
