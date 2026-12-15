"""Purpose: Проверить F7a в работе на закрытом стенде. Команды перехода существуют только в этом тесте."""

from __future__ import annotations

import threading
from copy import deepcopy
from uuid import uuid4

import pytest

from multiprocess_framework.modules.app_module.store import ManifestStore
from multiprocess_framework.modules.process_module.plugins import PluginRegistry, Port, ProcessModulePlugin
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_prototype.backend.assembly import BlueprintAssembler, FullReplacePlanner
from multiprocess_prototype.backend.assembly.assembler import topology_structure
from multiprocess_prototype.recipes.devices_sync import inject_recipe_devices
from Plugins.processing.word_layout.tests import test_line_pm as line

from . import test_device_change_pm as paused

__all__ = []

_STAND_MIGRATE = "stand.device_change.migrate"


class StandProcessManager(paused.ProcessManagerProcessApp):
    """Испытательный вход использует тот же исполнитель, что команды жизненного цикла PM."""

    def _register_builtin_commands(self):
        super()._register_builtin_commands()
        self.command_manager.register_command(
            _STAND_MIGRATE,
            self._cmd_stand_migrate,
            executor="pm-lifecycle-submit",
            targets="all",
        )

    def _cmd_stand_migrate(self, data):
        return self._device_changes.migrate(
            data["blueprint"], change_id=data["change_id"], expected_revision=data["expected_revision"]
        )


def _migration(plugin, data, *, sender=False):
    key, step = data["change_id"], data["step"]
    if step == "begin":
        value = plugin.begin_migration(data["snapshot"] if sender else key)
    elif step == "status" and not sender:
        value = plugin.migration_status(key)
    elif step == "commit" and not sender:
        value = plugin.seal_migration(key, data["revision"])
    else:
        action = {"pause": plugin.pause_migration, "resume": plugin.resume_migration, "commit": plugin.commit_migration}
        value = action[step](key)
    return {"status": "ok", "value": value}


class ProbeLayout(line.WordLayoutPlugin):
    commands = {**line.WordLayoutPlugin.commands, "layout_migration": "cmd_migration"}

    def cmd_migration(self, data):
        return _migration(self, data)


class ProbeSender(line.RobotIoPlugin):
    commands = {**line.RobotIoPlugin.commands, "io_migration": "cmd_migration"}

    def cmd_migration(self, data):
        return _migration(self, data, sender=True)


class ProbeHub(paused.ChangeProbeHub):
    commands = {**paused.ChangeProbeHub.commands, "hub_migration": "cmd_migration"}
    migrations = 0
    ready_faults = None

    def cmd_migration(self, data):
        self.migrations += 1
        return self._change.submit(data, running=True)

    def cmd_device_list(self, data):
        reply = super().cmd_device_list(data)
        if reply.get("device_sync", {}).get("phase") == "ready" and self.ready_faults is None:
            # Детерминированно проверяем готовность ДО commit, независимо от частоты опроса PM.
            driver = self._manager.get_driver("rv2")
            self.ready_faults = [c["code"] for c in driver.conditions() if c["on_run"] == "stop"]
        return reply

    def cmd_device_describe(self, data):
        reply = super().cmd_device_describe(data)
        reply["probe"]["migrations"] = self.migrations
        reply["probe"]["ready_faults"] = self.ready_faults
        return reply


class StandPredictions(ProcessModulePlugin):
    name = "stand_predictions"
    outputs = [Port(name="predictions", dtype="list[dict]", shape="N")]

    def configure(self, ctx):
        pass

    def process(self, item):
        return item


@pytest.fixture
def stand_recipe(tmp_path, monkeypatch, scenario):
    from multiprocess_prototype.backend.launch import compose_recipe_topology, resolve_log_dir_root

    registry = PluginRegistry.snapshot()
    try:
        PluginRegistry.register(StandPredictions.name, StandPredictions)
        monkeypatch.setattr(line, "WordLayoutPlugin", ProbeLayout)
        monkeypatch.setattr(line, "RobotIoPlugin", ProbeSender)
        monkeypatch.setattr(paused, "ChangeProbeHub", ProbeHub)
        target = paused._simulation(tmp_path, monkeypatch)
        monkeypatch.setattr(line, "GenericProcessManagerApp", StandProcessManager)
        sorting, station = target.pop("processes")
        sorting["plugins"].insert(0, line._plugin(StandPredictions, StandPredictions.name))
        station["executors"] = line._children(tmp_path, journal=False)["station"]["config"]["executors"]
        target["blueprint"] = {"processes": [sorting, station], "wires": []}
        pm_config = {
            "sys_config": dict(discovery=dict(auto_discover=False), system=dict(log_dir=str(tmp_path))),
        }
        if scenario == "normal":
            target["blueprint"] = {"processes": [sorting], "wires": []}
            pm_config["base_topologies"] = [{"processes": [station], "wires": []}]

        topology = compose_recipe_topology(target, pm_config.get("base_topologies", ()))
        pm_config["applied_topology_structure"] = topology_structure(topology)
        old_devices = deepcopy(target["devices"])
        old_devices[0]["params"]["servo_off_running"] = "warning"
        initial = inject_recipe_devices(topology, old_devices, "stand_old")
        manifest_path = tmp_path / "app.yaml"
        manifest_path.write_text("name: simulation\npipeline: simulation.yaml\n", encoding="utf-8")
        assembler = BlueprintAssembler(
            {},
            log_dir=resolve_log_dir_root(str(tmp_path)),
            recipe_path=str(ManifestStore(manifest_path).load().pipeline),
        )
        pm_config["processes_config"] = assembler.assemble(initial)
        yield target, pm_config
    finally:
        PluginRegistry.restore(registry)


def _frozen(store, change_id, token):
    owner, transfer, _ = line._windows(store)
    return (
        transfer.get("migration_id") == change_id
        and transfer.get("migration_phase") == "draining"
        and owner.get("ready_for_jobs") is False
        and owner.get("run_token") == token
    )


def _progress(pm, store):
    owner, transfer, execution = line._windows(store)
    return (
        pm._run_detail_snapshot(),
        store.get("system.device_change", None),
        store.get(line._LAYOUT + ".outcome_fault", None),
        owner,
        transfer,
        execution,
    )


def _inflight(pm, store, tmp_path):
    token = line._start(pm, store)
    for index, char in enumerate("МИР", 1):
        line._feed_disc(pm, char, index)
        assert _wait_until(lambda: len(line._windows(store)[2]["active"]) == index, 3), _progress(pm, store)
    assert _wait_until(lambda: (tmp_path / "sent.1").exists(), 2)
    assert _wait_until(lambda: any(e["stage"] == "sent" for e in line._windows(store)[2]["events"]), 2)
    assert store.get(line._LAYOUT + ".slots_state") == "rrr"
    assert store.get(line._LAYOUT + ".slots_filled") == 0
    return token


def _finish_original_jobs(pm, store, tmp_path):
    for index in range(1, 4):
        (tmp_path / f"go.{index}").touch()
        assert _wait_until(lambda: (tmp_path / f"done.{index}").exists(), 6), _progress(pm, store)
        assert _wait_until(lambda: store.get(line._LAYOUT + ".slots_filled") == index, 2), _progress(pm, store)
    assert store.get(line._LAYOUT + ".assembled") == "МИР"
    assert store.get(line._LAYOUT + ".cells") == "###"


class _Replies:
    """Доставить реальную команду, затем потерять выбранную квитанцию на стороне PM."""

    def __init__(self, request, scenario, change_id):
        self.request = request
        self.scenario = scenario
        self.change_id = change_id
        self.hub = []
        self.commits = []
        self.statuses = []

    def __call__(self, message, *args, **kwargs):
        reply = self.request(message, *args, **kwargs)
        data = message.get("data", {})
        if data.get("change_id") != self.change_id:
            return reply
        lost = {"success": False, "error": "timeout"}
        if message.get("command") == "hub_migration":
            self.hub.append(reply)
            if self.scenario == "lost_reply":
                return lost
        if message.get("command") == "layout_migration":
            if data.get("step") == "commit":
                self.commits.append(reply)
                if self.scenario in ("lost_commit", "lost_status"):
                    return lost
            elif self.commits and data.get("step") == "status":
                self.statuses.append(reply)
                if self.scenario == "lost_status":
                    return lost
        return reply

    def check_delivery(self):
        assert len(self.hub) == 1 and self.hub[0]["success"] and self.hub[0]["result"]["status"] == "ok"
        assert len(self.commits) == 1 and self.commits[0]["result"]["value"] is True, self.commits
        assert any(reply.get("result", {}).get("value", {}).get("phase") == "committed" for reply in self.statuses)


def _check_topology_rejections(pm, store, tmp_path, monkeypatch, target, token, revision, generation):
    layout_change = deepcopy(target)
    layout = next(p for p in layout_change["blueprint"]["processes"][0]["plugins"] if p["plugin_name"] == "word_layout")
    layout["config"]["first_y"] -= 10
    process_change = deepcopy(target)
    process_change["blueprint"]["processes"].append(
        dict(process_name="observer", plugins=[line._plugin(StandPredictions, StandPredictions.name)])
    )
    wire_change = deepcopy(target)
    wire_change["blueprint"]["wires"] = [
        {"source": "sorting.stand_predictions.predictions", "target": "sorting.word_layout.predictions"}
    ]
    build = pm._full_replace_planner._proc_dicts_fn
    assert build(wire_change) == build(target)
    request = pm.router_manager.request
    migration_requests = []

    def observe(message, *args, **kwargs):
        if message.get("command") in {"layout_migration", "io_migration", "hub_migration", "device_list"}:
            migration_requests.append(message)
        return request(message, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pm.router_manager, "request", observe)
        for candidate, reason in (
            (layout_change, "'sorting'"),
            (process_change, "состава процессов"),
            (wire_change, "Изменение связей"),
            (target, "созданных во время работы"),
        ):
            replies = []
            data = dict(blueprint=candidate, change_id=uuid4().hex, expected_revision=revision)
            with patch.context() as topology_patch:
                if candidate is target:
                    wire = dict(source_process="sorting", target_process="station", status="active")
                    topology_patch.setitem(pm._active_wires, "stand-runtime-wire", wire)
                pm.command_manager.handle_command({"command": _STAND_MIGRATE, "data": data}, reply=replies.append)
                assert _wait_until(lambda: bool(replies), 4), _progress(pm, store)
            assert not replies[0]["success"] and replies[0]["error"] == "device_change", replies
            assert reason in replies[0]["message"], replies
            assert not migration_requests, migration_requests
            assert line._agreed(store, True), _progress(pm, store)
            assert line._windows(store)[0]["run_token"] == token
            assert store.get(line._LAYOUT + ".slots_state") == "rrr" and not (tmp_path / "sent.2").exists()
            assert paused._check_device(pm, "warning", 0, running=True) == generation


@pytest.mark.parametrize("scenario", ["normal", "lost_reply", "stop", "lost_commit", "lost_status"])
def test_migrate_three_active_jobs(tmp_path, monkeypatch, scenario, stand_recipe):
    target, pm_config = stand_recipe
    with line._line(tmp_path, monkeypatch, journal=False, pm_config=pm_config) as (pm, store):
        assert isinstance(pm._full_replace_planner, FullReplacePlanner)
        token = _inflight(pm, store, tmp_path)
        owner, transfer, execution = line._windows(store)
        keys = [job["job_id"] for job in execution["active"]]
        assert len(set(keys)) == 3 and all(job["run_token"] == token for job in execution["active"])
        old = paused._check_device(pm, "warning", 0, running=True)
        status = paused._request(pm, "device_list", {"sync_status": True})["device_sync"]
        if scenario == "normal":
            _check_topology_rejections(pm, store, tmp_path, monkeypatch, target, token, status["revision"], old)
        change_id = uuid4().hex
        done = threading.Event()
        results = []
        request = dict(blueprint=target, change_id=change_id, expected_revision=status["revision"])
        replies = _Replies(pm.router_manager.request, scenario, change_id)
        if scenario == "lost_status":
            monkeypatch.setattr(pm._device_changes, "_timeout", 6.0)

        def finish(reply):
            results.append(reply)
            done.set()

        try:
            monkeypatch.setattr(pm.router_manager, "request", replies)
            pm.command_manager.handle_command({"command": _STAND_MIGRATE, "data": request}, reply=finish)
            assert _wait_until(lambda: done.is_set() or _frozen(store, change_id, token), 4)
            assert not done.is_set() and _frozen(store, change_id, token), (results, _progress(pm, store))
            assert store.get(line._LAYOUT + ".slots_state") == "rrr" and not (tmp_path / "sent.2").exists()
            if scenario == "stop":
                assert pm._cmd_system_run_stop()["accepted"]
                assert _wait_until(lambda: not line._windows(store)[2]["accepting"], 3), _progress(pm, store)
                # После отзыва симулятору нужен следующий такт для обработки уже принятого STOP.
                (tmp_path / "go.1").touch()
                assert _wait_until(lambda: not line._windows(store)[2]["active"], 4), _progress(pm, store)
            else:
                _finish_original_jobs(pm, store, tmp_path)
            assert done.wait(14), _progress(pm, store)
        finally:
            monkeypatch.setattr(pm.router_manager, "request", replies.request)
        assert len(results) == 1, _progress(pm, store)
        result = results[0]
        if scenario == "stop":
            assert result["success"] is False, result
            assert result["device_sync"]["status"] == "hold"
            assert not (tmp_path / "sent.2").exists()
            events = line._windows(store)[2]["events"]
            assert [e["stage"] for e in events if e["job_id"] == keys[0]] == ["queued", "sent", "unknown"]
            for key in keys[1:]:
                assert [e["stage"] for e in events if e["job_id"] == key] == ["queued", "cancelled"]
            probe = paused._request(pm, "device_describe", {"device_id": "rv2"})["probe"]
            assert probe["actual"] == "warning" and probe["generation"] == old
            assert not probe["migrations"]
            return
        probe = paused._request(pm, "device_describe", {"device_id": "rv2"})["probe"]
        assert probe["ready_faults"] == [], (probe, result)
        assert probe["migrations"] == 1 and probe["actual"] == "stop" and probe["generation"] != old
        replies.check_delivery()
        if scenario == "lost_status":
            assert not result["success"] and result["device_sync"]["status"] == "hold", result
            assert store.get("system.device_change")[0]["phase"] == "hold"
            assert _wait_until(lambda: pm._run_snapshot()[0].value != "running" and line._agreed(store, False), 5), (
                _progress(pm, store)
            )
            retry = pm._cmd_system_run_start()
            assert not retry["success"] and retry["error"] == "device_change_pending", retry
            assert not (tmp_path / "sent.4").exists()
            return
        assert result["success"] and result["device_sync"]["status"] == "applied", (
            f"{result}\n{pm._run_detail_snapshot()}\n"
            f"{store.get(line._LAYOUT + '.outcome_fault')}\n{store.get('system.device_change')}"
        )
        assert result["device_sync"]["change_id"] == change_id
        assert result["device_sync"]["revision"] != status["revision"]
        done.clear()
        pm.command_manager.handle_command({"command": _STAND_MIGRATE, "data": request}, reply=finish)
        assert done.wait(3) and results[-1] == result
        assert paused._check_device(pm, "stop", 0, running=True) != old
        assert paused._request(pm, "device_describe", {"device_id": "rv2"})["probe"]["migrations"] == 1
        assert _wait_until(lambda: line._agreed(store, True), 4), _progress(pm, store)
        current, sent, executed = line._windows(store)
        assert current["owner"] == owner["owner"] and current["arm"] != owner["arm"]
        assert current["run_token"] and current["run_token"] != token
        assert transfer["epoch"] == sent["epoch"] and execution["epoch"] == executed["epoch"]
        assert not executed["active"] and not sent["active"]
        assert [event["job_id"] for event in executed["events"] if event["stage"] == "done"] == keys
        for key in keys:
            events = [event for event in executed["events"] if event["job_id"] == key]
            assert [event["stage"] for event in events] == ["queued", "sent", "done"]
            assert all(event["run_token"] == token and event["arm"] == owner["arm"] for event in events)
        assert not (tmp_path / "sent.4").exists()
        if scenario == "normal":
            assert pm._cmd_system_run_stop()["accepted"]
            assert _wait_until(lambda: line._agreed(store, False), 5), _progress(pm, store)
            assert pm.restart_process("station")
            paused._wait_for_robot_tick(pm, store)
            after = paused._request(pm, "device_list", {"sync_status": True})["device_sync"]
            assert after["boot"] != status["boot"]
            assert after["revision"] == result["device_sync"]["revision"]
            assert after["routes"] == status["routes"]
            paused._check_device(pm, "stop", 0)
            start_configs = {name: pm.live_process_config(name) for name in ("station", "sorting")}
            start_configs["station"]["config"]["plugins"][0]["config"].pop("recipe_revision")

    if scenario != "normal":
        return
    expected_revision = result["device_sync"]["revision"]
    automatic = {**pm_config, "run_gate": False, "run_autostart": True}
    issued = (tmp_path / "issued.txt").read_bytes()
    assert issued.count(b"\n") == 3
    with line._line(tmp_path, monkeypatch, journal=False, pm_config=automatic) as (cold, cold_store):
        state = cold._device_changes.get(change_id=change_id)
        assert state["phase"] == "hold" and state["restart_config_unverified"], state
        assert cold._cmd_system_run_start()["error"] == "device_change_pending"
        assert not cold._device_changes.reconcile(step="prepare", change_id=change_id)["success"]
        assert _wait_until(lambda: line._agreed(cold_store, False), 8)
        paused._wait_for_robot_tick(cold, cold_store)
        paused._check_device(cold, "warning", 0)
        assert not cold._run_event.is_set()

    with line._line(
        tmp_path, monkeypatch, journal=False, pm_config={**automatic, "processes_config": start_configs}
    ) as (cold, cold_store):
        state = cold._device_changes.get(change_id=change_id)
        assert state["phase"] == "applied", state
        assert _wait_until(lambda: cold._run_snapshot()[0].value == "ready", 12), cold._run_detail_snapshot()
        assert _wait_until(lambda: line._agreed(cold_store, False), 8)
        after = paused._request(cold, "device_list", {"sync_status": True})["device_sync"]
        assert (after["revision"], after["routes"]) == (expected_revision, status["routes"])
        paused._check_device(cold, "stop", 0)
        assert not cold._run_event.is_set()
        assert (tmp_path / "issued.txt").read_bytes() == issued
