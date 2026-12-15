"""Purpose: Проверить один переход для маршрута раскладки, моста ПЧ и независимого сортировщика."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from copy import deepcopy
from dataclasses import replace
from queue import Empty, SimpleQueue
from uuid import uuid4

from multiprocess_framework.modules.message_module import build_system_command_message
from multiprocess_framework.modules.process_module.plugins import ProcessModulePlugin
from Plugins.processing.word_layout.plugin import _permits_release
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_framework.modules.worker_module import ExecutionMode, ThreadConfig
from Plugins.hub.device_hub.client import DeviceHubClient
from Plugins.hub.device_hub.tests.test_operation_publisher import _level

from Plugins.hub.device_hub.tests.test_async_outcomes import _Sorter
from Plugins.hub.device_hub.tests.test_change_bridge import _Wire
from Plugins.processing.word_layout.tests import test_line_pm as line
from Services.device_hub.kinds import DeviceKind
from Services.device_hub.spi import OpSpec

from . import test_device_change_pm as paused
from . import test_device_change_running_pm as active

__all__ = []


class TicketSorter(_Sorter):
    pause_action = ("stop", {})
    OP_SPECS = (*_Sorter.OP_SPECS, OpSpec(name="stop", description="Stop sorter", immediate=True))

    def call(self, op, args):
        if op == "stop":
            return {"status": "ok" if self.operations_quiescent() else "error"}
        return super().call(op, args)

    def tick(self, stop_event=None):
        return {"quality": "good", "mode": self.entry.params["mode"]}


class MixedHub(active.ProbeHub):
    device_kinds = (
        *active.ProbeHub.device_kinds,
        DeviceKind(kind="sorter", prefix="sort", drivers={"*": TicketSorter}),
    )
    commands = {**active.ProbeHub.commands, "inspect_mixed": "cmd_inspect_mixed"}

    def configure(self, ctx):
        self.wires = []
        robot = next(kind for kind in self.device_kinds if kind.kind == "robot")

        def build(cls, entry, proto, context):
            if entry.id == "carrier":
                self.wires.append(_Wire())
                context = replace(context, options={**context.options, "transport": self.wires[-1]})
            return robot.build(cls, entry, proto, context)

        self.device_kinds = tuple(replace(k, build=build) if k is robot else k for k in self.device_kinds)
        super().configure(ctx)

    def cmd_inspect_mixed(self, data):
        sorter = self._manager.get_driver("sort_a")
        if data.get("finish"):
            sorter.complete()
        return dict(
            status="ok",
            mode=sorter.entry.params["mode"],
            events=sorter.operation_snapshot(time.time())[0]["events"],
            connected=[w.is_connected for w in self.wires],
            belt=self._manager.get_driver("belt").is_connected,
        )


class TicketFeeder(ProcessModulePlugin):
    """Отдельный процесс публикует свой допуск и отправляет ticket через IPC."""

    def configure(self, ctx):
        self.ctx = ctx
        self.route = ctx.config["route"]
        self.pending = SimpleQueue()
        self.lock = Lock()
        self.command_pending = False
        self.outstanding = set()
        self.window = {}
        self.change = ""
        self.phase = ""
        self.sender = ""
        self.arm = ""
        self.revision = ""
        self.released = False
        ctx.command_manager.register_command("feed_ticket", self._queue)
        ctx.command_manager.register_command("layout_migration", self._owner_transition)
        ctx.command_manager.register_command("io_migration", self._sender_transition)

    def _sender_transition(self, data):
        with self.lock:
            step = data["step"]
            if self.change != data["change_id"]:
                return {"status": "error"}
            if step == "begin" and data["snapshot"]["owner"] == "feed":
                self.sender = "draining"
            elif step == "pause" and self._drained():
                self.sender = "paused"
            elif step == "resume" and self.phase == "paused":
                self.sender = "rearming"
            elif step == "commit" and self.phase == "rearming" and self._live():
                self.sender = "committed"
            else:
                return {"status": "error"}
            return dict(status="ok", value=True)

    def _live(self):
        w = self.window
        return bool(
            self.arm
            and w.get("arm") == self.arm
            and w.get("accepting") is True
            and w.get("owner") == "feed"
            and w.get("run_token")
            and 0 <= time.time() - w["_fresh"]["src_ts"] < 0.4
        )

    def _drained(self):
        return (
            self._live()
            and not self.command_pending
            and self.pending.empty()
            and not self.outstanding
            and self.window.get("active") == []
        )

    def _owner_transition(self, data):
        with self.lock:
            step, key = data["step"], data["change_id"]
            if self.change and key != self.change:
                return {"status": "error"}
            value = True
            if step == "begin" and self._live() and not self.command_pending and self.pending.empty():
                self.change = key
                self.phase = "draining"
                value = dict(
                    subject="sort_a",
                    owner="feed",
                    arm=self.arm,
                    change_id=key,
                    pending=sorted(self.outstanding),
                )
            elif step == "pause" and self.sender == "paused" and self._drained():
                self.phase = "paused"
                self.arm = ""
            elif step == "resume" and self.sender == "rearming":
                self.phase = "rearming"
                self.arm = uuid4().hex
            elif step == "commit" and self.sender == "committed" and self._live():
                self.phase = "committed"
                self.revision = data["revision"]
            elif step == "status" and key == self.change:
                value = dict(
                    phase=self.phase,
                    arm=self.arm,
                    drained=self.phase == "draining" and self._drained(),
                    ready=self._live() and self.phase in ("rearming", "committed"),
                    paused=self.phase == "paused",
                    pending=self.window.get("active"),
                    sender_committed=self.sender == "committed",
                    committed=self.phase == "committed",
                    released=self.released,
                )
            else:
                return {"status": "error"}
            return dict(status="ok", value=value)

    def _queue(self, data):
        with self.lock:
            if self.change and not self.released:
                return {"status": "error"}
            self.pending.put(data)
            return {"status": "ok"}

    def start(self, ctx):
        config = ThreadConfig(execution_mode=ExecutionMode.LOOP)
        ctx.worker_manager.create_worker("ticket_pulse", self._pulse, config, auto_start=True)

    def _pulse(self, stop, pause):
        ctx = self.ctx
        client = DeviceHubClient(ctx, target_process="station", origin="line")
        arm = ""
        rev = 0
        while not stop.is_set():
            rev += 1
            window = (ctx.state_proxy.get(self.route["execution"], [{}], refresh=True, timeout=0.1) or [{}])[0]
            with self.lock:
                self.window = window
                for event in window.get("events", []):
                    if event["stage"] in ("done", "refused", "cancelled"):
                        self.outstanding.discard(event["ticket"])
                if not ctx.run_requested:
                    self.arm = ""
                elif self.phase != "paused" and not self.arm:
                    self.arm = uuid4().hex
                arm = self.arm
                check = self.phase == "committed" and not self.released and self._live()
            token = window.get("run_token", "") if arm and window.get("arm") == arm else ""
            if check:
                msg = build_system_command_message(
                    dict(cmd="device_change.get", change_id=self.change), sender=ctx.process_name
                )
                reply = ctx.router_manager.request(msg, timeout=0.08)
                if (
                    isinstance(reply, dict)
                    and reply.get("success") is True
                    and _permits_release(
                        reply.get("result"), self.change, self.revision, "sort_a", "feed", ctx.process_name
                    )
                ):
                    with self.lock:
                        self.released = self._live() and ctx.run_requested
            ctx.state_proxy.set(self.route["owner"], _level(arm, token, rev=rev))
            with self.lock:
                try:
                    args = self.pending.get_nowait()
                except Empty:
                    args = None
                self.command_pending = args is not None
            if args is not None:
                result = client.request("sort_bin", args)
                with self.lock:
                    self.command_pending = False
                    if result.get("stage") == "queued":
                        self.outstanding.add(args["ticket"])
                ctx.state_proxy.set(f"processes.feeder.state.reply.{args['ticket']}", result)
            stop.wait(0.1)


def test_one_revision_for_robot_bridge_and_ticket(tmp_path, monkeypatch):
    monkeypatch.setattr(line, "WordLayoutPlugin", active.ProbeLayout)
    monkeypatch.setattr(line, "RobotIoPlugin", active.ProbeSender)
    monkeypatch.setattr(paused, "ChangeProbeHub", MixedHub)
    target = paused._simulation(tmp_path, monkeypatch)
    new = [
        dict(
            id="carrier",
            name="carrier",
            kind="robot",
            protocol="delta_universal3",
            transport=dict(type="tcp", host="127.0.0.1"),
            params=dict(word_order="little", poll_interval_s=0.25),
        ),
        dict(
            id="belt", name="belt", kind="vfd", protocol="gd20_bridge", transport=dict(type="bridge", bridge="carrier")
        ),
        dict(id="sort_a", name="Sorter", kind="sorter", params=dict(mode=2)),
    ]
    old = deepcopy(new)
    old[0]["params"]["poll_interval_s"] = 0.1
    children = line._children(tmp_path, journal=False)
    hub = children["station"]["config"]["plugins"][0]
    hub["recipe_devices"].extend(old)
    route = MixedHub.device_kinds[-1].operation_route(
        "sort_a",
        "local",
        sender="feeder",
        owner="processes.feeder.state.owner",
        transfer="processes.feeder.state.results",
    )
    hub["config"]["operation_routes"].append(route)
    children["feeder"] = line._child(TicketFeeder, "ticket_feeder")
    children["feeder"]["config"]["plugins"] = [line._plugin(TicketFeeder, "ticket_feeder", route=route)]
    target["processes"].append({"process_name": "feeder", "plugins": children["feeder"]["config"]["plugins"]})
    target["devices"].extend(new)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):

        def window():
            return store.get(route["execution"], [{}])[0]

        def feed(ticket, token):
            args = dict(device_id="sort_a", ticket=ticket, bin=1, run_token=token)
            envelope = dict(type="command", command="feed_ticket", sender=pm.name, targets=["feeder"], data=args)
            assert pm.router_manager.request(envelope, timeout=2)["result"]["status"] == "ok"
            path = f"processes.feeder.state.reply.{ticket}"
            assert _wait_until(lambda: store.get(path, None) is not None, 3), window()
            return store.get(path)

        assert _wait_until(lambda: window().get("owner") == "feed", 8)
        line._start(pm, store)
        request = paused._request
        before = request(pm, "inspect_mixed", {})
        assert before["connected"] == [True] and before["mode"] == 2 and before["belt"]
        assert _wait_until(lambda: window().get("accepting"), 3), window()
        token = window()["run_token"]
        queued = feed("abc", token)
        assert queued["stage"] == "queued", queued
        assert _wait_until(lambda: bool(window().get("active")), 2)
        initial = request(pm, "device_list", {"sync_status": True})["device_sync"]
        key = uuid4().hex
        result = pm._device_changes.migrate(target, change_id=key, expected_revision=initial["revision"])
        assert result["success"], (result, pm._run_detail_snapshot())
        assert set(pm._device_changes.get(change_id=key)["affected"]) == {"rv2", "carrier", "belt"}
        assert window()["active"][0]["ticket"] == "abc" and window()["run_token"] == token
        after = request(pm, "inspect_mixed", {"finish": True})
        assert after["connected"] == [False, True] and after["mode"] == 2 and after["belt"]
        assert [e["stage"] for e in after["events"]] == ["queued", "sent", "done"]
        assert all(e["ticket"] == "abc" and "job_id" not in e for e in after["events"])
        assert _wait_until(lambda: not window()["active"], 2)
        assert request(pm, "vfd_get_status", {"device_id": "belt"})["status"] == "ok"

        assert pm._cmd_system_run_stop()["success"]
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", pm._run_stop_timeout() + 3), (
            pm._run_detail_snapshot()
        )
        assert _wait_until(lambda: not window().get("run_token"), 3), window()
        pm._topology_manager.configure(diff_fn=lambda *_: {"has_changes": False}, commands_fn=lambda *_: [])
        altered = deepcopy(target)
        altered["devices"].pop()
        refusal = pm._cmd_topology_apply({"topology_dict": altered})
        assert refusal["success"] is False and refusal["error"] == "device_change", refusal
        assert "требуется перезапуск" in refusal["message"], refusal
        assert request(pm, "inspect_mixed", {}) == after

        target["devices"][-1]["params"]["mode"] = 3
        result = pm._cmd_topology_apply({"topology_dict": target})
        assert result["success"] and result["device_sync"]["status"] == "applied", result
        updated = request(pm, "inspect_mixed", {})
        assert updated["mode"] == 3 and updated["events"] == after["events"]
        line._start(pm, store)
        assert _wait_until(lambda: window().get("accepting"), 3), window()
        assert window()["run_token"] != token
        assert feed("previous-token", token)["stage"] == "refused"
        assert feed("new-ticket", window()["run_token"])["stage"] == "queued"
        after = request(pm, "inspect_mixed", {"finish": True})
        assert [(e["ticket"], e["stage"]) for e in after["events"][-3:]] == [
            ("new-ticket", "queued"),
            ("new-ticket", "sent"),
            ("new-ticket", "done"),
        ]
        token = window()["run_token"]
        assert feed("during", token)["stage"] == "queued"
        assert _wait_until(lambda: bool(window().get("active")), 2)
        key = uuid4().hex
        target["devices"][-1]["params"]["mode"] = 4
        previous = request(pm, "device_list", {"sync_status": True})["device_sync"]["revision"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(pm._device_changes.migrate, target, change_id=key, expected_revision=previous)
            captured = _wait_until(
                lambda: pm._device_changes.get(change_id=key).get("reservations", {}).get("sort_a") == ["during"], 3
            )
            assert captured, pm._device_changes.get(change_id=key)
            assert request(pm, "inspect_mixed", {})["mode"] == 3
            assert not future.done()
            request(pm, "inspect_mixed", {"finish": True})
            result = future.result(timeout=12)
        assert result["success"], (result, pm._run_detail_snapshot(), window())
        current = request(pm, "inspect_mixed", {})
        assert current["mode"] == 4 and window()["run_token"] != token
        assert [e["stage"] for e in current["events"] if e["ticket"] == "during"] == ["queued", "sent", "done"]
        assert feed("expired", token)["stage"] == "refused"
        assert feed("next", window()["run_token"])["stage"] == "queued"
        request(pm, "inspect_mixed", {"finish": True})
        assert not (tmp_path / "issued.txt").exists()
