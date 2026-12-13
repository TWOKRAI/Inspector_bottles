"""Входы раскладки. Каждый путь привязан к своей роли и воплощению издателя."""

from __future__ import annotations

import time
from dataclasses import dataclass
from uuid import uuid4

from multiprocess_framework.modules.state_store_module.core.event_window import WindowCursor
from multiprocess_framework.modules.state_store_module.core.freshness import stamp

from .assembler import WordAssembler


@dataclass(slots=True)
class Pending:
    op: str
    arm: str
    token: str
    deadline: float
    sent: bool = False
    cmd_seq: int | None = None


class JobProgress:
    """Работает под замком раскладки. Публикаций и обращений к прокси здесь нет."""

    def __init__(self, subject: str):
        self.subject = subject
        self.owner = uuid4().hex
        self.rev = 0
        self.number = 0
        self.cursors = {role: WindowCursor() for role in ("transfer", "execution")}
        self.headers: dict[str, dict] = {}
        self.pending: dict[str, Pending] = {}
        self.arm = ""
        self.token = ""  # nosec B105 — пустой идентификатор прогона
        self.paused = False
        self.blocked = False
        self.fault = ""
        self.fault_job = ""

    def block(self, reason: str, key: str = "") -> None:
        self.blocked = True
        if not self.fault:
            self.fault = reason
            self.fault_job = key

    def level(self, now: float) -> list[dict]:
        if self.token and not self._both(now):
            self.block("window.stale")
        self.rev += 1
        return [
            dict(
                owner=self.owner,
                arm=self.arm,
                run_token=self.token,
                enabled=bool(self.token and not self.blocked),
                rev=self.rev,
                _fresh=stamp(self.rev, now, self.owner, 0.2),
            )
        ]

    def pause(self):
        if not self.paused:
            self.paused = True
            self.arm = self.token = ""  # nosec B105 — пустой идентификатор прогона
            self.headers.clear()

    def _both(self, now: float) -> bool:
        return len(self.headers) == 2 and all(0 <= now - h["ts"] <= 0.4 for h in self.headers.values())

    def resume(self, now: float):
        if not self.paused:
            return
        self.paused = False
        if (
            self.blocked
            or self.pending
            or not self._both(now)
            or any(h["arm"] or h["token"] or h["accepting"] or h["active"] for h in self.headers.values())
        ):
            return
        self.arm = uuid4().hex
        self.headers.clear()

    def ready(self, now: float) -> bool:
        return (
            not self.blocked
            and bool(self.arm and self.token)
            and not self.paused
            and self._both(now)
            and all(h["accepting"] and (h["arm"], h["token"]) == (self.arm, self.token) for h in self.headers.values())
        )

    def allocate(self) -> str:
        self.number += 1
        return f"{self.owner}-{self.number}"

    def reserve(self, key: str, op: str):
        self.pending[key] = Pending(op, self.arm, self.token, time.monotonic() + 60)

    def expire(self, assembler: WordAssembler | None, now: float) -> bool:
        expired = [k for k, p in self.pending.items() if now >= p.deadline]
        if expired and assembler is not None:
            self.block("operation.timeout", expired[0])
            for key in expired:
                assembler.finish(key, "unknown")
                del self.pending[key]
        return bool(expired)

    def receive(self, role: str, value: list, assembler: WordAssembler | None, now: float):
        """Старый заголовок никогда не переносит задание на следующий запуск."""
        try:
            cursor = self.cursors[role]
            if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
                raise ValueError("invalid level")
            snap = value[0]
            prev = cursor.rev
            events, gap = cursor.read(value, now, cursor.epoch or snap["epoch"])
            if prev == cursor.rev:
                return
            if (
                gap
                or snap["_fresh"]["tick_sec"] != 0.2
                or snap["owner"] != self.owner
                or type(snap["accepting"]) is not bool
                or not isinstance(snap["active"], list)
                or type(snap["run_token"]) is not str
                or type(snap["arm"]) is not str
            ):
                raise ValueError("invalid source")
            self.headers[role] = dict(
                ts=snap["_fresh"]["src_ts"],
                arm=snap["arm"],
                token=snap["run_token"],
                accepting=snap["accepting"],
                active=bool(snap["active"]),
            )
            if self.arm and self._both(now):
                tokens = {h["token"] for h in self.headers.values() if h["arm"] == self.arm and h["token"]}
                if len(tokens) == 1 and all(
                    h["arm"] == self.arm and h["token"] in tokens for h in self.headers.values()
                ):
                    token = tokens.pop()
                    if self.token and token != self.token:
                        raise ValueError("token changed")
                    self.token = token
            for e in events:
                key = e["job_id"]
                pending = self.pending.get(key)
                if pending is None:
                    continue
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
                    continue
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
                        pending.deadline = time.monotonic() + 10
                    continue
                if stage not in ("done", "refused", "cancelled", "unknown", "dropped") or assembler is None:
                    raise ValueError("invalid terminal")
                if stage != "done" and not e.get("reason_code"):
                    raise ValueError("missing reason")
                if role == "execution" and stage == "dropped":
                    raise ValueError("invalid source for drop")
                if pending.sent and stage not in ("done", "unknown"):
                    stage = "unknown"
                if stage == "unknown":
                    self.block("operation.unknown", key)
                if not assembler.finish(key, stage):
                    raise ValueError("slot unavailable")
                del self.pending[key]
        except (ValueError, TypeError, KeyError):
            self.block("window.invalid", next(iter(self.pending), ""))
            self.headers.clear()
            if assembler is not None:
                for key in self.pending:
                    assembler.finish(key, "unknown")
                self.pending.clear()
