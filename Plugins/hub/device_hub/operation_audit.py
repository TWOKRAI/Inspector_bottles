"""Purpose: Наблюдение за асинхронными операциями. Журнал и логгер вызываются вне замков прибора."""

from __future__ import annotations

__all__ = ["OperationAudit"]

import threading
import time
from dataclasses import dataclass
from typing import Any

from Services.device_hub.spi import OperationReceipt
from Services.journal import journal_of


@dataclass(slots=True)
class _Entry:
    fields: dict
    started: float
    seq: int = 0
    boot: str = ""
    excluded: bool = False
    reported: bool = False
    request_id: str = ""


class OperationAudit:
    """Ссылка на квитанцию живёт до терминала. Забирает существующий supervisor хаба."""

    journal_name = "device_command"

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lock = threading.Lock()
        self._pending: dict[OperationReceipt, _Entry] = {}
        self._closing = False
        self.errors = 0

    def _failed(self, entry: _Entry, what: str):
        with self._lock:
            self.errors += 1
            first = not entry.reported
            entry.reported = True
        try:
            if first:
                # HealthState сам направляет инцидент в ErrorManager и голос в LoggerManager.
                self.ctx.health.report_error(
                    RuntimeError(f"{self.journal_name}: пропуск диагностики ({what})"),
                    context="device_hub.operation_audit",
                    reason_code="operation.audit_failed",
                    **entry.fields,
                )
            self.ctx.record_metric("operation.journal_errors")
        except Exception:
            # no-health: повторное исключение самой диагностики не должно менять исход операции
            return

    def _record(self, entry: _Entry, event: str, **extra) -> int:
        try:
            ctx = self.ctx
            fields = entry.fields
            stage = extra.get("outcome", event)
            ctx.record_metric("operation.events", tags={"stage": stage, "op": fields["op"]})
            log = ctx.log_warning if stage in ("unknown", "failed", "cancelled", "refuse") else ctx.log_debug
            log(
                f"device_command {fields['subject']} {fields['op']} job={fields['job_id']} {stage}",
                job_id=fields["job_id"],
                subject=fields["subject"],
                op=fields["op"],
                stage=stage,
                reason_code=extra.get("reason_code", ""),
            )
        except Exception as exc:
            self._failed(entry, type(exc).__name__)
        try:
            journal = journal_of(self.ctx.services)
            if event != "outcome":
                profile = journal.passport(self.journal_name)
                entry.excluded = not profile or fields["op"] in profile.get("exclude_ops", ())
            if entry.excluded:
                return 0
            boot = journal.journals().get("boot", "")
            if event == "admit":
                entry.boot = boot
            if event == "outcome" and (not entry.boot or boot != entry.boot):
                self._failed(entry, "boot")
                return 0
            if entry.request_id:
                extra.setdefault("data", {})["request_id"] = entry.request_id
            seq = journal.record(self.journal_name, event, **fields, **extra)
            if type(seq) is int and seq > 0:
                return seq
            self._failed(entry, "record")
        except Exception as exc:
            self._failed(entry, type(exc).__name__)
        return 0

    @staticmethod
    def _entry(subject, op, key, envelope):
        sender = envelope.get("author") or envelope.get("sender")
        request = envelope.get("request_id")
        if not request and isinstance(envelope.get("data"), dict):
            request = envelope["data"].get("correlation_id")
        return _Entry(
            dict(
                subject=subject[:256],
                subject_kind="device",
                op=op,
                job_id=key[:128] if type(key) is str else "",
                origin="line",
                author=sender[:128] if type(sender) is str else "",
            ),
            time.monotonic(),
            request_id=request[:128] if type(request) is str else "",
        )

    def refuse(self, subject, op, key, envelope, reply):
        entry = self._entry(subject, op, key, envelope)
        code = reply.get("reason_code", "operation.not_admitted")
        self._record(entry, "refuse", reason_code=code, reason=code)
        return reply

    def _admit(self, driver, spec, args, envelope):
        entry = self._entry(driver.entry.id, spec.name, args[spec.result_key], envelope)
        details = dict(kind=driver.kind)
        if type(args.get("track_id")) in (str, int):
            details["track_id"] = str(args["track_id"])[:128]
        entry.seq = self._record(entry, "admit", data=details)
        return entry

    def run(self, driver, spec, args, envelope, call):
        key = args[spec.result_key]
        subject = driver.entry.id
        self.drain()
        with driver.observe_operation(spec.name, args) as receipt:
            if receipt.prior is not None:
                if receipt.prior.get("duplicate"):
                    return receipt.prior
                return self.refuse(subject, spec.name, key, envelope, receipt.prior)
            entry = self._admit(driver, spec, args, envelope)
            # Драйвер может завершить операцию или остановиться до возврата из call.
            # Право записать исход получает только тот, кто забрал квитанцию.
            with self._lock:
                closing = self._closing
                if not closing:
                    self._pending[receipt] = entry
            if closing:
                reply = dict(status="error", stage="refused", reason_code="hub.closed")
            else:
                reply = call(driver.call, spec.name, args)
        if not receipt.accepted:
            if reply.get("stage") != "refused":
                reply = dict(reply, status="error", stage="unknown", reason_code="operation.no_receipt")
            reply = dict(reply, **{spec.result_key: key})
            with self._lock:
                owned = self._pending.pop(receipt, None)
            if closing or owned is not None:
                self._finish(entry, reply)
        else:
            self.drain()
        result = dict(reply)
        if entry.seq:
            result["journal_seq"] = entry.seq
            if entry.boot:
                result["journal_boot"] = entry.boot
        return result

    def _finish(self, entry, record):
        stage = record["stage"]
        data = {"stage": stage}
        if "cmd_seq" in record:
            data["cmd_seq"] = record["cmd_seq"]
        self._record(
            entry,
            "outcome",
            ref_seq=entry.seq,
            outcome="failed" if stage == "refused" else stage,
            reason_code=record.get("reason_code", ""),
            reason=record.get("reason", record.get("reason_code", "")),
            dur_ms=round((time.monotonic() - entry.started) * 1000, 3),
            data=data,
        )

    def drain(self, *, closing=False):
        with self._lock:
            if closing:
                self._closing = True
            ready = [
                (self._pending.pop(r), r.terminal) for r in tuple(self._pending) if r.terminal is not None or closing
            ]
        for entry, terminal in ready:
            self._finish(entry, terminal or dict(stage="unknown", reason_code="hub.closed"))
