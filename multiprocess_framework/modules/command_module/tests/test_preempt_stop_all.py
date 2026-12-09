# -*- coding: utf-8 -*-
"""RED F1g: общая команда не вызывает долю прибора, остановленного после её приёма.

Обвязка — существующий настоящий Stand из test_preempt_stop.py. Ожидаемые провод и ответы —
литералы F1c.cto-park-all.md и F1g-brief.md. Каждый вызов с возможным ожиданием ограничен.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import pytest

from multiprocess_framework.modules.command_module import DEFERRED
from multiprocess_framework.modules.command_module.tests.test_preempt_stop import (
    STOP_OK,
    Gate,
    Reply,
    Stand,
    bounded,
)

_WAIT_S = 3.0


class _Rig(Stand):
    def __init__(self) -> None:
        super().__init__()
        self.executor("io", max_workers=2)
        self.executor("stop_ex", max_workers=1)
        self.executor("other", max_workers=1)
        self.common_gate: Gate | None = None
        self.common_wait_before_query = False
        self.common_message: dict | None = None
        self._common_calls = 0
        self._common_lock = threading.Lock()
        assert self.cm.register_command(
            "safe_all",
            self._safe_all,
            expects_full_message=True,
            executor="stop_ex",
            targets="all",
            preempts="io",
        )

    def hold_common(self, *, before_query: bool = False) -> Gate:
        self.common_gate = Gate()
        self.common_wait_before_query = before_query
        self.extra_releases.append(self.common_gate.release)
        return self.common_gate

    def _wait_common(self) -> None:
        gate = self.common_gate
        if gate is None:
            return
        gate.started.set()
        gate.release.wait(3.0)
        self.common_gate = None

    def _safe_all(self, message: dict) -> dict:
        with self._common_lock:
            self._common_calls += 1
            hold = self.common_gate is not None
        self.common_message = message
        if before_query := (hold and self.common_wait_before_query):
            self._wait_common()
        if self.cm.stopped_after(message, "io", "D"):
            result = {"status": "skipped", "reason": "stopped"}
        else:
            self.wire("D").append("park")
            result = {"status": "ok"}
        if hold and not before_query:
            self._wait_common()
        return {"success": True, "devices": {"D": result}}

    def common(self, message: dict | None = None) -> Reply:
        reply = Reply()
        msg = message or {"command": "safe_all", "data": {}}
        assert bounded(lambda: self.cm.handle_command(msg, reply=reply)) is DEFERRED
        return reply


@pytest.fixture
def rig() -> Iterator[_Rig]:
    value = _Rig()
    try:
        yield value
    finally:
        value.close()


def _skipped(reply: Reply) -> None:
    assert reply.wait() == [{"success": True, "devices": {"D": {"status": "skipped", "reason": "stopped"}}}]


def test_t1_second_common_skips_stopped_device(rig: _Rig) -> None:
    """T1: первая общая уже сделала park D, вторая принята до stop D и пропускает только свою долю."""
    rig.stop_class("stop")
    hold = rig.hold_common()
    first = rig.common()
    assert hold.started.wait(_WAIT_S)
    second = rig.common()
    assert rig.call("stop", "D") == STOP_OK
    hold.release.set()

    assert first.wait() == [{"success": True, "devices": {"D": {"status": "ok"}}}]
    _skipped(second)
    assert rig.wire("D") == ["park", "stop"]


def test_t2_common_waiting_then_stop_never_calls_device(rig: _Rig) -> None:
    """T2: общая ждёт device_stop, stop D принят позже; после освобождения park D не вызывается."""
    rig.stop_class("stop")
    release = rig.occupy("stop_ex")
    common = rig.common()
    assert rig.call("stop", "D") == STOP_OK
    release.set()

    _skipped(common)
    assert rig.wire("D") == ["stop"]


def test_t3_stop_before_common_works_as_usual(rig: _Rig) -> None:
    """T3: стоп до приёма общей не пропускает её долю."""
    rig.stop_class("stop")
    assert rig.call("stop", "D") == STOP_OK

    common = rig.common()

    assert common.wait() == [{"success": True, "devices": {"D": {"status": "ok"}}}]
    assert rig.wire("D") == ["stop", "park"]


@pytest.mark.parametrize("scope", ["key", "executor"])
def test_other_key_stop_does_not_skip(rig: _Rig, scope: str) -> None:
    """Стоп другого ключа или того же ключа через другой исполнитель не относится к общей команде."""
    if scope == "key":
        rig.stop_class("stop")
        stop_command, device = "stop", "X"
    else:
        assert rig.cm.register_command("stop_other", rig.device("stop"), preempts="other", key_from="device_id")
        stop_command, device = "stop_other", "D"
    release = rig.occupy("stop_ex")
    common = rig.common()
    assert rig.call(stop_command, device) == STOP_OK
    release.set()

    assert common.wait() == [{"success": True, "devices": {"D": {"status": "ok"}}}]
    expected = ["park"] if scope == "key" else ["stop", "park"]
    assert rig.wire("D") == expected


def test_stop_number_exists_before_cancel_and_handler(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Запись номера предшествует и снятию, и обработчику: общая уже принята и ждёт перед запросом."""
    hold = rig.hold_common(before_query=True)
    common = rig.common()
    assert hold.started.wait(_WAIT_S)
    assert rig.common_message is not None
    seen: list[tuple[str, bool]] = []
    original_cancel = rig.executors["io"].cancel_pending

    def cancel(key: Any) -> Any:
        seen.append(("cancel", rig.cm.stopped_after(rig.common_message, "io", "D")))
        return original_cancel(key)

    def stop_handler(data: dict) -> dict:
        seen.append(("handler", rig.cm.stopped_after(rig.common_message, "io", "D")))
        return rig.device("stop")(data)

    monkeypatch.setattr(rig.executors["io"], "cancel_pending", cancel)
    rig.stop_class("stop", handler=stop_handler)

    assert rig.call("stop", "D") == STOP_OK
    assert seen == [("cancel", True), ("handler", True)]
    hold.release.set()
    _skipped(common)
    assert rig.wire("D") == ["stop"]


def test_bad_or_spoofed_accept_token_is_loud(rig: _Rig) -> None:
    """Негодный номер — ValueError; входной _preempt_accept не может подменить фактический порядок."""
    for bad in (None, True, -1, 1.5, "1"):
        message = {} if bad is None else {"_preempt_accept": bad}
        with pytest.raises(ValueError):
            rig.cm.stopped_after(message, "io", "D")

    rig.stop_class("stop")
    release = rig.occupy("stop_ex")
    message = {"command": "safe_all", "data": {}, "_preempt_accept": 10_000_000}
    original = {"command": "safe_all", "data": {}, "_preempt_accept": 10_000_000}
    common = rig.common(message)
    assert message == original, "handle_command изменил сообщение вызывающего"
    assert rig.call("stop", "D") == STOP_OK
    release.set()

    _skipped(common)
    assert rig.wire("D") == ["stop"]
