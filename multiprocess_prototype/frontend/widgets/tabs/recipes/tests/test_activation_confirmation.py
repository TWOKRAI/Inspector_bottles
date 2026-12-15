"""Purpose: Проверить, что смену рецепта подтверждает ProcessManager."""

from unittest.mock import MagicMock

import pytest

from multiprocess_prototype.domain.tests._fakes import FakeRecipeStore
from multiprocess_prototype.frontend.widgets.tabs.recipes.presenter import RecipesPresenter
from multiprocess_prototype.frontend.widgets.tabs.recipes.view import IRecipesView


__all__ = []


def _recipe():
    return {
        "name": "new",
        "devices": [{"id": "a", "kind": "sorter", "params": {"threshold": 1}}],
        "blueprint": {"processes": [], "wires": []},
    }


def _applied():
    return {"success": True, "device_sync": {"status": "applied"}}


@pytest.fixture()
def switch():
    store = FakeRecipeStore(active="old", raw={"old": {}, "new": _recipe()})
    store.set_active = MagicMock(wraps=store.set_active)
    callbacks = []
    events = []
    view = MagicMock(spec=IRecipesView)
    commands = MagicMock()
    commands.dispatch.side_effect = lambda cmd, **kw: events.append(("dispatch", cmd.slug, store.get_active()))
    presenter = RecipesPresenter(
        store=store,
        view=view,
        commands=commands,
        apply_topology_fn=lambda source, reply: callbacks.append(reply),
        persist_active_fn=lambda slug: events.append(("persist", slug)),
    )
    presenter.on_set_active("new")
    return presenter, store, view, callbacks, events


def test_activation_waits_for_confirmed_settings_and_consumes_only_one_answer(switch):
    _, store, view, callbacks, events = switch
    store.set_active.assert_not_called()
    assert events == []
    callbacks[0]({"type": "response", "success": True, "result": _applied()})
    callbacks[0](_applied())
    store.set_active.assert_called_once_with("new")
    assert events == [("dispatch", "new", "new"), ("persist", "new")]
    view.show_error.assert_not_called()


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"success": False, "error": "timeout"},
        {"success": True},
        {"success": True, "device_sync": {"status": "queued"}},
        {"success": True, "device_sync": {"status": "failed"}},
        {"success": True, "device_sync": {"status": "applied", "success": False}},
        {"success": True, "device_sync": {"status": "applied", "error": "failed"}},
        {"success": True, "result": None},
        {"success": True, "result": _applied(), "error": "timeout"},
        {**_applied(), "success": 1},
        {**_applied(), "dispatched": True},
        {**_applied(), "rolled_back": True},
        {"success": False, "result": _applied()},
        {"success": True, "result": {"success": False, "error": "rollback"}},
    ],
)
def test_unconfirmed_activation_has_no_side_effects(switch, answer):
    presenter, store, view, callbacks, events = switch
    callbacks[0](answer)
    store.set_active.assert_not_called()
    assert events == []
    assert store.get_active() == "old"
    assert not presenter._apply_in_flight
    view.show_error.assert_called_once()


def test_late_answer_cannot_complete_next_attempt_for_same_slug(switch):
    presenter, store, view, callbacks, events = switch
    callbacks[0]({"success": False, "result": {"success": False, "error": "busy", "message": "Сначала остановить"}})
    assert "Сначала остановить" in view.show_error.call_args.args[0]
    presenter.on_set_active("new")
    callbacks[0](_applied())
    assert presenter._apply_in_flight
    assert events == []
    store.set_active.assert_not_called()
    callbacks[1](_applied())
    store.set_active.assert_called_once_with("new")


@pytest.mark.parametrize("change", ["delete", "replace", "switch"])
def test_response_cannot_activate_replacement(switch, change):
    _, store, view, callbacks, events = switch
    if change == "delete":
        store.delete("new")
    elif change == "replace":
        store.save_raw("new", {**_recipe(), "devices": []})
    else:
        store.deactivate()
    callbacks[0](_applied())
    store.set_active.assert_not_called()
    assert events == []
    view.show_error.assert_called_once()


def test_exception_after_synchronous_callback_does_not_undo_acknowledged_switch():
    store = FakeRecipeStore(active="old", raw={"old": {}, "new": _recipe()})
    view = MagicMock(spec=IRecipesView)

    def apply(source, reply):
        reply(_applied())
        raise OSError("feedback unavailable")

    presenter = RecipesPresenter(store, view, apply_topology_fn=apply)
    presenter.on_set_active("new")
    assert store.get_active() == "new"
    assert not presenter._apply_in_flight


def test_tab_sends_only_topology_to_pm_and_waits_for_real_result(qtbot):
    from multiprocess_prototype.frontend.bridge.process_manager_proxy import ProcessManagerProxy
    from multiprocess_prototype.frontend.widgets.tabs.recipes.tab import RecipesTab

    from ._helpers import make_recipes_services

    commands = MagicMock()
    runner = MagicMock()
    proxy = ProcessManagerProxy(command_sender=commands, runner=runner)
    store = FakeRecipeStore(raw={"new": _recipe()})
    tab = RecipesTab(make_recipes_services(recipes=store), process_manager_proxy=proxy, command_sender=commands)
    qtbot.addWidget(tab)
    tab._presenter.on_set_active("new")
    assert store.get_active() is None
    runner.submit.assert_called_once()
    request, reply = runner.submit.call_args.args
    commands.request_system_command.return_value = {"type": "response", "success": True, "result": _applied()}
    reply(request())
    commands.request_system_command.assert_called_once_with({"cmd": "topology.apply", "topology_dict": _recipe()})
    commands.send_action_command.assert_not_called()
    assert store.get_active() == "new"


def test_editor_uses_the_confirmed_revision_if_file_changes_before_event_delivery():
    from multiprocess_prototype.domain.events import RecipeActivated
    from multiprocess_prototype.domain.topology_session import TopologySession
    from multiprocess_prototype.frontend.app import _make_recipe_activated_handler

    session = TopologySession()
    store = FakeRecipeStore(raw={"new": _recipe()})
    _, checked = store.read_raw_with_rev("new")
    store.save_raw("new", {**_recipe(), "devices": []})
    _make_recipe_activated_handler(session, store)(RecipeActivated(slug="new", recipe_rev=checked))
    assert session.base_rev_for("new") == checked != store.read_raw_with_rev("new")[1]
