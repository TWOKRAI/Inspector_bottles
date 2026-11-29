"""R2-S1, продолжение: скрипт α сам включает серво вместо оператора (в headless кнопку никто не нажимает).

После подключения драйвер держит серво выключенным и защёлку движения, пока не придёт ``robot_servo {"on": true}``.
Фейки — из ``test_p4_alpha_runner`` (мир) и ``test_p4_alpha_hazards`` (``_Hooked``). Литералы команды — из рецепта
``letter_robot_sim`` (кнопка «Серво ВКЛ»); тексты отказов — из драйвера.
"""

from __future__ import annotations

import pytest

from scripts.alpha_sim.tests import test_p4_alpha_hazards as H
from scripts.alpha_sim.tests import test_p4_alpha_runner as T

_SERVO_ARGS = ["devices", "robot_servo", {"device_id": "robot_main", "on": True}]


def _servo_calls(world: T.World) -> list[T.Call]:
    return [c for c in world.calls if c.method == "send_command" and c.args[1] == "robot_servo"]


def test_servo_on_is_sent_once_after_link_ready_and_before_first_job() -> None:
    world = T.World()
    rc, out = T._run(world)
    assert world.errors == []
    assert rc == 0, out

    calls = _servo_calls(world)
    assert [(c.drv, c.args) for c in calls] == [("proto", _SERVO_ARGS)]
    servo = calls[0]

    # связь готова: четвёртый опрос conn у фейка — первый «connected»
    conn_polls = [
        c
        for c in world.calls
        if c.drv == "proto"
        and c.method == "send_command"
        and c.args[1] == "state.get"
        and "devices.state.robot_main.conn" in c.args[2].values()
    ]
    assert len(conn_polls) == 4
    assert conn_polls[-1].idx < servo.idx
    # раньше ленты и раньше первого списка дисков (из него берутся задания)
    vfd = world.first("proto", "send_command", "vfd_run")
    first_discs = world.first("sim", "send_command", "scene.sequence", lambda c: "discs" in c.args[2])
    assert servo.idx < vfd.idx < first_discs.idx
    assert "серво robot_main включено" in out


@pytest.mark.parametrize(
    ("reply", "needle"),
    [
        ({"result": {"status": "error", "message": "робот выполняет задание"}}, "робот выполняет задание"),
        ({"success": False, "error": "timeout"}, "timeout"),
    ],
    ids=["refused_by_driver", "no_reply"],
)
def test_refused_servo_on_stops_the_run_with_nonzero_code(reply: dict, needle: str) -> None:
    def refuse(world, real, target, command, args, **kw):
        if command != "robot_servo":
            return NotImplemented
        real(target, command, args, **kw)  # вызов записан в world.calls
        return reply

    world = H._Hooked({("proto", "send_command"): refuse})
    rc, out = T._run(world)

    assert world.errors == []
    assert rc == 3, out
    line = next(ln for ln in out.splitlines() if ln.startswith("предусловие: "))
    assert "robot_servo" in line
    assert needle in line
    assert len(_servo_calls(world)) == 1  # без повторов
    # дальше ничего: ни ленты, ни слова, ни дисков, ни park, ни shutdown
    assert world.count("proto", "send_command", "vfd_run") == 0
    assert world.count("proto", "set_register_verified") == 0
    assert world.first("sim", "send_command", "scene.sequence") is None
    assert world.count("proto", "send_command", "robot_park_all") == 0
    assert world.count("proto", "system_shutdown") == 0


def test_servo_on_is_not_sent_while_robot_link_is_not_ready() -> None:
    def never_connected(world, real, target, command, args, **kw):
        if command == "state.get" and "devices.state.robot_main.conn" in args.values():
            real(target, command, args, **kw)
            return {"result": {"status": "ok", "value": {"conn": "connecting"}}}
        return NotImplemented

    world = H._Hooked({("proto", "send_command"): never_connected})
    rc, out = T._run(world)

    assert rc == 3, out
    assert "robot_main не подключился" in out
    assert _servo_calls(world) == []


# --- серво настоящего робота скрипт не включает: только loopback-адрес robot_main ------------------------------------


def _describe_world(reply: dict) -> T.World:
    def describe(world, real, target, command, args, **kw):
        if command != "device_describe":
            return NotImplemented
        real(target, command, args, **kw)  # вызов записан в world.calls
        return reply

    return H._Hooked({("proto", "send_command"): describe})


def _entry(transport: dict) -> dict:
    return {"result": {"status": "ok", "entry": {"id": "robot_main", "kind": "robot", "transport": transport}}}


def _assert_refused(world: T.World, needle: str) -> None:
    rc, out = T._run(world)
    assert world.errors == []
    assert _servo_calls(world) == [], out
    assert rc == 3, out
    line = next(ln for ln in out.splitlines() if ln.startswith("предусловие: "))
    assert needle in line
    assert world.count("proto", "send_command", "vfd_run") == 0
    assert world.count("proto", "send_command", "robot_park_all") == 0
    assert world.count("proto", "system_shutdown") == 0


@pytest.mark.parametrize("host", ["192.168.1.10", "10.0.0.5", "0.0.0.0", "robot.local", "128.0.0.1", "::2"])
def test_non_loopback_address_never_gets_servo_on(host: str) -> None:
    _assert_refused(_describe_world(_entry({"type": "tcp", "host": host, "port": 5021})), repr(host))


@pytest.mark.parametrize(
    ("reply", "needle"),
    [
        ({"result": {"status": "error", "message": "Устройство 'robot_main' не найдено"}}, "не найдено"),
        ({"success": False, "error": "timeout"}, "timeout"),
        (_entry({"type": "tcp", "port": 5021}), "None"),
        (_entry({"type": "tcp", "host": "", "port": 5021}), "''"),
        (_entry({"type": "rtu", "host": "127.0.0.1", "port_name": "COM3"}), "rtu"),
        ({"result": {"status": "ok"}}, "None"),
    ],
    ids=["describe_error", "no_reply", "no_host", "empty_host", "not_tcp", "no_entry"],
)
def test_unknown_address_never_gets_servo_on(reply: dict, needle: str) -> None:
    _assert_refused(_describe_world(reply), needle)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.5.0.9", "::1", "localhost"])
def test_loopback_address_gets_servo_on_after_describe(host: str) -> None:
    world = _describe_world(_entry({"type": "tcp", "host": host, "port": 5021}))
    rc, out = T._run(world)
    assert world.errors == []
    assert rc == 0, out
    assert [(c.drv, c.args) for c in _servo_calls(world)] == [("proto", _SERVO_ARGS)]
    describe = world.first("proto", "send_command", "device_describe")
    assert describe.args == ["devices", "device_describe", {"device_id": "robot_main"}]
    assert describe.idx < _servo_calls(world)[0].idx


# --- подсказка про защёлку ------------------------------------------------------------------------------------------


class _LatchedAfterB(T.World):
    """Робот переподключился перед D: защёлка, задания отклонены — в обмене их нет, journal.done стоит."""

    def release(self, case: str) -> None:
        super().release(case)
        if case == "B":
            return

        def refused(fn):
            def run() -> None:
                jobs, done, n = self.jobs_total, self.done_total, len(self.ex_lines)
                fn()
                self.jobs_total, self.done_total = jobs, done
                del self.ex_lines[n:]

            return run

        self.sched = [(due, refused(fn)) for due, fn in self.sched]


def test_missing_jobs_report_mentions_servo_latch() -> None:
    rc, out = T._run(_LatchedAfterB())
    assert rc == 3, out
    hints = [ln for ln in out.splitlines() if "защёлка серво" in ln]
    assert len(hints) == 1
    assert hints[0].startswith("INFO D: CVT_JOB 0 из 3")
    # пара: в чистом прогоне подсказки нет
    _, out_ok = T._run(T.World())
    assert "защёлка серво" not in out_ok
