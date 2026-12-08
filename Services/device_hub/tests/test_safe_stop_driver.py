"""Hazard-тесты ``safe_stop`` исполнителя F1s: то, чего не покрывает слепая приёмка.

Purpose:
    Свои тесты исполнителя (задание F1s). Покрытие поверх ``test_safe_stop_blind_acceptance.py``: терминал
    ``failed`` на пути присоединения (в том числе ``reason: None`` -> пустой ``message``), исключение из
    ``current_seq`` и из ``wait`` присоединённого park, граница ``deadline == now`` (park не зовём), присоединение
    к уже закрытому park (терминал лежит в памяти итогов), повторный вход после ``done`` (новый park с новым
    ``seq``). Круг 2 (вердикт 2026-12-07, решения Р1-Р4): ``seq`` берётся из ответа ``call``, не из ``current_seq``
    до вызова; остаток срока у ``wait`` считается после приёма park; гонка двух входов с барьером внутри ``wait``
    и разными ``seq``; ``deadline`` = NaN / -inf -> park не зовём, +inf / 1e12 -> ожидание зажато в 60 с;
    настоящий ``RobotDriverV2`` на настоящих часах — ход домой дольше срока ``safe_stop``, park доезжает своим
    сроком; присоединение ко второму park настоящего драйвера (``seq == 2``).
    Настоящие часы нужны только сценарию «park переживает срок»: у остальных сценариев на настоящем драйвере
    ``FakeClock`` (срок самого park не истекает под нагрузкой машины).

Public API:
    Только тесты ``test_*``.

Stability: lite

Допущения теста (не из критериев — выбраны мной):
    * Блокирующие вызовы — в daemon-потоке с join-сроком (``bounded`` / явный ``join``).
    * Ключи ответа-ошибки — ровно ``status`` / ``code`` / ``message`` (форма критериев); при ``failed`` с
      ``reason: None`` допустим пустой ``message`` (Д3 задания: «``value["reason"]`` или ""»).
    Ожидаемые значения — литералы критериев и задания, не вычисления по проверяемому коду.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope

from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.tests.conftest import FakeClock
from Services.robot_comm.core.registers import ROBOT_UNIT_ID
from Services.robot_comm.tests.e2e_rig_v2 import E2eRig, bounded, pulse

pytestmark = pytest.mark.timeout(90)

CODE_PARK_FAILED = "device.safe_stop.park_failed"
CODE_DEADLINE = "device.safe_stop.deadline"
CODE_ERROR = "device.safe_stop.error"

TEXT_PARKING = "идёт основная остановка робота"  # отказ «уже идёт» — литерал приёмки, не импорт из кода

_ERROR_KEYS = {"status", "code", "message"}
_BOUND_S = 5.0
_CONNECT_S = 60.0
_CALL_S = 15.0
_DEV = "f1sown"


# --------------------------------------------------------------------------------------------------
# Подставные вызываемые
# --------------------------------------------------------------------------------------------------


def _accepted(seq: int) -> dict:
    return {"status": "ok", "accepted": True, "seq": seq, "timeout_s": 60.0}


def _done(seq: int) -> dict:
    return {
        "seq": seq,
        "state": "done",
        "step": "servo",
        "home": "moved",
        "servo": False,
        "dropped": {"jobs": 0, "returns": 0},
        "reason": None,
        "elapsed_s": 0.4,
    }


def _failed(seq: int, reason: str | None) -> dict:
    return {
        "seq": seq,
        "state": "failed",
        "step": "home",
        "home": None,
        "servo": None,
        "dropped": {"jobs": 0, "returns": 0},
        "reason": reason,
        "elapsed_s": 1.2,
    }


class _Probe:
    """Подставные ``call`` / ``current_seq`` / ``wait``: журналы под замком (гонка двух входов), ответы по сценарию."""

    def __init__(
        self,
        *,
        call_replies: list[dict],
        seq: int = 5,
        seq_exc: Exception | None = None,
        wait_by_seq: dict[int, dict] | None = None,
        wait_exc: Exception | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._call_replies = call_replies
        self._seq = seq
        self._seq_exc = seq_exc
        self._wait_by_seq = dict(wait_by_seq or {})
        self._wait_exc = wait_exc
        self.calls: list[tuple[str, dict]] = []
        self.seq_calls = 0
        self.waits: list[tuple[int, float]] = []

    def call(self, op: str, args: dict) -> dict:
        with self._lock:
            self.calls.append((op, dict(args)))
            reply = self._call_replies[min(len(self.calls), len(self._call_replies)) - 1]
        return dict(reply)

    def current_seq(self) -> int:
        with self._lock:
            self.seq_calls += 1
        if self._seq_exc is not None:
            raise self._seq_exc
        return self._seq

    def wait(self, seq: int, timeout_s: float) -> dict | None:
        with self._lock:
            self.waits.append((seq, timeout_s))
            reply = self._wait_by_seq.get(seq)
        if self._wait_exc is not None:
            raise self._wait_exc
        return None if reply is None else dict(reply)


def _run(probe: _Probe, deadline: float) -> dict:
    """Вызвать ``safe_stop_via_park`` со сроком ``deadline`` (абсолютный ``time.monotonic()``), join-срок."""
    from Services.device_hub.drivers.robot_driver_v2.park import safe_stop_via_park

    return bounded(lambda: safe_stop_via_park(probe.call, probe.current_seq, probe.wait, deadline), _BOUND_S)


def _assert_error(result: dict, code: str, *, empty_message: bool = False) -> None:
    assert set(result) == _ERROR_KEYS, result
    assert (result["status"], result["code"]) == ("error", code), result
    assert type(result["message"]) is str, result
    if not empty_message:
        assert result["message"], result


# --------------------------------------------------------------------------------------------------
# Присоединение: failed-терминал, исключения current_seq / wait, уже закрытый park
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "message"),
    [("защёлка стоит", "защёлка стоит"), (None, "")],
    ids=["reason_text", "reason_none_empty_message"],
)
def test_joined_park_failed_terminal_maps_to_park_failed(reason: str | None, message: str) -> None:
    """Терминал ``failed`` присоединённого park -> ``park_failed``; ``reason: None`` -> пустой ``message`` (Д3)."""
    probe = _Probe(
        call_replies=[{"status": "error", "message": TEXT_PARKING}],
        seq=7,
        wait_by_seq={7: _failed(7, reason)},
    )
    result = _run(probe, time.monotonic() + 30.0)
    _assert_error(result, CODE_PARK_FAILED, empty_message=reason is None)
    assert result["message"] == message, result
    assert {seq for seq, _timeout in probe.waits} == {7}


def test_current_seq_exception_maps_to_error_and_wait_not_called() -> None:
    """Исключение из ``current_seq`` на пути присоединения -> код ``error``, метод не бросил, ``wait`` не звали."""
    probe = _Probe(
        call_replies=[{"status": "error", "message": TEXT_PARKING}],
        seq_exc=RuntimeError("seq сломан"),
    )
    result = _run(probe, time.monotonic() + 30.0)
    _assert_error(result, CODE_ERROR)
    assert result["message"].startswith("RuntimeError"), result
    assert probe.waits == []


def test_wait_exception_of_joined_park_maps_to_error() -> None:
    """Исключение из ``wait`` присоединённого park -> код ``error``, метод не бросил."""
    probe = _Probe(
        call_replies=[{"status": "error", "message": TEXT_PARKING}],
        seq=7,
        wait_exc=ValueError("boom"),
    )
    result = _run(probe, time.monotonic() + 30.0)
    _assert_error(result, CODE_ERROR)
    assert result["message"].startswith("ValueError"), result


def test_join_already_finished_park_returns_ok_without_new_park_call() -> None:
    """Park оператора уже закрыт: ``current_seq`` -> 7, терминал лежит в памяти итогов — ``ok`` сразу."""
    probe = _Probe(
        call_replies=[{"status": "error", "message": TEXT_PARKING}],
        seq=7,
        wait_by_seq={7: _done(7)},
    )
    assert _run(probe, time.monotonic() + 30.0) == {"status": "ok"}
    assert [op for op, _args in probe.calls] == ["park"]  # одна попытка park, второй записи на провод нет
    assert {seq for seq, _timeout in probe.waits} == {7}


# --------------------------------------------------------------------------------------------------
# Граница срока, гонка, повторный вход
# --------------------------------------------------------------------------------------------------


def test_deadline_equal_now_is_already_late_and_park_not_called() -> None:
    """Шаг 0 на границе: ``deadline == now`` — срок уже вышел, park НЕ зовём, код ``deadline``."""
    probe = _Probe(call_replies=[_accepted(3)], wait_by_seq={3: _done(3)})
    result = _run(probe, time.monotonic())  # срок — «прямо сейчас»: к проверке он уже в прошлом
    assert probe.calls == [], probe.calls
    assert probe.waits == []
    _assert_error(result, CODE_DEADLINE)


def test_two_overlapping_safe_stops_each_get_the_terminal_of_own_seq() -> None:
    """Гонка: оба входа одновременно внутри ``wait`` (барьер), ``seq`` у них разные — итоги не перепутаны."""
    probe = _Probe(
        call_replies=[_accepted(3), _accepted(4)],
        wait_by_seq={3: _done(3), 4: _failed(4, "причина четвёртого")},
    )
    both_waiting = threading.Barrier(2, timeout=5.0)  # не сошлись — BrokenBarrierError, а не зависание
    plain_wait = probe.wait

    def wait_at_barrier(seq: int, timeout_s: float) -> dict | None:
        both_waiting.wait()
        return plain_wait(seq, timeout_s)

    probe.wait = wait_at_barrier  # type: ignore[method-assign]
    results: list[dict] = []
    errors: list[BaseException] = []

    def body() -> None:
        try:
            results.append(_run(probe, time.monotonic() + 30.0))
        except BaseException as exc:  # noqa: BLE001 — исключение уходит в тест как есть
            errors.append(exc)

    threads = [threading.Thread(target=body, name=f"safe-stop-{k}", daemon=True) for k in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10.0)
    assert all(not thread.is_alive() for thread in threads)
    assert errors == [], errors
    assert sorted(results, key=lambda r: r["status"]) == [
        {"status": "error", "code": "device.safe_stop.park_failed", "message": "причина четвёртого"},
        {"status": "ok"},
    ], results
    assert sorted(seq for seq, _timeout in probe.waits) == [3, 4], probe.waits


def test_second_entry_after_done_starts_new_park_with_new_seq() -> None:
    """Повторный вход после ``done``: park снова принят (seq 4), ожидание нового ``seq``, ответ ``ok``."""
    probe = _Probe(
        call_replies=[_accepted(3), _accepted(4)],
        wait_by_seq={3: _done(3), 4: _done(4)},
    )
    assert _run(probe, time.monotonic() + 30.0) == {"status": "ok"}
    assert _run(probe, time.monotonic() + 30.0) == {"status": "ok"}
    assert [op for op, _args in probe.calls] == ["park", "park"]
    assert [seq for seq, _timeout in probe.waits] == [3, 4], probe.waits


# --------------------------------------------------------------------------------------------------
# Круг 2: порядок current_seq / call, остаток после приёма, сроки вне обычных чисел
# --------------------------------------------------------------------------------------------------


def test_current_seq_is_read_after_the_park_call_not_before() -> None:
    """``current_seq``: 6 до ``call``, 7 после. Ждать надо 7: у 6 лежит старый ``done``, у 7 итога нет."""
    from Services.device_hub.drivers.robot_driver_v2.park import safe_stop_via_park

    number = [6]

    def call(op: str, args: dict) -> dict:
        number[0] = 7  # park оператора начался между входом в safe_stop и ответом на call
        return {"status": "error", "message": TEXT_PARKING}

    def wait(seq: int, timeout_s: float) -> dict | None:
        return _done(6) if seq == 6 else None

    result = bounded(lambda: safe_stop_via_park(call, lambda: number[0], wait, time.monotonic() + 30.0), _BOUND_S)
    _assert_error(result, CODE_DEADLINE)


def test_wait_gets_the_time_remaining_after_park_acceptance() -> None:
    """Приём park занял 0,5 с из срока 0,6 с: ``wait`` получает остаток после приёма, не весь срок."""
    from Services.device_hub.drivers.robot_driver_v2.park import safe_stop_via_park

    timeouts: list[float] = []

    def call(op: str, args: dict) -> dict:
        time.sleep(0.5)
        return _accepted(3)

    def wait(seq: int, timeout_s: float) -> dict | None:
        timeouts.append(timeout_s)
        return _done(3)

    # срок считается внутри daemon-потока: задержка запуска потока на загруженной машине его не съедает
    result = bounded(lambda: safe_stop_via_park(call, lambda: 3, wait, time.monotonic() + 0.6), _BOUND_S)
    assert result == {"status": "ok"}, result
    assert len(timeouts) == 1 and 0.0 <= timeouts[0] <= 0.15, timeouts


@pytest.mark.parametrize("deadline", [float("nan"), float("-inf")], ids=["nan", "minus_inf"])
def test_nan_and_minus_inf_deadline_do_not_call_park(deadline: float) -> None:
    """``NaN`` / ``-inf`` — срока нет впереди: park не зовём (робот не должен ехать), код ``deadline``."""
    probe = _Probe(call_replies=[_accepted(3)], wait_by_seq={3: _done(3)})
    result = _run(probe, deadline)
    assert probe.calls == [], probe.calls
    assert probe.waits == []
    _assert_error(result, CODE_DEADLINE)


@pytest.mark.parametrize("deadline", [float("inf"), 1e12], ids=["plus_inf", "1e12"])
def test_huge_deadline_waits_not_longer_than_60_seconds(deadline: float) -> None:
    """``+inf`` / ``1e12``: в ``wait`` уходит ровно 60.0 (настоящий ``Condition`` иначе ``OverflowError``)."""
    probe = _Probe(call_replies=[_accepted(3)], wait_by_seq={3: _done(3)})
    assert _run(probe, deadline) == {"status": "ok"}
    assert probe.waits == [(3, 60.0)], probe.waits


# --------------------------------------------------------------------------------------------------
# Настоящий RobotDriverV2: park переживает срок safe_stop; присоединение ко второму park
# --------------------------------------------------------------------------------------------------


@pytest.fixture
def scope() -> Iterator[Any]:
    opened = open_scope("f1sown", budget_s=6.0)
    try:
        yield opened
    finally:
        report = opened.close()
        assert list(report.survivors) == [], f"выжившие потоки области теста: {list(report.survivors)}"


@contextmanager
def _stand(scope: Any, *, real_clock: bool = False) -> Iterator[tuple[RobotDriverV2, E2eRig]]:
    """Подключённый драйвер над ``E2eRig``; уборка не подменяет исключение теста.

    ``real_clock`` — часы и ``sleep`` драйвера настоящие (срок park идёт); иначе ``FakeClock`` (срок park стоит).
    """
    clock = FakeClock()
    timing: dict[str, Any] = {} if real_clock else {"clock": clock.clock, "sleep": clock.sleep}
    with E2eRig() as rig:
        entry = DeviceEntry(
            id=_DEV,
            name=_DEV,
            kind="robot",
            protocol="delta_v2",
            transport={"type": "tcp", "host": "127.0.0.1", "port": rig.port, "unit_id": ROBOT_UNIT_ID},
            params={"on_connect": {"servo": True}},
        )
        drv = RobotDriverV2(entry, spawn=scope.spawn, **timing)
        assert bounded(drv.connect, _CONNECT_S) is True
        drv.desired_connected = True
        try:
            yield drv, rig
        finally:
            try:
                bounded(drv.disconnect, _CALL_S)
            except Exception:  # noqa: BLE001 — уборка не подменяет исключение теста
                pass


def _move_off_home(drv: RobotDriverV2, rig: E2eRig) -> None:
    """Увести робота из дома (как ``_off_home`` в ``test_robot_v2_park_all.py``): park обязан ехать."""
    assert bounded(lambda: drv.call("jog_step", {"dx": 80, "dy": 0, "spd": 50}), _CALL_S)["status"] == "ok"
    end = time.monotonic() + 10
    while not (abs(rig.pose_wire()[0] - 380.0) <= 0.05 and rig.read("TLM_MOVING") == [0]):
        assert time.monotonic() < end, "робот не встал в x == 380"
        time.sleep(0.02)


def test_real_clock_park_outlives_safe_stop_deadline_and_finishes(scope: Any) -> None:
    """Настоящие часы: ``safe_stop`` уходит по сроку 1,0 с, park живёт своим сроком и доезжает до ``done``.

    Тика нет, пока идёт ``safe_stop``, и ещё минимум 1,1 с после возврата (не раньше 1,5 с от входа): park,
    получивший срок ``safe_stop`` (1 с), к первому тику уже просрочен и кончается ``failed``.
    """
    with _stand(scope, real_clock=True) as (drv, rig):
        _move_off_home(drv, rig)
        started = time.monotonic()
        answer = bounded(lambda: drv.safe_stop(started + 1.0), _BOUND_S)
        returned = time.monotonic()
        _assert_error(answer, CODE_DEADLINE)
        seq = drv.park_current_seq()
        assert seq == 1  # park начал сам safe_stop (первый park драйвера)
        assert drv.park_wait(seq, 0.0) is None  # итога к сроку нет
        first_tick_at = max(started + 1.5, returned + 1.1)
        while time.monotonic() < first_tick_at:
            time.sleep(0.02)
        with pulse(drv.tick, 0.05):
            terminal = bounded(lambda: drv.park_wait(seq, 20.0), 25.0)
        assert terminal is not None, "park не дошёл до итога за 20 с тиков"
        assert (terminal["seq"], terminal["state"], terminal["home"]) == (1, "done", "moved"), terminal


def test_real_driver_safe_stop_joins_the_second_park_not_the_first(scope: Any) -> None:
    """Park 1 закрыт ``done``, идёт park 2: ``safe_stop`` ждёт именно 2 (``seq == 2``), а не старый итог.

    Без тика park 2 не кончается — ответ ``deadline`` (ожидание park 1 дало бы ``ok``); затем второй вход с
    большим сроком присоединяется к тому же park 2 и с тиком получает ``ok``; park 3 не начинается.
    """
    with _stand(scope) as (drv, _rig):
        first = bounded(lambda: drv.call("park", {}), _CALL_S)
        assert (first["accepted"], first["seq"]) == (True, 1), first
        with pulse(drv.tick, 0.05):
            closed = bounded(lambda: drv.park_wait(1, 20.0), 25.0)
        assert closed is not None and (closed["seq"], closed["state"]) == (1, "done"), closed
        second = bounded(lambda: drv.call("park", {}), _CALL_S)
        assert (second["accepted"], second["seq"]) == (True, 2), second

        answer = bounded(lambda: drv.safe_stop(time.monotonic() + 0.5), _BOUND_S)  # тика нет
        _assert_error(answer, CODE_DEADLINE)

        waiting = threading.Event()  # тик пускаем только после присоединения — иначе safe_stop начал бы park 3
        real_wait = drv.park_wait

        def watched_wait(seq: int, timeout_s: float) -> dict | None:
            waiting.set()
            return real_wait(seq, timeout_s)

        drv.park_wait = watched_wait  # type: ignore[method-assign]
        box: dict[str, Any] = {}

        def body() -> None:
            box["answer"] = drv.safe_stop(time.monotonic() + 20.0)

        thread = threading.Thread(target=body, name="safe-stop-second", daemon=True)
        thread.start()
        assert waiting.wait(5.0), "safe_stop не дошёл до ожидания итога"
        with pulse(drv.tick, 0.05):
            thread.join(25.0)
        assert not thread.is_alive()
        assert box.get("answer") == {"status": "ok"}, box
        assert drv.park_current_seq() == 2
