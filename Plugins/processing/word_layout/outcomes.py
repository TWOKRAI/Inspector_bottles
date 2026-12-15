"""Purpose: Входы раскладки. Каждый путь привязан к своей роли и воплощению издателя."""

from __future__ import annotations

__all__ = ["JOB_CODES", "JobProgress", "Pending"]

import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from uuid import uuid4

from multiprocess_framework.modules.state_store_module.core.event_window import WindowCursor
from multiprocess_framework.modules.state_store_module.core.freshness import stamp

from .assembler import WordAssembler

JOB_CODES = {
    "job.unknown": "Неизвестен исход задания",
    "job.feedback_lost": "Потеряно подтверждение задания",
    "job.recovery_required": "Требуется сверка площадки",
}

# Группировка для readiness. В регистрах и в истории остаётся точная первопричина.
_JOB_CONDITIONS = {
    "operation.unknown": "job.unknown",
    "operation.timeout": "job.feedback_lost",
    "window.gap": "job.feedback_lost",
    "window.stale": "job.feedback_lost",
    "window.invalid": "job.recovery_required",
    "operation.interrupted": "job.recovery_required",
}


@dataclass(slots=True)
class Pending:
    op: str
    arm: str
    token: str
    deadline: float
    deadline_detail: str
    sent: bool = False
    cmd_seq: int | None = None
    accepted: bool = False


@dataclass(slots=True)
class _Migration:
    change_id: str
    arm: str
    old_token: str
    keys: tuple[str, ...]
    boundary: dict[str, int]
    phase: str = "draining"
    revision: str = ""


class JobProgress:
    """Работает под замком раскладки. Публикаций и обращений к прокси здесь нет."""

    def __init__(self, subject: str, timeouts: dict[str, tuple[float, float]]):
        self.subject = subject
        self._timeouts = timeouts
        self.owner = uuid4().hex
        self.rev = 0
        self.number = 0
        self.cursors = {role: WindowCursor() for role in ("transfer", "execution")}
        self._notified_epochs: dict[str, str | None] = {}
        self.headers: dict[str, dict] = {}
        self.pending: dict[str, Pending] = {}
        self._closed: OrderedDict[str, dict] = OrderedDict()
        self._late_evidence: dict[str, dict[str, dict]] = {}
        self.conflict: list[dict] = []
        self.late_outcomes: deque[dict] = deque(maxlen=128)
        self.late_outcome_rev = 0
        self.last_outcome = ""
        self._start_deadline = 0.0
        self._lost_admission = ""
        self.arm = ""
        self.token = ""  # nosec B105 — пустой идентификатор прогона
        self.paused = False
        self.blocked = False
        self.fault = ""
        self.fault_job = ""
        self.fault_detail = ""
        self.migration: _Migration | None = None
        self.return_batch: dict | None = None
        self.clearance = None
        self.recovery_binding = ""
        self.last_recovery_id = ""
        self._committed: tuple[str, str] | None = None

    @property
    def condition_code(self) -> str:
        return _JOB_CONDITIONS.get(self.fault, self.fault)

    def block(self, reason: str, key: str = "", *, detail: str = "") -> None:
        self.blocked = True
        if not self.fault:
            self.fault = reason
            self.fault_job = key or next(iter(self.pending), "")
            self.fault_detail = detail
            self.last_outcome = ""

    def level(self, now: float, assembler: WordAssembler | None = None) -> list[dict]:
        if self.migration:
            self._check_sources(now)
        if self.token and not self._both(now):
            self._lose_feedback(assembler)
        if self.arm and not self.blocked:
            if self._admitted(now):
                self._start_deadline = 0.0
                self._lost_admission = ""
            elif not self._start_deadline:
                # После потери допуска ready уже ложен. Оставить время на приход локального хука паузы.
                # Позднее оба участника могут закрыться. Сохраняем первый увиденный отказ.
                self._lost_admission = self._missing_confirmations(now)
                self._start_deadline = time.monotonic() + 2.0
            elif time.monotonic() >= self._start_deadline:
                detail = (
                    f"потерян допуск к выдаче заданий ({self._lost_admission})"
                    if self._lost_admission
                    else f"нет подтверждения пуска ({self._missing_confirmations(now)})"
                )
                self.block("operation.start_timeout", detail=detail)
        # После рестарта старое окно не даёт разрешения. Идентификатор нужен только
        # для привязки новых пустых окон, само удержание снимает отдельная сверка.
        if self.paused and self.fault and not self.pending and not self.migration:
            self.recovery_binding = self.recovery_binding or uuid4().hex
        else:
            self.recovery_binding = ""
        self.rev += 1
        return [
            dict(
                owner=self.owner,
                arm=self.arm,
                run_token=self.token,
                enabled=bool(self.token and not self.blocked),
                ready_for_jobs=self.ready(now),
                **({"recovery_binding": self.recovery_binding} if self.recovery_binding else {}),
                **({"clearance": dict(self.clearance)} if self.clearance and self.paused else {}),
                **({"return_batch": self.return_batch} if self.return_batch and self.ready(now) else {}),
                rev=self.rev,
                _fresh=stamp(self.rev, now, self.owner, 0.2),
            )
        ]

    def pause(self):
        if self.migration:
            self.block("operation.interrupted")
        if not self.paused:
            self.paused = True
            self.arm = self.token = ""  # nosec B105 — пустой идентификатор прогона
            self.headers.clear()

    def _both(self, now: float) -> bool:
        return all(
            role in self.headers and not self.source_changed(role) and 0 <= now - self.headers[role]["ts"] <= 0.4
            for role in self.cursors
        )

    def feedback_remaining(self, now: float) -> float:
        """Остаток допуска по более старому из подтверждённых окон."""
        if self.blocked or not self.token or not self._both(now):
            return 0.0
        return min(h["ts"] for h in self.headers.values()) + 0.4 - now

    def idle_sources(self, now: float) -> bool:
        return (
            not self.pending
            and self._both(now)
            and not any(
                h["arm"] or h["token"] or h["accepting"] or h["active"] or not h.get("pause_ready", True)
                for h in self.headers.values()
            )
        )

    def can_start(self, now: float) -> bool:
        return not self.blocked and not self.clearance and self.idle_sources(now)

    def resume(self, now: float):
        if not self.paused:
            return
        self.paused = False
        if not self.can_start(now):
            return
        self._new_arm()
        self.headers.clear()

    def _new_arm(self):
        self.arm = uuid4().hex
        self._lost_admission = ""
        self._start_deadline = time.monotonic() + 2.0

    def ready(self, now: float) -> bool:
        return self.migration is None and self._admitted(now)

    def can_forward(self, now: float, keys: set[str]) -> bool:
        """За время ответа PM следующий drain мог уже захватить эту партию."""
        migration = self.migration
        if migration and (migration.phase != "draining" or not keys.issubset(migration.keys)):
            return False
        return keys.issubset(self.pending) and self._admitted(now)

    def _confirms(self, header: dict) -> bool:
        return header["accepting"] and (header["arm"], header["token"]) == (self.arm, self.token)

    def _missing_confirmations(self, now: float) -> str:
        missing = []
        for role, name in (("transfer", "отправитель"), ("execution", "хаб")):
            header = self.headers.get(role)
            if not header or not 0 <= now - header["ts"] <= 0.4 or not self._confirms(header):
                missing.append(name)
        return " и ".join(missing) or "нет общего ключа запуска"

    def _admitted(self, now: float) -> bool:
        return (
            not self.blocked
            and bool(self.arm and self.token)
            and not self.paused
            and self._both(now)
            and all(self._confirms(h) for h in self.headers.values())
        )

    def allocate(self) -> str:
        if self.migration:
            raise RuntimeError("Выдача приостановлена для смены настроек")
        self.number += 1
        return f"{self.owner}-{self.number}"

    def reserve(self, key: str, op: str):
        if self.migration:
            raise RuntimeError("Резервирование приостановлено для смены настроек")
        queue_s, _ = self._timeouts[op]
        self.pending[key] = Pending(
            op, self.arm, self.token, time.monotonic() + queue_s, f"нет отправки за {queue_s:g} с"
        )

    def _check_sources(self, now: float) -> None:
        if not self._both(now):
            self.block("window.stale")

    def begin_migration(self, change_id: str, now: float) -> dict | None:
        """Закрыть выдачу, оставив в силе допуск для уже созданных резервов."""
        if type(change_id) is not str or not change_id.strip() or self.blocked or self.paused:
            return None
        if self.migration:
            self._check_sources(now)
            if self.blocked:
                return None
        if self.migration is None:
            if not self._admitted(now) or (self._committed and self._committed[0] == change_id):
                return None
            self.migration = _Migration(
                change_id, self.arm, self.token, tuple(self.pending), {role: c.rev for role, c in self.cursors.items()}
            )
        m = self.migration
        if m.change_id != change_id or m.phase != "draining":
            return None
        return dict(
            change_id=m.change_id,
            subject=self.subject,
            owner=self.owner,
            arm=m.arm,
            pending=list(m.keys),
            boundary=dict(m.boundary),
        )

    def migration_status(self, change_id: str, now: float) -> dict:
        """Обе публикации должны продвинуться с момента установки соответствующей границы."""
        m = self.migration
        if m is None and self._committed == (change_id, self.arm):
            return {
                "phase": "committed",
                "arm": self.arm,
                "drained": False,
                "paused": False,
                "ready": self.ready(now),
                "committed": self.ready(now),
                "released": self.ready(now),
            }
        if not m or change_id != m.change_id:
            return {"phase": "inactive", "drained": False, "paused": False, "ready": False}
        self._check_sources(now)
        sender = self.headers.get("transfer", {})
        executor = self.headers.get("execution", {})
        empty = (
            not self.blocked
            and not self.paused
            and not self.pending
            and all(c.rev > m.boundary[role] for role, c in self.cursors.items())
            and not any(h["active"] for h in self.headers.values())
            and sender.get("migration_id") == change_id
        )
        admitted = empty and self._admitted(now)
        if m.phase == "committed":
            # Локальное подтверждение сохраняет запрет allocate/reserve до общего решения.
            live = admitted and sender.get("migration_phase") == "committed"
            return dict(phase="committed", arm=self.arm, ready=live, committed=live, drained=False, paused=False)
        paused = (
            empty
            and executor.get("migration_id") == change_id
            and executor.get("migration_phase") == "paused"
            and not any(h["accepting"] for h in self.headers.values())
        )
        sealed = (
            paused
            and sender.get("migration_phase") == "paused"
            and all((h["arm"], h["token"]) == (m.arm, m.old_token) for h in self.headers.values())
        )
        return dict(
            phase="held" if self.blocked else m.phase,
            pending=list(self.pending),
            cursors={role: dict(epoch=c.epoch, rev=c.rev, last=c.last) for role, c in self.cursors.items()},
            drained=m.phase == "draining" and (sealed or (admitted and sender.get("migration_phase") == "draining")),
            paused=m.phase == "paused"
            and paused
            and self.can_start(now)
            and sender.get("migration_phase") in ("paused", "rearming"),
            ready=m.phase == "rearming" and admitted and sender.get("migration_phase") in ("rearming", "committed"),
            sender_committed=m.phase == "rearming" and admitted and sender.get("migration_phase") == "committed",
        )

    def advance_migration(self, change_id: str, phase: str, now: float, *, revision: str = "") -> bool:
        """Локальный протокол. Решение о фиксации передаёт координатор только после двух подтверждений."""
        status = self.migration_status(change_id, now)
        m = self.migration
        if status["phase"] == "committed" and m is None:
            return phase == "committed" and status["ready"]
        if not m or change_id != m.change_id or self.blocked or self.paused:
            return False
        if m.phase == phase and phase != "committed":
            return True
        sender = self.headers["transfer"].get("migration_phase")
        if phase == "paused" and status["drained"] and sender == "paused":
            self.arm = self.token = ""  # nosec B105 — пустой уровень для обоих читателей
        elif phase == "rearming" and status["paused"]:
            self._new_arm()
        elif phase == "sealed" and status["ready"] and sender == "committed":
            if m.phase == "committed":
                return revision == m.revision
            m.revision = revision
            m.phase = "committed"
            return True
        elif phase == "committed" and m.phase == "committed" and status["ready"] and sender == "committed":
            self._committed = (m.change_id, self.arm)
            self.migration = None
            return True
        else:
            return False
        m.boundary = {role: c.rev for role, c in self.cursors.items()}
        m.phase = phase
        return True

    def expire(self, assembler: WordAssembler | None, now: float) -> bool:
        expired = [k for k, p in self.pending.items() if now >= p.deadline]
        if expired and assembler is not None:
            self._hold_keys(assembler, expired, "operation.timeout")
        return bool(expired)

    def reader_failed(self, assembler: WordAssembler | None, reason: str) -> None:
        """Без читателя нет ни доказательства исхода, ни следующего такта проверки сроков."""
        self.block(reason)
        self.headers.clear()
        if assembler is not None:
            self._hold_keys(assembler, list(self.pending), reason)

    def _hold_keys(self, assembler, keys, reason):
        for key in keys:
            p = self.pending.pop(key)
            detail = p.deadline_detail if reason == "operation.timeout" else ""
            self.block(reason, key, detail=detail)
            assembler.finish(key, "unknown")
            self._remember(
                dict(
                    job_id=key,
                    subject=self.subject,
                    owner=self.owner,
                    arm=p.arm,
                    run_token=p.token,
                    op=p.op,
                    cmd_seq=p.cmd_seq,
                    reason_code=reason,
                ),
                "unknown",
                detail=detail,
            )

    def _remember(self, event: dict, stage: str, *, detail: str = "") -> None:
        key = event["job_id"]
        reason = detail or event.get("reason_code", "")
        # Отмена соседей при остановке не должна скрывать первый неопределённый исход.
        if not self.fault or key == self.fault_job:
            self.last_outcome = f"{key} {stage}" + (f": {reason}" if reason else "")
        self._closed[key] = dict(event, stage=stage)
        # По одному окну на каждый источник. История не растёт вместе с партией.
        if len(self._closed) > 128:
            evicted, _ = self._closed.popitem(last=False)
            self._late_evidence.pop(evicted, None)

    def _check_late(self, role: str, event: dict, assembler: WordAssembler | None) -> None:
        key = event["job_id"]
        prev = self._closed.get(key)
        if prev is None or any(prev[k] != event.get(k) for k in ("owner", "arm", "run_token", "subject", "op")):
            return
        stage = event["stage"]
        if prev["stage"] == "unknown":
            # Сведения для сверки. Поздний итог не освобождает площадку и не заменяет первопричину.
            if role == "execution" and stage in ("done", "cancelled", "refused"):
                if stage == "done" and event["op"] == "enqueue_job":
                    seq = event.get("cmd_seq")
                    if type(seq) is not int or seq <= 0 or prev.get("cmd_seq") not in (None, seq):
                        return
                if stage != "done" and (not event.get("reason_code") or prev.get("cmd_seq") is not None):
                    return
                proof = {k: event[k] for k in ("job_id", "op", "stage", "cmd_seq", "reason_code") if k in event}
                evidence = self._late_evidence.setdefault(key, {})
                if proof != evidence.get(stage):
                    evidence[stage] = proof
                    self.late_outcomes.append(proof)
                    self.late_outcome_rev += 1
                    if self.last_recovery_id and stage == "done":
                        self.block("operation.unknown", key)
                        self.last_outcome = f"{key} unknown: late DONE"
            return
        if stage in ("unknown", "queued"):
            return
        if prev["stage"] == stage or (prev["stage"] == "done" and stage == "sent"):
            if prev.get("cmd_seq") == event.get("cmd_seq"):
                return
        if not self.conflict:
            self.conflict = [prev, dict(event)]
            self.block("operation.conflict", key)
            if self.fault_job == key:
                self.last_outcome = f"{key} unknown: {prev['stage']} / {stage}"
        if assembler is not None:
            assembler.dispute(key)

    def note_publication(self, role: str, value: object) -> None:
        """Дельта не подтверждает исполнение. Даже краткая смена источника необратима."""
        epoch = None
        if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
            epoch = value[0].get("epoch")
        expected = self.cursors[role].epoch or epoch
        if type(epoch) is not str or not epoch or self._notified_epochs.setdefault(role, expected) != epoch:
            self._notified_epochs[role] = None

    def source_changed(self, role: str) -> bool:
        return role in self._notified_epochs and self._notified_epochs[role] is None

    def _read_window(self, cursor: WindowCursor, role: str, value: list | None, now: float) -> tuple[list[dict], bool]:
        if self.migration:
            self._check_sources(now)
        if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
            raise ValueError("invalid level")
        snap = value[0]
        self.note_publication(role, value)
        if self.source_changed(role):
            if not (
                self.paused
                and self.fault
                and not self.pending
                and self.recovery_binding
                and snap.get("recovery_binding") == self.recovery_binding
                and snap.get("owner") == self.owner
                and snap.get("arm") == snap.get("run_token") == ""
                and snap.get("accepting") is False
                and snap.get("active") == []
            ):
                raise ValueError("publisher changed")
            cursor.epoch, cursor.rev, cursor.last = "", 0, 0
        prev = cursor.rev
        events, gap = cursor.read(value, now, cursor.epoch or snap["epoch"])
        self._notified_epochs[role] = cursor.epoch
        if prev == cursor.rev:
            return [], False
        if (
            snap["_fresh"]["tick_sec"] != 0.2
            or snap["owner"] != self.owner
            or type(snap["accepting"]) is not bool
            or not isinstance(snap["active"], list)
            or type(snap["run_token"]) is not str
            or type(snap["arm"]) is not str
        ):
            raise ValueError("invalid source")
        m = self.migration
        if m and m.phase != "draining" and snap["active"]:
            self.block("operation.conflict")
        if m and m.phase == "rearming" and (snap["run_token"] == m.old_token or snap["arm"] == m.arm):
            self.block("operation.revoked")
        self.headers[role] = dict(
            ts=snap["_fresh"]["src_ts"],
            arm=snap["arm"],
            token=snap["run_token"],
            accepting=snap["accepting"],
            active=bool(snap["active"]),
            pause_ready=snap.get("pause_ready", True) is True,
            probe=snap.get("clearance_probe"),
            recovery_id=snap.get("recovery_id"),
            last_recovery_id=snap.get("last_recovery_id"),
            migration_id=snap.get("migration_id"),
            migration_phase=snap.get("migration_phase"),
        )
        self._confirm_token(now)
        return events, gap

    def _confirm_token(self, now: float) -> None:
        if self.arm and self._both(now):
            tokens = {h["token"] for h in self.headers.values() if h["arm"] == self.arm and h["token"]}
            if len(tokens) == 1 and all(h["arm"] == self.arm and h["token"] in tokens for h in self.headers.values()):
                token = tokens.pop()
                if self.token and token != self.token:
                    raise ValueError("token changed")
                self.token = token

    def _apply_event(self, role: str, e: dict, assembler: WordAssembler | None, *, from_active: bool = False) -> None:
        key = e["job_id"]
        pending = self.pending.get(key)
        if pending is None:
            self._check_late(role, e, assembler)
            return
        if (e["subject"], e["op"], e["owner"], e["arm"], e["run_token"]) != (
            self.subject,
            pending.op,
            self.owner,
            pending.arm,
            pending.token,
        ):
            raise ValueError("wrong identity")
        stage = e["stage"]
        if stage == "queued":
            pending.accepted = True
            return
        if role == "transfer" and stage in ("sent", "done"):
            raise ValueError("no execution evidence")
        if stage in ("sent", "done") and pending.op == "enqueue_job":
            seq = e.get("cmd_seq")
            if type(seq) is not int or seq <= 0 or pending.cmd_seq not in (None, seq):
                raise ValueError("unconfirmed command sequence")
            pending.cmd_seq = seq
        if stage == "sent":
            if not pending.sent:
                pending.sent = True
                queue_s, outcome_s = self._timeouts[pending.op]
                if from_active:
                    pending.deadline_detail = f"время отправки неизвестно, срок от резерва {queue_s:g} с"
                else:
                    pending.deadline = time.monotonic() + outcome_s
                    pending.deadline_detail = f"нет итога за {outcome_s:g} с"
            return
        self._finish_event(role, e, pending, assembler)

    def _finish_event(self, role: str, e: dict, pending: Pending, assembler: WordAssembler | None) -> None:
        key, stage = e["job_id"], e["stage"]
        if stage not in ("done", "refused", "cancelled", "unknown", "dropped") or assembler is None:
            raise ValueError("invalid terminal")
        if stage != "done" and not e.get("reason_code"):
            raise ValueError("missing reason")
        if role == "execution" and stage == "dropped":
            raise ValueError("invalid source for drop")
        if role == "transfer" and (pending.accepted or pending.sent):
            return
        if pending.sent and stage not in ("done", "unknown"):
            stage = "unknown"
        if stage == "unknown":
            self.block("operation.unknown", key)
        if not assembler.finish(key, stage):
            raise ValueError("slot unavailable")
        self._remember(dict(e, cmd_seq=pending.cmd_seq) if pending.cmd_seq is not None else e, stage)
        del self.pending[key]

    def _gap(self, role, active, assembler):
        if role == "execution":
            # Статус sent подтверждает возможный эффект, но время отправки уже неизвестно.
            proven = set()
            for item in active:
                key = item["job_id"]
                p = self.pending.get(key)
                if p is None or key in proven or item["stage"] not in ("sent", "queued"):
                    raise ValueError("invalid active operation")
                if p.sent and item["stage"] != "sent":
                    raise ValueError("operation regressed")
                self._apply_event(role, item, assembler, from_active=True)
                proven.add(key)
        else:
            proven = {k for k, p in self.pending.items() if p.accepted or p.sent}
        self._hold_keys(assembler, [key for key in self.pending if key not in proven], "window.gap")

    def _lose_feedback(self, assembler: WordAssembler | None) -> None:
        self.block("window.stale")
        if assembler is not None:
            self._hold_keys(assembler, list(self.pending), "window.stale")

    def receive_snapshot(self, windows: dict[str, list | None], assembler: WordAssembler | None, now: float) -> None:
        """Истёкший допуск не возобновляется, но финалы в полученном снимке ещё доказуемы."""
        expired = bool(self.token) and not self._both(now)
        # Факты исполнения имеют приоритет над пропуском в окне передачи.
        for role in ("execution", "transfer"):
            if role in windows or self.source_changed(role):
                self.receive(role, windows.get(role), assembler, now)
        if expired:
            self._lose_feedback(assembler)

    def receive(self, role: str, value: list | None, assembler: WordAssembler | None, now: float):
        """Старый заголовок никогда не переносит задание на следующий запуск."""
        try:
            cursor = replace(self.cursors[role])
            events, gap = self._read_window(cursor, role, value, now)
            for event in events:
                self._apply_event(role, event, assembler)
            if gap and assembler is not None:
                self._gap(role, value[0]["active"], assembler)
            self.cursors[role] = cursor
        except (ValueError, TypeError, KeyError):
            self.reader_failed(assembler, "window.invalid")
