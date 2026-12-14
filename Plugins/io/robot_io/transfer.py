"""Purpose: Окно отправителя. Изменения выполняются под замком очереди, без вызова IPC."""

__all__ = ["TransferWindow"]

from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow, WindowCursor
from Services.device_hub.operation_gate import OperationGate, ordered_key_number


class TransferWindow:
    def __init__(self, subject: str, gate: OperationGate):
        self.subject = subject
        self.gate = gate
        self.window = EventWindow()
        self.execution = WindowCursor()
        self._proposal = ()
        self._executor_accepting = False
        self.active: dict[str, dict] = {}
        self._high = 0
        self.echo_until = 0.0

    def observe(self, level, execution, now, paused):
        """Отражать только свежее предложение закреплённого исполнителя текущему владельцу."""
        gate = self.gate
        admitted = not paused and gate.accepting and self._executor_accepting
        # Сначала проверить прежние сроки. Новый снимок не устраняет уже случившийся разрыв.
        if admitted and not self.valid(now):
            gate.close()
            return
        if level is None and not admitted:
            if now - gate.seen_at > 0.4:
                gate.close()
            return
        if paused:
            self._executor_accepting = False
            gate.observe(level, now, paused=True)
        if execution is None:
            if admitted and level is not None:
                gate.observe(level, now, paused=False, proposal=gate.token)
            elif not paused and now > self.echo_until:
                gate.close()
            return
        try:
            header = execution[0]
            previous = self.execution.rev
            _, gap = self.execution.read(execution, now, self.execution.epoch or header["epoch"])
            proposal = (header["arm"], header["run_token"], header["accepting"], header["_fresh"]["src_ts"])
            if (
                gap
                or header["rev"] != self.execution.rev
                or header["owner"] != gate.owner
                or header["_fresh"]["tick_sec"] != 0.2
                or type(header["run_token"]) is not str
                or type(header["accepting"]) is not bool
                or type(header["arm"]) is not str
                or (previous == self.execution.rev and proposal != self._proposal)
            ):
                raise ValueError("invalid execution header")
            self._proposal = proposal
            self.echo_until = header["_fresh"]["src_ts"] + 0.4
            if not paused:
                # Отразить предложение можно до подтверждения. Отзыв после открытия требует новой паузы.
                if self._executor_accepting and not header["accepting"]:
                    gate.close()
                self._executor_accepting = header["accepting"]
                if level is None:
                    if (header["arm"], header["run_token"]) != (gate.arm, gate.token):
                        gate.close()
                    return
                token = header["run_token"] if header["arm"] == level[0]["arm"] else ""
                gate.observe(level, now, paused=False, proposal=token)
        except (ValueError, KeyError, TypeError, IndexError):
            gate.close()

    def begin(self, job, *, returning=False) -> bool:
        """Повтор в пути не владеет исходом уже принятой передачи. Ручные задания идут без окна."""
        key = job.get("job_id")
        if type(key) is not str or not key:
            return True
        if key in self.active:
            return False
        # Номер монотонен для всего времени жизни владельца, включая смену arm.
        # Повтор после ответа или вытеснения из окна не создаёт вторую передачу.
        number = ordered_key_number(key, self.gate.owner)
        if number is not None:
            if number <= self._high:
                return False
            if self.gate.token and job.get("run_token") == self.gate.token:
                self._high = number
        self.active[key] = dict(
            subject=self.subject,
            op="return_job" if returning else "enqueue_job",
            job_id=key,
            owner=self.gate.owner,
            arm=self.gate.arm,
            run_token=job.get("run_token"),
            stage="pending",
        )
        return True

    def finish(self, job, stage, reason=""):
        key = job.get("job_id")
        record = self.active.pop(key, None) if type(key) is str else None
        if record:
            self.window.append(dict(record, stage=stage, reason_code=reason, reason=reason))

    def snapshot(self, now):
        gate = self.gate
        if not gate.owner:
            return None
        return self.window.snapshot(
            now,
            owner=gate.owner,
            arm=gate.arm,
            run_token=gate.token,
            accepting=self.valid(now),
            active=list(self.active.values()),
            pause_ready=not gate.blocked and 0 <= now - gate.seen_at <= 0.4 and now <= self.echo_until,
        )

    def remaining(self, now: float) -> float:
        """Остаток до более раннего из двух сроков для планирования опроса."""
        return min(self.gate.seen_at + 0.4, self.echo_until) - now

    def valid(self, now):
        return self._executor_accepting and self.gate.valid(now) and now <= self.echo_until
