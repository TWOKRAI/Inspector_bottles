"""DeviceKind extension and F8f runtime metadata through the production hub registrar."""

from __future__ import annotations

import pytest
from Services.device_hub.tests.test_robot_driver_v2 import driver_scope  # noqa: F401
from Services.device_hub.tests.test_v2_job_outcomes import _armed, _job, _events, _OWNER

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.message_module import MessageContractRegistry
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.tests.test_plugin_command_contract import _ctx, _Services
from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.test_stop_not_blocked import make_rig, _Reply  # noqa: F401
from Services.device_hub import kinds, spi
from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.manager import DeviceManager

__all__ = []


class _Sorter(BaseDeviceDriver):
    kind = "sorter"
    ASYNC_OPS = frozenset({"bin"})
    OP_SPECS = (
        spi.OpSpec(
            name="bin",
            description="Sort by ticket",
            args_schema=("ticket", "bin"),
            result_key="ticket",
            output="sorting.{device_id}.outcomes",
        ),
    )
    connected = False

    @property
    def is_connected(self):
        return self.connected

    def connect(self):
        self.connected = True
        return True

    def disconnect(self):
        self.connected = False

    def tick(self, stop_event=None):
        return None

    def call(self, op, args):
        with self.operations.lock:
            item, reply = self.operations.admit(op, args)
            if item is not None:
                self.pending = item
            return reply

    def complete(self):
        with self.operations.lock:
            assert self.operations.transition(self.pending, "sent")
            assert self.operations.transition(self.pending, "done")
            assert not self.operations.transition(self.pending, "done")


class _Hub(DeviceHubPlugin):
    device_kinds = (*kinds.DEFAULT_KINDS, kinds.DeviceKind(kind="sorter", prefix="sort", drivers={"*": _Sorter}))


def test_same_dispatch_contract_without_layout():
    hub = _Hub()
    for name in ("robot_enqueue_job", "robot_return_job", "sort_bin", "vfd_set_freq"):
        options = hub.command_options(name)
        assert (options["executor"], options["key_from"]) == ("device_io", "device_id")
    assert hub.command_options("vfd_stop")["preempts"] == "device_io"
    manager = DeviceManager(store=None, kinds=_Hub.device_kinds)
    manager.upsert({"kind": "sorter", "id": "sort_a", "name": "Sorter"})
    assert manager.connect("sort_a")
    try:
        driver = manager.get_driver("sort_a")
        args = dict(ticket="abc", bin=1, run_token="t1")
        assert manager.call("sort_a", "bin", args)["stage"] == "refused"
        assert driver.open_operations("feed", "a1", "t1", driver._clock() + 10)
        assert manager.call("sort_a", "bin", args) == dict(status="ok", stage="queued", ticket="abc")
        assert manager.call("sort_a", "bin", args)["duplicate"]
        assert driver.operation_snapshot(0)[0]["active"][0]["ticket"] == "abc"
        driver.complete()
        events = driver.operation_snapshot(0)[0]["events"]
        assert [e["stage"] for e in events] == ["queued", "sent", "done"]
        assert all(e["ticket"] == "abc" and "job_id" not in e for e in events)
        assert manager.call("sort_a", "bin", args)["stage"] == "done"
        assert manager.call("sort_a", "bin", dict(args, bin=2))["stage"] == "unknown"
        driver.close_operations("stop")
        assert not driver.open_operations("feed", "a1", "t1", driver._clock() + 10)
        assert manager.call("sort_a", "bin", dict(args, ticket="next"))["stage"] == "refused"
    finally:
        manager.disconnect("sort_a")


def test_line_without_metadata_cannot_become_manual(make_rig, monkeypatch):  # noqa: F811
    rig = make_rig()
    rig.factory("robot", rig._build)
    driver = rig.add("r1", "robot")
    calls = []

    def call(op, args):
        calls.append((op, args))
        return {"status": "ok"}

    monkeypatch.setattr(driver, "call", call)
    data = {"device_id": "r1", "x_mm": 300, "y_mm": 0}
    request = dict(command="robot_enqueue_job", origin="line", sender="layout", data=data)
    response = rig.cm.handle_command(request)
    assert not calls, calls
    assert response.get("status") == "error" or response.get("success") is False


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("robot_enqueue_job", "job_id"),
        ("robot_return_job", "job_id"),
        ("vfd_set_freq", None),
        ("sort_bin", "ticket"),
        ("vfd_stop", None),
        ("robot_stop", None),
        ("robot_abort", None),
        ("device_safe_stop_all", None),
        ("robot_park_all", None),
    ],
)
@pytest.mark.parametrize("configured", [True, False])
def test_real_hub_operation_metadata(name, key, configured, make_rig):  # noqa: F811
    services = _Services(name="devices", router_manager=object())
    cm = CommandManager("devices", executors=make_rig().em if configured else None)
    cm.initialize()
    services.command_manager = cm
    services.contract_registry = MessageContractRegistry()
    try:
        hub = _Hub()
        hub._auto_register_commands(_ctx(services, plugin_name=hub.name))
        BuiltinCommands(services)._register_introspect_commands()
        reply = cm.handle_command({"command": "introspect.capabilities", "data": {}})
        assert reply["success"]
        catalog = {e["name"]: e for e in reply["commands"]}
        assert {"sort_bin", "robot_enqueue_job", "robot_return_job", "vfd_set_freq"} <= catalog.keys()
        entry = catalog[name]
        if not configured:
            assert "operation" not in entry
            return
        operation = entry.get("operation", {})
        assert operation.get("mode") == ("async" if key else "sync"), entry
        assert operation["stop_class"] is (
            name in {"vfd_stop", "robot_stop", "robot_abort", "device_safe_stop_all", "robot_park_all"}
        )
        if not name.endswith("_all"):
            assert operation["order_by"] == "device_id"
        if key:
            assert operation["key"] == key and operation["type"] == "OperationSnapshot"
            assert operation["output"] == (
                "sorting.{device_id}.outcomes" if key == "ticket" else "devices.state.{device_id}.job_outcomes"
            )
        else:
            assert "key" not in operation and "output" not in operation
    finally:
        cm.shutdown()


@pytest.mark.parametrize("reply", [{"status": "ok", "echo": False}, {"status": "ok", "deferred": True}])
def test_pause_requires_confirmation(reply, monkeypatch):
    manager = DeviceManager(store=None)
    monkeypatch.setattr(manager, "call", lambda *_args: reply)
    result = {}
    manager._pause_one("robot_main", "stop", {}, result)
    assert result["robot_main"]["status"] != "ok"


def test_qualified_line_reaches_driver_once(make_rig):  # noqa: F811
    rig = make_rig()
    driver, client = _armed()
    rig.factory("robot", lambda *_: driver)
    rig.upsert("rv2", "robot", "delta_v2")
    assert rig.connect("rv2")
    if not driver.operation_snapshot(0)[0]["accepting"]:
        assert driver.open_operations(_OWNER, "a2", "t2", driver._clock() + 10)
    payload = dict(_job(1), device_id="rv2", run_token=driver.operations.token)
    for n in range(2):
        response = _Reply()
        answer = rig.cm.handle_command(
            dict(
                command="robot_enqueue_job", sender="layout", origin="line", data=dict(payload, correlation_id=str(n))
            ),
            reply=response,
        )
        assert response.done.wait(1), (answer, response.items)
        assert _events(driver) == [("1", "queued")], response.items
    driver.tick(None)
    assert len(client.cvt) == 1
    assert _events(driver) == [("1", "queued"), ("1", "sent"), ("1", "done")]
