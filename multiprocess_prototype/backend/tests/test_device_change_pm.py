"""Purpose: Проверить применение параметров в паузе через PM, очереди двух процессов и RobotSimCoreV2."""

from __future__ import annotations

import threading
from copy import deepcopy
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.state_store_module.core.freshness import FRESH_KEY
from multiprocess_prototype.backend.device_change import DeviceChanges
from multiprocess_prototype.backend.device_change_evidence import HotTopology, hub_plugin_entry
from multiprocess_prototype.orchestrator import ProcessManagerProcessApp
from Plugins.processing.word_layout.tests import test_line_pm as line

__all__ = []


class ProtocolStandProcessManager(ProcessManagerProcessApp):
    """Стенд транспорта и восстановления с вручную собранными probe-процессами."""

    def _admit_hot_topology(self, recipe, hub):
        config = PluginOrchestrator._extract_plugin_config(hub_plugin_entry(self.live_process_config(hub)))
        return HotTopology(
            processes=tuple(self._process_configs),
            devices=recipe["devices"],
            origin=f"recipe:{recipe['name']}",
            routes={route["subject"]: route["sender"] for route in config.get("operation_routes", ())},
            previous_revision=config.get("recipe_revision"),
        )


class ChangeProbeHub(line.SimHub):
    """Тот же хаб на симуляторе. Отдельно наблюдаем экземпляр драйвера и число доставок."""

    sync_calls = 0
    observed_gap = False

    def configure(self, ctx):
        super().configure(ctx)
        if not ctx.config.get("probe_publish_before_rebind"):
            return
        # Дать настоящему фоновому издателю один такт между сменой драйвера и rebind.
        publisher = self._operation_publishers["rv2"]
        publish = publisher.publish_once
        rebind = publisher.rebind
        requested, published = threading.Event(), threading.Event()

        def publish_once():
            after_install = requested.is_set()
            publish()
            if after_install:
                published.set()

        def after_publish(change, driver):
            requested.set()
            if not published.wait(2):
                raise TimeoutError("Не было публикации между установкой и перепривязкой")
            self.observed_gap = True
            return rebind(change, driver)

        publisher.publish_once = publish_once
        publisher.rebind = after_publish

    def cmd_device_describe(self, data):
        result = super().cmd_device_describe(data)
        driver = self._manager.get_driver(data["device_id"])
        result["probe"] = {
            "sync_calls": self.sync_calls,
            "actual": driver.entry.params["servo_off_running"] if driver else None,
            "generation": self._manager.route_generation(data["device_id"]),
            "run": self._ctx.run_requested,
            "observed_gap": self.observed_gap,
        }
        if driver is not None and data.get("check_servo_policy"):
            with patch.object(driver, "servo_state", return_value="off"):
                condition = next(c for c in driver.conditions() if c["code"] == "servo.off")
                result["probe"]["servo_policy"] = condition["on_run"]
        return result

    def cmd_device_sync_set(self, data):
        self.sync_calls += 1
        return super().cmd_device_sync_set(data)


def _simulation(tmp_path, monkeypatch, *, interleave=False, journal=False):
    # Выбор класса касается только фабрики тестового стенда. Сам PM регистрирует system-команды.
    monkeypatch.setattr(line, "GenericProcessManagerApp", ProtocolStandProcessManager)
    monkeypatch.setattr(line, "SimHub", ChangeProbeHub)
    children = line._children(tmp_path, journal=journal)
    hub = children["station"]["config"]["plugins"][0]
    hub["config"]["probe_publish_before_rebind"] = interleave
    entry = hub["recipe_devices"][0]
    entry["params"]["servo_off_running"] = "warning"
    monkeypatch.setattr(line, "_children", lambda *args, **kwargs: children)
    processes = []
    for name, child in children.items():
        plugins = deepcopy(child["config"]["plugins"])
        for plugin in plugins:
            plugin.pop("recipe_devices", None)
            plugin.pop("recipe_origin", None)
            plugin["config"].pop("operation_routes", None)
            plugin["config"].pop("operation_route", None)
        processes.append({"process_name": name, "plugins": plugins})
    target = deepcopy(entry)
    target["params"]["servo_off_running"] = "stop"
    return {"name": "pm_sim", "processes": processes, "devices": [target]}


def _request(pm, command, data):
    reply = pm.router_manager.request(
        dict(type="command", command=command, sender=pm.name, targets=["station"], data=data), timeout=3
    )
    assert isinstance(reply, dict) and "result" in reply, reply
    return reply["result"]


def _wait_for_robot_tick(pm, store):
    started = pm._instance_started_at["station"]
    path = "devices.state.rv2"

    def connected():
        return (
            store.get(f"{path}.{FRESH_KEY}", {}).get("src_ts", 0) >= started
            and store.get(f"{path}.conn", {}).get("conn") == "connected"
        )

    assert _wait_until(connected, 8), store.get(path, None)


def _check_device(pm, mode, sync_calls, *, running=False):
    reply = _request(pm, "device_describe", {"device_id": "rv2"})
    assert reply["status"] == "ok" and reply["conn"] == "connected", reply
    settings = reply["entry"]["params"]["servo_off_running"], reply["probe"]["actual"]
    assert settings == (mode, mode)
    assert reply["probe"]["sync_calls"] == sync_calls, reply
    assert reply["probe"]["run"] is running
    return reply["probe"]["generation"]


@pytest.mark.parametrize("interleave", [False, True])
def test_paused_settings_wait_for_pm_and_change_real_driver_once(tmp_path, monkeypatch, interleave):
    target = _simulation(tmp_path, monkeypatch, interleave=interleave)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert _wait_until(lambda: line._agreed(store, False), 4), line._windows(store)
        previous = _check_device(pm, "warning", 0)
        epoch = line._windows(store)[2]["epoch"]
        calls = []
        probe = {"device_id": "rv2", "check_servo_policy": True}
        assert _request(pm, "device_describe", probe)["probe"]["servo_policy"] == "warning"

        def decide(blueprint):
            assert blueprint == target
            calls.append(_check_device(pm, "warning", 0))
            return {"success": len(calls) == 2}

        rollback = pm._device_changes.apply(deepcopy(target), decide)
        assert rollback["success"] is False, rollback
        assert calls == [previous] and _check_device(pm, "warning", 0) == previous
        assert _request(pm, "device_describe", probe)["probe"]["servo_policy"] == "warning"
        result = pm._device_changes.apply(deepcopy(target), decide)
        assert result["success"] is True and result["device_sync"]["status"] == "applied", result
        assert calls == [previous, previous]
        assert _check_device(pm, "stop", 1) != previous
        assert _request(pm, "device_describe", probe)["probe"]["servo_policy"] == "stop"
        assert _request(pm, "device_describe", {"device_id": "rv2"})["probe"]["observed_gap"] is interleave
        last_rev = line._windows(store)[2]["rev"]
        assert _wait_until(lambda: line._agreed(store, False) and line._windows(store)[2]["rev"] > last_rev, 4), (
            line._windows(store)
        )
        assert line._windows(store)[2]["epoch"] == epoch
        state = store.get("system.device_change")[0]
        assert state["change_id"] == result["device_sync"]["change_id"]
        assert state["revision"] == result["device_sync"]["revision"] != state["previous"]
        assert state["phase"] == "applied" and state["decision"] == "commit"
        assert not (tmp_path / "sent.1").exists()


def test_lost_sync_reply_reads_the_same_decision_without_resubmitting(tmp_path, monkeypatch):
    target = _simulation(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert _wait_until(lambda: line._agreed(store, False), 4), line._windows(store)
        previous = _check_device(pm, "warning", 0)
        initial = _request(pm, "device_list", {"sync_status": True})["device_sync"]
        change = dict(change_id=uuid4().hex, expected_revision=initial["revision"])
        request = pm.router_manager.request
        lost = []
        applies = []

        def drop_only_sync_reply(message, *args, **kwargs):
            reply = request(message, *args, **kwargs)
            if message.get("command") == "device_sync_set":
                lost.append(reply)
                return {"success": False, "error": "timeout"}
            return reply

        def decide(blueprint):
            applies.append(blueprint)
            return {"success": True}

        with monkeypatch.context() as loss:
            loss.setattr(pm.router_manager, "request", drop_only_sync_reply)
            result = pm._device_changes.apply(deepcopy(target), decide, **change)
        assert result["success"] is True and result["device_sync"]["status"] == "applied", result
        assert result["device_sync"]["change_id"] == change["change_id"]
        assert _check_device(pm, "stop", 1) != previous
        replay = pm._device_changes.apply(deepcopy(target), decide, **change)
        assert replay["success"] and replay["device_sync"] == result["device_sync"]
        conflict = deepcopy(target)
        conflict["devices"][0]["params"]["tick_interval_s"] = 0.1
        assert not pm._device_changes.apply(conflict, decide, **change)["success"]
        assert applies == [target] and len(lost) == 1
        _check_device(pm, "stop", 1)
        assert not (tmp_path / "sent.1").exists()


def test_running_rejects_normal_apply_without_mutating_the_hub(tmp_path, monkeypatch):
    target = _simulation(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        token = line._start(pm, store)
        previous = _check_device(pm, "warning", 0, running=True)
        refusal = pm._cmd_topology_apply({"topology_dict": target})
        assert refusal["success"] is False and refusal["error"] == "running", refusal
        assert _check_device(pm, "warning", 0, running=True) == previous
        assert line._windows(store)[0]["run_token"] == token
        assert not (tmp_path / "sent.1").exists()


def test_legacy_sync_cannot_change_driver_before_pm_decision(tmp_path, monkeypatch):
    target = _simulation(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert _wait_until(lambda: line._agreed(store, False), 4), line._windows(store)
        previous = _check_device(pm, "warning", 0)
        reply = _request(
            pm, "device_sync_set", {"devices": target["devices"], "origin": "recipe:pm_sim", "connect": True}
        )
        assert _check_device(pm, "warning", 1) == previous
        assert reply["status"] == "error", reply
        assert not (tmp_path / "sent.1").exists()


@pytest.mark.parametrize("change", ["protocol", "endpoint"], ids=["protocol", "C-180-endpoint"])
def test_pm_apply_path_fences_incompatible_change_before_topology(tmp_path, monkeypatch, change):
    """Настоящие гейт, ретаргет, TopologyManager, хук и адресат. Процессы остаются на месте."""
    target = _simulation(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert _wait_until(lambda: line._agreed(store, False), 4), line._windows(store)
        previous = _check_device(pm, "warning", 0)
        built = []

        def diff(current, desired):
            built.append(desired)
            return {"has_changes": False}

        pm._topology_manager.configure(diff_fn=diff, commands_fn=lambda *_: [])
        invalid = deepcopy(target)
        if change == "protocol":
            invalid["devices"][0]["protocol"] = "different"
        else:
            invalid["devices"][0]["transport"]["host"] = "127.0.0.2"
        refused = pm._cmd_topology_apply({"topology_dict": invalid})
        assert not refused["success"] and not built, refused
        assert _check_device(pm, "warning", 0) == previous
        result = pm._cmd_topology_apply({"topology_dict": target})
        assert result.get("success") is True and result["device_sync"]["status"] == "applied", result
        assert _check_device(pm, "stop", 1) != previous
        assert built == [target]
        assert not (tmp_path / "sent.1").exists()


@pytest.mark.parametrize("stop_at", ["entry", "preview", "paused", "ready", "applied", "restarted", None])
def test_local_stop_wins_even_without_operation_routes(monkeypatch, stop_at):
    """ПЧ без асинхронных окон. Хаб ещё сообщает running из предыдущего такта."""
    state = SimpleNamespace(value="stopping" if stop_at == "entry" else "running")
    configs = {"hub": {"config": {"plugins": [{"plugin_name": "device_hub"}]}}}
    pm = SimpleNamespace(
        _run_snapshot=lambda: (state, 0),
        _log_warning=lambda msg: None,
        _process_configs=configs,
        live_process_config=lambda name: deepcopy(configs.get(name)),
    )
    changes = DeviceChanges(
        pm,
        timeout=1,
        admit_hot=lambda recipe, hub: HotTopology((hub,), recipe["devices"], "recipe:stand", {}),
    )
    target = dict(
        processes=[dict(name="hub", plugins=[dict(plugin_name="device_hub")])],
        devices=[dict(id="belt", name="belt", kind="vfd")],
    )
    change = uuid4().hex
    calls = []
    statuses = iter(["idle", "paused", "ready", "applied"])

    def request(address, cmd, **args):
        calls.append(cmd)
        if "sync_preview" in args:
            if stop_at == "preview":
                state.value = "stopping"
            return {"status": "ok", "affected": ["belt"]}
        if cmd == "hub_migration":
            return {"status": "ok"}
        phase = next(statuses)
        if phase == stop_at:
            state.value = "stopping"
        if phase == "ready" and stop_at == "restarted":
            return dict(
                status="ok", device_sync=dict(phase=phase, revision="A", boot="new", change_id=change, running=True)
            )
        revision = changes.get(change_id=change)["revision"] if phase == "applied" else "A"
        return dict(
            status="ok",
            device_sync=dict(
                phase=phase,
                awaiting_tick=[],
                revision=revision,
                boot="boot",
                change_id=change,
                subjects=["belt"],
                routes={},
                running=True,
            ),
        )

    monkeypatch.setattr(changes, "_request", request)
    assert not changes.apply(target, None)["success"]
    assert not changes.migrate(target, change_id="", expected_revision="A")["success"]
    assert not changes.migrate(target, change_id=change, expected_revision="")["success"]
    assert not calls
    result = changes.migrate(target, change_id=change, expected_revision="A")
    assert result["success"] is (stop_at is None), result
    assert calls.count("hub_migration") == int(stop_at not in ("entry", "preview"))
    if stop_at == "restarted":
        assert result["device_sync"]["status"] == "hold"
        assert changes.prevents_start()
        assert "Сменился процесс" in result["message"]
    if stop_at in ("paused", "ready", "restarted"):
        assert not changes.get(change_id=change).get("decision")


@pytest.mark.parametrize("reason", ["lost_sync", "conflict"])
def test_failed_device_step_retains_actual_topology_address(tmp_path, monkeypatch, reason):
    target = _simulation(tmp_path, monkeypatch)
    with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
        assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
        assert _wait_until(lambda: line._agreed(store, False), 4), line._windows(store)
        previous = _check_device(pm, "warning", 0)
        pm._topology_manager.configure(diff_fn=lambda *_: {"has_changes": True}, commands_fn=lambda *_: [])
        send = pm.router_manager.request
        sync = []

        def intercept(message, *args, **kwargs):
            if message.get("command") == "device_sync_set":
                sync.append(message)
                return {"success": False, "error": "timeout"}
            return send(message, *args, **kwargs)

        monkeypatch.setattr(pm.router_manager, "request", intercept)
        if reason == "conflict":
            monkeypatch.setattr(pm, "_collect_protected_conflicts", lambda: ["station"])
        coordinate = pm._device_changes._coordinate
        monkeypatch.setattr(
            pm._device_changes,
            "_coordinate",
            lambda state, running: coordinate(dict(state, deadline=monotonic() + 0.3), running),
        )
        address = str(tmp_path / "second.yaml")
        result = pm._cmd_topology_apply({"topology_dict": target, "recipe_path": address})
        assert result["success"] is False and result.get("topology_applied") is True, result
        assert result["device_sync"]["status"] == "hold" and not result.get("rolled_back")
        assert pm._observability_recipe_address() == address
        assert pm._topology_manager.current_topology == target
        assert _check_device(pm, "warning", 0) == previous
        assert len(sync) == int(reason == "lost_sync")
        if reason == "conflict":
            assert result["protected_conflicts"] == ["station"]
            assert "ready" in result
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"


def test_timing_preflight_rejects_an_undersized_configured_budget(monkeypatch):
    change = DeviceChanges(SimpleNamespace(), timeout=10.0, request_timeout=0.6)
    monkeypatch.setattr(
        change,
        "_status",
        lambda name: dict(revision="previous", phase="idle", running=False, supervisor_interval_s=5.0),
    )
    with pytest.raises(RuntimeError, match="device_change.timeout_s"):
        change._preflight({"target": "configured_hub"}, None, False)


def test_commit_status_received_after_deadline_is_not_confirmation(monkeypatch):
    from multiprocess_prototype.backend import device_change

    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(device_change, "time", SimpleNamespace(monotonic=lambda: clock.now))
    changes = DeviceChanges(SimpleNamespace(_run_snapshot=lambda: (SimpleNamespace(value="running"), 0)))

    def late(*args, **kwargs):
        clock.now = 12.0
        return dict(status="ok", value={"committed": True})

    monkeypatch.setattr(changes, "_request", late)
    with pytest.raises(TimeoutError):
        changes._until(dict(deadline=11.0, change_id="test"), "line", "layout_migration", "status", flag="committed")
