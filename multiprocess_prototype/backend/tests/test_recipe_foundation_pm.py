"""Purpose: Проверить один рецепт с хабом из манифеста от редактора до перезапуска."""

import pytest

from multiprocess_framework.modules.recipe.manager import RecipeManager
from multiprocess_framework.modules.recipe.recipe_engine import RecipeEngine
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_prototype.adapters.stores.recipe_store import RecipeStoreFromManager
from multiprocess_prototype.backend.config.manifest import load_manifest
from multiprocess_prototype.backend.launch import SystemBuilder, compose_recipe_topology, load_topology_dict
from multiprocess_prototype.domain import TopologySession
from multiprocess_prototype.domain.entities.topology import Topology
from multiprocess_prototype.domain.tests._fakes import FakeTopologyRepository
from multiprocess_prototype.frontend.app import _save_active_topology
from multiprocess_prototype.orchestrator import build_recipe_service
from Plugins.processing.word_layout.tests import test_line_pm as line

from . import test_device_activation_path as activation
from . import test_device_change_pm as paused

simulated_station = activation.simulated_station


@pytest.mark.parametrize("simulated_station", [True], ids=["foundation-hub"], indirect=True)
def test_editor_save_recipe_activation_and_restart_resolve_foundation(simulated_station):
    pm, store, manifest, recipes = simulated_station
    bases = tuple(load_topology_dict(path) for path in manifest.load().base)
    session = TopologySession(lambda recipe: compose_recipe_topology(recipe, bases))
    session.capture_foundation({"station"})
    catalog = RecipeStoreFromManager(RecipeManager(RecipeEngine(store, recipes)), recipes)
    assert catalog.set_active("new")
    target, rev = catalog.read_canonical("new")
    session.capture_base("new", rev)
    edited = session.resolve_recipe_topology(target)
    observer = next(p for p in edited["processes"] if p["process_name"] == "observer")
    observer["plugins"][0]["config"]["test_editor_setting"] = True
    editor = FakeTopologyRepository()
    editor.save(Topology.from_dict(edited))
    assert _save_active_topology(session, catalog, editor)
    saved = catalog.read_raw("new")
    assert saved["devices"] == target["devices"]
    assert all(p["process_name"] != "station" for p in saved["blueprint"]["processes"])
    assert saved["blueprint"]["processes"][-1]["plugins"][0]["config"]["test_editor_setting"] is True

    service = build_recipe_service(pm, manifest.path)
    first = service.activate({"name": "new"})
    assert first["success"], first
    assert manifest.load().pipeline == recipes / "new.yaml"
    revision = first["apply"]["device_sync"]["revision"]
    assert paused._check_device(pm, "stop", 1)
    assert pm.restart_process("station")
    paused._wait_for_robot_tick(pm, store)
    assert _wait_until(lambda: line._agreed(store, False), 8)
    paused._check_device(pm, "stop", 0)
    status = paused._request(pm, "device_list", {"sync_status": True})["device_sync"]
    assert (status["revision"], status["routes"]) == (revision, {"rv2": "sorting"})

    reboot = SystemBuilder.from_manifest(load_manifest(manifest.path), include_presentation=False)
    hub = next(p["plugins"][0] for p in reboot._blueprint["processes"] if p["process_name"] == "station")
    assert hub["recipe_devices"] == saved["devices"]
    assert [(r["subject"], r["sender"]) for r in hub["config"]["operation_routes"]] == [("rv2", "sorting")]
