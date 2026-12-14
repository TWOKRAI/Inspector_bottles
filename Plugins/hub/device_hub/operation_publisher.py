"""Purpose: Согласование запуска и публикация результатов одного исполнителя без ожидания его tick."""

from __future__ import annotations

__all__ = ["OperationPublisher"]

import threading
import time

from Services.device_hub.kinds import validate_operation_bindings
from Services.device_hub.operation_gate import OperationGate


class OperationPublisher:
    """Один писатель на маршрут. Пауза синхронно отзывает допуск даже во время чтения IPC."""

    # Две попытки чтения по 80 мс укладываются в один период. Срок свежести хранит OperationGate.
    READ_TIMEOUT = 0.08
    PERIOD = 2 * READ_TIMEOUT

    @classmethod
    def for_routes(cls, routes, manager, ctx):
        """Разнести плановые чтения владельцев по периоду. Остановка отзывается сразу."""
        routes = tuple(routes)
        validate_operation_bindings(routes)
        return {
            route["subject"]: cls(route, manager, ctx, phase=cls.PERIOD * i / len(routes))
            for i, route in enumerate(routes)
        }

    def __init__(self, route, manager, ctx, *, phase=0.0):
        self.route = dict(route)
        self._phase = phase
        self._manager = manager
        self._ctx = ctx
        self._gate = OperationGate()
        self._driver = None
        # Участник запуска остаётся обязательным и после обрыва, отзыва или замены в реестре.
        self._participant = None
        self._paused = False
        self._closed = False
        self._generation = 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._until = 0.0

    def stop(self, *, permanent=False):
        with self._lock:
            self._closed |= permanent
            self._paused = True
            self._generation += 1
            self._gate.close()
            if self._driver is not None:
                self._driver.close_operations("operation.shutdown" if permanent else "operation.pause")
        self._wake.set()

    def resume(self):
        with self._lock:
            if self._paused and not self._closed and self._participant is None:
                self._generation += 1
                self._paused = False
        self._wake.set()

    def confirm_pause(self, result, deadline):
        """Проверить того же исполнителя. Физическое прекращение движения проверяется отдельно."""
        with self._lock:
            driver = self._participant
            if driver is None:
                return True
            if (
                not self._paused
                or not result
                or result.get("status") != "ok"
                or not driver.is_connected
                or not driver.operations_quiescent()
                or self._manager.get_driver(self.route["subject"]) is not driver
                or time.monotonic() > deadline
            ):
                return False
            self._participant = None
            return True

    def run(self, stop_event, pause_event):
        failure = None
        try:
            while not stop_event.is_set() and not self._closed:
                self._wake.clear()
                # Срок рассчитывается до IPC. Если чтение заняло весь период, следующий
                # запрос начинается сразу. Накопившиеся такты не воспроизводятся.
                start = time.perf_counter()
                next_tick = start + self.PERIOD - ((start - self._phase) % self.PERIOD)
                self.publish_once()
                self._wake.wait(max(0.0, next_tick - time.perf_counter()))
        except Exception as exc:
            failure = exc
        finally:
            self.stop(permanent=True)
        if failure is not None:
            self._ctx.health.report_error(
                failure, context="device_hub.operation_publisher", device_id=self.route["subject"]
            )

    def _read_owner(self, proxy, generation):
        # При пропуске ответа можно повторить только чтение в остатке текущего периода.
        # Ни попытка, ни старый уровень не продлевают разрешение.
        deadline = time.perf_counter() + self.PERIOD
        value = proxy.get(self.route["owner"], None, refresh=True, timeout=self.READ_TIMEOUT)
        if value is None:
            with self._lock:
                if self._closed or generation != self._generation:
                    return
                retry = not self._paused and not self._gate.blocked and bool(self._gate.owner)
            remaining = deadline - time.perf_counter()
            if retry and remaining > 0:
                value = proxy.get(self.route["owner"], None, refresh=True, timeout=min(remaining, self.READ_TIMEOUT))
        return value

    def _sync_admission(self, driver, connected, value, now):
        """Вызывается под замком издателя. Срок разрешения задаёт ревизия владельца."""
        gate = self._gate
        previous = gate.rev
        if value is not None:
            gate.observe(value, now, paused=self._paused, issuer=True)
        if not connected or now - gate.seen_at > 0.4:
            gate.close()
        if not gate.owner:
            return
        if gate.valid(now):
            if previous != gate.rev:
                self._until = time.monotonic() + max(0.0, gate.seen_at + 0.4 - now)
            if not driver.open_operations(gate.owner, gate.arm, gate.token, self._until):
                gate.close()
            else:
                self._participant = driver
        if gate.blocked:
            driver.close_operations("operation.revoked")

    def publish_once(self):
        generation = self._generation
        proxy = self._ctx.state_proxy
        value = self._read_owner(proxy, generation)
        driver = self._manager.get_driver(self.route["subject"])
        connected = driver is not None and driver.is_connected
        with self._lock:
            if self._closed or generation != self._generation:
                return
            gate = self._gate
            if self._driver is not driver:
                if self._driver is not None:
                    self._driver.close_operations("operation.replaced")
                    gate.close()
                self._driver = driver
            if driver is None:
                return
            now = time.time()
            self._sync_admission(driver, connected, value, now)
            if not gate.owner:
                return
            snapshot = driver.operation_snapshot(now)
            if snapshot is None:
                raise RuntimeError("Устройство не объявило отложенные операции")
            # При паузе факты сохраняют исходные ключи. Заголовок отражает текущее согласование.
            header = snapshot[0]
            # Пустая очередь на отключённом драйвере ещё не подтверждает границу паузы.
            header["pause_ready"] = not gate.blocked and not gate.arm and self._participant is None
            if not gate.accepting:
                header.update(owner=gate.owner, arm=gate.arm, run_token=gate.token, accepting=False)
            if self._manager.get_driver(self.route["subject"]) is not driver:
                gate.close()
                driver.close_operations("operation.replaced")
                return
        proxy.set(self.route["execution"], snapshot)
