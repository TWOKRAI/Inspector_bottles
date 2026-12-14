"""Purpose: Сверка уровня владельца операции. Состояние принадлежит одному читателю под его замком."""

from __future__ import annotations

__all__ = ["OperationGate", "ordered_key_number"]

from dataclasses import dataclass
from uuid import uuid4

from multiprocess_framework.modules.state_store_module.core.freshness import classify


def ordered_key_number(key: object, owner: str) -> int | None:
    """Номер последовательного задания одного владельца, общий для отправителя и допуска."""
    if not owner or type(key) is not str or len(key) > 128:
        return None
    prefix, _, n = key.rpartition("-")
    if prefix != owner or not n.isascii() or not n.isdecimal() or n.startswith("0"):
        return None
    return int(n)


@dataclass(slots=True)
class OperationGate:
    """Сохранённое значение работающей линии не даёт прав новому читателю."""

    owner: str = ""
    rev: int = 0
    arm: str = ""
    token: str = ""
    seen_at: float = 0.0
    blocked: bool = True
    accepting: bool = False
    _level: tuple = ()
    _previous_arm: str = ""

    def close(self) -> None:
        self.blocked = True
        self.accepting = False

    def observe(
        self, value: object, now: float, *, paused: bool, issuer: bool = False, proposal: str | None = None
    ) -> bool:
        """Издатель предлагает токен, отправитель отражает его только для той же метки запуска.

        Пустой уровень перед новым arm и ожидание подтверждения токена допустимы
        только до открытия. При повторном чтении срок остаётся исходным.
        """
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
            or classify(state, now, self.owner or owner) != "fresh"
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
        level = (arm, token, enabled, stamp["src_ts"])
        if rev == self.rev and level != self._level:
            self.close()
            return False
        if paused:
            if enabled or arm or token:
                return False
            if rev <= self.rev:
                return False
            self._previous_arm = self.arm or self._previous_arm
            self.arm = self.token = ""  # nosec B105
            self.owner = owner
            self.blocked = False
            self.accepting = False
        elif (
            self.blocked
            or not self.owner
            or bool(token) != enabled
            or (enabled and not arm)
            or (arm and arm == self._previous_arm)
            or (self.arm and arm != self.arm)
            or (self.accepting and not enabled)
            or now - self.seen_at > 0.4
        ):
            self.close()
            return False
        elif arm:
            self.arm = arm
            if issuer:
                if not self.token:
                    self.token = uuid4().hex
            elif proposal is not None:
                if self.token and self.token != proposal:
                    self.close()
                    return False
                self.token = proposal
            elif not self.token:
                self.token = token
            if enabled and self.token != token:
                self.close()
                return False
            self.accepting = enabled
        self.rev, self.seen_at, self._level = rev, stamp["src_ts"], level
        return self.accepting

    def valid(self, now: float) -> bool:
        return self.accepting and not self.blocked and 0 <= now - self.seen_at <= 0.4
