"""Purpose: Проверить действие при пуске при переходах хаба. Слепая приёмка 2.15d."""

from __future__ import annotations

__all__ = []

import threading
import pytest
from multiprocess_framework.modules.process_module.plugins import PluginState
from Plugins.hub.device_hub.tests import test_resume_run_start as setup
from Plugins.hub.device_hub.tests.test_readiness_pause_v2 import bounded
from Plugins.hub.device_hub.tests.test_resume_run_start import _v2, make_hub  # noqa: F401
from Services.robot_comm.core.protocol_v2 import REG

_DEV = "robot_main"


def _enable():
    return {"op": "servo", "args": {"on": True}}


def _entry(**params):
    entry = _v2(_DEV)
    entry["params"].update({"on_run_start": _enable(), **params})
    return entry


def _warnings(caplog):
    return [(r.levelname, r.getMessage()) for r in caplog.records if "on_run_start" in r.getMessage()]


def _on_writes(hub):
    return [ack for name, args, ack in hub.links[_DEV].commands if name == "SERVO" and args[0] == 1]


def _reason(hub, code, severity):
    reasons = hub.plugin.readiness(hub.ctx)
    assert len(reasons) == 1, reasons
    row = reasons[0]
    assert (row["code"], row["subject"], row["severity"]) == (code, _DEV, severity)
    if code == "link.down":
        assert row["reason"] == f"{_DEV} не подключено"
    else:
        assert row["reason"] == f"{_DEV}: серво выключено — нажмите «Серво ВКЛ»"


@pytest.mark.parametrize("locked", [False, True])
def test_paused_no_servo_reason(make_hub, locked):  # noqa: F811
    hub = make_hub(_entry())
    if locked:
        hub.links[_DEV].core.regs[REG["TLM_SERVO"]] = 1
    hub.tick(_DEV)
    assert hub.drivers[_DEV].servo_state() == ("locked" if locked else "off")
    assert _on_writes(hub) == []
    assert hub.plugin.state == PluginState.PAUSED
    assert hub.plugin.readiness(hub.ctx) == []


@pytest.mark.parametrize("setting, severity", [({}, "failure"), ({"servo_off_running": "warning"}, "out_of_spec")])
def test_resume_once_then_operator_off_reports_running_policy(make_hub, setting, severity):  # noqa: F811
    hub = make_hub(_entry(**setting))
    assert _on_writes(hub) == []
    bounded(lambda: hub.plugin._do_resume(hub.ctx))
    assert hub.plugin.state == PluginState.RUNNING
    assert _on_writes(hub) == [True]
    assert hub.plugin.readiness(hub.ctx) == []
    assert hub.resume_warnings() == []
    bounded(lambda: hub.plugin._do_resume(hub.ctx))
    assert _on_writes(hub) == [True]
    assert hub.cmd("robot_servo", _DEV, on=False)["status"] == "ok"
    _reason(hub, "servo.off", severity)


@pytest.mark.parametrize("cause", ["busy", "disconnected"])
def test_resume_refused_warning_not_raise(make_hub, cause):  # noqa: F811
    hub = make_hub(_entry(servo_off_running="warning"))
    if cause == "busy":
        assert hub.cmd("robot_park", _DEV)["status"] == "ok"  # парковка принята, пока без такта
    else:
        hub.links[_DEV].disconnect()
        hub.plugin._set_conn(_DEV, "disconnected")
    hub.ctx.log_warning.reset_mock()
    bounded(lambda: hub.plugin._do_resume(hub.ctx))
    assert hub.plugin.state == PluginState.RUNNING
    assert _on_writes(hub) == []
    assert len(hub.resume_warnings()) == 1 and _DEV in hub.resume_warnings()[0], hub.resume_warnings()
    if cause == "busy":
        _reason(hub, "servo.off", "out_of_spec")
    else:
        _reason(hub, "link.down", "failure")


@pytest.mark.parametrize("bad", [{"op": "self_destruct"}, {"op": "servo", "args": {"on": "yes"}}])
def test_bad_action_never_unblocks_paused_start(make_hub, caplog, bad):  # noqa: F811
    hub = make_hub(_entry(on_run_start=bad))
    _reason(hub, "servo.off", "failure")
    assert _warnings(caplog) == [
        ("WARNING", "прибор 'robot_main': params.on_run_start негоден — действия при пуске нет")
    ]


def test_false_action_does_not_unblock_start(make_hub):  # noqa: F811
    hub = make_hub(_entry(on_run_start={"op": "servo", "args": {"on": False}}))
    assert hub.drivers[_DEV].run_start_action == ("servo", {"on": False})
    _reason(hub, "servo.off", "failure")


def test_born_running_no_servo_write(make_hub, monkeypatch):  # noqa: F811
    make = setup.make_ctx
    event = threading.Event()
    event.set()

    def started(*args, **kwargs):
        ctx = make(*args, **kwargs)
        ctx.services._run_event = event
        ctx.run_event = event
        return ctx

    monkeypatch.setattr(setup, "make_ctx", started)
    hub = make_hub(_entry())
    hub.plugin.state = PluginState.RUNNING
    hub.tick(_DEV, 3)
    assert _on_writes(hub) == []
    _reason(hub, "servo.off", "failure")


def test_release_paused_on_watcher_failure_is_not_start(make_hub):  # noqa: F811
    from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
    from multiprocess_framework.modules.process_module.plugins import PluginContext

    hub = make_hub(_entry())
    services = hub.ctx.services
    services._run_event = threading.Event()
    real_ctx = PluginContext(services)
    assert real_ctx.run_requested is False
    orch = PluginOrchestrator(services)
    orch._plugins.append(hub.plugin)
    orch._contexts.append(real_ctx)
    orch.release_paused()
    assert hub.plugin.state == PluginState.RUNNING
    assert _on_writes(hub) == []
    services._run_event.set()
    assert real_ctx.run_requested is True
