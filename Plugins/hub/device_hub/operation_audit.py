"""Purpose: Допуск, отказ и результат команды прибора. Журнал и логгер вызываются вне замков прибора."""

from __future__ import annotations

__all__ = ["OperationAudit"]

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from multiprocess_framework.modules.process_module.health.codes import is_valid_code
from Services.device_hub.spi import OperationReceipt
from Services.journal import journal_of


_REASON_MAX = 256


def _is_ok(result: Any) -> bool:
    """Единое правило «ответ — успех» (F9): ``status`` (нет ключа — ``ok``) равен ``ok`` и ``success`` не ``False``.

    Не-``dict`` — успех (``_safe_call`` заворачивает его в ``{"status": "ok"}``). Её же зовут счётчики ``_safe_call`` и
    исход журнала: ``commands_ok`` и ``outcome`` не расходятся из-за разных правил.
    """
    if not isinstance(result, dict):
        return True
    return result.get("status", "ok") == "ok" and result.get("success") is not False


def _reason_of(result: Any) -> str:
    """Текст причины записи: ``message`` ответа, иначе ``error`` (если ``str``), иначе пусто; не ``str(result)``."""
    if not isinstance(result, dict):
        return ""
    for key in ("message", "error"):
        value = result.get(key)
        if isinstance(value, str):
            return value[:_REASON_MAX]
    return ""


def _code_of(result: Any) -> str:
    """Годный ``code`` ответа или ``device.call_failed``: принятая команда, закончившаяся ошибкой без своего кода."""
    code = result.get("reason_code") or result.get("code") if isinstance(result, dict) else None
    return code if is_valid_code(code) else "device.call_failed"


@dataclass(slots=True)
class _Entry:
    fields: dict
    started: float
    seq: int = 0
    boot: str = ""
    excluded: bool = False
    reported: bool = False
    request_id: str = ""
    synchronous: bool = False
    confirm: Callable | None = None


class OperationAudit:
    """Ссылка на квитанцию живёт до терминала. Забирает существующий supervisor хаба."""

    journal_name = "device_command"

    def __init__(self, ctx: Any):
        self.ctx = ctx
        self._lock = threading.Lock()
        self._pending: dict[OperationReceipt, _Entry] = {}
        self._finishing = 0
        self._closing = False
        self.errors = 0
        self._boot_cache = (None, "")
        self._warned = False
        self._stop_warned = False

    def _failed(self, entry: _Entry, what: str):
        with self._lock:
            self.errors += 1
            first = not (self._warned if entry.synchronous else entry.reported)
            if entry.synchronous:
                self._warned = True
            entry.reported = True
        try:
            if first and entry.synchronous:
                self.ctx.log_warning(f"DeviceHubPlugin: журнал команд отказал ({what})")
            elif first:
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

    def _write(self, journal, entry, event, **extra):
        try:
            if entry.request_id:
                extra.setdefault("data", {})["request_id"] = entry.request_id
            seq = journal.record(self.journal_name, event, **entry.fields, **extra)
            if type(seq) is int and seq > 0:
                return seq
            self._failed(entry, "record")
        except Exception as exc:
            self._failed(entry, type(exc).__name__)
        return 0

    def link(self, subject: str, previous: str, current: str, reason: str) -> None:
        """Переход уже нормализован владельцем связи. Тик не вызывает синхронное хранилище."""
        entry = _Entry(
            dict(subject=subject, subject_kind="device", op="link", origin="system"),
            time.monotonic(),
            synchronous=True,
        )
        try:
            journal = journal_of(self.ctx.services)
            profile = journal.passport(self.journal_name)
            if not profile:
                return
            if profile.get("delivery") != "queued":
                self._failed(entry, "link.delivery")
                return
            self._write(journal, entry, "link", reason=reason[:_REASON_MAX], data={"from": previous, "to": current})
        except Exception as exc:
            self._failed(entry, type(exc).__name__)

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
                entry.excluded = not profile or (event != "refuse" and fields["op"] in profile.get("exclude_ops", ()))
            if entry.excluded:
                return 0
            boot = journal.journals().get("boot", "")
            if event != "outcome":
                entry.boot = boot
            if event == "outcome" and (not entry.boot or boot != entry.boot):
                self._failed(entry, "boot")
                return 0
            return self._write(journal, entry, event, **extra)
        except Exception as exc:
            self._failed(entry, type(exc).__name__)
        return 0

    @staticmethod
    def _reply(entry, reply):
        if not entry.seq:
            return reply
        result = dict(reply, journal_seq=entry.seq)
        if entry.boot:
            result["journal_boot"] = entry.boot
        return result

    def _sync_reply(self, entry, reply, journal, stop):
        # Один boot на экземпляр журнала. STOP никогда не запрашивает сводку.
        if entry.seq:
            source, boot = self._boot_cache
            if source is journal:
                entry.boot = boot
            elif not stop:
                try:
                    current = journal.journals().get("boot")
                    if isinstance(current, str) and current:
                        entry.boot = current
                        self._boot_cache = journal, current
                except Exception as exc:
                    self._failed(entry, type(exc).__name__)
        return self._reply(entry, reply)

    def sync(self, origin, subject, op, data, call, *, stop=False, kind="", aggregate=None, refusal=None):
        """Синхронная команда, включая общий STOP. Отложенные операции идут только через run."""
        journal = journal_of(self.ctx.services)
        job = data.get("job_id")
        request = data.get("correlation_id")
        entry = _Entry(
            dict(
                subject=subject[:256] if type(subject) is str else "",
                subject_kind="hub" if aggregate else "device",
                op=op,
                job_id=job[:128] if type(job) is str else "",
                origin=origin[0],
                author=origin[1],
            ),
            time.monotonic(),
            synchronous=True,
            request_id=request[:128] if type(request) is str else "",
        )
        try:
            profile = journal.passport(self.journal_name)
            excluded = profile.get("exclude_ops")
            queued = profile.get("delivery") == "queued"
        except Exception as exc:
            self._failed(entry, type(exc).__name__)
            profile, excluded, queued = None, (), False
        if profile == {} and journal is journal_of(None):
            return call() if refusal is None else refusal[1]
        if refusal is not None:
            code, reply = refusal
            entry.seq = self._write(
                journal, entry, "refuse", reason_code=code, reason=_reason_of(reply), level="WARNING"
            )
            return self._sync_reply(entry, reply, journal, stop)
        if isinstance(excluded, (list, tuple)) and op in excluded:
            return call()
        repeat = {"repeat": True} if origin[2] else {}
        details = dict(repeat) if aggregate else dict(repeat, kind=kind)
        deferred = stop and not queued
        if not deferred:
            entry.seq = self._write(journal, entry, "admit", data=details)
        entry.started = time.monotonic()
        result = call()
        if deferred:
            self._warn_delivery()
            entry.seq = self._write(journal, entry, "admit", data=details)
        additional, incomplete = aggregate(result) if aggregate else ({}, False)
        failed = incomplete or not _is_ok(result)
        self._write(
            journal,
            entry,
            "outcome",
            ref_seq=entry.seq,
            outcome="failed" if failed else "done",
            reason_code="device.safe_stop.incomplete" if incomplete else (_code_of(result) if failed else ""),
            reason=_reason_of(result) if failed else "",
            dur_ms=round((time.monotonic() - entry.started) * 1000, 3),
            data={**repeat, **additional},
        )
        return self._sync_reply(entry, result, journal, stop)

    def _warn_delivery(self):
        with self._lock:
            if self._stop_warned:
                return
            self._stop_warned = True
        try:
            self.ctx.log_warning("DeviceHubPlugin: доставка device_command не queued, допуск СТОП записан после вызова")
        except Exception:
            # no-health: сбой диагностики не меняет результат остановки
            return

    @staticmethod
    def _entry(subject, op, key, envelope):
        origin = envelope.get("origin")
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
                origin=origin[:128] if type(origin) is str and origin else "system",
                author=sender[:128] if type(sender) is str else "",
            ),
            time.monotonic(),
            request_id=request[:128] if type(request) is str else "",
        )

    def refuse(self, subject, op, key, envelope, reply):
        entry = self._entry(subject, op, key, envelope)
        code = reply.get("reason_code", "operation.not_admitted")
        entry.seq = self._record(entry, "refuse", reason_code=code, reason=reply.get("message", code))
        return self._reply(entry, reply)

    def _admit(self, driver, spec, args, envelope):
        entry = self._entry(driver.entry.id, spec.name, args[spec.result_key], envelope)
        details = dict(kind=driver.kind)
        if type(args.get("track_id")) in (str, int):
            details["track_id"] = str(args["track_id"])[:128]
        entry.seq = self._record(entry, "admit", data=details)
        return entry

    def run(self, driver, spec, args, envelope, call, *, before_issue=None):
        key = args[spec.result_key]
        subject = driver.entry.id
        self.drain()
        with driver.observe_operation(spec.name, args) as receipt:
            if receipt.prior is not None:
                if receipt.prior.get("duplicate"):
                    return receipt.prior
                return self.refuse(subject, spec.name, key, envelope, receipt.prior)
            try:
                confirm = before_issue(driver, spec, args) if before_issue else None
            except Exception:  # no-health: необратимый запрет выдачи и явный ответ владельцу
                ledger = driver.operations.ledger
                with ledger.lock:
                    ledger.hold("operation.checkpoint")
                return dict(
                    status="error", stage="unknown", reason_code="operation.checkpoint", **{spec.result_key: key}
                )
            entry = self._admit(driver, spec, args, envelope)
            entry.confirm = confirm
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
                finishing = closing or owned is not None
                if finishing:
                    self._finishing += 1
            if finishing:
                try:
                    self._finish(entry, reply)
                finally:
                    with self._lock:
                        self._finishing -= 1
        else:
            self.drain()
        return self._reply(entry, reply)

    def _finish(self, entry, record):
        if entry.confirm:
            try:
                entry.confirm(record)
            except Exception as exc:
                self._failed(entry, f"checkpoint: {exc}")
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

    def idle(self):
        with self._lock:
            return not self._pending and not self._finishing and not self._closing

    def record_clearance(self, subject, recovery_id, reason):
        # Записывается факт подтверждения оператором. Исполнение сверки подтверждает только ledger.
        entry = self._entry(
            subject, "confirm_clearance", recovery_id, {"origin": "operator", "request_id": recovery_id}
        )
        entry.seq = self._record(entry, "admit", data={"previous_reason": reason})
        return bool(
            entry.seq
            and self._record(entry, "outcome", ref_seq=entry.seq, outcome="done", data={"stage": "clearance_confirmed"})
        )

    def drain(self, *, closing=False):
        with self._lock:
            if closing:
                self._closing = True
            ready = [
                (self._pending.pop(r), r.terminal) for r in tuple(self._pending) if r.terminal is not None or closing
            ]
            self._finishing += len(ready)
        try:
            for entry, terminal in ready:
                self._finish(entry, terminal or dict(stage="unknown", reason_code="hub.closed"))
        finally:
            with self._lock:
                self._finishing -= len(ready)
