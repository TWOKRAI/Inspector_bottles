"""DeviceKind extension and F8f runtime metadata through the production hub registrar."""

from __future__ import annotations

import pytest

from multiprocess_framework.modules.command_module.core.command_manager import CommandManager
from multiprocess_framework.modules.message_module import MessageContractRegistry
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.tests.test_plugin_command_contract import _ctx, _Services
from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Plugins.hub.device_hub.tests.test_stop_not_blocked import make_rig  # noqa: F401
from Services.device_hub import kinds, spi
from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.manager import DeviceManager

__all__ = []


class _Sorter(BaseDeviceDriver):
    kind = "sorter"
    OP_SPECS = (spi.OpSpec(name="bin", description="Sort by ticket", args_schema=("ticket", "bin")),)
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
        return {"status": "ok", "op": op, **args}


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
        assert manager.call("sort_a", "bin", {"ticket": "abc", "bin": 1}) == {
            "status": "ok",
            "op": "bin",
            "ticket": "abc",
            "bin": 1,
        }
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
    ("name", "key"), [("robot_enqueue_job", "job_id"), ("robot_return_job", "job_id"), ("vfd_set_freq", None)]
)
def test_real_hub_operation_metadata(name, key):
    services = _Services(name="devices", router_manager=object())
    cm = CommandManager("devices")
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
        operation = entry.get("operation", {})
        assert operation.get("mode") == ("async" if key else "sync"), entry
        if key:
            assert operation["key"] == key and operation["type"] == "OperationSnapshot"
            assert operation["output"] == "devices.state.{device_id}.job_outcomes"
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
