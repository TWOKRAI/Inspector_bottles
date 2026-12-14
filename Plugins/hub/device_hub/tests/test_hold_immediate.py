"""F1a-доводка п.7 и п.8: команды на потоке приёма при закрытом паузой приёме; исполнитель стоп-команд не меченый.

Purpose:
    J1-J5 — пока приём ``device_io`` закрыт паузой, ``immediate`` вне стоп-класса отвечает ``preempted`` и прибор
    не получает её; ``jog_release`` (``passes_hold``) и стоп-класс проходят; после подтверждённой паузы всё как
    прежде. J6 — ``preempt_on_pause`` у ``device_stop`` блокирует START одной причиной. Стенд — ``_Rig`` из
    ``test_stop_not_blocked.py`` (настоящие плагин, ``CommandManager``, ``ExecutorManager``, оркестратор;
    двойник один — ``_ControlledDriver``). Робот без ``pause_action``: на его проводе только вызванные тестом
    операции. Каждый вызов, который может повиснуть, идёт под join-дедлайном (daemon-поток). Ожидаемые значения —
    литералы задания.

Public API:
    Только тесты ``test_j*``.

Stability: lite
"""

# ruff: noqa: F401, F811  (make_rig — фикстура из соседнего файла: ре-импорт и параметр теста)
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from multiprocess_framework.modules.process_module.plugins.base import PluginState
from Plugins.hub.device_hub.tests.test_spi_commands_acceptance import bounded
from Plugins.hub.device_hub.tests.test_stop_not_blocked import (
    _PREEMPTED,
    _WAIT_S,
    _ControlledDriver,
    _Rig,
    make_rig,
)

_BUSY_S = 1.0  # p1 занят vfd_get_status: пауза не подтверждается, приём закрыт


def _rig_with_quiet_robot(make_rig: Callable[..., _Rig], **kwargs: Any) -> _Rig:
    """Стенд с занятым ``p1`` и роботом ``r`` без ``pause_action``: пауза его провод не трогает."""
    rig = make_rig(**kwargs)

    def build(entry: Any, protocol: Any) -> _ControlledDriver:
        cls = type("QuietRobot", (_ControlledDriver,), {"pause_action": None})
        driver = cls(entry, protocol)
        rig.drivers[entry.id] = driver
        return driver

    rig.factory("robot", build)
    rig.add("r", "robot")
    return rig


def _close_intake(rig: _Rig) -> None:
    """Прибор ``p1`` занят 1,0 с, один такт паузы; приём ``device_io`` закрыт, плагин ещё не ``PAUSED``."""
    p1 = rig.add("p1")
    p1.arm("get_status", _BUSY_S)
    rig.device("p1", "vfd_get_status")
    assert p1.entered["get_status"].wait(_WAIT_S)
    rig.run_event.clear()
    bounded(rig.orch.reconcile_run_event, 3.0)
    deadline = time.monotonic() + 2.0
    while not rig.em.describe()["executors"]["device_io"]["held"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert rig.em.describe()["executors"]["device_io"]["held"] is True
    assert rig.plugin.state is not PluginState.PAUSED


@pytest.mark.parametrize(
    ("command", "extra", "preempted", "wire"),
    [
        ("robot_jog_hold", {"dir": 1, "spd": 10}, True, []),  # J1: отказ, драйвер не вызван
        ("robot_jog_release", {}, False, ["jog_release"]),  # J2: passes_hold, драйвер вызван
        ("robot_stop", {"level": "SOFT"}, False, ["stop"]),  # J3: стоп-класс, драйвер вызван
        ("robot_set_servo", {"on": True}, True, []),  # J4: v1 set_servo, отказ
    ],
    ids=["J1_jog_hold", "J2_jog_release", "J3_robot_stop", "J4_set_servo"],
)
def test_immediate_while_intake_closed(
    make_rig: Callable[..., _Rig], command: str, extra: dict, preempted: bool, wire: list[str]
) -> None:
    rig = _rig_with_quiet_robot(make_rig)
    _close_intake(rig)

    result = rig.device("r", command, **extra)[0]

    if preempted:
        assert result == _PREEMPTED
    else:
        assert result != _PREEMPTED
    assert rig.drivers["r"].wire == wire


def test_j5_after_confirmed_pause_jog_hold_reaches_driver(make_rig: Callable[..., _Rig]) -> None:
    """J5: пауза подтверждена, приём открыт — ``robot_jog_hold`` как сегодня: драйвер вызван."""
    rig = _rig_with_quiet_robot(make_rig)
    _close_intake(rig)
    deadline = time.monotonic() + _BUSY_S + 3.0
    while rig.plugin.state is not PluginState.PAUSED and time.monotonic() < deadline:
        bounded(rig.orch.reconcile_run_event, 3.0)
        time.sleep(0.05)
    assert rig.plugin.state is PluginState.PAUSED

    result = rig.device("r", "robot_jog_hold", dir=1, spd=10)[0]

    assert result != _PREEMPTED
    assert rig.drivers["r"].wire == ["jog_hold"]


def test_intake_listing_failure_is_fail_closed(make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch) -> None:
    """``preempt_on_pause()`` бросил: приём считается закрытым (как у оркестратора), прибор не вызван, ERROR в логе."""
    rig = _rig_with_quiet_robot(make_rig)

    def broken() -> list:
        raise RuntimeError("перечень недоступен")

    monkeypatch.setattr(rig.em, "preempt_on_pause", broken)

    result = rig.device("r", "robot_jog_hold", dir=1, spd=10)[0]

    assert result == _PREEMPTED
    assert rig.drivers["r"].wire == []
    assert len(rig.lines.matching("ERROR", "перечень исполнителей с меткой паузы не получен")) == 1


def test_hub_own_command_not_closed(make_rig: Callable[..., _Rig]) -> None:
    """Собственная команда хаба (``hik_release`` без ``device_id``) оборудование не двигает и при паузе отвечает."""
    rig = _rig_with_quiet_robot(make_rig)
    _close_intake(rig)

    assert rig.send("hik_release")[0] == {"status": "ok", "released": []}


def test_j6_marked_stop_executor_blocks_start(make_rig: Callable[..., _Rig]) -> None:
    """J6: метка паузы у ``device_stop`` — одна причина failure ``(device_stop)``, одна ERROR, START отказан."""
    rig = make_rig(stop_marked=True)
    text = "СТОП не защищён: исполнитель стоп-команд закрывается паузой (device_stop)"

    assert rig.plugin.readiness(rig.ctx) == [
        {"severity": "failure", "reason": text, "code": "config.invalid", "subject": rig.ctx.process_name}
    ]
    assert rig.orch.readiness_snapshot(announced=True)["ready"] is False
    errors = rig.lines.matching("ERROR", text)
    assert len(errors) == 1, errors


def test_j7_label_read_from_preempt_on_pause_not_describe(
    make_rig: Callable[..., _Rig], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Метку паузы хаб берёт у ``preempt_on_pause()`` менеджера исполнителей, а не из словаря ``describe()``.

    ``describe()`` настоящего менеджера по-прежнему говорит ``preempt_on_pause: True`` у ``device_io``, а
    ``preempt_on_pause()`` пуст: повторная проверка даёт одну причину ``(device_io)``.
    """
    rig = make_rig()
    assert rig.plugin.readiness(rig.ctx) == []
    assert rig.em.describe()["executors"]["device_io"]["preempt_on_pause"] is True
    monkeypatch.setattr(rig.em, "preempt_on_pause", lambda: [])

    rig.plugin._check_stop_protection(rig.ctx)

    text = "СТОП не защищён: очередь команд приборов не снимается (device_io)"
    assert rig.plugin.readiness(rig.ctx) == [
        {"severity": "failure", "reason": text, "code": "config.invalid", "subject": rig.ctx.process_name}
    ]
