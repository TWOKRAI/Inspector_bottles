"""Слепая приёмка RIO1 до реализации: ``executor_busy`` не теряет задание, воркер повторяет его.

Строки L1–L14 из ``tasks/RIO1.md`` («LITERALS»), по тесту (или группе фасетов одного прогона) на строку.
Кода правки автор тестов не видел; ``plugin.py`` / ``registers.py`` / ``config.py`` не читал. Судим только
наблюдаемое: регистры плагина, инциденты на ``services.track_error``, публикации ``state_proxy.merge``,
запросы к клиенту хаба (с метками ``time.monotonic()``), длительности и завершение потоков.

Стенд: настоящий ``PluginContext``, настоящий ``RobotIoPlugin`` и настоящий ``_forwarder_loop``; фейки —
только слоты services (worker_manager, state_proxy, track_error) и клиент хаба. Ожидаемые значения — литералы
из LITERALS. Форвардер идёт в daemon-потоке, ``join`` с дедлайном: тест не может повиснуть.

Сторожа поведения (``test_guard_*``) — те же ассерты без новых полей (``hub_busy_retries``, ``jobs_preempted``,
``hub_busy_retry_limit``): на старом коде зелёные и после правки остаются зелёными. Основные тесты читают
новые поля через ``_field`` — на старом коде поле выглядит как ``<нет поля>``, а не как AttributeError, чтобы
один diff показывал и «нет поля», и расхождение поведения.
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.plugins.base import PluginContext
from Plugins.io.robot_io.plugin import RobotIoPlugin

_DEADLINE_S = 5.0
_L7_DEADLINE_S = 15.0
_CLIENT_PATH = "Plugins.io.robot_io.plugin.DeviceHubClient"
_NO_FIELD = "<нет поля>"

# Ответы хаба в форме, которую отдаёт DeviceHubClient (шаг 0 DESIGN; сверено с _normalize_response).
BUSY: dict[str, Any] = {"success": False, "error": "executor_busy", "status": "error", "message": "executor_busy"}
PREEMPTED: dict[str, Any] = {"success": False, "error": "preempted", "status": "error", "message": "preempted"}
STOPPING: dict[str, Any] = {
    "success": False,
    "error": "system_stopping",
    "status": "error",
    "message": "system_stopping",
}
TIMEOUT: dict[str, Any] = {"status": "error", "message": "timeout"}
OK: dict[str, Any] = {"status": "ok"}

# Подписи заданий (``_label``): укладка буквы 'А' в ячейку 1 / 2.
LABEL_J1 = "буква 'А', ячейка 1"
LABEL_J2 = "буква 'А', ячейка 2"


# ------------------------------------------------------------------ #
# Стенд
# ------------------------------------------------------------------ #


class _StateProxy:
    def __init__(self) -> None:
        self.merges: list[tuple[str, dict]] = []

    def merge(self, path: str, data: dict, *args: Any, **kwargs: Any) -> None:
        self.merges.append((path, dict(data)))


class _WorkerManager:
    """Запоминает воркеры, сам их не запускает."""

    def __init__(self) -> None:
        self.workers: dict[str, Callable[..., None]] = {}

    def create_worker(self, name: str, target: Callable[..., None], config: Any = None, **kwargs: Any) -> None:
        self.workers[name] = target


class _Services:
    def __init__(self) -> None:
        self.name = "layout"
        self.worker_manager = _WorkerManager()
        self.state_proxy = _StateProxy()
        self.incidents: list[tuple[BaseException, dict]] = []

    def log_debug(self, message: str, **kw: Any) -> None:
        pass

    def log_info(self, message: str, **kw: Any) -> None:
        pass

    def log_warning(self, message: str, **kw: Any) -> None:
        pass

    def log_error(self, message: str, **kw: Any) -> None:
        pass

    def log_critical(self, message: str, **kw: Any) -> None:
        pass

    def track_error(self, exc: BaseException, payload: Any = None) -> None:
        self.incidents.append((exc, dict(payload or {})))


@dataclass
class _Call:
    """Один запрос к фейковому хабу: метка времени, что просили и снимок регистров в момент запроса."""

    t: float
    command: str
    args: dict
    forwarded: int
    dropped: int
    queue_len: int
    hub_errors: int
    last_dropped_job: str
    forward_ok: bool


class _Hub:
    """Фейк DeviceHubClient: отвечает по сценарию (по номеру запроса), помнит каждый запрос.

    ``hooks[i]`` — вызывается внутри запроса с индексом ``i`` (с нуля) до возврата ответа.
    """

    def __init__(self, script: list[dict] | None = None, default: dict | None = None, raises: Exception | None = None):
        self.script = list(script or [])
        self.default = OK if default is None else default
        self.raises = raises
        self.calls: list[_Call] = []
        self.hooks: dict[int, Callable[[], None]] = {}
        self.plugin: Any = None
        self._lock = threading.Lock()

    def bind(self, plugin: Any) -> None:
        self.plugin = plugin

    def request(self, command: str, args: dict | None = None, timeout: float | None = None) -> dict:
        stamp = time.monotonic()
        reg = self.plugin._reg
        call = _Call(
            t=stamp,
            command=command,
            args=copy.deepcopy(dict(args or {})),
            forwarded=reg.jobs_forwarded,
            dropped=reg.jobs_dropped,
            queue_len=reg.queue_len,
            hub_errors=reg.hub_errors,
            last_dropped_job=reg.last_dropped_job,
            forward_ok=reg.forward_ok,
        )
        with self._lock:
            index = len(self.calls)
            self.calls.append(call)
        hook = self.hooks.get(index)
        if hook is not None:
            hook()
        if self.raises is not None:
            raise self.raises
        return dict(self.script[index] if index < len(self.script) else self.default)


def _make(limit: int | None = None) -> tuple[Any, PluginContext, _Services]:
    """Настоящий плагин. Лимит повторов — ТОЛЬКО через ``config`` (на старом коде ключ игнорируется)."""
    services = _Services()
    config: dict[str, Any] = {"device_id": "robot_main"}
    if limit is not None:
        config["hub_busy_retry_limit"] = limit
    ctx = PluginContext(services=services, config=config, plugin_name="robot_io")
    plugin = RobotIoPlugin()
    plugin.configure(ctx)
    return plugin, ctx, services


def _job(char: str, slot: int, x_mm: float = 1.0) -> dict:
    return {"robot_job": {"x_mm": x_mm, "y_mm": 0.0, "char": char, "slot": slot}}


J1 = _job("А", 1, 1.0)
J2 = _job("А", 2, 2.0)
RETURN_JOB = {"robot_return_jobs": [{"x_mm": 1.0, "y_mm": 0.0, "z_mm": 0.0}]}


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _call(fn: Callable[[], object], what: str) -> float:
    """Вызов, который может зависнуть: daemon-поток и join с дедлайном. Возвращает длительность."""
    failures: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            failures.append(exc)

    started = time.monotonic()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=_DEADLINE_S)
    assert not thread.is_alive(), f"{what}: поток завис"
    if failures:
        raise failures[0]
    return time.monotonic() - started


def _field(reg: Any, name: str) -> Any:
    """Поле регистра; нет поля (старый код) -> маркер, а не AttributeError."""
    return getattr(reg, name, _NO_FIELD)


class _Rig:
    """Плагин + фейковый хаб + форвардер в daemon-потоке."""

    def __init__(
        self,
        script: list[dict] | None = None,
        default: dict | None = None,
        *,
        limit: int | None = None,
        raises: Exception | None = None,
    ) -> None:
        self.plugin, self.ctx, self.services = _make(limit)
        self.hub = _Hub(script, default, raises)
        self.hub.bind(self.plugin)
        self.plugin._client = self.hub
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.thread: threading.Thread | None = None
        self.failures: list[BaseException] = []
        self.t_exit: float | None = None
        self.reached = False
        self.merges_before_stop = -1
        self.calls_before_stop = -1

    @property
    def reg(self) -> Any:
        return self.plugin._reg

    @property
    def calls(self) -> list[_Call]:
        return self.hub.calls

    @property
    def merges(self) -> list[tuple[str, dict]]:
        return self.services.state_proxy.merges

    @property
    def handled(self) -> int:
        return self.reg.jobs_forwarded + self.reg.jobs_dropped

    def process(self, *items: dict) -> None:
        for item in items:
            self.plugin.process([item])

    def start(self, target: Callable[..., None] | None = None) -> None:
        loop = target if target is not None else self.plugin._forwarder_loop

        def body() -> None:
            try:
                loop(self.stop, self.pause)
            except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
                self.failures.append(exc)
            finally:
                self.t_exit = time.monotonic()

        self.thread = threading.Thread(target=body, daemon=True)
        self.thread.start()

    def finish(self, deadline: float = _DEADLINE_S) -> None:
        self.stop.set()
        assert self.thread is not None
        self.thread.join(timeout=deadline)
        assert not self.thread.is_alive(), "форвардер не вышел после stop: поток завис"
        if self.failures:
            raise self.failures[0]

    def play(
        self,
        until: Callable[[], bool],
        timeout: float = 3.0,
        settle: float = 0.1,
        *,
        deadline: float = _DEADLINE_S,
    ) -> _Rig:
        """Запустить форвардер, ждать ``until``, выдержать ``settle`` (поймать лишние запросы), остановить."""
        self.start()
        try:
            self.reached = _wait_until(until, timeout)
            time.sleep(settle)
            self.merges_before_stop = len(self.merges)
            self.calls_before_stop = len(self.calls)
        finally:
            self.finish(deadline)
        return self

    def incidents_by(self, context: str) -> list[tuple[BaseException, dict]]:
        return [(exc, payload) for exc, payload in list(self.services.incidents) if payload.get("context") == context]


def _xs(calls: list[_Call]) -> list[float]:
    """Какое задание ушло: ``x_mm`` в аргументах запроса (J1 = 1.0, J2 = 2.0)."""
    return [c.args.get("x_mm") for c in calls]


def _single(reply: dict | None, *, limit: int | None = None, raises: Exception | None = None) -> _Rig:
    """Одно задание J1; хаб всегда отвечает ``reply`` (или бросает ``raises``). Ждём 0,5 с после итога:
    повтор, которого быть не должно, пришёл бы через 0,2 с."""
    rig = _Rig(default=reply, limit=limit, raises=raises)
    rig.process(J1)
    return rig.play(lambda: rig.handled >= 1, timeout=1.0, settle=0.5)


# ------------------------------------------------------------------ #
# Общие прогоны (один прогон — несколько фасетов)
# ------------------------------------------------------------------ #


@pytest.fixture(scope="module")
def busy3_run() -> _Rig:
    """L1/L2: J1, J2; ответы busy, busy, busy, ok, ok (умолчание лимита)."""
    rig = _Rig(script=[BUSY, BUSY, BUSY, OK, OK])
    rig.process(J1, J2)
    return rig.play(lambda: rig.handled >= 2, timeout=4.0, settle=0.15)


@pytest.fixture(scope="module")
def preempted_run() -> _Rig:
    """L4: J1 -> preempted, J2 -> ok."""
    rig = _Rig(script=[PREEMPTED, OK])
    rig.process(J1, J2)
    return rig.play(lambda: rig.handled >= 2, timeout=4.0, settle=0.5)


@pytest.fixture(scope="module")
def limit2_run() -> _Rig:
    """L6: лимит 2; J1 всегда busy; J2: busy, затем ok."""
    rig = _Rig(script=[BUSY, BUSY, BUSY, BUSY, OK], limit=2)
    rig.process(J1, J2)
    return rig.play(lambda: rig.handled >= 2, timeout=4.0, settle=0.15)


@pytest.fixture(scope="module")
def default_limit_run() -> _Rig:
    """L7: умолчание; на задание всегда executor_busy."""
    rig = _Rig(default=BUSY)
    rig.process(J1)
    return rig.play(lambda: rig.handled >= 1, timeout=12.0, settle=0.1, deadline=_L7_DEADLINE_S)


# ------------------------------------------------------------------ #
# L1: занятая очередь хаба не теряет задание, порядок цел
# ------------------------------------------------------------------ #


def test_l1_job_in_hands_blocks_queue_second_job_goes_after_first_succeeds(busy3_run: _Rig) -> None:
    calls = busy3_run.calls
    assert busy3_run.reached, "оба задания не обработаны за 4 с"
    assert len(calls) == 5, f"запросов {len(calls)}, ожидалось 5; задания: {_xs(calls)}"
    fifth = calls[4]
    assert (fifth.forwarded, fifth.dropped) == (1, 0), "на 5-м запросе J1 должно быть отправлено, ничто не потеряно"
    assert _xs(calls) == [1.0, 1.0, 1.0, 1.0, 2.0], "порядок J1, J1, J1, J1, J2 нарушен"


def test_guard_l1_order_and_forward_without_busy() -> None:
    """Сторож: без отказов J1 уходит раньше J2; на запросе J2 одно отправлено, ничего не потеряно."""
    rig = _Rig(script=[OK, OK])
    rig.process(J1, J2)
    rig.play(lambda: rig.handled >= 2, timeout=2.0, settle=0.1)

    assert _xs(rig.calls) == [1.0, 2.0]
    assert [(c.forwarded, c.dropped) for c in rig.calls] == [(0, 0), (1, 0)]
    assert [c.queue_len for c in rig.calls] == [1, 0]
    assert (rig.reg.jobs_forwarded, rig.reg.jobs_dropped) == (2, 0)


# ------------------------------------------------------------------ #
# L2: развёрнутый L1
# ------------------------------------------------------------------ #


def test_l2_requests_are_j1_four_times_then_j2_with_identical_command_and_args(busy3_run: _Rig) -> None:
    calls = busy3_run.calls
    assert len(calls) == 5
    assert _xs(calls) == [1.0, 1.0, 1.0, 1.0, 2.0]
    for later in calls[1:4]:
        assert later.command == calls[0].command, "повтор ушёл другой командой"
        assert later.args == calls[0].args, "аргументы повтора изменились"
    assert calls[4].args != calls[0].args, "J2 должно отличаться от J1 в аргументах (стенд различает по x_mm)"


def test_l2_counters_after_two_jobs(busy3_run: _Rig) -> None:
    reg = busy3_run.reg
    assert {
        "jobs_forwarded": reg.jobs_forwarded,
        "jobs_dropped": reg.jobs_dropped,
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
        "hub_errors": reg.hub_errors,
        "incidents": [(type(e).__name__, p.get("context")) for e, p in busy3_run.services.incidents],
    } == {"jobs_forwarded": 2, "jobs_dropped": 0, "hub_busy_retries": 3, "hub_errors": 0, "incidents": []}


def test_l2_pause_between_retries_is_about_0_2_s(busy3_run: _Rig) -> None:
    calls = busy3_run.calls
    assert len(calls) == 5
    gaps = [calls[i + 1].t - calls[i].t for i in range(3)]  # между четырьмя запросами J1
    assert all(0.18 <= dt <= 0.7 for dt in gaps), f"паузы между повторами J1, с: {[round(g, 3) for g in gaps]}"


def test_l2_queue_len_counts_waiting_job_but_not_the_one_in_hands(busy3_run: _Rig) -> None:
    calls = busy3_run.calls
    assert len(calls) == 5
    assert [c.queue_len for c in calls] == [1, 1, 1, 1, 0]


def test_l2_no_loss_or_error_counts_grow_during_retries(busy3_run: _Rig) -> None:
    """Д1: на повторе ``jobs_dropped`` и ``hub_errors`` не растут (снимок в момент каждого запроса)."""
    calls = busy3_run.calls
    assert len(calls) == 5
    assert [(c.dropped, c.hub_errors) for c in calls] == [(0, 0)] * 5


def test_l2_state_published_once_per_job_outcome_not_per_retry(busy3_run: _Rig) -> None:
    merges = busy3_run.merges
    assert busy3_run.merges_before_stop == 2, f"публикаций state за два задания: {busy3_run.merges_before_stop}"
    assert merges[-1][1]["jobs_dropped"] == 0
    assert merges[-1][1].get("hub_busy_retries", _NO_FIELD) == 3


def test_l2_state_after_first_job_already_carries_its_retry_count(busy3_run: _Rig) -> None:
    """Д9: счётчик идёт в payload по итогу задания (после J1 он уже 3), не копится до конца прогона."""
    merges = busy3_run.merges
    assert len(merges) >= 1
    assert merges[0][1].get("hub_busy_retries", _NO_FIELD) == 3


# ------------------------------------------------------------------ #
# L3: что уходит на повторе и под какой подписью теряется
# ------------------------------------------------------------------ #


def test_l3a_retries_of_return_job_keep_command_and_args_without_service_keys() -> None:
    rig = _Rig(script=[BUSY, BUSY, OK])
    rig.process(RETURN_JOB)
    rig.play(lambda: rig.handled >= 1, timeout=3.0, settle=0.1)

    calls = rig.calls
    assert [c.command for c in calls] == ["robot_return_job"] * 3, "повторы ушли не командой robot_return_job"
    assert all(c.args == calls[0].args for c in calls), "аргументы повторов различаются"
    for call in calls:
        assert "_command" not in call.args
        assert "_label" not in call.args


def test_guard_l3a_return_job_request_has_command_and_no_service_keys() -> None:
    """Сторож: возврат уходит как robot_return_job, служебные ключи в аргументы не попадают."""
    rig = _Rig(script=[OK])
    rig.process(RETURN_JOB)
    rig.play(lambda: rig.handled >= 1, timeout=2.0, settle=0.1)

    assert [c.command for c in rig.calls] == ["robot_return_job"]
    assert "_command" not in rig.calls[0].args
    assert "_label" not in rig.calls[0].args


def test_l3b_label_of_lost_job_survives_the_retries() -> None:
    """Лимит 1: два запроса (отказ, один повтор), потеря под прежней подписью."""
    rig = _Rig(default=BUSY, limit=1)
    rig.process(J1)
    rig.play(lambda: rig.handled >= 1, timeout=2.0, settle=0.5)

    assert len(rig.calls) == 2, f"запросов {len(rig.calls)}, ожидалось 2 (отказ и один повтор)"
    assert rig.reg.jobs_dropped == 1
    assert rig.reg.last_dropped_job == f"{LABEL_J1}: executor_busy"


def test_guard_l3b_label_of_lost_job() -> None:
    """Сторож: подпись потери при отказе занятости — буква и ячейка, затем код отказа."""
    rig = _single(BUSY, limit=1)

    assert rig.reg.last_dropped_job == f"{LABEL_J1}: executor_busy"


# ------------------------------------------------------------------ #
# L4: preempted не повторяется и теряется громко
# ------------------------------------------------------------------ #


def test_l4_counters_preempted_is_counted_as_loss_not_as_hub_error(preempted_run: _Rig) -> None:
    reg = preempted_run.reg
    assert {
        "jobs_preempted": _field(reg, "jobs_preempted"),
        "jobs_dropped": reg.jobs_dropped,
        "jobs_forwarded": reg.jobs_forwarded,
        "hub_errors": reg.hub_errors,
        "last_error": reg.last_error,
        "requests": _xs(preempted_run.calls),
    } == {
        "jobs_preempted": 1,
        "jobs_dropped": 1,
        "jobs_forwarded": 1,
        "hub_errors": 0,
        "last_error": "",
        "requests": [1.0, 2.0],
    }


def test_l4_one_loud_health_incident_with_preempted_context(preempted_run: _Rig) -> None:
    found = preempted_run.incidents_by("robot_io.forward.preempted")
    assert len(found) == 1, f"инцидентов preempted: {len(found)}"
    exc, _payload = found[0]
    assert type(exc).__name__ == "ResourceUnavailable"
    assert str(exc) == f"hub отказ ({LABEL_J1}): preempted"


def test_l4_state_payload_carries_jobs_preempted(preempted_run: _Rig) -> None:
    assert preempted_run.merges, "state не публиковался"
    assert preempted_run.merges[-1][1].get("jobs_preempted", _NO_FIELD) == 1


def test_guard_l4_preempted_is_not_retried_and_next_job_goes(preempted_run: _Rig) -> None:
    """Сторож: без новых счётчиков — одно задание потеряно, один запрос на него, следующее ушло."""
    reg = preempted_run.reg
    assert _xs(preempted_run.calls) == [1.0, 2.0]
    assert (reg.jobs_dropped, reg.jobs_forwarded) == (1, 1)
    assert (preempted_run.calls[1].last_dropped_job, preempted_run.calls[1].forward_ok) == (
        f"{LABEL_J1}: preempted",
        False,
    )


# ------------------------------------------------------------------ #
# L5: лимит 0 — потеря сразу, как сегодня
# ------------------------------------------------------------------ #


def test_l5_limit_zero_loses_job_at_once() -> None:
    rig = _single(BUSY, limit=0)
    reg = rig.reg

    assert {
        "requests": len(rig.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
        "last_error": reg.last_error,
        "last_dropped_job": reg.last_dropped_job,
        "refused_incidents": len(rig.incidents_by("robot_io.forward.refused")),
        "state_publishes": rig.merges_before_stop,
    } == {
        "requests": 1,
        "jobs_dropped": 1,
        "hub_errors": 1,
        "hub_busy_retries": 0,
        "last_error": "executor_busy",
        "last_dropped_job": f"{LABEL_J1}: executor_busy",
        "refused_incidents": 1,
        "state_publishes": 1,
    }


def test_guard_l5_limit_zero_loses_job_at_once_without_new_fields() -> None:
    rig = _single(BUSY, limit=0)
    reg = rig.reg

    assert {
        "requests": len(rig.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "last_error": reg.last_error,
        "last_dropped_job": reg.last_dropped_job,
        "refused_incidents": len(rig.incidents_by("robot_io.forward.refused")),
        "state_publishes": rig.merges_before_stop,
    } == {
        "requests": 1,
        "jobs_dropped": 1,
        "hub_errors": 1,
        "last_error": "executor_busy",
        "last_dropped_job": f"{LABEL_J1}: executor_busy",
        "refused_incidents": 1,
        "state_publishes": 1,
    }


@pytest.mark.parametrize("limit", [0, 2, 7])
def test_l5_register_takes_limit_from_config(limit: int) -> None:
    plugin, _ctx, _services = _make(limit)

    assert _field(plugin._reg, "hub_busy_retry_limit") == limit


def test_l7_register_default_limit_is_25_and_counters_start_at_zero() -> None:
    plugin, _ctx, _services = _make()

    assert {
        "hub_busy_retry_limit": _field(plugin._reg, "hub_busy_retry_limit"),
        "hub_busy_retries": _field(plugin._reg, "hub_busy_retries"),
        "jobs_preempted": _field(plugin._reg, "jobs_preempted"),
    } == {"hub_busy_retry_limit": 25, "hub_busy_retries": 0, "jobs_preempted": 0}


# ------------------------------------------------------------------ #
# L6: лимит исчерпан; счёт повторов у каждого задания свой
# ------------------------------------------------------------------ #


def test_l6_requests_are_j1_three_times_then_j2_twice(limit2_run: _Rig) -> None:
    assert limit2_run.reached, "оба задания не обработаны за 4 с"
    assert _xs(limit2_run.calls) == [1.0, 1.0, 1.0, 2.0, 2.0]


def test_l6_retry_count_restarts_for_second_job(limit2_run: _Rig) -> None:
    reg = limit2_run.reg
    assert {
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "jobs_forwarded": reg.jobs_forwarded,
    } == {"hub_busy_retries": 3, "jobs_dropped": 1, "hub_errors": 1, "jobs_forwarded": 1}


# ------------------------------------------------------------------ #
# L7: умолчание 25 повторов с паузой 0,2 с
# ------------------------------------------------------------------ #


def test_l7_default_limit_gives_26_requests_and_one_loss(default_limit_run: _Rig) -> None:
    reg = default_limit_run.reg
    assert default_limit_run.reached, "задание не обработано за 12 с (при паузе 1 с поток идёт 25 с)"
    assert {
        "requests": len(default_limit_run.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
    } == {"requests": 26, "jobs_dropped": 1, "hub_errors": 1, "hub_busy_retries": 25}


def test_l7_25_retries_take_about_5_seconds(default_limit_run: _Rig) -> None:
    calls = default_limit_run.calls
    assert len(calls) == 26, f"запросов {len(calls)}, ожидалось 26"
    elapsed = calls[25].t - calls[0].t
    assert 4.9 <= elapsed <= 8.0, f"от 1-го до 26-го запроса {elapsed:.2f} с"


# ------------------------------------------------------------------ #
# L8: срок запроса не повторяется
# ------------------------------------------------------------------ #


def test_l8_request_timeout_is_not_retried() -> None:
    rig = _single(TIMEOUT)
    reg = rig.reg

    assert {
        "requests": len(rig.calls),
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "last_error": reg.last_error,
    } == {"requests": 1, "hub_busy_retries": 0, "jobs_dropped": 1, "hub_errors": 1, "last_error": "timeout"}


def test_guard_l8_request_timeout_is_not_retried_without_new_fields() -> None:
    rig = _single(TIMEOUT)
    reg = rig.reg

    assert {
        "requests": len(rig.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "last_error": reg.last_error,
    } == {"requests": 1, "jobs_dropped": 1, "hub_errors": 1, "last_error": "timeout"}


# ------------------------------------------------------------------ #
# L9: пауза плагина во время повторов
# ------------------------------------------------------------------ #


def test_l9_pause_holds_the_job_and_retry_goes_right_after_resume() -> None:
    rig = _Rig(default=BUSY, limit=2)
    marks: dict[str, float] = {}
    timers: list[threading.Timer] = []

    def release() -> None:
        marks["cleared"] = time.monotonic()  # метка ДО снятия: запрос возможен только после неё
        rig.pause.clear()

    def raise_pause() -> None:
        rig.pause.set()
        marks["paused"] = time.monotonic()
        timer = threading.Timer(0.5, release)
        timer.daemon = True
        timers.append(timer)
        timer.start()

    rig.hub.hooks[0] = raise_pause
    rig.process(J1)
    try:
        rig.play(lambda: rig.handled >= 1, timeout=4.0, settle=0.15)
    finally:
        for timer in timers:
            timer.cancel()

    calls = rig.calls
    assert len(calls) == 3, f"запросов {len(calls)}, ожидалось 3 (первый и два повтора)"
    assert "cleared" in marks, "пауза не была снята таймером"
    assert [c for c in calls[1:] if marks["paused"] < c.t < marks["cleared"]] == [], "запрос ушёл во время паузы"
    after_resume = calls[1].t - marks["cleared"]
    assert 0.0 <= after_resume <= 0.15, f"2-й запрос через {after_resume:.3f} с после снятия паузы"
    assert _field(rig.reg, "hub_busy_retries") == 2
    assert rig.reg.jobs_dropped == 1


# ------------------------------------------------------------------ #
# L10: stop_event во время ожидания повтора
# ------------------------------------------------------------------ #


def test_l10_stop_during_retry_wait_exits_fast_and_counts_loss_once() -> None:
    rig = _Rig(default=BUSY)
    marks: dict[str, float] = {}
    timers: list[threading.Timer] = []

    def fire_stop() -> None:
        marks["stop"] = time.monotonic()
        rig.stop.set()

    def arm_timer() -> None:
        timer = threading.Timer(0.05, fire_stop)
        timer.daemon = True
        timers.append(timer)
        timer.start()

    rig.hub.hooks[1] = arm_timer
    rig.process(J1)
    try:
        rig.play(lambda: rig.t_exit is not None, timeout=3.0, settle=0.1)
    finally:
        for timer in timers:
            timer.cancel()

    assert "stop" in marks, "2-го запроса не было: stop не подан"
    assert rig.t_exit is not None
    exit_after = rig.t_exit - marks["stop"]
    reg = rig.reg
    assert exit_after < 0.1, f"форвардер вышел через {exit_after:.3f} с после stop.set()"
    assert [c for c in rig.calls if c.t >= marks["stop"]] == [], "запрос после stop"
    assert {
        "requests": len(rig.calls),
        "jobs_dropped": reg.jobs_dropped,
        "last_dropped_job": reg.last_dropped_job,
        "forward_ok": reg.forward_ok,
        "hub_errors": reg.hub_errors,
        "retry_stopped_incidents": len(rig.incidents_by("robot_io.forward.retry_stopped")),
    } == {
        "requests": 2,
        "jobs_dropped": 1,
        "last_dropped_job": f"{LABEL_J1}: останов во время повторов",
        "forward_ok": False,
        "hub_errors": 0,
        "retry_stopped_incidents": 1,
    }


# ------------------------------------------------------------------ #
# L11: shutdown (без stop_event) во время повторов
# ------------------------------------------------------------------ #


def test_l11_shutdown_without_stop_event_counts_loss_once_and_sends_nothing_after() -> None:
    rig = _Rig(default=BUSY)
    rig.process(J1)
    rig.start()
    try:
        assert _wait_until(lambda: len(rig.calls) >= 2, 3.0), "2-го запроса не было: shutdown звать не во что"
        _call(lambda: rig.plugin.shutdown(rig.ctx), "shutdown")
        returned = time.monotonic()
        calls_at_return = len(rig.calls)
        landed = _wait_until(lambda: rig.reg.jobs_dropped >= 1, 0.3)
        landed_after = time.monotonic() - returned
        time.sleep(0.4)  # запрос после shutdown пришёл бы в пределах одной паузы повтора
        calls_after = len(rig.calls)
    finally:
        rig.finish()

    reg = rig.reg
    assert landed, "потеря не учтена за 0,3 с после возврата shutdown"
    assert landed_after <= 0.3
    assert calls_after == calls_at_return, f"запросов после shutdown: {calls_after - calls_at_return}"
    assert {
        "jobs_dropped": reg.jobs_dropped,
        "forwarded_plus_dropped": reg.jobs_forwarded + reg.jobs_dropped,
        "in_flight_at_stop_incidents": len(rig.incidents_by("robot_io.forward.in_flight_at_stop")),
        "last_dropped_job": reg.last_dropped_job,
        "forward_ok": reg.forward_ok,
        "hub_errors": reg.hub_errors,
        "retry_stopped_incidents": len(rig.incidents_by("robot_io.forward.retry_stopped")),
    } == {
        "jobs_dropped": 1,
        "forwarded_plus_dropped": 1,
        "in_flight_at_stop_incidents": 1,
        "last_dropped_job": f"{LABEL_J1}: останов во время повторов",
        "forward_ok": False,
        "hub_errors": 0,
        "retry_stopped_incidents": 1,
    }


# ------------------------------------------------------------------ #
# L12 / L13: прочие отказы и исключения — как сегодня
# ------------------------------------------------------------------ #


def test_l12_system_stopping_is_not_retried() -> None:
    rig = _single(STOPPING)
    reg = rig.reg

    assert {
        "requests": len(rig.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
        "jobs_preempted": _field(reg, "jobs_preempted"),
    } == {"requests": 1, "jobs_dropped": 1, "hub_errors": 1, "hub_busy_retries": 0, "jobs_preempted": 0}


def test_guard_l12_system_stopping_is_not_retried_without_new_fields() -> None:
    rig = _single(STOPPING)
    reg = rig.reg

    assert {"requests": len(rig.calls), "jobs_dropped": reg.jobs_dropped, "hub_errors": reg.hub_errors} == {
        "requests": 1,
        "jobs_dropped": 1,
        "hub_errors": 1,
    }


def test_l13_request_exception_is_not_retried() -> None:
    rig = _single(None, raises=RuntimeError("hub-exploded"))
    reg = rig.reg

    assert {
        "requests": len(rig.calls),
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "last_error": reg.last_error,
        "forward_incidents": len(rig.incidents_by("robot_io.forward")),
    } == {
        "requests": 1,
        "hub_busy_retries": 0,
        "jobs_dropped": 1,
        "hub_errors": 1,
        "last_error": "hub-exploded",
        "forward_incidents": 1,
    }


def test_guard_l13_request_exception_is_not_retried_without_new_fields() -> None:
    rig = _single(None, raises=RuntimeError("hub-exploded"))
    reg = rig.reg

    assert {
        "requests": len(rig.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "last_error": reg.last_error,
        "forward_incidents": len(rig.incidents_by("robot_io.forward")),
    } == {"requests": 1, "jobs_dropped": 1, "hub_errors": 1, "last_error": "hub-exploded", "forward_incidents": 1}


# ------------------------------------------------------------------ #
# L14: лимит читается живьём на каждом решении о повторе
# ------------------------------------------------------------------ #


def test_l14_limit_written_during_run_is_honoured_at_next_decision() -> None:
    rig = _Rig(default=BUSY)
    write_errors: list[BaseException] = []

    def lower_limit() -> None:
        try:
            rig.plugin._reg.hub_busy_retry_limit = 0
        except BaseException as exc:  # noqa: BLE001 - на старом коде поля нет: фиксируем, не роняем форвардер
            write_errors.append(exc)

    rig.hub.hooks[1] = lower_limit  # внутри 2-го запроса, до возврата ответа
    rig.process(J1)
    rig.play(lambda: rig.handled >= 1, timeout=2.0, settle=0.5)
    reg = rig.reg

    assert write_errors == [], f"запись лимита в регистр не удалась: {write_errors}"
    assert {
        "requests": len(rig.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_errors": reg.hub_errors,
        "last_dropped_job": reg.last_dropped_job,
    } == {"requests": 2, "jobs_dropped": 1, "hub_errors": 1, "last_dropped_job": f"{LABEL_J1}: executor_busy"}


# ------------------------------------------------------------------ #
# Настоящая проводка: start() создаёт воркера, воркер читает лимит из config
# ------------------------------------------------------------------ #


def test_wire_start_builds_worker_that_retries_with_limit_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _Hub(default=BUSY)

    def make_client(_ctx, *, target_process, origin):
        assert (target_process, origin) == ("devices", "line")
        return hub

    monkeypatch.setattr(_CLIENT_PATH, make_client)
    rig = _Rig(limit=1)
    _call(lambda: rig.plugin.start(rig.ctx), "start")
    hub.bind(rig.plugin)
    rig.hub = hub
    rig.process(J1)
    target = rig.services.worker_manager.workers["job_forwarder"]
    rig.start(target)
    try:
        assert _wait_until(lambda: rig.handled >= 1, 3.0), "задание не обработано"
        time.sleep(0.3)
    finally:
        rig.finish()

    reg = rig.reg
    assert {
        "requests": len(hub.calls),
        "jobs_dropped": reg.jobs_dropped,
        "hub_busy_retries": _field(reg, "hub_busy_retries"),
        "hub_busy_retry_limit": _field(reg, "hub_busy_retry_limit"),
    } == {"requests": 2, "jobs_dropped": 1, "hub_busy_retries": 1, "hub_busy_retry_limit": 1}
