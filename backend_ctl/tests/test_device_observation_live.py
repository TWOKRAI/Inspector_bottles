"""Purpose: Проверить живые сигналы 0.14b и 0.15 на изолированном программном стенде."""

from __future__ import annotations

__all__ = []

import os
import time
from http.client import HTTPConnection
from pathlib import Path

import numpy as np
import psutil
import pytest

from backend_ctl.driver import BackendDriver
from backend_ctl.events import iter_state_deltas
from backend_ctl.harness import BackendHarness
from backend_ctl.mcp_tools import call_tool
from backend_ctl.protocol import unwrap
from multiprocess_prototype.backend.config.schemas import SystemConfig
from multiprocess_prototype.backend.launch import SystemBuilder, load_topology_dict, merge_topologies
from Services.dataset_gen.core.catalog import imwrite_unicode
from Services.robot_comm.tests.e2e_rig_v2 import free_port

pytestmark = pytest.mark.harness_smoke

_REPO = Path(__file__).resolve().parents[2]
_BASE = _REPO / "multiprocess_prototype/backend/topology/base.yaml"
_LINE = _REPO / "apps/line_sim/pipeline.yaml"
_HOST = "127.0.0.1"
_ROOT = "devices.state.robot_main"
_METRIC = f"{_ROOT}.status.telemetry.heartbeat"


def _wait_for(read, accept, *, timeout=10.0):
    deadline = time.monotonic() + timeout
    result = read()
    while not accept(result):
        assert time.monotonic() < deadline, result
        time.sleep(0.05)
        result = read()
    return result


def _harness(tmp_path, monkeypatch, port, blueprint, *, topology_path=_BASE):
    log_dir = tmp_path / "logs"
    data_dir = tmp_path / "data"
    monkeypatch.setenv("MULTIPROCESS_LOG_DIR", str(log_dir))
    monkeypatch.setenv("INSPECTOR_LOG_DIR", str(log_dir))
    monkeypatch.setenv("INSPECTOR_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BACKEND_CTL_HOST", _HOST)
    monkeypatch.setenv("BACKEND_CTL_TOKEN_FILE", str(tmp_path / "ctl.token"))
    for process in blueprint["processes"]:
        if process["process_name"] == "devices":
            process["plugins"][0]["registry_path"] = str(data_dir / "devices.yaml")
    config = SystemConfig()
    config.system.log_dir = str(log_dir)
    config.backend_ctl.host = _HOST
    config.run_gate = False

    return BackendHarness(
        port=port,
        launcher_factory=SystemBuilder(
            sys_config=config,
            blueprint=blueprint,
            topology_path=topology_path,
        ).build,
    )


def _command(driver, target, command, **args):
    return unwrap(driver.send_command(target, command, args, timeout=3.0), leaf=True)


def _device_snapshot(driver):
    args = {"path": _ROOT, "with_age": True}
    router = _command(driver, "ProcessManager", "state.get", **args)
    mcp = unwrap(call_tool(driver, "state_get", {**args, "timeout": 3.0}), leaf=True)
    telemetry = driver.telemetry_snapshot(metric=_METRIC)["metrics"].get(_METRIC, {})
    return router, mcp, telemetry


def _ready(snapshot, expected):
    return all(reader.get("class") == expected for reader in snapshot)


def test_freshness_changes_when_line_sim_device_hub_freezes(tmp_path, tmp_home, monkeypatch):
    backend_port, robot_port, camera_port = {free_port(), free_port(), free_port()}
    line = load_topology_dict(_LINE)
    line["processes"] = [p for p in line["processes"] if p["process_name"] in {"robot", "camera", "mjpeg"}]
    robot, camera, mjpeg = (p["plugins"][0] for p in line["processes"])
    robot.update(host=_HOST, port=robot_port)
    mjpeg.update(host=_HOST, port=camera_port)
    # Минимальный каталог позволяет сцене работать и на чистой копии репозитория.
    catalog = tmp_path / "catalog"
    sprite = catalog / "A" / "sprite.png"
    sprite.parent.mkdir(parents=True)
    imwrite_unicode(sprite, np.full((32, 32, 4), 255, dtype=np.uint8))
    camera.update(preset_path=str(catalog), background_layers=[{"solid": [0, 0, 0]}])
    blueprint = merge_topologies(load_topology_dict(_BASE), line)

    with _harness(tmp_path, monkeypatch, backend_port, blueprint, topology_path=_LINE) as driver:
        capabilities = driver.capabilities()
        assert capabilities.ok and set(capabilities.topology) == {"devices", "robot", "camera", "mjpeg"}
        simulator = _wait_for(
            lambda: _command(driver, "robot", "sim_robot.status"), lambda reply: reply.get("running") is True
        )
        assert (simulator["host"], simulator["port"]) == (_HOST, robot_port)
        stream = HTTPConnection(_HOST, camera_port, timeout=5.0)
        try:
            stream.request("GET", "/")
            response = stream.getresponse()
            assert response.status == 200 and "multipart/x-mixed-replace" in response.getheader("Content-Type", "")
            assert b"\xff\xd8" in response.read(1024)
        finally:
            stream.close()

        no_device = _command(driver, "ProcessManager", "state.get", path=_ROOT, with_age=True)
        assert no_device["class"] == "no_data" and no_device["age_s"] is None
        subscription = unwrap(driver.state_subscribe("devices.**"), leaf=True)
        assert subscription.get("sub_id"), subscription
        added = _command(
            driver,
            "devices",
            "device_upsert",
            id="robot_main",
            name="Line Sim",
            kind="robot",
            protocol="delta_v2",
            transport={"type": "tcp", "host": _HOST, "port": robot_port, "unit_id": simulator["unit_id"]},
        )
        assert added["status"] == "ok", added
        connected = _command(driver, "devices", "device_connect", device_id="robot_main")
        assert connected["status"] == "ok", connected

        fresh = _wait_for(lambda: _device_snapshot(driver), lambda snapshot: _ready(snapshot, "fresh"))
        assert fresh[2]["value"] > 0
        pm = psutil.Process(unwrap(driver.introspect_status("ProcessManager"), "pid")["pid"])
        hub = psutil.Process(unwrap(driver.introspect_status("devices"), "pid")["pid"])
        assert pm in psutil.Process(os.getpid()).children() and hub in pm.children()
        hub.suspend()
        try:
            stale = _wait_for(lambda: _device_snapshot(driver), lambda snapshot: _ready(snapshot, "stale"), timeout=5.0)
            assert stale[0]["value"]["status"]["telemetry"]["heartbeat"] == stale[2]["value"]
            assert stale[1]["value"]["_fresh"] == stale[0]["value"]["_fresh"]
            assert min(reader["age_s"] for reader in stale) > max(reader["age_s"] for reader in fresh)
            print(f"0.14b: fresh ages {[p['age_s'] for p in fresh]}, stale ages {[p['age_s'] for p in stale]}")
        finally:
            hub.resume()
        _wait_for(lambda: _device_snapshot(driver), lambda snapshot: _ready(snapshot, "fresh"))


def test_event_page_distinguishes_live_silence_from_lost_subscription(tmp_path, tmp_home, monkeypatch):
    port = free_port()
    path = "live_acceptance.observation.signal"
    harness = _harness(tmp_path, monkeypatch, port, load_topology_dict(_BASE))
    with harness as driver:
        assert driver.capabilities().ok
        with BackendDriver(host=_HOST, port=port) as observer:
            assert observer.capabilities().ok
            assert observer.events_page("state")["observation_reason"] == "unconfirmed"
            subscription = unwrap(observer.state_subscribe(path), leaf=True)
            assert subscription.get("sub_id"), subscription
            empty = observer.events_page("state")
            assert empty["observing"] and empty["items"] == [] and empty["last_record_ts"] is None
            assert empty["count"] == empty["dropped"] == 0
            assert empty["bookmark"] == empty["next_cursor"]

            denied = _command(
                driver,
                "ProcessManager",
                "state.unsubscribe",
                sub_id=subscription["sub_id"],
                subscriber=observer.subscriber_address,
            )
            assert denied["error"] == "subscription owner mismatch", denied

            changed = _command(driver, "ProcessManager", "state.set", path=path, value=17)
            assert changed["status"] == "ok", changed
            observed = _wait_for(lambda: observer.events_page("state"), lambda page: page["count"] > 0)
            assert observed["observing"] and observed["last_record_ts"] > 0
            assert [
                delta["new_value"]
                for item in observed["items"]
                for delta in iter_state_deltas(item["event"])
                if delta["path"] == path
            ] == [17]

            # Остановить наш сервер, оставив клиент-наблюдатель открытым до потери сокета.
            harness.stop()
            lost = _wait_for(
                lambda: observer.events_page("state", cursor=observed["next_cursor"]),
                lambda page: page["observation_reason"] == "disconnected",
            )
            assert lost["observing"] is False
            assert lost["last_record_ts"] == observed["last_record_ts"]
            assert lost["items"] == [] and lost["count"] == lost["dropped"] == 0
            assert lost["next_cursor"] == lost["bookmark"] == observed["next_cursor"]
            print(f"0.15: подписка, запись, разрыв связи с сохранением last_record_ts={lost['last_record_ts']}")
