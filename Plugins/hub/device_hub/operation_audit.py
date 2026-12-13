"""Наблюдение за асинхронными операциями. Журнал и логгер вызываются вне замков прибора."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

from Services.device_hub.spi import OperationReceipt
from Services.journal import journal_of

_JOURNAL = "device_command"


@dataclass(slots=True)
class _Entry:
    fields: dict
    started: float
    seq: int = 0
    boot: str = ""
    excluded: bool = False


class OperationAudit:
    """Ссылка на квитанцию живёт до терминала. Забирает существующий supervisor хаба."""

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lock = threading.Lock()
        self._pending: dict[OperationReceipt, _Entry] = {}
        self.errors = 0

    def _failed(self, what: str):
        with self._lock:
            self.errors += 1
            first = self.errors == 1
        try:
            self.ctx.record_metric("operation.journal_errors")
            if first:
                self.ctx.log_warning(f"device_command: пропуск диагностики ({what})")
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
            self._failed(type(exc).__name__)
        try:
            journal = journal_of(self.ctx.services)
            if event != "outcome":
                profile = journal.passport(_JOURNAL)
                entry.excluded = not profile or fields["op"] in profile.get("exclude_ops", ())
            if entry.excluded:
                return 0
            boot = journal.journals().get("boot", "")
            if event == "admit":
                entry.boot = boot
            if event == "outcome" and (not entry.boot or boot != entry.boot):
                self._failed("boot")
                return 0
            seq = journal.record(_JOURNAL, event, **fields, **extra)
            if type(seq) is int and seq > 0:
                return seq
            self._failed("record")
        except Exception as exc:
            self._failed(type(exc).__name__)
        return 0

    @staticmethod
    def _entry(subject, op, key, envelope):
        sender = envelope.get("author") or envelope.get("sender")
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
        )

    def refuse(self, subject, op, key, envelope, reply):
        entry = self._entry(subject, op, key, envelope)
        code = reply.get("reason_code", "operation.not_admitted")
        self._record(entry, "refuse", reason_code=code, reason=code)
        return reply

    def run(self, driver, spec, args, envelope, call):
        key = args[spec.result_key]
        subject = driver.entry.id
        self.drain()
        with driver.observe_operation(spec.name, args) as receipt:
            if receipt.prior is not None:
                if receipt.prior.get("duplicate"):
                    return receipt.prior
                return self.refuse(subject, spec.name, key, envelope, receipt.prior)
            entry = self._entry(subject, spec.name, key, envelope)
            details = dict(kind=driver.kind)
            if type(args.get("track_id")) in (str, int):
                details["track_id"] = str(args["track_id"])[:128]
            entry.seq = self._record(entry, "admit", data=details)
            reply = call(driver.call, spec.name, args)
        if not receipt.accepted:
            if reply.get("stage") != "refused":
                reply = dict(reply, status="error", stage="unknown", reason_code="operation.no_receipt")
            self._finish(entry, reply)
        else:
            with self._lock:
                self._pending[receipt] = entry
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
            ready = [
                (self._pending.pop(r), r.terminal) for r in tuple(self._pending) if r.terminal is not None or closing
            ]
        for entry, terminal in ready:
            self._finish(entry, terminal or dict(stage="unknown", reason_code="hub.closed"))
