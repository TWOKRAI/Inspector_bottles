"""Purpose: Проверить неподвижность и непрерывность доказательств до снятия удержания."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from Services.device_hub.drivers.base import OperationLedger, OperationWriter

from ..clearance import Clearance
from ..operation_publisher import OperationPublisher

__all__ = []


def _scene():
    ledger = OperationLedger("r", {}, time.monotonic)
    writer = OperationWriter(ledger)
    ledger.writer = writer
    ledger.hold("unknown")
    robot, belt = Mock(), Mock()
    robot.operations = writer
    robot.handoff_idle_locked.return_value = True
    for d in (robot, belt):
        d.stationary.return_value = True
        d.recovery_session.return_value = "connected"
    group = {"r": robot, "b": belt}
    audit = Mock()
    audit.idle.return_value = True
    audit.record_clearance.return_value = True
    proof = Clearance.stopped(group, {k: dict(status="ok", op="stop") for k in group}, audit)
    header = dict(
        owner="owner",
        epoch="io",
        active=[],
        accepting=False,
        arm="",
        run_token="",
        clearance_probe="probe",
        _fresh=dict(src_ts=time.time()),
    )
    publisher = SimpleNamespace(
        route=dict(subject="r", transfer="transfer"),
        _manager=SimpleNamespace(get_driver=group.get, changing=lambda key: False),
        _ctx=SimpleNamespace(state_proxy=SimpleNamespace(get=lambda *a, **kw: [header])),
    )
    request = dict(owner="owner", transfer_epoch="io", probe="probe")
    sample = proof.sample(publisher, request, robot)
    request["confirm"] = proof.finish_locked(publisher, robot, request, sample)["recovery_id"]
    return proof, publisher, request, robot, belt, ledger, header


@pytest.mark.parametrize("passive", [True, False])
def test_only_passive_extra_device_can_be_omitted_from_stop_proof(passive):
    proof, _, _, robot, belt, _, _ = _scene()
    writer = SimpleNamespace(_lock=threading.Lock(), _paused=True, _closed=False, _participant=None, audit=proof.audit)
    group = {"r": robot, "b": belt}
    results = {key: {"status": "ok", "op": "stop"} for key in group}
    results["manual"] = {"status": "skipped", "reason": "no_pause_action" if passive else "not_connected"}
    assert (Clearance.stopped(group, results, proof.audit) is not None) is passive
    OperationPublisher.confirm_group(writer, group, results, time.monotonic() + 1)
    assert (writer._clearance is not None) is passive


@pytest.mark.parametrize(
    "failure", ["moving", "during_log", "link", "receipt", "active", "sender", "stale", "writer", "journal", "handoff"]
)
def test_failed_proof_keeps_unknown(failure):
    proof, pub, request, robot, belt, ledger, header = _scene()
    if failure == "moving":
        robot.stationary.return_value = False
    if failure == "during_log":

        def record(*args):
            belt.stationary.return_value = False
            return True

        proof.audit.record_clearance.side_effect = record
    if failure == "link":
        belt.recovery_session.return_value = "replacement"
    if failure == "receipt":
        ledger.observers["unresolved"] = object()
    if failure == "active":
        robot.handoff_idle_locked.return_value = False
    if failure == "sender":
        header["active"] = [{}]
    if failure == "stale":
        header["_fresh"]["src_ts"] -= 1
    if failure == "writer":
        ledger.writer = OperationWriter(ledger)
    if failure == "journal":
        proof.audit.record_clearance.return_value = False
    if failure == "handoff":
        ledger.draining = True
    sample = proof.sample(pub, request, robot)
    proof.finish_locked(pub, robot, request, sample)
    assert ledger.unresolved_reason == "unknown" and ledger.reconciliation is None
    assert not ledger.open("other", "arm", "token", time.monotonic() + 1)


def test_lost_reply_reads_result_without_second_reset():
    proof, pub, request, robot, _, ledger, _ = _scene()
    for _ in range(3):
        sample = proof.sample(pub, request, robot)
        result = proof.finish_locked(pub, robot, request, sample)
        assert result["last_recovery_id"] == request["confirm"]
    assert ledger.reconciliation == (request["confirm"], "unknown")
    assert ledger.recovery_pending and not ledger.accepting()
    assert not ledger.open("other", "arm", "token", time.monotonic() + 1)
    assert proof.audit.record_clearance.call_count == 1


def test_lost_reply_cannot_ack_a_new_hold():
    proof, pub, request, robot, _, ledger, _ = _scene()
    proof.finish_locked(pub, robot, request, proof.sample(pub, request, robot))
    ledger.hold("new_unknown")
    reply = proof.finish_locked(pub, robot, request, proof.sample(pub, request, robot))
    assert reply.get("last_recovery_id") != request["confirm"]
    assert ledger.unresolved_reason == "new_unknown"


def test_refusal_receipt_remains_busy_through_journal_write():
    from contextlib import nullcontext
    from ..operation_audit import OperationAudit

    audit = OperationAudit(Mock())
    receipt = Mock(prior=None, accepted=False)
    driver = Mock()
    driver.observe_operation.return_value = nullcontext(receipt)
    audit._admit = Mock(return_value=Mock())
    audit._reply = Mock()
    observed = []
    audit._finish = lambda *_: observed.append(audit.idle())
    audit.run(
        driver,
        SimpleNamespace(result_key="job_id", name="enqueue_job"),
        dict(job_id="a"),
        {},
        lambda *_: dict(stage="refused"),
    )
    assert observed == [False] and audit.idle()
