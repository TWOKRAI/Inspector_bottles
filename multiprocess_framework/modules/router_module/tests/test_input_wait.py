"""Ожидание входа не забирает пакеты у receive и не слушает чужие очереди."""

import multiprocessing
import queue
from types import SimpleNamespace

from ..channels.queue_channel import QueueChannel
from ..core.router_manager import RouterManager


def test_wait_uses_only_selected_inputs_and_preserves_delivery():
    ctx = multiprocessing.get_context("spawn")
    router = RouterManager(manager_name="worker", process=SimpleNamespace(name="worker"))
    queues = {name: ctx.Queue() for name in ("worker_system", "worker_state", "worker_data", "other_state")}
    channels = ["system", "state"]
    try:
        for name, q in queues.items():
            router.register_channel(QueueChannel(name, q))
        router.register_channel(QueueChannel("worker_alias", queues["worker_state"]))
        router.initialize()
        assert router.wait_for_input(0, channel_types=["state", "alias"]) is False
        queues["other_state"].put({"other": True})
        queues["worker_data"].put({"frame": True})
        assert router.wait_for_input(0.02, channel_types=channels) is False
        queues["worker_state"].put({"type": "event", "command": "probe", "data": {"rev": 42}})
        assert router.wait_for_input(2, channel_types=channels) is True
        (message,) = router.receive(channel_types=channels, return_messages=False)
        assert message["data"] == {"rev": 42}
        assert router.wait_for_input(0, channel_types=channels) is False
        assert queues["worker_data"].get(timeout=1) == {"frame": True}
        assert queues["other_state"].get(timeout=1) == {"other": True}
        queues["worker_state"].close()
        assert router.wait_for_input(0, channel_types=channels) is None
    finally:
        router.shutdown()
        for q in queues.values():
            q.close()
            q.join_thread()


def test_mixed_transports_fall_back_to_poll():
    router = RouterManager(manager_name="worker")
    q = multiprocessing.get_context("spawn").Queue()
    try:
        router.register_channel(QueueChannel("worker_system", q))
        router.register_channel(QueueChannel("worker_state", queue.Queue()))
        router.initialize()
        assert router.wait_for_input(0, channel_types=["system", "state"]) is None
        assert router.wait_for_input(0, channel_types=["missing"]) is None
    finally:
        router.shutdown()
        q.close()
        q.join_thread()
