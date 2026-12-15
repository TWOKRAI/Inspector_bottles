"""Purpose: Проверить пределы восстановления обязательств при независимом ключе операции."""

from __future__ import annotations

import multiprocessing
import time
from types import SimpleNamespace

import pytest

from Plugins.hub.device_hub.device_change import HubChange
from Plugins.hub.device_hub.operation_audit import OperationAudit
from Services.device_hub.registry.entry import DeviceEntry
from multiprocess_prototype.backend.device_change import DeviceChanges

from .test_device_change_evidence_blind import _Line
from .test_device_change_mixed_pm import TicketSorter

__all__ = []


class _Tickets(_Line):
    subject = "sort_a"
    kind = "sorter"


def _stand(path):
    line = _Tickets()
    line.pm = DeviceChanges(line.pm._pm, manifest_path=path, timeout=5, admit_hot=line.admit_hot)
    return line


def _message(state, step="reserve", **fields):
    data = dict(
        step=step,
        subject="sort_a",
        change_id=state["change_id"],
        revision=state["revision"],
        owner="line",
        arm="new",
        items=[dict(key="parcel", op="bin", result_key="ticket")],
    )
    if step != "reserve":
        data.update(boot="hub1", receipt="original")
    return dict(sender="line" if step == "reserve" else "hub", data=dict(data, **fields))


def _at_release(line, func):
    def intercept(state):
        if state["phase"] == "release" and not state.get("operations"):
            func(state)

    line.pm._publish = intercept
    return line.migrate()


@pytest.mark.parametrize("cut", ["reserve", "issue", "terminal"])
@pytest.mark.parametrize("failure", ["stop", "write"])
def test_failed_operation_boundary_never_grants_new_effect(tmp_path, cut, failure):
    path = tmp_path / "app.yaml"
    line = _stand(path)
    pm = line.pm
    save = pm._checkpoint.save
    replies = []

    def fail(value):
        if value["phase"] == "release":
            if failure == "write":
                raise OSError("no space")
            save(value)
            line.run.value = "stopping"
        else:
            save(value)

    def exercise(state):
        for step in ("reserve", "issue", "terminal"):
            if step == cut:
                pm._checkpoint.save = fail
            replies.append(pm.operation(_message(state, step, outcome="done")))
            if step == cut:
                return

    assert not _at_release(line, exercise)["success"]
    assert replies and replies[-1].get("success") is False
    assert all(r == {"status": "ok"} for r in replies[:-1])
    cold = DeviceChanges(pm._pm, manifest_path=path)
    assert cold.prevents_start()
    restored = cold.get(change_id=line.key)
    assert restored["phase"] == "hold"
    assert not cold.operation(_message(restored, "issue"))["success"]


def test_generation_lost_during_terminal_write_keeps_start_blocked(tmp_path, monkeypatch):
    path = tmp_path / "app.yaml"
    line = _stand(path)
    pm = line.pm

    def exercise(state):
        assert pm.operation(_message(state)) == {"status": "ok"}
        assert pm.operation(_message(state, "issue")) == {"status": "ok"}

    assert _at_release(line, exercise)["success"]
    state = pm.get(change_id=line.key)
    save = pm._checkpoint.save

    def lose_participant(value):
        save(value)
        monkeypatch.setattr("multiprocess_prototype.backend.device_change.generations", lambda *_: {"hub": {}})

    monkeypatch.setattr(pm._checkpoint, "save", lose_participant)
    assert not pm.operation(_message(state, "terminal", outcome="done"))["success"]
    assert pm.prevents_start()
    assert DeviceChanges(pm._pm, manifest_path=path).prevents_start()
    assert line.run.value == "stopping"


@pytest.mark.parametrize(
    "bad",
    [
        dict(arm="old"),
        dict(boot="previous"),
        dict(revision="wrong"),
        dict(owner="other"),
        dict(receipt="wrong"),
        dict(outcome="queued"),
        dict(items=[dict(key="foreign", op="bin", result_key="ticket")]),
    ],
)
def test_after_applied_only_correlated_receipt_resolves_effect(tmp_path, bad):
    path = tmp_path / "app.yaml"
    line = _stand(path)
    pm = line.pm

    def exercise(state):
        assert pm.operation(_message(state)) == {"status": "ok"}
        assert pm.operation(_message(state, "issue")) == {"status": "ok"}
        assert not pm.operation(_message(state, "issue"))["success"]

    assert _at_release(line, exercise)["success"]
    state = pm.get(change_id=line.key)
    assert state["phase"] == "applied" and pm.prevents_start()
    assert DeviceChanges(pm._pm, manifest_path=path).prevents_start()
    msg = _message(state, "terminal", outcome="done")
    assert not pm.operation(dict(msg, sender="line"))["success"]
    assert not pm.operation(dict(msg, data=msg["data"] | bad))["success"]
    assert pm.prevents_start()
    assert pm.operation(msg) == {"status": "ok"}
    assert not pm.operation(msg)["success"]
    assert not pm.prevents_start()
    assert pm.get(change_id=line.key)["operations"][0]["outcome"] == "done"
    assert DeviceChanges(pm._pm, manifest_path=path).prevents_start()


def test_terminal_write_failure_after_applied_retains_only_unknown(tmp_path, monkeypatch):
    path = tmp_path / "app.yaml"
    line = _stand(path)
    pm = line.pm

    def exercise(state):
        assert pm.operation(_message(state)) == {"status": "ok"}
        assert pm.operation(_message(state, "issue")) == {"status": "ok"}

    assert _at_release(line, exercise)["success"]
    state = pm.get(change_id=line.key)

    def fail(_):
        raise OSError("no space")

    monkeypatch.setattr(pm._checkpoint, "save", fail)
    assert not pm.operation(_message(state, "terminal", outcome="done"))["success"]
    assert pm.prevents_start()
    cold = DeviceChanges(pm._pm, manifest_path=path)
    assert cold.prevents_start()
    assert cold.get(change_id=line.key)["operations"][0]["outcome"] == "unknown"


def test_invalid_batch_keeps_prior_snapshot(tmp_path):
    line = _stand(tmp_path / "app.yaml")
    rejected = []

    def invalid(state):
        msg = _message(state)
        msg["data"]["items"] *= 2
        rejected.append(line.pm.operation(msg))

    assert _at_release(line, invalid)["success"]
    assert rejected[0]["success"] is False
    assert not line.pm.get(change_id=line.key).get("operations")


def _ticket_owner(path, gate, boundary):
    """Реальные Ledger и квитанция. Доставка PM здесь синхронная, протокол проверен отдельно на IPC."""
    line = _stand(path)
    pm = line.pm
    driver = TicketSorter(DeviceEntry.from_dict(dict(id="sort_a", name="A", kind="sorter")))
    driver.connect()
    assert driver.open_operations("line", "new", "token", time.monotonic() + 10)

    def pause(step):
        if boundary == step:
            gate.set()
            time.sleep(30)

    def request(msg, **kwargs):
        return dict(success=True, result=pm.operation(msg))

    def exercise(state):
        assert pm.operation(_message(state)) == {"status": "ok"}
        pause("reserved")
        ctx = SimpleNamespace(
            config={},
            process_name="hub",
            run_requested=True,
            router_manager=SimpleNamespace(request=request, send_async=lambda msg: pm.operation(msg)),
        )
        change = HubChange(None, ctx)
        change.boot, change.change_id, change.revision = "hub1", line.key, state["revision"]
        change.phase = "applied"
        change._release_routes = {"sort_a"}
        audit = OperationAudit(ctx)
        args = dict(ticket="parcel", bin=1, run_token="token")
        args_call = driver, driver.OP_SPECS[0], args, dict(sender="line"), lambda fn, *a: fn(*a)
        assert audit.run(*args_call, before_issue=change.before_issue)["stage"] == "queued"
        assert audit.run(*args_call, before_issue=change.before_issue)["duplicate"]
        with driver.operations.lock:
            assert driver.operations.transition(driver.pending, "sent")
        path.with_suffix(".sent").write_text(driver.pending.key, encoding="utf-8")
        pause("sent")
        with driver.operations.lock:
            assert driver.operations.transition(driver.pending, "done")
            assert not driver.operations.transition(driver.pending, "done")
        pause("lost")
        audit.drain()
        pause("done")

    raise AssertionError(_at_release(line, exercise))


@pytest.mark.parametrize("boundary", ["reserved", "sent", "lost", "done"])
def test_ticket_owner_killed_without_replaying_effect(tmp_path, boundary):
    path = tmp_path / "app.yaml"
    ctx = multiprocessing.get_context("spawn")
    gate = ctx.Event()
    owner = ctx.Process(target=_ticket_owner, args=(path, gate, boundary))
    owner.start()
    try:
        assert gate.wait(15)
    finally:
        if owner.is_alive():
            owner.kill()
        owner.join(5)
    assert owner.exitcode not in (0, None)
    cold = _stand(path).pm
    assert cold.prevents_start()
    state = cold._current
    assert state["phase"] == "hold" and len(state["operations"]) == 1
    row = state["operations"][0]
    assert (row["key"], row["result_key"], row["op"]) == ("parcel", "ticket", "bin")
    assert ("receipt" in row) == (boundary != "reserved")
    assert row["outcome"] == ("done" if boundary == "done" else "unknown")
    assert not cold.operation(_message(state, "issue"))["success"]
    assert path.with_suffix(".sent").exists() == (boundary != "reserved")
