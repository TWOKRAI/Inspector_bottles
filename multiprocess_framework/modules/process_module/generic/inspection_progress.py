"""H12. Bounded confirmation of ordered, one-result-per-frame inspection streams."""

from __future__ import annotations

from collections.abc import Callable


class InspectionProgress:
    """One writer (PipelineExecutor), snapshots by readiness worker. O(number of sources).

    A missing sequence, duplicate, reordered frame or process replacement breaks the
    contiguous prefix. Do not repair it from a later successful result or a count.
    """

    def __init__(self, sources: list[str], confirms: Callable[[dict], bool], *, commits=None, epochs=None) -> None:
        self._positions: dict[str, tuple[str, int] | None] = dict.fromkeys(sources)
        self._confirms = confirms
        self._commits = commits
        self._epochs = epochs
        self._error = ""

    @property
    def error(self) -> str:
        return self._error or (self._commits.error if self._commits is not None else "")

    def fail(self, reason: str) -> None:
        self._error = self._error or reason

    def begin(self, items: list[dict]) -> list[tuple] | None:
        """Validate before entering a terminal with side effects. One batch at a time."""
        if self.error:
            return None
        pending = {}
        keys = []
        for item in items:
            key = item.get("inspection_key") if isinstance(item, dict) else None
            if not isinstance(key, (list, tuple)) or len(key) != 3:
                self._error = "missing_identity"
                return None
            name, epoch, seq = key
            if (
                not isinstance(name, str)
                or name not in self._positions
                or not isinstance(epoch, str)
                or not epoch
                or type(seq) is not int
            ):
                self._error = "invalid_identity"
                return None
            old = pending.get(name, self._positions[name])
            if self._epochs is not None and self._epochs.get(name) != epoch:
                self.fail("unexpected_source_epoch")
                return None
            if (old is None and seq != 1) or (old is not None and old != (epoch, seq - 1)):
                self._error = "non_contiguous_sequence"
                return None
            pending[name] = (epoch, seq)
            keys.append((name, epoch, seq))
        return keys

    def complete(self, keys: list[tuple], items: list[dict]) -> None:
        if len(keys) != len(items):
            self.fail("result_count")
            return
        for key, item in zip(keys, items, strict=True):
            name, epoch, seq = key
            try:
                result_key = item["inspection_key"]
                valid = (
                    isinstance(result_key, (list, tuple))
                    and tuple(result_key) == key
                    and type(result_key[2]) is int
                    and self._confirms(item) is True
                )
            except Exception:
                valid = False
            if not valid:
                self._error = "invalid_result"
                return
            self._positions[name] = (epoch, seq)

    def snapshot(self) -> dict:
        positions = self._positions.copy()
        details = {}
        if self._commits is not None:
            # Copy the computed prefix first. Every earlier side effect has
            # already been submitted and is either durable or in this snapshot.
            status = self._commits.snapshot()
            for name, epoch, seq in status.pop("pending_keys"):
                current = positions.get(name)
                if current and current[0] == epoch and current[1] >= seq:
                    positions[name] = (epoch, seq - 1) if seq > 1 else None
            details = {"pressure": status["pressure"], "error": status["error"], "commits": status}
        if self._epochs is not None:
            details["expected_epochs"] = self._epochs.copy()
        return {**details, "positions": positions, "error": self._error or details.get("error", "")}
