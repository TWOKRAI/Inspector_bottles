"""Purpose: Явный стенд согласования и реального движения по коду драйвера с двойником клиента."""

__all__ = []

import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from Plugins.hub.device_hub.tests.test_stop_not_blocked import _Reply, make_rig  # noqa: F401
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _Rig
from Services.device_hub.tests.test_robot_driver_v2 import driver_scope  # noqa: F401
from Services.device_hub.tests.test_v2_job_outcomes import _armed

from .test_state_progress import _disc, _feed, _make


def test_cold_layout_stays_closed():
    layout, _, state = _make("М", start=False)
    layout.resume(layout._ctx)
    assert "robot_job" not in _feed(layout, _disc("М", 1))
    assert state.last()["done"] is False


@pytest.mark.parametrize("fault", [None, "servo_off", "lost_reply", "lost_after_done"])
def test_mir_through_command_manager_and_driver(make_rig, fault):  # noqa: F811
    hub = make_rig()
    driver, client = _armed()
    hub.factory("robot", lambda *_: driver)
    hub.upsert("rv2", "robot", "delta_v2")
    assert hub.connect("rv2")
    driver.close_operations("fixture.pause")
    layout, _, state = _make("МИР", {"device_id": "rv2"}, start=False)
    progress = layout._progress
    rio = _Rig(device_id="rv2")
    messages = []

    def request(message, timeout):
        response = _Reply()
        messages.append(message)
        hub.cm.handle_command(message, reply=response)
        assert response.done.wait(timeout)
        if fault == "lost_after_done":
            driver.tick(None)
            layout.receive_outcomes("execution", driver.operation_snapshot(time.time()))
        if fault in ("lost_reply", "lost_after_done"):
            return {"success": False, "error": "timeout"}
        return response.items[0]

    rio.plugin._client = rio.plugin._make_client(
        SimpleNamespace(process_name="layout", router_manager=SimpleNamespace(request=request))
    )
    rio.services.state_proxy.get = lambda path, default: progress.level(time.time())
    layout.pause(layout._ctx)
    rio.plugin.pause(rio.ctx)
    rio.plugin._observe_owner()
    transfer = rio.plugin._transfer.window

    # Две публикации покоя и предложение токена — стенд. Финалы только из реальной очереди драйвера.
    def echo(token):
        now = time.time()
        header = dict(owner=progress.owner, arm=progress.arm, run_token=token, active=[], accepting=False)
        layout.receive_outcomes("transfer", transfer.snapshot(now, **header))
        execution = driver.operation_snapshot(now)
        execution[0].update(header)
        layout.receive_outcomes("execution", execution)

    echo("")
    layout.resume(layout._ctx)
    rio.plugin.resume(rio.ctx)
    token = uuid4().hex
    echo(token)
    assert not progress.ready(time.time())
    assert driver.open_operations(progress.owner, progress.arm, token, time.monotonic() + 10)
    layout.receive_outcomes("execution", driver.operation_snapshot(time.time()))
    layout.receive_outcomes(
        "transfer",
        transfer.snapshot(
            time.time(), owner=progress.owner, arm=progress.arm, run_token=token, active=[], accepting=True
        ),
    )
    for n, ch in enumerate("МИР", 1):
        output = _feed(layout, _disc(ch, n))
        assert rio.plugin._observe_owner(output["robot_job"])
        if fault == "servo_off":
            servo = []
            client.servo = servo.append
            assert driver.call("servo", {"on": False})["status"] == "ok"
            assert servo == [False]
        rio.process(output)
        payload = rio.plugin._deque.popleft()
        rio.plugin._forward_job(payload, rio.stop, rio.pause, rio.plugin._pause_epoch)
        if fault:
            assert len(messages) == 1
            layout.receive_outcomes("transfer", rio.plugin._transfer.snapshot(time.time()))
            key = payload["job_id"]
            if fault == "servo_off":
                assert state.last()["cells"] == "..." and not client.cvt
                assert state.last()["last_job_outcome"].startswith(f"{key} refused: ")
            elif fault == "lost_after_done":
                assert state.last()["cells"] == "#.." and len(client.cvt) == 1
                assert state.last()["last_job_outcome"] == f"{key} done"
            else:
                assert state.last()["last_job_outcome"] == f"{key} unknown: transfer.timeout"
                assert state.last()["cells"] == "!.." and layout.readiness(layout._ctx)
                driver.tick(None)
                layout.receive_outcomes("execution", driver.operation_snapshot(time.time()))
                assert state.last()["cells"] == "!.." and len(client.cvt) == 1
            return
        assert rio.reg.jobs_forwarded == n
    assert len(messages) == 3 and all(m["origin"] == "line" for m in messages)
    layout.receive_outcomes("execution", driver.operation_snapshot(time.time()))
    assert not state.last()["done"] and state.last()["slots_filled"] == 0 and not client.cvt
    for i in range(1, 4):
        driver.tick(None)
        layout.receive_outcomes("execution", driver.operation_snapshot(time.time()))
        assert len(client.cvt) == state.last()["slots_filled"] == i
        assert state.last()["done"] == (i == 3)
    assert state.last()["assembled"] == "МИР"
