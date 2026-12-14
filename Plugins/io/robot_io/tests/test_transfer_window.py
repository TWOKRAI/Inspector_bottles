"""Purpose: Допуск к передаче требует двух свежих источников даже при занятом клиенте хаба."""

from __future__ import annotations

__all__ = []

import threading
import time
from types import SimpleNamespace

import pytest

from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow
from multiprocess_framework.modules.state_store_module.core.freshness import stamp
from Plugins.io.robot_io.tests.test_forward_outcomes import _KEY, _POSE
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _Rig, _wait
from Plugins.io.robot_io.transfer import TransferWindow
from Services.device_hub.operation_gate import OperationGate

_OWNER = _KEY["job_id"].split("-")[0]
_TOKEN = _KEY["run_token"]


def _level(rev, now, arm="", token=""):
    return [
        dict(owner=_OWNER, rev=rev, arm=arm, run_token=token, enabled=bool(token), _fresh=stamp(rev, now, _OWNER, 0.2))
    ]


def _snapshot(writer, now, arm="", accepting=False):
    return writer.snapshot(now, owner=_OWNER, arm=arm, run_token=_TOKEN if arm else "", accepting=accepting, active=[])


@pytest.mark.parametrize("loss", ["gap", "same_rev", "revoke", "expired", "replacement"])
def test_delivery_loses_authority_until_pause(loss):
    t = TransferWindow("robot_main", OperationGate())
    writer = EventWindow(limit=1)
    t.observe(_level(1, 1.0), _snapshot(writer, 1.0), 1.0, True)
    t.observe(_level(2, 1.1, "a"), _snapshot(writer, 1.1, "a"), 1.1, False)
    assert t.snapshot(1.1)[0]["run_token"] == _TOKEN
    t.observe(_level(3, 1.2, "a", _TOKEN), _snapshot(writer, 1.2, "a"), 1.2, False)
    assert not t.valid(1.2)
    last = _snapshot(writer, 1.3, "a", True)
    t.observe(_level(4, 1.3, "a", _TOKEN), last, 1.3, False)
    assert t.valid(1.3)
    if loss == "gap":
        writer.append({"job_id": "first"})
        writer.append({"job_id": "second"})
    if loss == "replacement":
        writer = EventWindow()
    snapshot = _snapshot(writer, 1.4, "a", loss != "revoke")
    if loss == "same_rev":
        snapshot[0]["rev"] = snapshot[0]["_fresh"]["seq"] = last[0]["rev"]
    if loss == "expired":
        snapshot[0]["_fresh"]["src_ts"] = 0.9
    t.observe(_level(5, 1.4, "a", _TOKEN), snapshot, 1.4, False)
    assert not t.valid(1.4)
    t.observe(_level(6, 1.5, "a", _TOKEN), _snapshot(writer, 1.5, "a", True), 1.5, False)
    assert not t.valid(1.5)


@pytest.mark.parametrize("lost", ["owner", "execution"])
@pytest.mark.parametrize("reply", ["fresh", "late", "missing", "revoked"])
def test_retry_missing_admission_read_in_current_tick(monkeypatch, lost, reply):
    """До конца допуска 115 мс. Только свежий ответ до истечения сохраняет приём."""
    rig = _Rig(maxlen=1)
    plugin = rig.plugin
    plugin._owner_path = "owner"
    plugin._route = {"subject": "robot_main", "execution": "execution", "transfer": "transfer"}
    writer = EventWindow()
    transfer = plugin._transfer
    transfer.observe(_level(1, 0.9), _snapshot(writer, 0.9), 0.9, True)
    transfer.observe(_level(2, 1.0, "a", _TOKEN), _snapshot(writer, 1.0, "a", True), 1.0, False)
    assert transfer.valid(1.285)
    now = 1.285
    clock = SimpleNamespace(monotonic=lambda: now, time=lambda: now)
    monkeypatch.setattr("Plugins.io.robot_io.plugin.time", clock)
    calls, published = [], []

    def read(path, default=None, *, refresh, timeout):
        nonlocal now
        assert refresh and 0 < timeout <= 0.06
        calls.append(path)
        if path == lost and calls.count(path) == 1:
            now += timeout
            return None
        if path == lost and not published:
            assert now + timeout <= 1.405 + 1e-6
            if reply == "missing":
                return None
            if reply == "late":
                now = 1.401
            if reply == "revoked":
                if path == "owner":
                    return _level(3, 1.26, "a")
                return _snapshot(writer, 1.26, "a", False)
        now += 0.005
        if path == "owner":
            return _level(4, 1.39, "a", _TOKEN) if published else _level(3, 1.26, "a", _TOKEN)
        return _snapshot(writer, 1.39 if published else 1.26, "a", True)

    def write(path, value):
        published.append(value[0])
        if len(published) == 2:
            rig.stop.set()

    def wait(delay):
        nonlocal now
        now += delay

    monkeypatch.setattr(plugin._transfer_wake, "wait", wait)
    rig.services.state_proxy.get = read
    rig.services.state_proxy.set = write
    plugin._transfer_loop(rig.stop, rig.pause)
    assert [header["accepting"] for header in published] == [
        reply in ("fresh", "missing"),
        reply == "fresh",
        False,
    ]
    assert not any(header["active"] or header["events"] for header in published)
    assert calls.count(lost) == 3 and len(calls) == 5


def test_transfer_failure_closes_before_health_even_when_last_write_fails():
    rig = _Rig(maxlen=1)
    plugin = rig.plugin
    plugin._route = {"subject": "robot_main", "execution": "execution", "transfer": "transfer"}
    plugin._gate.owner = _OWNER
    incidents = []

    def report(exc, **fields):
        assert plugin._gate.blocked
        incidents.append((str(exc), fields["context"]))

    def fail_read(*args, **kwargs):
        raise RuntimeError("read")

    def fail_write(*args):
        raise RuntimeError("write")

    rig.services.state_proxy.get = fail_read
    rig.services.state_proxy.set = fail_write
    rig.ctx.health.report_error = report
    plugin._transfer_loop(rig.stop, rig.pause)
    assert incidents == [("read", "robot_io.transfer")]


def test_publisher_survives_slow_reply_and_reports_eviction_and_lost_owner():
    rig = _Rig(maxlen=1)
    plugin = rig.plugin
    plugin._route = {"subject": "robot_main", "execution": "execution", "transfer": "transfer"}
    writer = EventWindow()
    levels, published = [], []
    arm = ""
    frozen = threading.Event()
    entered, release = threading.Event(), threading.Event()

    def read(path, default=None, *, refresh, timeout):
        assert refresh and 0 < timeout <= 0.1
        if path == plugin._owner_path:
            if not frozen.is_set():
                levels.append(_level(len(levels) + 1, time.time(), arm, _TOKEN if arm else ""))
            return levels[-1]
        assert path == "execution"
        return _snapshot(writer, time.time(), arm, bool(arm))

    def request(command, args, timeout):
        calls.append(args["job_id"])
        entered.set()
        assert release.wait(3)
        return {"status": "ok", "stage": "queued", "job_id": args["job_id"]}

    def enqueue(number):
        rig.process({"robot_job": dict(_POSE, **dict(_KEY, job_id=f"{_OWNER}-{number}"))})

    calls = []
    rig.hub.request = request
    rig.services.state_proxy.get = read
    rig.services.state_proxy.set = lambda path, snapshot: published.append(snapshot[0])
    plugin.pause(rig.ctx)
    publisher = threading.Thread(target=plugin._transfer_loop, args=(rig.stop, rig.pause))
    publisher.start()
    rig.start()
    try:
        assert _wait(lambda: bool(published))
        plugin.resume(rig.ctx)
        arm = "a"
        assert _wait(lambda: published[-1]["accepting"])
        enqueue(1)
        assert entered.wait(1)
        enqueue(2)
        enqueue(3)
        start = time.time()
        assert _wait(lambda: published[-1]["_fresh"]["src_ts"] > start + 0.55)
        assert published[-1]["accepting"]
        assert len(published[-1]["active"]) == 2
        release.set()
        assert _wait(lambda: len(published[-1]["events"]) == 3)
        frozen.set()
        assert _wait(lambda: not published[-1]["accepting"])
        frozen.clear()
        enqueue(4)
        assert _wait(lambda: len(published[-1]["events"]) == 4)
        assert calls == [f"{_OWNER}-1", f"{_OWNER}-3"]
        assert [(e["job_id"].split("-")[-1], e["stage"], e["reason_code"]) for e in published[-1]["events"]] == [
            ("2", "dropped", "transfer.evicted"),
            ("1", "queued", ""),
            ("3", "queued", ""),
            ("4", "dropped", "transfer.stale"),
        ]
    finally:
        release.set()
        rig.finish()
        publisher.join(2)
        assert not publisher.is_alive()
    assert not published[-1]["accepting"] and published[-1]["active"] == []


@pytest.mark.parametrize("old", ["owner", "execution"])
@pytest.mark.parametrize("age,accepted", [(0.399, True), (0.4, True), (0.400001, False), (0.4637, False)])
def test_send_checks_both_deadlines_between_polls(monkeypatch, old, age, accepted):
    rig = _Rig(maxlen=1)
    plugin = rig.plugin
    plugin._route = {"subject": "robot_main", "execution": "execution", "transfer": "transfer"}
    writer = EventWindow()
    t = plugin._transfer
    t.observe(_level(1, 0.9), _snapshot(writer, 0.9), 0.9, True)
    owner_ts, echo_ts = (1.0, 1.1) if old == "owner" else (1.1, 1.0)
    t.observe(_level(2, owner_ts, "a", _TOKEN), _snapshot(writer, echo_ts, "a", True), 1.1, False)
    now = 1.0 + age
    monkeypatch.setattr("Plugins.io.robot_io.plugin.time", SimpleNamespace(time=lambda: now))
    job = dict(_KEY, device_id="robot_main")
    assert plugin._observe_owner(job) is accepted
    assert t.snapshot(now)[0]["accepting"] is accepted
    # Первый успешный опрос после разрыва не имеет права открыть прежнее разрешение.
    t.observe(_level(3, now, "a", _TOKEN), _snapshot(writer, now, "a", True), now, False)
    assert plugin._observe_owner(job) is accepted


@pytest.mark.parametrize("lost", ["owner", "execution"])
def test_partial_reply_revocation_closes_before_retry(lost):
    rig = _Rig(maxlen=1)
    plugin = rig.plugin
    plugin._owner_path = "owner"
    plugin._route = {"subject": "robot_main", "execution": "execution", "transfer": "transfer"}
    writer = EventWindow()
    now = time.time()
    t = plugin._transfer
    t.observe(_level(1, now - 0.2), _snapshot(writer, now - 0.2), now - 0.2, True)
    t.observe(_level(2, now - 0.1, "a", _TOKEN), _snapshot(writer, now - 0.1, "a", True), now, False)
    assert t.valid(now)
    calls = []

    def read(path, *args, **kwargs):
        calls.append(path)
        if path == lost:
            return None
        return _level(3, now, "a") if path == "owner" else _snapshot(writer, now, "a", False)

    level, execution = plugin._read_transfer_levels(
        SimpleNamespace(get=read), time.monotonic() + 0.12, plugin._pause_epoch
    )
    t.observe(level, execution, time.time(), False)
    assert not t.valid(time.time())
    assert calls == ["owner", "execution"]
    t.observe(_level(4, now, "a", _TOKEN), _snapshot(writer, now, "a", True), time.time(), False)
    assert t.gate.blocked


@pytest.mark.parametrize("lost", ["owner", "execution"])
def test_reserve_time_for_one_missing_reply_before_next_poll(monkeypatch, lost):
    """На стенде опрос начался на 310,5 мс. Потеря и два чтения заняли ещё 93 мс."""
    rig = _Rig(maxlen=1)
    plugin = rig.plugin
    plugin._owner_path = "owner"
    plugin._route = {"subject": "robot_main", "execution": "execution", "transfer": "transfer"}
    writer = EventWindow()
    t = plugin._transfer
    t.observe(_level(1, 0.9), _snapshot(writer, 0.9), 0.9, True)
    t.observe(_level(2, 1.0, "a", _TOKEN), _snapshot(writer, 1.0, "a", True), 1.0, False)
    now = 1.1905
    times, published = [], []
    monkeypatch.setattr("Plugins.io.robot_io.plugin.time", SimpleNamespace(time=lambda: now, monotonic=lambda: now))

    def read(path, default=None, *, refresh, timeout):
        nonlocal now
        times.append(now)
        if not published:
            now += 0.005
            ts = 1.0 if path == lost else 1.16
        elif path == lost and len(times) <= 4:
            now += timeout
            return None
        else:
            now += 0.019 if path == lost else 0.014
            ts = 1.21
        if path == "owner":
            return _level(2 if ts == 1.0 else 3 if ts == 1.16 else 4, ts, "a", _TOKEN)
        return _snapshot(writer, ts, "a", True)

    def publish(path, value):
        published.append(value[0]["accepting"])
        if len(published) == 2:
            rig.stop.set()

    def wait(delay):
        nonlocal now
        now += delay

    rig.services.state_proxy.get = read
    rig.services.state_proxy.set = publish
    monkeypatch.setattr(plugin._transfer_wake, "wait", wait)
    plugin._transfer_loop(rig.stop, rig.pause)
    assert published == [True, True, False], times
    assert len(times) == 5 and 1.21 <= times[2] <= 1.25
