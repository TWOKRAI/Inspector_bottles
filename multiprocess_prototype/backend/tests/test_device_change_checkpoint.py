"""Purpose: Проверить границы записи решения и его наблюдения при остановке и аварии."""

from __future__ import annotations

from copy import deepcopy

import pytest

from multiprocess_framework.modules.app_module import ManifestStore
from multiprocess_prototype.backend.device_change import DeviceChanges

from .test_device_change_evidence_blind import _Hub, _Line

__all__ = []


def _backed(tmp_path, *, line=False):
    transport = _Line() if line else _Hub(["idle", "paused", "ready", "applied"], lambda _: None)
    transport.pm = DeviceChanges(transport.pm._pm, manifest_path=tmp_path / "app.yaml", admit_hot=transport.admit_hot)
    return transport


@pytest.mark.parametrize("phase", ["preparing", "drain", "boundary", "install", "commit", "release", "applied"])
@pytest.mark.parametrize("failure", ["stop", "write"])
def test_failed_boundary_keeps_start_closed(tmp_path, monkeypatch, phase, failure):
    transport = _backed(tmp_path, line=True)
    pm = transport.pm
    checkpoint = pm._checkpoint
    save = checkpoint.save
    seen = []

    def interrupt(state):
        if state["phase"] != phase:
            return save(state)
        seen.append(pm.get(change_id=transport.key)["phase"])
        if failure == "write":
            raise OSError("disk full")
        save(state)
        transport.run.value = "stopping"

    monkeypatch.setattr(checkpoint, "save", interrupt)
    result = transport.migrate()
    assert seen and not result["success"], result
    assert pm.prevents_start()
    assert pm.get(change_id=transport.key)["phase"] == "hold"
    assert pm._checkpoint._store.read_checkpoint("device_change")["phase"] == "hold"
    if phase == "commit":
        assert (pm.get(change_id=transport.key).get("decision") == "commit") == (failure == "stop")
    if phase in ("preparing", "drain", "boundary"):
        assert not transport.sent


def test_checkpoint_failure_after_topology_preserves_actual_result(tmp_path, monkeypatch):
    transport = _backed(tmp_path)
    pm = transport.pm
    save = pm._checkpoint.save
    monkeypatch.setattr(pm, "_preflight", lambda plan, *_: plan.update(boot="a", previous="A"))

    def fail(state):
        if state["topology_applied"] and state["phase"] != "hold":
            raise OSError("write")
        save(state)

    monkeypatch.setattr(pm._checkpoint, "save", fail)
    target = dict(processes=[dict(name="hub", plugins=[dict(plugin_name="device_hub")])], devices=[])
    reply = pm.apply(target, lambda _: dict(success=True), change_id=transport.key)
    assert not reply["success"] and reply["topology_applied"] and not reply["rolled_back"]
    assert pm.get(change_id=transport.key)["topology_applied"] and pm.prevents_start()


def test_broken_observers_do_not_change_decision(tmp_path):
    transport = _backed(tmp_path)

    def broken(_):
        raise RuntimeError("no observer")

    transport.pm._pm._log_warning = broken
    assert transport.migrate()["success"]
    assert not transport.pm.prevents_start()


def test_damaged_checkpoint_is_not_absence(tmp_path):
    transport = _backed(tmp_path)
    assert transport.migrate()["success"]
    manifest = tmp_path / "app.yaml"
    path = next(tmp_path.glob("*.device_change.state.yaml"))
    path.write_text("value: {}", encoding="utf-8")
    ManifestStore(manifest).set_pipeline("next.yaml")
    transport.pm = DeviceChanges(transport.pm._pm, manifest_path=manifest)
    assert transport.pm.prevents_start()
    assert not transport.migrate()["success"]
    assert len(transport.sent) == 1


@pytest.mark.parametrize(
    "terminal", [dict(pending=["still_active"]), dict(paused=True), dict(drained=True), dict(released=True)]
)
def test_contradictory_commit_must_never_open(terminal):
    transport = _Line(terminal=terminal)
    assert not transport.migrate()["success"] and transport.pm.prevents_start()


@pytest.mark.parametrize(
    "fields",
    [dict(release_authorized=False), dict(execution="unknown"), dict(topology_applied=True), dict(schema=True)],
)
def test_inconsistent_terminal_with_valid_digest_cannot_reopen(tmp_path, fields):
    transport = _backed(tmp_path, line=True)
    assert transport.migrate()["success"]
    path = tmp_path / "app.yaml"
    store = ManifestStore(path)
    original = store.read_checkpoint("device_change")
    cold = DeviceChanges(transport.pm._pm, manifest_path=path)
    assert cold.get(change_id=transport.key) == original and not cold.prevents_start()
    store.write_checkpoint("device_change", original | fields, expected=original)
    cold = DeviceChanges(transport.pm._pm, manifest_path=path)
    assert cold.prevents_start()
    assert len(transport.sent) == 1


def test_abort_can_only_complete_a_paused_topology_change(tmp_path):
    transport = _backed(tmp_path, line=True)
    path = tmp_path / "app.yaml"
    store = ManifestStore(path)
    assert transport.migrate()["success"]
    original = store.read_checkpoint("device_change")
    invalid = dict(original, phase="aborted")
    del invalid["decision"], invalid["release_authorized"]
    store.write_checkpoint("device_change", invalid, expected=original)
    assert DeviceChanges(transport.pm._pm, manifest_path=path).prevents_start()
    paused = dict(invalid, running=False)
    del paused["routes"], paused["owners"], paused["reservations"]
    store.write_checkpoint("device_change", paused, expected=invalid)
    assert not DeviceChanges(transport.pm._pm, manifest_path=path).prevents_start()


@pytest.mark.parametrize("changed", ["routes", "implementation", "legacy", None])
def test_cold_hot_commit_matches_the_effective_boot_configuration(tmp_path, changed):
    transport = _backed(tmp_path, line=True)
    assert transport.migrate()["success"]
    path = tmp_path / "app.yaml"
    store = ManifestStore(path)
    applied = store.read_checkpoint("device_change")
    assert "devices" not in applied and "restart_fingerprint" in applied
    boot = deepcopy(transport.pm._pm._process_configs)
    plugin = boot["hub"]["config"]["plugins"][0]
    del plugin["config"]["recipe_revision"]
    plugin["recipe_origin"] = plugin["config"].pop("recipe_origin")
    if changed == "routes":
        plugin["config"]["operation_routes"] = [{"subject": "rv2", "sender": "other"}]
    elif changed == "implementation":
        plugin["plugin_class"] = "other.DeviceHub"
    elif changed == "legacy":
        older = {key: value for key, value in applied.items() if key != "restart_fingerprint"}
        store.write_checkpoint("device_change", older, expected=applied)

    cold = DeviceChanges(transport.pm._pm, manifest_path=path)
    config = cold.restore_hot_configuration(boot)
    assert cold.requires_manual_start()
    if changed:
        assert cold.prevents_start()
        assert config is boot
        assert not cold.reconcile(step="prepare", change_id=transport.key)["success"]
    else:
        assert not cold.prevents_start()
        hub = config["hub"]["config"]["plugins"][0]
        assert hub["config"]["recipe_revision"] == applied["revision"]
        assert "recipe_revision" not in plugin["config"]
