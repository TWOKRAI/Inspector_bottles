"""Purpose: Loss of layout and devices with PM state retained. Only simulator doubles are used."""

from __future__ import annotations

import multiprocessing
import threading
import time
from contextlib import contextmanager

import pytest

from multiprocess_framework.modules.state_store_module.core.freshness import stamp
from multiprocess_framework.modules.state_store_module.proxy.state_proxy import StateProxy
from multiprocess_framework.modules.state_store_module.tests.test_integration_u1_delivery import _RealQueueRegistry
from multiprocess_framework.modules.state_store_module.tests.test_resync_starvation_acceptance import (
    _start_receive_loop,
    _wait_until,
)
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import _Hub, _Rig, _wait
from Plugins.processing.word_layout.tests.test_job_outcome_slice import (
    _LOCAL,
    _REMOTE,
    _read,
    _router,
    route,  # noqa: F401
)

__all__ = []
_OWNER = "processes.layout.state.word_layout.owner"
_TOKEN = dict(arm="a3", owner="ab12" * 8, run_token="t3")
_ITEM = dict(
    job_id=_TOKEN["owner"] + "-1",
    run_token="t3",
    char="М",
    slot=0,
    pick_x_mm=300,
    pick_y_mm=-250,
    place_x_mm=450,
    place_y_mm=-300,
)


def _previous_side(name, system, release):
    registry = _RealQueueRegistry()
    registry._queues["ProcessManager", "system"] = system
    router = _router(name, registry)
    proxy = StateProxy(name, router)
    try:
        # A previous publisher disappeared without sending enabled=False.
        previous = dict(_TOKEN, rev=1, _fresh=stamp(1, time.time() - 30, name, 0.2))
        if name == "layout":
            proxy.set(_OWNER, [dict(previous, enabled=True)])
        proxy.set(
            _LOCAL if name == "layout" else _REMOTE,
            [dict(previous, epoch=name, accepting=True, first=1, last=0, events=[], active=[])],
        )
        assert release.wait(25)
    finally:
        router.shutdown()


def _replacement(name, system, replies, channel, run_event):
    registry = _RealQueueRegistry()
    registry._queues["ProcessManager", "system"] = system
    registry._queues[name, "system"] = replies
    router = _router(name, registry)
    proxy = StateProxy(name, router)
    stop = threading.Event()
    pump = _start_receive_loop(router, stop)
    try:
        assert run_event.is_set()
        for path in (_LOCAL, _REMOTE, _OWNER):
            prior = proxy.get(path)[0]
            assert prior["run_token"] == "t3" and time.time() - prior["_fresh"]["src_ts"] > 2
        if name == "layout":
            rig = _Rig(hub=_Hub(default={"status": "ok", "stage": "queued", "job_id": _ITEM["job_id"]}))
            rig.services.state_proxy = proxy
            rig.process({"robot_job": dict(_ITEM)})
            rig.start()
            try:
                assert _wait(lambda: rig.reg.jobs_dropped + rig.reg.jobs_forwarded == 1)
                channel.send([args for _, _, args in rig.hub.calls])
            finally:
                rig.finish()
        else:
            from Services.device_hub.tests.test_robot_driver_v2 import _Rec, _fake_driver, driver_scope

            with contextmanager(driver_scope.__wrapped__)():
                driver, client, _ = _fake_driver(_Rec())
                assert channel.poll(15)
                for data in channel.recv():
                    driver.call("enqueue_job", {k: v for k, v in data.items() if k != "device_id"})
                driver.tick(None)
                channel.send(len(client.cvt))
    finally:
        channel.close()
        stop.set()
        pump.join(2)
        router.shutdown()
        assert not pump.is_alive()


def _join(children):
    for p in children:
        p.join(5)
        if p.is_alive():
            p.terminate()
            p.join(3)
    codes = [p.exitcode for p in children]
    for p in children:
        p.close()
    assert codes == [0, 0]


@pytest.mark.parametrize("route", ["monitor"], indirect=True)
def test_restart_both_with_retained_state(route):  # noqa: F811
    proxy, _, system = route
    ctx = multiprocessing.get_context("spawn")
    run_event = ctx.Event()
    run_event.set()
    names = ("layout", "devices")
    release = ctx.Event()
    old = [ctx.Process(target=_previous_side, args=(name, system, release)) for name in names]
    for child in old:
        child.start()
    try:
        assert _wait_until(
            lambda: all((_read(proxy, path) or {}).get("value") for path in (_LOCAL, _REMOTE, _OWNER)), 15
        )
    finally:
        release.set()
        _join(old)
    # The monitor remains in the parent. Give each new process its own reply queue.
    registry = proxy._router.queue_registry
    replies = [ctx.Queue(), ctx.Queue()]
    new = []
    pipes = []
    try:
        for index, name in enumerate(names):
            registry._queues[name, "system"] = replies[index]
            parent, child = ctx.Pipe()
            pipes.append(parent)
            p = ctx.Process(target=_replacement, args=(name, system, replies[index], child, run_event))
            p.start()
            child.close()
            new.append(p)
        layout, devices = pipes
        assert layout.poll(20)
        payloads = layout.recv()
        devices.send(payloads)
        assert devices.poll(20)
        writes = devices.recv()
    finally:
        for pipe in pipes:
            pipe.close()
        try:
            _join(new)
        finally:
            for reply in replies:
                reply.close()
                reply.join_thread()
    assert (len(payloads), writes) == (0, 0), "retained work after restart"
