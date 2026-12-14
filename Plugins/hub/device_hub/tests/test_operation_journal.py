"""Purpose: Реальный журнал в памяти и инструмент backend_ctl с локальным каналом команд."""

__all__ = []

import threading
import time

import pytest
from multiprocess_framework.modules.error_module.tests.test_incident_context import (
    _context_of,
    errors_with_tap,  # noqa: F401
)
from multiprocess_framework.modules.logger_module.tests.test_std_facade_kwargs import _manager

from backend_ctl.tests.test_journal_tools import _call, _fake
from multiprocess_framework.modules.process_module.commands.builtin_commands import BuiltinCommands
from multiprocess_framework.modules.process_module.health.state import HealthReporter, HealthState
from multiprocess_framework.modules.process_module.managers.observability_wiring import (
    unwire_document_sink,
    wire_document_sink,
)
from multiprocess_framework.modules.process_module.tests.test_command_observer_seam import _install_sink, _Svc
from Plugins.hub.device_hub.tests.test_stop_not_blocked import _Reply, make_rig  # noqa: F401
from Services.device_hub.tests.test_robot_driver_v2 import driver_scope  # noqa: F401
from Services.device_hub.tests.test_v2_job_outcomes import _armed, _job, _OWNER
from Services.journal import make_journal_sink
from Services.journal.wiring import reset_current_journal


@pytest.fixture
def real_logger(tmp_path):
    # Штатная привязка LoggerManager снимается при shutdown. Подмена get_logger
    # во время закрытия хаба могла привязать фасад к уже закрытому менеджеру.
    manager = _manager(tmp_path)
    try:
        yield manager
    finally:
        manager.shutdown()


@pytest.fixture
def line(make_rig, monkeypatch):  # noqa: F811
    rig = make_rig()
    driver, client = _armed()
    rig.factory("robot", lambda *_: driver)
    rig.upsert("rv2", "robot", "delta_v2")
    assert rig.connect("rv2")
    if not driver.operation_snapshot(0)[0]["accepting"]:
        assert driver.open_operations(_OWNER, "a2", "t2", time.monotonic() + 10)
    sink = make_journal_sink(
        {
            "default_storage": "mem",
            "storages": {"mem": {"factory": "Services.journal.memory_storage:make", "config": {}}},
            "journals": {"device_command": {"delivery": "queued", "protected": True}},
        }
    )
    sink.bind_process("devices")
    rig.services.document_sink = sink
    logs = []
    rig.ctx.log_debug = rig.ctx.log_warning = lambda message, **kw: logs.append((message, kw))
    payload = dict(_job(1), device_id="rv2", run_token=driver.operations.token)

    def submit():
        response = _Reply()
        rig.cm.handle_command(
            dict(command="robot_enqueue_job", sender="layout", origin="line", data=dict(payload)), reply=response
        )
        return response

    def send(target, command, data):
        assert (target, command) == ("devices", "journal.read")
        result = BuiltinCommands(rig.services)._cmd_journal_read(data)
        return {"success": True, "result": result}

    ctl, _ = _fake(monkeypatch, ["devices"], send)

    def rows(key=payload["job_id"]):
        assert sink.flush(timeout=1)["pending"] == 0
        result = _call(
            ctl,
            "journal",
            dict(op="read", process="devices", journal="device_command", where={"job_id": key}),
        )
        assert not result.get("error"), result
        return sorted(result["records"], key=lambda row: row["seq"])

    try:
        yield rig, driver, client, sink, submit, rows, logs
    finally:
        sink.close(timeout=2)
        reset_current_journal()


@pytest.mark.parametrize("stage", ["done", "cancelled", "unknown"])
def test_terminal_once_after_queue_and_duplicate(line, stage):
    rig, driver, client, sink, submit, rows, logs = line
    for _ in range(2):
        submit().wait()
    assert [r["event"] for r in rows()] == ["admit"]
    if stage == "cancelled":
        driver.call("stop", dict(level="SOFT"))
    else:
        if stage == "unknown":

            def lost(_):
                raise OSError("no done")

            client.wait = lost
        driver.tick(None)
    rig.plugin._operation_audit.drain()
    rig.plugin._operation_audit.drain()
    admit, end = rows()
    assert admit["event"] == "admit" and end["event"] == "outcome"
    assert end["ref_seq"] == admit["seq"] and end["boot"] == admit["boot"]
    assert end["subject"] == "rv2" and end["job_id"] == _job(1)["job_id"] and end["outcome"] == stage
    assert end["op"] == "enqueue_job" and end["origin"] == "line" and end["author"] == "layout"
    assert end["data"]["stage"] == stage
    assert any(kw.get("job_id") == end["job_id"] and kw["stage"] == stage for _, kw in logs)
    assert rig.plugin._operation_audit.errors == 0


def test_journal_failure_does_not_change_success(line, monkeypatch):
    rig, driver, client, sink, submit, rows, logs = line

    def fail(*args, **kwargs):
        raise RuntimeError("sink")

    monkeypatch.setattr(sink, "record", fail)
    submit().wait()
    driver.tick(None)
    rig.plugin._operation_audit.drain()
    assert len(client.cvt) == 1 and driver.jobs_done == 1
    assert rig.plugin._operation_audit.errors == 2


def test_slow_admission_does_not_delay_stop(line, monkeypatch):
    rig, driver, client, sink, submit, rows, logs = line
    listening, release = threading.Event(), threading.Event()
    real = sink.record

    def slow(*args, **kwargs):
        listening.set()
        assert release.wait(3)
        return real(*args, **kwargs)

    monkeypatch.setattr(sink, "record", slow)
    request = submit()
    try:
        assert listening.wait(1)
        rig.cm.handle_command(dict(command="robot_stop", data=dict(device_id="rv2", level="HARD")))
        assert client.stopped.wait(0.5)
    finally:
        release.set()
    request.wait()
    driver.tick(None)
    assert not client.cvt


def test_cancel_is_searchable_in_logger_and_journal(real_logger, line, tmp_path):
    rig, driver, _, _, submit, rows, _ = line
    rig.ctx.log_warning = real_logger.warning
    submit().wait()
    driver.call("stop", dict(level="HARD"))
    rig.plugin._operation_audit.drain()
    real_logger.flush()
    admit, end = rows()
    assert end["outcome"] == "cancelled" and admit["job_id"] == end["job_id"]
    assert f"job={end['job_id']} cancelled" in (tmp_path / "a.log").read_text(encoding="utf-8")
    assert rig.plugin._operation_audit.errors == 0


def test_ticket_and_done_before_call_returns(line):
    from Plugins.hub.device_hub.tests.test_async_outcomes import _Sorter
    from Services.device_hub.registry.entry import DeviceEntry

    rig, _, _, _, _, rows, _ = line
    driver = _Sorter(DeviceEntry(id="sort_a", kind="sorter", name="A"))
    assert driver.open_operations("feed", "permission", "run", time.monotonic() + 10)
    payload = dict(ticket="sort-49", bin=1, run_token="run")

    def immediate(fn, op, args):
        result = fn(op, args)
        driver.complete()
        return result

    audit = rig.plugin._operation_audit
    for _ in range(2):
        audit.run(driver, driver.OP_SPECS[0], payload, {"sender": "feed"}, immediate)
    audit.drain()
    admit, end = rows("sort-49")
    assert admit["job_id"] == end["job_id"] == "sort-49"
    assert end["op"] == "bin" and end["outcome"] == "done"
    assert end["ref_seq"] == admit["seq"]


@pytest.mark.parametrize("command,field", [("robot_enqueue_job", "job_id"), ("sort_bin", "ticket")])
def test_refusal_before_handler_uses_registered_key(line, monkeypatch, command, field):
    from .test_async_outcomes import _Hub

    rig, _, _, sink, _, rows, _ = line
    cm = rig.cm
    if command == "sort_bin":
        options = _Hub().command_options(command)
        options.pop("contract")
        options["executor"] = rig.em.get("device_io")
        assert cm.register_command(command, lambda _: pytest.fail("команда дошла до обработчика"), **options)
    _install_sink(monkeypatch, sink)
    services = _Svc(cm)
    services.name = "devices"
    assert wire_document_sink(services) is sink
    try:
        rig.em.get("device_io").hold()
        for i in (1, 2):
            reply = _Reply()
            data = {field: "claim", "device_id": "rv2", "correlation_id": f"req-{i}", "secret": "ignored"}
            cm.handle_command(dict(command=command, sender="layout", origin="line", data=data), reply=reply)
            assert reply.wait()[0]["error"] == "preempted"
        records = rows("claim")
        assert [r["event"] for r in records] == ["refuse", "refuse"]
        assert [r["data"]["request_id"] for r in records] == ["req-1", "req-2"]
        assert all(r["subject"] == "rv2" and r["reason_code"] == "preempted" for r in records)
        assert all(r["author"] == "layout" and "secret" not in r["data"] for r in records)
    finally:
        unwire_document_sink(services)


def test_journal_failure_one_incident_via_health(line, real_logger, errors_with_tap, monkeypatch, tmp_path):  # noqa: F811
    rig, driver, client, sink, submit, _, _ = line
    manager, tap = errors_with_tap
    rig.ctx.health = HealthReporter(HealthState(log=real_logger.warning, track=manager.track_error))
    monkeypatch.setattr(sink, "record", lambda *_a, **_kw: 0)
    submit().wait()
    driver.tick(None)
    rig.plugin._operation_audit.drain()
    assert driver.jobs_done == len(client.cvt) == 1
    assert rig.plugin._operation_audit.errors == 2
    assert len(tap.records) == 1
    incident = _context_of(tap.records[0])
    assert incident["job_id"] == _job(1)["job_id"] and incident["subject"] == "rv2"
    assert incident["context"] == "device_hub.operation_audit"
    real_logger.flush()
    assert (tmp_path / "a.log").read_text(encoding="utf-8").count("пропуск диагностики") == 1


def test_close_while_recording_admit_prevents_call(line, monkeypatch):
    rig, driver, client, sink, submit, rows, _ = line
    audit = rig.plugin._operation_audit
    record = sink.record

    def close_on_admit(name, event, **fields):
        if event == "admit":
            audit.drain(closing=True)
        return record(name, event, **fields)

    monkeypatch.setattr(sink, "record", close_on_admit)
    reply = submit().wait()[0]
    assert reply["stage"] == "refused" and reply["job_id"] == _job(1)["job_id"]
    driver.tick(None)
    assert not client.cvt and not audit._pending
    admit, outcome = rows()
    assert outcome["ref_seq"] == admit["seq"] and outcome["reason_code"] == "hub.closed"


@pytest.mark.parametrize("done", [True, False])
def test_shutdown_between_admission_and_reply_consumes_receipt_once(line, done):
    rig, driver, _, _, _, rows, _ = line
    audit = rig.plugin._operation_audit
    spec = next(s for s in driver.OP_SPECS if s.name == "enqueue_job")

    def close_before_return(fn, op, args):
        queued = fn(op, args)
        if done:
            driver.tick(None)
        audit.drain(closing=True)
        return queued

    args = dict(_job(1), run_token=driver.operations.token)
    audit.run(driver, spec, args, {"request_id": "rq1"}, close_before_return)
    admit, outcome = rows()
    assert outcome["ref_seq"] == admit["seq"]
    assert outcome["outcome"] == ("done" if done else "unknown")
    assert admit["data"]["request_id"] == outcome["data"]["request_id"] == "rq1"
    driver.tick(None)
    audit.drain(closing=True)
    assert len(rows()) == 2 and not audit._pending


def test_new_journal_boot_never_inherits_reference(line, monkeypatch):
    rig, driver, _, sink, submit, rows, _ = line
    submit().wait()
    (admit,) = rows()
    monkeypatch.setattr(sink, "journals", lambda: {"boot": "another-boot"})
    driver.tick(None)
    audit = rig.plugin._operation_audit
    audit.drain()
    assert rows() == [admit]
    assert audit.errors == 1 and not audit._pending
