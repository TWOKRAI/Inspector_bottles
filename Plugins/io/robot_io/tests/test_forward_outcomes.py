"""Purpose: RIO1b and P5a on the real hub client. No device or backend."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from multiprocess_framework.modules.router_module import RouterManager
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _Rig

__all__ = []
_KEY = {"job_id": "ab12" * 8 + "-1", "run_token": "t3", "char": "М", "slot": 0}
_POSE = dict(pick_x_mm=300, pick_y_mm=0, place_x_mm=320, place_y_mm=2)
_BUSY = {"success": False, "result": {"error": "executor_busy"}}
_OK = {
    "success": True,
    "result": {"status": "ok", "stage": "queued", "job_id": _KEY["job_id"], "position": 1, "queue_len": 1},
}


@pytest.mark.parametrize("op", ["place", "return"])
def test_keys_survive_payload_construction(op):
    plugin = _Rig().plugin
    if op == "place":
        data = plugin._build_job_data(dict(_POSE, **_KEY))
    else:
        data = plugin._build_return_data(dict(x_mm=300, y_mm=0, **_KEY))
    assert data is not None
    assert {k: data.get(k) for k in _KEY} == _KEY


@pytest.mark.parametrize(
    "bad",
    [{"pick_x_mm": True}, {"pick_x_mm": "300"}, {"pick_x_mm": float("nan")}, {"place_y_mm": None}, {"e_capture": 1.5}],
)
def test_bad_pose_never_reaches_queue(bad, monkeypatch):
    rig = _Rig()
    queued = []
    monkeypatch.setattr(rig.plugin, "_enqueue", queued.append)
    pose = dict(_POSE, **_KEY)
    pose.update(bad)
    if pose["place_y_mm"] is None:
        del pose["place_y_mm"]
    rig.process({"robot_job": pose})
    assert not queued
    assert rig.reg.jobs_dropped == 1 and _KEY["job_id"] in rig.reg.last_dropped_job
    assert rig.services.contexts() == ["robot_io.forward.invalid"]


@pytest.mark.parametrize("bad", [{"device_id": "other"}, {"track_id": True}, {"extra": 1}])
def test_line_fields_not_silently_discarded(bad):
    plugin = _Rig().plugin
    assert plugin._build_job_data(dict(_POSE, **_KEY, **bad)) is None
    assert plugin._build_return_data(dict(x_mm=1, y_mm=2, **_KEY, **bad)) is None
    assert plugin._build_return_data(dict(x_mm=1, y_mm=2, **_KEY, place_x_mm=300)) is None


def _arm(rig):
    owner = dict(owner="ab12" * 8, enabled=False, arm="", run_token="", rev=0)

    def level(path, default=None):
        if path != "processes.layout.state.word_layout.owner":
            return default
        owner["rev"] += 1
        return [
            dict(owner, _fresh=dict(seq=owner["rev"], incarnation=owner["owner"], tick_sec=0.2, src_ts=time.time()))
        ]

    rig.services.state_proxy.get = level
    rig.plugin.pause(rig.ctx)
    rig.plugin._observe_owner()
    rig.plugin.resume(rig.ctx)
    owner.update(enabled=True, arm="a3", run_token="t3")
    return owner


def _forward(first, *, interrupt=False, keyed=True, reset=None):
    rig = _Rig(limit=1)
    sent = []
    owner = _arm(rig)

    def request(msg, timeout):
        sent.append(msg)
        if len(sent) == 1 and reset:
            owner.update(reset)
        if len(sent) == 1 and interrupt:
            rig.plugin.pause(rig.ctx)
            rig.plugin.resume(rig.ctx)
        return first if len(sent) == 1 else _OK

    ctx = SimpleNamespace(process_name="layout", router_manager=SimpleNamespace(request=request))
    rig.plugin._client = rig.plugin._make_client(ctx)
    job = dict(device_id="robot_main", x_mm=300, y_mm=0, place_x=320, place_y=2)
    if keyed:
        job.update(_KEY)
    rig.plugin._forward_job(job, rig.stop, rig.pause, rig.plugin._pause_epoch)
    return sent, rig.reg


@pytest.mark.parametrize(
    ("reply", "count"),
    [(_BUSY, 2), ({"success": False, "error": "executor_busy"}, 1), ({"success": False, "error": "timeout"}, 1)],
)
def test_busy_retries_same_key_timeout_never_retries(reply, count):
    sent, _ = _forward(reply)
    assert len(sent) == count
    assert all(m["data"]["job_id"] == _KEY["job_id"] and m["data"]["run_token"] == "t3" for m in sent)
    if count == 2:
        assert sent[0] is not sent[1]


def test_retry_does_not_reuse_transport_fields(monkeypatch):
    rig = _Rig(limit=1)
    _arm(rig)
    router = RouterManager(manager_name="layout")
    router.initialize()
    incoming = []

    def send(msg):
        cid = msg["request_id"]
        incoming.append((cid, msg["data"]["correlation_id"]))
        router._resolve_pending(cid, _BUSY if len(incoming) == 1 else _OK)
        return {"status": "ok"}

    try:
        router.receive(timeout=0)
        monkeypatch.setattr(router, "send", send)
        ctx = SimpleNamespace(process_name="layout", router_manager=router)
        rig.plugin._client = rig.plugin._make_client(ctx)
        job = dict(device_id="robot_main", x_mm=300, y_mm=0, place_x=320, place_y=2, **_KEY)
        rig.plugin._forward_job(job, rig.stop, rig.pause, rig.plugin._pause_epoch)
        assert len(incoming) == 2 and rig.reg.jobs_forwarded == 1
        assert all(cid == nested for cid, nested in incoming)
        assert incoming[0][0] != incoming[1][0], incoming
    finally:
        router.shutdown()


def test_retry_must_observe_intervening_pause_even_after_resume():
    sent, reg = _forward(_BUSY, interrupt=True)
    assert len(sent) == 1 and reg.jobs_forwarded == 0 and reg.jobs_dropped == 1


def test_line_origin_survives_loss_of_all_fields():
    sent, _ = _forward(_OK)
    assert len(sent) == 1 and sent[0].get("origin") == "line"
    stripped, reg = _forward(_OK, keyed=False)
    assert reg.jobs_forwarded == 0
    assert all(m.get("origin") == "line" for m in stripped)


@pytest.mark.parametrize(
    "reply",
    [
        {"success": True},
        {"success": True, "result": {"status": "ok"}},
        {"success": True, "result": {"stage": "queued", "job_id": "other"}},
    ],
)
def test_unknown_is_not_forwarded(reply):
    sent, reg = _forward(reply)
    assert len(sent) == 1
    assert reg.jobs_forwarded == 0


@pytest.mark.parametrize(
    "reset",
    [
        {"arm": "a4", "run_token": "t4"},
        {"enabled": False, "arm": "", "run_token": ""},
        {"owner": "ef34" * 8, "enabled": False, "arm": "", "run_token": ""},
    ],
)
def test_busy_after_unobserved_pause_cannot_repeat_old_work(reset):
    sent, _ = _forward(_BUSY, reset=reset)
    assert len(sent) == 1, "new owner level arrived without a local pause hook"


def test_restart_cannot_forward_retained_item_before_new_handshake():
    from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _Hub, _wait

    # Fresh RIO, no observed pause/START or new owner. Old data survived in the input.
    rig = _Rig(hub=_Hub(default=_OK["result"]))
    rig.process({"robot_job": dict(_POSE, **_KEY)})
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_dropped + rig.reg.jobs_forwarded == 1)
        assert not rig.hub.calls, rig.hub.calls
    finally:
        rig.finish()


@pytest.mark.parametrize(
    "answer,stage,reason",
    [
        ({"success": False, "result": {"error": "system_stopping"}}, "refused", "system_stopping"),
        ({"success": False, "result": {"error": "key_missing"}}, "refused", "key_missing"),
        ({"success": False, "result": {"error": "preempted"}}, "cancelled", "preempted"),
        ({"success": False, "error": "timeout"}, "unknown", "transfer.timeout"),
        ({"success": False, "error": "executor_busy"}, "unknown", "transfer.no_confirmation"),
        ({"success": True, "result": {"error": "executor_busy"}}, "unknown", "transfer.no_confirmation"),
        (
            {"success": False, "result": {"error": "executor_busy", "stage": "unknown"}},
            "unknown",
            "transfer.no_confirmation",
        ),
        (TimeoutError("no response"), "unknown", "transfer.exception"),
    ],
)
def test_one_incident_per_lost_attempt_with_identity(answer, stage, reason):
    rig = _Rig(limit=1)
    _arm(rig)
    calls = []

    def request(msg, timeout):
        calls.append(msg)
        if isinstance(answer, Exception):
            raise answer
        return answer

    rig.ctx.router_manager = SimpleNamespace(request=request)
    plugin = rig.plugin
    plugin._client = plugin._make_client(rig.ctx)
    rig.process({"robot_job": dict(_POSE, **_KEY)})
    plugin._forward_job(plugin._deque.popleft(), rig.stop, rig.pause, plugin._pause_epoch)
    assert len(calls) == 1
    (event,) = plugin._transfer.snapshot(time.time())[0]["events"]
    assert (event["job_id"], event["stage"], event["reason_code"]) == (_KEY["job_id"], stage, reason)
    (incident,) = rig.services.payloads
    assert (incident["job_id"], incident["stage"], incident["reason_code"]) == (_KEY["job_id"], stage, reason)


def test_malformed_duplicate_cannot_finish_original_transfer():
    rig = _Rig(maxlen=1)
    _arm(rig)
    job = dict(_POSE, **_KEY)
    rig.process({"robot_job": job}, {"robot_job": dict(job, pick_x_mm=True)}, {"robot_job": job})
    snapshot = rig.plugin._transfer.snapshot(time.time())[0]
    assert len(rig.plugin._deque) == len(snapshot["active"]) == 1
    assert not snapshot["events"]


@pytest.mark.parametrize("repeat", ["invalid", "paused", "same", "after_wrap"])
def test_only_first_frame_owns_transfer_after_queued(repeat):
    rig = _Rig()
    _arm(rig)
    plugin = rig.plugin
    job = dict(_POSE, **_KEY)
    assert plugin._observe_owner(job)
    rig.process({"robot_job": job})
    transfer = plugin._transfer
    transfer.finish(plugin._deque.popleft(), "queued")
    if repeat == "invalid":
        job["place_y_mm"] = "bad"
    if repeat == "paused":
        plugin.pause(rig.ctx)
    if repeat == "after_wrap":
        for n in range(2, 70):
            newer = dict(job, job_id=f"{plugin._gate.owner}-{n}")
            assert transfer.begin(newer)
            transfer.finish(newer, "queued")
    before = transfer.snapshot(time.time())[0]["events"]
    rig.process({"robot_job": job})
    assert not plugin._deque
    assert transfer.snapshot(time.time())[0]["events"] == before
