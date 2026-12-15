"""Purpose: Окно отправителя. Изменения выполняются под замком очереди, без вызова IPC."""

__all__ = ["TransferWindow"]

from collections import deque
from dataclasses import dataclass

from multiprocess_framework.modules.state_store_module.core.event_window import EventWindow, WindowCursor
from Services.device_hub.operation_gate import OperationGate, ordered_key_number


@dataclass(slots=True)
class _Migration:
    change_id: str
    arm: str
    old_token: str
    keys: frozenset[str]
    phase: str = "draining"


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
        self._migration: _Migration | None = None
        self._facts = deque(maxlen=128)

    def begin_migration(self, request: dict, now: float) -> bool:
        """Разрешить приём только перечисленных резервов действующего запуска."""
        if not isinstance(request, dict) or not self.valid(now):
            return False
        change_id, keys = request.get("change_id"), request.get("pending")
        if (
            type(change_id) is not str
            or not change_id.strip()
            or request.get("subject") != self.subject
            or request.get("owner") != self.gate.owner
            or request.get("arm") != self.gate.arm
            or not isinstance(keys, list)
            or any(ordered_key_number(key, self.gate.owner) is None for key in keys)
            or len(keys) != len(set(keys))
        ):
            return False
        m = _Migration(change_id, self.gate.arm, self.gate.token, frozenset(keys))
        if self._migration and self._migration.phase != "committed":
            return self._migration == m
        if self._migration and self._migration.change_id == change_id:
            return False
        self._migration = m
        return True

    def interrupt_migration(self) -> None:
        m = self._migration
        if m and m.phase != "committed":
            m.phase = "held"
            self.gate.close()

    def _live(self, now: float) -> bool:
        if self.gate.blocked or not 0 <= now - self.gate.seen_at <= 0.4 or now > self.echo_until:
            self.interrupt_migration()
            return False
        return True

    def advance_migration(self, change_id: str, phase: str, now: float, *, busy: bool) -> bool:
        m, gate = self._migration, self.gate
        if not m or change_id != m.change_id or not self._live(now):
            return False
        if m.phase == phase:
            return phase != "committed" or (gate.arm == m.arm and self.valid(now))
        if self.active or busy:
            return False
        if phase == "paused":
            if (
                m.phase != "draining"
                or not self.valid(now)
                or self._proposal[-1]
                or any((ordered_key_number(key, gate.owner) or 0) > self._high for key in m.keys)
            ):
                return False
        elif phase == "rearming":
            if (
                m.phase != "paused"
                or gate.arm
                or gate.token
                or gate.accepting
                or self._proposal[:3] != ("", "", False)
                or self._proposal[-1]
            ):
                return False
        elif phase == "committed":
            if m.phase != "rearming" or not self.valid(now) or gate.arm == m.arm or gate.token == m.old_token:
                return False
            m.keys = frozenset()
            m.arm = gate.arm
            m.old_token = ""  # nosec B105 — предыдущее разрешение погашено
        else:
            return False
        m.phase = phase
        return True

    def permits(self, job: dict) -> bool:
        m = self._migration
        if not m:
            return True
        if not self.gate.token or job.get("run_token") != self.gate.token:
            # Иначе устаревший пакет может занять ключ в очереди до прихода верного резерва.
            return False
        key = job.get("job_id")
        return m.phase == "committed" or (m.phase == "draining" and type(key) is str and key in m.keys)

    def observe(self, level, execution, now, paused):
        """Отражать только свежее предложение закреплённого исполнителя текущему владельцу."""
        gate = self.gate
        m = self._migration
        if m and m.phase != "committed":
            if not self._live(now) or m.phase == "held":
                return
            # В одном обходе могут встретиться старый уровень и уже пустой заголовок хаба.
            # В sealed-фазе вход закрыт, новый допуск до согласования пустого уровня запрещён.
            if m.phase == "paused":
                paused = paused or self._empty_arm(level) or self._empty_arm(execution)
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
            if (
                not gate.blocked
                and not self.active
                and not m
                and self._empty_arm(execution)
                and execution[0].get("epoch") != self.execution.epoch
                and execution[0].get("owner") == gate.owner
                and execution[0].get("accepting") is False
                and execution[0].get("active") == []
                and level[0].get("recovery_binding")
                and level[0]["recovery_binding"] == execution[0].get("recovery_binding")
            ):
                self.execution = WindowCursor()
                self._facts.clear()
        if execution is None:
            if admitted and level is not None:
                gate.observe(level, now, paused=False, proposal=gate.token)
            elif not paused and now > self.echo_until:
                gate.close()
            return
        try:
            self._observe_executor(level, execution, now, paused)
        except (ValueError, KeyError, TypeError, IndexError):
            gate.close()

    @staticmethod
    def _empty_arm(value):
        return bool(isinstance(value, list) and value and isinstance(value[0], dict) and value[0].get("arm") == "")

    def _observe_executor(self, level, execution, now, paused):
        gate, m = self.gate, self._migration
        header = execution[0]
        previous = self.execution.rev
        events, gap = self.execution.read(execution, now, self.execution.epoch or header["epoch"])
        proposal = (
            header["arm"],
            header["run_token"],
            header["accepting"],
            header["_fresh"]["src_ts"],
            bool(header.get("active")),
        )
        if (
            gap
            or header["rev"] != self.execution.rev
            or header["owner"] != gate.owner
            or header["_fresh"]["tick_sec"] != 0.2
            or type(header["run_token"]) is not str
            or type(header["accepting"]) is not bool
            or type(header["arm"]) is not str
            or (m and m.phase != "committed" and not isinstance(header.get("active"), list))
            or (previous == self.execution.rev and proposal != self._proposal)
        ):
            raise ValueError("invalid execution header")
        self._proposal = proposal
        self._facts.extend(events)
        self.echo_until = header["_fresh"]["src_ts"] + 0.4
        if (
            m
            and m.phase == "rearming"
            and (header["arm"] == m.arm or header["run_token"] == m.old_token or header["active"])
        ):
            self.interrupt_migration()
            return
        if not paused:
            # Отразить предложение можно до подтверждения. Отзыв после открытия требует новой паузы.
            sealed = (
                m
                and m.phase == "paused"
                and header.get("migration_id") == m.change_id
                and header.get("migration_phase") == "paused"
                and header["arm"] == m.arm
                and header["run_token"] == m.old_token
                and not header["active"]
            )
            if self._executor_accepting and not header["accepting"] and not sealed:
                gate.close()
            self._executor_accepting = header["accepting"]
            if level is None:
                if (header["arm"], header["run_token"]) != (gate.arm, gate.token):
                    gate.close()
                return
            token = header["run_token"] if header["arm"] == level[0]["arm"] else ""
            gate.observe(level, now, paused=False, proposal=token)

    def begin(self, job, *, returning=False) -> bool:
        """Повтор в пути не владеет исходом уже принятой передачи. Ручные задания идут без окна."""
        if not self.permits(job):
            return False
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
            fact = dict(record, stage=stage, reason_code=reason, reason=reason)
            self.window.append(fact)
            if stage in ("refused", "cancelled", "dropped"):
                self._facts.append(fact)

    def placement_result(self, key: str) -> bool | None:
        """Доказательство для одной позы. Пропущенный или спорный итог не разрешает возврат."""
        stages = {
            e.get("stage")
            for e in self._facts
            if e.get("job_id") == key
            and e.get("op") == "enqueue_job"
            and e.get("subject") == self.subject
            and e.get("owner") == self.gate.owner
            and e.get("arm") == self.gate.arm
            and e.get("run_token") == self.gate.token
            and e.get("stage") not in ("queued", "sent")
        }
        if stages == {"done"}:
            return True
        if len(stages) == 1 and stages <= {"refused", "cancelled", "dropped"}:
            return False
        return None

    def snapshot(self, now):
        gate = self.gate
        if not gate.owner:
            return None
        m = self._migration
        phase = {"migration_id": m.change_id, "migration_phase": m.phase} if m else {}
        return self.window.snapshot(
            now,
            owner=gate.owner,
            arm=gate.arm,
            run_token=gate.token,
            accepting=self.valid(now) and not (m and m.phase == "paused"),
            active=list(self.active.values()),
            pause_ready=not gate.blocked and 0 <= now - gate.seen_at <= 0.4 and now <= self.echo_until,
            **phase,
        )

    def remaining(self, now: float) -> float:
        """Остаток до более раннего из двух сроков для планирования опроса."""
        return min(self.gate.seen_at + 0.4, self.echo_until) - now

    def valid(self, now):
        return self._executor_accepting and self.gate.valid(now) and now <= self.echo_until
