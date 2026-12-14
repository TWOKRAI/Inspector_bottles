"""Purpose: Software-only restart through PM, real workers, router queues and retained StateStore."""

from __future__ import annotations

import multiprocessing
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from multiprocess_framework.modules.app_module.orchestrator import GenericProcessManagerApp
from multiprocess_framework.modules.process_manager_module.core.stop_budget import stop_budget
from multiprocess_framework.modules.process_module.plugins import ProcessModulePlugin
from multiprocess_framework.modules.shared_resources_module import SharedResourcesManager
from multiprocess_framework.modules.state_store_module.core.freshness import stamp
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from Plugins.io.robot_io.plugin import RobotIoPlugin
from Plugins.processing.word_layout.tests.test_pair_restart import _ITEM, _LOCAL, _OWNER, _REMOTE, _TOKEN

__all__ = []


def _mark(event):
    return Path(os.environ["PAIR_PM_DIR"]) / event


def _publish_old(proxy, path):
    if not _mark("replacement").exists():
        prior = dict(
            _TOKEN,
            rev=1,
            enabled=True,
            accepting=True,
            active=[],
            events=[],
            _fresh=stamp(1, time.time() - 30, "retired", 0.2),
        )
        proxy.set(path, [prior])


class ProbeLayout(RobotIoPlugin):
    def start(self, ctx):
        super().start(ctx)
        _publish_old(ctx.state_proxy, _LOCAL)
        _publish_old(ctx.state_proxy, _OWNER)
        ctx.command_manager.register_command("probe.feed", self._feed)
        _mark(f"layout.{os.getpid()}").touch()

    def pause(self, ctx):
        super().pause(ctx)
        _mark(f"pause.{os.getpid()}").touch()

    def resume(self, ctx):
        super().resume(ctx)
        _mark(f"resume.{os.getpid()}").touch()

    def _feed(self, data):
        self.process([{"robot_job": dict(_ITEM)}])
        return {"status": "ok"}

    def _forwarder_loop(self, stop_event, pause_event):
        proxy = self._ctx.state_proxy
        ids = []
        try:
            for path in (_LOCAL, _REMOTE, _OWNER):
                key = proxy.subscribe(path, lambda ds: None, exclude_self=False, timeout=1.5)
                ids.append(key)
                if not proxy.is_subscription_confirmed(key):
                    _mark("unconfirmed").touch()
                    return

            def retained():
                return all(
                    (proxy.get(path, None) or [{}])[0].get("run_token") == _TOKEN["run_token"]
                    for path in (_LOCAL, _REMOTE, _OWNER)
                )

            if _wait_until(retained, 5):
                _mark(f"read.{os.getpid()}").touch()
            super()._forwarder_loop(stop_event, pause_event)
        finally:
            for key in ids:
                proxy.unsubscribe(key)

    def _forward_job(self, *args, **kwargs):
        try:
            return super()._forward_job(*args, **kwargs)
        finally:
            _mark(f"finished.{os.getpid()}").touch()


class ProbeDevice(ProcessModulePlugin):
    def configure(self, ctx):
        ctx.command_manager.register_command("robot_enqueue_job", self._accept)
        ctx.command_manager.register_command("probe.ping", lambda data: {"status": "ok"})

    def start(self, ctx):
        _publish_old(ctx.state_proxy, _REMOTE)
        _mark(f"devices.{os.getpid()}").touch()

    def _accept(self, data):
        from Services.device_hub.tests.test_robot_driver_v2 import _Rec, _fake_driver, driver_scope

        _mark("delivered").touch()
        with contextmanager(driver_scope.__wrapped__)():
            driver, client, _ = _fake_driver(_Rec())
            result = driver.call("enqueue_job", {k: v for k, v in data.items() if k != "device_id"})
            driver.tick(None)
            if client.cvt:
                _mark("motion").touch()
        return result


def _child(cls, name):
    return {
        "class": "multiprocess_framework.modules.process_module.generic.generic_process.GenericProcess",
        "restart_policy": {"enabled": False},
        "queues": {k: {"maxsize": 128} for k in ("system", "data", "state")},
        "config": {"plugins": [{"plugin_class": f"{__name__}.{cls.__name__}", "plugin_name": name}]},
    }


def _request(pm, target, command):
    return pm.router_manager.request(
        dict(type="command", command=command, sender=pm.name, targets=[target], data={}), timeout=3
    )


@pytest.mark.parametrize("scenario", ["manual", "supervisor", "gated"])
def test_pm_replaces_both_with_retained_state(tmp_path, monkeypatch, scenario):
    monkeypatch.setenv("PAIR_PM_DIR", str(tmp_path))
    monkeypatch.setenv("MULTIPROCESS_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("BACKEND_CTL", raising=False)
    srm = SharedResourcesManager()
    assert srm.initialize()
    srm._system_stop_event = multiprocessing.get_context("spawn").Event()
    children = {"devices": _child(ProbeDevice, "probe_device"), "layout": _child(ProbeLayout, "robot_io")}
    if scenario == "supervisor":
        for config in children.values():
            config["restart_policy"] = {"enabled": True, "backoff_sec": 0.3}
    pm = GenericProcessManagerApp(
        shared_resources=srm,
        config={
            "initial_state": {"probe": True},
            "processes_config": children,
            "stop_process_timeout": 5.0,
            "shutdown_timeout": 12.0,
            "run_gate": scenario == "gated",
        },
    )
    pm.attach_stop_budget(stop_budget(12.0))
    processes = []
    before = set(threading.enumerate())
    try:
        assert pm.initialize()
        subs = pm._state_store_manager.subscription_manager
        for generation in range(2):
            current = {name: pm._process_registry.get_process_by_name(name) for name in children}
            processes.extend(current.values())
            pid = current["layout"].pid
            assert _wait_until(lambda: _mark(f"read.{pid}").exists(), 12), (
                list(tmp_path.iterdir()),
                subs.subscription_count,
            )
            assert all(p.is_alive() and _mark(f"{name}.{p.pid}").exists() for name, p in current.items())
            if scenario == "gated":
                assert _wait_until(lambda: _mark(f"pause.{pid}").exists(), 5)
                assert not pm._run_event.is_set()
                assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 8), pm._run_detail_snapshot()
                result = pm._cmd_system_run_start()
                assert result["success"], result
                assert _wait_until(lambda: _mark(f"resume.{pid}").exists(), 5)
                assert pm._cmd_system_run_stop()["accepted"]
                assert _wait_until(lambda: not pm._run_event.is_set(), 5)
                assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 10), pm._run_detail_snapshot()
                return
            assert pm._run_event.is_set()
            assert _request(pm, "devices", "probe.ping")["success"]
            if generation == 0:
                baseline = subs.subscription_count
                _mark("replacement").touch()
                for child in current.values():
                    child.kill()
                for child in current.values():
                    child.join(5)
                    assert not child.is_alive()
                if scenario == "manual":
                    for name in children:
                        assert pm.restart_process(name)
                else:

                    def replaced():
                        for name in children:
                            new = pm._process_registry.get_process_by_name(name)
                            if new is None or new is current[name] or not new.is_alive():
                                return False
                        return True

                    assert _wait_until(replaced, 25)
        assert _request(pm, "layout", "probe.feed")["success"]
        assert _wait_until(lambda: _mark(f"finished.{pid}").exists(), 5)
        assert (subs.subscription_count - baseline, _mark("delivered").exists(), _mark("motion").exists()) == (
            0,
            False,
            False,
        )
    finally:
        queues = [q for name in (*children, pm.name) for q in pm._process_queues_snapshot(name).values()]
        srm._system_stop_event.set()
        pm.shutdown()
        srm.shutdown()
        for child in processes:
            if child.is_alive():
                child.kill()
            child.join(5)
            assert not child.is_alive()
        for q in queues:
            q.close()
        assert _wait_until(lambda: not (set(threading.enumerate()) - before), 3), set(threading.enumerate()) - before
