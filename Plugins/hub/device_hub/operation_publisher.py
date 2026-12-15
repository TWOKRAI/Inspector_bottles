"""Purpose: Согласование запуска и публикация результатов одного исполнителя без ожидания его tick."""

from __future__ import annotations

__all__ = ["OperationPublisher"]

import threading
import time

from Services.device_hub.kinds import validate_operation_bindings
from Services.device_hub.operation_gate import OperationGate
from .clearance import Clearance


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
        self.audit = None
        self.reconfirm_stop = None
        self._await_connection = False
        self._clearance = None
        self._paused = False
        self._closed = False
        self._generation = 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._until = 0.0
        self._migration = ""
        self._await_arm = ""

    def stop(self, *, permanent=False):
        with self._lock:
            self._closed |= permanent
            self._await_connection = False
            self._clearance = None
            self._migration = ""
            self._await_arm = ""
            self._paused = True
            self._generation += 1
            self._gate.close()
            if self._driver is not None:
                self._driver.close_operations("operation.shutdown" if permanent else "operation.pause")
        self._wake.set()

    def pause_migration(self, change_id):
        """Локальный запрет после опустошения, без очистки очереди, сброса epoch и замены издателя."""
        with self._lock:
            driver = self._driver
            if (
                self._closed
                or self._paused
                or not change_id
                or self._migration
                or driver is None
                or self._participant is not driver
                or not self._gate.valid(time.time())
            ):
                return False
            writer = driver.operations
            with writer.lock:
                if not writer.current or not writer.ledger.drained() or not writer.ledger.draining:
                    return False
                writer.close("operation.migration")
            self._migration = change_id
            self._participant = None
            self._generation += 1
            self._gate.close()
            self._paused = True
        self._wake.set()
        return True

    def rebind(self, change, driver):
        """Подтвердить только штатную замену. Старое чтение IPC не откроет новый экземпляр."""
        with self._lock:
            if (
                self._closed
                or not self._paused
                or self._participant is not None
                or (self._driver is not change.previous and self._driver is not driver)
                or change.subject != self.route["subject"]
                or self._manager.get_driver(change.subject) is not driver
                or driver.operations.ledger is not change.previous.operations.ledger
            ):
                return False
            self._driver = driver
            # Нужна свежая публикация пустого уровня уже на новом соединении.
            self._gate.close()
            self._generation += 1
        self._wake.set()
        return True

    def _empty_level(self, change_id):
        gate = self._gate
        return bool(
            change_id
            and self._migration == change_id
            and not gate.blocked
            and not gate.arm
            and not gate.token
            and 0 <= time.time() - gate.seen_at <= 0.4
        )

    def migration_ready(self, change_id):
        with self._lock:
            return self._empty_level(change_id)

    def resume_migration(self, change_id):
        with self._lock:
            if not self._empty_level(change_id):
                return False
            # До нового arm раскладка по-прежнему проверяет пустое окно именно этой смены.
            self._await_arm = change_id
            self._migration = ""
            self._paused = False
            self._generation += 1
        self._wake.set()
        return True

    def resume(self):
        with self._lock:
            self._clearance = None
            if self._paused and not self._closed and self._participant is None and not self._migration:
                self._generation += 1
                self._paused = False
        self._wake.set()

    def confirm_group(self, drivers, results, deadline):
        with self._lock:
            if self._paused and not self._closed and self._participant is None and time.monotonic() <= deadline:
                self._clearance = Clearance.stopped(drivers, results, self.audit)
                results = Clearance.group_results(drivers, results)
                self._await_connection = bool(
                    self._clearance is None
                    and set(drivers) == set(results)
                    and any(
                        r.get("status") == "skipped" and r.get("reason") == "not_connected" for r in results.values()
                    )
                    and all(
                        r.get("status") == "ok" or (r.get("status") == "skipped" and r.get("reason") == "not_connected")
                        for r in results.values()
                    )
                )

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
                with self._lock:
                    delay = max(0.0, next_tick - time.perf_counter())
                    if self._gate.accepting:
                        # Оставить время на свежее чтение до срока действующего допуска.
                        # При близком сроке половина READ_TIMEOUT даёт издателю время обновить уровень.
                        remaining = self._until - time.monotonic()
                        delay = min(delay, max(self.READ_TIMEOUT / 2, remaining - self.READ_TIMEOUT))
                self._wake.wait(delay)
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
            binding = ""
            if (
                self._paused
                and not self._migration
                and isinstance(value, list)
                and len(value) == 1
                and isinstance(value[0], dict)
                and type(value[0].get("recovery_binding")) is str
                and value[0]["recovery_binding"]
                and not self._closed
            ):
                candidate = OperationGate()
                candidate.observe(value, now, paused=True)
                if candidate.owner and not candidate.blocked:
                    binding = value[0]["recovery_binding"]
                    if gate.owner and candidate.owner != gate.owner and driver.operations_quiescent():
                        # Никакой выдачи новому владельцу до подтверждения площадки.
                        with driver.operations.lock:
                            if driver.operations.current:
                                driver.operations.ledger.hold("operation.owner_changed")
                        self._gate = gate = candidate
            self._sync_admission(driver, connected, value, now)
            if not gate.owner:
                return
            proof = self._clearance
            reconfirm = (
                binding
                and not proof
                and self.reconfirm_stop
                and self._await_connection
                and self._participant is None
                and not gate.blocked
                and gate.rev == value[0].get("rev")
            )
            request = None
            if (
                proof
                and self._paused
                and not self._migration
                and not gate.blocked
                and value
                and gate.rev == value[0].get("rev")
                and gate.owner == value[0].get("owner")
                and not gate.arm
                and not gate.token
                and 0 <= now - gate.seen_at <= 0.4
            ):
                request = value[0].get("clearance")
        evidence = {}
        if reconfirm:
            group = self.reconfirm_stop()
            if group:
                drivers, results, deadline = group
                with self._lock:
                    if generation != self._generation or not self._paused or self._closed:
                        return
                    self._await_connection = False
                    if time.monotonic() <= deadline and drivers.get(self.route["subject"]) is driver:
                        self._clearance = Clearance.stopped(drivers, results, self.audit)
        if proof and isinstance(request, dict) and request.get("probe") and request.get("owner") == gate.owner:
            try:
                sample = proof.sample(self, request, driver)
                with self._lock:
                    if (
                        generation == self._generation
                        and self._clearance is proof
                        and time.time() - gate.seen_at <= 0.4
                    ):
                        evidence = proof.finish_locked(self, driver, request, sample)
            except Exception as exc:
                proof.offer = None
                self._ctx.health.report_error(exc, context="device_hub.clearance", device_id=self.route["subject"])
        elif proof:
            proof.offer = None
        with self._lock:
            if self._closed or generation != self._generation:
                return
            now = time.time()
            snapshot = driver.operation_snapshot(now)
            if snapshot is None:
                raise RuntimeError("Устройство не объявило отложенные операции")
            # При паузе факты сохраняют исходные ключи. Заголовок отражает текущее согласование.
            header = snapshot[0]
            # Пустая очередь на отключённом драйвере ещё не подтверждает границу паузы.
            header["pause_ready"] = not gate.blocked and not gate.arm and self._participant is None
            if binding and not gate.blocked:
                header["recovery_binding"] = binding
            header.update(evidence)
            if gate.arm:
                self._await_arm = ""
            if self._migration or self._await_arm:
                header.update(migration_id=self._migration or self._await_arm, migration_phase="paused")
            if not gate.accepting:
                header.update(owner=gate.owner, arm=gate.arm, run_token=gate.token, accepting=False)
            if self._manager.get_driver(self.route["subject"]) is not driver:
                gate.close()
                driver.close_operations("operation.replaced")
                return
        proxy.set(self.route["execution"], snapshot)
