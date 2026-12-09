"""Слепая приёмка RIO1b до реализации: пауза прогона (``run_event.clear()``) снимает задания ``robot_io``.

Спецификация — только приёмочный текст задания ``tasks/RIO1b.md`` (DESIGN Д1–Д6, REDS 1–12). Кода правки
автор тестов не видел; ``pause``/``resume``/``_paused``/``_pause_epoch`` не читал. Судим только наблюдаемое:
запросы к фейку хаба, регистры (``jobs_dropped``, ``jobs_forwarded``, ``jobs_preempted``, ``hub_errors``,
``queue_len``, ``last_dropped_job``), инциденты на ``services.track_error``, ``plugin.state``, ``_in_flight``.
К новым атрибутам (``_paused``, ``_pause_epoch``) тесты не обращаются.

Стенд: ``_Rig``/``_Hub`` из ``test_robot_io_hub_busy.py`` (настоящие ``PluginContext``, ``RobotIoPlugin`` и
``_forwarder_loop``; фейк только клиент хаба и слоты services). Для REDS 12 — настоящий ``PluginOrchestrator`` +
``MockProcessServices``. Всё, что может зависнуть, идёт в daemon-потоке с ``join``-дедлайном ``_DEADLINE_S``.
Ожидаемые значения — литералы. «Роботу ноль» = хабу ноль новых запросов.

Охранные тесты (``test_guard_*``): поведение, которое должно сохраниться; на старом коде зелёные.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.process_module.plugins.base import PluginState
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices
from Plugins.io.robot_io.tests.test_robot_io_hub_busy import (
    BUSY,
    J1,
    J2,
    J3,
    LABEL_J1,
    LABEL_J2,
    OK,
    _Hub,
    _job,
    _Rig,
    _wait,
)

_DEADLINE_S = 5.0
_PAUSE_REASON = "пауза прогона"
_CANCELLED = "robot_io.forward.cancelled"
_RETRY_STOPPED = "robot_io.forward.retry_stopped"
_IN_FLIGHT_AT_STOP = "robot_io.forward.in_flight_at_stop"
LABEL_J3 = "буква 'А', ячейка 3"
REFUSED: dict[str, Any] = {"success": False, "error": "robot_fault", "status": "error", "message": "робот не готов"}

HOWS = ["pause", "_do_pause"]


# ------------------------------------------------------------------ #
# Стенд
# ------------------------------------------------------------------ #


def _rig(**kwargs: Any) -> _Rig:
    """``_Rig`` с плагином в RUNNING (как перед ``pause`` оркестратора) и записью ``ctx.log_error``."""
    rig = _Rig(**kwargs)
    rig.plugin.state = PluginState.RUNNING
    logged: list[str] = []
    rig.errors_logged = logged  # type: ignore[attr-defined]
    # ctx.log_error связан со services.log_error при создании контекста: подменяем на самом ctx
    rig.ctx.log_error = lambda message, **kw: logged.append(str(message))  # type: ignore[method-assign]
    return rig


def _bounded[T](fn: Callable[[], T], deadline: float = _DEADLINE_S) -> T:
    """Вызов в daemon-потоке с дедлайном: зависание = красный тест, не зависший прогон. Исключение пробрасывается."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - переносим в поток теста
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(deadline)
    if thread.is_alive():
        pytest.fail(f"вызов завис дольше {deadline} с")
    if "error" in box:
        raise box["error"]
    return box["result"]


def _pause(rig: _Rig, how: str) -> None:
    if how == "pause":
        _bounded(lambda: rig.plugin.pause(rig.ctx))
    else:
        _bounded(lambda: rig.plugin._do_pause(rig.ctx))


def _resume(rig: _Rig, how: str) -> None:
    if how == "pause":
        _bounded(lambda: rig.plugin.resume(rig.ctx))
    else:
        _bounded(lambda: rig.plugin._do_resume(rig.ctx))


def _counters(rig: _Rig) -> dict[str, Any]:
    reg = rig.reg
    return {
        "jobs_forwarded": reg.jobs_forwarded,
        "jobs_dropped": reg.jobs_dropped,
        "jobs_preempted": reg.jobs_preempted,
        "hub_errors": reg.hub_errors,
        "queue_len": reg.queue_len,
    }


def _record_texts(rig: _Rig) -> list[str]:
    """Каждый инцидент одной строкой: контекст, текст исключения, поля payload."""
    return [f"{context} | {text}" for context, text in rig.services.incidents]


def _mentions_pause(text: str) -> bool:
    """Причина паузы названа (в любом падеже): «пауза/паузе/паузы прогона»."""
    low = text.lower()
    return "пауз" in low and "прогон" in low


def _gated_first_request(rig: _Rig) -> tuple[threading.Event, threading.Event]:
    """Первый запрос к хабу «в полёте»: ждёт ``gate``; ``entered`` — запрос начался. Ответ — по сценарию хаба."""
    entered, gate = threading.Event(), threading.Event()

    def hook() -> None:
        entered.set()
        gate.wait(_DEADLINE_S)

    rig.hub.hooks[0] = hook
    return entered, gate


def _hand_and_queue(rig: _Rig) -> None:
    """J1 в руках форвардера (ждёт повтор после executor_busy), J2 и J3 в очереди."""
    rig.process(J1)
    rig.start()
    assert _wait(lambda: len(rig.hub.calls) >= 1), "J1 не дошёл до хаба"
    rig.process(J2, J3)
    assert _wait(lambda: rig.reg.queue_len == 2), "J2/J3 не встали в очередь"


# ------------------------------------------------------------------ #
# RED 1: повтор после executor_busy, затем пауза
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("how", HOWS)
def test_retry_after_busy_is_not_sent_after_pause(how: str) -> None:
    rig = _rig()
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: len(rig.hub.calls) >= 1)
        _pause(rig, how)
        rig.hub.release.set()  # робот свободен: повтор, будь он послан, прошёл бы
        _wait(lambda: rig.reg.jobs_dropped >= 1, 2.0)
        time.sleep(0.6)  # три периода повтора
    finally:
        rig.finish()

    assert {"requests": len(rig.hub.calls), **_counters(rig)} == {
        "requests": 1,
        "jobs_forwarded": 0,
        "jobs_dropped": 1,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


def test_guard_do_pause_still_moves_state_to_paused() -> None:
    rig = _rig()
    rig.process(J1)
    _pause(rig, "_do_pause")
    assert rig.plugin.state is PluginState.PAUSED


# ------------------------------------------------------------------ #
# RED 2: очередь из трёх заданий
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("how", HOWS)
def test_pause_drops_three_jobs_and_names_the_pause_reason(how: str) -> None:
    rig = _rig()
    try:
        _hand_and_queue(rig)
        _pause(rig, how)
        rig.hub.release.set()
        _wait(lambda: rig.reg.jobs_dropped >= 3, 2.0)
        time.sleep(0.6)
    finally:
        rig.finish()

    assert {"requests": len(rig.hub.calls), **_counters(rig)} == {
        "requests": 1,
        "jobs_forwarded": 0,
        "jobs_dropped": 3,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


def test_pause_last_dropped_job_carries_pause_reason_not_stop_reason() -> None:
    rig = _rig()
    try:
        _hand_and_queue(rig)
        _pause(rig, "pause")
        _wait(lambda: rig.reg.jobs_dropped >= 3, 2.0)
        time.sleep(0.3)
    finally:
        rig.finish()

    assert _PAUSE_REASON in rig.reg.last_dropped_job
    assert "отменено при останове" not in rig.reg.last_dropped_job
    assert "останов во время повторов" not in rig.reg.last_dropped_job


def test_pause_health_records_name_pause_not_stop_and_are_at_most_two() -> None:
    """Записи: агрегат очереди + задание в руках (не больше двух, не меньше одной); причина паузы, не останова."""
    rig = _rig()
    try:
        _hand_and_queue(rig)
        _pause(rig, "pause")
        _wait(lambda: rig.reg.jobs_dropped >= 3, 2.0)
        time.sleep(0.3)
    finally:
        rig.finish()

    texts = _record_texts(rig)
    assert 1 <= len(texts) <= 2, texts
    assert all(_mentions_pause(text) for text in texts), texts
    assert not any("отменено при останове" in text or "останов во время повторов" in text for text in texts), texts
    assert _CANCELLED not in rig.services.contexts() and _RETRY_STOPPED not in rig.services.contexts()


# ------------------------------------------------------------------ #
# RED 3: pause + resume, новое задание уходит, сброшенные не возвращаются
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("how", HOWS)
def test_after_pause_and_resume_new_job_goes_and_dropped_ones_do_not_return(how: str) -> None:
    rig = _rig()
    try:
        _hand_and_queue(rig)
        _pause(rig, how)
        _resume(rig, how)
        rig.hub.release.set()
        rig.process(J3)
        assert _wait(lambda: rig.reg.jobs_forwarded >= 1, 3.0)
        time.sleep(0.5)  # возврат сброшенных J1/J2 пришёл бы в пределах повторов/опроса
    finally:
        rig.finish()

    assert {"sent_x_mm": rig.hub.xs(), **_counters(rig)} == {
        "sent_x_mm": [1.0, 3.0],  # J1 один раз (до паузы) и новое J3; J2 не ушло ни разу
        "jobs_forwarded": 1,
        "jobs_dropped": 3,  # J1 (в руках) + J2 + J3 (очередь); поправка лида: ожидание 2 было ошибкой модели тестера
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


# ------------------------------------------------------------------ #
# RED 4: приём во время паузы
# ------------------------------------------------------------------ #


def test_enqueue_during_pause_refuses_loudly_without_raising_and_sends_nothing() -> None:
    rig = _rig()
    _pause(rig, "pause")
    _bounded(lambda: rig.process(J1))  # исключения наружу нет

    rig.start()
    try:
        time.sleep(0.4)  # форвардер, будь задание в очереди, взял бы его за 0,02 с
    finally:
        rig.finish()

    assert {"requests": len(rig.hub.calls), "records": len(rig.services.incidents), **_counters(rig)} == {
        "requests": 0,
        "records": 1,
        "jobs_forwarded": 0,
        "jobs_dropped": 1,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


def test_enqueue_during_pause_names_the_job_and_pause_reason() -> None:
    rig = _rig()
    _pause(rig, "pause")
    _bounded(lambda: rig.process(J1))

    assert rig.reg.last_dropped_job == f"{LABEL_J1}: {_PAUSE_REASON}"


def test_enqueue_during_pause_refuses_each_job_with_its_own_count() -> None:
    rig = _rig()
    _pause(rig, "pause")
    _bounded(lambda: rig.process(J1, J2, J3))

    assert {
        "jobs_dropped": rig.reg.jobs_dropped,
        "records": len(rig.services.incidents),
        "queue_len": rig.reg.queue_len,
    } == {
        "jobs_dropped": 3,
        "records": 3,
        "queue_len": 0,
    }


# ------------------------------------------------------------------ #
# RED 5: pause_event без pause (сценарий Е) — без изменений
# ------------------------------------------------------------------ #


def test_guard_pause_event_holds_queued_job_and_releases_it_after_clear() -> None:
    rig = _rig()
    rig.hub.release.set()
    rig.pause.set()
    rig.process(J1)
    rig.start()
    try:
        time.sleep(0.4)
        held = {"requests": len(rig.hub.calls), "jobs_dropped": rig.reg.jobs_dropped, "queue_len": rig.reg.queue_len}
        rig.pause.clear()
        assert _wait(lambda: rig.reg.jobs_forwarded >= 1, 3.0)
    finally:
        rig.finish()

    assert held == {"requests": 0, "jobs_dropped": 0, "queue_len": 1}
    assert {"requests": len(rig.hub.calls), **_counters(rig)} == {
        "requests": 1,
        "jobs_forwarded": 1,
        "jobs_dropped": 0,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


def test_guard_pause_event_during_retry_wait_holds_retry_and_releases_it_after_clear() -> None:
    rig = _rig()
    rig.hub.hooks[0] = rig.pause.set  # пауза воркера приходит во время 1-го запроса
    rig.process(J1)
    rig.start()
    try:
        assert _wait(lambda: len(rig.hub.calls) >= 1)
        time.sleep(0.5)  # два периода повтора
        held = {"requests": len(rig.hub.calls), "jobs_dropped": rig.reg.jobs_dropped}
        rig.hub.release.set()
        rig.pause.clear()
        assert _wait(lambda: rig.reg.jobs_forwarded >= 1, 3.0)
    finally:
        rig.finish()

    assert held == {"requests": 1, "jobs_dropped": 0}
    assert {
        "requests": len(rig.hub.calls),
        "jobs_forwarded": rig.reg.jobs_forwarded,
        "jobs_dropped": rig.reg.jobs_dropped,
    } == {
        "requests": 2,
        "jobs_forwarded": 1,
        "jobs_dropped": 0,
    }


# ------------------------------------------------------------------ #
# RED 6: shutdown как раньше; pause, затем shutdown
# ------------------------------------------------------------------ #


def test_guard_shutdown_accounts_all_three_as_before() -> None:
    rig = _rig()
    try:
        _hand_and_queue(rig)
        rig.shutdown()
        _wait(lambda: rig.reg.jobs_dropped >= 3, 2.0)
        time.sleep(0.4)
    finally:
        rig.finish()

    contexts = rig.services.contexts()
    assert {
        "requests": len(rig.hub.calls),
        "jobs_dropped": rig.reg.jobs_dropped,
        "jobs_forwarded": rig.reg.jobs_forwarded,
        "cancelled": contexts.count(_CANCELLED),
        "retry_stopped": contexts.count(_RETRY_STOPPED),
        "in_flight_at_stop": contexts.count(_IN_FLIGHT_AT_STOP),
    } == {
        "requests": 1,
        "jobs_dropped": 3,
        "jobs_forwarded": 0,
        "cancelled": 1,
        "retry_stopped": 1,
        "in_flight_at_stop": 1,
    }
    cancelled_text = next(text for context, text in rig.services.incidents if context == _CANCELLED)
    assert cancelled_text == f"RobotIoPlugin: отменено при останове заданий: 2: {LABEL_J2}; {LABEL_J3}"
    assert rig.reg.last_dropped_job in {
        f"{LABEL_J3}: отменено при останове",
        f"{LABEL_J1}: останов во время повторов",
    }


def test_pause_then_shutdown_counts_each_job_once() -> None:
    rig = _rig()
    try:
        _hand_and_queue(rig)
        _pause(rig, "pause")
        assert _wait(lambda: rig.reg.jobs_dropped == 3, 2.0), "пауза не учла три задания до shutdown"
        rig.shutdown()
        time.sleep(0.5)
    finally:
        rig.finish()

    contexts = rig.services.contexts()
    assert {
        "requests": len(rig.hub.calls),
        "jobs_dropped": rig.reg.jobs_dropped,
        "jobs_forwarded": rig.reg.jobs_forwarded,
        "cancelled": contexts.count(_CANCELLED),
        "retry_stopped": contexts.count(_RETRY_STOPPED),
        "in_flight_at_stop": contexts.count(_IN_FLIGHT_AT_STOP),
    } == {
        "requests": 1,
        "jobs_dropped": 3,
        "jobs_forwarded": 0,
        "cancelled": 0,  # shutdown на пустой очереди ничего не отменяет
        "retry_stopped": 0,  # задание в руках уже учтено паузой
        "in_flight_at_stop": 0,
    }


# ------------------------------------------------------------------ #
# RED 7: гонка pause из другого потока; pause из потока форвардера
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("threads", [1, 2])
@pytest.mark.parametrize("delay", [0.0, 0.1, 0.19, 0.21])
def test_race_pause_from_other_thread_counts_each_job_once_and_hangs_nowhere(delay: float, threads: int) -> None:
    """Пауза в разные фазы повтора (0,2 с): до, у границы, после. Один или два потока паузы сразу."""
    rig = _rig()
    try:
        _hand_and_queue(rig)
        time.sleep(delay)
        barrier = threading.Barrier(threads)

        def pauser() -> None:
            barrier.wait(_DEADLINE_S)
            rig.plugin.pause(rig.ctx)

        workers = [threading.Thread(target=pauser, daemon=True) for _ in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(_DEADLINE_S)
            assert not worker.is_alive(), "pause завис"
        _wait(lambda: rig.reg.jobs_dropped >= 3, 2.0)
        time.sleep(0.6)
    finally:
        rig.finish()

    assert {**_counters(rig), "in_flight": rig.plugin._in_flight} == {
        "jobs_forwarded": 0,
        "jobs_dropped": 3,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
        "in_flight": None,
    }
    assert set(rig.hub.xs()) == {1.0}, f"робот получил ждавшее задание: {rig.hub.xs()}"
    assert len(rig.hub.calls) <= 2


def test_pause_called_from_forwarder_thread_does_not_deadlock() -> None:
    """``hooks[0]`` (внутри запроса J1, поток форвардера) зовёт ``pause``: взаимоблокировки нет, три задания учтены."""
    rig = _rig()
    rig.hub.hooks[0] = lambda: rig.plugin.pause(rig.ctx)
    rig.process(J1, J2, J3)
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_dropped >= 3, 3.0), "три задания не учтены: форвардер завис в pause?"
        time.sleep(0.6)
    finally:
        rig.finish()  # поток обязан выйти по stop: иначе взаимоблокировка

    assert {"requests": len(rig.hub.calls), **_counters(rig), "in_flight": rig.plugin._in_flight} == {
        "requests": 1,
        "jobs_forwarded": 0,
        "jobs_dropped": 3,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
        "in_flight": None,
    }


# ------------------------------------------------------------------ #
# RED 8: задание в полёте к моменту pause (запрос блокирован на gate; pause из потока теста)
# ------------------------------------------------------------------ #


def _run_in_flight_pause(reply: dict) -> _Rig:
    rig = _rig(hub=_Hub(script={0: reply}, default=BUSY))
    entered, gate = _gated_first_request(rig)
    rig.process(J1)
    rig.start()
    try:
        assert entered.wait(3.0), "запрос не начался"
        _pause(rig, "pause")  # форвардер ждёт ответа: pause не должен ждать его
        gate.set()
        _wait(lambda: rig.reg.jobs_forwarded + rig.reg.jobs_dropped >= 1, 3.0)
        time.sleep(0.6)
    finally:
        gate.set()
        rig.finish()
    return rig


def test_guard_in_flight_ok_reply_is_forwarded_not_lost() -> None:
    rig = _run_in_flight_pause(OK)

    assert {"requests": len(rig.hub.calls), **_counters(rig)} == {
        "requests": 1,
        "jobs_forwarded": 1,
        "jobs_dropped": 0,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


def test_in_flight_busy_reply_is_not_retried_and_counts_once_with_pause_reason() -> None:
    rig = _run_in_flight_pause(BUSY)

    assert {"requests": len(rig.hub.calls), **_counters(rig)} == {
        "requests": 1,
        "jobs_forwarded": 0,
        "jobs_dropped": 1,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }
    assert rig.reg.last_dropped_job == f"{LABEL_J1}: {_PAUSE_REASON}"


def test_guard_in_flight_refusal_counts_hub_error_as_before() -> None:
    rig = _run_in_flight_pause(REFUSED)

    assert {"requests": len(rig.hub.calls), "last_error": rig.reg.last_error, **_counters(rig)} == {
        "requests": 1,
        "last_error": "робот не готов",
        "jobs_forwarded": 0,
        "jobs_dropped": 1,
        "jobs_preempted": 0,
        "hub_errors": 1,
        "queue_len": 0,
    }


# ------------------------------------------------------------------ #
# RED 9: мигание pause -> resume внутри одного запроса
# ------------------------------------------------------------------ #


@pytest.mark.parametrize("how", HOWS)
def test_blink_pause_resume_inside_one_request_does_not_retry_busy_job(how: str) -> None:
    rig = _rig()
    entered, gate = _gated_first_request(rig)
    rig.process(J1)
    rig.start()
    try:
        assert entered.wait(3.0), "запрос не начался"
        _pause(rig, how)
        _resume(rig, how)
        gate.set()  # ответ executor_busy приходит после того, как флаг уже снят
        _wait(lambda: rig.reg.jobs_dropped >= 1, 3.0)
        time.sleep(0.7)  # три периода повтора
    finally:
        gate.set()
        rig.finish()

    assert {"requests": len(rig.hub.calls), **_counters(rig)} == {
        "requests": 1,
        "jobs_forwarded": 0,
        "jobs_dropped": 1,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


# ------------------------------------------------------------------ #
# RED 10: тишина
# ------------------------------------------------------------------ #

_ZERO = {"jobs_forwarded": 0, "jobs_dropped": 0, "jobs_preempted": 0, "hub_errors": 0, "queue_len": 0}


def test_guard_pause_on_empty_queue_before_first_job_is_silent() -> None:
    rig = _rig()
    _pause(rig, "pause")

    assert (rig.services.incidents, _counters(rig), rig.reg.last_dropped_job) == ([], _ZERO, "")


def test_guard_pause_on_empty_queue_with_idle_forwarder_is_silent() -> None:
    rig = _rig()
    rig.process(J1)
    rig.hub.release.set()
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_forwarded >= 1, 3.0)
        _pause(rig, "pause")
        time.sleep(0.3)
    finally:
        rig.finish()

    assert (rig.services.incidents, _counters(rig)) == ([], {**_ZERO, "jobs_forwarded": 1})


def test_repeated_pause_counts_the_queue_once() -> None:
    rig = _rig()
    rig.process(J1, J2)
    _pause(rig, "pause")
    after_first = (_counters(rig), len(rig.services.incidents))
    _pause(rig, "pause")
    _pause(rig, "pause")

    assert after_first == ({**_ZERO, "jobs_dropped": 2}, 1)  # агрегат: одна запись на всю очередь
    assert (_counters(rig), len(rig.services.incidents)) == ({**_ZERO, "jobs_dropped": 2}, 1)


def test_guard_resume_without_pause_changes_nothing() -> None:
    rig = _rig()
    rig.plugin.state = PluginState.PAUSED  # _do_resume зовётся оркестратором только из PAUSED
    _resume(rig, "_do_resume")
    rig.process(J1)
    rig.hub.release.set()
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_forwarded >= 1, 3.0)
    finally:
        rig.finish()

    assert (rig.services.incidents, _counters(rig)) == ([], {**_ZERO, "jobs_forwarded": 1})


# ------------------------------------------------------------------ #
# RED 11: отказ учёта внутри pause не выпускается наружу
# ------------------------------------------------------------------ #


def _boom(*args: Any, **kwargs: Any) -> None:
    raise RuntimeError("report_error сломан")


def test_failing_accounting_in_pause_does_not_escape_and_state_goes_paused() -> None:
    rig = _rig()
    rig.process(J1)  # форвардер не запущен: задание в очереди
    rig.ctx.health.report_error = _boom  # type: ignore[method-assign]

    _pause(rig, "_do_pause")  # исключение наружу = красный тест (``_bounded`` его пробрасывает)

    assert {"state": rig.plugin.state, **_counters(rig)} == {
        "state": PluginState.PAUSED,
        "jobs_forwarded": 0,
        "jobs_dropped": 1,  # учёт до отказа записи уже сделан
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


def test_failing_accounting_in_pause_is_logged_via_ctx_log_error() -> None:
    rig = _rig()
    rig.process(J1)
    rig.ctx.health.report_error = _boom  # type: ignore[method-assign]

    _pause(rig, "pause")

    assert any("report_error сломан" in line for line in rig.errors_logged), rig.errors_logged


def test_after_failing_pause_resume_clears_the_flag_and_new_job_goes() -> None:
    rig = _rig()
    rig.process(J1)
    original = rig.ctx.health.report_error
    rig.ctx.health.report_error = _boom  # type: ignore[method-assign]
    _pause(rig, "_do_pause")
    rig.ctx.health.report_error = original  # type: ignore[method-assign]

    _resume(rig, "_do_resume")
    rig.process(J2)
    rig.hub.release.set()
    rig.start()
    try:
        assert _wait(lambda: rig.reg.jobs_forwarded >= 1, 3.0), "новое задание не ушло: флаг паузы залип"
        time.sleep(0.3)
    finally:
        rig.finish()

    assert {"sent_x_mm": rig.hub.xs(), "state": rig.plugin.state, **_counters(rig)} == {
        "sent_x_mm": [2.0],  # J1 сброшен паузой и не вернулся
        "state": PluginState.RUNNING,
        "jobs_forwarded": 1,
        "jobs_dropped": 1,
        "jobs_preempted": 0,
        "hub_errors": 0,
        "queue_len": 0,
    }


# ------------------------------------------------------------------ #
# RED 12: сквозной — настоящий PluginOrchestrator + MockProcessServices
# ------------------------------------------------------------------ #


class _Real:
    """Настоящий оркестратор процесса ``layout`` с ``robot_io``; клиент хаба — фейк, форвардер — настоящий цикл."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.event.set()  # прогон идёт: плагин рождается RUNNING
        services = MockProcessServices(name="layout")
        services._current_process_status = "running"  # type: ignore[attr-defined]
        services._run_event = self.event  # type: ignore[attr-defined]
        services._run_watch_enabled = lambda: True  # type: ignore[attr-defined]
        self.orch = PluginOrchestrator(services=services)
        self.orch.load_and_configure_managers(
            [
                {
                    "plugin_class": "Plugins.io.robot_io.plugin.RobotIoPlugin",
                    "plugin_name": "robot_io",
                    "config": {"device_id": "robot_main"},
                }
            ]
        )
        self.orch.boot()
        self.plugin = self.orch.plugins[0]
        self.hub = _Hub()  # по умолчанию executor_busy; ``release`` -> ok
        self.plugin._client = self.hub
        self.stop = threading.Event()
        self.pause_event = threading.Event()
        self.thread = threading.Thread(
            target=lambda: self.plugin._forwarder_loop(self.stop, self.pause_event), daemon=True
        )
        self.thread.start()

    def reconcile(self) -> None:
        _bounded(self.orch.reconcile_run_event)

    def finish(self) -> None:
        self.stop.set()
        self.thread.join(_DEADLINE_S)
        assert not self.thread.is_alive(), "форвардер не вышел после stop"


def test_e2e_run_event_clear_pauses_plugin_and_drops_waiting_jobs() -> None:
    real = _Real()
    try:
        assert real.plugin.state is PluginState.RUNNING
        real.plugin.process([J1])
        assert _wait(lambda: len(real.hub.calls) >= 1), "J1 не дошёл до хаба"
        real.plugin.process([J2])

        real.event.clear()
        real.reconcile()
        real.hub.release.set()  # робот свободен
        reg = real.plugin._reg
        _wait(lambda: reg.jobs_dropped >= 2, 2.0)
        time.sleep(0.6)
    finally:
        real.finish()

    assert {
        "state": real.plugin.state,
        "requests": len(real.hub.calls),
        "jobs_forwarded": reg.jobs_forwarded,
        "jobs_dropped": reg.jobs_dropped,
        "queue_len": reg.queue_len,
    } == {"state": PluginState.PAUSED, "requests": 1, "jobs_forwarded": 0, "jobs_dropped": 2, "queue_len": 0}


def test_e2e_run_event_set_resumes_plugin_and_new_job_goes() -> None:
    real = _Real()
    try:
        real.plugin.process([J1])
        assert _wait(lambda: len(real.hub.calls) >= 1), "J1 не дошёл до хаба"
        real.event.clear()
        real.reconcile()
        _wait(lambda: real.plugin._reg.jobs_dropped >= 1, 2.0)

        real.event.set()
        real.reconcile()
        assert real.plugin.state is PluginState.RUNNING
        real.hub.release.set()
        real.plugin.process([_job(3, 3.0)])
        reg = real.plugin._reg
        assert _wait(lambda: reg.jobs_forwarded >= 1, 3.0), "новое задание не ушло после run_event.set()"
        time.sleep(0.4)
    finally:
        real.finish()

    assert {
        "state": real.plugin.state,
        "sent_x_mm": real.hub.xs(),
        "jobs_forwarded": reg.jobs_forwarded,
        "jobs_dropped": reg.jobs_dropped,
    } == {"state": PluginState.RUNNING, "sent_x_mm": [1.0, 3.0], "jobs_forwarded": 1, "jobs_dropped": 1}
