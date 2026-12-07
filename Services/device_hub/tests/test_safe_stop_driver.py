"""Hazard-тесты ``safe_stop`` исполнителя F1s: то, чего не покрывает слепая приёмка.

Purpose:
    Свои тесты исполнителя (REDS задания F1s, коммит до реализации — красные: функции ``safe_stop_via_park`` и
    метода ``safe_stop`` ещё нет). Покрытие поверх ``test_safe_stop_blind_acceptance.py``: терминал ``failed`` на
    пути присоединения (в том числе ``reason: None`` -> пустой ``message``), исключение из ``current_seq`` и из
    ``wait`` присоединённого park, граница ``deadline == now`` (park не зовём), присоединение к уже закрытому
    park (терминал лежит в памяти итогов), гонка двух одновременных ``safe_stop`` к одному идущему park,
    повторный вход после ``done`` (новый park с новым ``seq``) и настоящий ``RobotDriverV2``: ход домой дольше
    срока ``safe_stop`` — возврат по сроку с кодом срока, park доезжает после.
    Имена берутся внутри тестов: у каждого своя причина падения (``ImportError`` / ``AttributeError``).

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


def test_two_concurrent_safe_stops_join_the_same_running_park() -> None:
    """Гонка: два одновременных входа присоединяются к одному park оператора (seq 7), оба -> ``ok``."""
    probe = _Probe(
        call_replies=[{"status": "error", "message": TEXT_PARKING}],
        seq=7,
        wait_by_seq={7: _done(7)},
    )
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
    assert sorted(results, key=repr) == [{"status": "ok"}, {"status": "ok"}]
    assert [op for op, _args in probe.calls] == ["park", "park"]  # по одному call на вход
    assert all(0.0 < args["timeout_s"] <= 30.0 for _op, args in probe.calls), probe.calls
    assert probe.seq_calls >= 2
    assert {seq for seq, _timeout in probe.waits} == {7}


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
# Настоящий RobotDriverV2: ход домой дольше срока safe_stop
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
def _stand(scope: Any) -> Iterator[tuple[RobotDriverV2, E2eRig]]:
    """Подключённый драйвер над ``E2eRig``; уборка не подменяет исключение теста."""
    clock = FakeClock()
    with E2eRig() as rig:
        entry = DeviceEntry(
            id=_DEV,
            name=_DEV,
            kind="robot",
            protocol="delta_v2",
            transport={"type": "tcp", "host": "127.0.0.1", "port": rig.port, "unit_id": ROBOT_UNIT_ID},
            params={"on_connect": {"servo": True}},
        )
        drv = RobotDriverV2(entry, clock=clock.clock, sleep=clock.sleep, spawn=scope.spawn)
        assert bounded(drv.connect, _CONNECT_S) is True
        drv.desired_connected = True
        try:
            yield drv, rig
        finally:
            try:
                bounded(drv.disconnect, _CALL_S)
            except Exception:  # noqa: BLE001 — уборка не подменяет исключение теста
                pass


def test_real_driver_park_outlives_safe_stop_deadline_and_finishes(scope: Any) -> None:
    """Ход домой дольше срока: ``safe_stop`` вернул код ``deadline`` не позже срока, park доехал после."""
    with _stand(scope) as (drv, rig):
        assert bounded(lambda: drv.call("jog_step", {"dx": 80, "dy": 0, "spd": 50}), _CALL_S)["status"] == "ok"
        end = time.monotonic() + 10
        while not (abs(rig.pose_wire()[0] - 380.0) <= 0.05 and rig.read("TLM_MOVING") == [0]):
            assert time.monotonic() < end, "робот не встал в x == 380"
            time.sleep(0.02)
        deadline = time.monotonic() + 0.5
        box: dict[str, Any] = {}

        def body() -> None:
            try:
                box["answer"] = drv.safe_stop(deadline)
            except BaseException as exc:  # noqa: BLE001 — исключение уходит в тест как есть
                box["error"] = exc

        thread = threading.Thread(target=body, name="safe-stop-short-deadline", daemon=True)
        with pulse(drv.tick, 0.05):
            thread.start()
            thread.join(_BOUND_S)
            assert not thread.is_alive()
            if "error" in box:
                raise box["error"]
            returned = time.monotonic()
            _assert_error(box["answer"], CODE_DEADLINE)
            assert returned <= deadline + 0.3, returned - deadline
            seq = drv.park_current_seq()
            assert seq == 1  # park начал сам safe_stop (первый park драйвера)
            assert drv.park_wait(seq, 0.0) is None  # итога к сроку нет — park идёт дальше своим ходом
            terminal = bounded(lambda: drv.park_wait(seq, 30.0), 35.0)
        assert (terminal["seq"], terminal["state"], terminal["home"]) == (seq, "done", "moved"), terminal
