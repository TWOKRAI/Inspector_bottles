"""Purpose: Проверка неподвижности и одноразовой сверки в паузе одного маршрута."""

from __future__ import annotations

import time
from uuid import uuid4

__all__ = ["Clearance"]


class Clearance:
    """Снимок группы после подтверждённого STOP. Измерения выполняются без замков издателя."""

    def __init__(self, group, audit):
        self.group = group
        self.audit = audit
        self.offer = None
        self.completed = None
        self.until = 0.0

    @classmethod
    def stopped(cls, drivers, results, audit):
        results = cls.group_results(drivers, results)
        if not audit or not drivers or drivers.keys() != results.keys():
            return None
        group = {}
        for key, driver in drivers.items():
            reply = results.get(key, {})
            if (
                not driver
                or reply.get("status") != "ok"
                or reply.get("op") != "stop"
                or reply.get("deferred", False) is not False
                or reply.get("echo", True) is not True
            ):
                return None
            session = driver.recovery_session()
            if session is None:
                return None
            group[key] = driver, session
        return cls(group, audit)

    @staticmethod
    def group_results(drivers, results):
        # Устройства вне рецепта участвуют в общей остановке. Пассивный наблюдатель
        # без действия паузы не даёт свидетельства о движении на площадке.
        return {
            key: reply
            for key, reply in results.items()
            if key in drivers or not (reply.get("status") == "skipped" and reply.get("reason") == "no_pause_action")
        }

    def valid(self, manager):
        return self.audit.idle() and all(
            manager.get_driver(key) is driver and not manager.changing(key) and driver.recovery_session() == session
            for key, (driver, session) in self.group.items()
        )

    def sample(self, publisher, request, driver):
        """Вызывается только потоком публикации, вне очереди и замка паузы."""
        if driver is None or driver is not self.group.get(publisher.route["subject"], (None,))[0]:
            return None
        writer = driver.operations
        with writer.lock:
            revision = writer.ledger.recovery_revision(writer)
            if revision is None or not driver.handoff_idle_locked():
                return None
        started = time.monotonic()
        if not self.valid(publisher._manager) or not all(d.stationary() for d, _ in self.group.values()):
            return None
        now = time.monotonic()
        if now - started > 0.4 or not self.valid(publisher._manager):
            return None
        proof = (request["probe"], revision)
        if not self.offer or proof != self.offer[:2] or now > self.until:
            self.offer = (*proof, uuid4().hex)
        self.until = started + 0.4
        recovery_id = self.offer[2]
        confirm = request.get("confirm")
        if confirm and confirm == recovery_id:
            # Выполнить один раз. При потере ответа следующий такт только читает сохранённый результат.
            self.offer = None
            if not self._sender_ready(publisher, request) or not self.audit.record_clearance(
                publisher.route["subject"], recovery_id, writer.unresolved_reason
            ):
                return None
            # Запись решения оператора может задержаться. До фиксации снова читаем оба прибора.
            if time.monotonic() > self.until or not all(d.stationary() is True for d, _ in self.group.values()):
                return None
            if not self._sender_ready(publisher, request):
                return None
        return revision, recovery_id

    @staticmethod
    def _sender_ready(publisher, request):
        value = publisher._ctx.state_proxy.get(publisher.route["transfer"], None, refresh=True, timeout=0.08)
        if not isinstance(value, list) or len(value) != 1:
            return False
        header = value[0]
        return (
            header["owner"] == request["owner"]
            and header["epoch"] == request["transfer_epoch"]
            and header["active"] == []
            and header["accepting"] is False
            and header["arm"] == header["run_token"] == ""
            and header.get("clearance_probe") == request["probe"]
            and 0 <= time.time() - header["_fresh"]["src_ts"] <= 0.4
        )

    def finish_locked(self, publisher, driver, request, sample):
        if not sample or not self.valid(publisher._manager) or time.monotonic() > self.until:
            self.offer = None
            return {}
        revision, recovery_id = sample
        writer = driver.operations
        with writer.lock:
            if writer.ledger.recovery_revision(writer) != revision or not driver.handoff_idle_locked():
                self.offer = None
                return {}
            if request.get("confirm") == recovery_id:
                if not writer.ledger.reconcile(writer, revision, recovery_id):
                    return {}
                self.completed = request["probe"], writer.ledger.activity_revision, recovery_id
            completed = ""
            if self.completed and self.completed[:2] == (request["probe"], writer.ledger.activity_revision):
                completed = self.completed[2]
            return dict(clearance_probe=request["probe"], recovery_id=recovery_id, last_recovery_id=completed)
