"""Purpose: Проверить активацию рецепта из Qt с заменой независимого процесса на симуляторе."""

from copy import deepcopy

import pytest
import yaml

from multiprocess_framework.modules.app_module.store import ManifestStore
from multiprocess_framework.modules.frontend_module.bridge.command_sender import CommandSender
from multiprocess_framework.modules.process_module.plugins import PluginRegistry, Port, ProcessModulePlugin
from multiprocess_framework.modules.recipe.manager import RecipeManager
from multiprocess_framework.modules.recipe.recipe_engine import RecipeEngine
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import _wait_until
from multiprocess_prototype.adapters.stores.recipe_store import RecipeStoreFromManager
from multiprocess_prototype.backend.assembly import BlueprintAssembler, FullReplacePlanner
from multiprocess_prototype.domain.tests.conftest import make_test_app_services
from multiprocess_prototype.frontend.bridge.process_manager_proxy import ProcessManagerProxy
from multiprocess_prototype.frontend.bridge.request_runner import RequestRunner
from multiprocess_prototype.frontend.widgets.tabs.recipes.tab import RecipesTab
from multiprocess_prototype.orchestrator import ProcessManagerProcessApp
from multiprocess_prototype.recipes.devices_sync import inject_recipe_devices
from Plugins.processing.word_layout.tests import test_line_pm as line

from . import test_device_change_pm as paused

__all__ = []


class EmptyPredictions(ProcessModulePlugin):
    """Источник без камеры. Во время смены в паузе не создаёт заданий."""

    name = "empty_predictions"
    outputs = [Port(name="predictions", dtype="list[dict]", shape="N")]

    def configure(self, ctx):
        pass

    def process(self, item):
        return {**item, "predictions": []}


@pytest.fixture
def simulated_station(tmp_path, monkeypatch, request):
    snapshot = PluginRegistry.snapshot()
    try:
        PluginRegistry.register(EmptyPredictions.name, EmptyPredictions)
        target = paused._simulation(tmp_path, monkeypatch)
        children = line._children(tmp_path, journal=False)
        sorting, station = target.pop("processes")
        sorting["plugins"].insert(0, line._plugin(EmptyPredictions, EmptyPredictions.name))
        station.update(protected=True, executors=children["station"]["config"]["executors"])
        observer = dict(process_name="observer", plugins=[line._plugin(EmptyPredictions, EmptyPredictions.name)])
        inherited_hub = getattr(request, "param", False)
        foundation = dict(processes=[station], wires=[])
        recipe_processes = [sorting, observer] if inherited_hub else [sorting, station, observer]
        target.update(name="new", version=3, blueprint=dict(processes=recipe_processes, wires=[]))
        old = deepcopy(target)
        old["name"] = "old"
        old["devices"][0]["params"]["servo_off_running"] = "warning"
        recipes = tmp_path / "recipes"
        recipes.mkdir()
        for recipe in (old, target):
            (recipes / f"{recipe['name']}.yaml").write_text(yaml.safe_dump(recipe), encoding="utf-8")
        manifest = ManifestStore(tmp_path / "app.yaml")
        base = ""
        if inherited_hub:
            (tmp_path / "foundation.yaml").write_text(yaml.safe_dump(foundation), encoding="utf-8")
            base = "base: [foundation.yaml]\n"
        (tmp_path / "system.yaml").write_text("{}\n", encoding="utf-8")
        manifest.path.write_text(
            "name: sim\nversion: 1\npipeline: recipes/old.yaml\nrecipes: recipes\nsystem: system.yaml\n" + base,
            encoding="utf-8",
        )
        blueprint = old["blueprint"]
        if inherited_hub:
            blueprint = {**blueprint, "processes": [*foundation["processes"], *blueprint["processes"]]}
        initial = inject_recipe_devices(blueprint, old["devices"], old["name"])
        boot = BlueprintAssembler({}, log_dir=str(tmp_path), recipe_path=str(manifest.load().pipeline))
        assembled = boot.assemble(initial)
        monkeypatch.setattr(line, "_children", lambda *args, **kwargs: assembled)

        def create_pm(*, shared_resources, config):
            return ProcessManagerProcessApp(
                shared_resources=shared_resources,
                config={
                    **config,
                    "base_topologies": [foundation] if inherited_hub else [],
                    "sys_config": dict(discovery=dict(auto_discover=False), system=dict(log_dir=str(tmp_path))),
                },
            )

        monkeypatch.setattr(line, "GenericProcessManagerApp", create_pm)
        with line._line(tmp_path, monkeypatch, journal=False) as (pm, store):
            assert _wait_until(lambda: pm._run_snapshot()[0].value == "ready", 12), pm._run_detail_snapshot()
            assert _wait_until(lambda: line._agreed(store, False), 4), line._windows(store)
            yield pm, store, manifest, recipes
    finally:
        PluginRegistry.restore(snapshot)


def test_gui_activation_preserves_layout_and_confirms_driver(simulated_station, qtbot, monkeypatch):
    pm, store, manifest, recipes = simulated_station
    assert isinstance(pm._full_replace_planner, FullReplacePlanner)
    process = pm._process_registry.get_process_by_name
    previous = process("sorting")
    observer = process("observer")
    owner = line._windows(store)[0]["owner"]
    hub = process("station")
    generation = paused._check_device(pm, "warning", 0)
    catalog = RecipeStoreFromManager(RecipeManager(RecipeEngine(store, recipes)), recipes)
    assert catalog.set_active("old")
    # GUI и PM в одном процессе. Запрос идёт через RouterManager и штатный исполнитель PM.
    commands = CommandSender(pm)
    runner = RequestRunner()
    replies = []
    runner._delivered.connect(lambda reply, callback: replies.append(reply))
    tab = RecipesTab(
        make_test_app_services(recipes=catalog),
        process_manager_proxy=ProcessManagerProxy(commands, runner),
        command_sender=commands,
        persist_active_fn=lambda slug: manifest.set_pipeline(f"recipes/{slug}.yaml"),
    )
    qtbot.addWidget(tab)
    errors = []
    monkeypatch.setattr(tab, "show_error", errors.append)
    tab._on_nav_changed("new")
    tab._activate_btn.click()
    assert not tab._activate_btn.isEnabled()
    assert catalog.get_active() == "old"
    qtbot.waitUntil(lambda: bool(replies or errors), timeout=35000)
    assert not errors, (errors, replies)
    result = replies[0]["result"]
    assert result["success"] and result["ready"] == {"observer": True}, result
    assert result["device_sync"]["status"] == "applied"
    assert pm._full_replace_planner.last_device_settings_only == {"station"}
    assert process("station") is hub and hub.is_alive()
    assert process("sorting") is previous and previous.is_alive()
    assert process("observer") is not observer and not observer.is_alive()
    assert process("observer").is_alive()
    assert paused._check_device(pm, "stop", 1) != generation
    assert store.get("system.device_change")[0]["revision"] == result["device_sync"]["revision"]
    assert catalog.get_active() == "new"
    assert manifest.load().pipeline == recipes / "new.yaml"
    tab._on_nav_changed("old")
    tab._activate_btn.click()
    assert catalog.get_active() == "new"
    qtbot.waitUntil(lambda: len(replies) == 2 or bool(errors), timeout=35000)
    assert not errors, (errors, replies)
    assert replies[1]["result"]["device_sync"]["status"] == "applied"
    assert catalog.get_active() == "old"
    assert manifest.load().pipeline == recipes / "old.yaml"
    assert paused._check_device(pm, "warning", 2) != generation
    assert line._start(pm, store)
    assert line._windows(store)[0]["owner"] == owner
    assert pm._cmd_system_run_stop()["success"]
    assert not (manifest.path.parent / "sent.1").exists()


@pytest.mark.parametrize("simulated_station", [False, True], ids=["recipe-hub", "foundation-hub"], indirect=True)
def test_activation_keeps_confirmed_hub_settings_on_restart(simulated_station):
    pm, store, _, recipes = simulated_station
    target = yaml.safe_load((recipes / "new.yaml").read_text(encoding="utf-8"))
    first = pm._cmd_topology_apply({"topology_dict": target})
    assert first["success"] and first["device_sync"]["status"] == "applied", first
    paused._check_device(pm, "stop", 1)

    assert pm.restart_process("station")
    paused._wait_for_robot_tick(pm, store)
    paused._check_device(pm, "stop", 0)
    status = paused._request(pm, "device_list", {"sync_status": True})["device_sync"]
    assert status["revision"] == first["device_sync"]["revision"]

    repeated = pm._cmd_topology_apply({"topology_dict": target})
    assert repeated["success"] and not repeated.get("protected_conflicts"), repeated
    old = yaml.safe_load((recipes / "old.yaml").read_text(encoding="utf-8"))
    second = pm._cmd_topology_apply({"topology_dict": old})
    assert second["success"] and second["device_sync"]["status"] == "applied", second
    paused._check_device(pm, "warning", 2)


@pytest.mark.parametrize("failure", ["different_owner_config", "create", "rollback"])
def test_rejected_plan_keeps_route_instances_through_rollback(simulated_station, failure, monkeypatch):
    pm, store, manifest, recipes = simulated_station
    process = pm._process_registry.get_process_by_name
    previous, station, observer = (process(name) for name in ("sorting", "station", "observer"))
    owner = line._windows(store)[0]["owner"]
    generation = paused._check_device(pm, "warning", 0)
    target = yaml.safe_load((recipes / "new.yaml").read_text(encoding="utf-8"))
    attempts = []
    if failure == "different_owner_config":
        target["blueprint"]["processes"][0]["plugins"][1]["config"]["target_word"] = "А"
    else:
        create = pm._process_registry.create_and_register

        def fail_once(name, *args, **kwargs):
            attempts.append(name)
            if len(attempts) == 1 or failure == "rollback":
                return None
            return create(name, *args, **kwargs)

        monkeypatch.setattr(pm._process_registry, "create_and_register", fail_once)
    result = pm._cmd_topology_apply({"topology_dict": target})
    assert result["success"] is False, result
    if failure == "rollback":
        assert attempts == ["observer", "observer"]
        assert result["device_sync"]["status"] == "hold", result
        assert pm._cmd_system_run_start()["error"] == "device_change_pending"
        assert not observer.is_alive()
    elif failure == "create":
        assert attempts == ["observer", "observer"], result
        assert process("observer") is not observer and not observer.is_alive()
    else:
        assert "sorting" in str(result["error"]), result
        assert process("observer") is observer
    if failure != "rollback":
        assert process("observer").is_alive()
    assert process("sorting") is previous and previous.is_alive()
    assert process("station") is station and station.is_alive()
    assert paused._check_device(pm, "warning", 0) == generation
    assert line._windows(store)[0]["owner"] == owner
    assert manifest.load().pipeline == recipes / "old.yaml"
    assert not (manifest.path.parent / "sent.1").exists()
