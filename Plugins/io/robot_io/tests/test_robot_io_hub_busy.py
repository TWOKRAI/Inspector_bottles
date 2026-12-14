"""Hazard-тесты автора RIO1: повтор задания ``robot_io`` при ``executor_busy`` (гонки, останов, пауза, лимит).

Настоящие ``PluginContext``, ``RobotIoPlugin`` и ``_forwarder_loop``; фейки — слоты services и клиент хаба.
Всё, что может зависнуть, идёт в daemon-потоке с ``join``-дедлайном. Ожидаемые значения — литералы.
Приёмку по строкам L1–L14 ведёт слепой файл ``test_rio1_blind_acceptance.py``; здесь то, чего в нём нет.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from multiprocess_framework.modules.process_module.plugins import FieldMeta
from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_io.plugin import RobotIoPlugin
from Plugins.hub.device_hub.client import DeviceHubClient
from Plugins.io.robot_io.registers import RobotIoRegisters

_DEADLINE_S = 5.0
_RETRY_STOPPED = "robot_io.forward.retry_stopped"
_IN_FLIGHT = "robot_io.forward.in_flight_at_stop"
_NO_CLIENT = "robot_io.forward.no_client"
_EVICTED = "robot_io.forward.evicted"
LABEL_J1 = "буква 'А', ячейка 1"
LABEL_J2 = "буква 'А', ячейка 2"

BUSY: dict[str, Any] = {"success": False, "error": "executor_busy", "status": "error", "message": "executor_busy"}
PREEMPTED: dict[str, Any] = {"success": False, "error": "preempted", "status": "error", "message": "preempted"}
OK: dict[str, Any] = {"status": "ok"}


class _StateProxy:
    def __init__(self) -> None:
        self.merges: list[tuple[str, dict]] = []

    def merge(self, path: str, data: dict, *args: Any, **kwargs: Any) -> None:
        self.merges.append((path, dict(data)))


class _Services:
    def __init__(self) -> None:
        self.name = "layout"
        self.worker_manager = None
        self.state_proxy = _StateProxy()
        self.incidents: list[tuple[str, str]] = []
        self.payloads: list[dict] = []
        self.info_messages: list[str] = []

    def log_debug(self, message: str, **kw: Any) -> None:
        return None

    log_warning = log_error = log_critical = log_debug

    def log_info(self, message: str, **kw: Any) -> None:
        self.info_messages.append(message)

    def track_error(self, exc: BaseException, payload: Any = None) -> None:
        self.payloads.append(dict(payload or {}))
        self.incidents.append((dict(payload or {}).get("context", ""), str(exc)))

    def contexts(self) -> list[str]:
        return [context for context, _text in list(self.incidents)]


class _Hub:
    """Фейк клиента хаба. ``script[i]`` — ответ на i-й запрос, иначе ``default``; ``hooks[i]`` — до ответа."""

    def __init__(self, script: dict[int, dict] | None = None, default: dict | None = None) -> None:
        self.script = dict(script or {})
        self.default = BUSY if default is None else default
        self.hooks: dict[int, Callable[[], None]] = {}
        self.release = threading.Event()  # взведён -> всё, что не по сценарию, отвечает OK
        self.calls: list[tuple[float, str, dict]] = []
        self._lock = threading.Lock()

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        with self._lock:
            index = len(self.calls)
            self.calls.append((time.monotonic(), command, dict(args or {})))
        hook = self.hooks.get(index)
        if hook is not None:
            hook()
        if index in self.script:
            return dict(self.script[index])
        return dict(OK if self.release.is_set() else self.default)

    def xs(self) -> list[float | None]:
        return [args.get("x_mm") for _t, _command, args in list(self.calls)]


class _Rig:
    def __init__(
        self,
        *,
        limit: int | None = None,
        maxlen: int | None = None,
        hub: _Hub | None = None,
        device_id: str = "robot_main",
    ) -> None:
        self.services = _Services()
        config: dict[str, Any] = {"device_id": device_id}
        if limit is not None:
            config["hub_busy_retry_limit"] = limit
        if maxlen is not None:
            config["forward_deque_maxlen"] = maxlen
        self.ctx = PluginContext(services=self.services, config=config, plugin_name="robot_io")
        self.plugin = RobotIoPlugin()
        self.plugin.configure(self.ctx)
        self.hub = hub if hub is not None else _Hub()
        self.plugin._client = self.hub
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.failures: list[BaseException] = []
        self.t_exit: float | None = None
        self.thread: threading.Thread | None = None

    @property
    def reg(self) -> Any:
        return self.plugin._reg

    def process(self, *jobs: dict) -> None:
        for job in jobs:
            self.plugin.process([job])

    def start(self) -> None:
        def body() -> None:
            try:
                self.plugin._forwarder_loop(self.stop, self.pause)
            except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
                self.failures.append(exc)
            finally:
                self.t_exit = time.monotonic()

        self.thread = threading.Thread(target=body, daemon=True)
        self.thread.start()

    def finish(self) -> None:
        self.stop.set()
        assert self.thread is not None
        self.thread.join(timeout=_DEADLINE_S)
        assert not self.thread.is_alive(), "форвардер не вышел после stop: поток завис"
        assert self.failures == []

    def shutdown(self) -> None:
        """``shutdown`` из своего потока с дедлайном; ``stop`` не взводится (так зовёт его фреймворк)."""
        thread = threading.Thread(target=lambda: self.plugin.shutdown(self.ctx), daemon=True)
        thread.start()
        thread.join(timeout=_DEADLINE_S)
        assert not thread.is_alive(), "shutdown завис"


def _job(slot: int, x_mm: float) -> dict:
    return {"robot_job": {"x_mm": x_mm, "y_mm": 0.0, "char": "А", "slot": slot}}


J1 = _job(1, 1.0)
J2 = _job(2, 2.0)
J3 = _job(3, 3.0)
J4 = _job(4, 4.0)
RETURN_JOB = {"robot_return_jobs": [{"x_mm": 1.0, "y_mm": 0.0, "z_mm": 0.0}]}


def _wait(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


def test_vanishing_client_does_not_break_retries_of_the_job_in_hands() -> None:
    """``shutdown`` обнуляет ``_client`` из другого потока: повторы идут клиентом, взятым один раз на задание."""
    hub = _Hub(script={0: BUSY, 1: BUSY}, default=OK)
    rig = _Rig(hub=hub)
    hub.hooks[0] = lambda: setattr(rig.plugin, "_client", None)
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_forwarded + rig.reg.jobs_dropped >= 1)
    finally:
        rig.finish()

    assert {
        "requests": len(hub.calls),
        "jobs_forwarded": rig.reg.jobs_forwarded,
        "jobs_dropped": rig.reg.jobs_dropped,
        "hub_busy_retries": rig.reg.hub_busy_retries,
        "no_client_incidents": rig.services.contexts().count(_NO_CLIENT),
    } == {"requests": 3, "jobs_forwarded": 1, "jobs_dropped": 0, "hub_busy_retries": 2, "no_client_incidents": 0}


def test_process_into_full_queue_during_retries_evicts_waiting_job_not_the_one_in_hands() -> None:
    """Очередь на 2: во время повторов J1 пришли J2, J3, J4 -> вытеснен самый старый из ждущих (J2); J1 цел."""
    rig = _Rig(maxlen=2)
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: len(rig.hub.calls) >= 2), "повтора J1 нет"
        rig.process(J2, J3, J4)
        rig.hub.release.set()
        assert _wait(lambda: rig.reg.jobs_forwarded + rig.reg.jobs_dropped >= 4)
        time.sleep(0.1)
    finally:
        rig.finish()

    assert {
        "last_three_requests": rig.hub.xs()[-3:],
        "jobs_forwarded": rig.reg.jobs_forwarded,
        "jobs_dropped": rig.reg.jobs_dropped,
        "last_dropped_job": rig.reg.last_dropped_job,
        "evicted_incidents": rig.services.contexts().count(_EVICTED),
    } == {
        "last_three_requests": [1.0, 3.0, 4.0],
        "jobs_forwarded": 3,
        "jobs_dropped": 1,
        "last_dropped_job": f"{LABEL_J2}: вытеснено из очереди",
        "evicted_incidents": 1,
    }


def test_shutdown_twice_during_retries_counts_the_loss_once_and_sends_nothing_after() -> None:
    rig = _Rig()
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: len(rig.hub.calls) >= 2)
        rig.shutdown()
        rig.shutdown()
        assert _wait(lambda: rig.reg.jobs_dropped >= 1, 0.3), "потеря не учтена за 0,3 с после shutdown"
        sent_at_shutdown = len(rig.hub.calls)
        time.sleep(0.4)  # повтор после shutdown пришёл бы в пределах одной паузы
    finally:
        rig.finish()

    assert len(rig.hub.calls) == sent_at_shutdown, "запрос после shutdown"
    assert {
        "jobs_dropped": rig.reg.jobs_dropped,
        "jobs_forwarded": rig.reg.jobs_forwarded,
        "in_flight_at_stop": rig.services.contexts().count(_IN_FLIGHT),
        "retry_stopped": rig.services.contexts().count(_RETRY_STOPPED),
        "hub_errors": rig.reg.hub_errors,
    } == {"jobs_dropped": 1, "jobs_forwarded": 0, "in_flight_at_stop": 1, "retry_stopped": 1, "hub_errors": 0}


def test_shutdown_while_paused_in_retry_wait_counts_loss_and_sends_nothing() -> None:
    """Пауза плагина взведена, ``stop`` нет: останов виден по ``_closed`` и за пределами срезов паузы."""
    rig = _Rig()
    rig.hub.hooks[0] = rig.pause.set  # пауза приходит во время 1-го запроса -> воркер ждёт повтор на паузе
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: len(rig.hub.calls) >= 1)
        time.sleep(0.1)
        rig.shutdown()
        assert _wait(lambda: rig.reg.jobs_dropped >= 1, 0.3), "потеря не учтена за 0,3 с после shutdown"
        time.sleep(0.3)
    finally:
        rig.finish()

    assert {
        "requests": len(rig.hub.calls),
        "jobs_dropped": rig.reg.jobs_dropped,
        "last_dropped_job": rig.reg.last_dropped_job,
        "retry_stopped": rig.services.contexts().count(_RETRY_STOPPED),
    } == {
        "requests": 1,
        "jobs_dropped": 1,
        "last_dropped_job": f"{LABEL_J1}: останов во время повторов",
        "retry_stopped": 1,
    }


def test_stop_while_paused_in_retry_wait_exits_fast_and_counts_loss_once() -> None:
    rig = _Rig()
    rig.hub.hooks[0] = rig.pause.set
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: len(rig.hub.calls) >= 1)
        time.sleep(0.1)
        stopped_at = time.monotonic()
        rig.stop.set()
        assert _wait(lambda: rig.t_exit is not None, 1.0), "форвардер не вышел"
    finally:
        rig.finish()

    assert rig.t_exit is not None
    assert rig.t_exit - stopped_at < 0.1, f"выход через {rig.t_exit - stopped_at:.3f} с после stop.set()"
    assert {
        "requests": len(rig.hub.calls),
        "jobs_dropped": rig.reg.jobs_dropped,
        "last_dropped_job": rig.reg.last_dropped_job,
        "retry_stopped": rig.services.contexts().count(_RETRY_STOPPED),
    } == {
        "requests": 1,
        "jobs_dropped": 1,
        "last_dropped_job": f"{LABEL_J1}: останов во время повторов",
        "retry_stopped": 1,
    }


def test_stopped_return_job_keeps_its_command_name_as_label() -> None:
    """У возврата нет ``_label``: подпись потери при останове — имя команды, не ``robot_enqueue_job``."""
    rig = _Rig()
    timer = threading.Timer(0.1, rig.stop.set)
    timer.daemon = True
    rig.hub.hooks[1] = timer.start
    rig.process(RETURN_JOB)
    rig.start()
    try:
        assert _wait(lambda: rig.t_exit is not None, 2.0)
    finally:
        timer.cancel()
        rig.finish()

    assert rig.reg.last_dropped_job == "robot_return_job: останов во время повторов"
    assert [command for _t, command, _args in rig.hub.calls] == ["robot_return_job"] * 2


def test_limit_raised_during_retries_gives_more_retries() -> None:
    """Лимит 1 из config; во время первого повтора владелец поднял его до 3: всего 1 + 3 запроса, потеря одна."""
    rig = _Rig(limit=1)
    rig.hub.hooks[1] = lambda: setattr(rig.plugin._reg, "hub_busy_retry_limit", 3)
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_dropped >= 1, 4.0)
        time.sleep(0.5)
    finally:
        rig.finish()

    assert {
        "requests": len(rig.hub.calls),
        "hub_busy_retries": rig.reg.hub_busy_retries,
        "jobs_dropped": rig.reg.jobs_dropped,
        "hub_errors": rig.reg.hub_errors,
    } == {"requests": 4, "hub_busy_retries": 3, "jobs_dropped": 1, "hub_errors": 1}


@pytest.mark.parametrize("value, accepted", [(-1, False), (0, True), (300, True), (301, False)])
def test_retry_limit_register_bounds(value: int, accepted: bool) -> None:
    reg = RobotIoRegisters()
    if accepted:
        reg.hub_busy_retry_limit = value
        assert reg.hub_busy_retry_limit == value
    else:
        # Что регистр после отказа хранит прежнее значение, не проверяется: фреймворк его не откатывает (см. отчёт).
        with pytest.raises(ValidationError):
            reg.hub_busy_retry_limit = value


class _Router:
    """Фальшивый router_manager: отдаёт конверты формы ``reply_to_request`` (success и result на верхнем уровне)."""

    def __init__(self, refusals: list[str]) -> None:
        self.refusals = list(refusals)
        self.sent = 0

    def request(self, msg: Any, timeout: float | None = None) -> dict:
        self.sent += 1
        base = {"type": "response", "command": "command.response", "sender": "devices", "request_id": f"c{self.sent}"}
        if self.refusals:
            return {**base, "success": False, "result": {"success": False, "error": self.refusals.pop(0)}}
        return {**base, "success": True, "result": {"status": "ok"}}


def _run_with_real_client(refusals: list[str]) -> tuple[_Rig, _Router]:
    """Настоящие плагин, форвардер и ``DeviceHubClient``; фальшивый только router_manager."""
    rig = _Rig(limit=3)
    router = _Router(refusals)
    rig.ctx.router_manager = router
    rig.plugin._client = DeviceHubClient(rig.ctx)
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_forwarded + rig.reg.jobs_dropped >= 1)
        time.sleep(0.3)  # лишний повтор пришёл бы в пределах одной паузы
    finally:
        rig.finish()
    return rig, router


def test_real_client_busy_envelope_is_retried_and_counted() -> None:
    rig, router = _run_with_real_client(["executor_busy", "executor_busy"])

    assert {
        "requests": router.sent,
        "jobs_forwarded": rig.reg.jobs_forwarded,
        "jobs_dropped": rig.reg.jobs_dropped,
        "hub_busy_retries": rig.reg.hub_busy_retries,
        "hub_errors": rig.reg.hub_errors,
    } == {"requests": 3, "jobs_forwarded": 1, "jobs_dropped": 0, "hub_busy_retries": 2, "hub_errors": 0}


def test_real_client_preempted_envelope_is_lost_loudly_not_as_hub_error() -> None:
    rig, router = _run_with_real_client(["preempted"])

    assert {
        "requests": router.sent,
        "jobs_dropped": rig.reg.jobs_dropped,
        "jobs_preempted": rig.reg.jobs_preempted,
        "hub_errors": rig.reg.hub_errors,
        "preempted_incidents": rig.services.contexts().count("robot_io.forward.preempted"),
    } == {"requests": 1, "jobs_dropped": 1, "jobs_preempted": 1, "hub_errors": 0, "preempted_incidents": 1}


def test_retry_interrupted_by_stop_is_not_counted_as_retry() -> None:
    """Останов пришёл во время ожидания первого повтора: запрос не ушёл, ``hub_busy_retries`` остался 0."""
    rig = _Rig()
    timer = threading.Timer(0.05, rig.stop.set)
    timer.daemon = True
    rig.hub.hooks[0] = timer.start
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: rig.t_exit is not None, 2.0)
    finally:
        timer.cancel()
        rig.finish()

    assert {
        "requests": len(rig.hub.calls),
        "hub_busy_retries": rig.reg.hub_busy_retries,
        "jobs_dropped": rig.reg.jobs_dropped,
    } == {"requests": 1, "hub_busy_retries": 0, "jobs_dropped": 1}


def test_preempted_incident_carries_device_id_hub_message_and_job() -> None:
    rig = _Rig(hub=_Hub(script={0: PREEMPTED}, default=OK))
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_dropped >= 1)
    finally:
        rig.finish()

    found = [p for p in rig.services.payloads if p.get("context") == "robot_io.forward.preempted"]
    assert len(found) == 1
    assert {key: found[0].get(key) for key in ("device_id", "hub_message", "job")} == {
        "device_id": "robot_main",
        "hub_message": "preempted",
        "job": LABEL_J1,
    }


def _run_two_jobs(first_reply: dict) -> _Rig:
    rig = _Rig(hub=_Hub(script={0: first_reply}, default=OK), limit=0)
    rig.process(J1, J2)
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_forwarded + rig.reg.jobs_dropped >= 2)
    finally:
        rig.finish()
    return rig


def test_next_ok_after_preempted_does_not_log_hub_recovered() -> None:
    rig = _run_two_jobs(PREEMPTED)

    assert (rig.reg.jobs_dropped, rig.reg.jobs_forwarded) == (1, 1)
    assert "RobotIoPlugin: hub восстановлен" not in rig.services.info_messages


def test_next_ok_after_refusal_logs_hub_recovered_once() -> None:
    """Контроль перехвата ``log_info``: после обычного отказа (limit 0, executor_busy) строка пишется один раз."""
    rig = _run_two_jobs(BUSY)

    assert (rig.reg.jobs_dropped, rig.reg.jobs_forwarded) == (1, 1)
    assert rig.services.info_messages.count("RobotIoPlugin: hub восстановлен") == 1


def _meta(name: str) -> FieldMeta:
    return next(m for m in RobotIoRegisters.model_fields[name].metadata if isinstance(m, FieldMeta))


def test_retry_limit_info_names_the_pause_and_bounds() -> None:
    meta = _meta("hub_busy_retry_limit")

    assert "≈0,2 с на повтор" in meta.info
    assert (meta.min, meta.max, meta.readonly) == (0, 300, False)


@pytest.mark.parametrize("name", ["hub_busy_retries", "jobs_preempted"])
def test_retry_counters_are_readonly_with_zero_default(name: str) -> None:
    assert _meta(name).readonly is True
    assert getattr(RobotIoRegisters(), name) == 0
