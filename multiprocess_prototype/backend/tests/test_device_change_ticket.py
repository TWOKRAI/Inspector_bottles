"""Purpose: Смена самого сортировщика с активным ticket. Вручную подаются только решения PM и уровни владельца."""

from __future__ import annotations

import time
from uuid import uuid4

import pytest

from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_framework.modules.worker_module import WorkerManager
from multiprocess_framework.modules.worker_module.executor_manager import ExecutorManager
from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.conftest import make_ctx
from Plugins.hub.device_hub.tests.test_operation_publisher import _level
from Services.device_hub.kinds import DeviceKind

from .test_device_change_mixed_pm import TicketSorter

__all__ = []


class _TicketHub(DeviceHubPlugin):
    device_kinds = (
        *DeviceHubPlugin.device_kinds,
        DeviceKind(kind="sorter", prefix="sort", drivers={"*": TicketSorter}),
    )


@pytest.fixture
def stand(tmp_path):
    route = _TicketHub.device_kinds[-1].operation_route(
        "sort_a", "local", sender="feeder", owner="feeder.owner", transfer="feeder.results"
    )
    initial = dict(id="sort_a", name="Sorter", kind="sorter", params=dict(mode=2))
    config = dict(recipe_devices=[initial], recipe_origin="recipe:line", operation_routes=[route])
    ctx = make_ctx(config, tmp_registry=tmp_path / "hub.yaml")
    ctx.run_requested = True
    hub = _TicketHub()
    workers = WorkerManager("ticket-workers")
    workers.initialize()
    executors = ExecutorManager("ticket-executors", worker_manager=workers)
    executors.initialize()
    try:
        executors.create("device_io", {"max_workers": 4, "max_pending_per_key": 2, "preempt_on_pause": True})
        ctx.services.executor_manager = executors
        hub.configure(ctx)
        # Шаги супервизора и публикации выполняет тест. Воркеры устройства и барьер настоящие.
        hub.start(ctx)
        ctx.worker_manager = workers
        hub._process_conn_queue()
        hub._ensure_device_workers()
        publisher = hub._operation_publishers["sort_a"]

        def pulse(rev, arm="", token=""):
            ctx.state_proxy.get.return_value = _level(arm, token, rev=rev)
            publisher.publish_once()
            return hub._manager.get_driver("sort_a").operation_snapshot(time.time())[0]

        publisher.stop()
        pulse(1)
        publisher.resume()
        pulse(2, "first")
        # Первое предложение токена содержится в заголовке издателя до открытия допуска.
        token = publisher._gate.token
        assert token and pulse(3, "first", token)["accepting"]
        status = hub._change.status()
        plan = dict(
            target=ctx.process_name,
            devices=[dict(initial, params=dict(mode=3))],
            origin=config["recipe_origin"],
            previous=status["revision"],
            revision=uuid4().hex,
            change_id=uuid4().hex,
            phase="boundary",
            boot=status["boot"],
            routes=status["routes"],
            affected=["sort_a"],
            deadline=time.monotonic() + 8,
        )
        ctx.router_manager.request.return_value = {"success": True, "result": plan}
        yield hub, plan, pulse, token
    finally:
        try:
            hub.shutdown(ctx)
        finally:
            executors.shutdown()
            workers.shutdown()


@pytest.mark.parametrize("outcome", ["done", "unknown", "stop"])
def test_ticket_survives_own_settings_change(stand, outcome):
    hub, plan, pulse, token = stand
    change, manager = hub._change, hub._manager
    old = manager.get_driver("sort_a")
    writer = old.operations
    args = dict(ticket="abc", bin=1, run_token=token)
    with old.observe_operation("bin", args) as receipt:
        assert manager.call("sort_a", "bin", args)["stage"] == "queued"
        assert manager.call("sort_a", "bin", args)["duplicate"]
    assert receipt.accepted and receipt.terminal is None
    item = old.pending
    with writer.lock:
        assert writer.transition(item, "sent")
    assert change.submit({"change_id": plan["change_id"]}, running=True)["status"] == "ok"
    change.advance()
    assert change.phase == "draining", change.status()
    assert manager.get_driver("sort_a") is old and old.is_connected
    assert manager.call("sort_a", "bin", dict(args, ticket="early"))["stage"] == "refused"
    assert receipt.terminal is None
    if outcome == "stop":
        change.stop()
    with writer.lock:
        if outcome == "unknown":
            assert writer.transition(item, "unknown", "operation.lost_done")
        else:
            assert writer.transition(item, "done")
        assert not writer.transition(item, "done")
    assert receipt.terminal["ticket"] == "abc"
    assert receipt.terminal["stage"] == ("unknown" if outcome == "unknown" else "done")
    if outcome != "done":
        if outcome == "unknown":
            change.advance()
            assert change.phase == "draining" and writer.unresolved_reason == "operation.lost_done"
            change.stop()
        change.advance()
        assert change.phase == "hold" and change.prevents_start
        assert manager.get_driver("sort_a") is old and manager.get("sort_a").params["mode"] == 2
        assert manager.call("sort_a", "bin", args)["stage"] == "refused"
        return

    def paused():
        change.advance()
        return change.phase == "paused"

    assert _wait_until(paused, 1), (change.reason, change.status())
    pulse(4)
    hub._ctx.router_manager.request.return_value = dict(success=True, result=dict(plan, phase="install"))
    change.advance()
    assert change.phase == "connecting", change.status()
    new = manager.get_driver("sort_a")
    assert not old.is_connected and new is not old and new.is_connected
    assert new.operations.ledger is writer.ledger and not writer.current
    assert new.entry.params["mode"] == 3 and manager.get("sort_a").params["mode"] == 2
    assert new.call("bin", args)["stage"] == "refused"
    pulse(5)
    change.advance()
    assert change.phase == "ready", change.status()
    decision = dict(plan, phase="commit", decision="commit")
    hub._ctx.router_manager.request.return_value = dict(success=True, result=decision)
    change.advance()
    assert change.phase == "applied", change.status()
    hub._ensure_device_workers()
    assert _wait_until(lambda: change.status()["awaiting_tick"] == [], 2)
    assert change.revision == plan["revision"] and manager.get("sort_a").params["mode"] == 3
    pulse(6, "second")
    next_token = hub._operation_publishers["sort_a"]._gate.token
    assert next_token and next_token != token
    window = pulse(7, "second", next_token)
    assert window["accepting"] and not window["active"]
    assert [(e["ticket"], e["stage"]) for e in window["events"]] == [
        ("abc", "queued"),
        ("abc", "sent"),
        ("abc", "done"),
    ]
    assert all(e["run_token"] == token and "job_id" not in e for e in window["events"])
    with writer.lock:
        assert not writer.transition(item, "done")
    assert manager.call("sort_a", "bin", args)["stage"] == "refused"
    # Вход команд линии использует ту же квитанцию для журнала и результата PM.
    ctx = hub._ctx
    options = hub.command_options("sort_bin")
    ctx.command_manager.get_command_info.side_effect = None
    ctx.command_manager.get_command_info.return_value = dict(
        expects_full_message=options["expects_full_message"],
        metadata=dict(options["metadata"], executor=options["executor"], key_from=options["key_from"]),
    )
    ctx.router_manager.request.return_value = dict(success=True, result=dict(status="ok"))
    envelope = dict(
        origin="line",
        command="sort_bin",
        sender="feeder",
        data=dict(args, device_id="sort_a", ticket="xyz", run_token=next_token),
    )
    assert hub.cmd_sort_bin(envelope)["stage"] == "queued"
    issue = ctx.router_manager.request.call_args.args[0]["data"]
    assert issue["step"] == "issue" and issue["revision"] == plan["revision"]
    assert issue["items"] == [dict(key="xyz", op="bin", result_key="ticket")]
    assert hub.cmd_sort_bin(envelope)["duplicate"]
    new.complete()
    hub._operation_audit.drain()
    final = ctx.router_manager.send_async.call_args.args[0]["data"]
    assert final == dict(issue, step="terminal", outcome="done")
    assert receipt.terminal["ticket"] == "abc" and receipt.terminal["stage"] == "done"
