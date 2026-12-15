"""Purpose: Проверить F7a в паузе на двух носителях и настоящем ПЧ поверх RobotSimCore."""

import time
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from Plugins.hub.device_hub.plugin import DeviceHubPlugin
from Services.device_hub.drivers.vfd_driver import VfdDriver
from Services.robot_comm.testing.fake_transport import FakeRobotTransport

from .conftest import make_ctx

__all__ = []


class _Wire(FakeRobotTransport):
    """По одному экземпляру на физическое соединение. Обмен не покидает процесс."""

    offline = False
    connections = 0

    def connect(self):
        self.connections += 1
        return not self.offline and super().connect()


def _status(hub):
    return hub.cmd_device_list({"sync_status": True})["device_sync"]


@pytest.fixture
def stand(tmp_path):
    before = [
        dict(
            id="carrier",
            name="carrier",
            kind="robot",
            protocol="delta_universal3",
            transport={"type": "tcp", "host": "127.0.0.1"},
            params={"word_order": "little", "poll_interval_s": 0.1},
        ),
        dict(
            id="belt",
            name="belt",
            kind="vfd",
            protocol="gd20_bridge",
            transport={"type": "bridge", "bridge": "carrier"},
        ),
        dict(
            id="other",
            name="other",
            kind="robot",
            protocol="sim",
            transport={"type": "tcp", "host": "127.0.0.1"},
        ),
    ]
    origin = "recipe:line"
    ctx = make_ctx(dict(recipe_devices=before, recipe_origin=origin), tmp_registry=tmp_path / "hub.yaml")
    ctx.run_requested = False
    hub = DeviceHubPlugin()
    hub.configure(ctx)
    manager = hub._manager
    old, new, other = _Wire(), _Wire(), _Wire()
    manager.set_driver_options("robot", "delta_universal3", transport=old)
    manager.set_driver_options("robot", "sim", transport=other)
    try:
        hub.start(ctx)
        hub._process_conn_queue()
        hub._ensure_device_workers()
        assert manager.get_driver("carrier").is_connected and old.is_connected
        assert manager.get_driver("other").is_connected and other.is_connected
        assert isinstance(manager.get_driver("belt"), VfdDriver)
        assert hub.cmd_vfd_get_status({"device_id": "belt"})["status"] == "ok"
        manager.set_driver_options("robot", "delta_universal3", transport=new)
        after = deepcopy(before)
        after[0]["params"]["poll_interval_s"] = 0.25
        # Даже если новая запись моста идёт первой, подключить его можно только после носителя.
        after[0], after[1] = after[1], after[0]
        initial = _status(hub)
        plan = dict(
            target=ctx.process_name,
            devices=after,
            origin=origin,
            previous=initial["revision"],
            revision=uuid4().hex,
            change_id=uuid4().hex,
            phase="install",
            boot=initial["boot"],
            deadline=time.monotonic() + 10,
        )
        ctx.router_manager.request.return_value = {"success": True, "result": deepcopy(plan)}
        assert hub.cmd_device_sync_set({"change_id": plan["change_id"]})["status"] == "ok"
        yield SimpleNamespace(hub=hub, manager=manager, ctx=ctx, old=old, new=new, other=other, plan=plan)
    finally:
        hub.shutdown(ctx)


def _commit(stand):
    decision = dict(stand.plan, phase="commit", decision="commit")
    stand.ctx.router_manager.request.return_value = {"success": True, "result": decision}
    stand.hub._change.advance()
    stand.hub._ensure_device_workers()


def test_bridge_switches_transport_after_carrier_only_once(stand, monkeypatch):
    hub, manager = stand.hub, stand.manager
    carrier, belt = manager.get_driver("carrier"), manager.get_driver("belt")
    other, tick = manager.get_driver("other"), hub._tick_writers["other"]

    def forbid_reload(profile):
        raise AssertionError(f"Смена параметров перечитала прежний профиль {profile}")

    monkeypatch.setattr(manager, "_load_protocol", forbid_reload)
    hub._change.advance()
    state = _status(hub)
    assert state["phase"] == "ready", state
    assert state["revision"] == stand.plan["previous"]
    assert manager.get("carrier").params["poll_interval_s"] == 0.1
    assert not carrier.is_connected and not belt.is_connected and not stand.old.is_connected
    assert manager.get_driver("carrier") is not carrier
    assert manager.get_driver("carrier").entry.params["poll_interval_s"] == 0.25
    assert hub.cmd_vfd_set_freq({"device_id": "belt", "hz": 17})["status"] == "error"
    _commit(stand)
    state = _status(hub)
    assert (state["phase"], state["revision"]) == ("applied", stand.plan["revision"])
    assert manager.get("carrier").params["poll_interval_s"] == 0.25
    assert isinstance(manager.get_driver("belt"), VfdDriver)
    assert stand.new.is_connected
    previous = list(stand.old.transactions)
    assert hub.cmd_vfd_set_freq({"device_id": "belt", "hz": 23})["status"] == "ok"
    assert hub.cmd_vfd_get_status({"device_id": "belt"})["status"] == "ok"
    assert stand.new.read_registers(0x1202, 1) == [2300]
    assert stand.old.transactions == previous and not stand.old.is_connected
    assert hub.cmd_device_sync_set({"change_id": stand.plan["change_id"]})["phase"] == "applied"
    hub._change.advance()
    assert stand.old.connections == stand.new.connections == stand.other.connections == 1
    assert manager.get_driver("other") is other and other.is_connected
    assert hub._tick_writers["other"] == tick


@pytest.mark.parametrize(
    ("at", "connections"),
    [
        (("belt", "disconnected"), 0),
        (("carrier", "connecting"), 0),
        (("carrier", "connected"), 1),
        (("belt", "connecting"), 1),
    ],
)
def test_stop_between_carrier_and_bridge_retains_unconfirmed_write(stand, monkeypatch, at, connections):
    hub, manager = stand.hub, stand.manager
    notify = hub._set_conn
    stops = []

    def stop(name, state, **kwargs):
        notify(name, state, **kwargs)
        if (name, state) == at and not stops:
            stops.append(hub.cmd_vfd_stop({"device_id": "belt"}))

    monkeypatch.setattr(hub, "_set_conn", stop)
    hub._change.advance()
    assert len(stops) == 1 and stops[0]["status"] == "error", stops
    assert manager.get_driver("belt").stop_write_pending
    _commit(stand)
    state = _status(hub)
    assert (state["phase"], state["revision"]) == ("hold", stand.plan["previous"])
    assert manager.changing("carrier") and manager.changing("belt")
    assert manager.get_driver("belt").stop_write_pending
    assert not manager.get_driver("belt").is_connected
    assert stand.new.connections == connections
    assert hub.cmd_vfd_set_freq({"device_id": "belt", "hz": 13})["status"] == "error"
    assert manager.get_driver("other").is_connected and stand.other.connections == 1


@pytest.mark.parametrize("at", ["carrier", "belt"])
def test_carrier_lost_while_publishing_connection_holds_both_routes(stand, monkeypatch, at):
    hub, manager = stand.hub, stand.manager
    notify = hub._set_conn

    def lose_link(name, state, **kwargs):
        notify(name, state, **kwargs)
        if (name, state) == (at, "connected"):
            stand.new.disconnect()

    monkeypatch.setattr(hub, "_set_conn", lose_link)
    hub._change.advance()
    assert stand.new.connections == 1 and not stand.new.is_connected
    assert _status(hub)["phase"] == "hold"
    _commit(stand)
    state = _status(hub)
    assert (state["phase"], state["revision"]) == ("hold", stand.plan["previous"])
    assert manager.changing("carrier") and manager.changing("belt")
    assert not manager.get_driver("belt").is_connected
    assert hub.cmd_vfd_set_freq({"device_id": "belt", "hz": 13})["status"] == "error"
    assert manager.get_driver("other").is_connected and stand.other.connections == 1


def test_link_loss_retries_same_candidate_without_touching_neighbor(stand):
    hub, manager = stand.hub, stand.manager
    stand.new.offline = True
    hub._change.advance()
    state = _status(hub)
    assert state["phase"] == "connecting" and "carrier" in state["reason"], state
    assert state["revision"] == stand.plan["previous"]
    candidate = manager.get_driver("carrier")
    assert not candidate.is_connected and not manager.get_driver("belt").is_connected
    assert not stand.old.is_connected and stand.new.connections == 1
    assert manager.get_driver("other").is_connected and stand.other.connections == 1
    assert hub.cmd_device_connect({"device_id": "carrier"})["status"] == "error"
    stand.new.offline = False
    hub._change.advance()
    assert _status(hub)["phase"] == "ready"
    _commit(stand)
    assert _status(hub)["phase"] == "applied"
    assert manager.get_driver("carrier") is candidate and stand.new.connections == 2
    assert manager.get_driver("belt").is_connected
    assert hub.cmd_vfd_get_status({"device_id": "belt"})["status"] == "ok"


def test_direct_updates_cannot_bypass_a_claimed_route(stand):
    hub, manager = stand.hub, stand.manager
    hub._change.advance()
    assert _status(hub)["phase"] == "ready"
    before = manager.list_devices()
    unsafe = dict(manager.get("carrier").to_dict(), params={"poll_interval_s": 9})
    assert hub.cmd_device_upsert(dict(unsafe))["status"] == "error"
    assert (
        hub.cmd_device_upsert_many({"devices": [dict(id="extra", kind="robot", name="extra"), unsafe]})["status"]
        == "error"
    )
    assert hub.cmd_device_remove({"device_id": "carrier"})["status"] == "error"
    assert hub.cmd_device_connect({"device_id": "carrier"})["status"] == "error"
    assert manager.list_devices() == before
    _commit(stand)
    assert hub.cmd_device_upsert(dict(unsafe))["status"] == "error"
    assert manager.get("carrier").params["poll_interval_s"] == 0.25


def test_rejected_carrier_removal_before_claim_preserves_live_tick(stand):
    hub, manager = stand.hub, stand.manager
    assert not manager.changing("carrier")
    old = manager.get_driver("carrier")
    tick = hub._tick_writers["carrier"]
    assert hub.cmd_device_remove({"device_id": "carrier"})["status"] == "error"
    hub._ensure_device_workers()
    assert hub._desired_connected.get("carrier") is True
    assert hub._tick_writers.get("carrier") == tick
    assert manager.get_driver("carrier") is old and old.is_connected
    assert manager.get_driver("belt").is_connected
    hub._change.advance()
    assert _status(hub)["phase"] == "ready"
    _commit(stand)
    assert _status(hub)["phase"] == "applied"
    assert stand.old.connections == stand.new.connections == stand.other.connections == 1


def test_unconfirmed_stop_started_before_claim_cannot_be_stranded_on_replaced_bridge(stand, monkeypatch):
    hub, manager = stand.hub, stand.manager
    before = manager.get_driver("belt")
    sync = hub._operation_audit.sync
    stand.old.fail_next_op = True
    interruptions = []

    def interleave(origin, subject, op, *args, **kwargs):
        if (subject, op) == ("belt", "stop"):
            # Команда уже вошла в хаб, но запись STOP ещё не началась.
            hub._change.advance()
            interruptions.append(_status(hub)["phase"])
        return sync(origin, subject, op, *args, **kwargs)

    monkeypatch.setattr(hub._operation_audit, "sync", interleave)
    reply = hub.cmd_vfd_stop({"device_id": "belt"})
    assert len(interruptions) == 1 and reply["code"] == "stop_unconfirmed"
    assert before.stop_write_pending
    _commit(stand)
    state = _status(hub)
    assert (state["phase"], state["revision"]) == ("hold", stand.plan["previous"])
    assert manager.get_driver("belt") is before and before.stop_write_pending
    assert stand.new.connections == 0
    assert hub.cmd_vfd_set_freq({"device_id": "belt", "hz": 13})["status"] == "error"


def test_disconnect_after_initial_check_reaches_previous_carrier(stand, monkeypatch):
    hub, manager = stand.hub, stand.manager
    before = manager.get_driver("carrier")
    check = hub._change._check
    replies = []

    def disconnect():
        check()
        if not replies:
            # Намерение уже проверено. Поколение маршрута ещё прежнее.
            replies.append(hub.cmd_device_disconnect({"device_id": "carrier"}))

    monkeypatch.setattr(hub._change, "_check", disconnect)
    hub._change.advance()
    hub._process_conn_queue()
    hub._ensure_device_workers()
    assert len(replies) == 1 and replies[0]["status"] == "ok"
    assert _status(hub)["phase"] == "hold"
    assert manager.get_driver("carrier") is before
    assert not stand.old.is_connected and not before.is_connected
    assert not manager.get_driver("belt").is_connected
    assert stand.new.connections == 0
    assert manager.get_driver("other").is_connected and stand.other.connections == 1


def test_previous_generation_disconnect_cannot_reach_installed_candidate(stand):
    hub, manager = stand.hub, stand.manager
    before = manager.route_generation("carrier")
    hub._change.advance()
    assert _status(hub)["phase"] == "ready"
    assert manager.route_generation("carrier") == before + 1
    hub._conn_queue.put(("disconnect", "carrier", before))
    hub._process_conn_queue()
    assert manager.get_driver("carrier").is_connected and stand.new.is_connected
    assert manager.get_driver("belt").is_connected
    _commit(stand)
    assert _status(hub)["phase"] == "applied"
    assert stand.new.connections == 1


@pytest.mark.parametrize("patch", [dict(host="192.0.2.1"), dict(port=502), dict(type="serial"), dict(unit_id=2)])
def test_preview_rejects_retargeting_an_existing_driver(stand, patch):
    plan = deepcopy(stand.plan)
    plan["devices"][1]["transport"].update(patch)
    with pytest.raises(RuntimeError, match="транспорта"):
        stand.hub._change.preview(plan)
    assert stand.manager.get("carrier").transport == {"type": "tcp", "host": "127.0.0.1"}
    assert stand.old.is_connected and not stand.new.is_connected


def test_private_sync_cannot_remove_a_rejected_live_target(stand):
    hub, manager = stand.hub, stand.manager
    previous = manager.list_devices()
    wishes = dict(hub._desired_connected)
    issuer = manager.get_driver("carrier")
    result = hub._apply_recipe_set({"origin": "recipe:line", "devices": [stand.plan["devices"][1]]})
    assert result["status"] == "error" and result["removed"] == []
    assert manager.list_devices() == previous and hub._desired_connected == wishes
    assert issuer is manager.get_driver("carrier") and issuer.is_connected


def _manual_bridge():
    return dict(
        id="manual",
        name="manual",
        kind="vfd",
        protocol="gd20_bridge",
        transport={"type": "bridge", "bridge": "carrier"},
    )


@pytest.mark.parametrize("change", ["binding", "origin", "profile"])
def test_direct_batch_cannot_retarget_manual_device_or_connect_subset(stand, change):
    hub, manager = stand.hub, stand.manager
    assert hub.cmd_device_upsert(_manual_bridge())["status"] == "ok"
    assert manager.connect("manual")
    driver = manager.get_driver("manual")
    row = {"id": "manual"}
    request = {"devices": [dict(id="extra", kind="vfd", name="extra"), row], "connect": True}
    if change == "binding":
        row["transport"] = {"type": "bridge", "bridge": "other"}
    elif change == "origin":
        request["origin"] = "recipe:other"
    else:
        row["protocol"] = "other"
    before = manager.list_devices()
    desired = dict(hub._desired_connected)
    assert hub.cmd_device_upsert_many(request)["status"] == "error"
    assert hub.cmd_device_upsert(dict(row, origin=request.get("origin", "manual")))["status"] == "error"
    assert manager.list_devices() == before and manager.get_driver("manual") is driver
    assert hub._desired_connected == desired and hub._conn_queue.empty()
    assert hub.cmd_device_upsert(dict(id="manual", name="new"))["status"] == "ok"
    assert manager.get("manual").name == "new"


def test_batch_connect_uses_generation_from_registration(stand, monkeypatch):
    hub, manager = stand.hub, stand.manager
    original = hub._publish_full_registry

    def replace_before_connect():
        original()
        manager.upsert({"id": "manual", "transport": {"type": "bridge", "bridge": "other"}})

    monkeypatch.setattr(hub, "_publish_full_registry", replace_before_connect)
    result = hub.cmd_device_upsert_many({"devices": [_manual_bridge()], "connect": True})
    assert result == {"status": "ok", "count": 1, "results": [{"status": "ok"}]}
    assert manager.get("manual").transport["bridge"] == "other"
    assert "manual" not in hub._desired_connected and hub._conn_queue.empty()


def test_manual_bridge_added_after_graph_check_cannot_reach_candidate(stand, monkeypatch):
    hub, manager = stand.hub, stand.manager
    before = manager.get_driver("carrier")
    begin = manager.begin_handoff
    replies = []

    def add_bridge(subject):
        if not replies:
            replies.append(hub.cmd_device_upsert(_manual_bridge()))
            replies.append(hub.cmd_device_connect({"device_id": "manual"}))
        return begin(subject)

    monkeypatch.setattr(manager, "begin_handoff", add_bridge)
    hub._change.advance()
    hub._process_conn_queue()
    hub._ensure_device_workers()
    assert [r["status"] for r in replies] == ["ok", "ok"]
    assert hub.cmd_vfd_set_freq({"device_id": "manual", "hz": 19})["status"] == "error"
    assert _status(hub)["phase"] == "hold"
    assert stand.new.connections == 0 and not stand.new.transactions
    assert manager.get_driver("carrier") is before and before.is_connected
    assert manager.get_driver("other").is_connected and stand.other.connections == 1


def test_direct_connect_cannot_attach_new_bridge_to_claimed_carrier(stand):
    manager = stand.manager
    manager.upsert(_manual_bridge())
    change = manager.begin_handoff("carrier")
    with pytest.raises(RuntimeError, match="carrier"):
        manager.connect("manual")
    # Без зарегистрированного драйвера супервизор не запустит реконнект тактом.
    assert manager.get_driver("manual") is None
    manager.cancel_handoff(change)
    assert manager.connect("manual")


def test_carrier_claim_waits_for_earlier_bridge_connect(stand, monkeypatch):
    manager = stand.manager
    manager.upsert(_manual_bridge())
    connect = VfdDriver.connect
    claims = []

    def claim_during_connect(driver):
        change = manager.begin_handoff("carrier")
        claims.append(change)
        assert not manager.handoff_ready(change)
        return connect(driver)

    monkeypatch.setattr(VfdDriver, "connect", claim_during_connect)
    assert manager.connect("manual")
    assert len(claims) == 1 and manager.handoff_ready(claims[0])
    manager.cancel_handoff(claims[0])


def test_metadata_only_commit_changes_origin_without_restarting_drivers(stand):
    hub, manager = stand.hub, stand.manager
    rows = [manager.get(key).to_dict() for key in ("carrier", "belt", "other")]
    for row in rows:
        row.pop("origin")
    rows[0]["name"] = "Новый заголовок"
    stand.plan.update(devices=rows, origin="recipe:second")
    stand.ctx.router_manager.request.return_value = {"success": True, "result": deepcopy(stand.plan)}
    workers = dict(hub._tick_writers)
    drivers = [manager.get_driver(row["id"]) for row in rows]
    hub._change.advance()
    assert _status(hub)["phase"] == "ready"
    assert manager.get("carrier").name == "carrier"
    _commit(stand)
    assert _status(hub)["phase"] == "applied"
    assert manager.get("carrier").name == rows[0]["name"]
    assert {manager.get(row["id"]).origin for row in rows} == {"recipe:second"}
    assert hub.cmd_device_sync_set({"devices": rows, "origin": "recipe:second"})["phase"] == "applied"
    assert drivers == [manager.get_driver(row["id"]) for row in rows]
    assert hub._tick_writers == workers and not stand.new.connections


def test_bridge_without_background_poll_confirms_connection_by_read(stand):
    driver = stand.manager.get_driver("belt")
    assert driver.tick() is None
    transactions = len(stand.old.transactions)
    assert driver.confirm_handoff()
    assert len(stand.old.transactions) > transactions
    assert driver.confirm_handoff()
    stand.old.ticks_per_read = 0  # TCP жив, но зеркало не обновляется между двумя чтениями
    assert not driver.confirm_handoff()
    driver.set_degraded()
    assert not driver.confirm_handoff()


@pytest.mark.parametrize("outcome", ["answer_lost", "other_boot", "conflict", "expired"])
def test_decision_is_read_only_for_this_generation_and_plan(stand, monkeypatch, outcome):
    hub, manager = stand.hub, stand.manager
    hub._change.advance()
    assert _status(hub)["phase"] == "ready"
    driver = manager.get_driver("carrier")
    permission = dict(deepcopy(stand.plan), phase="commit", decision="commit")
    if outcome == "other_boot":
        permission["boot"] = uuid4().hex
    if outcome == "conflict":
        permission["devices"][1]["params"]["poll_interval_s"] = 0.75
    if outcome == "expired":
        from Plugins.hub.device_hub import device_change

        monkeypatch.setattr(device_change, "time", SimpleNamespace(monotonic=lambda: stand.plan["deadline"] + 1))
    stand.ctx.router_manager.request.return_value = {"success": outcome != "answer_lost", "result": permission}
    hub._change.advance()
    assert _status(hub)["revision"] == stand.plan["previous"]
    assert manager.get("carrier").params["poll_interval_s"] == 0.1
    assert hub.cmd_vfd_set_freq({"device_id": "belt", "hz": 13})["status"] == "error"
    assert manager.get_driver("other").is_connected and stand.other.connections == 1
    _commit(stand)
    expected = "applied" if outcome in {"answer_lost", "other_boot"} else "hold"
    assert _status(hub)["phase"] == expected
    assert manager.get_driver("carrier") is driver and stand.new.connections == 1
