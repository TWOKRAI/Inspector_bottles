"""Сверка уровня владельца операции. Состояние принадлежит одному читателю под его замком."""

from __future__ import annotations

from dataclasses import dataclass

from multiprocess_framework.modules.state_store_module.core.freshness import classify


@dataclass(slots=True)
class OperationGate:
    """Сохранённое значение работающей линии не даёт прав новому читателю."""

    owner: str = ""
    rev: int = 0
    arm: str = ""
    token: str = ""
    seen_at: float = 0.0
    blocked: bool = True

    def close(self) -> None:
        self.blocked = True

    def observe(self, value: object, now: float, *, paused: bool) -> bool:
        if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
            self.close()
            return False
        state = value[0]
        owner, rev, arm, token, enabled = (state.get(k) for k in ("owner", "rev", "arm", "run_token", "enabled"))
        if (
            type(owner) is not str
            or not owner
            or type(rev) is not int
            or rev <= 0
            or type(enabled) is not bool
            or type(arm) is not str
            or type(token) is not str
            or classify(state, now, owner) != "fresh"
        ):
            self.close()
            return False
        stamp = state["_fresh"]
        if (
            stamp["tick_sec"] != 0.2
            or stamp["src_ts"] > now
            or type(stamp["seq"]) is not int
            or stamp["seq"] != rev
            or (self.owner and self.owner != owner)
            or rev < self.rev
        ):
            self.close()
            return False
        if rev == self.rev and (self.seen_at != stamp["src_ts"] or (arm, token) != (self.arm, self.token)):
            self.close()
            return False
        if paused:
            if enabled or arm or token or rev <= self.rev:
                return False
            self.owner = owner
            self.blocked = False
        elif (
            self.blocked
            or not self.owner
            or not enabled
            or not token
            or not arm
            or (self.arm and (arm, token) != (self.arm, self.token))
            or now - self.seen_at > 0.4
        ):
            self.close()
            return False
        self.rev, self.arm, self.token, self.seen_at = rev, arm, token, stamp["src_ts"]
        return not paused and not self.blocked
