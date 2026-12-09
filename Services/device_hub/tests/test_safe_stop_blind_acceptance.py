"""Слепая приёмка ``safe_stop``: контракт SPI, функция ``safe_stop_via_park`` и настоящий ``RobotDriverV2``.

Purpose:
    Тесты по критериям приёмки, написанные до реализации (красные: метода и функции ещё нет). Что проверяется:
    таблица кодов ``spi.SAFE_STOP_CODES`` (содержимое, неизменяемость, годность для ``health``), метод ``safe_stop``
    в Protocol ``DeviceDriver`` и его умолчание ``None`` у базы и у робота v1; поведение
    ``robot_driver_v2.park.safe_stop_via_park`` на подставных вызываемых (все ветки ответа ``call`` и ``wait``,
    срок park, срок ожидания, исключения); два сценария на настоящем ``RobotDriverV2`` над ``E2eRig``.
    Имена ``safe_stop`` / ``SAFE_STOP_CODES`` / ``safe_stop_via_park`` берутся внутри тестов: у каждого теста своя
    причина падения (``ImportError`` / ``AttributeError``), а не одна ошибка сбора на весь файл.

Public API:
    Только тесты ``test_*``.

Stability: lite

Допущения теста (не из критериев — выбраны мной):
    * Блокирующие вызовы идут в daemon-потоке с join-сроком (``bounded``): зависшая реализация роняет тест, а не набор.
    * Ключи ответа-ошибки — ровно ``status`` / ``code`` / ``message`` (форма из критериев); ответ успеха — ровно
      ``{"status": "ok"}``.
    * «Журнал вызовов провода» из критериев понят так: у park нет отдельной записи на проводе (ход домой и серво
      делает тик), поэтому «park принят один раз» читается из двух мест — журнала ответов ``call("park")`` (шпион над
      ``call`` драйвера) и журнала публикаций ``devices.state.<id>.park`` (все ``seq`` — один и тот же).
    * Часы драйвера в сценариях на настоящем драйвере — ``FakeClock`` (стоят): срок самого park не истекает, а
      ``safe_stop`` меряет время по реальным ``time.monotonic()``.
    Ожидаемые значения — литералы критериев, не вычисления по коду.

Правка лида (2026-12-07, согласие владельца): прежний критерий «park получает остаток срока, зажатый в 1..60 с» был
ошибкой задания — park истекал вместе с ``safe_stop``. Теперь в ``call("park")`` уходит ``{}``: срок park свой.
Изменены только две проверки аргументов ``park``.
"""

from __future__ import annotations

import copy
import inspect
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import MappingProxyType
from typing import Any

import pytest

from multiprocess_framework.modules.base_manager import open_scope
from multiprocess_framework.modules.process_module.health import FRAMEWORK_CODES, is_valid_code, merge_codes

from Services.device_hub import spi
from Services.device_hub.drivers.base import BaseDeviceDriver
from Services.device_hub.drivers.robot_driver import RobotDriver
from Services.device_hub.drivers.robot_driver_v2 import RobotDriverV2
from Services.device_hub.registry.entry import DeviceEntry
from Services.device_hub.tests.conftest import FakeClock
from Services.robot_comm.core.registers import ROBOT_UNIT_ID
from Services.robot_comm.tests.e2e_rig_v2 import E2eRig, bounded, pulse

pytestmark = pytest.mark.timeout(90)

# --------------------------------------------------------------------------------------------------
# Литералы критериев
# --------------------------------------------------------------------------------------------------

CODE_PARK_FAILED = "device.safe_stop.park_failed"
CODE_DEADLINE = "device.safe_stop.deadline"
CODE_REFUSED = "device.safe_stop.refused"
CODE_ERROR = "device.safe_stop.error"

_EXPECTED_CODES = {
    "device.safe_stop.park_failed": "park завершился отказом, подробности в message",
    "device.safe_stop.deadline": "срок safe_stop вышел, park прибора идёт дальше",
    "device.safe_stop.refused": "park не принят прибором (не «уже идёт»)",
    "device.safe_stop.error": "safe_stop прервало исключение драйвера",
}

TEXT_PARKING = "идёт основная остановка робота"  # park оператора уже идёт — отказ «уже идёт»
TEXT_STOPPING = "драйвер робота останавливается"  # иной отказ
TEXT_NOT_CONNECTED = "нет связи с роботом"  # тоже иной отказ

_ERROR_KEYS = {"status", "code", "message"}
_BOUND_S = 5.0  # срок join для вызова функции на подставных вызываемых (она не должна блокироваться)
_CALL_S = 15.0
_CONNECT_S = 60.0
_DEV = "f1sblind"


# --------------------------------------------------------------------------------------------------
# Контракт: SAFE_STOP_CODES, Protocol, умолчания
# --------------------------------------------------------------------------------------------------


def test_safe_stop_codes_are_the_four_codes_with_verbatim_descriptions() -> None:
    codes = spi.SAFE_STOP_CODES
    assert isinstance(codes, MappingProxyType)
    assert dict(codes) == _EXPECTED_CODES
    with pytest.raises(TypeError):
        codes["device.safe_stop.extra"] = "лишний код"  # type: ignore[index]
    assert dict(spi.SAFE_STOP_CODES) == _EXPECTED_CODES  # попытка записи ничего не изменила


def test_safe_stop_codes_fit_health_grammar_and_merge_with_framework_codes() -> None:
    assert [is_valid_code(code) for code in spi.SAFE_STOP_CODES] == [True] * 4
    merged = merge_codes(FRAMEWORK_CODES, spi.SAFE_STOP_CODES)
    assert {code: merged[code] for code in _EXPECTED_CODES} == _EXPECTED_CODES


def _protocol_members(proto: type) -> set[str]:
    """Как в ``test_spi_contract.py``: аннотации и несокрытые вызываемые / свойства тела Protocol."""
    names = set(getattr(proto, "__annotations__", {}))
    names |= {n for n, v in vars(proto).items() if not n.startswith("_") and (callable(v) or isinstance(v, property))}
    return names


def test_device_driver_protocol_declares_safe_stop_with_deadline_argument() -> None:
    assert "safe_stop" in _protocol_members(spi.DeviceDriver)
    assert list(inspect.signature(spi.DeviceDriver.safe_stop).parameters) == ["self", "deadline"]


def _entry(protocol: str) -> DeviceEntry:
    return DeviceEntry(
        id="robot_1",
        name="robot",
        kind="robot",
        protocol=protocol,
        transport={"type": "tcp", "host": "127.0.0.1", "port": 502, "unit_id": 1},
    )


class _Plain(BaseDeviceDriver):
    """Драйвер без собственного ``safe_stop``: видит только умолчание базы."""

    kind = "test"


@pytest.mark.parametrize("deadline_in", [60.0, -5.0], ids=["future", "past"])
@pytest.mark.parametrize(
    "build",
    [lambda: _Plain(_entry("delta_v2")), lambda: RobotDriver(_entry("delta_universal3"))],
    ids=["base", "robot_v1"],
)
def test_default_safe_stop_returns_none_and_does_not_raise(build: Callable[[], Any], deadline_in: float) -> None:
    driver = build()
    assert driver.safe_stop(time.monotonic() + deadline_in) is None


# --------------------------------------------------------------------------------------------------
# safe_stop_via_park на подставных вызываемых
# --------------------------------------------------------------------------------------------------


def _accepted(seq: int = 3) -> dict:
    return {"status": "ok", "accepted": True, "seq": seq, "timeout_s": 60.0}


def _done(seq: int = 3) -> dict:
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


class _Probe:
    """Подставные ``call`` / ``current_seq`` / ``wait``: записывают аргументы, отвечают по сценарию."""

    def __init__(
        self,
        *,
        call_reply: dict | None = None,
        call_exc: Exception | None = None,
        current_seq: int = 5,
        wait_reply: dict | None = None,
        wait_exc: Exception | None = None,
    ) -> None:
        self._call_reply = call_reply
        self._call_exc = call_exc
        self._current_seq = current_seq
        self._wait_reply = wait_reply
        self._wait_exc = wait_exc
        self.calls: list[tuple[str, dict]] = []
        self.current_seq_calls = 0
        self.waits: list[tuple[int, float]] = []

    def call(self, op: str, args: dict) -> dict:
        self.calls.append((op, dict(args)))
        if self._call_exc is not None:
            raise self._call_exc
        assert self._call_reply is not None
        return dict(self._call_reply)

    def current_seq(self) -> int:
        self.current_seq_calls += 1
        return self._current_seq

    def wait(self, seq: int, timeout_s: float) -> dict | None:
        self.waits.append((seq, timeout_s))
        if self._wait_exc is not None:
            raise self._wait_exc
        return None if self._wait_reply is None else dict(self._wait_reply)


def _run(probe: _Probe, deadline_in: float) -> dict:
    """Вызвать ``safe_stop_via_park`` со сроком ``now + deadline_in`` (daemon-поток, join-срок)."""
    from Services.device_hub.drivers.robot_driver_v2.park import safe_stop_via_park

    deadline = time.monotonic() + deadline_in
    return bounded(lambda: safe_stop_via_park(probe.call, probe.current_seq, probe.wait, deadline), _BOUND_S)


def _assert_error(result: dict, code: str) -> None:
    assert set(result) == _ERROR_KEYS, result
    assert (result["status"], result["code"]) == ("error", code), result
    assert type(result["message"]) is str and result["message"], result


def test_accepted_park_with_done_terminal_gives_ok_after_one_park_call() -> None:
    probe = _Probe(call_reply=_accepted(3), wait_reply=_done(3))
    assert _run(probe, 100.0) == {"status": "ok"}
    assert probe.calls == [("park", {})]
    assert probe.waits and {seq for seq, _timeout in probe.waits} == {3}


@pytest.mark.parametrize(
    ("wait_reply", "code", "message"),
    [
        (None, CODE_DEADLINE, None),
        ({"state": "failed", "reason": "r"}, CODE_PARK_FAILED, "r"),
    ],
    ids=["no_terminal_by_deadline", "terminal_failed"],
)
def test_terminal_outcome_maps_to_code(wait_reply: dict | None, code: str, message: str | None) -> None:
    result = _run(_Probe(call_reply=_accepted(3), wait_reply=wait_reply), 30.0)
    _assert_error(result, code)
    if message is not None:
        assert result["message"] == message


@pytest.mark.parametrize("refusal", [TEXT_STOPPING, TEXT_NOT_CONNECTED], ids=["stopping", "not_connected"])
def test_refusal_other_than_already_parking_gives_refused_without_waiting(refusal: str) -> None:
    probe = _Probe(call_reply={"status": "error", "message": refusal}, wait_reply=_done(3))
    _assert_error(_run(probe, 100.0), CODE_REFUSED)
    assert probe.waits == []


def test_refusal_already_parking_joins_operator_park_without_second_park_call() -> None:
    probe = _Probe(call_reply={"status": "error", "message": TEXT_PARKING}, current_seq=7, wait_reply=_done(7))
    assert _run(probe, 100.0) == {"status": "ok"}
    assert [op for op, _args in probe.calls] == ["park"]  # второго call("park") нет
    assert probe.current_seq_calls >= 1
    assert probe.waits and {seq for seq, _timeout in probe.waits} == {7}


@pytest.mark.parametrize("failing", ["call", "wait"])
def test_exception_in_call_or_wait_gives_error_code_and_does_not_raise(failing: str) -> None:
    if failing == "call":
        probe = _Probe(call_exc=RuntimeError("x"))
    else:
        probe = _Probe(call_reply=_accepted(3), wait_exc=RuntimeError("x"))
    result = _run(probe, 100.0)
    _assert_error(result, CODE_ERROR)
    assert result["message"].startswith("RuntimeError"), result


@pytest.mark.parametrize("deadline_in", [100.0, 0.3], ids=["long_deadline", "short_deadline"])
def test_park_keeps_its_own_timeout_whatever_the_deadline(deadline_in: float) -> None:
    probe = _Probe(call_reply=_accepted(3), wait_reply=_done(3))
    _run(probe, deadline_in)
    assert probe.calls == [("park", {})]


@pytest.mark.parametrize("deadline_in", [-1.0, -0.001], ids=["a_second_ago", "a_millisecond_ago"])
def test_past_deadline_does_not_call_park_and_gives_deadline(deadline_in: float) -> None:
    probe = _Probe(call_reply=_accepted(3), wait_reply=_done(3))
    result = _run(probe, deadline_in)
    assert probe.calls == []
    _assert_error(result, CODE_DEADLINE)


@pytest.mark.parametrize("joined", [False, True], ids=["own_park", "operator_park"])
def test_wait_timeout_does_not_exceed_remaining_time(joined: bool) -> None:
    reply = {"status": "error", "message": TEXT_PARKING} if joined else _accepted(7)
    probe = _Probe(call_reply=reply, current_seq=7, wait_reply=_done(7))
    _run(probe, 5.0)
    assert probe.waits
    for _seq, timeout in probe.waits:
        assert 0.0 <= timeout <= 5.0 + 0.05, probe.waits


# --------------------------------------------------------------------------------------------------
# Настоящий RobotDriverV2 над E2eRig
# --------------------------------------------------------------------------------------------------


@pytest.fixture
def scope() -> Iterator[Any]:
    opened = open_scope("f1sblind", budget_s=6.0)
    try:
        yield opened
    finally:
        report = opened.close()
        assert list(report.survivors) == [], f"выжившие потоки области теста: {list(report.survivors)}"


class _Journal:
    """``publish`` драйвера: копит ``(path, payload)`` в порядке публикации."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[tuple[str, Any]] = []

    def __call__(self, path: str, payload: Any) -> None:
        item = copy.deepcopy(payload)
        with self._lock:
            self._items.append((path, item))

    def park_values(self) -> list[dict]:
        path = f"devices.state.{_DEV}.park"
        with self._lock:
            return [payload for p, payload in self._items if p == path]


class _Spy(RobotDriverV2):
    """Шпион над ``call``: журнал ответов на ``park``; событие — после каждого ответа на ``park``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.park_replies: list[dict] = []
        self.park_answered = threading.Event()

    def call(self, op: str, args: dict) -> dict:
        reply = super().call(op, args)
        if op == "park":
            self.park_replies.append(dict(reply))
            self.park_answered.set()
        return reply


@contextmanager
def _stand(scope: Any) -> Iterator[tuple[_Spy, _Journal]]:
    """Подключённый драйвер над ``E2eRig``; тик не идёт (его гонит тест); уборка не подменяет исключение теста."""
    clock = FakeClock()
    journal = _Journal()
    with E2eRig() as rig:
        entry = DeviceEntry(
            id=_DEV,
            name=_DEV,
            kind="robot",
            protocol="delta_v2",
            transport={"type": "tcp", "host": "127.0.0.1", "port": rig.port, "unit_id": ROBOT_UNIT_ID},
            params={"on_connect": {"servo": True}},
        )
        drv = _Spy(entry, clock=clock.clock, sleep=clock.sleep, publish=journal, spawn=scope.spawn)
        assert bounded(drv.connect, _CONNECT_S) is True
        drv.desired_connected = True
        try:
            yield drv, journal
        finally:
            try:
                bounded(drv.disconnect, _CALL_S)
            except Exception:  # noqa: BLE001 — уборка не подменяет исключение теста
                pass


def test_real_driver_safe_stop_joins_operator_park_and_finishes_it_once(scope: Any) -> None:
    with _stand(scope) as (drv, journal):
        operator = bounded(lambda: drv.call("park", {}), _CALL_S)
        assert operator["accepted"] is True, operator
        seq = operator["seq"]
        drv.park_answered.clear()
        box: dict[str, Any] = {}

        def body() -> None:
            try:
                box["answer"] = drv.safe_stop(time.monotonic() + 1.0)
            except BaseException as exc:  # noqa: BLE001 — исключение уходит в тест как есть
                box["error"] = exc

        thread = threading.Thread(target=body, name="safe-stop-real", daemon=True)
        thread.start()
        drv.park_answered.wait(2.0)  # safe_stop дошёл до своего park-вызова (отказ «уже идёт»); не вышло — идём дальше
        with pulse(drv.tick, 0.05):
            thread.join(5.0)
        assert not thread.is_alive()
        if "error" in box:
            raise box["error"]
        assert box["answer"] == {"status": "ok"}
        assert drv.park_current_seq() == seq  # нового seq нет
        accepted = [r for r in drv.park_replies if r.get("accepted") is True]
        assert len(accepted) == 1, drv.park_replies  # park принят один раз — у оператора
        assert {value["seq"] for value in journal.park_values()} == {seq}


def test_real_driver_safe_stop_returns_by_deadline_when_park_cannot_finish(scope: Any) -> None:
    with _stand(scope) as (drv, _journal):
        deadline = time.monotonic() + 0.5
        answer = bounded(lambda: drv.safe_stop(deadline), _BOUND_S)
        returned = time.monotonic()
        assert returned <= deadline + 0.3, returned - deadline
        _assert_error(answer, CODE_DEADLINE)
        assert drv.park_current_seq() == 1  # park начал сам safe_stop (первый park драйвера)
        assert drv.park_wait(1, 0.0) is None  # park идёт дальше: итога нет (тика нет)
