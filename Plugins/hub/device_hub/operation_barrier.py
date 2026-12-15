"""Purpose: Подтверждение прохода принятых команд маршрута при смене настроек в работе."""

from __future__ import annotations

import math
import threading
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from multiprocess_framework.modules.process_module.plugins.base import PluginContext

__all__ = ["DEVICE_IO", "OperationBarrier"]

DEVICE_IO = "device_io"


class OperationBarrier:
    """Одна обычная запись на объединении ключей. Создаёт супервизор после закрытия входа.

    Ожидающий барьер снимается штатным STOP. У уже взятой записи нет такой гарантии,
    поэтому владелец перехода вызывает cancel() при STOP и отдельно проверяет выход тика.
    """

    def __init__(self, ctx: PluginContext, subjects: tuple[str, ...], deadline: float) -> None:
        self._ctx = ctx
        self._deadline = deadline
        self._lock = threading.Lock()
        self._confirmed = False
        self._reason = ""
        if (
            not isinstance(subjects, tuple)
            or not subjects
            or any(type(key) is not str or not key or key.strip() != key for key in subjects)
            or type(deadline) not in (int, float)
            or not math.isfinite(deadline)
        ):
            self._reject("operation.invalid_barrier")
            return

        marker = object()

        def reply(result: object) -> None:
            if result is not marker:
                error = result.get("error") if isinstance(result, dict) else None
                self._reject(error if isinstance(error, str) and error else "operation.invalid_reply")
                return
            with self._lock:
                if not self._reason:
                    self._confirmed = True

        try:
            manager = ctx.services.executor_manager
            self._executor = manager.get(DEVICE_IO)
            if self._executor is None or manager.is_executor_thread(DEVICE_IO):
                self._reject("operation.executor_unavailable")
                return
            # Вложенный submit может исполниться на месте. Для барьера нужен проход очереди.
            if self.poll() is None and self._executor.submit(lambda: marker, frozenset(subjects), reply) is not True:
                self._reject("operation.not_queued")
        except Exception as exc:  # no-health: отказ и причина передаются владельцу перехода через poll и reason
            self._reject(f"operation.submit_failed: {type(exc).__name__}")

    def _reject(self, reason: str) -> None:
        with self._lock:
            self._reason = self._reason or reason

    @property
    def reason(self) -> str:
        """Первая причина отказа для отчёта супервизора."""
        with self._lock:
            return self._reason

    def cancel(self) -> None:
        """Запретить продолжение, включая поздний ответ. Чужие команды остаются в очереди."""
        self._reject("operation.stopped")

    def poll(self) -> bool | None:
        """Вернуть None до ответа, True при подтверждении или False после отказа."""
        if self.reason:
            return False
        try:
            if self._ctx.services.executor_manager.get(DEVICE_IO) is not self._executor:
                self._reject("operation.executor_replaced")
            elif self._ctx.run_requested is not True or self._executor.held:
                self.cancel()
        except Exception as exc:  # no-health: потеря исполнителя завершает барьер с явным отказом
            self._reject(f"operation.executor_unavailable: {type(exc).__name__}")
        with self._lock:
            if monotonic() >= self._deadline:
                self._reason = self._reason or "operation.timeout"
            if self._reason:
                return False
            return True if self._confirmed else None
